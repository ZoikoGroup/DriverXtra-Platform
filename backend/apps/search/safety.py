"""SSRF prevention, RFC 9309 robots.txt compliance, challenge detection & untrusted-content sanitization (§05, WEB-01..08)."""

import http.client
import ipaddress
import re
import socket
import ssl
from dataclasses import dataclass, field
from typing import Callable, Iterable, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from django.conf import settings

from .models import SourceAccessPolicy, SourceClassChoices, normalize_domain

MAX_REDIRECT_HOPS = 2
_BLOCKED_HOSTNAMES = frozenset({
    'localhost',
    'localhost.localdomain',
    'metadata.google.internal',
    'metadata',
    'instance-data',
})

_SCRIPT_TAG_RE = re.compile(r'<script\b[^>]*>.*?</script>|<style\b[^>]*>.*?</style>', re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r'<[^>]+>')
_PROMPT_INJECTION_PATTERNS = (
    re.compile(r'ignore\s+(all\s+)?(previous|prior)\s+instructions?', re.IGNORECASE),
    re.compile(r'you\s+are\s+now\s+(a|an|system)', re.IGNORECASE),
    re.compile(r'(system\s*:|assistant\s*:|<\|im_start\|>)', re.IGNORECASE),
    re.compile(r'(override|disable)\s+(policy|safety|filter|verification)', re.IGNORECASE),
    re.compile(r'mark\s+(listing|seller|partner|offer)\s+as\s+(verified|eligible|published)', re.IGNORECASE),
)

_CHALLENGE_MARKERS = (
    'recaptcha',
    'hcaptcha',
    'turnstile',
    'verify you are human',
    'are you a robot',
    'cf-chl-',
    'captcha',
)


class SourceAccessDeniedError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def is_ip_disallowed(ip_str: str) -> bool:
    """Blocks loopback, private RFC1918, link-local (169.254.169.254), multicast, reserved & unspecified IPs."""
    try:
        ip_obj = ipaddress.ip_address(ip_str.strip('[]'))
    except ValueError:
        return True
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or not ip_obj.is_global
    )


def default_dns_resolver(hostname: str) -> List[str]:
    infos = socket.getaddrinfo(hostname, None)
    ips: List[str] = []
    for info in infos:
        addr = info[4][0]
        if '%' in addr:
            addr = addr.split('%', 1)[0]
        if addr not in ips:
            ips.append(addr)
    return ips


def validate_ssrf_safe_url(
    url: str,
    *,
    allowed_hosts: Optional[Iterable[str]] = None,
    resolver: Optional[Callable[[str], List[str]]] = None,
    redirect_targets: Optional[Iterable[str]] = None,
) -> Tuple[str, List[str]]:
    """Validates URL syntax, allowlist membership, DNS resolution (no rebinding to private/metadata IPs), and redirects."""
    targets = [url] + list(redirect_targets or [])
    if len(targets) - 1 > MAX_REDIRECT_HOPS:
        raise SourceAccessDeniedError('SSRF_REDIRECT_LIMIT', f'Redirect chain exceeds max {MAX_REDIRECT_HOPS} hops.')

    resolve_fn = resolver or default_dns_resolver
    normalized_allowlist = {normalize_domain(h) for h in (allowed_hosts or []) if normalize_domain(h)}
    resolved_ips_all: List[str] = []

    for candidate_url in targets:
        parsed = urlparse((candidate_url or '').strip())
        if parsed.scheme not in ('http', 'https'):
            raise SourceAccessDeniedError('SSRF_INVALID_SCHEME', f"Blocked URL scheme '{parsed.scheme}'.")
        if parsed.username or parsed.password:
            raise SourceAccessDeniedError('SSRF_CREDENTIALS_FORBIDDEN', 'Embedded URL credentials are forbidden.')
        hostname = (parsed.hostname or '').strip().lower()
        if not hostname:
            raise SourceAccessDeniedError('SSRF_MISSING_HOST', 'URL hostname is required.')
        if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(('.local', '.internal', '.localhost')):
            raise SourceAccessDeniedError('SSRF_BLOCKED_HOST', f"Blocked internal/metadata hostname '{hostname}'.")

        # Block raw IP URLs outright
        try:
            ipaddress.ip_address(hostname.strip('[]'))
            raise SourceAccessDeniedError('SSRF_RAW_IP_FORBIDDEN', f"Raw IP target '{hostname}' is blocked.")
        except ValueError:
            pass

        norm_host = normalize_domain(hostname)
        if normalized_allowlist and norm_host not in normalized_allowlist:
            raise SourceAccessDeniedError('HOST_NOT_ALLOWLISTED', f"Host '{norm_host}' is not in approved SourceAccessPolicy allowlist.")

        try:
            ips = resolve_fn(hostname)
        except OSError as exc:
            raise SourceAccessDeniedError('DNS_RESOLUTION_FAILED', f"DNS resolution failed for '{hostname}': {exc}") from exc

        if not ips:
            raise SourceAccessDeniedError('DNS_EMPTY', f"No IP addresses resolved for '{hostname}'.")

        for ip_addr in ips:
            if is_ip_disallowed(ip_addr):
                raise SourceAccessDeniedError(
                    'SSRF_PRIVATE_OR_METADATA_IP',
                    f"Resolved IP '{ip_addr}' for '{hostname}' falls in blocked private/loopback/link-local range.",
                )
            if ip_addr not in resolved_ips_all:
                resolved_ips_all.append(ip_addr)

    return targets[-1], resolved_ips_all


@dataclass
class RobotsEvaluationResult:
    allowed: bool
    reason_code: str
    matched_rule: Optional[str] = None
    crawl_delay_seconds: Optional[int] = None
    resolved_ips: List[str] = field(default_factory=list)


def parse_robots_rules(robots_text: str, user_agent: str) -> Tuple[List[str], List[str], Optional[int]]:
    """Extracts Allow, Disallow & Crawl-delay rules matching user_agent or '*' per RFC 9309."""
    ua_lower = (user_agent or 'driverxtra').split('/', 1)[0].strip().lower()
    sections = []
    current_agents: List[str] = []
    allows: List[str] = []
    disallows: List[str] = []
    crawl_delay: Optional[int] = None

    def _flush():
        nonlocal current_agents, allows, disallows, crawl_delay
        if current_agents:
            sections.append((list(current_agents), list(allows), list(disallows), crawl_delay))
        current_agents = []
        allows = []
        disallows = []
        crawl_delay = None

    for raw_line in (robots_text or '').splitlines():
        line = raw_line.split('#', 1)[0].strip()
        if not line or ':' not in line:
            continue
        directive, value = [part.strip() for part in line.split(':', 1)]
        key = directive.lower()
        if key == 'user-agent':
            if allows or disallows or crawl_delay is not None:
                _flush()
            current_agents.append(value.lower())
        elif key == 'allow' and current_agents and value:
            allows.append(value)
        elif key == 'disallow' and current_agents:
            if value:
                disallows.append(value)
        elif key == 'crawl-delay' and current_agents:
            try:
                crawl_delay = max(1, int(float(value)))
            except ValueError:
                pass
    _flush()

    matched_allows: List[str] = []
    matched_disallows: List[str] = []
    matched_delay: Optional[int] = None

    # Prefer specific User-agent group over '*'
    specific_groups = [s for s in sections if any(ua_lower and ua_lower in ag for ag in s[0])]
    chosen = specific_groups or [s for s in sections if '*' in s[0]]
    for _ags, alw, dis, delay in chosen:
        matched_allows.extend(alw)
        matched_disallows.extend(dis)
        if delay is not None:
            matched_delay = max(matched_delay or 0, delay)

    return matched_allows, matched_disallows, matched_delay


def _matches_robots_pattern(path: str, pattern: str) -> bool:
    if pattern == '/':
        return True
    escaped = re.escape(pattern).replace(r'\*', '.*')
    if pattern.endswith('$'):
        escaped = escaped[:-2] + '$'
        return bool(re.match(escaped, path))
    return bool(re.match(escaped, path))


def evaluate_source_access_for_request(
    policy: Optional[SourceAccessPolicy],
    url: str,
    *,
    robots_text: Optional[str] = None,
    robots_unreachable: bool = False,
    resolver: Optional[Callable[[str], List[str]]] = None,
    redirect_targets: Optional[Iterable[str]] = None,
) -> RobotsEvaluationResult:
    """Enforces SourceAccessPolicy, feature flags, kill switch, SSRF, URL path patterns & RFC 9309 robots."""
    if policy is None:
        raise SourceAccessDeniedError('NO_SOURCE_POLICY', 'No SourceAccessPolicy registered for target source.')

    if policy.kill_switch_engaged:
        raise SourceAccessDeniedError('SOURCE_KILL_SWITCH_ACTIVE', f"Source kill switch active for '{policy.host}'.")

    if not policy.is_active:
        raise SourceAccessDeniedError('SOURCE_POLICY_INACTIVE', f"SourceAccessPolicy '{policy.host}' is inactive.")

    if not policy.is_usable():
        if policy.source_class == SourceClassChoices.AUTHORIZED_CRAWL and not getattr(settings, 'SEARCH_PUBLIC_CRAWL_ENABLED', False):
            raise SourceAccessDeniedError('PUBLIC_CRAWL_DISABLED', 'Public crawling is disabled by default.')
        raise SourceAccessDeniedError('SOURCE_POLICY_EXPIRED_OR_BLOCKED', f"SourceAccessPolicy '{policy.host}' expired or unavailable.")

    final_url, _ips = validate_ssrf_safe_url(
        url,
        allowed_hosts=[policy.host],
        resolver=resolver,
        redirect_targets=redirect_targets,
    )
    parsed = urlparse(final_url)
    path = parsed.path or '/'

    # Check policy disallowed/allowed path patterns
    for dis in (policy.disallowed_path_patterns or []):
        if dis and path.startswith(str(dis)):
            raise SourceAccessDeniedError('POLICY_PATH_DISALLOWED', f"Path '{path}' excluded by SourceAccessPolicy.")
    allowed_pats = [str(p) for p in (policy.allowed_path_patterns or []) if str(p).strip()]
    if allowed_pats and not any(path.startswith(pat) for pat in allowed_pats):
        raise SourceAccessDeniedError('POLICY_PATH_NOT_ALLOWED', f"Path '{path}' outside allowed_path_patterns.")

    # Site terms check
    reuse = policy.reuse_rights or {}
    if reuse.get('terms_forbid_reuse') or reuse.get('terms_forbid_indexing'):
        raise SourceAccessDeniedError('SITE_TERMS_DENIED', 'Target site terms forbid automated reuse or indexing.')

    # Conservative robots.txt enforcement (WEB-01, WEB-02)
    if policy.source_class == SourceClassChoices.AUTHORIZED_CRAWL or robots_text is not None or robots_unreachable:
        if robots_unreachable:
            raise SourceAccessDeniedError('ROBOTS_UNREACHABLE_CONSERVATIVE_DENY', 'robots.txt unreachable; conservative deny enforced.')
        raw_robots = robots_text
        if raw_robots is None:
            raw_robots = (policy.robots_snapshot or {}).get('raw_text')
        if raw_robots is None:
            raise SourceAccessDeniedError('ROBOTS_SNAPSHOT_MISSING', 'No verified robots.txt snapshot available; access denied.')
        allows, disallows, delay = parse_robots_rules(raw_robots, policy.user_agent)
        best_allow = max((p for p in allows if _matches_robots_pattern(path, p)), key=len, default='')
        best_disallow = max((p for p in disallows if _matches_robots_pattern(path, p)), key=len, default='')
        if best_disallow and len(best_disallow) > len(best_allow):
            raise SourceAccessDeniedError('ROBOTS_DISALLOWED', f"Path '{path}' disallowed by robots.txt rule '{best_disallow}'.")
        return RobotsEvaluationResult(
            allowed=True,
            reason_code='ALLOWED',
            crawl_delay_seconds=delay,
            resolved_ips=list(_ips),
        )

    return RobotsEvaluationResult(allowed=True, reason_code='ALLOWED', resolved_ips=list(_ips))


def pinned_http_fetch(
    url: str,
    *,
    policy: Optional[SourceAccessPolicy],
    robots_text: Optional[str] = None,
    robots_unreachable: bool = False,
    resolver: Optional[Callable[[str], List[str]]] = None,
    timeout: int = 10,
    max_bytes: int = 512_000,
) -> dict:
    """Fetches an approved URL while pinning the TCP connection to the pre-validated IP to prevent DNS-rebinding TOCTOU."""
    current_url = url
    visited_redirects: List[str] = []

    for hop in range(MAX_REDIRECT_HOPS + 1):
        eval_res = evaluate_source_access_for_request(
            policy,
            current_url,
            robots_text=robots_text,
            robots_unreachable=robots_unreachable,
            resolver=resolver,
            redirect_targets=visited_redirects,
        )
        pinned_ip = eval_res.resolved_ips[0]
        parsed = urlparse(current_url)
        hostname = (parsed.hostname or '').strip().lower()
        port = parsed.port or (443 if parsed.scheme == 'https' else 80)
        path_with_query = (parsed.path or '/') + (f'?{parsed.query}' if parsed.query else '')

        raw_sock = socket.create_connection((pinned_ip, port), timeout=timeout)
        sock = raw_sock
        if parsed.scheme == 'https':
            ctx = ssl.create_default_context()
            sock = ctx.wrap_socket(raw_sock, server_hostname=hostname)

        try:
            conn_cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
            conn = conn_cls(hostname, port=port, timeout=timeout)
            conn.sock = sock
            headers = {
                'Host': hostname,
                'User-Agent': policy.user_agent if policy else 'DriverXtraBot/1.0',
                'Accept': 'text/html,application/json;q=0.9,*/*;q=0.8',
            }
            conn.request('GET', path_with_query, headers=headers)
            resp = conn.getresponse()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader('Location') or ''
                resp.read(1024)
                if not location:
                    raise SourceAccessDeniedError('SSRF_INVALID_REDIRECT', 'Redirect response missing Location header.')
                if hop >= MAX_REDIRECT_HOPS:
                    raise SourceAccessDeniedError('SSRF_REDIRECT_LIMIT', f'Redirect chain exceeds max {MAX_REDIRECT_HOPS} hops.')
                next_url = urljoin(current_url, location)
                visited_redirects.append(next_url)
                current_url = next_url
                continue

            body_bytes = resp.read(max_bytes)
            return {
                'status_code': resp.status,
                'headers': resp_headers,
                'body': body_bytes.decode('utf-8', errors='replace'),
                'pinned_ip': pinned_ip,
                'final_url': current_url,
            }
        finally:
            try:
                sock.close()
            except OSError:
                pass

    raise SourceAccessDeniedError('SSRF_REDIRECT_LIMIT', f'Redirect chain exceeds max {MAX_REDIRECT_HOPS} hops.')


def detect_challenge_or_auth_gate(status_code: int, body_text: str = '', headers: Optional[dict] = None) -> Optional[str]:
    """Detects login/CAPTCHA/anti-bot gates without ever attempting to bypass them (WEB-04)."""
    hdrs = {str(k).lower(): str(v).lower() for k, v in (headers or {}).items()}
    if hdrs.get('cf-mitigated') == 'challenge':
        return 'ANTI_BOT_CHALLENGE_DETECTED'
    if status_code in (401, 403):
        lowered = (body_text or '').lower()
        if any(marker in lowered for marker in _CHALLENGE_MARKERS):
            return 'CAPTCHA_CHALLENGE_DETECTED'
        return 'LOGIN_OR_ACCESS_GATE_DETECTED'
    lowered = (body_text or '').lower()
    if any(marker in lowered for marker in _CHALLENGE_MARKERS):
        return 'CAPTCHA_CHALLENGE_DETECTED'
    return None


def handle_rate_limit_response(status_code: int, headers: Optional[dict] = None, *, default_delay: int = 30) -> Optional[int]:
    """Returns Retry-After delay in seconds for HTTP 429 instead of evading limits (WEB-05)."""
    if status_code != 429:
        return None
    hdrs = {str(k).lower(): str(v).strip() for k, v in (headers or {}).items()}
    raw_retry = hdrs.get('retry-after', '')
    if raw_retry.isdigit():
        return max(1, min(3600, int(raw_retry)))
    return default_delay


@dataclass
class SanitizedContentResult:
    safe_text: str
    flags: List[str] = field(default_factory=list)
    was_stripped: bool = False


def sanitize_external_content(raw_text: str, *, max_length: int = 500) -> SanitizedContentResult:
    """Treats retrieved external text strictly as untrusted data and strips prompt-injection/HTML (WEB-07)."""
    original = str(raw_text or '')
    cleaned = _SCRIPT_TAG_RE.sub(' ', original)
    cleaned = _HTML_TAG_RE.sub(' ', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()

    flags: List[str] = []
    for pat in _PROMPT_INJECTION_PATTERNS:
        if pat.search(cleaned):
            flags.append('PROMPT_INJECTION_ATTEMPT_STRIPPED')
            cleaned = pat.sub('[REDACTED_DIRECTIVE]', cleaned)

    return SanitizedContentResult(
        safe_text=cleaned[:max_length],
        flags=flags,
        was_stripped=bool(flags or cleaned != original.strip()),
    )

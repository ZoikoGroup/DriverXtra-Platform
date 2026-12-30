"""Non-authoritative IP geolocation country suggestion helpers.

Reads CDN/reverse-proxy country headers ONLY when BOTH:
1. GEOIP_TRUST_CDN_HEADERS=True is explicitly enabled, AND
2. REMOTE_ADDR matches an explicitly configured TRUSTED_PROXY_IPS or TRUSTED_PROXY_CIDRS entry.

Never defaults missing/untrusted/spoofed IP data to INR/GBP, and never authorizes checkout
or bypasses verified delivery/organisation country checks.
"""

from ipaddress import ip_address, ip_network
from typing import Dict, Optional

from django.conf import settings

from .specs import get_global_country_config, normalize_global_country_code


# Standard edge/CDN country headers checked in priority order
_IP_COUNTRY_HEADERS = (
    'HTTP_CF_IPCOUNTRY',
    'HTTP_X_VERCEL_IP_COUNTRY',
    'HTTP_CLOUDFRONT_VIEWER_COUNTRY',
    'HTTP_X_APPENGINE_COUNTRY',
    'HTTP_X_GEOIP_COUNTRY',
    'HTTP_X_COUNTRY_CODE',
)

_NON_ROUTABLE_EDGE_CODES = frozenset({'XX', 'T1', 'ZZ', 'UNKNOWN', ''})


def _is_request_from_trusted_proxy(request) -> bool:
    """Returns True only if REMOTE_ADDR belongs to an explicitly configured trusted proxy."""
    if request is None:
        return False
    meta = getattr(request, 'META', None) or {}
    remote_raw = str(meta.get('REMOTE_ADDR', '') or '').strip()
    if not remote_raw:
        return False
    try:
        remote_ip = ip_address(remote_raw)
    except ValueError:
        return False

    trusted_ips = getattr(settings, 'TRUSTED_PROXY_IPS', None) or ()
    for allowed_ip in trusted_ips:
        candidate = str(allowed_ip or '').strip()
        if not candidate:
            continue
        try:
            if remote_ip == ip_address(candidate):
                return True
        except ValueError:
            continue

    trusted_cidrs = getattr(settings, 'TRUSTED_PROXY_CIDRS', None) or ()
    for allowed_cidr in trusted_cidrs:
        candidate = str(allowed_cidr or '').strip()
        if not candidate:
            continue
        try:
            if remote_ip in ip_network(candidate, strict=False):
                return True
        except ValueError:
            continue

    return False


def _extract_client_ip(request) -> Optional[str]:
    if request is None:
        return None
    meta = getattr(request, 'META', None) or {}

    if _is_request_from_trusted_proxy(request):
        xff = str(meta.get('HTTP_X_FORWARDED_FOR', '') or '').strip()
        if xff:
            candidate = xff.split(',')[0].strip()
        else:
            candidate = str(meta.get('REMOTE_ADDR', '') or '').strip()
    else:
        # Ignore X-Forwarded-For when REMOTE_ADDR is not a trusted proxy
        candidate = str(meta.get('REMOTE_ADDR', '') or '').strip()

    if not candidate:
        return None
    try:
        parsed = ip_address(candidate)
        if parsed.is_private or parsed.is_loopback or parsed.is_reserved or parsed.is_link_local:
            return None
        return str(parsed)
    except ValueError:
        return None


def _lookup_geoip2(ip_str: str) -> Optional[str]:
    """Optional GeoIP2 database lookup when GEOIP_PATH is configured."""
    geoip_path = getattr(settings, 'GEOIP_PATH', None)
    if not geoip_path:
        return None
    try:
        from django.contrib.gis.geoip2 import GeoIP2  # type: ignore

        reader = GeoIP2(path=str(geoip_path))
        return reader.country_code(ip_str)
    except Exception:
        return None


def resolve_ip_country_suggestion(request) -> Dict[str, Optional[str]]:
    """Suggests initial country and currency from trusted IP headers/GeoIP without silent defaults.

    Returns:
        {
            'suggested_country': str | None,
            'suggested_currency': str | None,
            'source': 'cdn_header' | 'geoip2' | 'none',
        }
    """
    if request is None:
        return {'suggested_country': None, 'suggested_currency': None, 'source': 'none'}

    meta = getattr(request, 'META', None) or {}
    trust_cdn_headers = bool(getattr(settings, 'GEOIP_TRUST_CDN_HEADERS', False))
    trusted_proxy = _is_request_from_trusted_proxy(request)

    # 1. Edge / CDN country headers — strictly accepted ONLY from configured trusted proxies
    if trust_cdn_headers and trusted_proxy:
        for header in _IP_COUNTRY_HEADERS:
            raw = str(meta.get(header, '') or '').strip().upper()
            if raw in _NON_ROUTABLE_EDGE_CODES:
                continue
            code = normalize_global_country_code(raw)
            spec = get_global_country_config(code) if code else None
            if spec:
                return {
                    'suggested_country': spec.country_code.value,
                    'suggested_currency': spec.default_currency.value,
                    'source': 'cdn_header',
                }

    # 2. Optional MaxMind GeoIP2 lookup for public client IPs
    client_ip = _extract_client_ip(request)
    if client_ip:
        geo_code = _lookup_geoip2(client_ip)
        norm = normalize_global_country_code(geo_code) if geo_code else None
        spec = get_global_country_config(norm) if norm else None
        if spec:
            return {
                'suggested_country': spec.country_code.value,
                'suggested_currency': spec.default_currency.value,
                'source': 'geoip2',
            }

    return {'suggested_country': None, 'suggested_currency': None, 'source': 'none'}

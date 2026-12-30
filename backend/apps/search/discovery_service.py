"""H3 Asynchronous Sourcing Orchestrator & Policy-Bound External Discovery Worker (§05, §09, §11, §12)."""

import hashlib
import hmac
import inspect
import secrets
import uuid
from datetime import timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone

from platform_core.audit.writer import record_audit_entry
from platform_core.regional.specs import get_default_currency_for_country, is_supported_country, normalize_global_country_code

from .models import (
    SOURCING_REQUEST_TRANSITIONS,
    DiscoveryCandidate,
    DiscoveryCandidateStatusChoices,
    RecipientTypeChoices,
    SearchIntentLog,
    SourceAccessPolicy,
    SourceClassChoices,
    SourcingRequest,
    SourcingRequestStatusChoices,
    normalize_domain,
)
from .observability import emit_search_outbox_event, record_metric
from .partner_service import PartnerRecruitmentService
from .safety import (
    SourceAccessDeniedError,
    detect_challenge_or_auth_gate,
    evaluate_source_access_for_request,
    handle_rate_limit_response,
    sanitize_external_content,
)


class SourcingOrchestratorService:
    """Manages bounded async SourcingRequests and safe candidate-only external discovery."""

    @staticmethod
    def _hash_sourcing_token(raw_token: str) -> str:
        clean = str(raw_token or '').strip()
        if not clean:
            return ''
        if clean.startswith('tok:'):
            return clean
        return f"tok:{hashlib.sha256(clean.encode('utf-8')).hexdigest()}"

    @classmethod
    def verify_sourcing_access(cls, sr: SourcingRequest, *, user=None, access_token: str = '') -> bool:
        """Authorizes SourcingRequest read/opt-out by owning user, platform staff, or anonymous token."""
        if user and getattr(user, 'is_authenticated', False) and getattr(user, 'is_platform_staff', False):
            return True
        if sr.user_id:
            return bool(user and getattr(user, 'is_authenticated', False) and user.id == sr.user_id)
        if not sr.anonymous_ref or not access_token:
            return False
        return hmac.compare_digest(cls._hash_sourcing_token(access_token), sr.anonymous_ref)

    @classmethod
    @transaction.atomic
    def create_sourcing_request(
        cls,
        *,
        user=None,
        anonymous_ref: str = '',
        search_id: str = '',
        query: str,
        category: str = 'ALL',
        market_country: str = '',
        location_scope: Optional[dict] = None,
        filters: Optional[dict] = None,
        customer_consent_external_sourcing: bool = False,
        idempotency_key: Optional[str] = None,
    ) -> SourcingRequest:
        norm_key = (idempotency_key or '').strip() or None
        if norm_key:
            existing = SourcingRequest.objects.filter(idempotency_key=norm_key).first()
            if existing:
                return existing

        clean_country = normalize_global_country_code(market_country) if market_country else ''
        if clean_country and not is_supported_country(clean_country):
            raise DjangoValidationError(f"Market '{market_country}' is not enabled.")

        intent_log = SearchIntentLog.objects.filter(search_id=search_id).first() if search_id else None
        currency = get_default_currency_for_country(clean_country) if clean_country else ''

        now = timezone.now()
        ttl_hours = int(getattr(settings, 'SEARCH_SOURCING_REQUEST_TTL_HOURS', 72))
        discovery_enabled = bool(getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False))

        initial_status = (
            SourcingRequestStatusChoices.EXTERNAL_PENDING
            if (discovery_enabled and customer_consent_external_sourcing)
            else SourcingRequestStatusChoices.INTERNAL_SEARCHED
        )
        blocked_reason = ''
        if not discovery_enabled:
            blocked_reason = 'EXTERNAL_DISCOVERY_DISABLED'
        elif not customer_consent_external_sourcing:
            blocked_reason = 'CUSTOMER_CONSENT_REQUIRED'

        auth_user = user if (user and getattr(user, 'is_authenticated', False)) else None
        plain_access_token = ''
        stored_anon_ref = ''
        if auth_user is None:
            plain_access_token = (anonymous_ref or '').strip() or secrets.token_urlsafe(24)
            stored_anon_ref = cls._hash_sourcing_token(plain_access_token)

        sr = SourcingRequest.objects.create(
            request_id=f"src_{uuid.uuid4().hex[:16]}",
            idempotency_key=norm_key,
            user=auth_user,
            anonymous_ref=stored_anon_ref[:128],
            search_intent=intent_log,
            query=query[:255],
            category=(category or 'ALL').upper(),
            market_country=clean_country or '',
            currency=currency or '',
            location_scope=location_scope or {},
            filters=filters or {},
            customer_consent_external_sourcing=bool(customer_consent_external_sourcing),
            status=initial_status,
            blocked_reason=blocked_reason,
            expires_at=now + timedelta(hours=ttl_hours),
        )
        if plain_access_token:
            sr._plain_access_token = plain_access_token
        record_metric('external_sourcing_requests')
        record_audit_entry(
            event_type='search.sourcing_request.created',
            action='search:sourcing_request.create',
            resource_type='SourcingRequest',
            resource_id=sr.request_id,
            actor_id=getattr(user, 'id', None) if (user and getattr(user, 'is_authenticated', False)) else None,
            metadata={'status': sr.status, 'market_country': sr.market_country, 'blocked_reason': blocked_reason},
        )
        return sr

    @classmethod
    @transaction.atomic
    def opt_out_sourcing_request(cls, sr: SourcingRequest, *, actor=None) -> SourcingRequest:
        """Honors user opt-out for ongoing sourcing notices (OPS-04)."""
        sr.opted_out = True
        sr.opted_out_at = timezone.now()
        if sr.status in (
            SourcingRequestStatusChoices.CREATED,
            SourcingRequestStatusChoices.INTERNAL_SEARCHED,
            SourcingRequestStatusChoices.EXTERNAL_PENDING,
        ):
            sr.status = SourcingRequestStatusChoices.EXPIRED
        sr.save(update_fields=['opted_out', 'opted_out_at', 'status', 'updated_at'])
        record_metric('outreach_suppressions')
        return sr

    @classmethod
    def get_customer_safe_status(cls, sr: SourcingRequest, *, access_token: Optional[str] = None) -> Dict[str, Any]:
        """Returns §11 customer-safe progress while redacting supplier negotiation & private candidate details."""
        cand_count = sr.candidates.exclude(status=DiscoveryCandidateStatusChoices.REJECTED).count()
        payload = {
            'sourcing_request_id': sr.request_id,
            'status': sr.status,
            'category': sr.category,
            'market_country': sr.market_country,
            'opted_out': sr.opted_out,
            'retry_after_seconds': sr.retry_after_seconds,
            'blocked_reason': sr.blocked_reason or None,
            'candidates_identified_count': cand_count,
            'degraded_sources': sr.degraded_sources,
            'customer_message': (
                'External sourcing opted out.'
                if sr.opted_out
                else (
                    'Searching permitted partner sources in your selected area.'
                    if sr.status == SourcingRequestStatusChoices.EXTERNAL_PENDING
                    else (
                        'Internal search complete; external discovery is currently disabled.'
                        if sr.blocked_reason == 'EXTERNAL_DISCOVERY_DISABLED'
                        else f'Sourcing request status: {sr.status}'
                    )
                )
            ),
            'expires_at': sr.expires_at.isoformat(),
        }
        if access_token:
            payload['access_token'] = access_token
        return payload

    @classmethod
    @transaction.atomic
    def execute_discovery_run(
        cls,
        *,
        sourcing_request: SourcingRequest,
        candidate_targets: Iterable[dict],
        fetcher: Optional[Callable[[str, SourceAccessPolicy], dict]] = None,
        resolver: Optional[Callable[[str], List[str]]] = None,
        actor=None,
    ) -> Dict[str, Any]:
        """Executes a policy-checked async discovery pass over candidate URLs/API targets (H3).

        Never invokes arbitrary crawling if SEARCH_EXTERNAL_DISCOVERY_ENABLED is False,
        respects per-request source budgets, robots RFC 9309, SSRF checks, HTTP 429 & prompt sanitization.
        """
        if sourcing_request.opted_out or sourcing_request.expires_at <= timezone.now():
            return {'status': 'SKIPPED', 'reason': 'OPTED_OUT_OR_EXPIRED', 'created_candidates': [], 'denied': []}

        if not getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False):
            return {'status': 'BLOCKED', 'reason': 'EXTERNAL_DISCOVERY_DISABLED', 'created_candidates': [], 'denied': []}

        policies_by_host = {
            p.host: p for p in SourceAccessPolicy.objects.filter(is_active=True, kill_switch_engaged=False)
        }
        # Also load inactive/kill-switched policies so explicit denial codes are accurately reported
        all_policies_by_host = {p.host: p for p in SourceAccessPolicy.objects.all()}

        # Prefer Class A/B sources before Class C crawler (COV-07, §05)
        class_order = {
            SourceClassChoices.CONTRACTED_FEED: 0,
            SourceClassChoices.LICENSED_API: 1,
            SourceClassChoices.AUTHORIZED_CRAWL: 2,
        }
        ordered_targets = sorted(
            list(candidate_targets),
            key=lambda t: class_order.get(
                getattr(all_policies_by_host.get(normalize_domain(t.get('url', ''))), 'source_class', ''),
                9,
            ),
        )

        created_candidates: List[DiscoveryCandidate] = []
        denied_targets: List[dict] = []
        degraded_sources: List[str] = list(sourcing_request.degraded_sources or [])

        for target in ordered_targets:
            if sourcing_request.sources_queried_count >= sourcing_request.budget_max_sources:
                denied_targets.append({'url': target.get('url', ''), 'reason': 'SOURCING_BUDGET_EXHAUSTED'})
                break

            url = str(target.get('url') or '').strip()
            host = normalize_domain(url)
            policy = all_policies_by_host.get(host) or policies_by_host.get(host)

            try:
                eval_res = evaluate_source_access_for_request(
                    policy,
                    url,
                    robots_text=target.get('robots_text'),
                    robots_unreachable=bool(target.get('robots_unreachable', False)),
                    resolver=resolver,
                    redirect_targets=target.get('redirect_targets'),
                )
            except SourceAccessDeniedError as exc:
                record_metric('source_denials_total')
                denied_targets.append({'url': url, 'host': host, 'reason': exc.code, 'detail': exc.message})
                continue

            if policy.kill_switch_engaged:
                record_metric('source_denials_total')
                denied_targets.append({'url': url, 'host': host, 'reason': 'SOURCE_KILL_SWITCH_ACTIVE'})
                continue

            sourcing_request.sources_queried_count += 1
            emit_search_outbox_event(
                'discovery.run_authorized',
                aggregate_type='SourcingRequest',
                aggregate_id=sourcing_request.id,
                market_id=sourcing_request.market_country,
                payload={
                    'request_id': sourcing_request.request_id,
                    'host': host,
                    'source_class': policy.source_class,
                    'pinned_ips': eval_res.resolved_ips,
                },
                idempotency_key=f"discovery.run_authorized:{sourcing_request.id}:{host}:{sourcing_request.sources_queried_count}",
                actor_id=getattr(actor, 'id', None),
            )

            # Execute caller-provided or test adapter fetcher; no unbounded autonomous internet crawl!
            if fetcher is None:
                denied_targets.append({'url': url, 'host': host, 'reason': 'NO_LICENSED_FETCH_ADAPTER_CONFIGURED'})
                continue

            try:
                params = inspect.signature(fetcher).parameters
                if 'pinned_ips' in params:
                    fetched = fetcher(url, policy, pinned_ips=eval_res.resolved_ips)
                else:
                    fetched = fetcher(url, policy)
            except TimeoutError:
                record_metric('source_timeouts_total')
                degraded_sources.append(host)
                denied_targets.append({'url': url, 'host': host, 'reason': 'SOURCE_TIMEOUT'})
                continue
            except Exception as exc:
                degraded_sources.append(host)
                denied_targets.append({'url': url, 'host': host, 'reason': 'SOURCE_ERROR', 'detail': str(exc)[:120]})
                continue

            status_code = int(fetched.get('status_code', 200))
            hdrs = fetched.get('headers') or {}
            raw_body = str(fetched.get('body') or '')

            challenge = detect_challenge_or_auth_gate(status_code, raw_body, hdrs)
            if challenge:
                record_metric('source_denials_total')
                denied_targets.append({'url': url, 'host': host, 'reason': challenge})
                continue

            retry_after = handle_rate_limit_response(status_code, hdrs)
            if retry_after is not None:
                sourcing_request.retry_after_seconds = max(sourcing_request.retry_after_seconds, retry_after)
                degraded_sources.append(host)
                denied_targets.append({'url': url, 'host': host, 'reason': 'HTTP_429_RATE_LIMITED', 'retry_after': retry_after})
                continue

            # Sanitize retrieved content strictly as untrusted data (WEB-07)
            sanitized_name = sanitize_external_content(fetched.get('organization_name') or host, max_length=255)
            sanitized_summary = sanitize_external_content(fetched.get('summary') or raw_body, max_length=400)
            sanitization_flags = sanitized_name.flags + sanitized_summary.flags

            contact_val = str(fetched.get('contact_channel') or '').strip()
            suppressed = PartnerRecruitmentService.is_suppressed(canonical_domain=host, contact_channel=contact_val)
            market = sourcing_request.market_country or normalize_global_country_code(str(fetched.get('market_country', ''))) or 'GB'

            prov_hash = hashlib.sha256(f"{url}|{sanitized_name.safe_text}|{sanitized_summary.safe_text}".encode('utf-8')).hexdigest()
            candidate, created = DiscoveryCandidate.objects.get_or_create(
                canonical_domain=host,
                market_country=market,
                defaults={
                    'candidate_id': f"cand_{uuid.uuid4().hex[:14]}",
                    'sourcing_request': sourcing_request,
                    'source_policy': policy,
                    'external_url': url[:500],
                    'normalized_name': sanitized_name.safe_text or host,
                    'business_type': str(fetched.get('business_type', 'SUPPLIER'))[:60],
                    'category': sourcing_request.category,
                    'city': str(fetched.get('city', ''))[:100],
                    'observed_summary': {
                        'snippet': sanitized_summary.safe_text,
                        'metadata_only': True,
                        'source_class': policy.source_class,
                    },
                    'contact_channel': contact_val[:255],
                    'contact_type': str(fetched.get('contact_type', 'B2B_EMAIL' if contact_val else 'NONE'))[:30],
                    'recipient_type': str(fetched.get('recipient_type', RecipientTypeChoices.CORPORATE_SUBSCRIBER)),
                    'provenance_hash': prov_hash,
                    'content_sanitized': True,
                    'sanitization_flags': sanitization_flags,
                    'outreach_eligibility': 'SUPPRESSED_DO_NOT_CONTACT' if suppressed else 'PENDING_REVIEW',
                    'status': DiscoveryCandidateStatusChoices.SUPPRESSED if suppressed else DiscoveryCandidateStatusChoices.DISCOVERED,
                    'expires_at': timezone.now() + timedelta(days=int(policy.retention_days or 30)),
                },
            )
            created_candidates.append(candidate)
            if created:
                emit_search_outbox_event(
                    'discovery.candidate_found',
                    aggregate_type='DiscoveryCandidate',
                    aggregate_id=candidate.id,
                    market_id=market,
                    payload={'candidate_id': candidate.candidate_id, 'canonical_domain': host},
                    idempotency_key=f"discovery.candidate_found:{candidate.id}",
                    actor_id=getattr(actor, 'id', None),
                )

        if created_candidates and sourcing_request.status in (
            SourcingRequestStatusChoices.CREATED,
            SourcingRequestStatusChoices.INTERNAL_SEARCHED,
            SourcingRequestStatusChoices.EXTERNAL_PENDING,
        ):
            sourcing_request.status = SourcingRequestStatusChoices.CANDIDATES_FOUND
        sourcing_request.degraded_sources = sorted(set(degraded_sources))
        sourcing_request.save(update_fields=['status', 'sources_queried_count', 'retry_after_seconds', 'degraded_sources', 'updated_at'])

        return {
            'status': 'COMPLETED',
            'sourcing_request_status': sourcing_request.status,
            'created_candidates': created_candidates,
            'denied': denied_targets,
            'degraded_sources': sourcing_request.degraded_sources,
        }

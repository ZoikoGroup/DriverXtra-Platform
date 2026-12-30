"""Observability metrics, SLO latency percentiles & CloudEvents outbox emission (DX-SRCH-001 §11.3, §14)."""

from collections import deque
from threading import Lock
from typing import Any, Dict, Optional

from common.middleware import get_current_correlation_id
from platform_core.audit.writer import record_audit_entry
from platform_core.events.outbox import emit_event, register_consumer

_METRICS_LOCK = Lock()
_COUNTERS: Dict[str, int] = {
    'search_requests_total': 0,
    'search_sufficient_count': 0,
    'search_insufficient_count': 0,
    'search_cache_hits': 0,
    'search_degraded_count': 0,
    'licensed_fallback_used': 0,
    'external_sourcing_requests': 0,
    'source_denials_total': 0,
    'source_timeouts_total': 0,
    'candidates_qualified': 0,
    'outreach_suppressions': 0,
    'partner_conversions': 0,
    'referrals_created': 0,
    'referrals_delivered': 0,
    'commission_reconciliations': 0,
    'rights_revocations': 0,
}
_LATENCY_MS: deque = deque(maxlen=500)


def record_metric(name: str, delta: int = 1) -> None:
    with _METRICS_LOCK:
        _COUNTERS[name] = _COUNTERS.get(name, 0) + delta


def record_search_latency(latency_ms: float) -> None:
    with _METRICS_LOCK:
        _LATENCY_MS.append(float(latency_ms))


def _percentile(sorted_vals: list, pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = int(round((pct / 100.0) * (len(sorted_vals) - 1)))
    return round(sorted_vals[max(0, min(len(sorted_vals) - 1, idx))], 2)


def get_search_observability_snapshot() -> Dict[str, Any]:
    with _METRICS_LOCK:
        counters = dict(_COUNTERS)
        lats = sorted(_LATENCY_MS)

    total_srch = counters.get('search_requests_total', 0)
    suff = counters.get('search_sufficient_count', 0)
    return {
        'counters': counters,
        'internal_coverage_ratio': round(suff / total_srch, 4) if total_srch else 0.0,
        'latency_ms': {
            'sample_count': len(lats),
            'p50': _percentile(lats, 50),
            'p95': _percentile(lats, 95),
            'p99': _percentile(lats, 99),
            'proposed_target_p95_ms': 900.0,
            'proposed_partial_target_p95_ms': 1500.0,
            'load_certified': False,
        },
    }


def emit_search_outbox_event(
    topic: str,
    *,
    aggregate_type: str,
    aggregate_id: Any,
    market_id: str = '',
    organisation_id: Optional[str] = None,
    payload: Optional[dict] = None,
    idempotency_key: str,
    actor_id=None,
    causation_id: str = '',
):
    """Emits DX-SRCH-001 §11.3 event envelope into the transactional OutboxEvent ledger."""
    enriched_payload = dict(payload or {})
    enriched_payload.setdefault('market_id', market_id)
    if organisation_id:
        enriched_payload.setdefault('organisation_id', str(organisation_id))
    if causation_id:
        enriched_payload.setdefault('causation_id', str(causation_id))

    return emit_event(
        topic,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=enriched_payload,
        idempotency_key=idempotency_key,
        actor_id=actor_id,
        schema_version=1,
        correlation_id=get_current_correlation_id(),
    )


@register_consumer('search.completed', 'search_audit_metric_consumer')
@register_consumer('search.coverage_insufficient', 'search_audit_metric_consumer')
def _consume_search_telemetry_event(event) -> None:
    record_metric('search_outbox_consumed')


@register_consumer('commission.earned', 'search_commission_audit_consumer')
@register_consumer('commission.reversed', 'search_commission_audit_consumer')
def _consume_commission_outbox_event(event) -> None:
    record_audit_entry(
        event_type=f'search.outbox.{event.topic}',
        action='search:commission.outbox_consumed',
        resource_type=event.aggregate_type,
        resource_id=str(event.aggregate_id),
        actor_id=event.actor_id,
        metadata={'event_id': str(event.id), 'payload': event.payload},
    )

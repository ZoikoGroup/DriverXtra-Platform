"""Scoped, rights-versioned search caching and invalidation controls (DX-SRCH-001 §12.2, WEB-08)."""

import hashlib
import json
from typing import Any, Optional

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

RIGHTS_VERSION_CACHE_KEY = 'dx_srch_v1:rights_version'
FITMENT_VERSION_DEFAULT = 'DX-FIT-1'


def get_search_rights_version() -> int:
    val = cache.get(RIGHTS_VERSION_CACHE_KEY)
    if val is None:
        cache.set(RIGHTS_VERSION_CACHE_KEY, 1, timeout=None)
        return 1
    return int(val)


def bump_search_rights_version() -> int:
    """Atomically invalidates search cache keys immediately upon rights revocation or kill switch."""
    try:
        return int(cache.incr(RIGHTS_VERSION_CACHE_KEY))
    except ValueError:
        current = get_search_rights_version()
        nxt = current + 1
        cache.set(RIGHTS_VERSION_CACHE_KEY, nxt, timeout=None)
        return nxt


def get_geo_bucket(location: Optional[dict]) -> str:
    """Coarse privacy-preserving geographic bucket (never caches exact GPS coordinates)."""
    loc = location or {}
    geohash = str(loc.get('geohash') or '').strip()[:5]
    city = str(loc.get('city') or '').strip().lower()
    postcode_prefix = str(loc.get('postcode') or '').strip().upper().split(' ')[0][:4]
    radius = str(loc.get('radius_km') or '')
    return f"gh={geohash}|c={city}|pc={postcode_prefix}|r={radius}"


def resolve_auth_entitlement_scope(user) -> str:
    """Ensures private/B2B-restricted caches never leak across users or organisations."""
    if not (user and getattr(user, 'is_authenticated', False)):
        return 'anon'
    return f"user:{user.pk}"


def build_search_cache_key(
    *,
    query_normalized: str,
    market_country: Optional[str],
    category: str,
    geo_bucket: str,
    currency: Optional[str],
    policy_version: str,
    threshold_version: str = 'DX-SRCH-COV-1',
    ranking_version: str = 'DX-SRCH-RNK-1',
    filters: Optional[dict],
    sort_mode: str,
    page: int,
    page_size: int,
    include_sponsored: bool,
    user,
) -> str:
    rights_ver = get_search_rights_version()
    fitment_ver = str(getattr(settings, 'SEARCH_FITMENT_VERSION', FITMENT_VERSION_DEFAULT))
    auth_scope = resolve_auth_entitlement_scope(user)
    payload = {
        'q': query_normalized,
        'market': market_country or '',
        'category': category,
        'geo': geo_bucket,
        'currency': currency or '',
        'fitment_v': fitment_ver,
        'policy_v': policy_version,
        'thresh_v': threshold_version,
        'rank_v': ranking_version,
        'rights_v': rights_ver,
        'auth': auth_scope,
        'filters': filters or {},
        'sort': sort_mode,
        'page': page,
        'page_size': page_size,
        'sponsored': include_sponsored,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode('utf-8')).hexdigest()
    return f"dx_srch_v1:query:rv{rights_ver}:{digest}"


def get_ttl_for_category(category: str) -> int:
    cat = (category or 'ALL').upper()
    if cat in ('VEHICLES', 'PARTS', 'SPARE_PARTS', 'ACCESSORIES'):
        return int(getattr(settings, 'SEARCH_CACHE_TTL_INVENTORY_SECONDS', 30))
    if cat in ('WORKSHOPS', 'SERVICES'):
        return int(getattr(settings, 'SEARCH_CACHE_TTL_WORKSHOP_SECONDS', 60))
    return int(getattr(settings, 'SEARCH_CACHE_TTL_DEFAULT_SECONDS', 45))


def purge_expired_candidates_and_cache() -> dict:
    """Purges/suppresses expired DiscoveryCandidate & PartnerOfferRef entries and invalidates search cache."""
    from .models import DiscoveryCandidate, DiscoveryCandidateStatusChoices, PartnerOfferRef, PartnerOfferStatusChoices

    now = timezone.now()
    expired_cand_count = DiscoveryCandidate.objects.filter(
        expires_at__isnull=False,
        expires_at__lte=now,
    ).exclude(
        status__in=[DiscoveryCandidateStatusChoices.CONVERTED, DiscoveryCandidateStatusChoices.SUPPRESSED]
    ).update(status=DiscoveryCandidateStatusChoices.SUPPRESSED, observed_summary={'purged_on_expiry': True})

    expired_offer_count = PartnerOfferRef.objects.filter(
        valid_until__isnull=False,
        valid_until__lte=now,
    ).exclude(
        status=PartnerOfferStatusChoices.WITHDRAWN
    ).update(status=PartnerOfferStatusChoices.WITHDRAWN)

    rights_version = bump_search_rights_version() if (expired_cand_count or expired_offer_count) else get_search_rights_version()
    return {
        'expired_candidates_purged': expired_cand_count,
        'expired_offers_withdrawn': expired_offer_count,
        'rights_version': rights_version,
    }

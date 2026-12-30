"""Deterministic explainable organic ranking & VIN deduplication (DX-SRCH-001 §3.3, §12.1).

Commission rates, advertising spend, and referral fees are NEVER inputs to organic ranking.
"""

from decimal import Decimal
from math import asin, cos, radians, sin, sqrt
from typing import Dict, List, Optional, Tuple

from django.conf import settings

from .normalization import NormalizedSearchIntent, normalize_vin_or_code

DEFAULT_RANKING_WEIGHTS = {
    'version': 'DX-SRCH-RNK-1',
    'exact_relevance': 0.35,
    'location_fulfillment': 0.20,
    'availability_freshness': 0.20,
    'verification': 0.10,
    'total_cost': 0.10,
    'preferences': 0.05,
}


def get_ranking_weights() -> dict:
    configured = getattr(settings, 'SEARCH_V1_RANKING_WEIGHTS', None) or {}
    merged = dict(DEFAULT_RANKING_WEIGHTS)
    merged.update(configured)
    return merged


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Computes great-circle distance in km for user-requested radius filtering."""
    d_lat = radians(lat2 - lat1)
    d_lng = radians(lng2 - lng1)
    a = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lng / 2) ** 2
    return 6371.0 * 2 * asin(sqrt(a))


def score_part_candidate(
    part,
    *,
    intent: NormalizedSearchIntent,
    fitment_result: Optional[dict],
    is_verified_seller: bool,
) -> Tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    q = intent.normalized_query
    mpn_lower = (part.mpn or '').strip().lower()
    name_lower = (part.name or '').strip().lower()
    brand_lower = (part.brand or '').strip().lower()
    oem_text = ' '.join(str(x).lower() for x in (part.oem_numbers or []))

    if q and mpn_lower == q:
        score += 100
        reasons.append('EXACT_MPN_MATCH')
    elif q and q in oem_text:
        score += 90
        reasons.append('OEM_CROSS_REFERENCE_MATCH')
    elif q and mpn_lower.startswith(q):
        score += 60
        reasons.append('MPN_PREFIX_MATCH')
    elif q and name_lower == q:
        score += 50
        reasons.append('EXACT_NAME_MATCH')
    elif q and brand_lower == q:
        score += 40
        reasons.append('BRAND_MATCH')
    elif q and q in name_lower:
        score += 30
        reasons.append('DIRECT_TEXT_MATCH')
    elif q and q in brand_lower:
        score += 25
        reasons.append('BRAND_CONTAINS_MATCH')
    elif any(term in name_lower or term in brand_lower or term in mpn_lower or term in oem_text for term in intent.expanded_terms):
        score += 28
        reasons.append('SYNONYM_OR_TOKEN_MATCH')
    else:
        score += 15
        reasons.append('WEAK_DESCRIPTION_MATCH')

    if fitment_result:
        fit_status = fitment_result.get('status')
        if fit_status == 'VERIFIED':
            score += 25
            reasons.append('FITMENT_VERIFIED')
        elif fit_status == 'CONDITIONAL':
            score += 10
            reasons.append('FITMENT_CONDITIONAL')
        elif fit_status == 'SELLER_CLAIMED':
            score += 3
            reasons.append('FITMENT_SELLER_CLAIMED')
        elif fit_status == 'CONFLICT':
            score -= 50
            reasons.append('FITMENT_CONFLICT')
        else:
            reasons.append('FITMENT_UNKNOWN')

    if is_verified_seller:
        score += 10
        reasons.append('VERIFIED_SELLER')

    if part.stock_quantity > 0:
        score += 10
        reasons.append('IN_STOCK')
    else:
        score -= 20
        reasons.append('OUT_OF_STOCK')

    return score, reasons


def score_vehicle_candidate(
    vehicle,
    *,
    intent: NormalizedSearchIntent,
    is_verified_seller: bool,
    city_filter: Optional[str] = None,
) -> Tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    q = intent.normalized_query
    vin_norm = normalize_vin_or_code(vehicle.vin or '')
    reg_norm = normalize_vin_or_code(vehicle.registration_number or '')
    title_lower = (vehicle.title or '').strip().lower()
    make_lower = (vehicle.make.name if vehicle.make_id else '').strip().lower()
    model_lower = (vehicle.model.name if vehicle.model_id else '').strip().lower()

    if intent.vin_candidate and vin_norm == intent.vin_candidate:
        score += 120
        reasons.append('EXACT_VIN_MATCH')
    elif q and vin_norm == normalize_vin_or_code(q):
        score += 120
        reasons.append('EXACT_VIN_MATCH')
    elif q and reg_norm == normalize_vin_or_code(q) and reg_norm:
        score += 110
        reasons.append('EXACT_REGISTRATION_MATCH')
    elif q and q in title_lower:
        score += 45
        reasons.append('TITLE_MATCH')
    elif q and (q in make_lower or q in model_lower):
        score += 30
        reasons.append('MAKE_MODEL_MATCH')
    elif any(term in title_lower or term in make_lower or term in model_lower for term in intent.expanded_terms):
        score += 25
        reasons.append('TOKEN_MATCH')
    else:
        score += 5
        reasons.append('WEAK_DESCRIPTION_MATCH')

    if is_verified_seller:
        score += 10
        reasons.append('VERIFIED_SELLER')

    if city_filter and city_filter.lower() in (vehicle.location_city or '').lower():
        score += 15
        reasons.append('LOCAL_CITY_MATCH')

    if vehicle.availability_status == 'AVAILABLE':
        score += 10
        reasons.append('AVAILABLE_UNIT')

    return score, reasons


def evaluate_workshop_availability(workshop) -> Tuple[bool, str, Optional[str]]:
    """Checks workshop capacity and operating hours without guessing unknown availability."""
    if not workshop.is_accepting_bookings:
        return False, 'UNAVAILABLE', 'Workshop is currently not accepting bookings.'

    if workshop.bay_capacity is None or workshop.bay_capacity <= 0:
        return False, 'AVAILABILITY_UNKNOWN', 'Workshop bay capacity is unknown or unconfigured.'

    has_any_hours = getattr(workshop, 'has_any_hours', None)
    has_open_hours = getattr(workshop, 'has_open_hours', None)

    if has_any_hours is None or has_open_hours is None:
        hours_qs = list(workshop.operating_hours.all())
        has_any_hours = bool(hours_qs)
        has_open_hours = any(
            not h.is_closed and h.open_time is not None and h.close_time is not None
            for h in hours_qs
        )

    if not has_any_hours:
        return False, 'AVAILABILITY_UNKNOWN', 'Workshop operating hours are not configured; availability cannot be confirmed.'

    if not has_open_hours:
        return False, 'UNAVAILABLE', 'Workshop has no open operating hours configured.'

    return True, 'AVAILABLE_CONFIRMED', None


def score_workshop_candidate(
    workshop,
    *,
    intent: NormalizedSearchIntent,
    availability_confirmed: bool,
    city_filter: Optional[str] = None,
) -> Tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    q = intent.normalized_query
    name_lower = (workshop.business_name or workshop.organisation.name or '').strip().lower()
    city_lower = (workshop.city or '').strip().lower()
    desc_lower = (workshop.description or '').strip().lower()

    if q and name_lower == q:
        score += 60
        reasons.append('EXACT_WORKSHOP_NAME')
    elif q and q in name_lower:
        score += 40
        reasons.append('WORKSHOP_NAME_MATCH')
    elif any(term in name_lower or term in city_lower for term in intent.expanded_terms):
        score += 28
        reasons.append('WORKSHOP_TOKEN_MATCH')
    else:
        score += 20
        reasons.append('SERVICE_CATEGORY_OR_LOCAL_MATCH')

    if availability_confirmed:
        score += 15
        reasons.append('AVAILABILITY_CONFIRMED')
    else:
        reasons.append('AVAILABILITY_UNCONFIRMED')

    if workshop.is_verified:
        score += 10
        reasons.append('VERIFIED_WORKSHOP')

    if city_filter and city_filter.lower() in city_lower:
        score += 15
        reasons.append('LOCAL_CITY_MATCH')

    return score, reasons


def sort_ranked_items(items: List[dict], *, sort_mode: str) -> List[dict]:
    if sort_mode == 'price_asc':
        def _price_asc_key(item):
            raw_p = item.get('price')
            p = Decimal(str(raw_p)) if raw_p is not None else Decimal('999999999999')
            return (0 if raw_p is not None else 1, p, -item['organic_score'], item['id'])
        return sorted(items, key=_price_asc_key)

    if sort_mode == 'price_desc':
        def _price_desc_key(item):
            raw_p = item.get('price')
            p = Decimal(str(raw_p)) if raw_p is not None else Decimal('-1')
            return (0 if raw_p is not None else 1, -p, -item['organic_score'], item['id'])
        return sorted(items, key=_price_desc_key)

    if sort_mode == 'newest':
        return sorted(items, key=lambda x: (x.get('created_at') or '', x['id']), reverse=True)

    # Default 'relevance': strict organic score -> verified seller -> freshness -> deterministic id
    return sorted(
        items,
        key=lambda x: (
            x['organic_score'],
            1 if x.get('seller_verified') else 0,
            x.get('created_at') or '',
            x['id'],
        ),
        reverse=True,
    )


def score_partner_offer_candidate(offer, *, intent: NormalizedSearchIntent) -> Tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    q = intent.normalized_query
    mpn_lower = (offer.mpn or '').strip().lower()
    title_lower = (offer.title or '').strip().lower()
    brand_lower = (offer.brand or '').strip().lower()
    if q and mpn_lower == q:
        score += 95
        reasons.append('PARTNER_EXACT_MPN_MATCH')
    elif q and q in title_lower:
        score += 35
        reasons.append('PARTNER_TITLE_MATCH')
    elif any(term in title_lower or term in brand_lower or term in mpn_lower for term in intent.expanded_terms):
        score += 25
        reasons.append('PARTNER_TOKEN_MATCH')
    else:
        score += 10
        reasons.append('PARTNER_WEAK_MATCH')

    if offer.stock_quantity > 0:
        score += 10
        reasons.append('PARTNER_IN_STOCK')
    score += 5
    reasons.append('AUTHORIZED_PARTNER')
    return score, reasons


def score_fi_partner_candidate(partner, *, intent: NormalizedSearchIntent) -> Tuple[int, List[str]]:
    score = 20
    reasons = ['APPROVED_REGULATED_PRINCIPAL']
    q = intent.normalized_query
    name_lower = (partner.name or '').strip().lower()
    if q and q in name_lower:
        score += 25
        reasons.append('FI_PARTNER_NAME_MATCH')
    products_text = ' '.join(str(p).lower() for p in (partner.supported_products or []))
    if any(term in products_text for term in intent.expanded_terms):
        score += 20
        reasons.append('FI_PRODUCT_MATCH')
    return score, reasons

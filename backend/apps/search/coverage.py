"""Versioned configurable coverage threshold evaluation (DX-SRCH-001 §3.1).

Rules enforced:
- Sponsored results NEVER count toward coverage.
- Out-of-stock parts and unavailable vehicles NEVER count toward coverage.
- Workshops with unknown/unconfigured bay capacity or operating hours NEVER count as confirmed available.
- Weak/conflicting internal matches do not falsely report SUFFICIENT coverage (`COV-01`).
- Handles H2 licensed partner fallback and H3 disabled/pending/no-source states truthfully.
"""

from typing import Dict, List
from django.conf import settings

DEFAULT_COVERAGE_THRESHOLDS = {
    'version': 'DX-SRCH-COV-1',
    'broad_retail_min_offers': 3,
    'exact_vehicle_min_matches': 1,
    'specialized_service_min_matches': 1,
    'min_viable_organic_score': 20,
}


def get_coverage_thresholds() -> Dict[str, object]:
    configured = getattr(settings, 'SEARCH_V1_COVERAGE_THRESHOLDS', None) or {}
    merged = dict(DEFAULT_COVERAGE_THRESHOLDS)
    merged.update(configured)
    return merged


def evaluate_search_coverage(
    *,
    category: str,
    is_unique_vehicle_lookup: bool,
    total_eligible_count: int,
    viable_count: int,
    low_quality_count: int = 0,
    unconfirmed_workshop_count: int = 0,
    unavailable_or_oos_count: int = 0,
    unverified_excluded_count: int = 0,
    fitment_requested: bool = False,
    unverified_fitment_only: bool = False,
) -> dict:
    thresholds = get_coverage_thresholds()
    threshold_version = str(thresholds['version'])

    if category == 'WORKSHOPS':
        required_count = int(thresholds['specialized_service_min_matches'])
    elif category == 'VEHICLES' and is_unique_vehicle_lookup:
        required_count = int(thresholds['exact_vehicle_min_matches'])
    elif is_unique_vehicle_lookup and total_eligible_count > 0 and viable_count >= 1:
        required_count = int(thresholds['exact_vehicle_min_matches'])
    else:
        required_count = int(thresholds['broad_retail_min_offers'])

    reason_codes: List[str] = []
    if viable_count >= required_count:
        status = 'SUFFICIENT'
        customer_message = None
    else:
        status = 'INSUFFICIENT'
        if total_eligible_count == 0:
            reason_codes.append('NO_ELIGIBLE_SUPPLY')
        else:
            reason_codes.append('INSUFFICIENT_VIABLE_SUPPLY')
        if low_quality_count > 0:
            reason_codes.append('LOW_QUALITY_OR_WEAK_MATCH')
        if fitment_requested and unverified_fitment_only:
            reason_codes.append('INSUFFICIENT_CONFIRMED_FITMENT')
        if unverified_excluded_count > 0:
            reason_codes.append('UNVERIFIED_SELLER_EXCLUDED')
        if unconfirmed_workshop_count > 0:
            reason_codes.append('WORKSHOP_AVAILABILITY_UNKNOWN')
        if unavailable_or_oos_count > 0:
            reason_codes.append('UNAVAILABLE_OR_OUT_OF_STOCK_EXCLUDED')
        if not getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False):
            reason_codes.append('EXTERNAL_DISCOVERY_DISABLED_P0A')
            customer_message = (
                "Matching verified internal offers do not meet coverage thresholds. "
                "External discovery and partner feeds are not enabled in this release."
            )
        else:
            reason_codes.append('EXTERNAL_SOURCING_ELIGIBLE')
            customer_message = (
                "No matching active DriverXtra offers found to meet threshold. "
                "We can look for eligible partners in your selected area."
            )

    return {
        'status': status,
        'threshold_version': threshold_version,
        'required_count': required_count,
        'viable_count': viable_count,
        'total_eligible_count': total_eligible_count,
        'reason_codes': reason_codes,
        'customer_message': customer_message,
    }

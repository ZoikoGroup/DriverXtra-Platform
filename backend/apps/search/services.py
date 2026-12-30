"""Unified internal-first, licensed-fallback & async-discovery search service (DX-SRCH-001 H0–H3).

Enforces:
- H0 policy validation, hard filters before scoring, zero private PII leakage.
- H1 internal inventory across parts, vehicles, workshops, F&I (gated), fleet/B2B (dealer-gated), EV charging.
- H2 contracted partner feeds when SEARCH_H2_PARTNER_FEEDS_ENABLED is enabled.
- H3 bounded async SourcingRequest creation when SEARCH_EXTERNAL_DISCOVERY_ENABLED and consented.
- Scoped cache keys incorporating market, category, geo, currency, fitment, policy & rights versions.
- Degraded internal index error handling (OPS-01).
"""

import time
import uuid
from typing import Any, Dict, List, Optional

from django.conf import settings
from django.core.cache import cache
from django.db import DatabaseError
from django.db.models import Avg, Case, Count, Exists, IntegerField, OuterRef, Prefetch, Q, Subquery, TextField, Value, When
from django.db.models.functions import Cast
from rest_framework.exceptions import ValidationError as DRFValidationError

from apps.catalogue.models import FitmentTypeChoices, PartCompatibility
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.fitment import (
    FITMENT_STATUS_CONFLICT,
    FITMENT_STATUS_UNKNOWN,
    batch_evaluate_listings_fitment,
)
from apps.marketplace.models import (
    CampaignTypeChoices,
    PartConditionChoices,
    SparePartListing,
    VehicleListing,
)
from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
from apps.workshops.models import ReviewStatusChoices, WorkshopOperatingHours, WorkshopReview, WorkshopService

from .cache import (
    build_search_cache_key,
    get_geo_bucket,
    get_search_rights_version,
    get_ttl_for_category,
)
from .coverage import evaluate_search_coverage, get_coverage_thresholds
from .discovery_service import SourcingOrchestratorService
from .models import SearchIntentLog
from .normalization import NormalizedSearchIntent, normalize_search_query, normalize_vin_or_code
from .observability import emit_search_outbox_event, record_metric, record_search_latency
from .policy import (
    SearchPolicyDecision,
    eligible_fi_partners_queryset,
    eligible_fleet_b2b_queryset,
    eligible_partner_offers_queryset,
    eligible_parts_queryset,
    eligible_vehicles_queryset,
    eligible_workshops_queryset,
    evaluate_search_policy,
    is_sponsored_candidate_safe_and_eligible,
    resolve_listing_verified_status,
)
from .ranking import (
    evaluate_workshop_availability,
    get_ranking_weights,
    haversine_km,
    score_fi_partner_candidate,
    score_part_candidate,
    score_partner_offer_candidate,
    score_vehicle_candidate,
    score_workshop_candidate,
    sort_ranked_items,
)
from .serializers import (
    serialize_fi_partner_result,
    serialize_part_result,
    serialize_partner_offer_result,
    serialize_vehicle_result,
    serialize_workshop_result,
)


def _normalize_category_bucket(category: str) -> str:
    cat = (category or 'ALL').strip().upper()
    if cat in ('PARTS', 'SPARE_PARTS', 'ACCESSORIES'):
        return 'PARTS'
    if cat == 'VEHICLES':
        return 'VEHICLES'
    if cat in ('WORKSHOPS', 'SERVICES'):
        return 'WORKSHOPS'
    if cat == 'FINANCE_INSURANCE':
        return 'FINANCE_INSURANCE'
    if cat == 'FLEET_B2B':
        return 'FLEET_B2B'
    if cat == 'EV_CHARGING':
        return 'EV_CHARGING'
    return 'ALL'


def _build_part_search_predicate(intent: NormalizedSearchIntent) -> Q:
    q_obj = Q()
    for term in intent.expanded_terms:
        q_obj |= (
            Q(name__icontains=term)
            | Q(brand__icontains=term)
            | Q(mpn__icontains=term)
            | Q(description__icontains=term)
            | Q(oem_text__icontains=term)
            | Q(category__name__icontains=term)
        )
    return q_obj


def _build_vehicle_search_predicate(intent: NormalizedSearchIntent) -> Q:
    q_obj = Q()
    if intent.vin_candidate:
        q_obj |= Q(vin__iexact=intent.vin_candidate)
    for term in intent.expanded_terms:
        q_obj |= (
            Q(title__icontains=term)
            | Q(make__name__icontains=term)
            | Q(model__name__icontains=term)
            | Q(description__icontains=term)
            | Q(registration_number__iexact=term)
            | Q(vin__iexact=term)
        )
    return q_obj


def _build_workshop_search_predicate(intent: NormalizedSearchIntent) -> Q:
    q_obj = Q()
    service_q = Q()
    for term in intent.expanded_terms:
        q_obj |= (
            Q(business_name__icontains=term)
            | Q(organisation__name__icontains=term)
            | Q(city__icontains=term)
            | Q(description__icontains=term)
        )
        service_q |= Q(name__icontains=term) | Q(category__name__icontains=term)

    matching_service = WorkshopService.objects.filter(
        workshop_id=OuterRef('pk'),
        is_active=True,
    ).filter(service_q)
    return q_obj | Q(Exists(matching_service))


def _apply_part_db_filters_and_order(
    qs,
    *,
    intent: NormalizedSearchIntent,
    policy: SearchPolicyDecision,
    filters: dict,
    sort_mode: str,
):
    qs = qs.annotate(oem_text=Cast('oem_numbers', output_field=TextField()))
    qs = qs.filter(_build_part_search_predicate(intent))

    brand = (filters.get('brand') or '').strip()
    if brand:
        qs = qs.filter(brand__iexact=brand)

    condition_param = (filters.get('condition') or '').strip()
    if condition_param:
        valid_conds = set(PartConditionChoices.values)
        raw_conds = [c.strip().upper() for c in condition_param.split(',') if c.strip()]
        if not raw_conds or any(c not in valid_conds for c in raw_conds):
            raise DRFValidationError({'condition': 'Invalid condition filter.'})
        qs = qs.filter(condition__in=raw_conds)

    if filters.get('price_min') is not None:
        qs = qs.filter(price__gte=filters['price_min'])
    if filters.get('price_max') is not None:
        qs = qs.filter(price__lte=filters['price_max'])

    if policy.fits_only:
        if policy.fits_vehicle_no_variant or policy.target_variant is None:
            qs = qs.none()
        else:
            compat_match = PartCompatibility.objects.filter(
                part_id=OuterRef('catalogue_part_id'),
                vehicle_variant_id=policy.target_variant.id,
                fitment_type__in=[FitmentTypeChoices.CONFIRMED_FIT, FitmentTypeChoices.CONDITIONAL_FIT],
            )
            any_compat = PartCompatibility.objects.filter(
                part_id=OuterRef('catalogue_part_id'),
                vehicle_variant_id=policy.target_variant.id,
            )
            qs = qs.filter(
                Q(catalogue_part__isnull=False)
                & (Q(Exists(compat_match)) | (Q(catalogue_part__is_universal=True) & ~Q(Exists(any_compat))))
            )

    # DB organic score annotation matching Python ranking 1:1 (commission never used)
    q = intent.normalized_query
    synonym_q = Q()
    for term in intent.expanded_terms:
        synonym_q |= Q(name__icontains=term) | Q(brand__icontains=term) | Q(mpn__icontains=term) | Q(oem_text__icontains=term)

    db_relevance = Case(
        When(mpn__iexact=q, then=Value(100)),
        When(oem_text__icontains=q, then=Value(90)),
        When(mpn__istartswith=q, then=Value(60)),
        When(name__iexact=q, then=Value(50)),
        When(brand__iexact=q, then=Value(40)),
        When(name__icontains=q, then=Value(30)),
        When(brand__icontains=q, then=Value(25)),
        When(synonym_q, then=Value(28)),
        default=Value(15),
        output_field=IntegerField(),
    )
    is_verified_int = Case(
        When(Q(organisation__isnull=False, has_org_approved_app=True) | Q(organisation__isnull=True, has_user_approved_app=True), then=Value(1)),
        default=Value(0),
        output_field=IntegerField(),
    )
    verified_bonus = Case(
        When(Q(organisation__isnull=False, has_org_approved_app=True) | Q(organisation__isnull=True, has_user_approved_app=True), then=Value(10)),
        default=Value(0),
        output_field=IntegerField(),
    )
    stock_bonus = Case(
        When(stock_quantity__gt=0, then=Value(10)),
        default=Value(-20),
        output_field=IntegerField(),
    )

    if policy.fits_vehicle_id and policy.target_variant is not None:
        v_id = policy.target_variant.id
        confirmed_sq = PartCompatibility.objects.filter(
            part_id=OuterRef('catalogue_part_id'),
            vehicle_variant_id=v_id,
            fitment_type=FitmentTypeChoices.CONFIRMED_FIT,
        )
        cond_sq = PartCompatibility.objects.filter(
            part_id=OuterRef('catalogue_part_id'),
            vehicle_variant_id=v_id,
            fitment_type=FitmentTypeChoices.CONDITIONAL_FIT,
        )
        conflict_sq = PartCompatibility.objects.filter(
            part_id=OuterRef('catalogue_part_id'),
            vehicle_variant_id=v_id,
            fitment_type=FitmentTypeChoices.DOES_NOT_FIT,
        )
        any_compat_sq = PartCompatibility.objects.filter(
            part_id=OuterRef('catalogue_part_id'),
            vehicle_variant_id=v_id,
        )
        seller_claimed_sq = SparePartListing.compatible_variants.through.objects.filter(
            sparepartlisting_id=OuterRef('pk'),
            vehiclevariant_id=v_id,
        )
        fitment_bonus = Case(
            When(Q(catalogue_part__isnull=False) & Exists(confirmed_sq), then=Value(25)),
            When(Q(catalogue_part__isnull=False) & Exists(cond_sq), then=Value(10)),
            When(Q(catalogue_part__isnull=False) & Exists(conflict_sq), then=Value(-50)),
            When(Q(catalogue_part__isnull=False, catalogue_part__is_universal=True) & ~Exists(any_compat_sq), then=Value(10)),
            When(Exists(seller_claimed_sq), then=Value(3)),
            default=Value(0),
            output_field=IntegerField(),
        )
    else:
        fitment_bonus = Value(0, output_field=IntegerField())

    qs = qs.annotate(
        db_relevance=db_relevance,
        is_verified_int=is_verified_int,
        db_organic_score=db_relevance + verified_bonus + stock_bonus + fitment_bonus,
    )

    if sort_mode == 'price_asc':
        qs = qs.order_by('price', '-db_organic_score', 'id')
    elif sort_mode == 'price_desc':
        qs = qs.order_by('-price', '-db_organic_score', 'id')
    elif sort_mode == 'newest':
        qs = qs.order_by('-created_at', '-id')
    else:
        qs = qs.order_by('-db_organic_score', '-is_verified_int', '-created_at', '-id')

    return qs.distinct()


def _apply_vehicle_db_filters_and_order(
    qs,
    *,
    intent: NormalizedSearchIntent,
    policy: SearchPolicyDecision,
    filters: dict,
    sort_mode: str,
):
    qs = qs.filter(_build_vehicle_search_predicate(intent))

    make = (filters.get('make') or '').strip()
    if make:
        qs = qs.filter(make__name__iexact=make)

    model = (filters.get('model') or '').strip()
    if model:
        qs = qs.filter(model__name__iexact=model)

    if filters.get('year') is not None:
        qs = qs.filter(year=filters['year'])
    if filters.get('price_min') is not None:
        qs = qs.filter(price__gte=filters['price_min'])
    if filters.get('price_max') is not None:
        qs = qs.filter(price__lte=filters['price_max'])

    q = intent.normalized_query
    vin_exact = intent.vin_candidate or normalize_vin_or_code(q)
    db_relevance = Case(
        When(vin__iexact=vin_exact, then=Value(120)),
        When(registration_number__iexact=vin_exact, then=Value(110)),
        When(title__icontains=q, then=Value(45)),
        When(make__name__icontains=q, then=Value(30)),
        When(model__name__icontains=q, then=Value(30)),
        default=Value(10),
        output_field=IntegerField(),
    )
    is_verified_int = Case(
        When(Q(organisation__isnull=False, has_org_approved_app=True) | Q(organisation__isnull=True, has_user_approved_app=True), then=Value(1)),
        default=Value(0),
        output_field=IntegerField(),
    )
    verified_bonus = Case(
        When(Q(organisation__isnull=False, has_org_approved_app=True) | Q(organisation__isnull=True, has_user_approved_app=True), then=Value(10)),
        default=Value(0),
        output_field=IntegerField(),
    )
    city_bonus = (
        Case(When(location_city__icontains=policy.city, then=Value(15)), default=Value(0), output_field=IntegerField())
        if policy.city else Value(0, output_field=IntegerField())
    )
    available_bonus = Case(
        When(availability_status='AVAILABLE', then=Value(10)),
        default=Value(0),
        output_field=IntegerField(),
    )

    qs = qs.annotate(
        db_relevance=db_relevance,
        is_verified_int=is_verified_int,
        db_organic_score=db_relevance + verified_bonus + city_bonus + available_bonus,
    )

    if sort_mode == 'price_asc':
        qs = qs.order_by('price', '-db_organic_score', 'id')
    elif sort_mode == 'price_desc':
        qs = qs.order_by('-price', '-db_organic_score', 'id')
    elif sort_mode == 'newest':
        qs = qs.order_by('-created_at', '-id')
    else:
        qs = qs.order_by('-db_organic_score', '-is_verified_int', '-created_at', '-id')

    return qs.distinct()


def _deduplicate_vehicle_queryset_by_vin(v_qs):
    """Deduplicates VIN-equivalent vehicles across the entire filtered set before counting or slicing."""
    vin_rows = list(
        v_qs.exclude(vin='')
        .order_by('-db_organic_score', '-is_verified_int', '-created_at', '-id')
        .values_list('id', 'vin')
    )
    seen_vins = set()
    dup_ids = []
    for vid, raw_vin in vin_rows:
        vin_key = normalize_vin_or_code(raw_vin or '')
        if vin_key:
            if vin_key in seen_vins:
                dup_ids.append(vid)
            else:
                seen_vins.add(vin_key)
    if dup_ids:
        return v_qs.exclude(id__in=dup_ids)
    return v_qs


def _apply_workshop_db_filters_and_order(
    qs,
    *,
    intent: NormalizedSearchIntent,
    policy: SearchPolicyDecision,
    filters: dict,
    sort_mode: str,
):
    qs = qs.filter(_build_workshop_search_predicate(intent))
    if filters.get('accepting_only'):
        qs = qs.filter(is_accepting_bookings=True)

    avg_sq = (
        WorkshopReview.objects.filter(
            workshop_id=OuterRef('pk'),
            status=ReviewStatusChoices.APPROVED,
        )
        .order_by()
        .values('workshop_id')
        .annotate(val=Avg('rating'))
        .values('val')[:1]
    )
    count_sq = (
        WorkshopReview.objects.filter(
            workshop_id=OuterRef('pk'),
            status=ReviewStatusChoices.APPROVED,
        )
        .order_by()
        .values('workshop_id')
        .annotate(val=Count('id'))
        .values('val')[:1]
    )
    any_hours = WorkshopOperatingHours.objects.filter(workshop_id=OuterRef('pk'))
    open_hours = WorkshopOperatingHours.objects.filter(
        workshop_id=OuterRef('pk'),
        is_closed=False,
        open_time__isnull=False,
        close_time__isnull=False,
    )

    qs = qs.annotate(
        avg_rating=Subquery(avg_sq),
        total_reviews=Subquery(count_sq),
        has_any_hours=Exists(any_hours),
        has_open_hours=Exists(open_hours),
    )

    q = intent.normalized_query
    db_relevance = Case(
        When(business_name__iexact=q, then=Value(60)),
        When(business_name__icontains=q, then=Value(40)),
        When(organisation__name__icontains=q, then=Value(28)),
        When(city__icontains=q, then=Value(28)),
        default=Value(20),
        output_field=IntegerField(),
    )
    avail_bonus = Case(
        When(
            is_accepting_bookings=True,
            bay_capacity__gt=0,
            has_any_hours=True,
            has_open_hours=True,
            then=Value(15),
        ),
        default=Value(0),
        output_field=IntegerField(),
    )
    city_bonus = (
        Case(When(city__icontains=policy.city, then=Value(15)), default=Value(0), output_field=IntegerField())
        if policy.city else Value(0, output_field=IntegerField())
    )
    is_verified_int = Value(1, output_field=IntegerField())
    qs = qs.annotate(
        db_relevance=db_relevance,
        is_verified_int=is_verified_int,
        db_organic_score=db_relevance + avail_bonus + Value(10, output_field=IntegerField()) + city_bonus,
    )

    if sort_mode == 'newest':
        qs = qs.order_by('-created_at', '-id')
    elif sort_mode in ('price_asc', 'price_desc'):
        qs = qs.order_by('-db_organic_score', 'id')
    else:
        qs = qs.order_by('-db_organic_score', '-is_verified_int', '-created_at', '-id')

    return qs


def _count_viable_parts_db(parts_qs, *, policy: SearchPolicyDecision, intent: NormalizedSearchIntent, min_score: int) -> tuple[int, int, int, int, int]:
    """Counts viable, oos, weak, and unverified-seller offers in O(1) SQL aggregate queries.

    Unverified sellers (is_verified_int == 0) stay visible in search results but are
    excluded from coverage counts.
    """
    total = parts_qs.count()
    if total == 0:
        return 0, 0, 0, 0, 0

    in_stock_qs = parts_qs.filter(stock_quantity__gt=0)
    oos_count = parts_qs.filter(stock_quantity__lte=0).count()
    verified_in_stock_qs = in_stock_qs.filter(is_verified_int=1)
    unverified_in_stock_count = in_stock_qs.filter(is_verified_int=0).count()

    # If fitment was requested, require verified seller AND non-conflict confirmed/conditional fitment
    if policy.fits_vehicle_id:
        if policy.fits_vehicle_no_variant or policy.target_variant is None:
            return total, 0, total, oos_count, unverified_in_stock_count
        compat_good = PartCompatibility.objects.filter(
            part_id=OuterRef('catalogue_part_id'),
            vehicle_variant_id=policy.target_variant.id,
            fitment_type__in=[FitmentTypeChoices.CONFIRMED_FIT, FitmentTypeChoices.CONDITIONAL_FIT],
        )
        viable_qs = verified_in_stock_qs.filter(catalogue_part__isnull=False).filter(Exists(compat_good))
        viable_count = viable_qs.count()
        unverified_fitted = in_stock_qs.filter(is_verified_int=0, catalogue_part__isnull=False).filter(Exists(compat_good)).count()
        weak_count = max(0, verified_in_stock_qs.count() - viable_count)
        return total, viable_count, weak_count, oos_count, unverified_fitted

    viable_qs = verified_in_stock_qs.filter(db_relevance__gte=min_score)
    viable_count = viable_qs.count()
    unverified_relevant = in_stock_qs.filter(is_verified_int=0, db_relevance__gte=min_score).count()
    weak_count = max(0, verified_in_stock_qs.count() - viable_count)
    return total, viable_count, weak_count, oos_count, unverified_relevant


def _fetch_safe_sponsored_results(
    *,
    category_bucket: str,
    policy: SearchPolicyDecision,
    intent: NormalizedSearchIntent,
    limit: int = 2,
) -> List[dict]:
    if not policy.market_country:
        return []
    if policy.destination_country and policy.destination_country != policy.market_country:
        return []

    types_to_fetch = []
    if category_bucket in ('ALL', 'PARTS'):
        types_to_fetch.append(CampaignTypeChoices.SPARE_PARTS)
    if category_bucket in ('ALL', 'VEHICLES'):
        types_to_fetch.append(CampaignTypeChoices.VEHICLES)

    safe_items: List[dict] = []
    seen_ids = set()

    for c_type in types_to_fetch:
        # Read-only fetch from existing service (does not increment impressions)
        entries = AdvertisingCampaignService.get_sponsored_feed(
            campaign_type=c_type,
            target_country=policy.market_country,
            limit=limit * 3,
        )
        for entry in entries:
            if len(safe_items) >= limit:
                break
            if not is_sponsored_candidate_safe_and_eligible(entry, policy):
                continue

            if c_type == CampaignTypeChoices.VEHICLES:
                v = entry.vehicle_listing
                if v.id in seen_ids:
                    continue
                is_ver = resolve_listing_verified_status(v)
                seen_ids.add(v.id)
                item = serialize_vehicle_result(
                    v,
                    is_verified_seller=is_ver,
                    organic_score=0,
                    ranking_reasons=['SPONSORED_SLOT'],
                    is_sponsored=True,
                    presentment_country=policy.presentment_country,
                )
                item['sponsored_listing_id'] = str(entry.id)
                item['campaign_id'] = str(entry.campaign_id)
                safe_items.append(item)
            elif c_type == CampaignTypeChoices.SPARE_PARTS:
                p = entry.part_listing
                if p.id in seen_ids:
                    continue
                # Enforce fitment conflict and fits_only gates on sponsored parts too
                fitment_res = None
                if policy.fits_vehicle_id:
                    if policy.fits_vehicle_no_variant or not policy.target_variant:
                        if policy.fits_only:
                            continue
                        fitment_res = {'status': FITMENT_STATUS_UNKNOWN, 'qualifications': 'Vehicle not linked to catalogue.', 'source': 'NONE'}
                    else:
                        eval_map = batch_evaluate_listings_fitment([p], policy.target_variant)
                        fitment_res = eval_map.get(p.id)
                        if fitment_res and fitment_res.get('status') == FITMENT_STATUS_CONFLICT:
                            continue
                        if policy.fits_only and (not fitment_res or fitment_res.get('status') not in ('VERIFIED', 'CONDITIONAL')):
                            continue
                seen_ids.add(p.id)
                is_ver = resolve_listing_verified_status(p)
                item = serialize_part_result(
                    p,
                    is_verified_seller=is_ver,
                    fitment_result=fitment_res,
                    organic_score=0,
                    ranking_reasons=['SPONSORED_SLOT'],
                    is_sponsored=True,
                    presentment_country=policy.presentment_country,
                )
                item['sponsored_listing_id'] = str(entry.id)
                item['campaign_id'] = str(entry.campaign_id)
                safe_items.append(item)

    return safe_items


def _query_h2_licensed_partner_offers(
    *,
    category_bucket: str,
    policy: SearchPolicyDecision,
    intent: NormalizedSearchIntent,
    offset: int = 0,
    limit: int = 10,
) -> List[dict]:
    """Queries H2 contracted PartnerOfferRef supply if SEARCH_H2_PARTNER_FEEDS_ENABLED is True."""
    if not getattr(settings, 'SEARCH_H2_PARTNER_FEEDS_ENABLED', False):
        return []
    qs = eligible_partner_offers_queryset(policy)
    if category_bucket not in ('ALL', 'PARTS', 'VEHICLES', 'WORKSHOPS', 'EV_CHARGING'):
        return []
    if category_bucket != 'ALL':
        qs = qs.filter(category=category_bucket)

    q_obj = Q()
    for term in intent.expanded_terms:
        q_obj |= Q(title__icontains=term) | Q(brand__icontains=term) | Q(mpn__icontains=term)
    if q_obj:
        qs = qs.filter(q_obj)

    if policy.city:
        qs = qs.filter(Q(city='') | Q(city__icontains=policy.city))

    offers = list(qs[offset:offset + limit])
    items: List[dict] = []
    for offer in offers:
        score, reasons = score_partner_offer_candidate(offer, intent=intent)
        items.append(
            serialize_partner_offer_result(
                offer,
                organic_score=score,
                ranking_reasons=reasons,
            )
        )
    if items:
        record_metric('licensed_fallback_used')
    return items


def execute_internal_search(*, validated_data: dict, user) -> Dict[str, Any]:
    """Runs the H0 -> H1 -> optional H2 -> optional H3 search pipeline and returns §11.1 / §11.2 payload."""
    t_start = time.perf_counter()
    record_metric('search_requests_total')

    search_id = f"srch_{uuid.uuid4().hex[:16]}"
    raw_category = (validated_data.get('category') or 'ALL').strip().upper()
    category_bucket = _normalize_category_bucket(raw_category)
    sort_mode = (validated_data.get('sort') or 'relevance').strip().lower()
    page = int(validated_data.get('page', 1))
    page_size = int(validated_data.get('page_size', 20))
    offset = (page - 1) * page_size
    filters = validated_data.get('filters') or {}
    include_sponsored = bool(validated_data.get('include_sponsored', True))

    # H0: Policy validation & normalization
    policy = evaluate_search_policy(validated_data=validated_data, user=user)
    intent = normalize_search_query(validated_data['query'], category=category_bucket)
    thresholds = get_coverage_thresholds()
    min_viable_score = int(thresholds['min_viable_organic_score'])
    weights_cfg = get_ranking_weights()

    loc_raw = validated_data.get('location') or {}
    geo_bucket = get_geo_bucket(loc_raw)
    cache_enabled = bool(getattr(settings, 'SEARCH_V1_CACHE_ENABLED', False)) and not policy.customer_consent_external_sourcing
    cache_filters = dict(filters) if isinstance(filters, dict) else {}
    if policy.presentment_country:
        cache_filters['_presentment_country'] = policy.presentment_country
    cache_key = build_search_cache_key(
        query_normalized=intent.normalized_query,
        market_country=policy.market_country,
        category=category_bucket,
        geo_bucket=geo_bucket,
        currency=policy.requested_currency or policy.expected_currency,
        policy_version=policy.policy_version,
        threshold_version=str(thresholds['version']),
        ranking_version=str(weights_cfg.get('version', 'DX-SRCH-RNK-1')),
        filters=cache_filters,
        sort_mode=sort_mode,
        page=page,
        page_size=page_size,
        include_sponsored=include_sponsored,
        user=user,
    )
    if cache_enabled:
        cached_payload = cache.get(cache_key)
        if cached_payload is not None:
            record_metric('search_cache_hits')
            try:
                cov = cached_payload.get('coverage') or {}
                SearchIntentLog.objects.create(
                    search_id=f"srch_{uuid.uuid4().hex[:16]}",
                    user=user if (user and getattr(user, 'is_authenticated', False)) else None,
                    raw_query=intent.raw_query,
                    query_normalized={
                        'normalized_query': intent.normalized_query,
                        'expanded_terms': list(intent.expanded_terms),
                        'synonym_version': intent.synonym_version,
                    },
                    category=category_bucket,
                    locale=policy.locale,
                    origin_market=policy.market_country or '',
                    destination_market=policy.destination_country or '',
                    geo_scope={'city': policy.city or '', 'postcode': policy.postcode or '', 'geohash': policy.geohash or '', 'radius_km': policy.radius_km},
                    vehicle_fitment_key=policy.fits_vehicle_id or '',
                    filters={'in_stock': policy.in_stock_only, 'fits_only': policy.fits_only},
                    policy_version=policy.policy_version,
                    threshold_version=str(cov.get('threshold_version', thresholds['version'])),
                    coverage_status=str(cov.get('status', 'SUFFICIENT')),
                    coverage_snapshot=cov,
                    external_allowed=bool(getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False)),
                )
            except DatabaseError:
                record_metric('search_degraded_count')
            record_search_latency((time.perf_counter() - t_start) * 1000.0)
            return cached_payload

    total_eligible = 0
    viable_total = 0
    low_quality_total = 0
    unconfirmed_ws_total = 0
    oos_or_unavail_total = 0
    unverified_excluded_total = 0
    all_fitment_unverified = False

    part_items: List[dict] = []
    vehicle_items: List[dict] = []
    workshop_items: List[dict] = []
    fi_items: List[dict] = []
    fleet_items: List[dict] = []
    partner_items: List[dict] = []

    slice_end = offset + page_size
    slice_start = offset if category_bucket != 'ALL' else 0
    degraded_internal_error: Optional[str] = None

    try:
        # H1-Parts
        if category_bucket in ('ALL', 'PARTS'):
            p_qs = eligible_parts_queryset(policy).select_related(
                'category',
                'seller',
                'organisation',
                'organisation__workshop_profile',
                'catalogue_part',
            ).prefetch_related(
                'compatible_variants',
                Prefetch(
                    'seller__seller_applications',
                    queryset=SellerApplication.objects.filter(status=SellerApplicationStatusChoices.APPROVED).order_by('-created_at'),
                    to_attr='_prefetched_approved_seller_apps',
                ),
            )
            p_qs = _apply_part_db_filters_and_order(
                p_qs,
                intent=intent,
                policy=policy,
                filters=filters,
                sort_mode=sort_mode,
            )
            p_total, p_viable, p_weak, p_oos, p_unverified = _count_viable_parts_db(
                p_qs,
                policy=policy,
                intent=intent,
                min_score=min_viable_score,
            )
            total_eligible += p_total
            viable_total += p_viable
            low_quality_total += p_weak
            oos_or_unavail_total += p_oos
            unverified_excluded_total += p_unverified
            if policy.fits_vehicle_id and p_total > 0 and p_viable == 0:
                all_fitment_unverified = True

            page_parts = list(p_qs[slice_start:slice_end])
            fitment_map = {}
            if policy.fits_vehicle_id and policy.target_variant and page_parts:
                fitment_map = batch_evaluate_listings_fitment(page_parts, policy.target_variant)

            for p in page_parts:
                if policy.fits_vehicle_id:
                    if policy.fits_vehicle_no_variant or not policy.target_variant:
                        fit_res = {
                            'status': FITMENT_STATUS_UNKNOWN,
                            'qualifications': 'Vehicle not linked to catalogue.',
                            'source': 'NONE',
                        }
                    else:
                        fit_res = fitment_map.get(p.id)
                else:
                    fit_res = None

                is_ver = resolve_listing_verified_status(p)
                score, reasons = score_part_candidate(
                    p,
                    intent=intent,
                    fitment_result=fit_res,
                    is_verified_seller=is_ver,
                )
                part_items.append(
                    serialize_part_result(
                        p,
                        is_verified_seller=is_ver,
                        fitment_result=fit_res,
                        organic_score=score,
                        ranking_reasons=reasons,
                        presentment_country=policy.presentment_country,
                    )
                )

        # H1-Vehicles
        if category_bucket in ('ALL', 'VEHICLES'):
            v_qs = eligible_vehicles_queryset(policy).select_related(
                'make',
                'model',
                'variant',
                'seller',
                'organisation',
            )
            v_qs = _apply_vehicle_db_filters_and_order(
                v_qs,
                intent=intent,
                policy=policy,
                filters=filters,
                sort_mode=sort_mode,
            )
            v_qs = _deduplicate_vehicle_queryset_by_vin(v_qs)
            v_total = v_qs.count()
            total_eligible += v_total

            page_vehicles = list(v_qs[slice_start:slice_end])
            for v in page_vehicles:
                is_ver = resolve_listing_verified_status(v)
                score, reasons = score_vehicle_candidate(
                    v,
                    intent=intent,
                    is_verified_seller=is_ver,
                    city_filter=policy.city,
                )
                vehicle_items.append(
                    serialize_vehicle_result(
                        v,
                        is_verified_seller=is_ver,
                        organic_score=score,
                        ranking_reasons=reasons,
                        presentment_country=policy.presentment_country,
                    )
                )

            v_viable = v_qs.filter(is_verified_int=1, db_relevance__gte=min_viable_score).count()
            v_unverified = v_qs.filter(is_verified_int=0, db_relevance__gte=min_viable_score).count()
            v_verified_total = v_qs.filter(is_verified_int=1).count()
            viable_total += v_viable
            unverified_excluded_total += v_unverified
            low_quality_total += max(0, v_verified_total - v_viable)

        # H1-Workshops
        if category_bucket in ('ALL', 'WORKSHOPS'):
            w_qs = eligible_workshops_queryset(policy).select_related('organisation').prefetch_related(
                Prefetch('services', queryset=WorkshopService.objects.filter(is_active=True).order_by('name'))
            )
            w_qs = _apply_workshop_db_filters_and_order(
                w_qs,
                intent=intent,
                policy=policy,
                filters=filters,
                sort_mode=sort_mode,
            )
            has_radius_filter = (
                policy.radius_km is not None
                and policy.lat is not None
                and policy.lng is not None
            )
            if has_radius_filter:
                # Filter out-of-radius workshops BEFORE computing totals and slicing pagination
                all_ws = list(w_qs)
                in_radius_ws = []
                w_confirmed = 0
                for w in all_ws:
                    if getattr(w, 'latitude', None) is not None and getattr(w, 'longitude', None) is not None:
                        dist = haversine_km(policy.lat, policy.lng, float(w.latitude), float(w.longitude))
                        if dist > policy.radius_km:
                            continue
                    in_radius_ws.append(w)
                    if bool(getattr(w, 'is_accepting_bookings', False) and int(getattr(w, 'bay_capacity', 0) or 0) > 0 and getattr(w, 'has_any_hours', False) and getattr(w, 'has_open_hours', False)):
                        w_confirmed += 1
                w_total = len(in_radius_ws)
                w_unconfirmed = max(0, w_total - w_confirmed)
                page_workshops = in_radius_ws[slice_start:slice_end]
            else:
                w_total = w_qs.count()
                w_confirmed = w_qs.filter(
                    is_accepting_bookings=True,
                    bay_capacity__gt=0,
                    has_any_hours=True,
                    has_open_hours=True,
                ).count()
                w_unconfirmed = max(0, w_total - w_confirmed)
                page_workshops = list(w_qs[slice_start:slice_end])

            total_eligible += w_total
            viable_total += w_confirmed
            unconfirmed_ws_total += w_unconfirmed

            for w in page_workshops:
                avail_ok, avail_status, avail_note = evaluate_workshop_availability(w)
                score, reasons = score_workshop_candidate(
                    w,
                    intent=intent,
                    availability_confirmed=avail_ok,
                    city_filter=policy.city,
                )
                workshop_items.append(
                    serialize_workshop_result(
                        w,
                        availability_confirmed=avail_ok,
                        availability_status=avail_status,
                        availability_note=avail_note,
                        organic_score=score,
                        ranking_reasons=reasons,
                        presentment_country=policy.presentment_country,
                    )
                )

        # H1-Finance & Insurance (gated by active market & approved principals; zero personalized rate invention)
        if category_bucket == 'FINANCE_INSURANCE' and policy.market_country:
            fi_qs = eligible_fi_partners_queryset(policy).select_related('organisation')
            q_fi = Q()
            for term in intent.expanded_terms:
                q_fi |= Q(name__icontains=term) | Q(partner_type__icontains=term)
            if q_fi:
                fi_qs = fi_qs.filter(q_fi)
            matched_fi = [p for p in fi_qs if p.can_receive_referrals(country_code=policy.market_country)]
            total_eligible += len(matched_fi)
            viable_total += len(matched_fi)
            for p in matched_fi[slice_start:slice_end]:
                score, reasons = score_fi_partner_candidate(p, intent=intent)
                fi_items.append(
                    serialize_fi_partner_result(
                        p,
                        market_country=policy.market_country,
                        organic_score=score,
                        ranking_reasons=reasons,
                    )
                )

        # H1-Fleet / B2B Wholesale (strict dealer-org scoping; prevents cross-org private lot reads PUB-08)
        if category_bucket == 'FLEET_B2B':
            f_qs = eligible_fleet_b2b_queryset(policy, user).select_related('make', 'model', 'variant', 'seller', 'organisation')
            f_qs = _apply_vehicle_db_filters_and_order(
                f_qs,
                intent=intent,
                policy=policy,
                filters=filters,
                sort_mode=sort_mode,
            )
            f_qs = _deduplicate_vehicle_queryset_by_vin(f_qs)
            f_total = f_qs.count()
            total_eligible += f_total
            viable_total += f_qs.filter(is_verified_int=1, db_relevance__gte=min_viable_score).count()
            for fv in list(f_qs[slice_start:slice_end]):
                is_ver = resolve_listing_verified_status(fv)
                score, reasons = score_vehicle_candidate(fv, intent=intent, is_verified_seller=is_ver, city_filter=policy.city)
                item = serialize_vehicle_result(fv, is_verified_seller=is_ver, organic_score=score, ranking_reasons=reasons + ['B2B_DEALER_SCOPED'])
                item['result_type'] = 'FLEET_B2B_VEHICLE'
                fleet_items.append(item)
    except DatabaseError:
        record_metric('search_degraded_count')
        degraded_internal_error = 'INTERNAL_INDEX_UNAVAILABLE'
        record_search_latency((time.perf_counter() - t_start) * 1000.0)
        return {
            'search_id': search_id,
            'stage': 'DEGRADED',
            'degraded': True,
            'degraded_reason': degraded_internal_error,
            'customer_message': 'Internal search index is temporarily unavailable. Please try again shortly.',
            'query_normalized': {
                'raw_query': intent.raw_query,
                'normalized_query': intent.normalized_query,
                'expanded_terms': list(intent.expanded_terms),
                'synonym_matches_used': list(intent.synonym_matches_used),
                'synonym_version': intent.synonym_version,
                'is_unique_vehicle_lookup': intent.is_unique_vehicle_lookup,
            },
            'market_context': {
                'market_country': policy.market_country,
                'expected_currency': policy.expected_currency,
                'requested_currency': policy.requested_currency,
                'destination_country': policy.destination_country,
                'presentment_country': policy.presentment_country,
            },
            'results': [],
            'sponsored': [],
            'pagination': {'page': page, 'page_size': page_size, 'total_results': 0, 'total_pages': 1, 'has_next': False, 'has_previous': False},
            'coverage': {
                'status': 'INSUFFICIENT',
                'threshold_version': str(thresholds['version']),
                'required_count': 1,
                'viable_count': 0,
                'total_eligible_count': 0,
                'reason_codes': [degraded_internal_error],
                'customer_message': 'Internal search index temporarily unavailable.',
            },
            'licensed_fallback': {'invoked': False},
            'external_discovery': {'invoked': False, 'permitted': False, 'reason': degraded_internal_error},
            'policy_version': policy.policy_version,
            'rights_version': get_search_rights_version(),
        }

    # Check H1 coverage before deciding on H2 licensed fallback
    coverage = evaluate_search_coverage(
        category=category_bucket,
        is_unique_vehicle_lookup=intent.is_unique_vehicle_lookup,
        total_eligible_count=total_eligible,
        viable_count=viable_total,
        low_quality_count=low_quality_total,
        unconfirmed_workshop_count=unconfirmed_ws_total,
        unavailable_or_oos_count=oos_or_unavail_total,
        unverified_excluded_count=unverified_excluded_total,
        fitment_requested=bool(policy.fits_vehicle_id),
        unverified_fitment_only=all_fitment_unverified,
    )

    # H2: Licensed / Contracted Partner Supply fallback on shortfall ONLY
    licensed_invoked = False
    if coverage['status'] != 'SUFFICIENT' and getattr(settings, 'SEARCH_H2_PARTNER_FEEDS_ENABLED', False):
        licensed_invoked = True
        try:
            partner_items = _query_h2_licensed_partner_offers(
                category_bucket=category_bucket,
                policy=policy,
                intent=intent,
                offset=slice_start,
                limit=slice_end if category_bucket == 'ALL' else page_size,
            )
        except DatabaseError:
            partner_items = []
            record_metric('search_degraded_count')
        if partner_items:
            total_eligible += len(partner_items)
            viable_total += sum(1 for item in partner_items if item.get('availability_confirmed') and item.get('seller_verified'))
            coverage = evaluate_search_coverage(
                category=category_bucket,
                is_unique_vehicle_lookup=intent.is_unique_vehicle_lookup,
                total_eligible_count=total_eligible,
                viable_count=viable_total,
                low_quality_count=low_quality_total,
                unconfirmed_workshop_count=unconfirmed_ws_total,
                unavailable_or_oos_count=oos_or_unavail_total,
                unverified_excluded_count=unverified_excluded_total,
                fitment_requested=bool(policy.fits_vehicle_id),
                unverified_fitment_only=all_fitment_unverified,
            )

    if coverage['status'] == 'SUFFICIENT':
        record_metric('search_sufficient_count')
    else:
        record_metric('search_insufficient_count')

    combined = part_items + vehicle_items + workshop_items + fi_items + fleet_items + partner_items
    ranked_combined = sort_ranked_items(combined, sort_mode=sort_mode)

    if category_bucket == 'ALL':
        paginated_results = ranked_combined[offset:offset + page_size]
    else:
        paginated_results = ranked_combined

    sponsored_results: List[dict] = []
    if include_sponsored and category_bucket in ('ALL', 'PARTS', 'VEHICLES'):
        try:
            sponsored_results = _fetch_safe_sponsored_results(
                category_bucket=category_bucket,
                policy=policy,
                intent=intent,
                limit=2,
            )
        except DatabaseError:
            sponsored_results = []
            record_metric('search_degraded_count')

    # H3: Optional bounded async SourcingRequest creation ONLY on shortfall + flag enabled + customer consent
    stage = 'INTERNAL_COMPLETE'
    sourcing_info: Dict[str, Any] = {
        'invoked': False,
        'permitted': bool(getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False)),
        'reason': (
            'Coverage sufficient; H3 not invoked.'
            if coverage['status'] == 'SUFFICIENT'
            else ('Disabled in current release.' if not getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False) else 'Customer consent/trigger required.')
        ),
    }

    # Log search intent, sourcing request, and outbox event with graceful DEGRADED fallback if DB fails
    try:
        intent_log = SearchIntentLog.objects.create(
            search_id=search_id,
            user=user if (user and getattr(user, 'is_authenticated', False)) else None,
            raw_query=intent.raw_query,
            query_normalized={
                'normalized_query': intent.normalized_query,
                'expanded_terms': list(intent.expanded_terms),
                'synonym_version': intent.synonym_version,
            },
            category=category_bucket,
            locale=policy.locale,
            origin_market=policy.market_country or '',
            destination_market=policy.destination_country or '',
            geo_scope={'city': policy.city or '', 'postcode': policy.postcode or '', 'geohash': policy.geohash or '', 'radius_km': policy.radius_km},
            vehicle_fitment_key=policy.fits_vehicle_id or '',
            filters={'in_stock': policy.in_stock_only, 'fits_only': policy.fits_only},
            policy_version=policy.policy_version,
            threshold_version=str(coverage['threshold_version']),
            coverage_status=coverage['status'],
            coverage_snapshot=coverage,
            external_allowed=bool(getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False)),
        )

        if (
            coverage['status'] != 'SUFFICIENT'
            and getattr(settings, 'SEARCH_EXTERNAL_DISCOVERY_ENABLED', False)
            and policy.customer_consent_external_sourcing
        ):
            sr = SourcingOrchestratorService.create_sourcing_request(
                user=user,
                search_id=intent_log.search_id,
                query=intent.raw_query,
                category=category_bucket,
                market_country=policy.market_country or '',
                location_scope=intent_log.geo_scope,
                filters=intent_log.filters,
                customer_consent_external_sourcing=True,
            )
            stage = 'EXTERNAL_PENDING'
            sourcing_info = {
                'invoked': True,
                'permitted': True,
                'sourcing_request_id': sr.request_id,
                'retry_after_seconds': sr.retry_after_seconds,
                'reason': 'Shortfall measured; asynchronous permitted-source sourcing queued.',
            }
            plain_sr_token = getattr(sr, '_plain_access_token', None)
            if plain_sr_token:
                sourcing_info['access_token'] = plain_sr_token

        topic = 'search.completed' if coverage['status'] == 'SUFFICIENT' else 'search.coverage_insufficient'
        emit_search_outbox_event(
            topic,
            aggregate_type='SearchIntentLog',
            aggregate_id=intent_log.id,
            market_id=policy.market_country or '',
            payload={
                'search_id': search_id,
                'category': category_bucket,
                'coverage_status': coverage['status'],
                'total_results': total_eligible,
            },
            idempotency_key=f"{topic}:{search_id}",
            actor_id=getattr(user, 'id', None) if (user and getattr(user, 'is_authenticated', False)) else None,
        )
    except DatabaseError:
        record_metric('search_degraded_count')
        record_search_latency((time.perf_counter() - t_start) * 1000.0)
        return {
            'search_id': search_id,
            'stage': 'DEGRADED',
            'degraded': True,
            'degraded_reason': 'INTERNAL_INDEX_UNAVAILABLE',
            'customer_message': 'Internal search index is temporarily unavailable. Please try again shortly.',
            'query_normalized': {
                'raw_query': intent.raw_query,
                'normalized_query': intent.normalized_query,
                'expanded_terms': list(intent.expanded_terms),
                'synonym_matches_used': list(intent.synonym_matches_used),
                'synonym_version': intent.synonym_version,
                'is_unique_vehicle_lookup': intent.is_unique_vehicle_lookup,
            },
            'market_context': {
                'market_country': policy.market_country,
                'expected_currency': policy.expected_currency,
                'requested_currency': policy.requested_currency,
                'destination_country': policy.destination_country,
                'presentment_country': policy.presentment_country,
            },
            'results': paginated_results,
            'sponsored': sponsored_results,
            'pagination': {'page': page, 'page_size': page_size, 'total_results': total_eligible, 'total_pages': max(1, (total_eligible + page_size - 1) // page_size) if total_eligible > 0 else 1, 'has_next': False, 'has_previous': page > 1},
            'coverage': coverage,
            'licensed_fallback': {'invoked': licensed_invoked, 'offers_returned': len(partner_items)},
            'external_discovery': {'invoked': False, 'permitted': False, 'reason': 'INTERNAL_INDEX_UNAVAILABLE'},
            'policy_version': policy.policy_version,
            'ranking_weights_version': weights_cfg.get('version', 'DX-SRCH-RNK-1'),
            'rights_version': get_search_rights_version(),
        }

    total_pages = max(1, (total_eligible + page_size - 1) // page_size) if total_eligible > 0 else 1
    payload = {
        'search_id': search_id,
        'stage': stage,
        'query_normalized': {
            'raw_query': intent.raw_query,
            'normalized_query': intent.normalized_query,
            'expanded_terms': list(intent.expanded_terms),
            'synonym_matches_used': list(intent.synonym_matches_used),
            'synonym_version': intent.synonym_version,
            'is_unique_vehicle_lookup': intent.is_unique_vehicle_lookup,
        },
        'market_context': {
            'market_country': policy.market_country,
            'expected_currency': policy.expected_currency,
            'requested_currency': policy.requested_currency,
            'destination_country': policy.destination_country,
            'presentment_country': policy.presentment_country,
        },
        'results': paginated_results,
        'sponsored': sponsored_results,
        'pagination': {
            'page': page,
            'page_size': page_size,
            'total_results': total_eligible,
            'total_pages': total_pages,
            'has_next': page < total_pages,
            'has_previous': page > 1,
        },
        'coverage': coverage,
        'licensed_fallback': {
            'invoked': licensed_invoked,
            'offers_returned': len(partner_items),
        },
        'external_discovery': sourcing_info,
        'policy_version': policy.policy_version,
        'ranking_weights_version': weights_cfg.get('version', 'DX-SRCH-RNK-1'),
        'rights_version': get_search_rights_version(),
    }

    if cache_enabled and stage == 'INTERNAL_COMPLETE':
        cache.set(cache_key, payload, timeout=get_ttl_for_category(category_bucket))

    record_search_latency((time.perf_counter() - t_start) * 1000.0)
    return payload

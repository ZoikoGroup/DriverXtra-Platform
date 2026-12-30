"""Internal-first retrieval policy, hard filters, and Section 3.3 source labels (DX-SRCH-001 §3, §3.2, §3.3)."""

import uuid
from dataclasses import dataclass
from typing import Optional

from django.conf import settings
from django.db import connection
from django.db.models import Exists, OuterRef, Q
from rest_framework.exceptions import NotAuthenticated, NotFound, PermissionDenied, ValidationError as DRFValidationError

from apps.garage.models import GarageVehicle
from apps.identity.models import AccountStatusChoices
from apps.marketplace.models import (
    DealerOrganisationProfile,
    DealerOrganisationStatusChoices,
    FinanceInsurancePartner,
    ListingStatusChoices,
    PartnerApprovalStatusChoices,
    SparePartListing,
    VehicleListing,
    VehicleListingAvailabilityChoices,
)
from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
from apps.workshops.models import WorkshopProfile
from .models import PartnerAgreementStatusChoices, PartnerOfferRef, PartnerOfferStatusChoices
from platform_core.regional import (
    get_default_currency_for_country,
    get_supported_country_codes,
    get_supported_currencies,
    is_supported_country,
    normalize_country_code,
)

DEFAULT_POLICY_VERSION = 'DX-SRCH-POL-1'

# Section 3.3 user-visible source labels
SOURCE_LABEL_VERIFIED_SELLER = 'DriverXtra verified seller'
SOURCE_LABEL_AUTHORIZED_PARTNER = 'Authorized partner offer'
SOURCE_LABEL_EXTERNAL_DISCOVERY = 'External source / discovery only'
SOURCE_LABEL_SPONSORED = 'Sponsored'
SOURCE_LABEL_SOURCING_PENDING = 'Sourcing request pending'

# Label proposed for registered sellers whose verification is absent/suspended/unconfirmed
# Pending product owner sign-off.
SOURCE_LABEL_REGISTERED_UNVERIFIED = 'Registered seller, not verified'

# Categories & minimum age gates (INT-05)
PROHIBITED_CATEGORIES = frozenset({'WEAPONS', 'COUNTERFEIT', 'PROHIBITED', 'REGULATED_LOANS'})
AGE_RESTRICTED_CATEGORIES = frozenset({'VEHICLES', 'FLEET_B2B'})
MINIMUM_ADULT_AGE = 18
MAX_SEARCH_RADIUS_KM = 250


@dataclass(frozen=True)
class SearchPolicyDecision:
    policy_version: str
    market_country: Optional[str]
    expected_currency: Optional[str]
    requested_currency: Optional[str]
    destination_country: Optional[str]
    presentment_country: Optional[str]
    category: str
    locale: str
    target_variant: Optional[object]
    fits_vehicle_id: Optional[str]
    fits_vehicle_no_variant: bool
    fits_only: bool
    in_stock_only: bool
    radius_km: Optional[int]
    city: Optional[str]
    postcode: Optional[str]
    geohash: Optional[str]
    lat: Optional[float]
    lng: Optional[float]
    customer_consent_external_sourcing: bool


def get_policy_version() -> str:
    return str(getattr(settings, 'SEARCH_V1_POLICY_VERSION', DEFAULT_POLICY_VERSION))


def resolve_search_market_and_currency(
    *,
    raw_market: Optional[str],
    raw_currency: Optional[str],
    user,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Resolves market_country and validates currency without inventing countries or silent FX."""
    market_country: Optional[str] = None
    if raw_market is not None and str(raw_market).strip():
        normalized = normalize_country_code(str(raw_market).strip())
        if not is_supported_country(normalized):
            supported = ', '.join(get_supported_country_codes()) or 'none'
            raise DRFValidationError({
                'market_id': f"Unsupported or closed market '{raw_market}'. Active markets: {supported}.",
                'code': 'UNSUPPORTED_MARKET',
            })
        market_country = normalized
    elif user and getattr(user, 'is_authenticated', False):
        # Use user's explicit preferred_country only if active & supported (no fallback invention)
        pref = normalize_country_code(getattr(user, 'preferred_country', '') or '')
        if pref and is_supported_country(pref):
            market_country = pref

    expected_currency = get_default_currency_for_country(market_country) if market_country else None

    requested_currency: Optional[str] = None
    if raw_currency is not None and str(raw_currency).strip():
        requested_currency = str(raw_currency).strip().upper()
        supported_currencies = get_supported_currencies()
        if requested_currency not in supported_currencies:
            active_list = ', '.join(supported_currencies) or 'none'
            raise DRFValidationError({
                'currency': (
                    f"Currency '{requested_currency}' is not enabled for checkout/search settlement "
                    f"(active currencies: {active_list}). No silent currency conversion is performed."
                ),
                'code': 'UNSUPPORTED_CURRENCY',
                'no_silent_fx': True,
            })
        if expected_currency and requested_currency != expected_currency:
            raise DRFValidationError({
                'currency': (
                    f"Currency mismatch: requested '{requested_currency}' does not match market "
                    f"'{market_country}' ('{expected_currency}'). No silent conversion performed."
                ),
                'code': 'CURRENCY_MISMATCH',
                'market_country': market_country,
                'expected_currency': expected_currency,
                'requested_currency': requested_currency,
                'no_silent_fx': True,
            })

    return market_country, expected_currency, requested_currency


def evaluate_search_policy(*, validated_data: dict, user) -> SearchPolicyDecision:
    raw_category = (validated_data.get('category') or 'ALL').strip().upper()
    if raw_category in PROHIBITED_CATEGORIES:
        raise DRFValidationError({
            'category': f"Search category '{raw_category}' is blocked by search policy.",
            'code': 'CATEGORY_BLOCKED',
        })

    filters = validated_data.get('filters') or {}
    buyer_age = filters.get('buyer_age')
    if buyer_age is not None and raw_category in AGE_RESTRICTED_CATEGORIES and int(buyer_age) < MINIMUM_ADULT_AGE:
        raise PermissionDenied({
            'detail': f"Minimum age of {MINIMUM_ADULT_AGE} is required for category '{raw_category}'.",
            'code': 'AGE_GATE_FAILED',
        })

    raw_market = validated_data.get('market_id') or validated_data.get('country')
    raw_currency = validated_data.get('currency')
    market_country, expected_currency, requested_currency = resolve_search_market_and_currency(
        raw_market=raw_market,
        raw_currency=raw_currency,
        user=user,
    )

    raw_dest = filters.get('destination_country')
    destination_country: Optional[str] = None
    if raw_dest is not None and str(raw_dest).strip():
        dest_norm = normalize_country_code(str(raw_dest).strip())
        if not is_supported_country(dest_norm):
            raise DRFValidationError({
                'destination_country': f"Cross-border destination '{raw_dest}' is not enabled.",
                'code': 'UNSUPPORTED_DESTINATION',
            })
        destination_country = dest_norm

    raw_pres = (validated_data.get('presentment_country') or '').strip()
    presentment_country: Optional[str] = None
    if raw_pres:
        pres_norm = normalize_country_code(raw_pres)
        if not is_supported_country(pres_norm):
            supported = ', '.join(get_supported_country_codes()) or 'none'
            raise DRFValidationError({
                'presentment_country': f"Unsupported market '{raw_pres}' for presentment pricing. Active markets: {supported}.",
                'code': 'UNSUPPORTED_MARKET',
            })
        presentment_country = pres_norm

    location = validated_data.get('location') or {}
    city = (location.get('city') or '').strip() or None
    postcode = (location.get('postcode') or '').strip() or None
    geohash = (location.get('geohash') or '').strip()[:8] or None
    lat = location.get('lat')
    lng = location.get('lng')
    radius_km = location.get('radius_km')
    if radius_km is not None:
        radius_km = int(radius_km)
        if radius_km < 1 or radius_km > MAX_SEARCH_RADIUS_KM:
            raise DRFValidationError({
                'location': f"radius_km must be between 1 and {MAX_SEARCH_RADIUS_KM}.",
                'code': 'INVALID_RADIUS',
            })

    fits_vehicle = filters.get('fits_vehicle')
    fits_only = bool(filters.get('fits_only', False))
    if fits_only and not fits_vehicle:
        raise DRFValidationError({
            'fits_only': 'fits_only requires filters.fits_vehicle.',
            'code': 'FITS_VEHICLE_REQUIRED',
        })

    target_variant = None
    fits_vehicle_id: Optional[str] = None
    fits_vehicle_no_variant = False
    if fits_vehicle:
        if not (user and user.is_authenticated):
            raise NotAuthenticated("Authentication credentials are required for fits_vehicle.")
        try:
            v_uuid = uuid.UUID(str(fits_vehicle))
        except (ValueError, TypeError, AttributeError):
            raise DRFValidationError({'fits_vehicle': 'Invalid GarageVehicle UUID.'})

        # Strictly owner-scoped: never disclose or resolve another user's private GarageVehicle
        garage_vehicle = GarageVehicle.objects.filter(
            id=v_uuid,
            user=user,
            is_archived=False,
        ).select_related('vehicle_variant').first()
        if not garage_vehicle:
            raise NotFound("Garage vehicle not found.")

        fits_vehicle_id = str(garage_vehicle.id)
        if garage_vehicle.vehicle_variant:
            target_variant = garage_vehicle.vehicle_variant
        else:
            fits_vehicle_no_variant = True

    return SearchPolicyDecision(
        policy_version=get_policy_version(),
        market_country=market_country,
        expected_currency=expected_currency,
        requested_currency=requested_currency,
        destination_country=destination_country,
        presentment_country=presentment_country,
        category=raw_category,
        locale=(validated_data.get('locale') or '').strip(),
        target_variant=target_variant,
        fits_vehicle_id=fits_vehicle_id,
        fits_vehicle_no_variant=fits_vehicle_no_variant,
        fits_only=fits_only,
        in_stock_only=bool(filters.get('in_stock', False)),
        radius_km=radius_km,
        city=city,
        postcode=postcode,
        geohash=geohash,
        lat=float(lat) if lat is not None else None,
        lng=float(lng) if lng is not None else None,
        customer_consent_external_sourcing=bool(validated_data.get('request_external_sourcing', False)),
    )


def apply_seller_verification_annotations(queryset):
    """Annotates verified SellerApplication existence in SQL (zero per-row queries)."""
    org_verified = SellerApplication.objects.filter(
        organisation_id=OuterRef('organisation_id'),
        status=SellerApplicationStatusChoices.APPROVED,
    )
    user_verified = SellerApplication.objects.filter(
        user_id=OuterRef('seller_id'),
        status=SellerApplicationStatusChoices.APPROVED,
    )
    return queryset.annotate(
        has_org_approved_app=Exists(org_verified),
        has_user_approved_app=Exists(user_verified),
    )


def _apply_market_and_shipping_predicate(queryset, policy: SearchPolicyDecision, *, country_lookup='organisation__country'):
    """Applies hard market isolation and domestic-only shipping bounds (INT-05, COV-04)."""
    # COV-04: When an explicit destination_country differs from the seller/market country,
    # domestic-only internal listings must NOT be inferred as cross-border deliverable.
    if policy.destination_country and policy.market_country and policy.destination_country != policy.market_country:
        return queryset.none()

    effective_country = policy.destination_country or policy.market_country
    if effective_country:
        expected_curr = get_default_currency_for_country(effective_country)
        queryset = queryset.filter(
            Q(**{country_lookup: effective_country})
            | Q(**{f'{country_lookup}__isnull': True, 'currency': expected_curr})
            | Q(**{country_lookup: '', 'currency': expected_curr})
        )
    elif policy.requested_currency:
        queryset = queryset.filter(currency=policy.requested_currency)

    return queryset


def eligible_parts_queryset(policy: SearchPolicyDecision):
    qs = SparePartListing.objects.filter(
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        seller__is_active=True,
        seller__status=AccountStatusChoices.ACTIVE,
    ).filter(
        Q(organisation__isnull=True) | Q(organisation__is_active=True)
    )
    qs = _apply_market_and_shipping_predicate(qs, policy)
    if policy.in_stock_only:
        qs = qs.filter(stock_quantity__gt=0)
    return apply_seller_verification_annotations(qs)


def eligible_vehicles_queryset(policy: SearchPolicyDecision):
    qs = VehicleListing.objects.filter(
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        availability_status=VehicleListingAvailabilityChoices.AVAILABLE,
        seller__is_active=True,
        seller__status=AccountStatusChoices.ACTIVE,
    ).filter(
        Q(organisation__isnull=True) | Q(organisation__is_active=True)
    )
    qs = _apply_market_and_shipping_predicate(qs, policy)
    if policy.city:
        qs = qs.filter(Q(location_city__icontains=policy.city) | Q(location_postcode__icontains=policy.city))
    return apply_seller_verification_annotations(qs)


def eligible_workshops_queryset(policy: SearchPolicyDecision):
    qs = WorkshopProfile.objects.filter(
        is_verified=True,
        organisation__is_active=True,
    )
    if policy.destination_country and policy.market_country and policy.destination_country != policy.market_country:
        return qs.none()
    effective_country = policy.destination_country or policy.market_country
    if effective_country:
        qs = qs.filter(
            Q(organisation__country=effective_country)
            | Q(organisation__isnull=True, country=effective_country)
        )
    elif policy.requested_currency:
        qs = qs.filter(currency=policy.requested_currency)

    if policy.city:
        qs = qs.filter(Q(city__icontains=policy.city) | Q(postal_code__icontains=policy.city))
    if policy.postcode:
        qs = qs.filter(postal_code__icontains=policy.postcode)
    return qs


def eligible_fi_partners_queryset(policy: SearchPolicyDecision):
    """Authorized regulated Finance & Insurance partners only for the user's active market."""
    if policy.destination_country and policy.market_country and policy.destination_country != policy.market_country:
        return FinanceInsurancePartner.objects.none()
    effective_country = policy.destination_country or policy.market_country
    if not effective_country:
        return FinanceInsurancePartner.objects.none()

    qs = FinanceInsurancePartner.objects.filter(
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
    ).filter(Q(organisation__isnull=True) | Q(organisation__is_active=True))
    if connection.vendor == 'postgresql':
        qs = qs.filter(Q(supported_countries=[]) | Q(supported_countries__contains=[effective_country]))
    else:
        matching_ids = [
            partner.pk
            for partner in qs.only('id', 'supported_countries')
            if partner.supports_country(effective_country)
        ]
        qs = qs.filter(pk__in=matching_ids)
    return qs


def eligible_fleet_b2b_queryset(policy: SearchPolicyDecision, user):
    """B2B/wholesale lots require verified active dealer credentials & never leak private lots across orgs (PUB-08)."""
    if not (user and getattr(user, 'is_authenticated', False)):
        return VehicleListing.objects.none()

    active_dealer_org_ids = list(
        DealerOrganisationProfile.objects.filter(
            is_verified_dealer=True,
            status=DealerOrganisationStatusChoices.ACTIVE,
            organisation__is_active=True,
            organisation__memberships__user=user,
            organisation__memberships__is_active=True,
        ).values_list('organisation_id', flat=True).distinct()
    )
    if not active_dealer_org_ids:
        return VehicleListing.objects.none()

    qs = VehicleListing.objects.filter(
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        availability_status=VehicleListingAvailabilityChoices.AVAILABLE,
        organisation_id__in=active_dealer_org_ids,
        seller__is_active=True,
        seller__status=AccountStatusChoices.ACTIVE,
    )
    qs = _apply_market_and_shipping_predicate(qs, policy)
    return apply_seller_verification_annotations(qs)


def eligible_partner_offers_queryset(policy: SearchPolicyDecision):
    """H2 Contracted partner supply with active agreement, rights & non-expired inventory."""
    from django.utils import timezone
    now = timezone.now()
    if policy.destination_country and policy.market_country and policy.destination_country != policy.market_country:
        return PartnerOfferRef.objects.none()

    qs = PartnerOfferRef.objects.filter(
        status=PartnerOfferStatusChoices.PUBLISHED,
        partner_agreement__status=PartnerAgreementStatusChoices.ACTIVE,
        partner_agreement__organisation__is_active=True,
        organisation__is_active=True,
    ).filter(
        Q(partner_agreement__effective_from__isnull=True) | Q(partner_agreement__effective_from__lte=now)
    ).filter(
        Q(partner_agreement__effective_to__isnull=True) | Q(partner_agreement__effective_to__gt=now)
    ).filter(
        Q(valid_until__isnull=True) | Q(valid_until__gt=now)
    ).select_related('partner_agreement', 'organisation', 'source_policy')

    effective_country = policy.destination_country or policy.market_country
    if effective_country:
        qs = qs.filter(market_country=effective_country)
    elif policy.requested_currency:
        qs = qs.filter(currency=policy.requested_currency)

    if policy.in_stock_only:
        qs = qs.filter(stock_quantity__gt=0)
    return qs


def resolve_listing_verified_status(obj) -> bool:
    """Strict verification check: never marks an unverified or suspended-verification seller as verified."""
    has_org_app = getattr(obj, 'has_org_approved_app', None)
    has_user_app = getattr(obj, 'has_user_approved_app', None)
    if has_org_app is not None or has_user_app is not None:
        if getattr(obj, 'organisation_id', None):
            return bool(has_org_app)
        return bool(has_user_app)

    # Fallback when called on an unannotated object (e.g. SponsoredListing):
    if getattr(obj, 'organisation_id', None):
        return SellerApplication.objects.filter(
            organisation_id=obj.organisation_id,
            status=SellerApplicationStatusChoices.APPROVED,
        ).exists()
    return SellerApplication.objects.filter(
        user_id=obj.seller_id,
        status=SellerApplicationStatusChoices.APPROVED,
    ).exists()


def is_sponsored_candidate_safe_and_eligible(entry, policy: SearchPolicyDecision) -> bool:
    """Applies the exact same H1 eligibility and safety gates to sponsored results."""
    from apps.marketplace.models import CampaignTypeChoices

    if entry.target_type == CampaignTypeChoices.VEHICLES:
        v = getattr(entry, 'vehicle_listing', None)
        if not v:
            return False
        if v.status != ListingStatusChoices.APPROVED or not v.is_active:
            return False
        if v.availability_status != VehicleListingAvailabilityChoices.AVAILABLE:
            return False
        seller = getattr(v, 'seller', None)
        if not seller or not seller.is_active or seller.status != AccountStatusChoices.ACTIVE:
            return False
        org = getattr(v, 'organisation', None)
        if org is not None and not org.is_active:
            return False
        if policy.city and policy.city.lower() not in (v.location_city or '').lower() and policy.city.lower() not in (v.location_postcode or '').lower():
            return False
        return True

    if entry.target_type == CampaignTypeChoices.SPARE_PARTS:
        p = getattr(entry, 'part_listing', None)
        if not p:
            return False
        if p.status != ListingStatusChoices.APPROVED or not p.is_active:
            return False
        if p.stock_quantity <= 0:
            return False
        seller = getattr(p, 'seller', None)
        if not seller or not seller.is_active or seller.status != AccountStatusChoices.ACTIVE:
            return False
        org = getattr(p, 'organisation', None)
        if org is not None and not org.is_active:
            return False
        return True

    return False

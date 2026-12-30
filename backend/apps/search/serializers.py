"""Request validation and PII-safe projection serializers for POST /api/search/v1/query.

Security & Privacy guarantees:
- Never exposes a private seller's full_name, email, or phone_number.
- Never exposes workshop contact_email or contact_phone on search projection cards.
- Never exposes raw VIN or raw registration_number (uses masked_vin / masked_registration).
"""

from decimal import Decimal
from typing import Any, Dict, Optional

from rest_framework import serializers

from platform_core.regional import (
    get_default_currency_for_country,
    get_default_odometer_unit_for_country,
    quantize_for_currency,
)
from platform_core.regional.money import from_minor_units

from .policy import (
    SOURCE_LABEL_AUTHORIZED_PARTNER,
    SOURCE_LABEL_REGISTERED_UNVERIFIED,
    SOURCE_LABEL_SPONSORED,
    SOURCE_LABEL_VERIFIED_SELLER,
)


class SearchLocationSerializer(serializers.Serializer):
    city = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    postcode = serializers.CharField(max_length=30, required=False, allow_blank=True, default='')
    geohash = serializers.CharField(max_length=12, required=False, allow_blank=True, default='')
    lat = serializers.FloatField(required=False, allow_null=True, min_value=-90.0, max_value=90.0, default=None)
    lng = serializers.FloatField(required=False, allow_null=True, min_value=-180.0, max_value=180.0, default=None)
    radius_km = serializers.IntegerField(required=False, allow_null=True, default=None)


class SearchFiltersSerializer(serializers.Serializer):
    fits_vehicle = serializers.CharField(required=False, allow_blank=True, allow_null=True, default=None)
    fits_only = serializers.BooleanField(required=False, default=False)
    in_stock = serializers.BooleanField(required=False, default=False)
    condition = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    brand = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    make = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    model = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    year = serializers.IntegerField(required=False, allow_null=True, default=None)
    price_min = serializers.DecimalField(max_digits=14, decimal_places=3, required=False, allow_null=True, default=None)
    price_max = serializers.DecimalField(max_digits=14, decimal_places=3, required=False, allow_null=True, default=None)
    accepting_only = serializers.BooleanField(required=False, default=False)
    destination_country = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    buyer_age = serializers.IntegerField(required=False, allow_null=True, min_value=0, max_value=130, default=None)


class SearchQueryRequestSerializer(serializers.Serializer):
    query = serializers.CharField(max_length=255, allow_blank=False, trim_whitespace=True)
    market_id = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    country = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    presentment_country = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    locale = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    currency = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    category = serializers.ChoiceField(
        choices=(
            'ALL',
            'PARTS',
            'SPARE_PARTS',
            'ACCESSORIES',
            'VEHICLES',
            'WORKSHOPS',
            'SERVICES',
            'FINANCE_INSURANCE',
            'FLEET_B2B',
            'EV_CHARGING',
        ),
        required=False,
        default='ALL',
    )
    location = SearchLocationSerializer(required=False, default=dict)
    filters = SearchFiltersSerializer(required=False, default=dict)
    sort = serializers.ChoiceField(
        choices=('relevance', 'price_asc', 'price_desc', 'newest'),
        required=False,
        default='relevance',
    )
    page = serializers.IntegerField(required=False, min_value=1, max_value=200, default=1)
    page_size = serializers.IntegerField(required=False, min_value=1, max_value=50, default=20)
    include_sponsored = serializers.BooleanField(required=False, default=True)
    request_external_sourcing = serializers.BooleanField(required=False, default=False)


def _safe_seller_display(obj, *, is_verified_seller: bool) -> Dict[str, Any]:
    """Builds a PII-free seller representation (never exposes personal full_name, email, or phone)."""
    org = getattr(obj, 'organisation', None)
    if org is not None:
        return {
            'seller_type': 'ORGANISATION',
            'display_name': org.name,
            'organisation_id': str(org.id),
            'is_verified': bool(is_verified_seller),
        }
    return {
        'seller_type': 'REGISTERED_SELLER',
        'display_name': 'DriverXtra Verified Seller' if is_verified_seller else 'Registered seller, not verified',
        'organisation_id': None,
        'is_verified': bool(is_verified_seller),
    }


def _format_decimal_for_currency(value: Optional[Decimal], currency: str) -> Optional[str]:
    if value is None:
        return None
    try:
        return str(quantize_for_currency(value, currency))
    except Exception:
        return str(value)


def serialize_part_result(
    part,
    *,
    is_verified_seller: bool,
    fitment_result: Optional[dict],
    organic_score: int,
    ranking_reasons: list,
    is_sponsored: bool = False,
    presentment_country: Optional[str] = None,
) -> Dict[str, Any]:
    org = getattr(part, 'organisation', None)
    country = org.country if (org and getattr(org, 'country', None)) else None
    availability_status = (
        'OUT_OF_STOCK' if part.stock_quantity == 0
        else ('LOW_STOCK' if part.stock_quantity <= part.low_stock_threshold else 'IN_STOCK')
    )
    source_label = (
        SOURCE_LABEL_SPONSORED if is_sponsored
        else (SOURCE_LABEL_VERIFIED_SELLER if is_verified_seller else SOURCE_LABEL_REGISTERED_UNVERIFIED)
    )
    source_type = (
        'SPONSORED' if is_sponsored
        else ('VERIFIED_SELLER' if is_verified_seller else 'REGISTERED_UNVERIFIED_SELLER')
    )

    if fitment_result is not None and fitment_result.get('status') == 'UNKNOWN':
        fitment_payload = dict(fitment_result)
        fitment_payload.setdefault(
            'warning',
            'Fitment is unverified (UNKNOWN). Do not assume compatibility without checking handbook or workshop.',
        )
    else:
        fitment_payload = fitment_result

    tax_info = part.tax_breakdown
    payload = {
        'result_type': 'SPARE_PART',
        'listing_id': str(part.id),
        'id': str(part.id),
        'title': part.name,
        'brand': part.brand,
        'mpn': part.mpn,
        'oem_numbers': part.oem_numbers or [],
        'category_name': part.category.name if part.category_id else None,
        'catalogue_part_id': str(part.catalogue_part_id) if part.catalogue_part_id else None,
        'condition': part.condition,
        'price': _format_decimal_for_currency(part.price, part.currency),
        'total_price': _format_decimal_for_currency(tax_info.get('total_price'), part.currency),
        'currency': part.currency,
        'country': country,
        'stock_quantity': part.stock_quantity,
        'availability_status': availability_status,
        'availability_confirmed': part.stock_quantity > 0,
        'observed_at': (part.updated_at or part.created_at).isoformat(timespec='microseconds'),
        'created_at': part.created_at.isoformat(timespec='microseconds'),
        'fitment': fitment_payload,
        'seller': _safe_seller_display(part, is_verified_seller=is_verified_seller),
        'seller_verified': bool(is_verified_seller),
        'source_type': source_type,
        'source_label': source_label,
        'is_sponsored': is_sponsored,
        'organic_score': None if is_sponsored else organic_score,
        'ranking_explanation': {
            'factors': ['SPONSORED_SLOT'] if is_sponsored else ranking_reasons,
            'commission_weight': 0,
        },
    }
    if presentment_country:
        from apps.marketplace.pricing import calculate_part_presentment_summary
        payload['presentment'] = calculate_part_presentment_summary(
            part,
            presentment_country,
            base_tax_breakdown=tax_info,
        )
    return payload


def serialize_vehicle_result(
    vehicle,
    *,
    is_verified_seller: bool,
    organic_score: int,
    ranking_reasons: list,
    is_sponsored: bool = False,
    presentment_country: Optional[str] = None,
) -> Dict[str, Any]:
    org = getattr(vehicle, 'organisation', None)
    country = org.country if (org and getattr(org, 'country', None)) else None
    odometer_unit = None
    if country:
        try:
            odometer_unit = get_default_odometer_unit_for_country(country)
        except KeyError:
            odometer_unit = None

    source_label = (
        SOURCE_LABEL_SPONSORED if is_sponsored
        else (SOURCE_LABEL_VERIFIED_SELLER if is_verified_seller else SOURCE_LABEL_REGISTERED_UNVERIFIED)
    )
    source_type = (
        'SPONSORED' if is_sponsored
        else ('VERIFIED_SELLER' if is_verified_seller else 'REGISTERED_UNVERIFIED_SELLER')
    )
    is_available = vehicle.availability_status == 'AVAILABLE'

    payload = {
        'result_type': 'VEHICLE',
        'listing_id': str(vehicle.id),
        'id': str(vehicle.id),
        'title': vehicle.title,
        'make_name': vehicle.make.name if vehicle.make_id else None,
        'model_name': vehicle.model.name if vehicle.model_id else None,
        'year': vehicle.year,
        'masked_vin': vehicle.masked_vin,
        'masked_registration': vehicle.masked_registration,
        'mileage': vehicle.mileage,
        'odometer_unit': odometer_unit,
        'fuel_type': vehicle.fuel_type,
        'transmission': vehicle.transmission,
        'condition': vehicle.condition,
        'price': _format_decimal_for_currency(vehicle.price, vehicle.currency),
        'currency': vehicle.currency,
        'country': country,
        'location_city': vehicle.location_city,
        'availability_status': vehicle.availability_status,
        'availability_confirmed': is_available,
        'observed_at': (vehicle.updated_at or vehicle.created_at).isoformat(timespec='microseconds'),
        'created_at': vehicle.created_at.isoformat(timespec='microseconds'),
        'seller': _safe_seller_display(vehicle, is_verified_seller=is_verified_seller),
        'seller_verified': bool(is_verified_seller),
        'source_type': source_type,
        'source_label': source_label,
        'is_sponsored': is_sponsored,
        'organic_score': None if is_sponsored else organic_score,
        'ranking_explanation': {
            'factors': ['SPONSORED_SLOT'] if is_sponsored else ranking_reasons,
            'commission_weight': 0,
        },
    }
    if presentment_country:
        from apps.marketplace.pricing import calculate_listing_presentment_summary
        payload['presentment'] = calculate_listing_presentment_summary(
            vehicle.price,
            vehicle.currency,
            presentment_country,
            cross_border_purchasable=False,
        )
    return payload


def serialize_workshop_result(
    workshop,
    *,
    availability_confirmed: bool,
    availability_status: str,
    availability_note: Optional[str],
    organic_score: int,
    ranking_reasons: list,
    presentment_country: Optional[str] = None,
) -> Dict[str, Any]:
    org = getattr(workshop, 'organisation', None)
    country = (org.country if (org and getattr(org, 'country', None)) else workshop.country) or None
    services = []
    from apps.marketplace.pricing import calculate_listing_presentment_summary
    for s in workshop.services.all():
        if not s.is_active:
            continue
        srv_curr = s.currency or workshop.currency or 'GBP'
        srv_item = {
            'id': str(s.id),
            'name': s.name,
            'base_price': _format_decimal_for_currency(s.base_price, srv_curr),
            'currency': srv_curr,
        }
        if presentment_country:
            srv_item['presentment'] = calculate_listing_presentment_summary(
                s.base_price,
                srv_curr,
                presentment_country,
                cross_border_purchasable=False,
            )
        services.append(srv_item)
        if len(services) >= 5:
            break

    is_verified_ws = bool(workshop.is_verified and (org is None or org.is_active))
    payload = {
        'result_type': 'WORKSHOP',
        'listing_id': str(workshop.id),
        'id': str(workshop.id),
        'title': workshop.display_name,
        'city': workshop.city,
        'postal_code': workshop.postal_code,
        'country': country,
        'currency': workshop.currency,
        'bay_capacity': workshop.bay_capacity,
        'is_accepting_bookings': workshop.is_accepting_bookings,
        'availability_status': availability_status,
        'availability_confirmed': availability_confirmed,
        'availability_note': availability_note,
        'average_rating': round(float(getattr(workshop, 'avg_rating', 0) or 0), 2),
        'total_reviews': int(getattr(workshop, 'total_reviews', 0) or 0),
        'services': services,
        'observed_at': (workshop.updated_at or workshop.created_at).isoformat(timespec='microseconds'),
        'created_at': workshop.created_at.isoformat(timespec='microseconds'),
        'seller': {
            'seller_type': 'WORKSHOP_ORGANISATION',
            'display_name': workshop.display_name,
            'organisation_id': str(workshop.organisation_id) if workshop.organisation_id else None,
            'is_verified': is_verified_ws,
        },
        'seller_verified': is_verified_ws,
        'source_type': 'VERIFIED_SELLER' if is_verified_ws else 'REGISTERED_UNVERIFIED_SELLER',
        'source_label': SOURCE_LABEL_VERIFIED_SELLER if is_verified_ws else SOURCE_LABEL_REGISTERED_UNVERIFIED,
        'is_sponsored': False,
        'organic_score': organic_score,
        'ranking_explanation': {
            'factors': ranking_reasons,
            'commission_weight': 0,
        },
    }
    if presentment_country:
        positive_prices = [
            Decimal(str(s.base_price))
            for s in workshop.services.all()
            if s.is_active and s.base_price and Decimal(str(s.base_price)) > Decimal('0.00')
        ]
        sample_price = min(positive_prices) if positive_prices else Decimal('0.00')
        pres = calculate_listing_presentment_summary(
            sample_price,
            workshop.currency,
            presentment_country,
            cross_border_purchasable=False,
        )
        pres['settlement_currency'] = workshop.currency
        pres['starting_price_presentment'] = pres.get('presentment_price') if sample_price > Decimal('0.00') else None
        payload['presentment'] = pres
    return payload


def serialize_partner_offer_result(
    offer,
    *,
    organic_score: int,
    ranking_reasons: list,
) -> Dict[str, Any]:
    agreement = getattr(offer, 'partner_agreement', None)
    permitted_set = {
        str(f).strip()
        for f in (getattr(agreement, 'permitted_fields', None) or [])
        if str(f).strip()
    }
    allow_all = not bool(permitted_set)

    price_allowed = allow_all or 'price_minor' in permitted_set or 'price' in permitted_set
    price_dec = (
        from_minor_units(int(offer.price_minor), offer.currency)
        if (price_allowed and offer.price_minor is not None) else None
    )
    checkout_allowed = (
        offer.transaction_mode in ('T2', 'T3')
        and (allow_all or 'external_checkout_url' in permitted_set or 'checkout_url' in permitted_set)
    )
    return {
        'result_type': 'PARTNER_OFFER',
        'listing_id': str(offer.id),
        'id': str(offer.id),
        'external_offer_id': offer.external_offer_id,
        'partner_agreement_id': str(offer.partner_agreement_id),
        'title': offer.title,
        'brand': offer.brand if (allow_all or 'brand' in permitted_set) else '',
        'mpn': offer.mpn if (allow_all or 'mpn' in permitted_set) else '',
        'oem_numbers': (offer.oem_numbers or []) if (allow_all or 'oem_numbers' in permitted_set) else [],
        'masked_vin': (offer.vin_masked or None) if (allow_all or 'vin_masked' in permitted_set or 'masked_vin' in permitted_set) else None,
        'price': _format_decimal_for_currency(price_dec, offer.currency) if price_allowed else None,
        'currency': offer.currency,
        'country': offer.market_country,
        'city': offer.city if (allow_all or 'city' in permitted_set) else '',
        'stock_quantity': offer.stock_quantity,
        'availability_status': offer.availability_status,
        'availability_confirmed': offer.stock_quantity > 0,
        'transaction_mode': offer.transaction_mode,
        'external_checkout_url': offer.external_checkout_url if checkout_allowed else '',
        'display_fields': offer.display_fields or {},
        'rights_version': offer.rights_version,
        'observed_at': offer.inventory_observed_at.isoformat(timespec='microseconds'),
        'created_at': offer.created_at.isoformat(timespec='microseconds'),
        'seller': {
            'seller_type': 'AUTHORIZED_PARTNER',
            'display_name': offer.partner_agreement.legal_entity_name or offer.organisation.name,
            'organisation_id': str(offer.organisation_id),
            'is_verified': bool(offer.partner_agreement.kyb_verified),
        },
        'seller_verified': bool(offer.partner_agreement.kyb_verified),
        'source_type': 'AUTHORIZED_PARTNER',
        'source_label': SOURCE_LABEL_AUTHORIZED_PARTNER,
        'is_sponsored': False,
        'organic_score': organic_score,
        'ranking_explanation': {
            'factors': ranking_reasons,
            'commission_weight': 0,
        },
    }


def serialize_fi_partner_result(
    partner,
    *,
    market_country: str,
    organic_score: int,
    ranking_reasons: list,
) -> Dict[str, Any]:
    currency = get_default_currency_for_country(market_country)
    return {
        'result_type': 'FINANCE_INSURANCE_PARTNER',
        'listing_id': str(partner.id),
        'id': str(partner.id),
        'title': partner.name,
        'partner_type': partner.partner_type,
        'regulator_license_number': partner.regulator_license_number or None,
        'supported_products': partner.supported_products or [],
        'country': market_country,
        'currency': currency,
        'availability_status': 'REFERRAL_AVAILABLE',
        'availability_confirmed': True,
        'transaction_mode': 'T4',
        'observed_at': partner.updated_at.isoformat(timespec='microseconds'),
        'created_at': partner.created_at.isoformat(timespec='microseconds'),
        'seller': {
            'seller_type': 'REGULATED_PRINCIPAL',
            'display_name': partner.name,
            'organisation_id': str(partner.organisation_id) if partner.organisation_id else None,
            'is_verified': True,
        },
        'seller_verified': True,
        'source_type': 'AUTHORIZED_PARTNER',
        'source_label': SOURCE_LABEL_AUTHORIZED_PARTNER,
        'is_sponsored': False,
        'organic_score': organic_score,
        'ranking_explanation': {
            'factors': ranking_reasons,
            'commission_weight': 0,
        },
    }

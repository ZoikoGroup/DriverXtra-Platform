"""Global Location-Based Currency, IP Suggestion, CountryGate & Zero/Three-Decimal PostgreSQL Tests."""

from decimal import Decimal
import hashlib
import hmac
import json
import uuid

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.management import call_command
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.commercial.choices import GateCapabilityChoices, GateStatusChoices, VerticalChoices
from apps.commercial.models import CountryGate
from apps.marketplace.models import (
    ListingStatusChoices,
    Order,
    PaymentMethodChoices,
    SparePartListing,
)
from apps.marketplace.payments.service import PaymentService
from apps.marketplace.payments.stripe_provider import StripePaymentProvider
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from platform_core.regional import (
    get_currency_exponent,
    get_global_country_config,
    is_supported_country,
    quantize_for_currency,
    to_minor_units,
    from_minor_units,
    to_stripe_presentment_amount,
)
from platform_core.tax.choices import DocumentType, SupplierRegistrationState
from platform_core.tax.engine import TaxEngineService
from platform_core.tax.exceptions import TaxEngineError
from platform_core.tax.models_data import TaxLineInput, TaxTransactionContext


# =============================================================================
# 1. Global Minor-Unit Precision (0-, 2-, and 3-decimal currencies)
# =============================================================================

def test_zero_two_three_decimal_minor_unit_math():
    assert get_currency_exponent('JPY') == 0
    assert get_currency_exponent('KRW') == 0
    assert get_currency_exponent('INR') == 2
    assert get_currency_exponent('GBP') == 2
    assert get_currency_exponent('USD') == 2
    assert get_currency_exponent('KWD') == 3
    assert get_currency_exponent('BHD') == 3

    # Exact minor-unit conversions (never hardcoded x100)
    assert to_minor_units(Decimal('1000'), 'JPY') == 1000
    assert from_minor_units(1000, 'JPY') == Decimal('1000')
    assert quantize_for_currency(Decimal('1000.4'), 'JPY') == Decimal('1000')

    assert to_minor_units(Decimal('10.50'), 'GBP') == 1050
    assert from_minor_units(1050, 'GBP') == Decimal('10.50')

    assert to_minor_units(Decimal('1.250'), 'KWD') == 1250
    assert to_minor_units(Decimal('1.255'), 'KWD') == 1255
    assert from_minor_units(1255, 'KWD') == Decimal('1.255')

    # Stripe presentment amounts
    provider = StripePaymentProvider(test_mode=True)
    assert provider._to_minor_units(Decimal('1000'), 'JPY') == 1000
    assert provider._to_minor_units(Decimal('10.50'), 'GBP') == 1050
    assert provider._to_minor_units(Decimal('10.50'), 'USD') == 1050
    assert to_stripe_presentment_amount(Decimal('1.250'), 'KWD') == 1250

    with pytest.raises(ValueError):
        to_stripe_presentment_amount(Decimal('1.255'), 'KWD')


# =============================================================================
# 2. Global Catalog + IP Geolocation Suggestion + User Preference Persistence
# =============================================================================

@pytest.mark.django_db
def test_regions_discovery_and_ip_detection_never_defaults_silently(api_client, buyer_user):
    # Public /api/v1/regions/ returns active (IN, GB), 13 priorities, and global catalog
    res = api_client.get('/api/v1/regions/')
    assert res.status_code == status.HTTP_200_OK
    body = res.json()
    active_codes = {c['country_code'] for c in body['supported_countries']}
    assert {'IN', 'GB'}.issubset(active_codes)

    priority_codes = {c['country_code'] for c in body['priority_countries']}
    assert {'IN', 'GB', 'US', 'DE', 'FR', 'ES', 'IT', 'NL', 'IE', 'CA', 'AU', 'AE', 'SG'}.issubset(priority_codes)

    global_map = {c['country_code']: c for c in body['global_countries']}
    assert global_map['JP']['currency_exponent'] == 0
    assert global_map['KW']['currency_exponent'] == 3
    assert global_map['US']['checkout_enabled'] is False

    # IP detect without headers returns None (never invents GB or IN)
    detect_empty = api_client.get('/api/v1/regions/detect/')
    assert detect_empty.status_code == status.HTTP_200_OK
    assert detect_empty.json()['suggested_country'] is None
    assert detect_empty.json()['resolved_country'] is None

    # Spoofed CDN headers without trusted proxy config MUST be ignored (fail closed)
    spoof_default = api_client.get(
        '/api/v1/regions/detect/',
        HTTP_CF_IPCOUNTRY='DE',
        HTTP_X_COUNTRY_CODE='US',
    )
    assert spoof_default.status_code == status.HTTP_200_OK
    assert spoof_default.json()['suggested_country'] is None
    assert spoof_default.json()['detection_source'] == 'none'

    # Spoofed CDN headers from untrusted public REMOTE_ADDR ignored even when GEOIP_TRUST_CDN_HEADERS=True
    with override_settings(TRUSTED_PROXY_IPS=['10.0.0.5'], GEOIP_TRUST_CDN_HEADERS=True):
        spoof_untrusted_ip = api_client.get(
            '/api/v1/regions/detect/',
            REMOTE_ADDR='203.0.113.50',
            HTTP_CF_IPCOUNTRY='US',
        )
        assert spoof_untrusted_ip.status_code == status.HTTP_200_OK
        assert spoof_untrusted_ip.json()['suggested_country'] is None
        assert spoof_untrusted_ip.json()['detection_source'] == 'none'

        # Malformed country header from trusted IP also safely returns None
        malformed_res = api_client.get(
            '/api/v1/regions/detect/',
            REMOTE_ADDR='10.0.0.5',
            HTTP_CF_IPCOUNTRY='INVALID_999',
            HTTP_X_COUNTRY_CODE='ZZ',
        )
        assert malformed_res.json()['suggested_country'] is None

    # Valid CDN header from explicitly trusted proxy suggests DE / EUR without enabling checkout
    with override_settings(TRUSTED_PROXY_IPS=['127.0.0.1'], GEOIP_TRUST_CDN_HEADERS=True):
        detect_de = api_client.get('/api/v1/regions/detect/', HTTP_CF_IPCOUNTRY='DE')
        assert detect_de.status_code == status.HTTP_200_OK
        assert detect_de.json()['suggested_country'] == 'DE'
        assert detect_de.json()['suggested_currency'] == 'EUR'
        assert detect_de.json()['detection_source'] == 'cdn_header'
        assert detect_de.json()['checkout_enabled'] is False

    # User manual country preference overrides IP suggestion
    auth_client = APIClient()
    auth_client.force_authenticate(user=buyer_user)
    patch_res = auth_client.patch('/api/v1/users/me/', {'preferred_country': 'US'}, format='json')
    assert patch_res.status_code == status.HTTP_200_OK
    assert patch_res.json()['preferred_country'] == 'US'
    assert patch_res.json()['preferred_currency'] == 'USD'

    with override_settings(TRUSTED_PROXY_IPS=['127.0.0.1'], GEOIP_TRUST_CDN_HEADERS=True):
        detect_pref = auth_client.get('/api/v1/regions/detect/', HTTP_CF_IPCOUNTRY='DE')
        assert detect_pref.json()['preferred_country'] == 'US'
        assert detect_pref.json()['resolved_country'] == 'US'
        assert detect_pref.json()['resolved_currency'] == 'USD'

    # Invalid country/currency preference rejected
    bad_patch = auth_client.patch('/api/v1/users/me/', {'preferred_country': 'ZZ'}, format='json')
    assert bad_patch.status_code == status.HTTP_400_BAD_REQUEST


# =============================================================================
# 3. CountryGate Fail-Closed Enforcement & Dynamic Activation
# =============================================================================

def _patch_ready_country(
    monkeypatch,
    code: str,
    *,
    tax_scheme_name: str = 'VAT',
    tax_ready: bool = True,
    merchant_eligible: bool = True,
    provider_ready: bool = True,
):
    """Temporarily sets catalog readiness inside an isolated test for testing dynamic CountryGate activation."""
    from dataclasses import replace
    from platform_core.regional.choices import TaxScheme
    from platform_core.regional.payment_interface import InternationalStripePaymentRegionalConfig
    from platform_core.regional.specs import GLOBAL_COUNTRY_CATALOG
    from platform_core.regional.tax_interface import GenericCountryTaxConfig

    base = GLOBAL_COUNTRY_CATALOG[code]
    scheme = TaxScheme(tax_scheme_name) if tax_scheme_name in [s.value for s in TaxScheme] else TaxScheme.VAT
    patched = replace(
        base,
        tax_config=GenericCountryTaxConfig(
            tax_scheme=scheme,
            tax_id_label='Tax ID',
            tax_components=[scheme.value] if scheme != TaxScheme.NONE else [],
            standard_candidate_rate=Decimal('8.00') if tax_ready else None,
            tax_inclusive=(scheme != TaxScheme.SALES_TAX),
            tax_ready=tax_ready,
        ),
        payment_config=InternationalStripePaymentRegionalConfig(
            currency_code=base.default_currency.value,
            domestic_methods=['CARDS'],
            settlement_currency='GBP',
            merchant_eligible=merchant_eligible,
        ),
        tax_ready=tax_ready,
        provider_ready=provider_ready,
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, code, patched)
    return base


@pytest.mark.django_db
def test_country_gate_fail_closed_and_dynamic_us_activation(buyer_auth_client, seller_user, monkeypatch):
    # Initially US is dormant / fail-closed everywhere
    assert is_supported_country('US') is False
    us_methods = buyer_auth_client.get('/api/v1/marketplace/orders/payment-methods/?country=US&currency=USD&amount=100.00')
    assert us_methods.status_code == status.HTTP_200_OK
    online_opt = next(m for m in us_methods.json()['payment_methods'] if m['code'] == 'ONLINE')
    assert online_opt['is_available'] is False
    assert online_opt['currency'] == 'USD'  # No longer hardcoded to GBP!

    with pytest.raises(TaxEngineError):
        TaxEngineService.get_regime('US')

    # Activate US via CountryGate with test readiness satisfied
    _patch_ready_country(monkeypatch, 'US', tax_scheme_name='SALES_TAX', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.create(
        country_code='US',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        status=GateStatusChoices.ENABLED,
        allowed_currencies=['USD'],
        tax_schedule_reference='US-SALES-SCHEDULE-PENDING-REVIEW',
    )

    assert is_supported_country('US') is True
    org_us = Organisation.objects.create(
        name='US Auto Supply LLC',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='US',
        jurisdiction='US-DE',
        created_by=seller_user,
    )
    cat = PartCategory.objects.create(name=f'Global Brakes {uuid.uuid4().hex[:6]}', slug=f'global-brakes-{uuid.uuid4().hex[:6]}')
    part = SparePartListing.objects.create(
        seller=seller_user,
        organisation=org_us,
        name='US Ceramic Brake Kit',
        brand='Brembo',
        mpn=f'BRM-{uuid.uuid4().hex[:6].upper()}',
        category=cat,
        price=Decimal('120.00'),
        currency='USD',
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    # Confirm non-IN/GB SparePartListing.tax_breakdown does NOT leak Indian GST
    tb = part.tax_breakdown
    assert tb['tax_scheme'] == 'SALES_TAX'
    assert tb['gst_amount'] == Decimal('0.00')
    assert tb['cgst_amount'] == Decimal('0.00')

    # IP spoof (DE header) cannot override explicit verified checkout delivery country (US)
    checkout_res = buyer_auth_client.post(
        '/api/v1/marketplace/orders/checkout/',
        {
            'items': [{'listing_id': str(part.id), 'quantity': 1}],
            'shipping_name': 'US Buyer',
            'shipping_phone': '+12125550101',
            'shipping_address_line1': '350 Fifth Ave',
            'shipping_city': 'New York',
            'shipping_state': 'NY',
            'shipping_postal_code': '10118',
            'shipping_country': 'US',
            'currency': 'USD',
            'payment_method': PaymentMethodChoices.ONLINE,
        },
        format='json',
        HTTP_CF_IPCOUNTRY='DE',
    )
    assert checkout_res.status_code == status.HTTP_201_CREATED, checkout_res.json()
    order = Order.objects.get(order_number=checkout_res.json()['order']['order_number'])
    assert order.country_code == 'US'
    assert order.currency == 'USD'
    assert order.currency_minor_exponent == 2
    assert order.total_amount_minor == 12000
    assert order.payment_provider == 'STRIPE'
    assert order.tax_scheme == 'SALES_TAX'
    assert order.tax_breakdown['document_type'] == DocumentType.COMMERCIAL_INVOICE.value
    assert order.items.first().unit_price_minor == 12000

    # ConfiguredCountryTaxRegime blocks unauthorized tax collection when tax_ready=False
    _patch_ready_country(monkeypatch, 'US', tax_scheme_name='SALES_TAX', tax_ready=False, merchant_eligible=True, provider_ready=True)
    ctx_collect = TaxTransactionContext(
        country_code='US',
        supplier_jurisdiction='US-DE',
        supplier_tax_id='12-3456789',
        supplier_registration_state=SupplierRegistrationState.ACTIVE_MANDATORY_REGISTRATION,
        can_collect_tax=True,
        currency='USD',
        transaction_date='2026-12-24',
    )
    blocked_res = TaxEngineService.calculate_transaction_tax(
        ctx_collect,
        [TaxLineInput(line_id='1', item_type='PART', description='Brake Pad', taxable_amount=Decimal('100.00'))],
    )
    assert blocked_res.document_type == DocumentType.BLOCKED
    assert blocked_res.requires_tax_review is True


# =============================================================================
# 4. Data Integrity Check Helper Test (zero-decimal JPY Order persistence)
# =============================================================================

@pytest.mark.django_db
def test_zero_decimal_jpy_order_snapshot_and_provider_routing(buyer_user):
    order = Order.objects.create(
        buyer=buyer_user,
        order_number=f'DX-JPY-{uuid.uuid4().hex[:6].upper()}',
        currency='JPY',
        country_code='JP',
        shipping_country='Japan',
        subtotal_taxable_amount=Decimal('15000.00'),
        total_tax_amount=Decimal('0.00'),
        total_amount=Decimal('15000.00'),
    )
    assert order.currency_minor_exponent == 0
    assert order.total_amount_minor == 15000
    assert PaymentService.get_provider_for_order(order).provider_name == 'STRIPE'
    assert get_global_country_config('JP').currency_exponent == 0


@pytest.mark.django_db
def test_stripe_verify_and_refund_respect_country_gate_currencies(buyer_user, monkeypatch):
    provider = StripePaymentProvider(test_mode=True)
    jpy_order = Order.objects.create(
        buyer=buyer_user,
        order_number=f'DX-JPY-ST-{uuid.uuid4().hex[:6].upper()}',
        currency='JPY',
        country_code='JP',
        shipping_country='Japan',
        subtotal_taxable_amount=Decimal('15000'),
        total_tax_amount=Decimal('0'),
        total_amount=Decimal('15000'),
    )

    # Without JP CountryGate enabled, verify and refund fail closed
    ok_before, _, _ = provider.verify_payment(jpy_order, {'session_id': 'cs_test_1'})
    assert ok_before is False
    ref_ok_before, _, _ = provider.issue_refund('pi_test_1', Decimal('15000'), 'JPY')
    assert ref_ok_before is False

    # Enable JP via CountryGate: session, verify, and refund must all accept JPY
    _patch_ready_country(monkeypatch, 'JP', tax_scheme_name='VAT', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.create(
        country_code='JP',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        status=GateStatusChoices.ENABLED,
        allowed_currencies=['JPY'],
        tax_schedule_reference='JP-TAX-TEST',
    )
    session = provider.create_payment_session(jpy_order)
    jpy_order.payment_reference = session['provider_order_id']
    jpy_order.save(update_fields=['payment_reference'])

    ok_after, _, _ = provider.verify_payment(
        jpy_order,
        {'session_id': session['provider_order_id'], 'payment_intent_id': session['payment_intent_id']},
    )
    assert ok_after is True
    ref_ok_after, ref_id, ref_meta = provider.issue_refund(
        session['payment_intent_id'],
        Decimal('15000'),
        'JPY',
        refund_number='RF-JPY-1',
    )
    assert ref_ok_after is True
    assert ref_id.startswith('re_test_')
    assert ref_meta['amount'] == 15000


@pytest.mark.django_db
def test_non_indian_seller_part_never_receives_indian_hsn_or_gst_defaults(seller_user, monkeypatch):
    from apps.marketplace.serializers import SparePartListingSellerSerializer
    from rest_framework.test import APIRequestFactory

    _patch_ready_country(monkeypatch, 'US', tax_scheme_name='SALES_TAX', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.get_or_create(
        country_code='US',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            'status': GateStatusChoices.ENABLED,
            'allowed_currencies': ['USD'],
            'tax_schedule_reference': 'US-PART-TEST',
        },
    )
    org_us = Organisation.objects.create(
        name='US Spares Inc',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='US',
        jurisdiction='US-CA',
        created_by=seller_user,
    )
    org_us.add_member(seller_user, role=OrganisationRoleChoices.OWNER)
    cat = PartCategory.objects.create(
        name=f'Engine Oil {uuid.uuid4().hex[:6]}',
        slug=f'engine-oil-{uuid.uuid4().hex[:6]}',
    )
    req = APIRequestFactory().post('/api/v1/marketplace/seller/parts/')
    req.user = seller_user

    ser = SparePartListingSellerSerializer(
        data={
            'organisation': str(org_us.id),
            'category': str(cat.id),
            'name': 'Synthetic 5W-30 Filter',
            'brand': 'Mobil',
            'mpn': f'US-OIL-{uuid.uuid4().hex[:6].upper()}',
            'price': '49.99',
        },
        context={'request': req},
    )
    assert ser.is_valid(), ser.errors
    assert ser.validated_data['currency'] == 'USD'
    assert ser.validated_data['hsn_code'] == ''
    assert ser.validated_data['gst_rate'] == Decimal('0.00')
    assert ser.validated_data['is_tax_verified'] is False


@pytest.mark.django_db
def test_three_decimal_kwd_roundtrip_and_two_decimal_compatibility(buyer_user, seller_user, monkeypatch):
    from apps.marketplace.models import OrderItem
    from apps.marketplace.serializers import OrderSerializer, SparePartListingPublicSerializer

    _patch_ready_country(monkeypatch, 'KW', tax_scheme_name='VAT', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.get_or_create(
        country_code='KW',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            'status': GateStatusChoices.ENABLED,
            'allowed_currencies': ['KWD'],
            'tax_schedule_reference': 'KW-PART-TEST',
        },
    )
    org_kw = Organisation.objects.create(
        name='Kuwait Auto Parts Co',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='KW',
        jurisdiction='KW-KU',
        created_by=seller_user,
    )
    org_kw.add_member(seller_user, role=OrganisationRoleChoices.OWNER)
    cat = PartCategory.objects.create(
        name=f'Brake Rotor {uuid.uuid4().hex[:6]}',
        slug=f'brake-rotor-{uuid.uuid4().hex[:6]}',
    )
    part_kwd = SparePartListing.objects.create(
        seller=seller_user,
        organisation=org_kw,
        category=cat,
        name='KWD Three-Decimal Rotor',
        brand='Brembo',
        mpn=f'KWD-ROT-{uuid.uuid4().hex[:6].upper()}',
        price=Decimal('12.345'),
        currency='KWD',
        status=ListingStatusChoices.APPROVED,
    )
    part_kwd.refresh_from_db()
    assert part_kwd.price == Decimal('12.345')
    assert part_kwd.price_minor == 12345
    assert part_kwd.currency_minor_exponent == 3
    assert str(part_kwd.price) == '12.345'
    assert SparePartListingPublicSerializer(part_kwd).data['price'] == '12.345'

    kwd_order = Order.objects.create(
        buyer=buyer_user,
        order_number=f'DX-KWD-{uuid.uuid4().hex[:6].upper()}',
        currency='KWD',
        country_code='KW',
        shipping_country='Kuwait',
        subtotal_taxable_amount=Decimal('12.345'),
        total_tax_amount=Decimal('0.000'),
        total_amount=Decimal('12.345'),
    )
    OrderItem.objects.create(
        order=kwd_order,
        listing=part_kwd,
        title=part_kwd.name,
        brand=part_kwd.brand,
        mpn=part_kwd.mpn,
        quantity=1,
        unit_price=Decimal('12.345'),
        taxable_amount=Decimal('12.345'),
        tax_amount=Decimal('0.000'),
        total_amount=Decimal('12.345'),
    )
    kwd_order.refresh_from_db()
    assert kwd_order.total_amount == Decimal('12.345')
    assert kwd_order.total_amount_minor == 12345
    assert kwd_order.currency_minor_exponent == 3
    kwd_payload = OrderSerializer(kwd_order).data
    assert kwd_payload['total_amount'] == '12.345'
    assert kwd_payload['subtotal_taxable_amount'] == '12.345'

    # 2-decimal GBP orders must still return exact 2-decimal formatting (not "10.500")
    gbp_order = Order.objects.create(
        buyer=buyer_user,
        order_number=f'DX-GBP-{uuid.uuid4().hex[:6].upper()}',
        currency='GBP',
        country_code='GB',
        shipping_country='United Kingdom',
        subtotal_taxable_amount=Decimal('10.50'),
        total_tax_amount=Decimal('2.10'),
        total_amount=Decimal('12.60'),
    )
    gbp_order.refresh_from_db()
    assert str(gbp_order.total_amount) == '12.60'
    gbp_payload = OrderSerializer(gbp_order).data
    assert gbp_payload['total_amount'] == '12.60'
    assert gbp_payload['subtotal_taxable_amount'] == '10.50'


@pytest.mark.django_db
def test_workshop_refund_provider_validation_and_three_decimal_rounding(buyer_user, seller_user, monkeypatch):
    from datetime import date, timedelta
    from apps.garage.models import GarageVehicle
    from apps.identity.models import RoleChoices
    from apps.workshops.models import (
        BookingStatusChoices,
        LineItemTypeChoices,
        WorkOrder,
        WorkOrderPayment,
        WorkOrderPaymentStatusChoices,
        WorkOrderPaymentTypeChoices,
        WorkshopBooking,
        WorkshopProfile,
        WorkshopRefund,
        WorkshopRefundStatusChoices,
    )
    from apps.workshops.refund_service import WorkshopRefundService
    from apps.workshops.services import QuotationService

    with pytest.raises(DjangoValidationError):
        WorkshopRefundService.get_provider_for_currency('INR', preferred_provider='STRIPE')
    with pytest.raises(DjangoValidationError):
        WorkshopRefundService.get_provider_for_currency('GBP', preferred_provider='RAZORPAY')
    assert WorkshopRefundService.get_provider_for_currency('KWD', preferred_provider='STRIPE').provider_name == 'STRIPE'

    seller_user.add_role(RoleChoices.WORKSHOP)
    _patch_ready_country(monkeypatch, 'KW', tax_scheme_name='VAT', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.get_or_create(
        country_code='KW',
        vertical=VerticalChoices.SERVICES,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            'status': GateStatusChoices.ENABLED,
            'allowed_currencies': ['KWD'],
            'tax_schedule_reference': 'KW-SERVICES-TEST',
        },
    )
    org_kw = Organisation.objects.create(
        name='Kuwait Garage',
        type=OrganisationTypeChoices.WORKSHOP,
        country='KW',
        jurisdiction='KW-KU',
        created_by=seller_user,
    )
    org_kw.add_member(seller_user, role=OrganisationRoleChoices.OWNER)
    workshop = WorkshopProfile.objects.create(
        organisation=org_kw,
        business_name='Kuwait Precision Workshop',
        slug=f'kuwait-precision-{uuid.uuid4().hex[:6]}',
        city='Kuwait City',
        postal_code='13001',
        country='KW',
        currency='KWD',
        is_verified=True,
        is_accepting_bookings=True,
        can_collect_tax=False,
    )
    vehicle = GarageVehicle.objects.create(
        user=buyer_user,
        registration_plate=f'KW{uuid.uuid4().hex[:5].upper()}',
        make='Toyota',
        model='Land Cruiser',
        year=2023,
    )
    booking = WorkshopBooking.objects.create(
        workshop=workshop,
        buyer=buyer_user,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=3),
        status=BookingStatusChoices.REQUESTED,
    )
    quotation = QuotationService.create_or_revise_quotation(
        booking=booking,
        data={
            'requires_deposit': False,
            'line_items': [
                {
                    'item_type': LineItemTypeChoices.LABOUR,
                    'description': 'Precision Alignment',
                    'quantity': Decimal('1.00'),
                    'unit_price': Decimal('12.345'),
                }
            ],
        },
        actor=seller_user,
    )
    quotation.refresh_from_db()
    assert quotation.total_amount == Decimal('12.345')
    assert quotation.total_amount_minor == 12345
    assert quotation.currency_minor_exponent == 3

    QuotationService.issue_quotation(quotation, actor=seller_user)
    quotation.refresh_from_db()
    QuotationService.accept_quotation(quotation, buyer=buyer_user)
    wo = WorkOrder.objects.get(booking=booking)
    wop = WorkOrderPayment.objects.create(
        work_order=wo,
        payment_type=WorkOrderPaymentTypeChoices.BALANCE,
        provider='STRIPE',
        amount=Decimal('12.345'),
        currency='KWD',
        status=WorkOrderPaymentStatusChoices.SUCCESS,
        provider_payment_id=f'pi_kwd_{uuid.uuid4().hex[:8]}',
        created_by=buyer_user,
    )
    assert wop.amount_minor == 12345
    assert wop.currency_minor_exponent == 3

    wref = WorkshopRefund.objects.create(
        refund_number=f'WRF-{uuid.uuid4().hex[:8].upper()}',
        booking=booking,
        work_order=wo,
        work_order_payment=wop,
        amount=Decimal('2.111'),
        currency='KWD',
        status=WorkshopRefundStatusChoices.SUCCEEDED,
        reason='Partial adjustment',
    )
    assert wref.amount_minor == 2111
    assert wref.currency_minor_exponent == 3
    summary = WorkshopRefundService.calculate_refundable_amount(booking)
    assert summary['refundable_amount'] == '10.234'
    assert summary['currency'] == 'KWD'


@pytest.mark.django_db
def test_phase1_trusted_ip_persistence_and_manual_preference_isolation(
    api_client, buyer_user, seller_user, monkeypatch
):
    """Trusted IP suggestion persists ip_suggested_country without altering checkout destination authority."""
    buyer_user.preferred_country = 'US'
    buyer_user.preferred_currency = 'USD'
    buyer_user.save(update_fields=['preferred_country', 'preferred_currency'])

    # Untrusted CDN header must be ignored even for authenticated users
    monkeypatch.setattr(settings, 'GEOIP_TRUST_CDN_HEADERS', True)
    monkeypatch.setattr(settings, 'TRUSTED_PROXY_IPS', ['10.10.0.1'])
    api_client.force_authenticate(user=buyer_user)
    untrusted_res = api_client.get(
        '/api/v1/regions/detect/',
        HTTP_CF_IPCOUNTRY='DE',
        REMOTE_ADDR='203.0.113.5',
    )
    assert untrusted_res.status_code == 200
    assert untrusted_res.data['suggested_country'] is None
    buyer_user.refresh_from_db()
    assert buyer_user.ip_suggested_country == ''

    # Trusted proxy header persists ip_suggested_country cleanly while keeping preferred_country separate
    trusted_res = api_client.get(
        '/api/v1/regions/detect/',
        HTTP_CF_IPCOUNTRY='US',
        REMOTE_ADDR='10.10.0.1',
    )
    assert trusted_res.status_code == 200
    assert trusted_res.data['suggested_country'] == 'US'
    assert trusted_res.data['suggested_currency'] == 'USD'
    assert trusted_res.data['ip_suggested_country'] == 'US'
    assert trusted_res.data['preferred_country'] == 'US'
    assert trusted_res.data['checkout_enabled'] is False
    buyer_user.refresh_from_db()
    assert buyer_user.ip_suggested_country == 'US'
    assert buyer_user.preferred_country == 'US'
    assert buyer_user.preferred_currency == 'USD'

    # Authoritative IN checkout ignores user's US preference / IP suggestion and rejects USD override
    org_in = Organisation.objects.create(
        name='India Trusted Seller',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='IN',
        jurisdiction='IN-MH',
        created_by=seller_user,
    )
    category = PartCategory.objects.create(
        name=f'Brakes-{uuid.uuid4().hex[:6]}',
        slug=f'brakes-{uuid.uuid4().hex[:6]}',
    )
    part_in = SparePartListing.objects.create(
        seller=seller_user,
        organisation=org_in,
        category=category,
        name='India Brake Disc',
        brand='Brembo',
        mpn=f'BRM-{uuid.uuid4().hex[:6]}',
        price=Decimal('1500.00'),
        currency='INR',
        hsn_code='8708',
        gst_rate=Decimal('18.00'),
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    bad_checkout = api_client.post(
        '/api/v1/marketplace/orders/checkout/',
        {
            'items': [{'listing_id': str(part_in.id), 'quantity': 1}],
            'payment_method': 'ONLINE',
            'currency': 'USD',
            'place_of_supply': 'MH',
            'shipping_name': 'India Buyer',
            'shipping_phone': '+91 9876543210',
            'shipping_address_line1': '10 MG Road',
            'shipping_city': 'Mumbai',
            'shipping_state': 'MH',
            'shipping_postal_code': '400001',
            'shipping_country': 'India',
        },
        format='json',
    )
    assert bad_checkout.status_code == 400


@pytest.mark.django_db
def test_phase2_provider_readiness_webhook_secret_validation_and_live_eligibility(
    buyer_user, seller_user, monkeypatch
):
    """Validates key-pair mismatch rejection, webhook secret live checks, readiness command, and live eligibility."""
    from datetime import date, timedelta
    from io import StringIO
    from django.core.management import call_command
    from apps.garage.models import GarageVehicle
    from apps.identity.models import RoleChoices
    from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider
    from apps.marketplace.payments.stripe_provider import StripePaymentProvider
    from apps.marketplace.payments.service import PaymentService
    from apps.workshops.deposit_service import WorkshopDepositPaymentService
    from apps.workshops.models import (
        BookingStatusChoices,
        LineItemTypeChoices,
        WorkOrder,
        WorkshopBooking,
        WorkshopProfile,
    )
    from apps.workshops.services import QuotationService
    from apps.workshops.settlement_service import WorkOrderSettlementService
    from platform_core.regional.specs import GLOBAL_COUNTRY_CATALOG

    assert len(GLOBAL_COUNTRY_CATALOG) == 49

    # 1. Stripe key-pair live/test mismatch must raise ValidationError
    with pytest.raises(DjangoValidationError):
        StripePaymentProvider(publishable_key='pk_test_real123456789', secret_key='sk_live_real123456789')
    with pytest.raises(DjangoValidationError):
        StripePaymentProvider(publishable_key='pk_live_real123456789', secret_key='sk_test_real123456789')

    # 2. Live readiness rejects placeholder/test webhook secrets when test_mode=False
    monkeypatch.setattr(settings, 'DEBUG', False)
    monkeypatch.setattr(settings, 'IS_TESTING', False)
    monkeypatch.setattr(settings, 'PAYMENT_TEST_MODE', False)

    stripe_bad_wh = StripePaymentProvider(
        publishable_key='pk_live_1234567890',
        secret_key='sk_live_1234567890',
        webhook_secret='whsec_test_placeholder_secret',
    )
    assert stripe_bad_wh.is_ready is False
    assert stripe_bad_wh.has_valid_webhook_secret is False

    stripe_live = StripePaymentProvider(
        publishable_key='pk_live_1234567890',
        secret_key='sk_live_1234567890',
        webhook_secret='whsec_live_supersecret_987654',
    )
    assert stripe_live.is_ready is True
    assert stripe_live.has_valid_webhook_secret is True

    rzp_bad_wh = RazorpayPaymentProvider(
        key_id='rzp_live_1234567890',
        key_secret='rzp_live_secret_123456',
        webhook_secret='rzp_test_webhook_secret',
    )
    assert rzp_bad_wh.is_ready is False
    assert rzp_bad_wh.has_valid_webhook_secret is False

    # 3. Even if CountryGate enables US dynamically, live mode blocks unverified provider_ready / merchant_eligible
    from platform_core.regional.specs import GLOBAL_COUNTRY_CATALOG

    base_us = _patch_ready_country(monkeypatch, 'US', tax_scheme_name='SALES_TAX', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.get_or_create(
        country_code='US',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            'status': GateStatusChoices.ENABLED,
            'allowed_currencies': ['USD'],
            'tax_schedule_reference': 'US-PARTS-LIVE-BLOCK',
        },
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, 'US', base_us)
    monkeypatch.setattr(settings, 'STRIPE_PUBLISHABLE_KEY', 'pk_live_1234567890')
    monkeypatch.setattr(settings, 'STRIPE_SECRET_KEY', 'sk_live_1234567890')
    monkeypatch.setattr(settings, 'STRIPE_WEBHOOK_SECRET', 'whsec_live_supersecret_987654')

    us_avail = PaymentService.get_online_payment_availability('US', 'USD')
    assert us_avail['is_available'] is False
    assert us_avail['reason_code'] == PaymentService.REASON_PROVIDER_NOT_ELIGIBLE

    caps = stripe_live.get_account_capabilities('US', 'USD')
    assert caps['provider_ready'] is False
    assert caps['merchant_eligible'] is False
    assert caps['live_eligible'] is False

    # Baseline GB with live Stripe keys passes eligibility
    gb_avail = PaymentService.get_online_payment_availability('GB', 'GBP')
    assert gb_avail['is_available'] is True

    # Workshop deposit & settlement live eligibility guard blocks unverified market even when gate exists
    _patch_ready_country(monkeypatch, 'US', tax_scheme_name='SALES_TAX', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.get_or_create(
        country_code='US',
        vertical=VerticalChoices.SERVICES,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            'status': GateStatusChoices.ENABLED,
            'allowed_currencies': ['USD'],
            'tax_schedule_reference': 'US-SERVICES-LIVE-BLOCK',
        },
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, 'US', base_us)
    seller_user.add_role(RoleChoices.WORKSHOP)
    org_us = Organisation.objects.create(
        name='US Garage Gate Test',
        type=OrganisationTypeChoices.WORKSHOP,
        country='US',
        jurisdiction='US-CA',
        created_by=seller_user,
    )
    org_us.add_member(seller_user, role=OrganisationRoleChoices.OWNER)
    ws_us = WorkshopProfile.objects.create(
        organisation=org_us,
        business_name='Cal Garage',
        slug=f'cal-garage-{uuid.uuid4().hex[:6]}',
        city='Los Angeles',
        postal_code='90001',
        country='US',
        currency='USD',
        is_verified=True,
        is_accepting_bookings=True,
        can_collect_tax=False,
    )
    vehicle = GarageVehicle.objects.create(
        user=buyer_user,
        registration_plate=f'US{uuid.uuid4().hex[:5].upper()}',
        make='Ford',
        model='Mustang',
        year=2024,
    )
    booking = WorkshopBooking.objects.create(
        workshop=ws_us,
        buyer=buyer_user,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=2),
        status=BookingStatusChoices.REQUESTED,
    )
    quotation = QuotationService.create_or_revise_quotation(
        booking=booking,
        data={
            'requires_deposit': True,
            'deposit_percentage': Decimal('20.00'),
            'line_items': [
                {
                    'item_type': LineItemTypeChoices.LABOUR,
                    'description': 'Brake Service',
                    'quantity': Decimal('1.00'),
                    'unit_price': Decimal('200.00'),
                }
            ],
        },
        actor=seller_user,
    )
    quotation = QuotationService.issue_quotation(quotation, actor=seller_user)
    quotation.refresh_from_db()
    with pytest.raises(DjangoValidationError, match='not verified|not yet approved'):
        WorkshopDepositPaymentService.create_deposit_session(quotation, buyer=buyer_user)

    quotation_no_dep = QuotationService.create_or_revise_quotation(
        booking=booking,
        data={
            'requires_deposit': False,
            'line_items': [
                {
                    'item_type': LineItemTypeChoices.LABOUR,
                    'description': 'Brake Service (No Deposit)',
                    'quantity': Decimal('1.00'),
                    'unit_price': Decimal('200.00'),
                }
            ],
        },
        actor=seller_user,
    )
    quotation_no_dep = QuotationService.issue_quotation(quotation_no_dep, actor=seller_user)
    quotation_no_dep.refresh_from_db()
    QuotationService.accept_quotation(quotation_no_dep, buyer=buyer_user)
    work_order = WorkOrder.objects.get(booking=booking)
    with pytest.raises(DjangoValidationError, match='not verified|not yet approved'):
        WorkOrderSettlementService.create_settlement_session(work_order, buyer=buyer_user)

    # 4. Read-only readiness command never prints secret values
    out = StringIO()
    call_command('check_payment_readiness', '--json', stdout=out)
    report = json.loads(out.getvalue())
    assert report['total_registered_countries'] == 49
    assert 'whsec_live_supersecret_987654' not in out.getvalue()


@pytest.mark.django_db
def test_phase2_razorpay_webhook_minor_unit_validation(buyer_user, monkeypatch):
    """Razorpay webhook verification uses currency minor-unit math via to_minor_units."""
    from apps.marketplace.models import Order, OrderStatusChoices, PaymentMethodChoices, PaymentStatusChoices
    from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider
    from apps.marketplace.payments.service import PaymentService

    wh_secret = 'rzp_wh_live_unit_test_secret'
    monkeypatch.setattr(settings, 'RAZORPAY_WEBHOOK_SECRET', wh_secret)

    provider = RazorpayPaymentProvider(
        key_id='rzp_test_unit123456',
        key_secret='rzp_test_secret123456',
        webhook_secret=wh_secret,
    )
    assert provider._to_paise(Decimal('123.45')) == 12345

    order = Order.objects.create(
        buyer=buyer_user,
        order_number=f'ORD-RZP-MU-{uuid.uuid4().hex[:6].upper()}',
        subtotal_taxable_amount=Decimal('100.00'),
        total_tax_amount=Decimal('18.00'),
        total_amount=Decimal('118.00'),
        currency='INR',
        country_code='IN',
        shipping_country='India',
        payment_method=PaymentMethodChoices.ONLINE,
        payment_status=PaymentStatusChoices.PENDING,
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        payment_reference='order_rzp_minor_test_1',
    )
    bad_payload = json.dumps({
        'event': 'payment.captured',
        'payload': {
            'payment': {
                'entity': {
                    'id': 'pay_rzp_minor_1',
                    'order_id': 'order_rzp_minor_test_1',
                    'amount': 11801,
                    'currency': 'INR',
                }
            }
        },
    }).encode('utf-8')
    sig = hmac.new(wh_secret.encode('utf-8'), bad_payload, hashlib.sha256).hexdigest()
    ok, code, body = PaymentService.process_webhook(
        'RAZORPAY',
        bad_payload,
        {'X-Razorpay-Signature': sig},
    )
    assert ok is False
    assert code == 400
    assert 'mismatch' in body['error'].lower()


@pytest.mark.django_db
def test_phase3_country_gate_activation_validation_blocks_unready_markets(monkeypatch):
    """CountryGate cannot move to ENABLED unless provider_ready, merchant_eligible, tax_ready, methods, and currency align."""
    from datetime import timedelta
    from django.utils import timezone
    from apps.commercial.choices import RoleProfileStatusChoices
    from apps.commercial.errors import CommercialRuleViolation
    from apps.commercial.models import CountryGate, PartyRoleProfile
    from apps.commercial.services import gates, roles
    from apps.identity.models import RoleChoices, User
    from platform_core.regional.choices import TaxScheme
    from platform_core.regional.payment_interface import InternationalStripePaymentRegionalConfig
    from platform_core.regional.specs import CountrySpecification, GLOBAL_COUNTRY_CATALOG
    from platform_core.regional.tax_interface import GenericCountryTaxConfig

    maker = User.objects.create_user(
        email=f'gate-maker-{uuid.uuid4().hex[:6]}@driverxtra.test',
        password='StrongTestPassword123!',
        first_name='Gate',
        last_name='Maker',
        is_staff=True,
    )
    checker = User.objects.create_user(
        email=f'gate-checker-{uuid.uuid4().hex[:6]}@driverxtra.test',
        password='StrongTestPassword123!',
        first_name='Gate',
        last_name='Checker',
        is_staff=True,
    )
    checker.add_role(RoleChoices.ADMIN)

    profile = roles.create_profile(
        {
            'code': f'DE-PARTS-TEST-{uuid.uuid4().hex[:4].upper()}',
            'name': 'DE Parts Facilitated',
            'profile_type': 'FACILITATED_ORDER',
            'country_code': 'DE',
            'vertical': 'PARTS',
            'seller_of_record': 'THIRD_PARTY_SELLER',
            'service_performer': 'NONE',
            'platform_role': 'MARKETPLACE_FACILITATOR',
            'payment_role': 'PSP_DIRECT_SETTLEMENT',
            'tax_party': 'SELLER',
            'invoice_issuer': 'SELLER',
            'legal_memo_reference': 'MEMO-DE-TEST',
            'effective_from': timezone.now() - timedelta(days=1),
        },
        maker,
    )
    roles.transition_profile(profile, RoleProfileStatusChoices.APPROVED, checker, 'Approved', approval_reference='GC-DE')

    gate = gates.create_gate(
        {
            'country_code': 'DE',
            'vertical': VerticalChoices.PARTS,
            'capability': GateCapabilityChoices.BINDING_QUOTE,
            'allowed_currencies': ['EUR'],
            'tax_schedule_reference': 'DE-VAT-SCHEDULE-TEST',
        },
        maker,
    )
    for step in (
        GateStatusChoices.LEGALLY_REVIEWED,
        GateStatusChoices.PARTNER_VERIFIED,
        GateStatusChoices.FINANCE_SIGNED,
        GateStatusChoices.TECHNICAL_REHEARSED,
    ):
        gate = gates.transition_gate(gate, step, maker, f'{step} ok', evidence_reference=f'EVID-{step}')

    # 1. Default DE fails with PROVIDER_NOT_READY
    with pytest.raises(CommercialRuleViolation) as exc_prov:
        gates.transition_gate(gate, GateStatusChoices.ENABLED, checker, 'Attempt enable without provider readiness')
    assert exc_prov.value.rule == 'PROVIDER_NOT_READY'

    # Model clean() also rejects ENABLED for unready country
    unready_model = CountryGate(
        country_code='DE',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.DISCOVERY,
        status=GateStatusChoices.ENABLED,
        allowed_currencies=['EUR'],
        tax_schedule_reference='DE-VAT-SCHEDULE-TEST',
    )
    with pytest.raises(DjangoValidationError):
        unready_model.full_clean()

    # 2. provider_ready=True but merchant_eligible=False -> MERCHANT_NOT_ELIGIBLE
    from dataclasses import replace

    base_de = GLOBAL_COUNTRY_CATALOG['DE']
    de_no_merchant = replace(
        base_de,
        payment_config=InternationalStripePaymentRegionalConfig(
            currency_code='EUR',
            domestic_methods=['CARDS'],
            settlement_currency='GBP',
            merchant_eligible=False,
        ),
        tax_ready=False,
        provider_ready=True,
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, 'DE', de_no_merchant)
    with pytest.raises(CommercialRuleViolation) as exc_merch:
        gates.transition_gate(gate, GateStatusChoices.ENABLED, checker, 'Attempt enable without merchant eligibility')
    assert exc_merch.value.rule == 'MERCHANT_NOT_ELIGIBLE'

    # 3. provider_ready=True & merchant_eligible=True but tax_ready=False -> TAX_NOT_READY
    de_no_tax = replace(
        base_de,
        tax_config=GenericCountryTaxConfig(
            tax_scheme=TaxScheme.NONE,
            tax_id_label='Tax ID',
            tax_components=[],
            standard_candidate_rate=None,
            tax_inclusive=True,
            tax_ready=False,
        ),
        payment_config=InternationalStripePaymentRegionalConfig(
            currency_code='EUR',
            domestic_methods=['CARDS'],
            settlement_currency='GBP',
            merchant_eligible=True,
        ),
        tax_ready=False,
        provider_ready=True,
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, 'DE', de_no_tax)
    with pytest.raises(CommercialRuleViolation) as exc_tax:
        gates.transition_gate(gate, GateStatusChoices.ENABLED, checker, 'Attempt enable without tax readiness')
    assert exc_tax.value.rule == 'TAX_NOT_READY'

    # 4. Unsupported currency/provider combination (e.g. GB with INR)
    gb_profile = roles.create_profile(
        {
            'code': f'GB-PARTS-MISMATCH-{uuid.uuid4().hex[:4].upper()}',
            'name': 'GB Parts Role',
            'profile_type': 'FACILITATED_ORDER',
            'country_code': 'GB',
            'vertical': 'PARTS',
            'seller_of_record': 'THIRD_PARTY_SELLER',
            'service_performer': 'NONE',
            'platform_role': 'MARKETPLACE_FACILITATOR',
            'payment_role': 'PSP_DIRECT_SETTLEMENT',
            'tax_party': 'SELLER',
            'invoice_issuer': 'SELLER',
            'legal_memo_reference': 'MEMO-GB-TEST',
            'effective_from': timezone.now() - timedelta(days=1),
        },
        maker,
    )
    roles.transition_profile(gb_profile, RoleProfileStatusChoices.APPROVED, checker, 'Approved', approval_reference='GC-GB')
    bad_gb_gate = gates.create_gate(
        {
            'country_code': 'GB',
            'vertical': VerticalChoices.PARTS,
            'capability': GateCapabilityChoices.BINDING_QUOTE,
            'allowed_currencies': ['INR'],
            'tax_schedule_reference': 'GB-VAT-TEST',
        },
        maker,
    )
    for step in (
        GateStatusChoices.LEGALLY_REVIEWED,
        GateStatusChoices.PARTNER_VERIFIED,
        GateStatusChoices.FINANCE_SIGNED,
        GateStatusChoices.TECHNICAL_REHEARSED,
    ):
        bad_gb_gate = gates.transition_gate(bad_gb_gate, step, maker, f'{step} ok', evidence_reference=f'EVID-GB-{step}')
    with pytest.raises(CommercialRuleViolation) as exc_curr:
        gates.transition_gate(bad_gb_gate, GateStatusChoices.ENABLED, checker, 'Attempt mismatched INR for GB')
    assert exc_curr.value.rule == 'CURRENCY_COUNTRY_MISMATCH'


@pytest.mark.django_db
def test_phase3_advertising_country_isolation_pricing_and_payment_blocking(
    api_client, buyer_user, seller_user, monkeypatch
):
    """Unknown/unsupported advertising markets never default to GB or UK VAT and cannot create paid sessions."""
    from datetime import date
    from apps.catalogue.models import VehicleMake, VehicleModel
    from apps.marketplace.advertising_pricing import (
        calculate_campaign_pricing,
        get_advertising_country_readiness,
        normalize_advertising_country,
    )
    from apps.marketplace.advertising_service import AdvertisingCampaignService
    from apps.marketplace.models import (
        AdvertisingCampaign,
        CampaignPaymentStatusChoices,
        CampaignStatusChoices,
        CampaignTypeChoices,
        VehicleListing,
    )
    from apps.marketplace.serializers import AdvertisingCampaignSerializer

    # 1. Unknown/blank advertising country never falls back to GB
    with pytest.raises(ValueError, match='country_code is required'):
        normalize_advertising_country('', None)
    with pytest.raises(ValueError, match='Unsupported or unknown advertising country'):
        normalize_advertising_country('ZZ')
    with pytest.raises(ValueError, match='requires|required|country_code|not configured|Unsupported'):
        calculate_campaign_pricing(currency='USD', country_code='US', package_code='7_DAYS')

    us_readiness = get_advertising_country_readiness('US')
    assert us_readiness['advertising_ready'] is False
    assert us_readiness['pricing_configured'] is False
    assert us_readiness['tax_configured'] is False
    assert len(us_readiness['blocking_reasons']) >= 3

    # 2. Unsupported advertising market (even with a PARTS gate) still blocks ADVERTISING creation & payments
    from platform_core.regional.specs import GLOBAL_COUNTRY_CATALOG

    base_us = _patch_ready_country(monkeypatch, 'US', tax_scheme_name='SALES_TAX', tax_ready=True, merchant_eligible=True, provider_ready=True)
    CountryGate.objects.get_or_create(
        country_code='US',
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            'status': GateStatusChoices.ENABLED,
            'allowed_currencies': ['USD'],
            'tax_schedule_reference': 'US-PARTS-ADV-BLOCK-TEST',
        },
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, 'US', base_us)
    org_us = Organisation.objects.create(
        name='US Auto Dealer',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='US',
        jurisdiction='US-NY',
        created_by=seller_user,
    )
    org_us.add_member(seller_user, role=OrganisationRoleChoices.OWNER)

    with pytest.raises(Exception):
        AdvertisingCampaignService.create_campaign(
            seller=seller_user,
            organisation=org_us,
            title='US Promo Blocked',
            campaign_type=CampaignTypeChoices.VEHICLES,
            currency='USD',
            target_country='US',
        )

    # Ambiguous EUR without org never borrows GB or 20% UK VAT when serialized
    ambiguous_eur_camp = AdvertisingCampaign.objects.create(
        seller=seller_user,
        organisation=None,
        title='Dormant Unqualified EUR',
        campaign_type=CampaignTypeChoices.VEHICLES,
        status=CampaignStatusChoices.APPROVED,
        start_date=date(2027, 1, 1),
        end_date=date(2027, 1, 8),
        currency='EUR',
        total_budget_minor=5000,
        daily_rate_minor=714,
        package_code='7_DAYS',
        payment_status=CampaignPaymentStatusChoices.UNPAID,
    )
    ambig_serialized = AdvertisingCampaignSerializer(ambiguous_eur_camp).data
    assert ambig_serialized['target_country'] == ''
    assert ambig_serialized['tax_regime'] == 'UNCONFIGURED'
    assert ambig_serialized['tax_rate_percent'] == 0.0
    assert ambig_serialized['tax_amount_minor'] == 0

    # Even if an org uses IN org with GBP currency, reject org-country / currency mismatch
    org_in = Organisation.objects.create(
        name='India Motors',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='IN',
        jurisdiction='IN-MH',
        created_by=seller_user,
    )
    org_in.add_member(seller_user, role=OrganisationRoleChoices.OWNER)
    with pytest.raises(Exception):
        AdvertisingCampaignService.create_campaign(
            seller=seller_user,
            organisation=org_in,
            title='Mismatched Currency Campaign',
            campaign_type=CampaignTypeChoices.VEHICLES,
            currency='GBP',
            target_country='GB',
        )

    # Legacy/hypothetical unsupported record serializes UNCONFIGURED tax instead of UK 20% VAT
    legacy_us_camp = AdvertisingCampaign.objects.create(
        seller=seller_user,
        organisation=org_us,
        title='Legacy Dormant US',
        campaign_type=CampaignTypeChoices.VEHICLES,
        status=CampaignStatusChoices.APPROVED,
        start_date=date(2027, 1, 1),
        end_date=date(2027, 1, 8),
        currency='USD',
        total_budget_minor=5000,
        daily_rate_minor=714,
        package_code='7_DAYS',
        payment_status=CampaignPaymentStatusChoices.UNPAID,
    )
    serialized = AdvertisingCampaignSerializer(legacy_us_camp).data
    assert serialized['target_country'] == 'US'
    assert serialized['tax_regime'] == 'UNCONFIGURED'
    assert serialized['tax_rate_percent'] == 0.0
    assert serialized['tax_amount_minor'] == 0

    with pytest.raises(Exception):
        AdvertisingCampaignService.create_payment_session(legacy_us_camp)

    # 3. India and UK pricing & campaign workflows remain intact
    in_quote = calculate_campaign_pricing(currency='INR', target_country='IN', package_code='7_DAYS')
    assert in_quote['country'] == 'IN'
    assert in_quote['tax_regime'] == 'Indian GST'
    assert in_quote['sac_code'] == '998365'

    gb_quote = calculate_campaign_pricing(currency='GBP', target_country='GB', package_code='7_DAYS')
    assert gb_quote['country'] == 'GB'
    assert gb_quote['tax_regime'] == 'UK VAT'

    make = VehicleMake.objects.create(name=f'Honda-{uuid.uuid4().hex[:5]}')
    model = VehicleModel.objects.create(make=make, name=f'City-{uuid.uuid4().hex[:5]}', year_start=2020)
    v_in = VehicleListing.objects.create(
        seller=seller_user,
        organisation=org_in,
        title='2024 Honda City IN',
        make=make,
        model=model,
        year=2024,
        price=Decimal('1200000.00'),
        currency='INR',
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    in_camp = AdvertisingCampaignService.create_campaign(
        seller=seller_user,
        organisation=org_in,
        title='Mumbai Showcase',
        campaign_type=CampaignTypeChoices.VEHICLES,
        package_code='7_DAYS',
        listing_ids=[v_in.id],
    )
    assert in_camp.currency == 'INR'
    in_camp.status = CampaignStatusChoices.APPROVED
    in_camp.save(update_fields=['status'])
    in_session = AdvertisingCampaignService.create_payment_session(in_camp)
    assert in_session['provider'] == 'RAZORPAY'

    # Pricing quote endpoint rejects mismatched country/currency and preserves IN/GB
    bad_quote_res = api_client.post(
        '/api/v1/marketplace/advertising/pricing-quote/',
        {'currency': 'GBP', 'target_country': 'IN', 'package_code': '7_DAYS'},
        format='json',
    )
    assert bad_quote_res.status_code == 400
    ok_quote_res = api_client.post(
        '/api/v1/marketplace/advertising/pricing-quote/',
        {'currency': 'INR', 'target_country': 'IN', 'package_code': '7_DAYS'},
        format='json',
    )
    assert ok_quote_res.status_code == 200
    assert ok_quote_res.data['country'] == 'IN'


@pytest.mark.django_db
def test_phase3_admin_regional_readiness_endpoint_permissions_and_non_secret_output(
    api_client, buyer_user, staff_user
):
    """Admin readiness endpoint exposes 49 countries and blocking reasons strictly to staff/admin without secrets."""
    api_client.force_authenticate(user=buyer_user)
    buyer_res = api_client.get('/api/v1/regions/admin/readiness/')
    assert buyer_res.status_code == 403

    api_client.force_authenticate(user=staff_user)
    staff_res = api_client.get('/api/v1/regions/admin/readiness/')
    assert staff_res.status_code == 200
    payload = staff_res.json()
    assert payload['summary']['total_countries'] == 49
    assert payload['summary']['enabled_checkout_count'] == 2
    assert payload['summary']['advertising_ready_count'] == 2

    by_code = {c['country_code']: c for c in payload['countries']}
    assert by_code['IN']['provider_ready'] is True
    assert by_code['IN']['merchant_eligible'] is True
    assert by_code['IN']['tax_ready'] is True
    assert by_code['IN']['advertising_ready'] is True
    assert by_code['IN']['checkout_enabled'] is True

    assert by_code['GB']['provider_ready'] is True
    assert by_code['GB']['advertising_ready'] is True

    assert by_code['US']['provider_ready'] is False
    assert by_code['US']['merchant_eligible'] is False
    assert by_code['US']['tax_ready'] is False
    assert by_code['US']['advertising_ready'] is False
    assert by_code['US']['checkout_enabled'] is False
    assert len(by_code['US']['blocking_reasons']) >= 3

    # Verify no secret substrings leak
    serialized = json.dumps(payload)
    assert 'sk_test_' not in serialized and 'sk_live_' not in serialized and 'whsec_' not in serialized


@pytest.mark.django_db
def test_phase3_hardening_country_gate_orm_cannot_bypass_readiness():
    """Direct ORM create, save, update(), bulk_create(), and bulk_update() cannot persist an unready ENABLED gate."""
    before_count = CountryGate.objects.count()

    # 1. Direct objects.create() with status=ENABLED on unready country (DE) must fail
    with pytest.raises(DjangoValidationError):
        CountryGate.objects.create(
            country_code='DE',
            vertical=VerticalChoices.PARTS,
            capability=GateCapabilityChoices.BINDING_QUOTE,
            status=GateStatusChoices.ENABLED,
            allowed_currencies=['EUR'],
            tax_schedule_reference='DE-VAT-TEST',
        )
    assert CountryGate.objects.count() == before_count

    # Missing tax_schedule_reference / empty currencies / mismatched currency / regulated vertical also rejected
    for bad_kwargs in (
        {'country_code': 'GB', 'vertical': VerticalChoices.PARTS, 'capability': GateCapabilityChoices.BINDING_QUOTE, 'allowed_currencies': ['GBP'], 'tax_schedule_reference': ''},
        {'country_code': 'GB', 'vertical': VerticalChoices.PARTS, 'capability': GateCapabilityChoices.BINDING_QUOTE, 'allowed_currencies': [], 'tax_schedule_reference': 'GB-VAT'},
        {'country_code': 'GB', 'vertical': VerticalChoices.PARTS, 'capability': GateCapabilityChoices.BINDING_QUOTE, 'allowed_currencies': ['INR'], 'tax_schedule_reference': 'GB-VAT'},
        {'country_code': 'GB', 'vertical': VerticalChoices.FINANCE_INSURANCE, 'capability': GateCapabilityChoices.REGULATED_REFERRAL, 'allowed_currencies': ['GBP'], 'tax_schedule_reference': 'GB-FIN'},
    ):
        with pytest.raises(DjangoValidationError):
            CountryGate.objects.create(status=GateStatusChoices.ENABLED, **bad_kwargs)
    assert CountryGate.objects.count() == before_count

    # 2. Two-step save() and save(update_fields=['status']) on an existing DESIGNED gate must fail
    draft_de = CountryGate.objects.create(
        country_code='DE',
        vertical=VerticalChoices.SERVICES,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        status=GateStatusChoices.DESIGNED,
        allowed_currencies=['EUR'],
        tax_schedule_reference='DE-TAX',
    )
    draft_de.status = GateStatusChoices.ENABLED
    with pytest.raises(DjangoValidationError):
        draft_de.save()
    with pytest.raises(DjangoValidationError):
        draft_de.save(update_fields=['status'])
    draft_de.refresh_from_db()
    assert draft_de.status == GateStatusChoices.DESIGNED

    # 3. QuerySet.update(status='ENABLED') must NOT bypass clean()
    with pytest.raises(DjangoValidationError):
        CountryGate.objects.filter(pk=draft_de.pk).update(status=GateStatusChoices.ENABLED)
    draft_de.refresh_from_db()
    assert draft_de.status == GateStatusChoices.DESIGNED

    # 4. bulk_create() and bulk_update() must NOT bypass clean()
    with pytest.raises(DjangoValidationError):
        CountryGate.objects.bulk_create([
            CountryGate(
                country_code='US',
                vertical=VerticalChoices.SERVICES,
                capability=GateCapabilityChoices.BINDING_QUOTE,
                status=GateStatusChoices.ENABLED,
                allowed_currencies=['USD'],
                tax_schedule_reference='US-TAX',
            )
        ])
    draft_de.status = GateStatusChoices.ENABLED
    with pytest.raises(DjangoValidationError):
        CountryGate.objects.bulk_update([draft_de], ['status'])
    draft_de.refresh_from_db()
    assert draft_de.status == GateStatusChoices.DESIGNED

    # 5. Mutating an already-ENABLED ready gate (GB) into an invalid currency or blank schedule must fail,
    #    while suspending it via update() remains permitted.
    gb_gate = CountryGate.objects.create(
        country_code='GB',
        vertical=VerticalChoices.EV,
        capability=GateCapabilityChoices.DISCOVERY,
        status=GateStatusChoices.ENABLED,
        allowed_currencies=['GBP'],
        tax_schedule_reference='GB-EV-VAT',
    )
    with pytest.raises(DjangoValidationError):
        CountryGate.objects.filter(pk=gb_gate.pk).update(allowed_currencies=['USD'])
    with pytest.raises(DjangoValidationError):
        CountryGate.objects.filter(pk=gb_gate.pk).update(tax_schedule_reference='')
    gb_gate.allowed_currencies = ['INR']
    with pytest.raises(DjangoValidationError):
        gb_gate.save(update_fields=['allowed_currencies'])

    CountryGate.objects.filter(pk=gb_gate.pk).update(status=GateStatusChoices.SUSPENDED)
    gb_gate.refresh_from_db()
    assert gb_gate.status == GateStatusChoices.SUSPENDED


@pytest.mark.django_db
def test_phase3_hardening_transition_gate_governance_preserved():
    """Valid transition_gate() governance (evidence, finance sign-off, maker-checker) works when ready."""
    from datetime import timedelta
    from django.utils import timezone
    from apps.commercial.choices import RoleProfileStatusChoices
    from apps.commercial.errors import CommercialRuleViolation
    from apps.commercial.models import CountryGateTransition
    from apps.commercial.services import gates, roles
    from apps.identity.models import RoleChoices, User

    maker = User.objects.create_user(
        email=f'gov-maker-{uuid.uuid4().hex[:6]}@driverxtra.test',
        password='StrongTestPassword123!',
        first_name='Gov',
        last_name='Maker',
        is_staff=True,
    )
    checker = User.objects.create_user(
        email=f'gov-checker-{uuid.uuid4().hex[:6]}@driverxtra.test',
        password='StrongTestPassword123!',
        first_name='Gov',
        last_name='Checker',
        is_staff=True,
    )
    checker.add_role(RoleChoices.ADMIN)

    profile = roles.create_profile(
        {
            'code': f'GB-ROADSIDE-{uuid.uuid4().hex[:4].upper()}',
            'name': 'GB Roadside Facilitated',
            'profile_type': 'SOFTWARE_ONLY',
            'country_code': 'GB',
            'vertical': 'ROADSIDE',
            'seller_of_record': 'PLATFORM',
            'service_performer': 'PLATFORM',
            'platform_role': 'SOFTWARE_PROVIDER',
            'payment_role': 'SUBSCRIPTION_BILLING',
            'tax_party': 'PLATFORM',
            'invoice_issuer': 'PLATFORM',
            'legal_memo_reference': 'MEMO-GB-ROADSIDE',
            'effective_from': timezone.now() - timedelta(days=1),
        },
        maker,
    )
    roles.transition_profile(profile, RoleProfileStatusChoices.APPROVED, checker, 'Approved', approval_reference='GC-GB-RS')

    gate = gates.create_gate(
        {
            'country_code': 'GB',
            'vertical': VerticalChoices.ROADSIDE,
            'capability': GateCapabilityChoices.BINDING_QUOTE,
            'allowed_currencies': ['GBP'],
            'tax_schedule_reference': 'GB-VAT-ROADSIDE',
        },
        maker,
    )

    # Missing evidence fails
    with pytest.raises(CommercialRuleViolation) as exc_ev:
        gates.transition_gate(gate, GateStatusChoices.LEGALLY_REVIEWED, maker, 'Legal ok', evidence_reference='')
    assert exc_ev.value.rule == 'EVIDENCE_REQUIRED'

    # Complete all 4 governance steps by maker
    for step in (
        GateStatusChoices.LEGALLY_REVIEWED,
        GateStatusChoices.PARTNER_VERIFIED,
        GateStatusChoices.FINANCE_SIGNED,
        GateStatusChoices.TECHNICAL_REHEARSED,
    ):
        gate = gates.transition_gate(gate, step, maker, f'{step} ok', evidence_reference=f'EVID-{step}')

    # Maker cannot self-enable after recording FINANCE_SIGNED
    with pytest.raises(CommercialRuleViolation) as exc_sod:
        gates.transition_gate(gate, GateStatusChoices.ENABLED, maker, 'Self enable')
    assert exc_sod.value.rule == 'SEPARATION_OF_DUTIES'

    # Separate checker succeeds when all readiness & governance conditions pass
    gate = gates.transition_gate(gate, GateStatusChoices.ENABLED, checker, 'Checker go-live approved')
    assert gate.status == GateStatusChoices.ENABLED
    assert gate.is_open is True
    assert CountryGateTransition.objects.filter(gate=gate).count() == 5

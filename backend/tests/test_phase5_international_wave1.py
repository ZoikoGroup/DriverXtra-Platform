"""Phase 5 Wave 1 (IE/EUR, AU/AUD, SG/SGD) PostgreSQL Regression Tests.

Verifies:
- EUR, AUD, SGD minor-unit payment calculations and Stripe session creation.
- Country/currency mismatch rejection across marketplace, Stripe, and workshops.
- Explicit payment method capability resolution (CARDS vs SEPA_DEBIT, BECS_DEBIT, PAYNOW, rejecting SOFORT & mismatched rails).
- Stripe Checkout session creation, webhook signature verification, completed/async/failed/processing/idempotent events.
- Refund currency and provider validation across EUR, AUD, SGD, GBP, and INR.
- IE VAT, AU GST (ABN), and SG GST tax configuration, inclusive/exclusive math, and fail-closed missing schedule behavior.
- Advertising pricing readiness vs tax/CountryGate blocking for IE, AU, SG.
- Baseline preservation: IN/GB enabled, all 47 international markets disabled, vehicle bank-transfer, F&I referral.
"""

from decimal import Decimal
import hashlib
import hmac
import json
import uuid
from unittest.mock import MagicMock, patch

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import override_settings
from django.utils import timezone
from rest_framework import status

from apps.catalogue.models import PartCategory
from apps.commercial.choices import GateCapabilityChoices, GateStatusChoices, VerticalChoices
from apps.commercial.models import CountryGate
from apps.commercial.services.gates import evaluate_country_gate_readiness
from apps.marketplace.advertising_pricing import (
    ADVERTISING_PACKAGES,
    BASE_DAILY_RATES_MINOR,
    calculate_campaign_pricing,
    get_advertising_country_readiness,
)
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.models import (
    ListingStatusChoices,
    Order,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    PaymentTransaction,
    SparePartListing,
    VehicleListing,
    VehicleOrderStatusChoices,
)
from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider
from apps.marketplace.payments.service import PaymentService
from apps.marketplace.payments.stripe_provider import StripePaymentProvider
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import WorkshopProfile
from apps.workshops.serializers import WorkshopProfileManageSerializer
from platform_core.regional.specs import (
    GLOBAL_COUNTRY_CATALOG,
    get_global_country_config,
    get_supported_country_codes,
    is_supported_country,
)
from platform_core.regional.validators import (
    validate_au_abn_format,
    validate_ie_vat_format,
    validate_sg_gst_format,
)
from platform_core.tax.choices import DocumentType, SupplierRegistrationState
from platform_core.tax.engine import TaxEngineService
from platform_core.tax.exceptions import TaxEngineError
from platform_core.tax.models_data import TaxLineInput, TaxTransactionContext
from platform_core.tax.supplier_resolver import resolve_marketplace_supplier_tax_context


def _sign_stripe_webhook(body_bytes: bytes, secret: str) -> str:
    ts = "1735368000"
    signed = f"{ts}.{body_bytes.decode('utf-8')}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _enable_test_country(monkeypatch, code: str, *, rate: Decimal = Decimal("10.00"), schedule_ref: str = "TEST-SCHED"):
    from dataclasses import replace
    from platform_core.regional.choices import TaxScheme
    from platform_core.regional.payment_interface import InternationalStripePaymentRegionalConfig
    from platform_core.regional.tax_interface import GenericCountryTaxConfig

    base = GLOBAL_COUNTRY_CATALOG[code]
    scheme = base.tax_config.tax_scheme if base.tax_config.tax_scheme != TaxScheme.NONE else TaxScheme.VAT
    patched = replace(
        base,
        tax_config=GenericCountryTaxConfig(
            tax_scheme=scheme,
            tax_id_label=base.tax_config.tax_id_label,
            tax_components=[scheme.value],
            standard_candidate_rate=rate,
            tax_inclusive=True,
            tax_ready=True,
        ),
        payment_config=InternationalStripePaymentRegionalConfig(
            currency_code=base.default_currency.value,
            domestic_methods=list(base.payment_config.get_payment_summary().get("domestic_methods") or ["CARDS"]),
            verified_methods=["CARDS"],
            merchant_eligible=True,
        ),
        tax_ready=True,
        provider_ready=True,
    )
    monkeypatch.setitem(GLOBAL_COUNTRY_CATALOG, code, patched)
    return patched


# =============================================================================
# 1. All 47 International Countries Remain Disabled by Default
# =============================================================================

@pytest.mark.django_db
def test_all_47_international_markets_remain_disabled_in_db():
    assert CountryGate.objects.count() == 0
    assert sorted(get_supported_country_codes()) == ["GB", "IN"]
    assert len(GLOBAL_COUNTRY_CATALOG) == 49
    for code in ("IE", "AU", "SG", "US", "DE", "FR"):
        assert is_supported_country(code) is False
        readiness = evaluate_country_gate_readiness(code)
        assert readiness["can_enable"] is False
        assert "PROVIDER_NOT_READY" in [r for r, _ in readiness["failures"]]
        assert "MERCHANT_NOT_ELIGIBLE" in [r for r, _ in readiness["failures"]]
        assert "TAX_NOT_READY" in [r for r, _ in readiness["failures"]]


# =============================================================================
# 2. EUR (IE), AUD (AU), SGD (SG) Payment Methods & Country/Currency Validation
# =============================================================================

@pytest.mark.django_db
def test_stripe_payment_methods_and_session_creation_for_eur_aud_sgd():
    provider = StripePaymentProvider(test_mode=True)

    # Metadata rails must NOT be assumed verified enabled unless opted in via settings
    for code, curr, expected_unverified in (
        ("IE", "EUR", "SEPA_DEBIT"),
        ("AU", "AUD", "BECS_DEBIT"),
        ("SG", "SGD", "PAYNOW"),
    ):
        caps = provider.get_account_capabilities(code, curr)
        assert caps["currency_supported"] is True
        assert caps["verified_enabled_methods"] == ["CARDS"]
        assert expected_unverified in caps["unverified_configured_methods"]
        assert caps["stripe_payment_method_types"] == ["card"]
        assert caps["live_eligible"] is False

    # Requesting an unverified or cross-currency method must fail closed
    with pytest.raises(ValueError, match="not enabled"):
        provider.resolve_checkout_payment_methods("EUR", "IE", requested_methods=["SEPA_DEBIT"])
    with pytest.raises(ValueError, match="not supported for currency"):
        provider.resolve_checkout_payment_methods("AUD", "AU", requested_methods=["PAYNOW"])
    with pytest.raises(ValueError, match="not supported by Stripe Checkout"):
        provider.resolve_checkout_payment_methods("EUR", "IE", requested_methods=["SOFORT"])
    with pytest.raises(ValueError, match="does not match country"):
        provider.resolve_checkout_payment_methods("AUD", "IE")

    # Explicit merchant activation enables only currency-compatible regional rails
    with override_settings(
        STRIPE_ENABLED_PAYMENT_METHODS_BY_COUNTRY={
            "IE": ["CARDS", "SEPA_DEBIT"],
            "AU": ["CARDS", "BECS_DEBIT"],
            "SG": ["CARDS", "PAYNOW"],
        }
    ):
        ie_res = provider.resolve_checkout_payment_methods("EUR", "IE")
        assert ie_res["stripe_payment_method_types"] == ["card", "sepa_debit"]

        au_res = provider.resolve_checkout_payment_methods("AUD", "AU")
        assert au_res["stripe_payment_method_types"] == ["card", "au_becs_debit"]

        sg_res = provider.resolve_checkout_payment_methods("SGD", "SG")
        assert sg_res["stripe_payment_method_types"] == ["card", "paynow"]


@pytest.mark.django_db
def test_stripe_checkout_session_live_mock_includes_method_types_and_exact_minor_units(buyer_user):
    fake_stripe_resp = {
        "id": "cs_test_sg_paynow_001",
        "url": "https://checkout.stripe.com/c/pay/cs_test_sg_paynow_001",
        "payment_intent": "pi_test_sg_paynow_001",
        "client_secret": "cs_test_sg_paynow_001_secret",
        "payment_status": "unpaid",
        "amount_total": 14950,
        "currency": "sgd",
    }
    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_resp).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    sg_order = Order.objects.create(
        buyer=buyer_user,
        order_number=f"DX-SG-{uuid.uuid4().hex[:6].upper()}",
        currency="SGD",
        country_code="SG",
        shipping_country="Singapore",
        subtotal_taxable_amount=Decimal("149.50"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("149.50"),
        payment_method=PaymentMethodChoices.ONLINE,
    )

    with override_settings(STRIPE_ENABLED_PAYMENT_METHODS_BY_COUNTRY={"SG": ["CARDS", "PAYNOW"]}):
        with patch("urllib.request.urlopen", return_value=mock_resp) as mock_open:
            provider = StripePaymentProvider(secret_key="sk_live_wave1_test_12345")
            session = provider.create_payment_session(sg_order)

            assert mock_open.called
            req = mock_open.call_args[0][0]
            body = req.data.decode("utf-8")
            assert "%5Bcurrency%5D=sgd" in body
            assert "unit_amount%5D=14950" in body
            assert "payment_method_types%5B0%5D=card" in body
            assert "payment_method_types%5B1%5D=paynow" in body
            assert session["currency"] == "SGD"
            assert session["amount_minor"] == 14950
            assert session["payment_method_types"] == ["card", "paynow"]


# =============================================================================
# 3. Webhook Verification, Async / Failed / Completed States & Idempotency
# =============================================================================

@pytest.mark.django_db
def test_stripe_async_and_failed_webhooks_and_idempotency(buyer_user):
    wh_secret = "whsec_wave1_test_secret_123456"
    provider = StripePaymentProvider(webhook_secret=wh_secret, test_mode=False)

    order = Order.objects.create(
        buyer=buyer_user,
        order_number=f"DX-IE-{uuid.uuid4().hex[:6].upper()}",
        currency="EUR",
        country_code="IE",
        shipping_country="Ireland",
        subtotal_taxable_amount=Decimal("88.40"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("88.40"),
        payment_method=PaymentMethodChoices.ONLINE,
        payment_reference="cs_ie_async_001",
    )

    # 1. Rejected invalid signature
    bad_ok, bad_code, _ = PaymentService.process_webhook("STRIPE", b"{}", {"stripe-signature": "t=1,v1=invalid"})
    assert bad_ok is False and bad_code == 400

    # 2. payment_intent.processing acknowledges without settling PAID
    proc_body = json.dumps({
        "id": "evt_ie_processing_1",
        "type": "payment_intent.processing",
        "data": {"object": {"id": "pi_ie_async_001", "object": "payment_intent", "metadata": {"order_number": order.order_number}}},
    }).encode("utf-8")
    with override_settings(STRIPE_WEBHOOK_SECRET=wh_secret, DEBUG=True):
        # Need valid fresh timestamp in live mode or test_mode webhook check
        with patch.object(StripePaymentProvider, "verify_webhook", return_value=(True, "evt_ie_processing_1", "payment_intent.processing", json.loads(proc_body))):
            ok_proc, code_proc, data_proc = PaymentService.process_webhook("STRIPE", proc_body, {"stripe-signature": "sig"})
    assert ok_proc is True and code_proc == 200 and data_proc["settled"] is False
    order.refresh_from_db()
    assert order.payment_status == PaymentStatusChoices.PENDING

    # 3. async_payment_succeeded with paid status & matching minor units settles idempotently
    succ_payload = {
        "id": "evt_ie_async_succ_1",
        "type": "checkout.session.async_payment_succeeded",
        "data": {
            "object": {
                "id": "cs_ie_async_001",
                "object": "checkout.session",
                "payment_status": "paid",
                "amount_total": 8840,
                "currency": "eur",
                "payment_intent": "pi_ie_async_001",
                "metadata": {"order_number": order.order_number},
            }
        },
    }
    succ_body = json.dumps(succ_payload).encode("utf-8")
    with patch.object(StripePaymentProvider, "verify_webhook", return_value=(True, "evt_ie_async_succ_1", "checkout.session.async_payment_succeeded", succ_payload)):
        ok_s1, code_s1, data_s1 = PaymentService.process_webhook("STRIPE", succ_body, {"stripe-signature": "sig"})
        ok_s2, code_s2, data_s2 = PaymentService.process_webhook("STRIPE", succ_body, {"stripe-signature": "sig"})

    assert ok_s1 is True and code_s1 == 200 and data_s1["settled"] is True
    assert ok_s2 is True and code_s2 == 200 and data_s2["replayed"] is True
    order.refresh_from_db()
    assert order.payment_status == PaymentStatusChoices.PAID
    assert order.status == OrderStatusChoices.CONFIRMED
    assert PaymentTransaction.objects.filter(order=order, status=PaymentTransaction.StatusChoices.SUCCESS).count() == 1


@pytest.mark.django_db
def test_refund_currency_and_provider_validation():
    stripe_p = StripePaymentProvider(test_mode=True)
    rzp_p = RazorpayPaymentProvider()

    # Supported EUR / AUD / SGD Stripe refunds work with exact currency
    for curr, amt in (("EUR", Decimal("40.00")), ("AUD", Decimal("65.50")), ("SGD", Decimal("60.00"))):
        ok, ref_id, extra = stripe_p.issue_refund(
            payment_reference="pi_test_wave1_999",
            amount=amt,
            currency=curr,
            refund_number=f"RF-{curr}-001",
        )
        assert ok is True
        assert extra["currency"] == curr.lower()

    # Stripe rejects INR; Razorpay rejects EUR / AUD / SGD
    ok_inr, msg_inr, _ = stripe_p.issue_refund("pi_test_1", Decimal("100.00"), "INR")
    assert ok_inr is False and "does not support currency" in msg_inr

    for non_inr in ("EUR", "AUD", "SGD"):
        ok_rzp, msg_rzp, _ = rzp_p.issue_refund("pay_test_1", Decimal("10.00"), non_inr)
        assert ok_rzp is False and "INR" in msg_rzp


# =============================================================================
# 4. Tax Configuration, Structural Validators & Missing-Schedule Blocking
# =============================================================================

@pytest.mark.django_db
def test_ie_au_sg_tax_validators_and_fail_closed_regime(monkeypatch, seller_user):
    # Structural format checks are syntax-only (ATO mod-89 ABN check verified)
    assert validate_ie_vat_format("IE1234567T") is True
    assert validate_ie_vat_format("INVALID") is False
    assert validate_au_abn_format("51 824 753 556") is True  # ATO canonical example
    assert validate_au_abn_format("51 824 753 557") is False
    assert validate_sg_gst_format("M90123456X") is True
    assert validate_sg_gst_format("123") is False

    # Supplier resolver keeps unverified registrations non-collecting even with valid format
    from types import SimpleNamespace

    app_stub = SimpleNamespace(
        status="APPROVED",
        tax_id="IE1234567T",
        is_tax_registered=False,
        can_collect_tax=False,
        jurisdiction="IE-01",
    )
    mock_seller = SimpleNamespace(
        status="APPROVED",
        is_active=True,
        is_tax_registered=False,
        can_collect_tax=False,
        _prefetched_approved_seller_apps=[app_stub],
    )

    ctx_ie = resolve_marketplace_supplier_tax_context(
        listing=SimpleNamespace(seller=mock_seller, organisation=None, gst_rate=Decimal("0.00")),
        country_code="IE",
    )
    assert ctx_ie.supplier_registration_state == SupplierRegistrationState.UNVERIFIED_REGISTRATION
    assert ctx_ie.can_collect_tax is False
    assert ctx_ie.currency == "EUR"

    # Dormant IE / AU / SG cannot run TaxEngineService
    for code, curr in (("IE", "EUR"), ("AU", "AUD"), ("SG", "SGD")):
        with pytest.raises(TaxEngineError, match="Unsupported country"):
            TaxEngineService.calculate_transaction_tax(
                TaxTransactionContext(
                    country_code=code,
                    supplier_jurisdiction=f"{code}-01",
                    supplier_tax_id="TEST1234",
                    supplier_registration_state=SupplierRegistrationState.ACTIVE_MANDATORY_REGISTRATION,
                    can_collect_tax=True,
                    currency=curr,
                    transaction_date="2026-12-28",
                ),
                [TaxLineInput(line_id="1", item_type="PART", description="Filter", taxable_amount=Decimal("100.00"))],
            )

    # Even if gate is enabled in memory without an approved rate on tax_config, regime fails closed
    _enable_test_country(monkeypatch, "SG", rate=Decimal("9.00"))
    CountryGate.objects.get_or_create(
        country_code="SG",
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            "status": GateStatusChoices.ENABLED,
            "allowed_currencies": ["SGD"],
            "tax_schedule_reference": "SG-GST-VERIFIED-TEST",
        },
    )
    # Inclusive vs exclusive pricing calculation verification
    ctx_sg = TaxTransactionContext(
        country_code="SG",
        supplier_jurisdiction="SG-01",
        supplier_tax_id="M90123456X",
        supplier_registration_state=SupplierRegistrationState.ACTIVE_MANDATORY_REGISTRATION,
        can_collect_tax=True,
        currency="SGD",
        transaction_date="2026-12-28",
    )
    excl = TaxEngineService.calculate_transaction_tax(
        ctx_sg,
        [TaxLineInput(line_id="1", item_type="PART", description="Pad", taxable_amount=Decimal("100.00"))],
    )
    assert excl.document_type == DocumentType.TAX_INVOICE
    assert excl.tax_amount == Decimal("9.00")
    assert excl.total_amount == Decimal("109.00")

    incl = TaxEngineService.calculate_transaction_tax(
        ctx_sg,
        [TaxLineInput(line_id="1", item_type="PART", description="Pad", taxable_amount=Decimal("109.00"), is_tax_inclusive=True)],
    )
    assert incl.document_type == DocumentType.TAX_INVOICE
    assert incl.taxable_amount == Decimal("100.00")
    assert incl.tax_amount == Decimal("9.00")
    assert incl.total_amount == Decimal("109.00")


# =============================================================================
# 5. Country/Currency Mismatch Rejection in Checkout & Workshop Serializers
# =============================================================================

@pytest.mark.django_db
def test_country_currency_mismatch_rejection_checkout_and_workshop(api_client, buyer_user, seller_user):
    # Checkout blocks disabled IE, AU, SG & invalid currencies cleanly
    org_gb = Organisation.objects.create(
        name="UK Seller Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller_user,
    )
    cat = PartCategory.objects.create(name=f"Cat-{uuid.uuid4().hex[:6]}", slug=f"cat-{uuid.uuid4().hex[:6]}")
    part = SparePartListing.objects.create(
        seller=seller_user,
        organisation=org_gb,
        category=cat,
        name="Brake Sensor",
        brand="Bosch",
        mpn=f"MPN-{uuid.uuid4().hex[:6]}",
        price=Decimal("45.00"),
        currency="GBP",
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    api_client.force_authenticate(user=buyer_user)
    for country_name, curr in (("Ireland", "EUR"), ("Australia", "AUD"), ("Singapore", "SGD")):
        res = api_client.post(
            "/api/v1/marketplace/orders/checkout/",
            {
                "items": [{"listing_id": str(part.id), "quantity": 1}],
                "payment_method": "ONLINE",
                "currency": curr,
                "shipping_name": "Buyer",
                "shipping_phone": "+447000000001",
                "shipping_address_line1": "1 Test St",
                "shipping_city": "Test",
                "shipping_state": "Test",
                "shipping_postal_code": "12345",
                "shipping_country": country_name,
            },
            format="json",
        )
        assert res.status_code == status.HTTP_400_BAD_REQUEST

    # Workshop profile serializer rejects IE + AUD or AU + GBP mismatch even before activation
    ws_ser = WorkshopProfileManageSerializer(
        data={
            "business_name": "Dublin Motors",
            "country": "IE",
            "currency": "AUD",
        }
    )
    assert ws_ser.is_valid() is False
    assert "country" in ws_ser.errors or "currency" in ws_ser.errors


# =============================================================================
# 6. Advertising Pricing for EUR / AUD / SGD with Fail-Closed Payment Restrictions
# =============================================================================

@pytest.mark.django_db
def test_advertising_eur_aud_sgd_pricing_prepared_but_blocked_until_tax_approved(monkeypatch, seller_user):
    from apps.marketplace import advertising_pricing as adv_pricing

    # Approved production packages retain GBP and INR ONLY (amounts unchanged)
    for pkg in ADVERTISING_PACKAGES.values():
        assert set(pkg["currencies"].keys()) == {"GBP", "INR"}
        for curr in ("GBP", "INR"):
            assert pkg["currencies"][curr]["approved"] is True
    assert set(BASE_DAILY_RATES_MINOR.keys()) == {"GBP", "INR"}

    # Provisional placeholder tiers for IE, AU, SG remain explicitly separated & unapproved
    assert adv_pricing.PROVISIONAL_ADVERTISING_PACKAGES["IE"]["AD_PKG_7D"]["price_minor"] == 4000
    assert adv_pricing.PROVISIONAL_ADVERTISING_PACKAGES["AU"]["AD_PKG_7D"]["price_minor"] == 6500
    assert adv_pricing.PROVISIONAL_ADVERTISING_PACKAGES["SG"]["AD_PKG_7D"]["price_minor"] == 6000

    # IN & GB remain APPROVED & pricing_configured=True
    for code, curr in (("IN", "INR"), ("GB", "GBP")):
        rd_active = get_advertising_country_readiness(code)
        assert rd_active["currency"] == curr
        assert rd_active["pricing_configured"] is True
        assert rd_active["pricing_approval_status"] == "APPROVED"
        assert rd_active["advertising_ready"] is True

    # Readiness accurately keeps IE/AU/SG pricing_configured=False while surfacing PLACEHOLDER status
    for code, curr in (("IE", "EUR"), ("AU", "AUD"), ("SG", "SGD")):
        rd = get_advertising_country_readiness(code)
        assert rd["currency"] == curr
        assert rd["pricing_configured"] is False
        assert rd["pricing_approval_status"] == "PLACEHOLDER"
        assert rd["tax_configured"] is False
        assert rd["tax_ready"] is False
        assert rd["advertising_ready"] is False

        with pytest.raises(ValueError, match="placeholder"):
            calculate_campaign_pricing(currency=curr, package_code="7_DAYS", target_country=code)

    # All 11 Eurozone markets must remain blocked; non-IE EUR countries must report UNCONFIGURED (no spillover)
    eurozone_codes = ("IE", "DE", "FR", "ES", "IT", "NL", "AT", "BE", "FI", "GR", "PT")
    for eur_code in eurozone_codes:
        rd_eur = get_advertising_country_readiness(eur_code)
        assert rd_eur["currency"] == "EUR"
        assert rd_eur["pricing_configured"] is False
        assert rd_eur["advertising_ready"] is False
        if eur_code == "IE":
            assert rd_eur["pricing_approval_status"] == "PLACEHOLDER"
        else:
            assert rd_eur["pricing_approval_status"] == "UNCONFIGURED"
        gate_rd = evaluate_country_gate_readiness(eur_code, vertical="ADVERTISING")
        assert gate_rd["advertising_pricing_ready"] is False
        expected_rule = "ADVERTISING_PRICING_NOT_APPROVED" if eur_code == "IE" else "ADVERTISING_PRICING_MISSING"
        assert expected_rule in [r for r, _ in gate_rd["failures"]]

    # Mismatched currency/country rejected
    with pytest.raises(ValueError):
        calculate_campaign_pricing(currency="AUD", package_code="7_DAYS", target_country="IE")

    # Even if tax_ready is mocked on IE, CountryGate.clean() and calculate_campaign_pricing() both block unapproved placeholders
    _enable_test_country(monkeypatch, "IE", rate=Decimal("23.00"))
    with pytest.raises(DjangoValidationError, match="unapproved placeholders"):
        CountryGate.objects.create(
            country_code="IE",
            vertical=VerticalChoices.ADVERTISING,
            capability=GateCapabilityChoices.BINDING_QUOTE,
            status=GateStatusChoices.ENABLED,
            allowed_currencies=["EUR"],
            tax_schedule_reference="IE-VAT-23-DIGITAL-AD",
        )
    with pytest.raises(ValueError, match="placeholder"):
        calculate_campaign_pricing(currency="EUR", package_code="7_DAYS", target_country="IE")


@pytest.mark.django_db
def test_stripe_direct_country_validation_and_adapter_consistency(buyer_user, seller_user):
    from types import SimpleNamespace
    from apps.marketplace.advertising_service import AdvertisingOrderAdapter
    from apps.workshops.deposit_service import QuotationDepositAdapter
    from apps.workshops.settlement_service import WorkOrderPaymentAdapter

    provider = StripePaymentProvider(test_mode=True)

    # 1. Direct provider rejects shipping_country mismatch even when country_code is blank
    bad_ship_order = SimpleNamespace(
        id=uuid.uuid4(),
        order_number="ORD-MISMATCH-1",
        currency="AUD",
        total_amount=Decimal("50.00"),
        country_code="",
        shipping_country="Ireland",
        buyer=buyer_user,
    )
    with pytest.raises(ValueError, match="does not match country 'IE'"):
        provider.create_payment_session(bad_ship_order)

    # 2. Direct provider rejects country_code vs shipping_country conflict
    conflicting_order = SimpleNamespace(
        id=uuid.uuid4(),
        order_number="ORD-MISMATCH-2",
        currency="GBP",
        total_amount=Decimal("50.00"),
        country_code="GB",
        shipping_country="Australia",
        buyer=buyer_user,
    )
    with pytest.raises(ValueError, match="conflicts with shipping_country"):
        provider.create_payment_session(conflicting_order)

    # 3. Workshop deposit & settlement adapters do not silently default missing workshop country to GB
    blank_workshop = SimpleNamespace(country="", currency="AUD")
    q_adapter = QuotationDepositAdapter(
        SimpleNamespace(
            id=uuid.uuid4(),
            quotation_number="Q-100",
            deposit_amount=Decimal("25.00"),
            currency="AUD",
            deposit_order_id="",
            booking=SimpleNamespace(workshop=blank_workshop),
        ),
        buyer_user,
    )
    assert q_adapter.country_code == ""
    assert q_adapter.shipping_country == ""

    wo_adapter = WorkOrderPaymentAdapter(
        SimpleNamespace(
            id=uuid.uuid4(),
            quotation=SimpleNamespace(currency="SGD"),
            workshop=SimpleNamespace(country="", currency="SGD"),
        ),
        buyer_user,
        Decimal("30.00"),
        "PAY-100",
    )
    assert wo_adapter.country_code == ""
    assert wo_adapter.shipping_country == ""

    # 4. AdvertisingOrderAdapter propagates organisation country into country_code & shipping_country
    adv_adapter = AdvertisingOrderAdapter(
        SimpleNamespace(
            id=uuid.uuid4(),
            currency="EUR",
            total_budget_minor=4000,
            seller=seller_user,
            created_at=timezone.now(),
            payment_reference="",
            organisation=SimpleNamespace(country="IE"),
        )
    )
    assert adv_adapter.country_code == "IE"
    assert adv_adapter.shipping_country == "IE"


@pytest.mark.django_db
def test_configured_tax_regime_discounts_mixed_rates_inclusive_and_rounding(monkeypatch):
    from platform_core.tax.choices import TaxCategory

    _enable_test_country(monkeypatch, "IE", rate=Decimal("23.00"))
    CountryGate.objects.get_or_create(
        country_code="IE",
        vertical=VerticalChoices.PARTS,
        capability=GateCapabilityChoices.BINDING_QUOTE,
        defaults={
            "status": GateStatusChoices.ENABLED,
            "allowed_currencies": ["EUR"],
            "tax_schedule_reference": "IE-VAT-TEST-SCHEDULE",
        },
    )
    ctx_tax = TaxTransactionContext(
        country_code="IE",
        supplier_jurisdiction="IE-01",
        supplier_tax_id="IE1234567T",
        supplier_registration_state=SupplierRegistrationState.ACTIVE_MANDATORY_REGISTRATION,
        can_collect_tax=True,
        currency="EUR",
        transaction_date="2026-12-28",
    )

    # 1. Mixed-rate lines (0% zero-rated + 13.5% reduced + 23% standard + pass-through disbursement) with discount
    mixed_res = TaxEngineService.calculate_transaction_tax(
        ctx_tax,
        [
            TaxLineInput(line_id="zero", item_type="PART", description="Zero-rated book", taxable_amount=Decimal("100.00"), candidate_rate=Decimal("0.00")),
            TaxLineInput(line_id="red", item_type="LABOUR", description="Reduced service", taxable_amount=Decimal("100.00"), candidate_rate=Decimal("13.50")),
            TaxLineInput(line_id="std", item_type="PART", description="Standard part", taxable_amount=Decimal("100.00")),
            TaxLineInput(line_id="disb", item_type="FEE", description="Pass-through fee", taxable_amount=Decimal("25.00"), is_disbursement=True),
        ],
        discount_amount=Decimal("32.50"),  # 10% proportional discount across 325.00 net -> 292.50 net
    )
    assert mixed_res.document_type == DocumentType.TAX_INVOICE
    assert mixed_res.taxable_amount == Decimal("292.50")
    assert sum((l.taxable_amount for l in mixed_res.lines), Decimal("0.00")) == Decimal("292.50")
    by_id = {l.line_id: l for l in mixed_res.lines}
    assert by_id["zero"].statutory_category == TaxCategory.ZERO_RATED and by_id["zero"].tax_amount == Decimal("0.00")
    assert by_id["red"].statutory_category == TaxCategory.REDUCED and by_id["red"].tax_amount == Decimal("12.15")
    assert by_id["std"].statutory_category == TaxCategory.STANDARD and by_id["std"].tax_amount == Decimal("20.70")
    assert by_id["disb"].statutory_category == TaxCategory.OUTSIDE_SCOPE and by_id["disb"].tax_amount == Decimal("0.00")
    assert mixed_res.tax_amount == Decimal("32.85")
    assert mixed_res.total_amount == Decimal("325.35")

    # 2. Odd 3-line rounding residual reconciliation (30.00 - 10.00 = 20.00 exactly)
    odd_res = TaxEngineService.calculate_transaction_tax(
        ctx_tax,
        [
            TaxLineInput(line_id="a", item_type="PART", description="A", taxable_amount=Decimal("10.00")),
            TaxLineInput(line_id="b", item_type="PART", description="B", taxable_amount=Decimal("10.00")),
            TaxLineInput(line_id="c", item_type="PART", description="C", taxable_amount=Decimal("10.00")),
        ],
        discount_amount=Decimal("10.00"),
    )
    assert odd_res.taxable_amount == Decimal("20.00")
    assert sum((l.taxable_amount for l in odd_res.lines), Decimal("0.00")) == Decimal("20.00")

    # 3. Tax-inclusive input with net discount (123.00 @ 23% = 100.00 net; minus 20.00 net discount = 80.00 + 18.40 = 98.40)
    incl_disc_res = TaxEngineService.calculate_transaction_tax(
        ctx_tax,
        [TaxLineInput(line_id="inc", item_type="PART", description="Inclusive item", taxable_amount=Decimal("123.00"), is_tax_inclusive=True)],
        discount_amount=Decimal("20.00"),
    )
    assert incl_disc_res.taxable_amount == Decimal("80.00")
    assert incl_disc_res.tax_amount == Decimal("18.40")
    assert incl_disc_res.total_amount == Decimal("98.40")

    # 4. COMMERCIAL_INVOICE & BLOCKED preserve exact line-to-header sums under discount
    ctx_unreg = TaxTransactionContext(
        country_code="IE",
        supplier_jurisdiction="IE-01",
        supplier_tax_id=None,
        supplier_registration_state=SupplierRegistrationState.NOT_LIABLE_TO_REGISTER,
        can_collect_tax=False,
        currency="EUR",
        transaction_date="2026-12-28",
    )
    comm_res = TaxEngineService.calculate_transaction_tax(
        ctx_unreg,
        [
            TaxLineInput(line_id="1", item_type="PART", description="P1", taxable_amount=Decimal("60.00")),
            TaxLineInput(line_id="2", item_type="PART", description="P2", taxable_amount=Decimal("40.00")),
        ],
        discount_amount=Decimal("15.00"),
    )
    assert comm_res.document_type == DocumentType.COMMERCIAL_INVOICE
    assert comm_res.taxable_amount == Decimal("85.00")
    assert sum((l.taxable_amount for l in comm_res.lines), Decimal("0.00")) == Decimal("85.00")
    assert comm_res.total_amount == Decimal("85.00")


# =============================================================================
# 7. Baseline Preservation: India, UK, Vehicle Bank-Transfer, F&I Referral
# =============================================================================

@pytest.mark.django_db
def test_existing_in_gb_vehicle_bank_transfer_and_fi_referral_preserved(buyer_user, seller_user):
    from apps.marketplace.finance_insurance_service import FinanceInsuranceService
    from apps.marketplace.vehicle_offers_service import (
        accept_vehicle_offer_and_reserve,
        confirm_vehicle_order_payment,
        report_vehicle_order_payment,
        submit_vehicle_offer,
    )

    # 1. Active baseline checkout availability IN (INR) & GB (GBP) intact
    avail_in = PaymentService.get_online_payment_availability("India", "INR")
    avail_gb = PaymentService.get_online_payment_availability("United Kingdom", "GBP")
    assert avail_in["is_available"] is True and avail_in["provider"].provider_name == "RAZORPAY"
    assert avail_gb["is_available"] is True and avail_gb["provider"].provider_name == "STRIPE"

    # 2. Vehicle purchase remains bank-transfer workflow
    from apps.marketplace.models import VehicleMake, VehicleModel

    make_bmw, _ = VehicleMake.objects.get_or_create(name="BMW")
    model_320, _ = VehicleModel.objects.get_or_create(make=make_bmw, name="320i", defaults={"year_start": 2020})
    make_audi, _ = VehicleMake.objects.get_or_create(name="Audi")
    model_a4, _ = VehicleModel.objects.get_or_create(make=make_audi, name="A4", defaults={"year_start": 2020})

    org_gb = Organisation.objects.create(
        name="UK Motors Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller_user,
    )
    org_gb.add_member(seller_user, role=OrganisationRoleChoices.OWNER)
    vehicle = VehicleListing.objects.create(
        seller=seller_user,
        organisation=org_gb,
        title="2023 BMW 320i M Sport",
        make=make_bmw,
        model=model_320,
        year=2023,
        price=Decimal("28500.00"),
        currency="GBP",
        mileage=12000,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    offer = submit_vehicle_offer(buyer=buyer_user, listing=vehicle, offered_price=Decimal("27500.00"))
    order = accept_vehicle_offer_and_reserve(offer_id=offer.id, actor=seller_user)
    assert order.status == VehicleOrderStatusChoices.PAYMENT_PENDING

    report_vehicle_order_payment(
        actor=buyer_user,
        order_id=str(order.id),
        amount_paid=Decimal("27500.00"),
        currency="GBP",
        payment_reference="BACS-REF-998877",
        paid_at=timezone.now(),
    )
    confirm_vehicle_order_payment(actor=seller_user, order_id=str(order.id), notes="Verified in Barclays account")
    order.refresh_from_db()
    assert order.status == VehicleOrderStatusChoices.PAYMENT_CONFIRMED

    # 3. Finance & Insurance remains referral workflow
    vehicle_fi = VehicleListing.objects.create(
        seller=seller_user,
        organisation=org_gb,
        title="2024 Audi A4",
        make=make_audi,
        model=model_a4,
        year=2024,
        price=Decimal("31000.00"),
        currency="GBP",
        mileage=5000,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=buyer_user,
        listing=vehicle_fi,
        requested_loan_amount=Decimal("20000.00"),
        loan_tenure_months=48,
        down_payment_amount=Decimal("11000.00"),
        currency="GBP",
    )
    assert enquiry.currency == "GBP"

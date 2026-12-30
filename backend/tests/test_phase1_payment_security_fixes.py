"""
Targeted regression tests for Phase 1: Critical Payment Security and Backend Reliability Fixes.

Covers all 7 Phase 1 objectives:
1. No generated Razorpay HMAC signature or provided signature echo in client error responses.
2. Stripe checkout.session.completed webhook requires payment_status == "paid" across order and advertising webhooks.
3. QuotationDepositVerifySerializer accepts and preserves session_id, checkout_session_id, provider_order_id.
4. OrderCheckoutView resolves seller_state independently per cart item (no cross-seller leakage).
5. Workshop deposit and settlement services validate preferred_provider against authoritative country/currency.
6. PaymentService.process_webhook persists Razorpay pay_... transaction IDs instead of event IDs.
7. WorkOrderSettlementService.process_settlement_webhook handles missing identifiers safely without blank-string matching and supports payment_intent.succeeded & order.entity fallback.
"""

import hashlib
import hmac
import json
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.garage.models import GarageVehicle
from apps.identity.models import RoleChoices, User
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.models import (
    AdvertisingCampaign,
    CampaignPayment,
    CampaignPaymentStatusChoices,
    CampaignStatusChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    Order,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    PaymentTransaction,
    SparePartListing,
    VehicleListing,
    VehicleMake,
    VehicleModel,
)
from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider
from apps.marketplace.payments.service import PaymentService
from apps.organisations.models import Organisation, OrganisationRoleChoices, OrganisationTypeChoices
from apps.workshops.deposit_service import WorkshopDepositPaymentService
from apps.workshops.models import (
    BookingStatusChoices,
    DepositStatusChoices,
    LineItemTypeChoices,
    QuotationLineItem,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderPayment,
    WorkOrderPaymentStatusChoices,
    WorkOrderSettlementStatusChoices,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
)
from apps.workshops.serializers import QuotationDepositVerifySerializer
from apps.workshops.services import QuotationService
from apps.workshops.settlement_service import WorkOrderSettlementService
from tests.quotation_states import advance_quotation


def _razorpay_sig(order_id: str, payment_id: str, secret: str) -> str:
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def _razorpay_webhook_sig(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _stripe_sig(body: bytes, secret: str) -> str:
    ts = int(time.time())
    signed = f"{ts}.{body.decode('utf-8')}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


@pytest.fixture
def p1_buyer(db):
    user = User.objects.create_user(
        email=f"p1_buyer_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        first_name="Priya",
        last_name="Buyer",
        phone_number="+919876500001",
        is_email_verified=True,
    )
    user.add_role(RoleChoices.BUYER)
    return user


@pytest.fixture
def p1_buyer_client(p1_buyer):
    client = APIClient()
    client.force_authenticate(user=p1_buyer)
    return client


@pytest.fixture
def p1_owner(db):
    user = User.objects.create_user(
        email=f"p1_owner_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        first_name="Rohan",
        last_name="Workshop",
        is_email_verified=True,
    )
    user.add_role(RoleChoices.WORKSHOP)
    return user


@pytest.fixture
def p1_seller_a(db):
    user = User.objects.create_user(
        email=f"p1_sellera_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        first_name="Seller",
        last_name="Karnataka",
        is_email_verified=True,
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def p1_seller_b(db):
    user = User.objects.create_user(
        email=f"p1_sellerb_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        first_name="Seller",
        last_name="Maharashtra",
        is_email_verified=True,
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def p1_category(db):
    return PartCategory.objects.create(name="P1 Filtration", slug=f"p1-filt-{uuid.uuid4().hex[:6]}")


# ---------------------------------------------------------------------------
# Objective 1: Never expose generated/provided Razorpay signatures in client errors
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj1_razorpay_verify_endpoint_does_not_leak_signatures(p1_buyer, p1_buyer_client, p1_seller_a, p1_category):
    part = SparePartListing.objects.create(
        seller=p1_seller_a,
        name="Brake Sensor",
        brand="Bosch",
        mpn=f"BS-{uuid.uuid4().hex[:6]}",
        category=p1_category,
        price=Decimal("1000.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )
    checkout_res = p1_buyer_client.post(
        "/api/v1/marketplace/orders/checkout/",
        {
            "items": [{"listing_id": str(part.id), "quantity": 1}],
            "place_of_supply": "MH",
            "currency": "INR",
            "payment_method": "ONLINE",
            "shipping_name": "Priya Buyer",
            "shipping_phone": "+919876500001",
            "shipping_address_line1": "12 Marine Drive",
            "shipping_city": "Mumbai",
            "shipping_state": "MH",
            "shipping_postal_code": "400001",
            "shipping_country": "India",
        },
        format="json",
    )
    assert checkout_res.status_code == status.HTTP_201_CREATED
    order = Order.objects.get(id=checkout_res.json()["order"]["id"])

    tampered = "deadbeef_attacker_signature_123456"
    verify_res = p1_buyer_client.post(
        f"/api/v1/marketplace/orders/{order.id}/payment/verify/",
        {
            "razorpay_order_id": order.payment_reference,
            "razorpay_payment_id": "pay_obj1_tampered",
            "razorpay_signature": tampered,
        },
        format="json",
    )
    assert verify_res.status_code == status.HTTP_400_BAD_REQUEST
    body = verify_res.json()
    extra = body.get("extra", {})
    assert "generated_signature" not in extra
    assert "provided_signature" not in extra

    expected_hmac = _razorpay_sig(order.payment_reference, "pay_obj1_tampered", RazorpayPaymentProvider().key_secret)
    serialized_body = json.dumps(body)
    assert expected_hmac not in serialized_body
    assert tampered not in serialized_body

    failed_tx = PaymentTransaction.objects.filter(
        order=order, status=PaymentTransaction.StatusChoices.FAILED
    ).first()
    assert failed_tx is not None
    assert "generated_signature" not in (failed_tx.raw_response or {})


# ---------------------------------------------------------------------------
# Objective 2: Stripe checkout.session.completed requires payment_status == "paid"
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj2_stripe_order_webhook_rejects_unpaid_checkout_session_then_accepts_paid(
    p1_buyer, p1_seller_a, p1_category
):
    uk_part = SparePartListing.objects.create(
        seller=p1_seller_a,
        name="UK Air Intake",
        brand="K&N",
        mpn=f"KN-{uuid.uuid4().hex[:6]}",
        category=p1_category,
        price=Decimal("100.00"),
        currency="GBP",
        hsn_code="8421",
        gst_rate=Decimal("0.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )
    order = Order.objects.create(
        order_number=f"ORD-OBJ2-{uuid.uuid4().hex[:6].upper()}",
        buyer=p1_buyer,
        subtotal_taxable_amount=Decimal("100.00"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("100.00"),
        currency="GBP",
        payment_method=PaymentMethodChoices.ONLINE,
        payment_status=PaymentStatusChoices.PENDING,
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        shipping_country="GB",
    )
    session = PaymentService.create_payment_session(order)
    cs_id = session["session_id"]

    secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", "whsec_test_stripe_secret")

    # Unpaid checkout.session.completed must NOT settle order or record SUCCESS transaction
    unpaid_payload = {
        "id": f"evt_unpaid_{uuid.uuid4().hex[:8]}",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": cs_id,
                "object": "checkout.session",
                "payment_status": "unpaid",
                "amount_total": 10000,
                "currency": "gbp",
                "client_reference_id": str(order.id),
                "metadata": {"order_number": order.order_number},
                "payment_intent": "pi_unpaid_obj2",
            }
        },
    }
    unpaid_bytes = json.dumps(unpaid_payload).encode("utf-8")
    ok_unpaid, code_unpaid, res_unpaid = PaymentService.process_webhook(
        "STRIPE", unpaid_bytes, {"HTTP_STRIPE_SIGNATURE": _stripe_sig(unpaid_bytes, secret)}
    )
    assert code_unpaid == 200
    assert res_unpaid["status"] == "ignored"
    order.refresh_from_db()
    assert order.payment_status == PaymentStatusChoices.PENDING
    assert order.status == OrderStatusChoices.PENDING_CONFIRMATION
    assert not PaymentTransaction.objects.filter(order=order, status=PaymentTransaction.StatusChoices.SUCCESS).exists()

    # Now paid checkout.session.completed succeeds
    paid_payload = {
        "id": f"evt_paid_{uuid.uuid4().hex[:8]}",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": cs_id,
                "object": "checkout.session",
                "payment_status": "paid",
                "amount_total": 10000,
                "currency": "gbp",
                "client_reference_id": str(order.id),
                "metadata": {"order_number": order.order_number},
                "payment_intent": "pi_paid_obj2",
            }
        },
    }
    paid_bytes = json.dumps(paid_payload).encode("utf-8")
    ok_paid, code_paid, _ = PaymentService.process_webhook(
        "STRIPE", paid_bytes, {"HTTP_STRIPE_SIGNATURE": _stripe_sig(paid_bytes, secret)}
    )
    assert ok_paid is True and code_paid == 200
    order.refresh_from_db()
    assert order.payment_status == PaymentStatusChoices.PAID
    assert order.status == OrderStatusChoices.CONFIRMED


@pytest.mark.django_db
def test_obj2_advertising_webhook_ignores_unpaid_checkout_session(p1_seller_a):
    make = VehicleMake.objects.create(name="Audi")
    model = VehicleModel.objects.create(make=make, name="A4", year_start=2020)
    veh = VehicleListing.objects.create(
        seller=p1_seller_a,
        title="2022 Audi A4",
        make=make,
        model=model,
        year=2022,
        vin=f"WAU{uuid.uuid4().hex[:14].upper()}",
        price=25000,
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )
    campaign = AdvertisingCampaignService.create_campaign(
        seller=p1_seller_a,
        title="Obj2 Ad Campaign",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="GBP",
        target_country="GB",
        package_code="7_DAYS",
        start_date=timezone.localdate(),
    )
    AdvertisingCampaignService.attach_listings(campaign, [veh.id], p1_seller_a)
    campaign.status = CampaignStatusChoices.APPROVED
    campaign.save(update_fields=["status", "updated_at"])

    payload = {
        "id": f"evt_ad_unpaid_{uuid.uuid4().hex[:8]}",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_ad_unpaid_001",
                "object": "checkout.session",
                "payment_status": "unpaid",
                "amount_total": campaign.total_budget_minor,
                "currency": "gbp",
                "metadata": {"campaign_id": str(campaign.id)},
            }
        },
    }
    raw_bytes = json.dumps(payload).encode("utf-8")
    secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", "whsec_test_stripe_secret")
    resp = APIClient().post(
        "/api/v1/marketplace/advertising/webhook/stripe/",
        data=raw_bytes,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=_stripe_sig(raw_bytes, secret),
    )
    assert resp.status_code == status.HTTP_200_OK
    assert resp.json()["status"] == "ignored"
    campaign.refresh_from_db()
    assert campaign.payment_status != CampaignPaymentStatusChoices.PAID
    assert not CampaignPayment.objects.filter(campaign=campaign).exists()


# ---------------------------------------------------------------------------
# Objective 3: QuotationDepositVerifySerializer preserves session fields
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj3_quotation_deposit_verify_serializer_and_endpoint_preserve_session_fields(p1_owner, p1_buyer, p1_buyer_client):
    ser = QuotationDepositVerifySerializer(
        data={
            "session_id": "cs_test_ser_001",
            "checkout_session_id": "cs_test_ser_002",
            "provider_order_id": "order_test_ser_003",
            "payment_intent_id": "pi_test_ser_004",
        }
    )
    assert ser.is_valid(), ser.errors
    assert ser.validated_data["session_id"] == "cs_test_ser_001"
    assert ser.validated_data["checkout_session_id"] == "cs_test_ser_002"
    assert ser.validated_data["provider_order_id"] == "order_test_ser_003"

    org = Organisation.objects.create(
        name="London Obj3 Workshop",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        created_by=p1_owner,
    )
    org.add_member(p1_owner, role=OrganisationRoleChoices.OWNER)
    ws = WorkshopProfile.objects.create(
        organisation=org,
        business_name="London Obj3 Motors",
        slug=f"london-obj3-{uuid.uuid4().hex[:6]}",
        city="London",
        country="GB",
        currency="GBP",
        requires_deposit=True,
        default_deposit_percentage=Decimal("20.00"),
        is_accepting_bookings=True,
        is_verified=True,
    )
    vehicle = GarageVehicle.objects.create(
        user=p1_buyer, make="BMW", model="320d", year=2021, registration_plate="AB21 XYZ"
    )
    booking = WorkshopBooking.objects.create(
        workshop=ws, buyer=p1_buyer, vehicle=vehicle, preferred_date=date.today() + timedelta(days=3)
    )
    quote = QuotationService.create_or_revise_quotation(
        booking=booking,
        data={
            "requires_deposit": True,
            "deposit_percentage": Decimal("20.00"),
            "line_items": [
                {
                    "item_type": LineItemTypeChoices.LABOUR,
                    "description": "Diagnostics",
                    "quantity": Decimal("1.00"),
                    "unit_price": Decimal("500.00"),
                }
            ],
        },
        actor=p1_owner,
    )
    QuotationService.issue_quotation(quote, actor=p1_owner)

    s_res = p1_buyer_client.post(f"/api/v1/workshops/quotations/{quote.id}/deposit/create/", format="json")
    assert s_res.status_code == status.HTTP_201_CREATED
    real_cs = s_res.json()["payment_session"]["session_id"]

    # Mismatched session_id MUST NOT be stripped; it must trigger mismatch rejection (HTTP 400)
    bad_res = p1_buyer_client.post(
        f"/api/v1/workshops/quotations/{quote.id}/deposit/verify/",
        {"session_id": "cs_wrong_session_id_999"},
        format="json",
    )
    assert bad_res.status_code == status.HTTP_400_BAD_REQUEST

    # Valid session_id succeeds
    ok_res = p1_buyer_client.post(
        f"/api/v1/workshops/quotations/{quote.id}/deposit/verify/",
        {"session_id": real_cs},
        format="json",
    )
    assert ok_res.status_code == status.HTTP_200_OK
    quote.refresh_from_db()
    assert quote.deposit_status == DepositStatusChoices.PAID


# ---------------------------------------------------------------------------
# Objective 4: OrderCheckoutView resets seller_state per item
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj4_multi_seller_checkout_does_not_leak_seller_state(
    p1_buyer_client, p1_seller_a, p1_seller_b, p1_category
):
    org_ka = Organisation.objects.create(
        name="Karnataka Spares",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-KA",
        created_by=p1_seller_a,
    )
    org_mh = Organisation.objects.create(
        name="Maharashtra Spares",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=p1_seller_b,
    )
    part_ka = SparePartListing.objects.create(
        seller=p1_seller_a,
        organisation=org_ka,
        name="KA Radiator",
        brand="Denso",
        mpn=f"KA-RAD-{uuid.uuid4().hex[:6]}",
        category=p1_category,
        price=Decimal("1000.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )
    part_mh = SparePartListing.objects.create(
        seller=p1_seller_b,
        organisation=org_mh,
        name="MH Brake Pad",
        brand="Brembo",
        mpn=f"MH-PAD-{uuid.uuid4().hex[:6]}",
        category=p1_category,
        price=Decimal("1000.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )
    # Third part has NO organisation/jurisdiction; if item order puts org_ka (KA) BEFORE it
    # and buyer ships to MH, old code leaked seller_state='KA' onto part_unassigned -> wrongly IGST!
    part_no_org = SparePartListing.objects.create(
        seller=p1_seller_b,
        organisation=None,
        name="No-Org Wiper",
        brand="Bosch",
        mpn=f"NOORG-{uuid.uuid4().hex[:6]}",
        category=p1_category,
        price=Decimal("1000.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )

    res = p1_buyer_client.post(
        "/api/v1/marketplace/orders/checkout/",
        {
            "items": [
                {"listing_id": str(part_ka.id), "quantity": 1},
                {"listing_id": str(part_mh.id), "quantity": 1},
                {"listing_id": str(part_no_org.id), "quantity": 1},
            ],
            "place_of_supply": "MH",
            "currency": "INR",
            "payment_method": "ONLINE",
            "shipping_name": "Priya Buyer",
            "shipping_phone": "+919876500001",
            "shipping_address_line1": "20 Worli Sea Face",
            "shipping_city": "Mumbai",
            "shipping_state": "MH",
            "shipping_postal_code": "400018",
            "shipping_country": "India",
        },
        format="json",
    )
    assert res.status_code == status.HTTP_201_CREATED, res.json()
    order = Order.objects.get(id=res.json()["order"]["id"])
    items_by_mpn = {it.mpn: it for it in order.items.all()}

    ka_item = items_by_mpn[part_ka.mpn]
    mh_item = items_by_mpn[part_mh.mpn]
    no_org_item = items_by_mpn[part_no_org.mpn]

    # KA -> MH is INTER_STATE (IGST 180.00)
    assert ka_item.igst_amount == Decimal("180.00")
    assert ka_item.cgst_amount == Decimal("0.00")
    assert ka_item.sgst_amount == Decimal("0.00")

    # MH -> MH is INTRA_STATE (CGST 90 + SGST 90)
    assert mh_item.igst_amount == Decimal("0.00")
    assert mh_item.cgst_amount == Decimal("90.00")
    assert mh_item.sgst_amount == Decimal("90.00")

    # No-org item placed AFTER KA item & MH item MUST NOT inherit seller_state="KA"
    assert no_org_item.igst_amount == Decimal("0.00")
    assert no_org_item.cgst_amount == Decimal("90.00")
    assert no_org_item.sgst_amount == Decimal("90.00")


# ---------------------------------------------------------------------------
# Objective 5: preferred_provider validated against country & currency
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj5_workshop_deposit_and_settlement_reject_mismatched_preferred_provider(p1_owner, p1_buyer, p1_buyer_client):
    gb_org = Organisation.objects.create(
        name="UK Garage Obj5", type=OrganisationTypeChoices.WORKSHOP, country="GB", created_by=p1_owner
    )
    gb_org.add_member(p1_owner, role=OrganisationRoleChoices.OWNER)
    gb_ws = WorkshopProfile.objects.create(
        organisation=gb_org,
        business_name="UK Garage Obj5",
        slug=f"uk-obj5-{uuid.uuid4().hex[:6]}",
        city="Manchester",
        country="GB",
        currency="GBP",
        requires_deposit=True,
        default_deposit_percentage=Decimal("20.00"),
        is_accepting_bookings=True,
        is_verified=True,
    )
    in_org = Organisation.objects.create(
        name="India Garage Obj5", type=OrganisationTypeChoices.WORKSHOP, country="IN", jurisdiction="IN-MH", created_by=p1_owner
    )
    in_org.add_member(p1_owner, role=OrganisationRoleChoices.OWNER)
    in_ws = WorkshopProfile.objects.create(
        organisation=in_org,
        business_name="India Garage Obj5",
        slug=f"in-obj5-{uuid.uuid4().hex[:6]}",
        city="Pune",
        country="IN",
        currency="INR",
        requires_deposit=True,
        default_deposit_percentage=Decimal("20.00"),
        is_accepting_bookings=True,
        is_verified=True,
    )

    veh = GarageVehicle.objects.create(user=p1_buyer, make="Ford", model="Focus", year=2020, registration_plate="M1 1AA")
    gb_booking = WorkshopBooking.objects.create(workshop=gb_ws, buyer=p1_buyer, vehicle=veh, preferred_date=date.today() + timedelta(days=2))
    in_booking = WorkshopBooking.objects.create(workshop=in_ws, buyer=p1_buyer, vehicle=veh, preferred_date=date.today() + timedelta(days=2))

    gb_quote = QuotationService.create_or_revise_quotation(
        booking=gb_booking,
        data={"requires_deposit": True, "deposit_percentage": Decimal("20.00"), "line_items": [{"item_type": LineItemTypeChoices.LABOUR, "description": "Service", "quantity": Decimal("1.00"), "unit_price": Decimal("200.00")}]},
        actor=p1_owner,
    )
    QuotationService.issue_quotation(gb_quote, actor=p1_owner)

    in_quote = QuotationService.create_or_revise_quotation(
        booking=in_booking,
        data={"requires_deposit": True, "deposit_percentage": Decimal("20.00"), "line_items": [{"item_type": LineItemTypeChoices.LABOUR, "description": "Service", "quantity": Decimal("1.00"), "unit_price": Decimal("5000.00")}]},
        actor=p1_owner,
    )
    QuotationService.issue_quotation(in_quote, actor=p1_owner)

    # Deposit session rejects RAZORPAY for GB/GBP and STRIPE for IN/INR
    r1 = p1_buyer_client.post(f"/api/v1/workshops/quotations/{gb_quote.id}/deposit/create/", {"preferred_provider": "RAZORPAY"}, format="json")
    assert r1.status_code == status.HTTP_400_BAD_REQUEST
    assert "not permitted" in r1.json()["message"].lower()

    r2 = p1_buyer_client.post(f"/api/v1/workshops/quotations/{in_quote.id}/deposit/create/", {"preferred_provider": "STRIPE"}, format="json")
    assert r2.status_code == status.HTTP_400_BAD_REQUEST
    assert "not permitted" in r2.json()["message"].lower()

    r3 = p1_buyer_client.post(f"/api/v1/workshops/quotations/{gb_quote.id}/deposit/create/", {"preferred_provider": "PAYPAL"}, format="json")
    assert r3.status_code == status.HTTP_400_BAD_REQUEST

    # Settlement service rejects mismatched preferred_provider as well
    gb_quote_paid = WorkshopQuotation.objects.create(
        booking=gb_booking,
        status=QuotationStatusChoices.DRAFT,
        total_amount=Decimal("200.00"),
        currency="GBP",
        requires_deposit=False,
    )
    advance_quotation(gb_quote_paid, QuotationStatusChoices.ACCEPTED)
    gb_wo = WorkOrder.objects.create(
        booking=gb_booking, quotation=gb_quote_paid, workshop=gb_ws, buyer=p1_buyer, vehicle=veh, status=WorkOrderStatusChoices.COMPLETED
    )
    with pytest.raises(DjangoValidationError):
        WorkOrderSettlementService.get_provider(gb_wo, preferred_provider="RAZORPAY")

    s_res = p1_buyer_client.post(f"/api/v1/workshops/work-orders/{gb_wo.id}/settle/session/", {"preferred_provider": "RAZORPAY"}, format="json")
    assert s_res.status_code == status.HTTP_400_BAD_REQUEST
    assert "not permitted" in s_res.json()["message"].lower()


# ---------------------------------------------------------------------------
# Objective 6: Razorpay webhook persists payment ID (pay_...) not event ID
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj6_razorpay_webhook_persists_payment_id_instead_of_event_id(p1_buyer, p1_buyer_client, p1_seller_a, p1_category):
    part = SparePartListing.objects.create(
        seller=p1_seller_a,
        name="IN Clutch Kit",
        brand="Valeo",
        mpn=f"CLK-{uuid.uuid4().hex[:6]}",
        category=p1_category,
        price=Decimal("2000.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )
    res = p1_buyer_client.post(
        "/api/v1/marketplace/orders/checkout/",
        {
            "items": [{"listing_id": str(part.id), "quantity": 1}],
            "place_of_supply": "MH",
            "currency": "INR",
            "payment_method": "ONLINE",
            "shipping_name": "Priya Buyer",
            "shipping_phone": "+919876500001",
            "shipping_address_line1": "20 Worli Sea Face",
            "shipping_city": "Mumbai",
            "shipping_state": "MH",
            "shipping_postal_code": "400018",
            "shipping_country": "India",
        },
        format="json",
    )
    assert res.status_code == status.HTTP_201_CREATED
    order = Order.objects.get(id=res.json()["order"]["id"])
    rzp_order_id = order.payment_reference
    assert rzp_order_id.startswith("order_")

    pay_id = f"pay_obj6_{uuid.uuid4().hex[:8]}"
    payload = {
        "entity": "event",
        "account_id": "acc_obj6",
        "event": "payment.captured",
        "id": "evt_obj6_should_not_be_txn_id",
        "payload": {
            "payment": {
                "entity": {
                    "id": pay_id,
                    "order_id": rzp_order_id,
                    "status": "captured",
                    "amount": int(round(order.total_amount * 100)),
                    "currency": "INR",
                    "notes": {"order_number": order.order_number},
                }
            }
        },
    }
    raw_body = json.dumps(payload).encode("utf-8")
    secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "test_razorpay_webhook_secret")
    wh_res = APIClient().post(
        "/api/v1/marketplace/payments/webhook/razorpay/",
        data=raw_body,
        content_type="application/json",
        HTTP_X_RAZORPAY_SIGNATURE=_razorpay_webhook_sig(raw_body, secret),
    )
    assert wh_res.status_code == status.HTTP_200_OK

    order.refresh_from_db()
    assert order.payment_status == PaymentStatusChoices.PAID
    assert order.payment_reference == pay_id

    tx = PaymentTransaction.objects.filter(order=order, status=PaymentTransaction.StatusChoices.SUCCESS).first()
    assert tx is not None
    assert tx.provider_transaction_id == pay_id
    assert tx.provider_transaction_id != "evt_obj6_should_not_be_txn_id"
    assert tx.provider_order_id == rzp_order_id


# ---------------------------------------------------------------------------
# Objective 7: Settlement webhook matching & missing payment identifier handling
# ---------------------------------------------------------------------------

@pytest.mark.django_db
def test_obj7_settlement_webhook_blank_string_isolation_payment_intent_and_razorpay_order_fallback(
    p1_owner, p1_buyer
):
    gb_org = Organisation.objects.create(
        name="UK Obj7 Motors", type=OrganisationTypeChoices.WORKSHOP, country="GB", created_by=p1_owner
    )
    gb_org.add_member(p1_owner, role=OrganisationRoleChoices.OWNER)
    gb_ws = WorkshopProfile.objects.create(
        organisation=gb_org,
        business_name="UK Obj7 Motors",
        slug=f"uk-obj7-{uuid.uuid4().hex[:6]}",
        city="London",
        country="GB",
        currency="GBP",
        is_accepting_bookings=True,
        is_verified=True,
    )
    veh = GarageVehicle.objects.create(user=p1_buyer, make="VW", model="Golf", year=2022, registration_plate="LD22 OBJ")
    booking = WorkshopBooking.objects.create(workshop=gb_ws, buyer=p1_buyer, vehicle=veh, preferred_date=date.today() + timedelta(days=2))
    quote = WorkshopQuotation.objects.create(
        booking=booking, status=QuotationStatusChoices.DRAFT, total_amount=Decimal("300.00"), currency="GBP", requires_deposit=False
    )
    advance_quotation(quote, QuotationStatusChoices.ACCEPTED)
    wo = WorkOrder.objects.create(
        booking=booking, quotation=quote, workshop=gb_ws, buyer=p1_buyer, vehicle=veh, status=WorkOrderStatusChoices.COMPLETED
    )

    # 1. Pre-existing unrelated PENDING Razorpay/blank payment (provider_payment_id == '') MUST NOT be
    # matched by a Stripe webhook whose payment_intent is missing/empty!
    unrelated_pending = WorkOrderPayment.objects.create(
        work_order=wo,
        payment_number=f"WP-UNREL-{uuid.uuid4().hex[:6]}",
        amount=Decimal("300.00"),
        currency="GBP",
        provider="RAZORPAY",
        provider_order_id="order_unrelated_001",
        provider_payment_id="",
        status=WorkOrderPaymentStatusChoices.PENDING,
        created_by=p1_buyer,
    )
    unmatched_stripe = {
        "id": f"evt_unmatched_{uuid.uuid4().hex[:8]}",
        "type": "checkout.session.expired",
        "data": {"object": {"id": "cs_completely_unknown_999", "object": "checkout.session"}},
    }
    u_bytes = json.dumps(unmatched_stripe).encode("utf-8")
    ok_u, msg_u = WorkOrderSettlementService.process_settlement_webhook(
        "STRIPE", u_bytes, {"stripe-signature": _stripe_sig(u_bytes, getattr(settings, "STRIPE_WEBHOOK_SECRET", "whsec_test_stripe_secret"))}
    )
    assert ok_u is True
    assert "not found" in msg_u.lower()
    unrelated_pending.refresh_from_db()
    assert unrelated_pending.status == WorkOrderPaymentStatusChoices.PENDING

    unrelated_pending.delete()

    # 2. create_settlement_session stores payment_intent_id and payment_intent.succeeded settles it cleanly
    session_data = WorkOrderSettlementService.create_settlement_session(work_order=wo, buyer=p1_buyer)
    pi_id = session_data["payment_session"]["payment_intent_id"]
    cs_id = session_data["payment_session"]["session_id"]
    assert pi_id.startswith("pi_")

    created_payment = wo.payments.get(provider_order_id=cs_id)
    assert created_payment.provider_payment_id == pi_id
    assert created_payment.metadata.get("payment_intent_id") == pi_id

    # payment_intent.succeeded carrying ONLY pi_... matches via provider_payment_id and preserves cs_...
    pi_webhook = {
        "id": f"evt_pi_succ_{uuid.uuid4().hex[:8]}",
        "type": "payment_intent.succeeded",
        "data": {
            "object": {
                "id": pi_id,
                "object": "payment_intent",
                "status": "succeeded",
                "amount": 30000,
                "currency": "gbp",
            }
        },
    }
    pi_bytes = json.dumps(pi_webhook).encode("utf-8")
    with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider._is_urlopen_mocked", return_value=False):
        ok_pi, msg_pi = WorkOrderSettlementService.process_settlement_webhook(
            "STRIPE", pi_bytes, {"stripe-signature": _stripe_sig(pi_bytes, getattr(settings, "STRIPE_WEBHOOK_SECRET", "whsec_test_stripe_secret"))}
        )
    assert ok_pi is True, msg_pi
    created_payment.refresh_from_db()
    assert created_payment.status == WorkOrderPaymentStatusChoices.SUCCESS
    assert created_payment.provider_order_id == cs_id
    assert created_payment.provider_payment_id == pi_id
    wo.refresh_from_db()
    assert wo.settlement_status == WorkOrderSettlementStatusChoices.FULLY_PAID

    # 3. Razorpay order.paid with order.entity fallback but missing payment_id fails explicitly cleanly
    rzp_pending = WorkOrderPayment.objects.create(
        work_order=wo,
        payment_number=f"WP-RZP-{uuid.uuid4().hex[:6]}",
        amount=Decimal("100.00"),
        currency="INR",
        provider="RAZORPAY",
        provider_order_id="order_obj7_rzp_fallback",
        provider_payment_id="",
        status=WorkOrderPaymentStatusChoices.PENDING,
        created_by=p1_buyer,
    )
    rzp_missing_pid = {
        "event": "order.paid",
        "id": f"evt_rzp_nopid_{uuid.uuid4().hex[:6]}",
        "payload": {
            "order": {
                "entity": {
                    "id": "order_obj7_rzp_fallback",
                    "status": "paid",
                    "amount": 10000,
                    "currency": "INR",
                }
            }
        },
    }
    rzp_bytes = json.dumps(rzp_missing_pid).encode("utf-8")
    rzp_secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "test_razorpay_webhook_secret")
    ok_rzp, msg_rzp = WorkOrderSettlementService.process_settlement_webhook(
        "RAZORPAY", rzp_bytes, {"X-Razorpay-Signature": _razorpay_webhook_sig(rzp_bytes, rzp_secret)}
    )
    assert ok_rzp is False
    assert "missing razorpay" in msg_rzp.lower()
    rzp_pending.refresh_from_db()
    assert rzp_pending.status == WorkOrderPaymentStatusChoices.PENDING

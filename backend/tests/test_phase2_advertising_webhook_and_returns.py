"""
Targeted backend regression tests for Phase 2 support changes:
- Stripe advertising webhook metadata resolution across campaign_id, order_id, client_reference_id, and amount_total.
- Duplicate campaign payment prevention on simultaneous/repeated confirmation.
- WorkOrderInvoiceSerializer work_order / work_order_number / booking_number fields.
- ReturnRequestSerializer currency & order_currency fields.
"""

import hashlib
import hmac
import json
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.conf import settings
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
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    ReturnReasonChoices,
    ReturnRequest,
    ReturnRequestStatusChoices,
    ReturnRequestTypeChoices,
    SparePartListing,
    VehicleListing,
    VehicleMake,
    VehicleModel,
)
from apps.organisations.models import Organisation, OrganisationRoleChoices, OrganisationTypeChoices
from apps.workshops.models import (
    BookingStatusChoices,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderInvoice,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
)
from tests.quotation_states import advance_quotation


def _stripe_sig(body: bytes, secret: str) -> str:
    ts = int(time.time())
    signed = f"{ts}.{body.decode('utf-8')}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


@pytest.mark.django_db
def test_advertising_webhook_resolves_client_reference_id_order_id_and_amount_total_and_prevents_duplicates():
    seller = User.objects.create_user(
        email=f"p2_adseller_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
    )
    seller.add_role(RoleChoices.SELLER)

    make = VehicleMake.objects.create(name="Tesla")
    model = VehicleModel.objects.create(make=make, name="Model 3", year_start=2021)
    veh = VehicleListing.objects.create(
        seller=seller,
        title="2023 Tesla Model 3",
        make=make,
        model=model,
        year=2023,
        vin=f"5YJ{uuid.uuid4().hex[:14].upper()}",
        price=35000,
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )

    campaign = AdvertisingCampaignService.create_campaign(
        seller=seller,
        title="P2 Webhook Metadata Test",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="GBP",
        target_country="GB",
        package_code="7_DAYS",
        start_date=timezone.localdate(),
    )
    AdvertisingCampaignService.attach_listings(campaign, [veh.id], seller)
    campaign.status = CampaignStatusChoices.APPROVED
    campaign.save(update_fields=["status", "updated_at"])

    # Simulate Stripe Checkout Session payload shaped like StripePaymentProvider output:
    # client_reference_id=campaign.id, metadata.order_id=campaign.id (no metadata.campaign_id), amount_total!
    webhook_payload = {
        "id": f"evt_p2_ad_{uuid.uuid4().hex[:8]}",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_p2_ad_001",
                "object": "checkout.session",
                "payment_status": "paid",
                "amount_total": campaign.total_budget_minor,
                "currency": "gbp",
                "client_reference_id": str(campaign.id),
                "metadata": {"order_id": str(campaign.id)},
                "payment_intent": "pi_test_p2_ad_001",
            }
        },
    }
    raw_bytes = json.dumps(webhook_payload).encode("utf-8")
    secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", "whsec_test_stripe_secret")
    resp = APIClient().post(
        "/api/v1/marketplace/advertising/webhook/stripe/",
        data=raw_bytes,
        content_type="application/json",
        HTTP_STRIPE_SIGNATURE=_stripe_sig(raw_bytes, secret),
    )
    assert resp.status_code == status.HTTP_200_OK, resp.json()
    assert resp.json()["status"] == "success"

    campaign.refresh_from_db()
    assert campaign.payment_status == CampaignPaymentStatusChoices.PAID
    assert campaign.status == CampaignStatusChoices.ACTIVE
    assert CampaignPayment.objects.filter(campaign=campaign).count() == 1

    # Duplicate payment confirmation with a different payment id must NOT create a second CampaignPayment
    second = AdvertisingCampaignService.record_successful_payment(
        campaign_id=campaign.id,
        provider="STRIPE",
        gateway_reference="cs_test_p2_ad_002",
        gateway_payment_id="pi_test_p2_ad_duplicate",
        amount_minor=campaign.total_budget_minor,
        currency="GBP",
    )
    assert CampaignPayment.objects.filter(campaign=campaign).count() == 1
    assert second.gateway_payment_id == "pi_test_p2_ad_001"


@pytest.mark.django_db
def test_workshop_invoice_serializer_and_return_serializer_expose_aligned_fields():
    owner = User.objects.create_user(
        email=f"p2_owner_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
    )
    owner.add_role(RoleChoices.WORKSHOP)
    buyer = User.objects.create_user(
        email=f"p2_buyer_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
    )
    buyer.add_role(RoleChoices.BUYER)
    seller = User.objects.create_user(
        email=f"p2_seller_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
    )
    seller.add_role(RoleChoices.SELLER)

    # 1. WorkshopInvoice exposes work_order, work_order_number, and booking_number
    org = Organisation.objects.create(
        name="UK P2 Garage", type=OrganisationTypeChoices.WORKSHOP, country="GB", created_by=owner
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    ws = WorkshopProfile.objects.create(
        organisation=org,
        business_name="UK P2 Garage",
        slug=f"uk-p2-{uuid.uuid4().hex[:6]}",
        city="London",
        country="GB",
        currency="GBP",
        is_accepting_bookings=True,
        is_verified=True,
    )
    veh = GarageVehicle.objects.create(user=buyer, make="Audi", model="A3", year=2021, registration_plate="LD21 P2T")
    booking = WorkshopBooking.objects.create(
        workshop=ws, buyer=buyer, vehicle=veh, preferred_date=date.today() + timedelta(days=2)
    )
    quote = WorkshopQuotation.objects.create(
        booking=booking, status=QuotationStatusChoices.DRAFT, total_amount=Decimal("250.00"), currency="GBP", requires_deposit=False
    )
    advance_quotation(quote, QuotationStatusChoices.ACCEPTED)
    wo = WorkOrder.objects.create(
        booking=booking, quotation=quote, workshop=ws, buyer=buyer, vehicle=veh, status=WorkOrderStatusChoices.COMPLETED
    )
    WorkOrderInvoice.objects.create(
        work_order=wo,
        quotation_amount=Decimal("250.00"),
        total_authorized_amount=Decimal("250.00"),
        currency="GBP",
    )

    owner_client = APIClient()
    owner_client.force_authenticate(user=owner)
    inv_res = owner_client.get("/api/v1/workshops/manage/invoices/")
    assert inv_res.status_code == status.HTTP_200_OK
    row = inv_res.json()["results"][0]
    assert row["work_order"] == str(wo.id)
    assert row["work_order_number"] == wo.work_order_number
    assert row["booking_number"] == booking.booking_number

    # 2. ReturnRequestSerializer exposes order currency for multi-currency seller refunds (GBP vs INR)
    cat = PartCategory.objects.create(name="P2 Filters", slug=f"p2-flt-{uuid.uuid4().hex[:6]}")
    part = SparePartListing.objects.create(
        seller=seller,
        name="UK Cabin Filter",
        brand="Mann",
        mpn=f"MN-{uuid.uuid4().hex[:6]}",
        category=cat,
        price=Decimal("45.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )
    order = Order.objects.create(
        order_number=f"DX-GBP-{uuid.uuid4().hex[:6].upper()}",
        buyer=buyer,
        subtotal_taxable_amount=Decimal("45.00"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("45.00"),
        currency="GBP",
        payment_method=PaymentMethodChoices.ONLINE,
        payment_status=PaymentStatusChoices.PAID,
        status=OrderStatusChoices.CONFIRMED,
        shipping_country="GB",
    )
    order_item = OrderItem.objects.create(
        order=order,
        listing=part,
        title=part.name,
        brand=part.brand,
        mpn=part.mpn,
        unit_price=Decimal("45.00"),
        quantity=1,
        taxable_amount=Decimal("45.00"),
        tax_amount=Decimal("0.00"),
        total_amount=Decimal("45.00"),
    )
    ReturnRequest.objects.create(
        request_number=f"RET-P2-{uuid.uuid4().hex[:6].upper()}",
        order=order,
        order_item=order_item,
        buyer=buyer,
        seller=seller,
        request_type=ReturnRequestTypeChoices.RETURN,
        status=ReturnRequestStatusChoices.APPROVED,
        reason=ReturnReasonChoices.DEFECTIVE_ITEM,
        refund_amount=Decimal("45.00"),
    )

    seller_client = APIClient()
    seller_client.force_authenticate(user=seller)
    ret_res = seller_client.get("/api/v1/marketplace/seller/returns/")
    assert ret_res.status_code == status.HTTP_200_OK
    ret_data = ret_res.json()
    records = ret_data["results"] if isinstance(ret_data, dict) and "results" in ret_data else ret_data
    assert len(records) >= 1
    assert records[0]["currency"] == "GBP"
    assert records[0]["order_currency"] == "GBP"

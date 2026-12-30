"""
Regression tests for Phase 3 Stage 3.1 residual regional & currency fallback fixes:
1. Multi-organisation user market ambiguity in AdvertisingCampaignService.resolve_sponsored_feed_country
   & SponsoredFeedView (IN only, GB only, conflicting IN + GB memberships).
2. Advertising webhook fail-closed currency validation (Stripe & Razorpay):
   valid, missing, unsupported, and campaign-mismatched currencies plus duplicate idempotency.
"""

import datetime
import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal

import pytest
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import VehicleMake, VehicleModel
from apps.identity.models import RoleChoices, User
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.models import (
    AdvertisingCampaign,
    CampaignPayment,
    CampaignPaymentStatusChoices,
    CampaignStatusChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    PaymentWebhookEvent,
    SponsoredListing,
    VehicleListing,
)
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)


def _make_user(prefix: str, *roles: str) -> User:
    u = User.objects.create_user(
        email=f"{prefix}_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
        is_active=True,
    )
    for role in roles:
        u.add_role(role)
    return u


def _stripe_sig(body: bytes, secret: str) -> str:
    ts = int(time.time())
    signed = f"{ts}.{body.decode('utf-8')}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _razorpay_sig(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@pytest.mark.django_db
def test_sponsored_feed_multi_org_in_gb_and_conflicting_memberships():
    seller_in = _make_user("s31_in_seller", RoleChoices.SELLER)
    seller_gb = _make_user("s31_gb_seller", RoleChoices.SELLER)
    in_seller_org = Organisation.objects.create(
        name="Delhi Cars",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-DL",
        created_by=seller_in,
    )
    gb_seller_org = Organisation.objects.create(
        name="Bristol Cars",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller_gb,
    )

    make = VehicleMake.objects.create(name=f"MultiOrgMake_{uuid.uuid4().hex[:5]}")
    model = VehicleModel.objects.create(make=make, name="Sedan", year_start=2022)
    in_veh = VehicleListing.objects.create(
        seller=seller_in,
        organisation=in_seller_org,
        title="India MultiOrg Car",
        make=make,
        model=model,
        year=2023,
        vin=f"MA1{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("1200000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    gb_veh = VehicleListing.objects.create(
        seller=seller_gb,
        organisation=gb_seller_org,
        title="UK MultiOrg Car",
        make=make,
        model=model,
        year=2023,
        vin=f"SAL{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("22000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    today = timezone.localdate()
    c_in = AdvertisingCampaign.objects.create(
        title="IN MultiOrg Feed Ad",
        seller=seller_in,
        organisation=in_seller_org,
        campaign_type=CampaignTypeChoices.VEHICLES,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=5),
        currency="INR",
        total_budget_minor=10000,
        daily_rate_minor=2000,
        package_code="5_DAYS",
    )
    c_gb = AdvertisingCampaign.objects.create(
        title="GB MultiOrg Feed Ad",
        seller=seller_gb,
        organisation=gb_seller_org,
        campaign_type=CampaignTypeChoices.VEHICLES,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=5),
        currency="GBP",
        total_budget_minor=10000,
        daily_rate_minor=2000,
        package_code="5_DAYS",
    )
    SponsoredListing.objects.create(campaign=c_in, vehicle_listing=in_veh, is_active=True)
    SponsoredListing.objects.create(campaign=c_gb, vehicle_listing=gb_veh, is_active=True)

    # 1. IN-only multi-org buyer
    buyer_in = _make_user("s31_b_in", RoleChoices.BUYER)
    org_in_1 = Organisation.objects.create(
        name="IN Fleet 1", type=OrganisationTypeChoices.FLEET_OPERATOR, country="IN", jurisdiction="IN-KA", created_by=buyer_in
    )
    org_in_2 = Organisation.objects.create(
        name="IN Fleet 2", type=OrganisationTypeChoices.FLEET_OPERATOR, country="IN", jurisdiction="IN-MH", created_by=buyer_in
    )
    org_in_1.add_member(buyer_in, role=OrganisationRoleChoices.OWNER)
    org_in_2.add_member(buyer_in, role=OrganisationRoleChoices.MEMBER)

    assert AdvertisingCampaignService.resolve_sponsored_feed_country(user=buyer_in) == "IN"
    client = APIClient()
    client.force_authenticate(user=buyer_in)
    res_in = client.get("/api/v1/marketplace/advertising/sponsored-feed/?type=VEHICLES&limit=10")
    assert res_in.status_code == status.HTTP_200_OK
    assert [i["listing"]["id"] for i in res_in.data] == [str(in_veh.id)]

    # 2. GB-only multi-org buyer
    buyer_gb = _make_user("s31_b_gb", RoleChoices.BUYER)
    org_gb_1 = Organisation.objects.create(
        name="GB Fleet 1", type=OrganisationTypeChoices.FLEET_OPERATOR, country="GB", jurisdiction="GB-ENG", created_by=buyer_gb
    )
    org_gb_1.add_member(buyer_gb, role=OrganisationRoleChoices.OWNER)
    assert AdvertisingCampaignService.resolve_sponsored_feed_country(user=buyer_gb) == "GB"

    client.force_authenticate(user=buyer_gb)
    res_gb = client.get("/api/v1/marketplace/advertising/sponsored-feed/?type=VEHICLES&limit=10")
    assert res_gb.status_code == status.HTTP_200_OK
    assert [i["listing"]["id"] for i in res_gb.data] == [str(gb_veh.id)]

    # 3. Conflicting IN + GB memberships -> ambiguous (returns None / [] unless explicit ?country= provided)
    buyer_conflict = _make_user("s31_b_conflict", RoleChoices.BUYER)
    org_mix_in = Organisation.objects.create(
        name="Mix India", type=OrganisationTypeChoices.FLEET_OPERATOR, country="IN", jurisdiction="IN-MH", created_by=buyer_conflict
    )
    org_mix_gb = Organisation.objects.create(
        name="Mix UK", type=OrganisationTypeChoices.WORKSHOP, country="GB", jurisdiction="GB-ENG", created_by=buyer_conflict
    )
    org_mix_in.add_member(buyer_conflict, role=OrganisationRoleChoices.OWNER)
    org_mix_gb.add_member(buyer_conflict, role=OrganisationRoleChoices.OWNER)

    assert AdvertisingCampaignService.resolve_sponsored_feed_country(user=buyer_conflict) is None
    client.force_authenticate(user=buyer_conflict)
    res_ambig = client.get("/api/v1/marketplace/advertising/sponsored-feed/?type=VEHICLES&limit=10")
    assert res_ambig.status_code == status.HTTP_200_OK
    assert res_ambig.data == []

    # Explicit market override still works cleanly
    res_explicit = client.get("/api/v1/marketplace/advertising/sponsored-feed/?type=VEHICLES&country=GB&limit=10")
    assert res_explicit.status_code == status.HTTP_200_OK
    assert [i["listing"]["id"] for i in res_explicit.data] == [str(gb_veh.id)]


def _create_approved_campaign(*, currency: str, target_country: str) -> AdvertisingCampaign:
    seller = _make_user(f"s31_wh_{currency.lower()}", RoleChoices.SELLER)
    make = VehicleMake.objects.create(name=f"WHMake_{uuid.uuid4().hex[:5]}")
    model = VehicleModel.objects.create(make=make, name="Touring", year_start=2022)
    veh = VehicleListing.objects.create(
        seller=seller,
        title=f"Webhook Vehicle {currency}",
        make=make,
        model=model,
        year=2023,
        vin=f"WBA{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("25000.00") if currency == "GBP" else Decimal("1500000.00"),
        currency=currency,
        status=ListingStatusChoices.APPROVED,
    )
    campaign = AdvertisingCampaignService.create_campaign(
        seller=seller,
        title=f"Webhook {currency} Campaign",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency=currency,
        target_country=target_country,
        package_code="7_DAYS",
        start_date=timezone.localdate(),
    )
    AdvertisingCampaignService.attach_listings(campaign, [veh.id], seller)
    campaign.status = CampaignStatusChoices.APPROVED
    campaign.save(update_fields=["status", "updated_at"])
    return campaign


@pytest.mark.django_db
def test_stripe_advertising_webhook_fails_closed_on_missing_unsupported_and_mismatched_currency():
    campaign = _create_approved_campaign(currency="GBP", target_country="GB")
    client = APIClient()
    secret = getattr(settings, "STRIPE_WEBHOOK_SECRET", "whsec_test_stripe_secret")

    def post_stripe(evt_id: str, extra_obj: dict):
        obj = {
            "id": f"cs_{uuid.uuid4().hex[:8]}",
            "object": "checkout.session",
            "payment_status": "paid",
            "amount_total": campaign.total_budget_minor,
            "client_reference_id": str(campaign.id),
            "metadata": {"campaign_id": str(campaign.id)},
            "payment_intent": f"pi_{uuid.uuid4().hex[:8]}",
            **extra_obj,
        }
        body = json.dumps({
            "id": evt_id,
            "type": "checkout.session.completed",
            "data": {"object": obj},
        }).encode("utf-8")
        return client.post(
            "/api/v1/marketplace/advertising/webhook/stripe/",
            data=body,
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE=_stripe_sig(body, secret),
        )

    # 1. Missing currency (key omitted AND blank string) must fail closed, never default to GBP
    resp_missing = post_stripe(f"evt_miss_{uuid.uuid4().hex[:6]}", {})
    assert resp_missing.status_code == status.HTTP_400_BAD_REQUEST
    resp_blank = post_stripe(f"evt_blank_{uuid.uuid4().hex[:6]}", {"currency": ""})
    assert resp_blank.status_code == status.HTTP_400_BAD_REQUEST

    # 2. Unsupported currency rejected
    resp_usd = post_stripe(f"evt_usd_{uuid.uuid4().hex[:6]}", {"currency": "usd"})
    assert resp_usd.status_code == status.HTTP_400_BAD_REQUEST

    # 3. Campaign-mismatched currency rejected
    resp_inr = post_stripe(f"evt_inr_{uuid.uuid4().hex[:6]}", {"currency": "inr"})
    assert resp_inr.status_code == status.HTTP_400_BAD_REQUEST

    campaign.refresh_from_db()
    assert campaign.payment_status != CampaignPaymentStatusChoices.PAID
    assert CampaignPayment.objects.filter(campaign=campaign).count() == 0

    # 4. Valid currency succeeds and duplicate delivery remains idempotent
    valid_evt = f"evt_ok_{uuid.uuid4().hex[:8]}"
    valid_pi = f"pi_ok_{uuid.uuid4().hex[:8]}"
    resp_ok = post_stripe(valid_evt, {"currency": "gbp", "payment_intent": valid_pi})
    assert resp_ok.status_code == status.HTTP_200_OK
    assert resp_ok.data["status"] == "success"

    resp_dup = post_stripe(valid_evt, {"currency": "gbp", "payment_intent": valid_pi})
    assert resp_dup.status_code == status.HTTP_200_OK
    assert resp_dup.data["status"] == "already_processed"
    assert CampaignPayment.objects.filter(campaign=campaign).count() == 1


@pytest.mark.django_db
def test_razorpay_advertising_webhook_fails_closed_on_missing_unsupported_and_mismatched_currency():
    campaign = _create_approved_campaign(currency="INR", target_country="IN")
    client = APIClient()
    rzp_secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "rzp_test_webhook_secret")

    def post_rzp(evt_id: str, entity_overrides: dict, omit_currency: bool = False):
        entity = {
            "id": f"pay_{uuid.uuid4().hex[:8]}",
            "order_id": "order_stage31_fixed",
            "amount": campaign.total_budget_minor,
            "notes": {"campaign_id": str(campaign.id)},
            **entity_overrides,
        }
        if omit_currency:
            entity.pop("currency", None)
        body = json.dumps({
            "event_id": evt_id,
            "event": "payment.captured",
            "payload": {"payment": {"entity": entity}},
        }).encode("utf-8")
        return client.post(
            "/api/v1/marketplace/advertising/webhook/razorpay/",
            data=body,
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE=_razorpay_sig(body, rzp_secret),
        )

    # 1. Missing currency must fail closed, never default to INR
    resp_missing = post_rzp(f"evt_rzp_miss_{uuid.uuid4().hex[:6]}", {}, omit_currency=True)
    assert resp_missing.status_code == status.HTTP_400_BAD_REQUEST
    resp_blank = post_rzp(f"evt_rzp_blank_{uuid.uuid4().hex[:6]}", {"currency": ""})
    assert resp_blank.status_code == status.HTTP_400_BAD_REQUEST

    # 2. Unsupported currency rejected
    resp_eur = post_rzp(f"evt_rzp_eur_{uuid.uuid4().hex[:6]}", {"currency": "EUR"})
    assert resp_eur.status_code == status.HTTP_400_BAD_REQUEST

    # 3. Campaign-mismatched currency rejected
    resp_gbp = post_rzp(f"evt_rzp_gbp_{uuid.uuid4().hex[:6]}", {"currency": "GBP"})
    assert resp_gbp.status_code == status.HTTP_400_BAD_REQUEST

    campaign.refresh_from_db()
    assert campaign.payment_status != CampaignPaymentStatusChoices.PAID
    assert CampaignPayment.objects.filter(campaign=campaign).count() == 0

    # 4. Direct service call rejects empty/unsupported currency too
    with pytest.raises(ValidationError):
        AdvertisingCampaignService.record_successful_payment(
            campaign_id=campaign.id,
            provider="RAZORPAY",
            gateway_reference="order_direct_miss",
            gateway_payment_id="pay_direct_miss",
            amount_minor=campaign.total_budget_minor,
            currency="",
        )

    # 5. Valid Razorpay webhook succeeds and duplicate replay is idempotent
    valid_evt = f"evt_rzp_ok_{uuid.uuid4().hex[:8]}"
    valid_pay = f"pay_rzp_ok_{uuid.uuid4().hex[:8]}"
    resp_ok = post_rzp(valid_evt, {"currency": "INR", "id": valid_pay})
    assert resp_ok.status_code == status.HTTP_200_OK
    assert resp_ok.data["status"] == "success"

    resp_dup = post_rzp(valid_evt, {"currency": "INR", "id": valid_pay})
    assert resp_dup.status_code == status.HTTP_200_OK
    assert resp_dup.data["status"] == "already_processed"
    assert CampaignPayment.objects.filter(campaign=campaign).count() == 1
    assert PaymentWebhookEvent.objects.filter(provider="RAZORPAY", event_id=valid_evt, processed=True).exists()

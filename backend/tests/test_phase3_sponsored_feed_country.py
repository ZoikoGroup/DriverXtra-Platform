"""
Regression tests for Phase 3 Buyer Sponsored Feed Backend Country Resolution & Targeting.

Covers:
1. Explicit IN country targeting (vehicles & spare parts) and alias normalization.
2. Explicit GB country targeting (vehicles & spare parts) and alias normalization.
3. Missing country for anonymous and regionless authenticated buyers returns [] without inventing GB or IN.
4. Invalid/unsupported country returns 400 UNSUPPORTED_COUNTRY without falling back to GB.
5. Authenticated buyer regional resolution via active Organisation (country/jurisdiction),
   DeliveryAddress (prioritizing is_default=True), and explicit query override.
6. Safe exclusion of unknown-country and cross-country mismatched sponsored listings.
"""

import datetime
import uuid
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.identity.models import DeliveryAddress, RoleChoices, User
from apps.marketplace.models import (
    AdvertisingCampaign,
    CampaignPaymentStatusChoices,
    CampaignStatusChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    SparePartListing,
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


def _activate_campaign(
    *,
    seller: User,
    organisation: Organisation | None,
    campaign_type: str,
    currency: str,
    title: str,
) -> AdvertisingCampaign:
    today = timezone.localdate()
    return AdvertisingCampaign.objects.create(
        title=title,
        seller=seller,
        organisation=organisation,
        campaign_type=campaign_type,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=7),
        currency=currency,
        total_budget_minor=10000,
        daily_rate_minor=1428,
        package_code="7_DAYS",
    )


@pytest.fixture
def sponsored_markets(db):
    seller_in = _make_user("sf_in_seller", RoleChoices.SELLER)
    seller_gb = _make_user("sf_gb_seller", RoleChoices.SELLER)

    in_org = Organisation.objects.create(
        name="Delhi Auto Group",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-DL",
        created_by=seller_in,
    )
    in_org.add_member(seller_in, role=OrganisationRoleChoices.OWNER)

    gb_org = Organisation.objects.create(
        name="London Motors Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller_gb,
    )
    gb_org.add_member(seller_gb, role=OrganisationRoleChoices.OWNER)

    make = VehicleMake.objects.create(name=f"Brand_{uuid.uuid4().hex[:5]}")
    model = VehicleModel.objects.create(make=make, name="Touring", year_start=2021)
    cat = PartCategory.objects.create(name="Brakes", slug=f"brakes-{uuid.uuid4().hex[:6]}")

    in_veh = VehicleListing.objects.create(
        seller=seller_in,
        organisation=in_org,
        title="India Sponsored SUV",
        make=make,
        model=model,
        year=2023,
        vin=f"MA1{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("1800000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    gb_veh = VehicleListing.objects.create(
        seller=seller_gb,
        organisation=gb_org,
        title="UK Sponsored Estate",
        make=make,
        model=model,
        year=2023,
        vin=f"SAL{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("28500.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    unknown_veh = VehicleListing.objects.create(
        seller=seller_gb,
        organisation=None,
        title="Unknown Country USD Vehicle",
        make=make,
        model=model,
        year=2023,
        vin=f"1HG{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("31000.00"),
        currency="USD",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    in_part = SparePartListing.objects.create(
        seller=seller_in,
        organisation=in_org,
        name="India Ceramic Brake Kit",
        brand="Bosch",
        mpn=f"IN-BRK-{uuid.uuid4().hex[:6]}",
        category=cat,
        price=Decimal("4200.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("28.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=10,
    )
    gb_part = SparePartListing.objects.create(
        seller=seller_gb,
        organisation=gb_org,
        name="UK Brembo Disc Pair",
        brand="Brembo",
        mpn=f"GB-BRK-{uuid.uuid4().hex[:6]}",
        category=cat,
        price=Decimal("185.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=10,
    )

    c_in_veh = _activate_campaign(
        seller=seller_in,
        organisation=in_org,
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="INR",
        title="IN Vehicle Ad",
    )
    c_gb_veh = _activate_campaign(
        seller=seller_gb,
        organisation=gb_org,
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="GBP",
        title="GB Vehicle Ad",
    )
    c_unk_veh = _activate_campaign(
        seller=seller_gb,
        organisation=None,
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="USD",
        title="USD Vehicle Ad",
    )
    c_mismatch_veh = _activate_campaign(
        seller=seller_in,
        organisation=in_org,
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="INR",
        title="Cross-Country Mismatch Ad",
    )

    SponsoredListing.objects.create(campaign=c_in_veh, vehicle_listing=in_veh, is_active=True)
    SponsoredListing.objects.create(campaign=c_gb_veh, vehicle_listing=gb_veh, is_active=True)
    SponsoredListing.objects.create(campaign=c_unk_veh, vehicle_listing=unknown_veh, is_active=True)
    SponsoredListing.objects.create(campaign=c_mismatch_veh, vehicle_listing=gb_veh, is_active=True)

    c_in_part = _activate_campaign(
        seller=seller_in,
        organisation=in_org,
        campaign_type=CampaignTypeChoices.SPARE_PARTS,
        currency="INR",
        title="IN Parts Ad",
    )
    c_gb_part = _activate_campaign(
        seller=seller_gb,
        organisation=gb_org,
        campaign_type=CampaignTypeChoices.SPARE_PARTS,
        currency="GBP",
        title="GB Parts Ad",
    )
    SponsoredListing.objects.create(campaign=c_in_part, part_listing=in_part, is_active=True)
    SponsoredListing.objects.create(campaign=c_gb_part, part_listing=gb_part, is_active=True)

    return {
        "in_org": in_org,
        "gb_org": gb_org,
        "in_veh": in_veh,
        "gb_veh": gb_veh,
        "unknown_veh": unknown_veh,
        "in_part": in_part,
        "gb_part": gb_part,
    }


@pytest.mark.django_db
class TestSponsoredFeedCountryResolution:
    FEED_URL = "/api/v1/marketplace/advertising/sponsored-feed/"

    def test_explicit_in_country_returns_only_indian_listings(self, sponsored_markets):
        client = APIClient()

        resp_veh = client.get(f"{self.FEED_URL}?type=VEHICLES&country=IN&limit=10")
        assert resp_veh.status_code == status.HTTP_200_OK
        veh_ids = [item["listing"]["id"] for item in resp_veh.data]
        assert veh_ids == [str(sponsored_markets["in_veh"].id)]

        # Alias normalization ("India")
        resp_alias = client.get(f"{self.FEED_URL}?type=SPARE_PARTS&country=India&limit=10")
        assert resp_alias.status_code == status.HTTP_200_OK
        part_ids = [item["listing"]["id"] for item in resp_alias.data]
        assert part_ids == [str(sponsored_markets["in_part"].id)]

    def test_explicit_gb_country_returns_only_uk_listings(self, sponsored_markets):
        client = APIClient()

        resp_veh = client.get(f"{self.FEED_URL}?type=VEHICLES&country=GB&limit=10")
        assert resp_veh.status_code == status.HTTP_200_OK
        veh_ids = [item["listing"]["id"] for item in resp_veh.data]
        assert veh_ids == [str(sponsored_markets["gb_veh"].id)]

        # Alias normalization ("UK")
        resp_alias = client.get(f"{self.FEED_URL}?type=SPARE_PARTS&country=UK&limit=10")
        assert resp_alias.status_code == status.HTTP_200_OK
        part_ids = [item["listing"]["id"] for item in resp_alias.data]
        assert part_ids == [str(sponsored_markets["gb_part"].id)]

    def test_missing_country_does_not_default_to_gb_or_in(self, sponsored_markets):
        # Anonymous buyer with omitted or blank country receives empty feed, never GB fallback
        anon = APIClient()
        resp_omitted = anon.get(f"{self.FEED_URL}?type=VEHICLES&limit=10")
        assert resp_omitted.status_code == status.HTTP_200_OK
        assert resp_omitted.data == []

        resp_blank = anon.get(f"{self.FEED_URL}?type=VEHICLES&country=&limit=10")
        assert resp_blank.status_code == status.HTTP_200_OK
        assert resp_blank.data == []

        # Authenticated buyer with NO org, NO addresses, NO orders receives []
        bare_buyer = _make_user("sf_bare_buyer", RoleChoices.BUYER)
        auth_client = APIClient()
        auth_client.force_authenticate(user=bare_buyer)
        resp_bare = auth_client.get(f"{self.FEED_URL}?type=VEHICLES&limit=10")
        assert resp_bare.status_code == status.HTTP_200_OK
        assert resp_bare.data == []

    def test_invalid_country_returns_400_without_gb_fallback(self, sponsored_markets):
        client = APIClient()

        for bad_country in ("US", "FR", "INVALID"):
            resp = client.get(f"{self.FEED_URL}?type=VEHICLES&country={bad_country}&limit=10")
            assert resp.status_code == status.HTTP_400_BAD_REQUEST
            assert resp.data["code"] == "UNSUPPORTED_COUNTRY"

    def test_authenticated_buyer_uses_authoritative_org_jurisdiction_and_delivery_address(self, sponsored_markets):
        # 1. Buyer with active Indian Organisation
        org_buyer = _make_user("sf_org_in_buyer", RoleChoices.BUYER)
        buyer_in_org = Organisation.objects.create(
            name="Bangalore Fleet Buyers",
            type=OrganisationTypeChoices.FLEET_OPERATOR,
            country="IN",
            jurisdiction="IN-KA",
            created_by=org_buyer,
        )
        buyer_in_org.add_member(org_buyer, role=OrganisationRoleChoices.OWNER)

        c1 = APIClient()
        c1.force_authenticate(user=org_buyer)
        resp_org = c1.get(f"{self.FEED_URL}?type=VEHICLES&limit=10")
        assert resp_org.status_code == status.HTTP_200_OK
        assert [i["listing"]["id"] for i in resp_org.data] == [str(sponsored_markets["in_veh"].id)]

        # Explicit country param still overrides inferred user region
        resp_override = c1.get(f"{self.FEED_URL}?type=VEHICLES&country=GB&limit=10")
        assert resp_override.status_code == status.HTTP_200_OK
        assert [i["listing"]["id"] for i in resp_override.data] == [str(sponsored_markets["gb_veh"].id)]

        # 2. Buyer whose organisation has blank country but valid jurisdiction ('IN-MH')
        Organisation.objects.filter(id=buyer_in_org.id).update(country="", jurisdiction="IN-MH")
        resp_jur = c1.get(f"{self.FEED_URL}?type=SPARE_PARTS&limit=10")
        assert resp_jur.status_code == status.HTTP_200_OK
        assert [i["listing"]["id"] for i in resp_jur.data] == [str(sponsored_markets["in_part"].id)]

        # 3. Buyer without org resolves default DeliveryAddress (preferring is_default=True)
        addr_buyer = _make_user("sf_addr_buyer", RoleChoices.BUYER)
        DeliveryAddress.objects.create(
            user=addr_buyer,
            recipient_name="UK Non Default",
            phone_number="+447123456789",
            address_line1="10 Downing St",
            city="London",
            state="London",
            postal_code="SW1A 2AA",
            country="United Kingdom",
            country_code="GB",
            is_default=False,
        )
        DeliveryAddress.objects.create(
            user=addr_buyer,
            recipient_name="IN Default Addr",
            phone_number="+919876543210",
            address_line1="MG Road",
            city="Hyderabad",
            state="TS",
            postal_code="500001",
            country="India",
            country_code="IN",
            is_default=True,
        )
        c2 = APIClient()
        c2.force_authenticate(user=addr_buyer)
        resp_addr = c2.get(f"{self.FEED_URL}?type=VEHICLES&limit=10")
        assert resp_addr.status_code == status.HTTP_200_OK
        assert [i["listing"]["id"] for i in resp_addr.data] == [str(sponsored_markets["in_veh"].id)]

        # 4. Buyer with only unsupported DeliveryAddress (US) gets [], never GB or IN
        us_buyer = _make_user("sf_us_buyer", RoleChoices.BUYER)
        DeliveryAddress.objects.create(
            user=us_buyer,
            recipient_name="US Addr",
            phone_number="+15551234567",
            address_line1="100 Main St",
            city="Austin",
            state="TX",
            postal_code="78701",
            country="United States",
            country_code="US",
            is_default=True,
        )
        c3 = APIClient()
        c3.force_authenticate(user=us_buyer)
        resp_us = c3.get(f"{self.FEED_URL}?type=VEHICLES&limit=10")
        assert resp_us.status_code == status.HTTP_200_OK
        assert resp_us.data == []

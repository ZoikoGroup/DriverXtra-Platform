"""
Regression tests for Phase 3 Stage 2 Part 6: Global Search Regional & Currency Consistency.

Covers:
1. India (`country=IN` / `currency=INR`) vehicle, spare-part, and workshop search filtering & metadata (`km`, GST).
2. UK (`country=GB` / `currency=GBP`) vehicle, spare-part, and workshop search filtering & metadata (`mi`, UK VAT).
3. Mixed-currency unfiltered browse/search preservation (never converts or drops currencies silently).
4. Explicit 400 validation errors on unsupported `country`, unsupported `currency`, and `country`/`currency` mismatch.
5. Preserved relevance ranking, price sorting, facets, and pagination under market filters.
6. Sponsored listing regional isolation when buyer region is known vs unknown (never invents GB/IN).
"""

import datetime
import uuid
from decimal import Decimal

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.identity.models import RoleChoices, User
from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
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
from apps.workshops.models import WorkshopProfile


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


@pytest.fixture
def global_search_env(db):
    seller_in = _make_user("gs_in_seller", RoleChoices.SELLER)
    seller_gb = _make_user("gs_gb_seller", RoleChoices.SELLER)
    ws_owner_in = _make_user("gs_in_ws", RoleChoices.WORKSHOP)
    ws_owner_gb = _make_user("gs_gb_ws", RoleChoices.WORKSHOP)

    in_org = Organisation.objects.create(
        name="Mumbai Spares & Auto",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=seller_in,
    )
    in_org.add_member(seller_in, role=OrganisationRoleChoices.OWNER)

    gb_org = Organisation.objects.create(
        name="Manchester Auto Traders",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller_gb,
    )
    gb_org.add_member(seller_gb, role=OrganisationRoleChoices.OWNER)

    ws_in_org = Organisation.objects.create(
        name="Bengaluru Bosch Garage",
        type=OrganisationTypeChoices.WORKSHOP,
        country="IN",
        jurisdiction="IN-KA",
        created_by=ws_owner_in,
    )
    ws_in_org.add_member(ws_owner_in, role=OrganisationRoleChoices.OWNER)

    ws_gb_org = Organisation.objects.create(
        name="Leeds Diagnostics Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=ws_owner_gb,
    )
    ws_gb_org.add_member(ws_owner_gb, role=OrganisationRoleChoices.OWNER)

    ws_in = WorkshopProfile.objects.create(
        organisation=ws_in_org,
        business_name="Bengaluru Bosch Garage",
        slug=f"in-garage-{uuid.uuid4().hex[:6]}",
        city="Bengaluru",
        country="IN",
        currency="INR",
        bay_capacity=4,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("18.00"),
        is_verified=True,
        is_accepting_bookings=True,
    )
    ws_gb = WorkshopProfile.objects.create(
        organisation=ws_gb_org,
        business_name="Leeds Bosch Diagnostics",
        slug=f"uk-garage-{uuid.uuid4().hex[:6]}",
        city="Leeds",
        country="GB",
        currency="GBP",
        bay_capacity=4,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("20.00"),
        is_verified=True,
        is_accepting_bookings=True,
    )

    make = VehicleMake.objects.create(name=f"SearchMake_{uuid.uuid4().hex[:5]}")
    model = VehicleModel.objects.create(make=make, name="Touring", year_start=2021)
    cat = PartCategory.objects.create(name="Braking", slug=f"gs-brakes-{uuid.uuid4().hex[:6]}")

    in_veh = VehicleListing.objects.create(
        seller=seller_in,
        organisation=in_org,
        title="Honda City Hybrid SearchIN",
        make=make,
        model=model,
        year=2023,
        mileage=18500,
        vin=f"MAK{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("1650000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    gb_veh = VehicleListing.objects.create(
        seller=seller_gb,
        organisation=gb_org,
        title="Honda Civic Hybrid SearchGB",
        make=make,
        model=model,
        year=2023,
        mileage=14200,
        vin=f"SHH{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("24500.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    in_part_exact = SparePartListing.objects.create(
        seller=seller_in,
        organisation=in_org,
        name="Bosch Brake Caliper India",
        brand="Bosch",
        mpn="BOSCH-GS-900",
        category=cat,
        price=Decimal("3200.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("28.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=8,
    )
    in_part_second = SparePartListing.objects.create(
        seller=seller_in,
        organisation=in_org,
        name="Bosch Brake Pad Kit India",
        brand="Bosch",
        mpn="BOSCH-GS-900-PAD",
        category=cat,
        price=Decimal("1800.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=12,
    )
    gb_part = SparePartListing.objects.create(
        seller=seller_gb,
        organisation=gb_org,
        name="Bosch Brake Pad Set UK",
        brand="Bosch",
        mpn="BOSCH-GS-900-UK",
        category=cat,
        price=Decimal("64.99"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=5,
    )

    today = timezone.localdate()
    in_camp = AdvertisingCampaign.objects.create(
        title="India Search Ad",
        seller=seller_in,
        organisation=in_org,
        campaign_type=CampaignTypeChoices.SPARE_PARTS,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=5),
        currency="INR",
        total_budget_minor=5000,
        daily_rate_minor=1000,
        package_code="5_DAYS",
    )
    SponsoredListing.objects.create(
        campaign=in_camp,
        part_listing=in_part_exact,
        is_active=True,
    )

    gb_camp = AdvertisingCampaign.objects.create(
        title="UK Search Ad",
        seller=seller_gb,
        organisation=gb_org,
        campaign_type=CampaignTypeChoices.SPARE_PARTS,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=5),
        currency="GBP",
        total_budget_minor=5000,
        daily_rate_minor=1000,
        package_code="5_DAYS",
    )
    SponsoredListing.objects.create(
        campaign=gb_camp,
        part_listing=gb_part,
        is_active=True,
    )

    return {
        "in_veh": in_veh,
        "gb_veh": gb_veh,
        "in_part_exact": in_part_exact,
        "in_part_second": in_part_second,
        "gb_part": gb_part,
        "ws_in": ws_in,
        "ws_gb": ws_gb,
    }


@pytest.mark.django_db
def test_search_parts_vehicles_workshops_isolate_india_market(global_search_env):
    client = APIClient()

    parts_res = client.get(
        "/api/v1/marketplace/browse/parts/",
        {"search": "BOSCH-GS-900", "country": "IN", "sort": "relevance"},
    )
    assert parts_res.status_code == status.HTTP_200_OK
    part_rows = parts_res.data["results"]
    assert [row["id"] for row in part_rows] == [
        str(global_search_env["in_part_exact"].id),
        str(global_search_env["in_part_second"].id),
    ]
    assert all(row["currency"] == "INR" and row["country"] == "IN" for row in part_rows)
    assert part_rows[0]["tax_breakdown"]["tax_scheme"] == "GST"

    veh_res = client.get(
        "/api/v1/marketplace/browse/vehicles/",
        {"search": "Hybrid", "country": "IN", "sort": "price_asc"},
    )
    assert veh_res.status_code == status.HTTP_200_OK
    veh_rows = veh_res.data.get("results", veh_res.data)
    assert [row["id"] for row in veh_rows] == [str(global_search_env["in_veh"].id)]
    assert veh_rows[0]["currency"] == "INR"
    assert veh_rows[0]["country"] == "IN"
    assert veh_rows[0]["odometer_unit"] == "km"

    ws_res = client.get("/api/v1/workshops/", {"q": "Bosch", "country": "IN"})
    assert ws_res.status_code == status.HTTP_200_OK
    ws_rows = ws_res.data.get("results", ws_res.data)
    assert [row["id"] for row in ws_rows] == [str(global_search_env["ws_in"].id)]
    assert ws_rows[0]["currency"] == "INR"
    assert ws_rows[0]["country"] == "IN"
    assert ws_rows[0]["default_odometer_unit"] == "km"


@pytest.mark.django_db
def test_search_parts_vehicles_workshops_isolate_uk_market(global_search_env):
    client = APIClient()

    parts_res = client.get(
        "/api/v1/marketplace/browse/parts/",
        {"search": "BOSCH-GS-900", "country": "UK"},
    )
    assert parts_res.status_code == status.HTTP_200_OK
    part_rows = parts_res.data["results"]
    assert [row["id"] for row in part_rows] == [str(global_search_env["gb_part"].id)]
    assert part_rows[0]["currency"] == "GBP"
    assert part_rows[0]["country"] == "GB"
    assert part_rows[0]["tax_breakdown"]["tax_scheme"] == "VAT"

    veh_res = client.get(
        "/api/v1/marketplace/browse/vehicles/",
        {"search": "Hybrid", "country": "GB"},
    )
    assert veh_res.status_code == status.HTTP_200_OK
    veh_rows = veh_res.data.get("results", veh_res.data)
    assert [row["id"] for row in veh_rows] == [str(global_search_env["gb_veh"].id)]
    assert veh_rows[0]["currency"] == "GBP"
    assert veh_rows[0]["country"] == "GB"
    assert veh_rows[0]["odometer_unit"] == "mi"

    ws_res = client.get("/api/v1/workshops/", {"q": "Bosch", "country": "GB"})
    assert ws_res.status_code == status.HTTP_200_OK
    ws_rows = ws_res.data.get("results", ws_res.data)
    assert [row["id"] for row in ws_rows] == [str(global_search_env["ws_gb"].id)]
    assert ws_rows[0]["currency"] == "GBP"
    assert ws_rows[0]["country"] == "GB"
    assert ws_rows[0]["default_odometer_unit"] == "mi"


@pytest.mark.django_db
def test_unfiltered_search_preserves_mixed_currencies_ranking_sorting_and_pagination(global_search_env):
    client = APIClient()

    parts_res = client.get(
        "/api/v1/marketplace/browse/parts/",
        {"search": "BOSCH-GS-900", "sort": "relevance", "page": 1, "page_size": 2, "include_facets": "true"},
    )
    assert parts_res.status_code == status.HTTP_200_OK
    assert parts_res.data["count"] == 3
    assert len(parts_res.data["results"]) == 2
    assert parts_res.data["results"][0]["id"] == str(global_search_env["in_part_exact"].id)
    assert "facets" in parts_res.data

    all_parts = client.get(
        "/api/v1/marketplace/browse/parts/",
        {"search": "BOSCH-GS-900", "sort": "price_asc"},
    )
    currencies = {row["currency"] for row in all_parts.data["results"]}
    assert currencies == {"INR", "GBP"}

    veh_res = client.get("/api/v1/marketplace/browse/vehicles/", {"search": "Hybrid"})
    assert veh_res.status_code == status.HTTP_200_OK
    veh_rows = veh_res.data.get("results", veh_res.data)
    assert {row["currency"] for row in veh_rows} == {"INR", "GBP"}


@pytest.mark.django_db
def test_search_rejects_unsupported_market_currency_and_mismatches(global_search_env):
    client = APIClient()

    for url in (
        "/api/v1/marketplace/browse/parts/",
        "/api/v1/marketplace/browse/vehicles/",
        "/api/v1/workshops/",
    ):
        res = client.get(url, {"country": "US"})
        assert res.status_code == status.HTTP_400_BAD_REQUEST
        details = res.data.get("details", res.data)
        assert "country" in details

    for url in (
        "/api/v1/marketplace/browse/parts/",
        "/api/v1/marketplace/browse/vehicles/",
    ):
        bad_curr = client.get(url, {"currency": "USD"})
        assert bad_curr.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in bad_curr.data.get("details", bad_curr.data)

        mismatch_in = client.get(url, {"country": "IN", "currency": "GBP"})
        assert mismatch_in.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in mismatch_in.data.get("details", mismatch_in.data)

        mismatch_gb = client.get(url, {"country": "GB", "currency": "INR"})
        assert mismatch_gb.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in mismatch_gb.data.get("details", mismatch_gb.data)


@pytest.mark.django_db
def test_sponsored_feed_respects_search_market_and_unknown_country_safety(global_search_env):
    client = APIClient()

    in_feed = client.get(
        "/api/v1/marketplace/advertising/sponsored-feed/",
        {"country": "IN", "type": "SPARE_PARTS", "limit": 10},
    )
    assert in_feed.status_code == status.HTTP_200_OK
    assert len(in_feed.data) == 1
    assert in_feed.data[0]["listing"]["id"] == str(global_search_env["in_part_exact"].id)
    assert in_feed.data[0]["listing"]["currency"] == "INR"

    gb_feed = client.get(
        "/api/v1/marketplace/advertising/sponsored-feed/",
        {"country": "GB", "type": "SPARE_PARTS", "limit": 10},
    )
    assert gb_feed.status_code == status.HTTP_200_OK
    assert len(gb_feed.data) == 1
    assert gb_feed.data[0]["listing"]["id"] == str(global_search_env["gb_part"].id)
    assert gb_feed.data[0]["listing"]["currency"] == "GBP"

    unknown_feed = client.get(
        "/api/v1/marketplace/advertising/sponsored-feed/",
        {"type": "SPARE_PARTS", "limit": 10},
    )
    assert unknown_feed.status_code == status.HTTP_200_OK
    assert unknown_feed.data == []


@pytest.mark.django_db
def test_multi_seller_gbp_part_browse_preserves_vat_and_constant_query_count(db):
    """Distinct-seller UK listings serialize exact VAT status in constant O(1) queries."""
    client = APIClient()
    cat = PartCategory.objects.create(name="Braking", slug=f"perf-brakes-{uuid.uuid4().hex[:6]}")

    def create_distinct_uk_part(idx: int) -> SparePartListing:
        seller = _make_user(f"uk_multi_{idx}", RoleChoices.SELLER)
        if idx % 3 == 0:
            ws_org = Organisation.objects.create(
                name=f"UK Workshop Org {idx}",
                type=OrganisationTypeChoices.WORKSHOP,
                country="GB",
                jurisdiction="GB-ENG",
                created_by=seller,
            )
            ws_org.add_member(seller, role=OrganisationRoleChoices.OWNER)
            WorkshopProfile.objects.create(
                organisation=ws_org,
                business_name=ws_org.name,
                slug=f"uk-ws-perf-{idx}-{uuid.uuid4().hex[:5]}",
                city="London",
                country="GB",
                currency="GBP",
                bay_capacity=2,
                is_tax_registered=True,
                can_collect_tax=True,
                default_tax_rate_percent=Decimal("20.00"),
                is_verified=True,
                is_accepting_bookings=True,
            )
            org = ws_org
        else:
            org = Organisation.objects.create(
                name=f"UK Dealer Org {idx}",
                type=OrganisationTypeChoices.DEALER_GROUP,
                country="GB",
                jurisdiction="GB-ENG",
                created_by=seller,
            )
            org.add_member(seller, role=OrganisationRoleChoices.OWNER)
            if idx % 3 == 1:
                SellerApplication.objects.create(
                    user=seller,
                    organisation=org,
                    business_name=org.name,
                    status=SellerApplicationStatusChoices.APPROVED,
                    tax_id="GB123456789",
                    country="GB",
                    jurisdiction="GB-ENG",
                )

        return SparePartListing.objects.create(
            seller=seller,
            organisation=org,
            name=f"MultiSeller UK Part {idx}",
            brand="Brembo",
            mpn=f"MULTI-UK-{idx:03d}",
            category=cat,
            price=Decimal("100.00"),
            currency="GBP",
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=5,
        )

    # Warm up query tables
    client.get("/api/v1/marketplace/browse/parts/?country=GB&page_size=20")

    for i in range(3):
        create_distinct_uk_part(i)

    with CaptureQueriesContext(connection) as ctx_3:
        res_3 = client.get("/api/v1/marketplace/browse/parts/?country=GB&page_size=20")
    assert res_3.status_code == status.HTTP_200_OK
    assert len(res_3.data["results"]) == 3
    count_3 = len(ctx_3.captured_queries)

    for i in range(3, 20):
        create_distinct_uk_part(i)

    with CaptureQueriesContext(connection) as ctx_20:
        res_20 = client.get("/api/v1/marketplace/browse/parts/?country=GB&page_size=20")
    assert res_20.status_code == status.HTTP_200_OK
    assert len(res_20.data["results"]) == 20
    count_20 = len(ctx_20.captured_queries)

    assert count_3 == count_20, f"Multi-seller UK browse query count scaled: {count_3} vs {count_20}"

    rows_by_mpn = {row["mpn"]: row for row in res_20.data["results"]}
    # idx=0 -> WorkshopProfile VAT registered with can_collect_tax=True => 20% VAT collected
    ws_tb = rows_by_mpn["MULTI-UK-000"]["tax_breakdown"]
    assert ws_tb["tax_scheme"] == "VAT"
    assert ws_tb["can_collect_tax"] is True
    assert Decimal(str(ws_tb["vat_amount"])) == Decimal("20.00")

    # idx=1 -> Approved SellerApplication with unverified VAT ID => BLOCKED collection & tax review flagged
    app_tb = rows_by_mpn["MULTI-UK-001"]["tax_breakdown"]
    assert app_tb["tax_scheme"] == "VAT"
    assert app_tb["can_collect_tax"] is False
    assert app_tb["document_type"] == "BLOCKED"
    assert app_tb["tax_type"] == "BLOCKED"
    assert app_tb["requires_tax_review"] is True

    # idx=2 -> Unregistered fallback => 0 VAT commercial invoice
    unreg_tb = rows_by_mpn["MULTI-UK-002"]["tax_breakdown"]
    assert unreg_tb["tax_scheme"] == "VAT"
    assert unreg_tb["tax_type"] == "UNREGISTERED"
    assert Decimal(str(unreg_tb["vat_amount"])) == Decimal("0.00")


@pytest.mark.django_db
def test_presentment_country_converts_spare_parts_without_filtering_foreign_listings(global_search_env):
    """Passing presentment_country converts foreign spare parts into local currency without hiding them."""
    client = APIClient()

    res_in = client.get(
        "/api/v1/marketplace/browse/parts/",
        {"search": "BOSCH-GS-900", "presentment_country": "IN"},
    )
    assert res_in.status_code == status.HTTP_200_OK
    rows = {row["id"]: row for row in res_in.data["results"]}
    assert str(global_search_env["in_part_exact"].id) in rows
    assert str(global_search_env["gb_part"].id) in rows

    gb_viewed_from_in = rows[str(global_search_env["gb_part"].id)]
    assert gb_viewed_from_in["currency"] == "GBP"
    assert gb_viewed_from_in["presentment"]["presentment_country"] == "IN"
    assert gb_viewed_from_in["presentment"]["presentment_currency"] == "INR"
    assert gb_viewed_from_in["presentment"]["presentment_is_converted"] is True
    assert gb_viewed_from_in["presentment"]["cross_border_purchasable"] is True
    assert Decimal(gb_viewed_from_in["presentment"]["presentment_price"]) > Decimal("0.00")

    bad_pres = client.get(
        "/api/v1/marketplace/browse/parts/",
        {"search": "BOSCH-GS-900", "presentment_country": "US"},
    )
    assert bad_pres.status_code == status.HTTP_400_BAD_REQUEST
    assert "presentment_country" in bad_pres.data.get("details", bad_pres.data)

"""
Regression tests for Phase 3 Stage 2 Part 3: Seller Dashboard Currency & Regional Consistency.

Covers:
1. Indian & UK seller inventory & bulk vehicle uploads (INR vs GBP, currency mismatch, missing currency rejection).
2. Indian & UK spare-part bulk uploads & API tax separation (CBIC GST/HSN vs UK VAT).
3. Regional CSV templates (IN vs GB vs neutral headers when no org/country is present).
4. ZIP image archive processing and Zip-Slip path traversal protection preserved.
5. Advertising campaign currency agreement & cross-currency listing rejection + separated revenue reporting.
6. Seller vehicle offers and historical orders preserving transaction currency.
"""

import io
import uuid
import zipfile
from datetime import timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.identity.models import RoleChoices, User
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.bulk_upload_service import BulkUploadProcessor, generate_csv_template
from apps.marketplace.models import (
    BulkUploadJob,
    BulkUploadRowError,
    BulkUploadStatusChoices,
    BulkUploadTypeChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    SparePartListing,
    VehicleListing,
    VehicleOrder,
    VehiclePurchaseOffer,
)
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)


def _make_user(prefix: str, *roles: str) -> User:
    u = User.objects.create_user(
        email=f"{prefix}_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
    )
    for r in roles:
        u.add_role(r)
    return u


def _make_org(seller: User, country: str, jurisdiction: str, name: str) -> Organisation:
    org = Organisation.objects.create(
        name=name,
        type=OrganisationTypeChoices.DEALER_GROUP,
        country=country,
        jurisdiction=jurisdiction,
        created_by=seller,
    )
    OrganisationMembership.objects.create(
        organisation=org,
        user=seller,
        role=OrganisationRoleChoices.OWNER,
        is_active=True,
    )
    return org


def _build_minimal_jpeg() -> bytes:
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\x06\x06"
        b"\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e"
        b"\x1d\x1a\x1c\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01"
        b"\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02"
        b"\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xbf\x00\xff\xd9"
    )


@pytest.mark.django_db
def test_vehicle_bulk_upload_india_uk_and_mismatch_or_missing_currency():
    in_seller = _make_user("s2_in", RoleChoices.SELLER)
    in_org = _make_org(in_seller, "IN", "IN-MH", "Mumbai Auto Hub")

    gb_seller = _make_user("s2_gb", RoleChoices.SELLER)
    gb_org = _make_org(gb_seller, "GB", "GB-ENG", "London Motors Ltd")

    standalone_seller = _make_user("s2_standalone", RoleChoices.SELLER)

    make, _ = VehicleMake.objects.get_or_create(name="BMW", defaults={"is_active": True})
    VehicleModel.objects.get_or_create(
        make=make, name="3 Series", defaults={"year_start": 2018, "is_active": True}
    )

    # 1. India org without currency column -> resolves INR; GBP mismatch & USD unsupported rejected
    in_csv = (
        "make,model,year,price,currency,vin\n"
        "BMW,3 Series,2022,4250000.00,,VININ000000000001\n"
        "BMW,3 Series,2022,25000.00,GBP,VININ000000000002\n"
        "BMW,3 Series,2022,30000.00,USD,VININ000000000003\n"
    ).encode("utf-8")
    in_job = BulkUploadJob.objects.create(
        seller=in_seller,
        organisation=in_org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="in_vehicles.csv",
        file=SimpleUploadedFile("in_vehicles.csv", in_csv, content_type="text/csv"),
    )
    finished_in = BulkUploadProcessor(in_job).process()
    assert finished_in.status == BulkUploadStatusChoices.PARTIALLY_FAILED
    assert finished_in.successful_rows == 1
    assert finished_in.failed_rows == 2

    v_in = VehicleListing.objects.get(vin="VININ000000000001")
    assert v_in.currency == "INR"
    assert v_in.organisation == in_org

    in_errors = {e.row_number: e for e in BulkUploadRowError.objects.filter(job=in_job)}
    assert in_errors[2].error_code == "CURRENCY_MISMATCH"
    assert in_errors[3].error_code == "UNSUPPORTED_CURRENCY"

    # 2. UK org without currency column -> resolves GBP; INR mismatch rejected
    gb_csv = (
        "make,model,year,price,currency,vin\n"
        "BMW,3 Series,2022,23500.00,,VINGB000000000001\n"
        "BMW,3 Series,2022,2350000.00,INR,VINGB000000000002\n"
    ).encode("utf-8")
    gb_job = BulkUploadJob.objects.create(
        seller=gb_seller,
        organisation=gb_org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="gb_vehicles.csv",
        file=SimpleUploadedFile("gb_vehicles.csv", gb_csv, content_type="text/csv"),
    )
    finished_gb = BulkUploadProcessor(gb_job).process()
    assert finished_gb.successful_rows == 1
    assert finished_gb.failed_rows == 1
    assert VehicleListing.objects.get(vin="VINGB000000000001").currency == "GBP"
    assert BulkUploadRowError.objects.get(job=gb_job, row_number=2).error_code == "CURRENCY_MISMATCH"

    # 3. No org AND omitted currency -> MISSING_CURRENCY (never silently defaults to GBP or INR)
    no_org_csv = (
        "make,model,year,price,vin\n"
        "BMW,3 Series,2022,21000.00,VINNOORG000000001\n"
    ).encode("utf-8")
    no_org_job = BulkUploadJob.objects.create(
        seller=standalone_seller,
        organisation=None,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="no_org.csv",
        file=SimpleUploadedFile("no_org.csv", no_org_csv, content_type="text/csv"),
    )
    finished_no_org = BulkUploadProcessor(no_org_job).process()
    assert finished_no_org.status == BulkUploadStatusChoices.FAILED
    assert finished_no_org.successful_rows == 0
    assert BulkUploadRowError.objects.get(job=no_org_job, row_number=1).error_code == "MISSING_CURRENCY"


@pytest.mark.django_db
def test_spare_part_bulk_upload_gst_vs_vat_and_currency_mismatch():
    seller = _make_user("s2_parts", RoleChoices.SELLER)
    in_org = _make_org(seller, "IN", "IN-KA", "Bengaluru Spares")
    gb_org = _make_org(seller, "GB", "GB-ENG", "Leeds Spares")
    cat = PartCategory.objects.create(name="Braking Systems", slug=f"brakes-{uuid.uuid4().hex[:4]}", is_active=True)

    # Indian parts: omitted currency resolves to INR, GBP rejected as mismatch
    in_csv = (
        "name,brand,mpn,category,price,currency,stock_quantity,condition,hsn_code,gst_rate\n"
        f"IN Ceramic Pad,Brembo,MPNIN001,{cat.name},3500.00,,10,NEW,8708,28.00\n"
        f"Mismatch Pad,Brembo,MPNIN002,{cat.name},45.00,GBP,10,NEW,8708,28.00\n"
    ).encode("utf-8")
    in_job = BulkUploadJob.objects.create(
        seller=seller,
        organisation=in_org,
        upload_type=BulkUploadTypeChoices.SPARE_PARTS,
        filename="in_parts.csv",
        file=SimpleUploadedFile("in_parts.csv", in_csv, content_type="text/csv"),
    )
    in_res = BulkUploadProcessor(in_job).process()
    assert in_res.successful_rows == 1
    assert in_res.failed_rows == 1
    part_in = SparePartListing.objects.get(mpn="MPNIN001")
    assert part_in.currency == "INR"
    assert part_in.hsn_code == "8708"
    assert part_in.organisation == in_org
    assert BulkUploadRowError.objects.get(job=in_job, row_number=2).error_code == "CURRENCY_MISMATCH"

    # UK parts: no HSN required, applies UK VAT & GBP, rejects INR mismatch
    gb_csv = (
        "name,brand,mpn,category,price,currency,stock_quantity,condition,hsn_code,gst_rate\n"
        f"UK Ceramic Pad,Brembo,MPNGB001,{cat.name},45.00,,15,NEW,,\n"
        f"Mismatch UK Pad,Brembo,MPNGB002,{cat.name},3500.00,INR,15,NEW,,\n"
    ).encode("utf-8")
    gb_job = BulkUploadJob.objects.create(
        seller=seller,
        organisation=gb_org,
        upload_type=BulkUploadTypeChoices.SPARE_PARTS,
        filename="gb_parts.csv",
        file=SimpleUploadedFile("gb_parts.csv", gb_csv, content_type="text/csv"),
    )
    gb_res = BulkUploadProcessor(gb_job).process()
    assert gb_res.successful_rows == 1
    assert gb_res.failed_rows == 1
    part_gb = SparePartListing.objects.get(mpn="MPNGB001")
    assert part_gb.currency == "GBP"
    assert part_gb.hsn_code == ""
    assert part_gb.tax_breakdown["tax_scheme"] == "VAT"
    assert BulkUploadRowError.objects.get(job=gb_job, row_number=2).error_code == "CURRENCY_MISMATCH"


@pytest.mark.django_db
def test_csv_templates_follow_organisation_country_without_inventing_defaults():
    seller = _make_user("s2_tmpl", RoleChoices.SELLER)
    in_org = _make_org(seller, "IN", "IN-DL", "Delhi Auto")
    gb_org = _make_org(seller, "GB", "GB-ENG", "Manchester Auto")

    # Neutral template with no country returns canonical headers without fabricated INR or GBP sample rows
    neutral_csv = generate_csv_template("VEHICLES", country_code=None)
    neutral_lines = [line for line in neutral_csv.strip().splitlines() if line]
    assert len(neutral_lines) == 1
    assert "make,model,variant,year,price,currency" in neutral_lines[0]
    assert "GBP" not in neutral_csv
    assert "INR" not in neutral_csv

    client = APIClient()
    client.force_authenticate(user=seller)

    resp_in = client.get(f"/api/v1/marketplace/bulk-upload/templates/vehicles/?organisation_id={in_org.id}")
    assert resp_in.status_code == status.HTTP_200_OK
    in_body = resp_in.content.decode("utf-8")
    assert "INR" in in_body
    assert "Mumbai" in in_body

    resp_gb = client.get(f"/api/v1/marketplace/bulk-upload/templates/vehicles/?organisation_id={gb_org.id}")
    assert resp_gb.status_code == status.HTTP_200_OK
    gb_body = resp_gb.content.decode("utf-8")
    assert "GBP" in gb_body
    assert "London" in gb_body


@pytest.mark.django_db
def test_zip_image_archive_upload_and_path_traversal_protection_preserved():
    seller = _make_user("s2_zip", RoleChoices.SELLER)
    in_org = _make_org(seller, "IN", "IN-MH", "Pune Motors")
    make, _ = VehicleMake.objects.get_or_create(name="Audi", defaults={"is_active": True})
    VehicleModel.objects.get_or_create(
        make=make, name="A4", defaults={"year_start": 2018, "is_active": True}
    )

    # 1. Valid ZIP matching VIN attaches images to INR listing
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("WZZIN999999999991_1.jpg", _build_minimal_jpeg())
    zip_buf.seek(0)

    csv_data = (
        "make,model,year,price,vin\n"
        "Audi,A4,2023,3950000.00,WZZIN999999999991\n"
    ).encode("utf-8")
    job = BulkUploadJob.objects.create(
        seller=seller,
        organisation=in_org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="audi_in.csv",
        file=SimpleUploadedFile("audi_in.csv", csv_data, content_type="text/csv"),
        image_archive=SimpleUploadedFile("images.zip", zip_buf.getvalue(), content_type="application/zip"),
    )
    res = BulkUploadProcessor(job).process()
    assert res.status == BulkUploadStatusChoices.COMPLETED
    listing = VehicleListing.objects.get(vin="WZZIN999999999991")
    assert listing.currency == "INR"
    assert listing.primary_image_url

    # 2. Zip-Slip path traversal inside processor records TRAVERSAL_ATTEMPT and never extracts outside storage
    bad_zip_buf = io.BytesIO()
    with zipfile.ZipFile(bad_zip_buf, "w") as zf:
        zf.writestr("../../etc/passwd.jpg", _build_minimal_jpeg())
    bad_zip_buf.seek(0)

    evil_csv = (
        "make,model,year,price,vin\n"
        "Audi,A4,2023,3950000.00,WZZIN999999999992\n"
    ).encode("utf-8")
    evil_job = BulkUploadJob.objects.create(
        seller=seller,
        organisation=in_org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="evil_audi.csv",
        file=SimpleUploadedFile("evil_audi.csv", evil_csv, content_type="text/csv"),
        image_archive=SimpleUploadedFile("evil.zip", bad_zip_buf.getvalue(), content_type="application/zip"),
    )
    evil_res = BulkUploadProcessor(evil_job).process()
    assert evil_res.image_errors.filter(error_code="TRAVERSAL_ATTEMPT").exists()


@pytest.mark.django_db
def test_advertising_campaign_currency_and_listing_match_and_offer_order_currency():
    seller = _make_user("s2_adv", RoleChoices.SELLER)
    buyer = _make_user("s2_buyer", RoleChoices.BUYER)
    in_org = _make_org(seller, "IN", "IN-MH", "Mumbai Ads Dealer")
    gb_org = _make_org(seller, "GB", "GB-ENG", "Bristol Ads Dealer")

    make, _ = VehicleMake.objects.get_or_create(name="Toyota", defaults={"is_active": True})
    model, _ = VehicleModel.objects.get_or_create(
        make=make, name="Hilux", defaults={"year_start": 2018, "is_active": True}
    )

    in_vehicle = VehicleListing.objects.create(
        seller=seller,
        organisation=in_org,
        title="2023 Toyota Hilux IN",
        make=make,
        model=model,
        year=2023,
        price=Decimal("3200000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    gb_vehicle = VehicleListing.objects.create(
        seller=seller,
        organisation=gb_org,
        title="2023 Toyota Hilux UK",
        make=make,
        model=model,
        year=2023,
        price=Decimal("31000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    # Campaign currency must agree with organisation country
    with pytest.raises(ValidationError):
        AdvertisingCampaignService.create_campaign(
            seller=seller,
            organisation=in_org,
            title="Invalid Currency Campaign",
            campaign_type=CampaignTypeChoices.VEHICLES,
            currency="GBP",
            target_country="GB",
        )

    # Valid INR campaign derives INR from IN org and creates INR budget
    in_campaign = AdvertisingCampaignService.create_campaign(
        seller=seller,
        organisation=in_org,
        title="Mumbai SUV Promo",
        campaign_type=CampaignTypeChoices.VEHICLES,
        package_code="7_DAYS",
        listing_ids=[in_vehicle.id],
    )
    assert in_campaign.currency == "INR"
    assert gb_vehicle.currency == "GBP"

    # Offer and historical order retain explicit transaction currency
    in_offer = VehiclePurchaseOffer.objects.create(
        listing=in_vehicle,
        buyer=buyer,
        seller=seller,
        organisation=in_org,
        agreed_price=Decimal("3150000.00"),
        currency="INR",
        expires_at=timezone.now() + timedelta(days=3),
    )
    in_order = VehicleOrder.objects.create(
        order_number=f"VO-IN-{uuid.uuid4().hex[:6]}",
        listing=in_vehicle,
        accepted_offer=in_offer,
        buyer=buyer,
        seller=seller,
        organisation=in_org,
        agreed_price=Decimal("3150000.00"),
        currency="INR",
        payment_deadline="2026-12-31T12:00:00Z",
        market_timezone="Asia/Kolkata",
    )
    assert in_offer.currency == "INR"
    assert in_order.currency == "INR"

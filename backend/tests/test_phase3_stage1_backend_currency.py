"""
Regression tests for Phase 3 Stage 1: Backend Country and Currency Consistency.

Covers:
1. OrganisationMembershipSummarySerializer & UserProfileSerializer regional fields.
2. WorkshopProfile country/currency consistency with Organisation (IN->IN/INR, GB->GB/GBP) & legacy safety.
3. BulkUploadService vehicle import currency derivation when currency column omitted & regional CSV templates.
4. SparePartListingSellerSerializer & SparePartListing.tax_breakdown (UK VAT vs Indian HSN/GST vs missing org).
5. API consistency across AdminSellerDetailView, AdminWorkshopDetailView, AdminAdvertisingOverviewView,
   VehicleListingPublicSerializer, SparePartListingPublicSerializer, and WorkshopBookingDetailSerializer.
"""

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.garage.models import GarageVehicle
from apps.identity.models import RoleChoices, User
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.bulk_upload_service import BulkUploadProcessor, generate_csv_template
from apps.marketplace.models import (
    AdvertisingCampaign,
    BulkUploadDuplicatePolicy,
    BulkUploadJob,
    BulkUploadTypeChoices,
    CampaignPaymentStatusChoices,
    CampaignStatusChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    SparePartListing,
    VehicleListing,
)
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import (
    QuotationStatusChoices,
    WorkOrder,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
    WorkshopService,
)
from platform_core.regional import resolve_organisation_currency
from tests.quotation_states import advance_quotation


def _make_user(prefix: str, *roles: str, is_staff: bool = False, is_superuser: bool = False) -> User:
    u = User.objects.create_user(
        email=f"{prefix}_{uuid.uuid4().hex[:6]}@driverxtra.com",
        password="Password123!",
        is_email_verified=True,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    for role in roles:
        u.add_role(role)
    return u


@pytest.mark.django_db
def test_organisation_currency_resolution_and_user_profile_membership_fields():
    seller = _make_user("p3_org_seller", RoleChoices.SELLER)
    in_org = Organisation.objects.create(
        name="Hyderabad Auto Hub",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-TG",
        created_by=seller,
    )
    in_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

    gb_org = Organisation.objects.create(
        name="London Motors Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller,
    )
    gb_org.add_member(seller, role=OrganisationRoleChoices.ADMIN)

    assert resolve_organisation_currency(in_org) == "INR"
    assert resolve_organisation_currency(gb_org) == "GBP"
    assert resolve_organisation_currency(in_org, explicit_currency="eur") == "EUR"
    assert resolve_organisation_currency(None, fallback_currency="GBP") == "GBP"

    client = APIClient()
    client.force_authenticate(user=seller)
    res = client.get("/api/v1/users/me/")
    assert res.status_code == status.HTTP_200_OK
    orgs_by_id = {o["organisation_id"]: o for o in res.data["organisations"]}
    assert orgs_by_id[str(in_org.id)]["country"] == "IN"
    assert orgs_by_id[str(in_org.id)]["jurisdiction"] == "IN-TG"
    assert orgs_by_id[str(in_org.id)]["default_currency"] == "INR"
    assert orgs_by_id[str(in_org.id)]["default_odometer_unit"] == "km"

    assert orgs_by_id[str(gb_org.id)]["country"] == "GB"
    assert orgs_by_id[str(gb_org.id)]["jurisdiction"] == "GB-ENG"
    assert orgs_by_id[str(gb_org.id)]["default_currency"] == "GBP"
    assert orgs_by_id[str(gb_org.id)]["default_odometer_unit"] == "mi"


@pytest.mark.django_db
def test_workshop_profile_country_and_currency_consistency():
    owner = _make_user("p3_ws_owner", RoleChoices.WORKSHOP)
    in_ws_org = Organisation.objects.create(
        name="Pune Service Bay",
        type=OrganisationTypeChoices.WORKSHOP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=owner,
    )
    in_ws_org.add_member(owner, role=OrganisationRoleChoices.OWNER)

    # Creating without explicit country/currency derives IN & INR from IN org (not default 'GB')
    in_profile = WorkshopProfile.objects.create(
        organisation=in_ws_org,
        business_name="Pune Service Bay",
        city="Pune",
    )
    assert in_profile.country == "IN"
    assert in_profile.currency == "INR"

    # Explicit mismatched country raises ValidationError
    with pytest.raises(ValidationError) as exc:
        WorkshopProfile.objects.create(
            organisation=Organisation.objects.create(
                name="Chennai Service Bay",
                type=OrganisationTypeChoices.WORKSHOP,
                country="IN",
                jurisdiction="IN-TN",
                created_by=owner,
            ),
            business_name="Chennai Service Bay",
            country="GB",
        )
    assert "country" in exc.value.message_dict

    # API PATCH rejects conflicting country
    client = APIClient()
    client.force_authenticate(user=owner)
    patch_bad = client.patch("/api/v1/workshops/manage/profile/", {"country": "GB"}, format="json")
    assert patch_bad.status_code == status.HTTP_400_BAD_REQUEST

    # Legacy mismatched record not explicitly touching country remains saveable without silent overwrite
    WorkshopProfile.objects.filter(pk=in_profile.pk).update(country="GB")
    in_profile.refresh_from_db()
    in_profile.city = "Mumbai"
    in_profile.save()
    in_profile.refresh_from_db()
    assert in_profile.country == "GB"
    assert in_profile.city == "Mumbai"


@pytest.mark.django_db
def test_bulk_upload_vehicle_currency_derives_from_org_and_templates_match_market():
    seller = _make_user("p3_bulk_seller", RoleChoices.SELLER)
    make = VehicleMake.objects.create(name="Toyota")
    VehicleModel.objects.create(make=make, name="Corolla", year_start=2020)

    in_org = Organisation.objects.create(
        name="Bengaluru Motors",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-KA",
        created_by=seller,
    )
    in_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

    gb_org = Organisation.objects.create(
        name="Leeds Motors",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller,
    )
    gb_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

    in_csv = (
        "make,model,year,price,vin,registration_number\n"
        "Toyota,Corolla,2022,1850000.00,JTD11111111111111,KA01AB1234\n"
    ).encode("utf-8")
    in_job = BulkUploadJob.objects.create(
        seller=seller,
        organisation=in_org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="in_vehicles.csv",
        file=SimpleUploadedFile("in_vehicles.csv", in_csv, content_type="text/csv"),
        file_size_bytes=len(in_csv),
        duplicate_policy=BulkUploadDuplicatePolicy.SKIP,
    )
    BulkUploadProcessor(in_job).process()
    in_veh = VehicleListing.objects.get(registration_number="KA01AB1234")
    assert in_veh.currency == "INR"

    gb_csv = (
        "make,model,year,price,vin,registration_number\n"
        "Toyota,Corolla,2022,16500.00,JTD22222222222222,YK22ABC\n"
    ).encode("utf-8")
    gb_job = BulkUploadJob.objects.create(
        seller=seller,
        organisation=gb_org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="gb_vehicles.csv",
        file=SimpleUploadedFile("gb_vehicles.csv", gb_csv, content_type="text/csv"),
        file_size_bytes=len(gb_csv),
        duplicate_policy=BulkUploadDuplicatePolicy.SKIP,
    )
    BulkUploadProcessor(gb_job).process()
    gb_veh = VehicleListing.objects.get(registration_number="YK22ABC")
    assert gb_veh.currency == "GBP"

    # CSV templates reflect requested market
    client = APIClient()
    client.force_authenticate(user=seller)
    tpl_in = client.get(f"/api/v1/marketplace/bulk-upload/templates/vehicles/?organisation_id={in_org.id}")
    assert tpl_in.status_code == status.HTTP_200_OK
    assert ",INR," in tpl_in.content.decode("utf-8")

    tpl_gb = client.get(f"/api/v1/marketplace/bulk-upload/templates/vehicles/?organisation_id={gb_org.id}")
    assert tpl_gb.status_code == status.HTTP_200_OK
    assert ",GBP," in tpl_gb.content.decode("utf-8")

    in_parts_tpl = generate_csv_template("spare_parts", country_code="IN")
    gb_parts_tpl = generate_csv_template("spare_parts", country_code="GB")
    assert ",INR," in in_parts_tpl and ",8708,28.00," in in_parts_tpl
    assert ",GBP," in gb_parts_tpl and ",20.00," in gb_parts_tpl


@pytest.mark.django_db
def test_spare_part_tax_validation_separates_uk_vat_and_indian_gst():
    seller = _make_user("p3_part_seller", RoleChoices.SELLER)
    cat = PartCategory.objects.create(name="P3 Braking", slug=f"p3-braking-{uuid.uuid4().hex[:6]}")
    gb_org = Organisation.objects.create(
        name="UK Brakes Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller,
    )
    gb_org.add_member(seller, role=OrganisationRoleChoices.OWNER)
    WorkshopProfile.objects.create(
        organisation=gb_org,
        business_name="UK Brakes Ltd",
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("20.00"),
    )

    in_org = Organisation.objects.create(
        name="Delhi Spares Pvt Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-DL",
        created_by=seller,
    )
    in_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

    client = APIClient()
    client.force_authenticate(user=seller)

    # VAT-registered UK seller creates GBP spare part without Indian HSN -> gets UK VAT (20%, no HSN, no CGST/SGST)
    uk_res = client.post(
        "/api/v1/marketplace/parts/",
        {
            "organisation": str(gb_org.id),
            "name": "UK Front Disc Pair",
            "brand": "Brembo",
            "mpn": f"UK-{uuid.uuid4().hex[:6]}",
            "category": str(cat.id),
            "price": "100.00",
            "stock_quantity": 4,
            "condition": "NEW",
        },
        format="json",
    )
    assert uk_res.status_code == status.HTTP_201_CREATED, uk_res.json()
    uk_data = uk_res.json()
    assert uk_data["currency"] == "GBP"
    assert uk_data["hsn_code"] == ""
    assert Decimal(str(uk_data["gst_rate"])) == Decimal("20.00")
    assert uk_data["tax_breakdown"]["tax_scheme"] == "VAT"
    assert uk_data["tax_breakdown"]["tax_type"] == "UK_VAT"
    assert Decimal(str(uk_data["tax_breakdown"]["cgst_amount"])) == Decimal("0.00")
    assert Decimal(str(uk_data["tax_breakdown"]["vat_amount"])) == Decimal("20.00")
    assert Decimal(str(uk_data["total_price"])) == Decimal("120.00")

    # Indian seller creates spare part without currency/hsn -> derives INR + HSN 8708 + CBIC 28% GST
    in_res = client.post(
        "/api/v1/marketplace/parts/",
        {
            "organisation": str(in_org.id),
            "name": "India Brake Pad Set",
            "brand": "Bosch",
            "mpn": f"IN-{uuid.uuid4().hex[:6]}",
            "category": str(cat.id),
            "price": "1000.00",
            "stock_quantity": 5,
            "condition": "NEW",
        },
        format="json",
    )
    assert in_res.status_code == status.HTTP_201_CREATED, in_res.json()
    in_data = in_res.json()
    assert in_data["currency"] == "INR"
    assert in_data["hsn_code"] == "8708"
    assert Decimal(str(in_data["gst_rate"])) == Decimal("28.00")
    assert in_data["tax_breakdown"]["tax_type"] == "INTRA_STATE"
    assert Decimal(str(in_data["tax_breakdown"]["cgst_amount"])) == Decimal("140.00")
    assert Decimal(str(in_data["tax_breakdown"]["sgst_amount"])) == Decimal("140.00")

    # Missing organisation context with invalid CBIC GST rate still fails closed
    zero_org_seller = _make_user("p3_zero_org_seller", RoleChoices.SELLER)
    zero_client = APIClient()
    zero_client.force_authenticate(user=zero_org_seller)
    bad_in = zero_client.post(
        "/api/v1/marketplace/parts/",
        {
            "name": "Bad Tax Part",
            "brand": "Generic",
            "mpn": f"BAD-{uuid.uuid4().hex[:6]}",
            "category": str(cat.id),
            "price": "500.00",
            "stock_quantity": 2,
            "condition": "NEW",
            "hsn_code": "8708",
            "gst_rate": "9.00",
        },
        format="json",
    )
    assert bad_in.status_code == status.HTTP_400_BAD_REQUEST
    bad_body = bad_in.json()
    assert "gst_rate" in bad_body.get("details", bad_body)


@pytest.mark.django_db
def test_api_consistency_admin_details_advertising_overview_and_public_serializers():
    admin_user = _make_user("p3_admin", RoleChoices.ADMIN, is_staff=True, is_superuser=True)
    seller = _make_user("p3_api_seller", RoleChoices.SELLER)
    buyer = _make_user("p3_api_buyer", RoleChoices.BUYER)
    ws_owner = _make_user("p3_api_ws", RoleChoices.WORKSHOP)

    in_org = Organisation.objects.create(
        name="Mumbai Dealer Corp",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=seller,
    )
    in_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

    make = VehicleMake.objects.create(name="Hyundai")
    model = VehicleModel.objects.create(make=make, name="Creta", year_start=2020)
    veh = VehicleListing.objects.create(
        seller=seller,
        organisation=in_org,
        title="2023 Hyundai Creta",
        make=make,
        model=model,
        year=2023,
        price=Decimal("1600000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    cat = PartCategory.objects.create(name="P3 Filters", slug=f"p3-filters-{uuid.uuid4().hex[:6]}")
    part = SparePartListing.objects.create(
        seller=seller,
        organisation=in_org,
        name="Creta Oil Filter",
        brand="Hyundai",
        mpn=f"HY-{uuid.uuid4().hex[:6]}",
        category=cat,
        price=Decimal("450.00"),
        currency="INR",
        hsn_code="8421",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=10,
    )

    # Public vehicle & part browse expose country (and odometer_unit for vehicles)
    anon = APIClient()
    pub_v = anon.get(f"/api/v1/marketplace/browse/vehicles/{veh.id}/")
    assert pub_v.status_code == status.HTTP_200_OK
    assert pub_v.json()["country"] == "IN"
    assert pub_v.json()["odometer_unit"] == "km"
    assert pub_v.json()["currency"] == "INR"

    pub_p = anon.get(f"/api/v1/marketplace/browse/parts/{part.id}/")
    assert pub_p.status_code == status.HTTP_200_OK
    assert pub_p.json()["country"] == "IN"
    assert pub_p.json()["currency"] == "INR"

    # AdminSellerDetailView exposes currency on recent_vehicles and recent_parts
    admin_client = APIClient()
    admin_client.force_authenticate(user=admin_user)
    s_det = admin_client.get(f"/api/v1/admin/sellers/{seller.id}/")
    assert s_det.status_code == status.HTTP_200_OK
    assert s_det.json()["recent_vehicles"][0]["currency"] == "INR"
    assert s_det.json()["recent_parts"][0]["currency"] == "INR"

    # AdminAdvertisingOverviewView groups paid revenue separately by currency
    gb_camp = AdvertisingCampaignService.create_campaign(
        seller=seller,
        title="UK Paid Campaign",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="GBP",
        target_country="GB",
        package_code="7_DAYS",
        start_date=timezone.localdate(),
    )
    in_camp = AdvertisingCampaignService.create_campaign(
        seller=seller,
        title="India Paid Campaign",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="INR",
        target_country="IN",
        package_code="7_DAYS",
        start_date=timezone.localdate(),
    )
    AdvertisingCampaign.objects.filter(id__in=[gb_camp.id, in_camp.id]).update(
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
    )
    ad_over = admin_client.get("/api/v1/marketplace/advertising/admin/overview/")
    assert ad_over.status_code == status.HTTP_200_OK
    ov = ad_over.json()
    assert ov["revenue_by_currency"]["GBP"] == gb_camp.total_budget_minor
    assert ov["revenue_by_currency"]["INR"] == in_camp.total_budget_minor
    assert ov["total_revenue_minor"] == gb_camp.total_budget_minor + in_camp.total_budget_minor

    # AdminWorkshopDetailView & WorkshopBookingDetailSerializer expose country and currency
    ws_org = Organisation.objects.create(
        name="Kochi Garage",
        type=OrganisationTypeChoices.WORKSHOP,
        country="IN",
        jurisdiction="IN-KL",
        created_by=ws_owner,
    )
    ws_org.add_member(ws_owner, role=OrganisationRoleChoices.OWNER)
    wp = WorkshopProfile.objects.create(organisation=ws_org, business_name="Kochi Garage", city="Kochi")
    WorkshopService.objects.create(workshop=wp, name="Full Inspection", base_price=Decimal("1500.00"), currency="INR")
    g_veh = GarageVehicle.objects.create(user=buyer, make="Hyundai", model="Creta", year=2022, registration_plate="KL07AA1111")
    booking = WorkshopBooking.objects.create(workshop=wp, buyer=buyer, vehicle=g_veh, preferred_date=date.today() + timedelta(days=1))
    quote = WorkshopQuotation.objects.create(
        booking=booking, status=QuotationStatusChoices.DRAFT, total_amount=Decimal("2500.00"), currency="INR", requires_deposit=False
    )
    advance_quotation(quote, QuotationStatusChoices.ACCEPTED)
    WorkOrder.objects.create(booking=booking, quotation=quote, workshop=wp, buyer=buyer, vehicle=g_veh)

    w_det = admin_client.get(f"/api/v1/admin/workshops/{wp.id}/")
    assert w_det.status_code == status.HTTP_200_OK
    wd = w_det.json()
    assert wd["workshop"]["country"] == "IN"
    assert wd["workshop"]["currency"] == "INR"
    assert wd["services"][0]["currency"] == "INR"
    assert wd["recent_work_orders"][0]["currency"] == "INR"
    assert wd["recent_work_orders"][0]["total_amount"] == "2500.00"

    buyer_client = APIClient()
    buyer_client.force_authenticate(user=buyer)
    bk_det = buyer_client.get(f"/api/v1/workshops/bookings/my/{booking.id}/")
    assert bk_det.status_code == status.HTTP_200_OK
    assert bk_det.json()["workshop_country"] == "IN"
    assert bk_det.json()["currency"] == "INR"

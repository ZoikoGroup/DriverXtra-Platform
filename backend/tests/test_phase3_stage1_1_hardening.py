"""
Regression tests for Phase 3 Stage 1.1: Backend Currency and VAT Hardening.

Covers:
1. UK VAT consistency: standard (20%), reduced (5%), zero-rated (0%), and unregistered supplier
   (COMMERCIAL_INVOICE / 0% VAT) parity between SparePartListing.tax_breakdown, serializer/bulk upload,
   and checkout (/api/v1/marketplace/orders/calculate/), while Indian GST calculations remain unchanged.
2. Organisation country & currency enforcement on VehicleListingSellerSerializer and
   SparePartListingSellerSerializer: server-side active org resolution, multi-org rejection when
   ambiguous, RBAC preservation, and IN/INR vs GB/GBP mismatch rejection on create and PATCH.
3. Workshop & Organisation country consistency: unsaved post-init mutation rejection on WorkshopProfile,
   Organisation.country change rejection when dependent WorkshopProfile or currency-scoped listings exist,
   API 400 handling in OrganisationSerializer, and legacy profile preservation on unrelated updates.
"""

import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.identity.models import RoleChoices, User
from apps.marketplace.bulk_upload_service import BulkUploadProcessor
from apps.marketplace.models import (
    BulkUploadDuplicatePolicy,
    BulkUploadJob,
    BulkUploadTypeChoices,
    ListingStatusChoices,
    SparePartListing,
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
    )
    for role in roles:
        u.add_role(role)
    return u


@pytest.mark.django_db
class TestPhase3Stage11UKVATConsistency:
    """Verifies UK statutory VAT classifications & supplier registration parity with checkout."""

    def test_uk_registered_standard_reduced_and_zero_rated_match_checkout(self):
        seller = _make_user("s11_uk_reg", RoleChoices.SELLER)
        buyer = _make_user("s11_uk_buyer", RoleChoices.BUYER)
        cat = PartCategory.objects.create(name="UK Safety & Parts", slug=f"uk-safety-{uuid.uuid4().hex[:6]}")

        gb_org = Organisation.objects.create(
            name="Manchester Auto Factors",
            type=OrganisationTypeChoices.WORKSHOP,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=seller,
        )
        gb_org.add_member(seller, role=OrganisationRoleChoices.OWNER)
        WorkshopProfile.objects.create(
            organisation=gb_org,
            business_name="Manchester Auto Factors",
            is_tax_registered=True,
            can_collect_tax=True,
            default_tax_rate_percent=Decimal("20.00"),
        )

        client = APIClient()
        client.force_authenticate(user=seller)

        # 1. Standard-rated (20%)
        std_res = client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(gb_org.id),
                "name": "Front Brake Disc Pair",
                "brand": "Brembo",
                "mpn": f"STD-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "100.00",
                "stock_quantity": 5,
            },
            format="json",
        )
        assert std_res.status_code == status.HTTP_201_CREATED, std_res.json()
        std_data = std_res.json()
        assert Decimal(str(std_data["gst_rate"])) == Decimal("20.00")
        assert std_data["tax_breakdown"]["document_type"] == "TAX_INVOICE"
        assert std_data["tax_breakdown"]["statutory_category"] == "STANDARD"
        assert Decimal(str(std_data["tax_breakdown"]["vat_amount"])) == Decimal("20.00")
        assert Decimal(str(std_data["total_price"])) == Decimal("120.00")

        # 2. Reduced-rated (5%) - Child car seat
        red_res = client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(gb_org.id),
                "name": "ISOFIX Child Car Seat",
                "brand": "Britax",
                "mpn": f"RED-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "100.00",
                "stock_quantity": 5,
            },
            format="json",
        )
        assert red_res.status_code == status.HTTP_201_CREATED, red_res.json()
        red_data = red_res.json()
        assert Decimal(str(red_data["gst_rate"])) == Decimal("5.00")
        assert red_data["tax_breakdown"]["document_type"] == "TAX_INVOICE"
        assert red_data["tax_breakdown"]["statutory_category"] == "REDUCED"
        assert Decimal(str(red_data["tax_breakdown"]["vat_amount"])) == Decimal("5.00")
        assert Decimal(str(red_data["total_price"])) == Decimal("105.00")

        # 3. Zero-rated (0%) - Qualifying motorcycle helmet
        zero_res = client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(gb_org.id),
                "name": "Full Face Motorcycle Helmet ECE 22.06",
                "brand": "Shoei",
                "mpn": f"ZRO-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "200.00",
                "stock_quantity": 5,
            },
            format="json",
        )
        assert zero_res.status_code == status.HTTP_201_CREATED, zero_res.json()
        zero_data = zero_res.json()
        assert Decimal(str(zero_data["gst_rate"])) == Decimal("0.00")
        assert zero_data["tax_breakdown"]["document_type"] == "TAX_INVOICE"
        assert zero_data["tax_breakdown"]["statutory_category"] == "ZERO_RATED"
        assert Decimal(str(zero_data["tax_breakdown"]["vat_amount"])) == Decimal("0.00")
        assert Decimal(str(zero_data["total_price"])) == Decimal("200.00")

        # Approve all listings and verify checkout calculation parity (/orders/calculate/)
        SparePartListing.objects.filter(
            id__in=[std_data["id"], red_data["id"], zero_data["id"]]
        ).update(status=ListingStatusChoices.APPROVED)

        buyer_client = APIClient()
        buyer_client.force_authenticate(user=buyer)
        calc_res = buyer_client.post(
            "/api/v1/marketplace/orders/calculate/",
            {
                "items": [
                    {"listing_id": std_data["id"], "quantity": 1},
                    {"listing_id": red_data["id"], "quantity": 1},
                    {"listing_id": zero_data["id"], "quantity": 1},
                ],
                "shipping_country": "United Kingdom",
                "currency": "GBP",
            },
            format="json",
        )
        assert calc_res.status_code == status.HTTP_200_OK, calc_res.json()
        calc = calc_res.json()
        # 20.00 + 5.00 + 0.00 = 25.00 VAT; 100 + 100 + 200 = 400.00 taxable; 425.00 total
        assert Decimal(calc["subtotal_taxable_amount"]) == Decimal("400.00")
        assert Decimal(calc["total_tax_amount"]) == Decimal("25.00")
        assert Decimal(calc["total_amount"]) == Decimal("425.00")

    def test_uk_bulk_upload_derives_reduced_and_zero_vat_classifications(self):
        seller = _make_user("s11_uk_bulk", RoleChoices.SELLER)
        PartCategory.objects.create(name="Safety Gear", slug=f"safety-gear-{uuid.uuid4().hex[:6]}")
        gb_org = Organisation.objects.create(
            name="London Cycle & Auto",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=seller,
        )
        gb_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

        csv_data = (
            "name,brand,mpn,category,price,stock_quantity\n"
            "ISOFIX Child Car Seat,Britax,BULK-SEAT-1,Safety Gear,120.00,4\n"
            "Full Face Motorcycle Helmet,AGV,BULK-HLM-1,Safety Gear,180.00,3\n"
        ).encode("utf-8")
        job = BulkUploadJob.objects.create(
            seller=seller,
            organisation=gb_org,
            upload_type=BulkUploadTypeChoices.SPARE_PARTS,
            filename="uk_classified_parts.csv",
            file=SimpleUploadedFile("uk_classified_parts.csv", csv_data, content_type="text/csv"),
            file_size_bytes=len(csv_data),
            duplicate_policy=BulkUploadDuplicatePolicy.SKIP,
        )
        BulkUploadProcessor(job).process()

        seat = SparePartListing.objects.get(mpn="BULK-SEAT-1")
        helmet = SparePartListing.objects.get(mpn="BULK-HLM-1")
        assert seat.currency == "GBP"
        assert seat.hsn_code == ""
        assert seat.gst_rate == Decimal("5.00")
        assert helmet.currency == "GBP"
        assert helmet.hsn_code == ""
        assert helmet.gst_rate == Decimal("0.00")

    def test_uk_unregistered_supplier_charges_zero_vat_across_listing_and_checkout(self):
        seller = _make_user("s11_uk_unreg", RoleChoices.SELLER)
        buyer = _make_user("s11_uk_unreg_buyer", RoleChoices.BUYER)
        cat = PartCategory.objects.create(name="UK Filters", slug=f"uk-filters-{uuid.uuid4().hex[:6]}")

        gb_unreg_org = Organisation.objects.create(
            name="Small Indie Garage UK",
            type=OrganisationTypeChoices.WORKSHOP,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=seller,
        )
        gb_unreg_org.add_member(seller, role=OrganisationRoleChoices.OWNER)
        WorkshopProfile.objects.create(
            organisation=gb_unreg_org,
            business_name="Small Indie Garage UK",
            is_tax_registered=False,
            can_collect_tax=False,
        )

        client = APIClient()
        client.force_authenticate(user=seller)
        res = client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(gb_unreg_org.id),
                "name": "Standard Oil Filter",
                "brand": "Mann",
                "mpn": f"UNREG-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "40.00",
                "stock_quantity": 5,
            },
            format="json",
        )
        assert res.status_code == status.HTTP_201_CREATED, res.json()
        data = res.json()
        assert Decimal(str(data["gst_rate"])) == Decimal("0.00")
        assert data["tax_breakdown"]["document_type"] == "COMMERCIAL_INVOICE"
        assert data["tax_breakdown"]["statutory_category"] == "UNREGISTERED"
        assert data["tax_breakdown"]["can_collect_tax"] is False
        assert Decimal(str(data["tax_breakdown"]["vat_amount"])) == Decimal("0.00")
        assert Decimal(str(data["total_price"])) == Decimal("40.00")

        SparePartListing.objects.filter(id=data["id"]).update(status=ListingStatusChoices.APPROVED)
        buyer_client = APIClient()
        buyer_client.force_authenticate(user=buyer)
        calc_res = buyer_client.post(
            "/api/v1/marketplace/orders/calculate/",
            {
                "items": [{"listing_id": data["id"], "quantity": 2}],
                "shipping_country": "United Kingdom",
                "currency": "GBP",
            },
            format="json",
        )
        assert calc_res.status_code == status.HTTP_200_OK, calc_res.json()
        calc = calc_res.json()
        assert Decimal(calc["subtotal_taxable_amount"]) == Decimal("80.00")
        assert Decimal(calc["total_tax_amount"]) == Decimal("0.00")
        assert Decimal(calc["total_amount"]) == Decimal("80.00")

    def test_indian_gst_calculations_unchanged(self):
        seller = _make_user("s11_in_seller", RoleChoices.SELLER)
        cat = PartCategory.objects.create(name="India Engine", slug=f"in-eng-{uuid.uuid4().hex[:6]}")
        in_org = Organisation.objects.create(
            name="Hyderabad Spares",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="IN",
            jurisdiction="IN-TG",
            created_by=seller,
        )
        in_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

        client = APIClient()
        client.force_authenticate(user=seller)
        res = client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(in_org.id),
                "name": "Spark Plug Kit",
                "brand": "NGK",
                "mpn": f"IN-NGK-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "1000.00",
                "hsn_code": "8708",
                "gst_rate": "28.00",
                "stock_quantity": 5,
            },
            format="json",
        )
        assert res.status_code == status.HTTP_201_CREATED, res.json()
        data = res.json()
        assert data["currency"] == "INR"
        assert data["tax_breakdown"]["tax_scheme"] == "GST"
        assert data["tax_breakdown"]["tax_type"] == "INTRA_STATE"
        assert Decimal(str(data["tax_breakdown"]["cgst_amount"])) == Decimal("140.00")
        assert Decimal(str(data["tax_breakdown"]["sgst_amount"])) == Decimal("140.00")
        assert Decimal(str(data["total_price"])) == Decimal("1280.00")


@pytest.mark.django_db
class TestPhase3Stage11OrgCurrencyEnforcement:
    """Verifies active org auto-resolution and IN/INR vs GB/GBP validation on create and PATCH."""

    def test_single_org_auto_resolution_and_mismatch_rejection_for_vehicles_and_parts(self):
        in_seller = _make_user("s11_in_auto", RoleChoices.SELLER)
        in_org = Organisation.objects.create(
            name="Pune Motors",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="IN",
            jurisdiction="IN-MH",
            created_by=in_seller,
        )
        in_org.add_member(in_seller, role=OrganisationRoleChoices.OWNER)

        gb_seller = _make_user("s11_gb_auto", RoleChoices.SELLER)
        gb_org = Organisation.objects.create(
            name="Bristol Motors",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=gb_seller,
        )
        gb_org.add_member(gb_seller, role=OrganisationRoleChoices.OWNER)

        make = VehicleMake.objects.create(name="Honda")
        model = VehicleModel.objects.create(make=make, name="Civic", year_start=2020)
        cat = PartCategory.objects.create(name="S11 Parts", slug=f"s11-parts-{uuid.uuid4().hex[:6]}")

        in_client = APIClient()
        in_client.force_authenticate(user=in_seller)
        gb_client = APIClient()
        gb_client.force_authenticate(user=gb_seller)

        # Vehicle omitted org -> resolves single IN org -> INR
        v_in = in_client.post(
            "/api/v1/marketplace/vehicles/",
            {"title": "2023 Honda Civic", "make": str(make.id), "model": str(model.id), "year": 2023, "price": "1900000.00"},
            format="json",
        )
        assert v_in.status_code == status.HTTP_201_CREATED, v_in.json()
        assert v_in.json()["organisation"] == str(in_org.id)
        assert v_in.json()["currency"] == "INR"

        # Part omitted org -> resolves single GB org -> GBP
        p_gb = gb_client.post(
            "/api/v1/marketplace/parts/",
            {
                "name": "Civic Alternator",
                "brand": "Denso",
                "mpn": f"GB-ALT-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "250.00",
                "stock_quantity": 3,
            },
            format="json",
        )
        assert p_gb.status_code == status.HTTP_201_CREATED, p_gb.json()
        assert p_gb.json()["organisation"] == str(gb_org.id)
        assert p_gb.json()["currency"] == "GBP"

        # Mismatched currency on create rejected in both directions (IN+GBP, GB+INR)
        bad_v_in = in_client.post(
            "/api/v1/marketplace/vehicles/",
            {
                "organisation": str(in_org.id),
                "title": "Bad GBP on IN Vehicle",
                "make": str(make.id),
                "model": str(model.id),
                "year": 2023,
                "price": "15000.00",
                "currency": "GBP",
            },
            format="json",
        )
        assert bad_v_in.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in bad_v_in.json().get("details", bad_v_in.json())

        bad_p_gb = gb_client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(gb_org.id),
                "name": "Bad INR on GB Part",
                "brand": "Denso",
                "mpn": f"BAD-GB-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "5000.00",
                "currency": "INR",
                "stock_quantity": 2,
            },
            format="json",
        )
        assert bad_p_gb.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in bad_p_gb.json().get("details", bad_p_gb.json())

        # Partial update (PATCH) validates against existing instance organisation and currency
        patch_v_bad = in_client.patch(
            f"/api/v1/marketplace/vehicles/{v_in.json()['id']}/",
            {"currency": "GBP"},
            format="json",
        )
        assert patch_v_bad.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in patch_v_bad.json().get("details", patch_v_bad.json())

        patch_p_bad = gb_client.patch(
            f"/api/v1/marketplace/parts/{p_gb.json()['id']}/",
            {"currency": "INR"},
            format="json",
        )
        assert patch_p_bad.status_code == status.HTTP_400_BAD_REQUEST
        assert "currency" in patch_p_bad.json().get("details", patch_p_bad.json())

        # Unrelated PATCH preserves existing listing
        patch_v_ok = in_client.patch(
            f"/api/v1/marketplace/vehicles/{v_in.json()['id']}/",
            {"price": "1850000.00"},
            format="json",
        )
        assert patch_v_ok.status_code == status.HTTP_200_OK
        assert patch_v_ok.json()["currency"] == "INR"

    def test_multi_org_omitted_organisation_rejected_and_cross_org_patch_rejected(self):
        seller = _make_user("s11_multi", RoleChoices.SELLER)
        in_org = Organisation.objects.create(
            name="Jaipur Motors", type=OrganisationTypeChoices.DEALER_GROUP, country="IN", jurisdiction="IN-RJ", created_by=seller
        )
        in_org.add_member(seller, role=OrganisationRoleChoices.OWNER)
        gb_org = Organisation.objects.create(
            name="Leeds Auto", type=OrganisationTypeChoices.DEALER_GROUP, country="GB", jurisdiction="GB-ENG", created_by=seller
        )
        gb_org.add_member(seller, role=OrganisationRoleChoices.OWNER)

        cat = PartCategory.objects.create(name="S11 Multi", slug=f"s11-multi-{uuid.uuid4().hex[:6]}")
        client = APIClient()
        client.force_authenticate(user=seller)

        ambiguous = client.post(
            "/api/v1/marketplace/parts/",
            {"name": "Multi Org Part", "brand": "Bosch", "mpn": "MO-1", "category": str(cat.id), "price": "500.00"},
            format="json",
        )
        assert ambiguous.status_code == status.HTTP_400_BAD_REQUEST
        assert "organisation" in ambiguous.json().get("details", ambiguous.json())

        in_part = client.post(
            "/api/v1/marketplace/parts/",
            {
                "organisation": str(in_org.id),
                "name": "IN Part",
                "brand": "Bosch",
                "mpn": f"IN-{uuid.uuid4().hex[:6]}",
                "category": str(cat.id),
                "price": "500.00",
                "hsn_code": "8708",
                "gst_rate": "28.00",
            },
            format="json",
        )
        assert in_part.status_code == status.HTTP_201_CREATED

        # Reassigning an INR listing to a GB org without compatible currency fails
        cross_patch = client.patch(
            f"/api/v1/marketplace/parts/{in_part.json()['id']}/",
            {"organisation": str(gb_org.id)},
            format="json",
        )
        assert cross_patch.status_code == status.HTTP_400_BAD_REQUEST
        assert "organisation" in cross_patch.json().get("details", cross_patch.json())


@pytest.mark.django_db
class TestPhase3Stage11WorkshopOrgConsistency:
    """Verifies WorkshopProfile unsaved mutation guard and Organisation country-change guard."""

    def test_unsaved_workshop_profile_country_mutation_rejected_not_overwritten(self):
        owner = _make_user("s11_ws_mut", RoleChoices.WORKSHOP)
        in_org = Organisation.objects.create(
            name="Surat Garage",
            type=OrganisationTypeChoices.WORKSHOP,
            country="IN",
            jurisdiction="IN-GJ",
            created_by=owner,
        )
        in_org.add_member(owner, role=OrganisationRoleChoices.OWNER)

        wp = WorkshopProfile(organisation=in_org, business_name="Surat Garage")
        wp.country = "GB"
        with pytest.raises(ValidationError) as exc:
            wp.save()
        assert "country" in exc.value.message_dict

        # Compatible alias normalizes safely
        wp_ok = WorkshopProfile(organisation=in_org, business_name="Surat Garage")
        wp_ok.country = "India"
        wp_ok.save()
        assert wp_ok.country == "IN"
        assert wp_ok.currency == "INR"

    def test_organisation_country_change_rejected_when_workshop_profile_or_listings_exist(self):
        owner = _make_user("s11_org_chg", RoleChoices.WORKSHOP, RoleChoices.SELLER)
        ws_org = Organisation.objects.create(
            name="Manchester Garage Ltd",
            type=OrganisationTypeChoices.WORKSHOP,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=owner,
        )
        ws_org.add_member(owner, role=OrganisationRoleChoices.OWNER)
        WorkshopProfile.objects.create(organisation=ws_org, business_name="Manchester Garage Ltd")

        # 1. Model-level clean()/save() rejects country change with existing WorkshopProfile
        ws_org.country = "IN"
        ws_org.jurisdiction = "IN-MH"
        with pytest.raises(ValidationError) as exc:
            ws_org.save()
        assert "country" in exc.value.message_dict

        ws_org.refresh_from_db()
        assert ws_org.country == "GB"

        # 2. API PATCH returns clean 400 (not 500)
        client = APIClient()
        client.force_authenticate(user=owner)
        res = client.patch(
            f"/api/v1/organisations/{ws_org.id}/",
            {"country": "IN", "jurisdiction": "IN-MH"},
            format="json",
        )
        assert res.status_code == status.HTTP_400_BAD_REQUEST
        assert "country" in res.json().get("details", res.json())

        # 3. Dealer org with INR listing rejects change to GB
        dealer_org = Organisation.objects.create(
            name="Delhi Traders",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="IN",
            jurisdiction="IN-DL",
            created_by=owner,
        )
        dealer_org.add_member(owner, role=OrganisationRoleChoices.OWNER)
        make = VehicleMake.objects.create(name="Tata")
        model = VehicleModel.objects.create(make=make, name="Nexon", year_start=2021)
        VehicleListing.objects.create(
            seller=owner,
            organisation=dealer_org,
            title="2023 Tata Nexon",
            make=make,
            model=model,
            year=2023,
            price=Decimal("1200000.00"),
            currency="INR",
        )
        res_dealer = client.patch(
            f"/api/v1/organisations/{dealer_org.id}/",
            {"country": "GB", "jurisdiction": "GB-ENG"},
            format="json",
        )
        assert res_dealer.status_code == status.HTTP_400_BAD_REQUEST
        assert "country" in res_dealer.json().get("details", res_dealer.json())

        # 4. Empty org without incompatible dependent records CAN change country cleanly
        empty_org = Organisation.objects.create(
            name="Fresh Empty Org",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=owner,
        )
        empty_org.add_member(owner, role=OrganisationRoleChoices.OWNER)
        res_ok = client.patch(
            f"/api/v1/organisations/{empty_org.id}/",
            {"country": "IN", "jurisdiction": "IN-KA"},
            format="json",
        )
        assert res_ok.status_code == status.HTTP_200_OK
        empty_org.refresh_from_db()
        assert empty_org.country == "IN"
        assert empty_org.jurisdiction == "IN-KA"

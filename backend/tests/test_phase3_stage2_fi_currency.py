import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from apps.catalogue.models import VehicleMake, VehicleModel
from apps.identity.models import (
    AccountStatusChoices,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRoleChoices,
    User,
)
from apps.marketplace.finance_insurance_service import FinanceInsuranceService
from apps.marketplace.models import (
    EnquiryStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    InsuranceTypeChoices,
    ListingStatusChoices,
    PartnerApprovalStatusChoices,
    PartnerQuoteSubmission,
    VehicleListing,
    VehicleUsageChoices,
)
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)


def _auth_client(user: User, active_role: str | None = None) -> APIClient:
    client = APIClient()
    refresh = RefreshToken.for_user(user)
    refresh["sv"] = getattr(user, "session_version", 0)
    if active_role:
        refresh["active_role"] = active_role
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")
    return client


@pytest.fixture
def fi_regional_env(db):
    suffix = uuid.uuid4().hex[:6]
    buyer = User.objects.create_user(
        email=f"fi_buyer_{suffix}@test.local",
        password="Password123!",
        first_name="Riya",
        last_name="Buyer",
        phone_number="+919820012345",
        status=AccountStatusChoices.ACTIVE,
        is_email_verified=True,
    )
    buyer.add_role(RoleChoices.BUYER)

    seller = User.objects.create_user(
        email=f"fi_seller_{suffix}@test.local",
        password="Password123!",
        first_name="Vikram",
        last_name="Seller",
        status=AccountStatusChoices.ACTIVE,
        is_email_verified=True,
    )
    seller.add_role(RoleChoices.SELLER)

    staff = User.objects.create_user(
        email=f"fi_staff_{suffix}@test.local",
        password="Password123!",
        first_name="Meera",
        last_name="Staff",
        status=AccountStatusChoices.ACTIVE,
        is_email_verified=True,
        is_staff=True,
    )
    staff.add_role(RoleChoices.STAFF)
    fin_role, _ = StaffRole.objects.get_or_create(
        code=StaffRoleChoices.FINANCE_OFFICER,
        defaults={"name": "Finance Officer"},
    )
    StaffProfile.objects.get_or_create(
        user=staff,
        defaults={
            "staff_role": fin_role,
            "department": "F&I",
        },
    )

    in_dealer_org = Organisation.objects.create(
        name=f"Mumbai Dealer {suffix}",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=seller,
    )
    gb_dealer_org = Organisation.objects.create(
        name=f"London Dealer {suffix}",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller,
    )

    make, _ = VehicleMake.objects.get_or_create(name=f"Brand{suffix}")
    model, _ = VehicleModel.objects.get_or_create(
        make=make,
        name=f"Model{suffix}",
        defaults={"year_start": 2021},
    )

    in_listing = VehicleListing.objects.create(
        seller=seller,
        organisation=in_dealer_org,
        title="2024 Tata Safari XZ+ (India)",
        make=make,
        model=model,
        year=2024,
        price=Decimal("2400000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        mileage=8000,
        vin=f"MATFI{suffix.upper()}00001",
    )
    gb_listing = VehicleListing.objects.create(
        seller=seller,
        organisation=gb_dealer_org,
        title="2023 Range Rover Evoque (UK)",
        make=make,
        model=model,
        year=2023,
        price=Decimal("38000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        mileage=11000,
        vin=f"SALFI{suffix.upper()}00002",
    )

    in_partner_user = User.objects.create_user(
        email=f"fi_in_partner_{suffix}@test.local",
        password="Password123!",
        first_name="Arjun",
        last_name="Lender",
        status=AccountStatusChoices.ACTIVE,
        is_email_verified=True,
    )
    in_partner_user.add_role(RoleChoices.FI_PARTNER)
    in_partner_org = Organisation.objects.create(
        name=f"Bajaj Auto Finance {suffix}",
        type=OrganisationTypeChoices.FI_PARTNER,
        country="IN",
        jurisdiction="IN-MH",
        created_by=staff,
    )
    in_partner_org.add_member(in_partner_user, role=OrganisationRoleChoices.OWNER)
    in_partner = FinanceInsurancePartner.objects.create(
        name=f"Bajaj Auto Finance {suffix}",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        contact_name="Arjun Lender",
        contact_email=in_partner_user.email,
        supported_countries=["IN"],
        supported_products=["AUTO_LOAN", "COMPREHENSIVE"],
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
        portal_enabled=True,
        organisation=in_partner_org,
        created_by=staff,
    )

    gb_partner_user = User.objects.create_user(
        email=f"fi_gb_partner_{suffix}@test.local",
        password="Password123!",
        first_name="Oliver",
        last_name="Broker",
        status=AccountStatusChoices.ACTIVE,
        is_email_verified=True,
    )
    gb_partner_user.add_role(RoleChoices.FI_PARTNER)
    gb_partner_org = Organisation.objects.create(
        name=f"Thames Motor Finance {suffix}",
        type=OrganisationTypeChoices.FI_PARTNER,
        country="GB",
        created_by=staff,
    )
    gb_partner_org.add_member(gb_partner_user, role=OrganisationRoleChoices.OWNER)
    gb_partner = FinanceInsurancePartner.objects.create(
        name=f"Thames Motor Finance {suffix}",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        contact_name="Oliver Broker",
        contact_email=gb_partner_user.email,
        supported_countries=["GB"],
        supported_products=["HP", "PCP", "COMPREHENSIVE"],
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
        portal_enabled=True,
        organisation=gb_partner_org,
        created_by=staff,
    )

    return {
        "buyer": buyer,
        "seller": seller,
        "staff": staff,
        "make": make,
        "model": model,
        "in_dealer_org": in_dealer_org,
        "gb_dealer_org": gb_dealer_org,
        "in_listing": in_listing,
        "gb_listing": gb_listing,
        "in_partner": in_partner,
        "in_partner_user": in_partner_user,
        "gb_partner": gb_partner,
        "gb_partner_user": gb_partner_user,
    }


@pytest.mark.django_db
def test_indian_and_uk_finance_and_insurance_enquiries_expose_region_and_reject_mismatches(fi_regional_env):
    env = fi_regional_env
    buyer_client = _auth_client(env["buyer"], RoleChoices.BUYER)

    # Indian Finance & Insurance enquiries
    in_fin_res = buyer_client.post(
        "/api/v1/marketplace/finance-enquiries/",
        {
            "listing_id": str(env["in_listing"].id),
            "requested_loan_amount": "1800000.00",
            "loan_tenure_months": 60,
            "down_payment_amount": "600000.00",
            "buyer_phone": "+919820012345",
        },
        format="json",
    )
    assert in_fin_res.status_code == status.HTTP_201_CREATED
    assert in_fin_res.data["currency"] == "INR"
    assert in_fin_res.data["country"] == "IN"
    assert in_fin_res.data["listing"]["country"] == "IN"

    in_ins_res = buyer_client.post(
        "/api/v1/marketplace/insurance-enquiries/",
        {
            "listing_id": str(env["in_listing"].id),
            "insurance_type": InsuranceTypeChoices.COMPREHENSIVE,
            "vehicle_usage": VehicleUsageChoices.PERSONAL,
            "estimated_annual_mileage": 15000,
        },
        format="json",
    )
    assert in_ins_res.status_code == status.HTTP_201_CREATED
    assert in_ins_res.data["currency"] == "INR"
    assert in_ins_res.data["country"] == "IN"

    # Unsupported / missing currency listings are rejected safely
    usd_listing = VehicleListing.objects.create(
        seller=env["seller"],
        title="Unsupported Currency Car",
        make=env["make"],
        model=env["model"],
        year=2023,
        price=Decimal("30000.00"),
        currency="USD",
        status=ListingStatusChoices.APPROVED,
        mileage=5000,
        vin=f"USDFI{uuid.uuid4().hex[:6].upper()}001",
    )
    bad_fin = buyer_client.post(
        "/api/v1/marketplace/finance-enquiries/",
        {
            "listing_id": str(usd_listing.id),
            "requested_loan_amount": "20000.00",
            "loan_tenure_months": 36,
        },
        format="json",
    )
    assert bad_fin.status_code == status.HTTP_400_BAD_REQUEST

    bad_ins = buyer_client.post(
        "/api/v1/marketplace/insurance-enquiries/",
        {
            "listing_id": str(usd_listing.id),
            "insurance_type": InsuranceTypeChoices.COMPREHENSIVE,
            "vehicle_usage": VehicleUsageChoices.PERSONAL,
        },
        format="json",
    )
    assert bad_ins.status_code == status.HTTP_400_BAD_REQUEST

    # Organisation vs listing currency mismatch rejected
    mismatched_listing = VehicleListing.objects.create(
        seller=env["seller"],
        organisation=env["in_dealer_org"],
        title="Mismatched Org Currency Listing",
        make=env["make"],
        model=env["model"],
        year=2023,
        price=Decimal("25000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        mileage=5000,
        vin=f"MISFI{uuid.uuid4().hex[:6].upper()}001",
    )
    mismatch_res = buyer_client.post(
        "/api/v1/marketplace/finance-enquiries/",
        {
            "listing_id": str(mismatched_listing.id),
            "requested_loan_amount": "15000.00",
            "loan_tenure_months": 36,
        },
        format="json",
    )
    assert mismatch_res.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_partner_quote_currency_matching_separation_and_historical_preservation(fi_regional_env):
    env = fi_regional_env
    staff_client = _auth_client(env["staff"])
    in_partner_client = _auth_client(env["in_partner_user"], RoleChoices.FI_PARTNER)
    gb_partner_client = _auth_client(env["gb_partner_user"], RoleChoices.FI_PARTNER)

    # Create IN and GB finance + IN insurance enquiries
    in_fin = FinanceInsuranceService.create_finance_enquiry(
        buyer=env["buyer"],
        listing=env["in_listing"],
        requested_loan_amount=Decimal("1800000.00"),
        loan_tenure_months=48,
        down_payment_amount=Decimal("600000.00"),
        currency="INR",
    )
    gb_fin = FinanceInsuranceService.create_finance_enquiry(
        buyer=env["buyer"],
        listing=env["gb_listing"],
        requested_loan_amount=Decimal("25000.00"),
        loan_tenure_months=36,
        down_payment_amount=Decimal("13000.00"),
        currency="GBP",
    )
    in_ins = FinanceInsuranceService.create_insurance_enquiry(
        buyer=env["buyer"],
        listing=env["in_listing"],
        insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
        estimated_annual_mileage=14000,
    )

    FinanceInsuranceService.assign_partner(enquiry=in_fin, partner=env["in_partner"], staff_user=env["staff"])
    FinanceInsuranceService.refer_to_partner(enquiry=in_fin, staff_user=env["staff"])
    FinanceInsuranceService.assign_partner(enquiry=gb_fin, partner=env["gb_partner"], staff_user=env["staff"])
    FinanceInsuranceService.refer_to_partner(enquiry=gb_fin, staff_user=env["staff"])
    FinanceInsuranceService.assign_partner(enquiry=in_ins, partner=env["in_partner"], staff_user=env["staff"])
    FinanceInsuranceService.refer_to_partner(enquiry=in_ins, staff_user=env["staff"])

    valid_until = (timezone.localdate() + timedelta(days=30)).isoformat()

    # Mismatched currency quote rejected (GBP quote on INR enquiry)
    bad_quote = in_partner_client.post(
        f"/api/v1/marketplace/partner/enquiries/finance/{in_fin.id}/quotes/",
        {
            "currency": "GBP",
            "offered_loan_amount": "1800000.00",
            "apr_percent": "9.50",
            "loan_term_months": 48,
            "monthly_instalment": "45000.00",
            "valid_until": valid_until,
        },
        format="json",
    )
    assert bad_quote.status_code == status.HTTP_400_BAD_REQUEST
    assert "must match the enquiry currency (INR)" in str(bad_quote.json())

    # Correct INR quote on IN finance & IN insurance + GBP quote on GB finance
    ok_in_fin = in_partner_client.post(
        f"/api/v1/marketplace/partner/enquiries/finance/{in_fin.id}/quotes/",
        {
            "offered_loan_amount": "1800000.00",
            "apr_percent": "9.25",
            "loan_term_months": 48,
            "monthly_instalment": "45000.00",
            "arrangement_fee": "2500.00",
            "valid_until": valid_until,
        },
        format="json",
    )
    assert ok_in_fin.status_code == status.HTTP_201_CREATED
    assert ok_in_fin.data["quote"]["currency"] == "INR"
    assert ok_in_fin.data["quote"]["country"] == "IN"

    ok_in_ins = in_partner_client.post(
        f"/api/v1/marketplace/partner/enquiries/insurance/{in_ins.id}/quotes/",
        {
            "annual_premium": "42000.00",
            "excess_amount": "5000.00",
            "policy_term_months": 12,
            "insurer_name": "HDFC ERGO",
            "valid_until": valid_until,
        },
        format="json",
    )
    assert ok_in_ins.status_code == status.HTTP_201_CREATED
    assert ok_in_ins.data["quote"]["currency"] == "INR"

    ok_gb_fin = gb_partner_client.post(
        f"/api/v1/marketplace/partner/enquiries/finance/{gb_fin.id}/quotes/",
        {
            "offered_loan_amount": "25000.00",
            "apr_percent": "6.90",
            "loan_term_months": 36,
            "monthly_instalment": "765.00",
            "valid_until": valid_until,
        },
        format="json",
    )
    assert ok_gb_fin.status_code == status.HTTP_201_CREATED
    assert ok_gb_fin.data["quote"]["currency"] == "GBP"
    assert ok_gb_fin.data["quote"]["country"] == "GB"

    # Admin / Staff metrics separate INR and GBP indicative volumes without mixing
    metrics_res = staff_client.get("/api/v1/marketplace/admin/fi/metrics/")
    assert metrics_res.status_code == status.HTTP_200_OK
    metrics = metrics_res.json()
    assert metrics["has_payment_or_commission_workflow"] is False

    fin_by_curr = {b["currency"]: b for b in metrics["requested_finance_by_currency"]}
    assert Decimal(fin_by_curr["INR"]["indicative_requested_loan_total"]) == Decimal("1800000.00")
    assert Decimal(fin_by_curr["GBP"]["indicative_requested_loan_total"]) == Decimal("25000.00")

    quotes_by_curr = {b["currency"]: b for b in metrics["indicative_quotes_by_currency"]}
    assert quotes_by_curr["INR"]["quote_count"] == 2
    assert Decimal(quotes_by_curr["INR"]["indicative_offered_loan_total"]) == Decimal("1800000.00")
    assert Decimal(quotes_by_curr["INR"]["indicative_annual_premium_total"]) == Decimal("42000.00")
    assert quotes_by_curr["GBP"]["quote_count"] == 1
    assert Decimal(quotes_by_curr["GBP"]["indicative_offered_loan_total"]) == Decimal("25000.00")

    # Partner dashboard returns separated indicative quote buckets & org region
    in_dash = in_partner_client.get("/api/v1/marketplace/partner/dashboard/")
    assert in_dash.status_code == status.HTTP_200_OK
    assert in_dash.json()["organisation_country"] == "IN"
    in_dash_buckets = {b["currency"]: b for b in in_dash.json()["indicative_quotes_by_currency"]}
    assert set(in_dash_buckets.keys()) == {"INR"}

    # Historical quote and enquiry currency remain preserved even if listing currency is mutated later
    VehicleListing.objects.filter(id=env["in_listing"].id).update(currency="GBP")
    in_fin.refresh_from_db()
    assert in_fin.currency == "INR"
    saved_quote = PartnerQuoteSubmission.objects.get(id=ok_in_fin.data["quote"]["id"])
    assert saved_quote.currency == "INR"

    # Unknown listing country fallback never invents 'GB' when org/currency are cleared
    assert FinanceInsuranceService.resolve_enquiry_country(
        type("Dummy", (), {"currency": "", "listing": None})()
    ) == ""


@pytest.mark.django_db
def test_indian_partner_application_approval_provisions_indian_organisation_and_inr_context(fi_regional_env):
    from apps.marketplace.partner_portal_service import PartnerPortalService

    env = fi_regional_env
    applicant = User.objects.create_user(
        email=f"in_applicant_{uuid.uuid4().hex[:6]}@test.local",
        password="Password123!",
        first_name="Kiran",
        last_name="Finance",
        status=AccountStatusChoices.ACTIVE,
        is_email_verified=True,
    )
    app = PartnerPortalService.submit_partner_application(
        applicant_user=applicant,
        data={
            "company_name": f"Kotak Prime Motors {uuid.uuid4().hex[:6]}",
            "company_registration_number": "U65929MH2020PTC123456",
            "partner_type": FinanceInsurancePartnerTypeChoices.FINANCE,
            "contact_name": "Kiran Finance",
            "contact_email": applicant.email,
            "supported_countries": ["IN"],
            "supported_products": ["AUTO_LOAN"],
            "regulator_license_number": "RBI-NBFC-99881",
        },
    )
    staff_client = _auth_client(env["staff"])
    approve_res = staff_client.post(
        f"/api/v1/marketplace/admin/partner-applications/{app.id}/approve/",
        {"enable_portal": True, "sla_response_hours": 24},
        format="json",
    )
    assert approve_res.status_code == status.HTTP_200_OK
    partner_payload = approve_res.data["partner"]
    assert partner_payload["organisation_country"] == "IN"
    assert partner_payload["organisation_currency"] == "INR"
    assert partner_payload["supported_countries"] == ["IN"]

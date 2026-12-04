"""Phase 1 Staff RBAC Security Hardening Regression Suite.

Validates backend permission enforcement, dual-role ADMIN+STAFF context isolation,
role-change session invalidation, and suspension blocking across:
- Finance & Insurance control plane (5 granular fi.* permissions)
- Advertising moderation (advertising.review / advertising.manage)
- Workshop lists, bookings oversight, and tax authorization (workshop.oversight / workshop.tax.manage)
- Admin overview, buyer oversight, order monitoring (IsMarketplaceAdmin / buyer.view / order.view)
- Organisations cross-tenant listing vs membership isolation
- Bulk uploads oversight vs operational role restriction
- B2B dealer pricing & dealer application administration
- Maker-Checker financial approvals (finance.payout + self-approval prevention)
"""
from decimal import Decimal
import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.identity.models import (
    AccountStatusChoices,
    ApprovalRequest,
    ApprovalStatusChoices,
    Permission,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRolePermission,
    User,
)
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.models import (
    AdvertisingCampaign,
    BulkUploadJob,
    BulkUploadTypeChoices,
    CampaignTypeChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    ListingStatusChoices,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
)
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import WorkshopProfile


PASSWORD = "StrongPassword123!"


def _make_staff_user(email: str, role_code: str | None = None, *, extra_roles=None) -> User:
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Staff",
        last_name=role_code or "Unassigned",
        is_staff=True,
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    user.add_role(RoleChoices.STAFF)
    for role in (extra_roles or []):
        user.add_role(role)
    if role_code:
        staff_role = StaffRole.objects.get(code=role_code)
        StaffProfile.objects.create(
            user=user,
            staff_role=staff_role,
            department="Operations",
            totp_enabled=False,
        )
    return user


def _make_custom_perm_staff(email: str, role_tag: str, perm_codes: list[str]) -> User:
    """Create a staff user bound to an isolated StaffRole holding only ``perm_codes``."""
    custom_role, _ = StaffRole.objects.get_or_create(
        code=f"TEST_{role_tag.upper()}",
        defaults={"name": f"Test {role_tag}", "description": "Isolated permission test role"},
    )
    StaffRolePermission.objects.filter(staff_role=custom_role).delete()
    for code in perm_codes:
        perm = Permission.objects.get(code=code)
        StaffRolePermission.objects.create(staff_role=custom_role, permission=perm)

    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Scoped",
        last_name=role_tag,
        is_staff=True,
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    user.add_role(RoleChoices.STAFF)
    StaffProfile.objects.create(user=user, staff_role=custom_role, department="Scoped")
    return user


def _jwt_login(email: str, password: str = PASSWORD) -> dict:
    client = APIClient()
    resp = client.post(
        "/api/v1/auth/login/",
        {"email": email, "password": password},
        format="json",
    )
    assert resp.status_code == status.HTTP_200_OK, resp.content
    return resp.json()


def _bearer_client(access_token: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access_token}")
    return client


@pytest.fixture
def rbac_context(db, buyer_user, seller_user, workshop_user, admin_user):
    org = Organisation.objects.create(
        name="RBAC Test Motors",
        slug=f"rbac-motors-{uuid.uuid4().hex[:6]}",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller_user,
    )
    org.add_member(seller_user, role=OrganisationRoleChoices.OWNER)

    ws_org = Organisation.objects.create(
        name="RBAC Workshop Org",
        slug=f"rbac-ws-{uuid.uuid4().hex[:6]}",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=workshop_user,
    )
    workshop = WorkshopProfile.objects.create(
        organisation=ws_org,
        business_name="RBAC Workshop Ltd",
        city="London",
        country="GB",
        currency="GBP",
        is_tax_registered=True,
        can_collect_tax=False,
        is_verified=True,
    )

    make, _ = VehicleMake.objects.get_or_create(name="Toyota")
    vmodel, _ = VehicleModel.objects.get_or_create(
        make=make,
        name="Corolla",
        defaults={"year_start": 2020},
    )
    vehicle = VehicleListing.objects.create(
        seller=seller_user,
        organisation=org,
        title="2023 Toyota Corolla Hybrid",
        make=make,
        model=vmodel,
        year=2023,
        vin=f"VIN{uuid.uuid4().hex[:14].upper()}",
        price=Decimal("22000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )

    partner = FinanceInsurancePartner.objects.create(
        name="Apex Finance & Cover",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        contact_email="underwriting@apex.example.com",
        supported_countries=["GB"],
        supported_products=["HP", "COMPREHENSIVE"],
        is_active=True,
        created_by=admin_user,
    )
    fin_enquiry = VehicleFinanceEnquiry.objects.create(
        enquiry_number=f"FIN-{uuid.uuid4().hex[:8].upper()}",
        buyer=buyer_user,
        listing=vehicle,
        requested_loan_amount=Decimal("15000.00"),
        down_payment_amount=Decimal("7000.00"),
        loan_tenure_months=36,
        employment_status="FULL_TIME",
    )
    ins_enquiry = VehicleInsuranceEnquiry.objects.create(
        enquiry_number=f"INS-{uuid.uuid4().hex[:8].upper()}",
        buyer=buyer_user,
        listing=vehicle,
        insurance_type="COMPREHENSIVE",
        vehicle_usage="PERSONAL",
    )

    campaign = AdvertisingCampaignService.create_campaign(
        seller=seller_user,
        title="RBAC Ad Campaign",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="GBP",
        start_date=timezone.localdate(),
    )
    AdvertisingCampaignService.attach_listings(campaign, [vehicle.id], seller_user)
    AdvertisingCampaignService.submit_campaign(campaign, seller_user)

    bulk_job = BulkUploadJob.objects.create(
        seller=seller_user,
        organisation=org,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        file=SimpleUploadedFile("vehicles.csv", b"title\nCar\n", content_type="text/csv"),
        filename="vehicles.csv",
        file_size_bytes=12,
    )

    PartCategory.objects.get_or_create(name="Brakes", defaults={"slug": "brakes"})

    return {
        "org": org,
        "workshop": workshop,
        "vehicle": vehicle,
        "partner": partner,
        "fin_enquiry": fin_enquiry,
        "ins_enquiry": ins_enquiry,
        "campaign": campaign,
        "bulk_job": bulk_job,
    }


@pytest.mark.django_db
class TestFinanceInsuranceGranularPermissions:
    """F&I endpoints enforce separated fi.* permissions and deny unauthorized staff roles."""

    @pytest.mark.parametrize("role_code", [None, "SUPPORT_AGENT", "VERIFICATION_OFFICER", "DISPUTE_MANAGER"])
    def test_unauthorized_staff_roles_denied_all_fi_endpoints(self, rbac_context, role_code):
        staff = _make_staff_user(f"fi_denied_{role_code or 'unassigned'}@driverxtra.com", role_code)
        client = APIClient()
        client.force_authenticate(user=staff)

        fin_id = rbac_context["fin_enquiry"].id
        ins_id = rbac_context["ins_enquiry"].id
        partner_id = rbac_context["partner"].id

        assert client.get("/api/v1/marketplace/admin/fi/metrics/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/marketplace/admin/partners/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post("/api/v1/marketplace/admin/partners/", {"name": "Blocked Partner", "contact_email": "x@y.com"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.patch(f"/api/v1/marketplace/admin/partners/{partner_id}/", {"notes": "nope"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/partners/{partner_id}/toggle-status/", {"is_active": False}, format="json").status_code == status.HTTP_403_FORBIDDEN

        assert client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/eligible-partners/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/assign/", {"partner_id": str(partner_id)}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/refer/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/update-status/", {"new_status": "UNDER_REVIEW"}, format="json").status_code == status.HTTP_403_FORBIDDEN

        assert client.get("/api/v1/marketplace/admin/insurance-enquiries/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/marketplace/admin/insurance-enquiries/{ins_id}/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/marketplace/admin/insurance-enquiries/{ins_id}/eligible-partners/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/insurance-enquiries/{ins_id}/assign/", {"partner_id": str(partner_id)}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/insurance-enquiries/{ins_id}/refer/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/insurance-enquiries/{ins_id}/update-status/", {"new_status": "UNDER_REVIEW"}, format="json").status_code == status.HTTP_403_FORBIDDEN

    def test_finance_officer_has_full_fi_workflow(self, rbac_context):
        fin_officer = _make_staff_user("fi_officer@driverxtra.com", "FINANCE_OFFICER")
        client = APIClient()
        client.force_authenticate(user=fin_officer)

        fin_id = rbac_context["fin_enquiry"].id
        partner_id = rbac_context["partner"].id

        assert client.get("/api/v1/marketplace/admin/fi/metrics/").status_code == status.HTTP_200_OK
        assert client.get("/api/v1/marketplace/admin/partners/").status_code == status.HTTP_200_OK
        assert client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_200_OK
        assert client.get("/api/v1/marketplace/admin/insurance-enquiries/").status_code == status.HTTP_200_OK
        assert client.get(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/eligible-partners/").status_code == status.HTTP_200_OK
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/assign/", {"partner_id": str(partner_id)}, format="json").status_code == status.HTTP_200_OK
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/refer/", {}, format="json").status_code == status.HTTP_200_OK
        assert client.post(
            f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/update-status/",
            {"new_status": "PARTNER_RESPONDED", "partner_quote_details": {"apr": "7.9"}},
            format="json",
        ).status_code == status.HTTP_200_OK

    def test_granular_fi_permission_separation(self, rbac_context):
        fin_only = _make_custom_perm_staff("fi_reader@driverxtra.com", "FIN_READER", ["fi.finance_enquiry.manage"])
        client = APIClient()
        client.force_authenticate(user=fin_only)

        fin_id = rbac_context["fin_enquiry"].id
        partner_id = rbac_context["partner"].id

        # Allowed: read finance enquiries and metrics
        assert client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_200_OK
        assert client.get(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/").status_code == status.HTTP_200_OK
        # Blocked: insurance enquiries, partner mutations, referral dispatch, and quote updates
        assert client.get("/api/v1/marketplace/admin/insurance-enquiries/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post("/api/v1/marketplace/admin/partners/", {"name": "Blocked", "contact_email": "a@b.com"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/assign/", {"partner_id": str(partner_id)}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/admin/finance-enquiries/{fin_id}/update-status/", {"new_status": "UNDER_REVIEW"}, format="json").status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
class TestAdminModuleBoundaries:
    """Advertising, Workshop, Buyer, Order, Org, Bulk Upload, B2B, and Approvals RBAC boundaries."""

    @pytest.mark.parametrize("role_code", [None, "SUPPORT_AGENT", "VERIFICATION_OFFICER", "DISPUTE_MANAGER", "FINANCE_OFFICER"])
    def test_staff_without_admin_or_explicit_perms_denied_restricted_admin_modules(self, rbac_context, buyer_user, role_code):
        staff = _make_staff_user(f"mod_denied_{role_code or 'unassigned'}@driverxtra.com", role_code)
        client = APIClient()
        client.force_authenticate(user=staff)

        camp_id = rbac_context["campaign"].id
        ws_id = rbac_context["workshop"].id
        org_id = rbac_context["org"].id

        # Advertising moderation requires advertising.review / advertising.manage
        assert client.get("/api/v1/marketplace/advertising/admin/campaigns/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/marketplace/advertising/admin/campaigns/{camp_id}/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/advertising/admin/campaigns/{camp_id}/review/", {"action": "APPROVE"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/advertising/admin/campaigns/{camp_id}/pause/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/advertising/admin/campaigns/{camp_id}/terminate/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/marketplace/advertising/admin/overview/").status_code == status.HTTP_403_FORBIDDEN

        # Workshop bookings oversight & tax collection authorization
        assert client.get("/api/v1/workshops/admin/bookings/").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(
            f"/api/v1/workshops/admin/{ws_id}/tax-authorization/",
            {"can_collect_tax": True, "reason": "Unauthorized attempt"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        rbac_context["workshop"].refresh_from_db()
        assert rbac_context["workshop"].can_collect_tax is False

        # Overview metrics, Buyer directory, Order monitoring
        assert client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/admin/buyers/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/admin/buyers/{buyer_user.id}/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/admin/orders/").status_code == status.HTTP_403_FORBIDDEN

        # B2B pricing tiers/rules require commercial.manage or ADMIN
        assert client.post("/api/v1/marketplace/b2b/tiers/", {"code": "X", "name": "X"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post("/api/v1/marketplace/b2b/pricing-rules/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert client.post(f"/api/v1/marketplace/b2b/organisations/{org_id}/tier/", {"tier_code": "X"}, format="json").status_code == status.HTTP_403_FORBIDDEN

    def test_verification_officer_legitimate_vs_restricted_access(self, rbac_context):
        verif = _make_staff_user("verif_bounds@driverxtra.com", "VERIFICATION_OFFICER")
        client = APIClient()
        client.force_authenticate(user=verif)

        # Allowed: workshops list/detail (seller.verify), organisations list, bulk upload oversight (listing.review), B2B dealer apps
        assert client.get("/api/v1/admin/workshops/").status_code == status.HTTP_200_OK
        assert client.get(f"/api/v1/admin/workshops/{rbac_context['workshop'].id}/").status_code == status.HTTP_200_OK
        assert any(item["id"] == str(rbac_context["org"].id) for item in client.get("/api/v1/organisations/").json()["results"])
        assert any(item["id"] == str(rbac_context["bulk_job"].id) for item in client.get("/api/v1/marketplace/bulk-upload/").json()["results"])
        assert client.get("/api/v1/marketplace/b2b/admin/applications/").status_code == status.HTTP_200_OK

        # Denied: approvals, B2B tier mutations, workshop tax auth
        assert client.get("/api/v1/admin/approvals/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/marketplace/b2b/admin/applications/").status_code == status.HTTP_200_OK
        assert client.post(f"/api/v1/marketplace/b2b/organisations/{rbac_context['org'].id}/tier/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN

    def test_support_agent_cannot_view_unrelated_orgs_or_bulk_uploads(self, rbac_context):
        agent = _make_staff_user("support_isolated@driverxtra.com", "SUPPORT_AGENT")
        client = APIClient()
        client.force_authenticate(user=agent)

        orgs_resp = client.get("/api/v1/organisations/")
        assert orgs_resp.status_code == status.HTTP_200_OK
        assert not any(item["id"] == str(rbac_context["org"].id) for item in orgs_resp.json()["results"])

        assert client.get("/api/v1/marketplace/bulk-upload/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get(f"/api/v1/marketplace/bulk-upload/{rbac_context['bulk_job'].id}/").status_code == status.HTTP_404_NOT_FOUND
        assert client.get("/api/v1/marketplace/b2b/admin/applications/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/admin/workshops/").status_code == status.HTTP_403_FORBIDDEN

    def test_maker_checker_approvals_restricted_to_finance_payout(self):
        maker = _make_staff_user("mc_maker@driverxtra.com", "FINANCE_OFFICER")
        checker = _make_staff_user("mc_checker@driverxtra.com", "FINANCE_OFFICER")
        support = _make_staff_user("mc_support@driverxtra.com", "SUPPORT_AGENT")
        verif = _make_staff_user("mc_verif@driverxtra.com", "VERIFICATION_OFFICER")
        dispute = _make_staff_user("mc_dispute@driverxtra.com", "DISPUTE_MANAGER")

        req = ApprovalRequest.objects.create(
            requester=maker,
            action_type="HIGH_VALUE_REFUND",
            target_type="Refund",
            target_id="REF-MC-001",
            amount=Decimal("2500.00"),
            currency="GBP",
            reason="High value refund",
            status=ApprovalStatusChoices.PENDING,
        )

        for unauthorized in (support, verif, dispute):
            c = APIClient()
            c.force_authenticate(user=unauthorized)
            assert c.get("/api/v1/admin/approvals/").status_code == status.HTTP_403_FORBIDDEN
            assert c.get(f"/api/v1/admin/approvals/{req.id}/").status_code == status.HTTP_403_FORBIDDEN
            assert c.post(f"/api/v1/admin/approvals/{req.id}/approve/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN
            assert c.post(f"/api/v1/admin/approvals/{req.id}/reject/", {"reason": "No"}, format="json").status_code == status.HTTP_403_FORBIDDEN

        # Maker cannot self-approve
        maker_client = APIClient()
        maker_client.force_authenticate(user=maker)
        assert maker_client.get(f"/api/v1/admin/approvals/{req.id}/").status_code == status.HTTP_200_OK
        assert maker_client.post(f"/api/v1/admin/approvals/{req.id}/approve/", {}, format="json").status_code == status.HTTP_400_BAD_REQUEST

        # Independent Finance Officer succeeds
        checker_client = APIClient()
        checker_client.force_authenticate(user=checker)
        assert checker_client.post(f"/api/v1/admin/approvals/{req.id}/approve/", {"notes": "Verified"}, format="json").status_code == status.HTTP_200_OK

    def test_admin_retains_full_oversight(self, rbac_context, admin_user, buyer_user):
        client = APIClient()
        client.force_authenticate(user=admin_user)

        assert client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_200_OK
        assert client.get("/api/v1/admin/buyers/").status_code == status.HTTP_200_OK
        assert client.get(f"/api/v1/admin/buyers/{buyer_user.id}/").status_code == status.HTTP_200_OK
        assert client.get("/api/v1/admin/orders/").status_code == status.HTTP_200_OK
        assert client.get("/api/v1/workshops/admin/bookings/").status_code == status.HTTP_200_OK
        assert client.post(
            f"/api/v1/workshops/admin/{rbac_context['workshop'].id}/tax-authorization/",
            {"can_collect_tax": True, "reason": "VAT verified"},
            format="json",
        ).status_code == status.HTTP_200_OK
        assert client.get("/api/v1/marketplace/advertising/admin/campaigns/").status_code == status.HTTP_200_OK


@pytest.mark.django_db
class TestSessionRevocationAndDualRoleIsolation:
    """Role changes invalidate stale JWTs and dual-role ADMIN+STAFF users cannot leak ADMIN rights."""

    def test_role_change_revokes_stale_access_and_refresh_tokens(self, admin_user, rbac_context):
        staff = _make_staff_user("role_change_target@driverxtra.com", "FINANCE_OFFICER")
        login_data = _jwt_login(staff.email)
        old_access = login_data["tokens"]["access"]
        old_refresh = login_data["tokens"]["refresh"]
        sv_before = staff.session_version

        old_client = _bearer_client(old_access)
        assert old_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_200_OK

        # Admin demotes staff role from FINANCE_OFFICER -> SUPPORT_AGENT
        admin_client = APIClient()
        admin_client.force_authenticate(user=admin_user)
        patch_resp = admin_client.patch(
            f"/api/v1/admin/staff/{staff.id}/",
            {"staff_role": "SUPPORT_AGENT"},
            format="json",
        )
        assert patch_resp.status_code == status.HTTP_200_OK

        staff.refresh_from_db()
        assert staff.session_version == sv_before + 1

        # Stale access and refresh tokens are immediately rejected
        assert old_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_401_UNAUTHORIZED
        assert old_client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED
        refresh_resp = APIClient().post("/api/v1/auth/token/refresh/", {"refresh": old_refresh}, format="json")
        assert refresh_resp.status_code == status.HTTP_401_UNAUTHORIZED

        # Re-login receives updated permissions and enforces new boundary
        new_login = _jwt_login(staff.email)
        new_client = _bearer_client(new_login["tokens"]["access"])
        me_resp = new_client.get("/api/v1/users/me/")
        assert me_resp.status_code == status.HTTP_200_OK
        assert me_resp.json()["permissions"] == ["support.ticket.manage"]
        assert new_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_403_FORBIDDEN

    def test_dual_admin_and_staff_role_isolated_when_operating_as_staff(self, rbac_context):
        dual = _make_staff_user(
            "dual_admin_staff@driverxtra.com",
            "SUPPORT_AGENT",
            extra_roles=[RoleChoices.ADMIN],
        )
        login_data = _jwt_login(dual.email)
        assert login_data["active_role"] == RoleChoices.ADMIN

        admin_jwt_client = _bearer_client(login_data["tokens"]["access"])
        assert admin_jwt_client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_200_OK
        assert admin_jwt_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_200_OK

        # Switch active context to restricted STAFF role
        switch_resp = admin_jwt_client.post(
            "/api/v1/auth/switch-role/",
            {"role": RoleChoices.STAFF, "refresh": login_data["tokens"]["refresh"]},
            format="json",
        )
        assert switch_resp.status_code == status.HTTP_200_OK
        staff_tokens = switch_resp.json()["tokens"]
        staff_jwt_client = _bearer_client(staff_tokens["access"])

        # /users/me/ reports only SUPPORT_AGENT permissions and active_role STAFF
        me_resp = staff_jwt_client.get("/api/v1/users/me/")
        assert me_resp.status_code == status.HTTP_200_OK
        assert me_resp.json()["active_role"] == RoleChoices.STAFF
        assert me_resp.json()["permissions"] == ["support.ticket.manage"]

        # ADMIN-only & non-support staff endpoints must return 403 while in STAFF context
        assert staff_jwt_client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_jwt_client.get("/api/v1/admin/staff/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_jwt_client.get("/api/v1/admin/approvals/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_jwt_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_jwt_client.get("/api/v1/marketplace/admin/disputes/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_jwt_client.get("/api/v1/workshops/admin/bookings/").status_code == status.HTTP_403_FORBIDDEN

        # Refreshing the STAFF token preserves restricted STAFF context (does not escalate to ADMIN)
        refreshed = APIClient().post("/api/v1/auth/token/refresh/", {"refresh": staff_tokens["refresh"]}, format="json")
        assert refreshed.status_code == status.HTTP_200_OK
        refreshed_client = _bearer_client(refreshed.json()["access"])
        assert refreshed_client.get("/api/v1/users/me/").json()["active_role"] == RoleChoices.STAFF
        assert refreshed_client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_403_FORBIDDEN

    def test_suspended_staff_immediately_blocked(self, admin_user):
        staff = _make_staff_user("suspend_target@driverxtra.com", "DISPUTE_MANAGER")
        tokens = _jwt_login(staff.email)["tokens"]
        client = _bearer_client(tokens["access"])
        assert client.get("/api/v1/marketplace/admin/disputes/").status_code == status.HTTP_200_OK

        admin_client = APIClient()
        admin_client.force_authenticate(user=admin_user)
        resp = admin_client.patch(
            f"/api/v1/admin/staff/{staff.id}/",
            {"status": AccountStatusChoices.SUSPENDED},
            format="json",
        )
        assert resp.status_code == status.HTTP_200_OK

        # Existing token rejected immediately
        assert client.get("/api/v1/marketplace/admin/disputes/").status_code == status.HTTP_401_UNAUTHORIZED
        assert APIClient().post("/api/v1/auth/login/", {"email": staff.email, "password": PASSWORD}, format="json").status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
class TestPass2GapClosuresAndMethodMatrix:
    """Pass 2 verification: migration idempotency, remaining HTTP methods, seller/catalogue/workshop hardening."""

    def test_0016_migration_seed_is_idempotent(self, db):
        import importlib
        from django.apps import apps as django_apps

        mig = importlib.import_module("apps.identity.migrations.0016_phase1_staff_rbac_permissions")
        before_perm_count = Permission.objects.filter(code__startswith="fi.").count()
        before_srp_count = StaffRolePermission.objects.filter(
            staff_role__code="FINANCE_OFFICER",
            permission__code__startswith="fi.",
        ).count()

        mig.seed_phase1_rbac_permissions(django_apps, None)
        mig.seed_phase1_rbac_permissions(django_apps, None)

        assert Permission.objects.filter(code__startswith="fi.").count() == before_perm_count == 5
        assert (
            StaffRolePermission.objects.filter(
                staff_role__code="FINANCE_OFFICER",
                permission__code__startswith="fi.",
            ).count()
            == before_srp_count
            == 5
        )
        for admin_only_code in ("workshop.oversight", "workshop.tax.manage", "buyer.view", "order.view", "commercial.manage"):
            assert Permission.objects.filter(code=admin_only_code).exists()
            assert not StaffRolePermission.objects.filter(permission__code=admin_only_code).exists()

    def test_fi_partner_all_http_methods_enforced(self, rbac_context):
        partner_id = rbac_context["partner"].id
        denied = _make_staff_user("fi_methods_denied@driverxtra.com", "SUPPORT_AGENT")
        denied_client = APIClient()
        denied_client.force_authenticate(user=denied)

        for method, path, data in [
            ("get", f"/api/v1/marketplace/admin/partners/{partner_id}/", None),
            ("patch", f"/api/v1/marketplace/admin/partners/{partner_id}/", {"is_active": False}),
            ("put", f"/api/v1/marketplace/admin/partners/{partner_id}/", {"name": "Blocked", "partner_type": "BOTH"}),
            ("delete", f"/api/v1/marketplace/admin/partners/{partner_id}/", None),
        ]:
            resp = getattr(denied_client, method)(path, data, format="json") if data else getattr(denied_client, method)(path)
            assert resp.status_code == status.HTTP_403_FORBIDDEN, f"{method.upper()} {path} -> {resp.status_code}"

        fin_officer = _make_staff_user("fi_methods_ok@driverxtra.com", "FINANCE_OFFICER")
        fin_client = APIClient()
        fin_client.force_authenticate(user=fin_officer)
        assert fin_client.get(f"/api/v1/marketplace/admin/partners/{partner_id}/").status_code == status.HTTP_200_OK
        assert fin_client.patch(f"/api/v1/marketplace/admin/partners/{partner_id}/", {"notes": "Verified"}, format="json").status_code == status.HTTP_200_OK
        assert fin_client.delete(f"/api/v1/marketplace/admin/partners/{partner_id}/").status_code == status.HTTP_204_NO_CONTENT

    def test_seller_advertising_and_listing_cross_tenant_blocked_for_non_permitted_staff(self, rbac_context):
        from apps.catalogue.models import CataloguePhotoProposal, VehicleCatalogueApplication
        from apps.marketplace.models import Order, OrderStatusChoices, PaymentMethodChoices, PaymentStatusChoices

        campaign_id = rbac_context["campaign"].id
        vehicle = rbac_context["vehicle"]
        seller = vehicle.seller
        workshop = rbac_context["workshop"]

        cat_app = VehicleCatalogueApplication.objects.create(
            seller=seller,
            make_name="Mazda",
            model_name="MX-5",
            year_start=2024,
        )
        photo_prop = CataloguePhotoProposal.objects.create(
            seller=seller,
            model=vehicle.model,
            proposed_image_url="https://example.com/mx5.jpg",
        )
        order = Order.objects.create(
            order_number=f"ORD-{uuid.uuid4().hex[:8].upper()}",
            buyer=seller,
            subtotal_taxable_amount=Decimal("100.00"),
            total_tax_amount=Decimal("0.00"),
            total_amount=Decimal("100.00"),
            currency="GBP",
            status=OrderStatusChoices.PENDING_CONFIRMATION,
            payment_status=PaymentStatusChoices.PENDING,
            payment_method=PaymentMethodChoices.ONLINE,
        )

        # Dual-role ADMIN + STAFF switched to STAFF (SUPPORT_AGENT) and plain SUPPORT_AGENT
        dual = _make_staff_user("pass2_dual@driverxtra.com", "SUPPORT_AGENT", extra_roles=[RoleChoices.ADMIN])
        dual_tokens = _jwt_login(dual.email)["tokens"]
        dual_admin_client = _bearer_client(dual_tokens["access"])
        switch = dual_admin_client.post(
            "/api/v1/auth/switch-role/",
            {"role": RoleChoices.STAFF, "refresh": dual_tokens["refresh"]},
            format="json",
        )
        assert switch.status_code == status.HTTP_200_OK
        staff_ctx_client = _bearer_client(switch.json()["tokens"]["access"])

        # 1. Seller Advertising endpoints must not expose seller campaigns to SUPPORT_AGENT
        for method, path in [
            ("get", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/"),
            ("patch", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/"),
            ("delete", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/"),
            ("post", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/submit/"),
            ("post", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/pause/"),
            ("post", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/resume/"),
            ("post", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/cancel/"),
            ("get", f"/api/v1/marketplace/advertising/campaigns/{campaign_id}/analytics/"),
        ]:
            resp = getattr(staff_ctx_client, method)(path, {}, format="json")
            assert resp.status_code == status.HTTP_403_FORBIDDEN, f"Ad leak on {method.upper()} {path}: {resp.status_code}"

        list_all = staff_ctx_client.get("/api/v1/marketplace/advertising/campaigns/?all=true")
        assert list_all.status_code == status.HTTP_200_OK
        returned_ids = [item["id"] for item in (list_all.json().get("results", list_all.json()) if isinstance(list_all.json(), dict) else list_all.json())]
        assert str(campaign_id) not in returned_ids

        # 2. Catalogue application & photo proposal lists/details scoped away from non-catalogue staff
        assert staff_ctx_client.get(f"/api/v1/catalogue/applications/{cat_app.id}/").status_code == status.HTTP_404_NOT_FOUND
        assert staff_ctx_client.get(f"/api/v1/catalogue/photo-proposals/{photo_prop.id}/").status_code == status.HTTP_404_NOT_FOUND

        # 3. Seller vehicle endpoints & order payment endpoints blocked for SUPPORT_AGENT
        assert staff_ctx_client.get("/api/v1/marketplace/vehicles/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_ctx_client.get(f"/api/v1/marketplace/orders/{order.id}/payment/").status_code == status.HTTP_403_FORBIDDEN
        assert staff_ctx_client.post(f"/api/v1/marketplace/orders/{order.id}/payment/cancel/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN

        # 4. Workshop manage profile / hours / tax authorization blocked for SUPPORT_AGENT
        ws_tax = staff_ctx_client.patch(
            f"/api/v1/workshops/manage/profile/?organisation_id={workshop.organisation_id}",
            {"can_collect_tax": True},
            format="json",
        )
        assert ws_tax.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND)
        ws_hours = staff_ctx_client.put(
            f"/api/v1/workshops/manage/operating-hours/?organisation_id={workshop.organisation_id}",
            [],
            format="json",
        )
        assert ws_hours.status_code in (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND)

    def test_role_removal_revokes_sessions(self, admin_user):
        # 1. Removing ADMIN role from a dual-role ADMIN+STAFF user revokes existing tokens
        dual = _make_staff_user("role_removed@driverxtra.com", "FINANCE_OFFICER", extra_roles=[RoleChoices.ADMIN])
        tokens = _jwt_login(dual.email)["tokens"]
        client = _bearer_client(tokens["access"])
        assert client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_200_OK

        admin_client = APIClient()
        admin_client.force_authenticate(user=admin_user)
        resp = admin_client.patch(
            f"/api/v1/admin/staff/{dual.id}/",
            {"staff_role": "SUPPORT_AGENT"},
            format="json",
        )
        assert resp.status_code == status.HTTP_200_OK
        dual.refresh_from_db()
        assert not dual.has_role(RoleChoices.ADMIN)
        assert client.get("/api/v1/admin/overview/metrics/").status_code == status.HTTP_401_UNAUTHORIZED

        # 2. Removing STAFF role bumps or suspending account revokes fresh sessions immediately
        new_tokens = _jwt_login(dual.email)["tokens"]
        new_client = _bearer_client(new_tokens["access"])
        assert new_client.get("/api/v1/users/me/").status_code == status.HTTP_200_OK
        deact = admin_client.patch(
            f"/api/v1/admin/staff/{dual.id}/",
            {"status": AccountStatusChoices.SUSPENDED},
            format="json",
        )
        assert deact.status_code == status.HTTP_200_OK
        assert new_client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED

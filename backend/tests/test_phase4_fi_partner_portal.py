"""Comprehensive Phase 4 verification suite: External F&I Partner Portal (Phases 4.1-4.5).

Covers:
1. Role & registration isolation (FI_PARTNER cannot self-register, excluded from staff/admin, dual-role downgrade, org creation/member guards).
2. Partner portal access gating (portal_enabled=False, SUSPENDED, is_active=False, revoked membership, session_version invalidation).
3. Partner onboarding applications (submit, duplicate prevention, self-approval guard, RBAC enforcement, approve/reject idempotency).
4. Invite lifecycle (hashed storage, expiry, revocation, single-use replay prevention, email mismatch, password-overwrite protection).
5. Multi-partner tenant isolation (unreferred enquiries invisible, Partner A vs Partner B strict 404/isolation).
6. Referral workflow (accept -> IN_PROGRESS, decline -> REJECTED, status updates, overdue SLA dashboard metrics).
7. PII masking (share_contact_with_partner consent toggle), internal notes hiding, and VisibilityScope filtering.
8. Quote versioning, validation, superseding, expired-quote guard, self-approval block, and staff approval before buyer visibility.
"""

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
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    InsuranceTypeChoices,
    ListingStatusChoices,
    PartnerApplication,
    PartnerApplicationStatusChoices,
    PartnerApprovalStatusChoices,
    PartnerInviteToken,
    PartnerQuoteReviewStatusChoices,
    PartnerQuoteSubmission,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
    VehicleUsageChoices,
)
from apps.marketplace.partner_portal_service import PartnerPortalService
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)


def _auth_client(user: User, active_role: str | None = None) -> APIClient:
    client = APIClient()
    refresh = RefreshToken.for_user(user)
    refresh['sv'] = getattr(user, 'session_version', 0)
    if active_role:
        refresh['active_role'] = active_role
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {refresh.access_token}")
    return client


@pytest.fixture
def phase4_env(db):
    buyer = User.objects.create_user(
        email="p4_buyer@driverxtra.local",
        password="TestPassword123!",
        first_name="Alice",
        last_name="Buyer",
        phone_number="+447700900111",
        status=AccountStatusChoices.ACTIVE,
    )
    buyer.add_role(RoleChoices.BUYER)

    buyer_consent = User.objects.create_user(
        email="p4_buyer_consent@driverxtra.local",
        password="TestPassword123!",
        first_name="Bob",
        last_name="Consented",
        phone_number="+447700900222",
        status=AccountStatusChoices.ACTIVE,
    )
    buyer_consent.add_role(RoleChoices.BUYER)

    seller = User.objects.create_user(
        email="p4_seller@driverxtra.local",
        password="TestPassword123!",
        first_name="Sam",
        last_name="Seller",
        status=AccountStatusChoices.ACTIVE,
    )
    seller.add_role(RoleChoices.SELLER)

    finance_officer = User.objects.create_user(
        email="p4_fi_officer@driverxtra.local",
        password="TestPassword123!",
        first_name="Fiona",
        last_name="Officer",
        status=AccountStatusChoices.ACTIVE,
        is_staff=True,
    )
    finance_officer.add_role(RoleChoices.STAFF)
    fi_role, _ = StaffRole.objects.get_or_create(
        code=StaffRoleChoices.FINANCE_OFFICER,
        defaults={'name': 'Finance Officer'},
    )
    StaffProfile.objects.get_or_create(
        user=finance_officer,
        defaults={'staff_role': fi_role, 'department': 'F&I'},
    )

    support_agent = User.objects.create_user(
        email="p4_support@driverxtra.local",
        password="TestPassword123!",
        first_name="Suzy",
        last_name="Support",
        status=AccountStatusChoices.ACTIVE,
        is_staff=True,
    )
    support_agent.add_role(RoleChoices.STAFF)
    sup_role, _ = StaffRole.objects.get_or_create(
        code=StaffRoleChoices.SUPPORT_AGENT,
        defaults={'name': 'Support Agent'},
    )
    StaffProfile.objects.get_or_create(
        user=support_agent,
        defaults={'staff_role': sup_role, 'department': 'Support'},
    )

    admin_user = User.objects.create_user(
        email="p4_admin@driverxtra.local",
        password="TestPassword123!",
        first_name="Ada",
        last_name="Admin",
        status=AccountStatusChoices.ACTIVE,
        is_staff=True,
        is_superuser=True,
    )
    admin_user.add_role(RoleChoices.ADMIN)

    seller_org = Organisation.objects.create(
        name="Phase4 Motors Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller,
        is_active=True,
    )
    make = VehicleMake.objects.create(name="P4Make")
    model = VehicleModel.objects.create(make=make, name="P4Model", year_start=2021)
    listing = VehicleListing.objects.create(
        seller=seller,
        organisation=seller_org,
        make=make,
        model=model,
        year=2023,
        title="2023 P4Make P4Model Hybrid",
        price=Decimal("24000.00"),
        currency="GBP",
        mileage=5000,
        vin="WBA00000000P4T001",
        status=ListingStatusChoices.APPROVED,
    )

    # Partner A (APPROVED + portal_enabled) & Partner B (APPROVED + portal_enabled)
    org_a = Organisation.objects.create(
        name="Alpha Auto Finance",
        type=OrganisationTypeChoices.FI_PARTNER,
        country="GB",
    )
    partner_a = FinanceInsurancePartner.objects.create(
        name="Alpha Auto Finance",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        organisation=org_a,
        contact_name="Alpha Contact",
        contact_email="alpha@partner.local",
        supported_countries=["GB", "IN"],
        supported_products=["HP", "PCP", "COMPREHENSIVE"],
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
        portal_enabled=True,
        sla_response_hours=24,
    )
    user_a = User.objects.create_user(
        email="owner@alpha.local",
        password="TestPassword123!",
        first_name="Alpha",
        last_name="Owner",
        status=AccountStatusChoices.ACTIVE,
    )
    user_a.add_role(RoleChoices.FI_PARTNER)
    OrganisationMembership.objects.create(
        organisation=org_a,
        user=user_a,
        role=OrganisationRoleChoices.OWNER,
        is_active=True,
    )

    member_a = User.objects.create_user(
        email="analyst@alpha.local",
        password="TestPassword123!",
        first_name="Alpha",
        last_name="Analyst",
        status=AccountStatusChoices.ACTIVE,
    )
    member_a.add_role(RoleChoices.FI_PARTNER)
    OrganisationMembership.objects.create(
        organisation=org_a,
        user=member_a,
        role=OrganisationRoleChoices.ANALYST,
        is_active=True,
    )

    org_b = Organisation.objects.create(
        name="Beta Insure & Loans",
        type=OrganisationTypeChoices.FI_PARTNER,
        country="GB",
    )
    partner_b = FinanceInsurancePartner.objects.create(
        name="Beta Insure & Loans",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        organisation=org_b,
        contact_name="Beta Contact",
        contact_email="beta@partner.local",
        supported_countries=["GB"],
        supported_products=["HP", "COMPREHENSIVE"],
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
        portal_enabled=True,
        sla_response_hours=48,
    )
    user_b = User.objects.create_user(
        email="owner@beta.local",
        password="TestPassword123!",
        first_name="Beta",
        last_name="Owner",
        status=AccountStatusChoices.ACTIVE,
    )
    user_b.add_role(RoleChoices.FI_PARTNER)
    OrganisationMembership.objects.create(
        organisation=org_b,
        user=user_b,
        role=OrganisationRoleChoices.OWNER,
        is_active=True,
    )

    return {
        'buyer': buyer,
        'buyer_consent': buyer_consent,
        'seller': seller,
        'finance_officer': finance_officer,
        'support_agent': support_agent,
        'admin_user': admin_user,
        'listing': listing,
        'org_a': org_a,
        'partner_a': partner_a,
        'user_a': user_a,
        'member_a': member_a,
        'org_b': org_b,
        'partner_b': partner_b,
        'user_b': user_b,
    }


@pytest.mark.django_db
class TestPhase4RoleAndTenantIsolation:
    def test_public_registration_rejects_fi_partner_role(self, phase4_env):
        client = APIClient()
        for restricted_role in (RoleChoices.FI_PARTNER, 'PARTNER'):
            resp = client.post(
                "/api/v1/auth/register/",
                {
                    "email": f"selfreg_{restricted_role.lower()}@example.com",
                    "password": "StrongPassword123!",
                    "first_name": "Bad",
                    "last_name": "Actor",
                    "roles": [restricted_role],
                },
                format="json",
            )
            assert resp.status_code == status.HTTP_400_BAD_REQUEST
            resp_single = client.post(
                "/api/v1/auth/register/",
                {
                    "email": f"selfreg_single_{restricted_role.lower()}@example.com",
                    "password": "StrongPassword123!",
                    "first_name": "Bad",
                    "last_name": "Actor",
                    "role": restricted_role,
                },
                format="json",
            )
            assert resp_single.status_code == status.HTTP_400_BAD_REQUEST

    def test_fi_partner_user_flags_and_internal_endpoints_blocked(self, phase4_env):
        user_a = phase4_env['user_a']
        assert user_a.is_platform_staff is False
        assert user_a.is_effective_admin is False

        client = _auth_client(user_a, RoleChoices.FI_PARTNER)
        assert client.get("/api/v1/marketplace/admin/fi/metrics/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/marketplace/admin/partners/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/marketplace/admin/fi/quotes/").status_code == status.HTTP_403_FORBIDDEN
        assert client.get("/api/v1/marketplace/finance-enquiries/").status_code == status.HTTP_403_FORBIDDEN

    def test_dual_role_admin_switched_to_fi_partner_cannot_access_admin_endpoints(self, phase4_env):
        admin = phase4_env['admin_user']
        admin.add_role(RoleChoices.FI_PARTNER)
        OrganisationMembership.objects.create(
            organisation=phase4_env['org_a'],
            user=admin,
            role=OrganisationRoleChoices.ADMIN,
            is_active=True,
        )
        downgraded_client = _auth_client(admin, RoleChoices.FI_PARTNER)
        assert downgraded_client.get("/api/v1/marketplace/admin/fi/metrics/").status_code == status.HTTP_403_FORBIDDEN
        assert downgraded_client.get("/api/v1/marketplace/partner/dashboard/").status_code == status.HTTP_200_OK

    def test_non_admin_cannot_create_fi_partner_organisation_or_add_members(self, phase4_env):
        buyer_client = _auth_client(phase4_env['buyer'], RoleChoices.BUYER)
        resp = buyer_client.post(
            "/api/v1/organisations/",
            {"name": "Rogue Partner Org", "type": OrganisationTypeChoices.FI_PARTNER, "country": "GB"},
            format="json",
        )
        assert resp.status_code in (status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN)

        partner_admin_client = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        resp_member = partner_admin_client.post(
            f"/api/v1/organisations/{phase4_env['org_a'].id}/members/",
            {"user": str(phase4_env['buyer'].id), "role": OrganisationRoleChoices.ADMIN},
            format="json",
        )
        assert resp_member.status_code == status.HTTP_403_FORBIDDEN

    def test_portal_disabled_and_suspended_partner_blocked_and_sessions_revoked(self, phase4_env):
        partner_a = phase4_env['partner_a']
        user_a = phase4_env['user_a']
        fo_client = _auth_client(phase4_env['finance_officer'], RoleChoices.STAFF)
        client = _auth_client(user_a, RoleChoices.FI_PARTNER)
        assert client.get("/api/v1/marketplace/partner/dashboard/").status_code == status.HTTP_200_OK

        assert (
            fo_client.post(
                f"/api/v1/marketplace/admin/partners/{partner_a.id}/portal-access/",
                {"action": "disable_portal"},
                format="json",
            ).status_code == status.HTTP_200_OK
        )
        assert client.get("/api/v1/marketplace/partner/dashboard/").status_code == status.HTTP_403_FORBIDDEN

        assert (
            fo_client.post(
                f"/api/v1/marketplace/admin/partners/{partner_a.id}/portal-access/",
                {"action": "enable_portal"},
                format="json",
            ).status_code == status.HTTP_200_OK
        )
        assert client.get("/api/v1/marketplace/partner/dashboard/").status_code == status.HTTP_200_OK

        # Suspend bumps session_version -> stale JWT immediately invalid (401 or 403)
        PartnerPortalService.set_partner_suspension(
            partner=partner_a,
            actor_user=phase4_env['finance_officer'],
            suspend=True,
            reason="Compliance hold",
        )
        resp = client.get("/api/v1/marketplace/partner/dashboard/")
        assert resp.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)

        # Fresh token after suspend still blocked by IsApprovedFIPartner (403)
        user_a.refresh_from_db()
        fresh_client = _auth_client(user_a, RoleChoices.FI_PARTNER)
        assert fresh_client.get("/api/v1/marketplace/partner/dashboard/").status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
class TestPhase4OnboardingAndInvites:
    def test_application_submit_duplicate_self_approval_and_staff_approve_flow(self, phase4_env):
        buyer = phase4_env['buyer']
        buyer_client = _auth_client(buyer, RoleChoices.BUYER)

        payload = {
            "company_name": "Summit Auto Finance",
            "company_registration_number": "UK-99887766",
            "partner_type": FinanceInsurancePartnerTypeChoices.FINANCE,
            "contact_name": "Alice Applicant",
            "contact_email": "ops@summitfinance.local",
            "supported_countries": ["GB"],
            "supported_products": ["HP", "PCP"],
            "regulator_license_number": "FCA-776655",
        }
        r1 = buyer_client.post("/api/v1/marketplace/partner-applications/", payload, format="json")
        assert r1.status_code == status.HTTP_201_CREATED
        app_id = r1.data['application']['id']

        # Duplicate pending application blocked
        r_dup = buyer_client.post("/api/v1/marketplace/partner-applications/", payload, format="json")
        assert r_dup.status_code == status.HTTP_400_BAD_REQUEST

        # Support agent lacks fi.partner.manage
        sup_client = _auth_client(phase4_env['support_agent'], RoleChoices.STAFF)
        assert (
            sup_client.post(f"/api/v1/marketplace/admin/partner-applications/{app_id}/approve/", {}, format="json")
            .status_code == status.HTTP_403_FORBIDDEN
        )

        # Self-approval guard even if applicant somehow gained staff perms
        app_obj = PartnerApplication.objects.get(id=app_id)
        with pytest.raises(Exception):
            PartnerPortalService.approve_partner_application(
                application=app_obj,
                staff_user=buyer,
            )

        # Finance Officer approves
        fo_client = _auth_client(phase4_env['finance_officer'], RoleChoices.STAFF)
        r_app = fo_client.post(
            f"/api/v1/marketplace/admin/partner-applications/{app_id}/approve/",
            {"sla_response_hours": 12, "enable_portal": True},
            format="json",
        )
        assert r_app.status_code == status.HTTP_200_OK
        partner_id = r_app.data['partner']['id']
        created_partner = FinanceInsurancePartner.objects.get(id=partner_id)
        assert created_partner.approval_status == PartnerApprovalStatusChoices.APPROVED
        assert created_partner.portal_enabled is True
        assert created_partner.organisation is not None
        assert created_partner.organisation.type == OrganisationTypeChoices.FI_PARTNER

    def test_invite_token_hashing_expiry_revocation_replay_and_password_safety(self, phase4_env, settings):
        fo_client = _auth_client(phase4_env['finance_officer'], RoleChoices.STAFF)
        partner_a = phase4_env['partner_a']

        # When DEBUG=False (production), raw invite_token must NOT be leaked in HTTP response
        settings.DEBUG = False
        r_prod = fo_client.post(
            f"/api/v1/marketplace/admin/partners/{partner_a.id}/invites/",
            {"invited_email": "prodcheck@alpha.local", "intended_org_role": OrganisationRoleChoices.MEMBER},
            format="json",
        )
        assert r_prod.status_code == status.HTTP_201_CREATED
        assert 'invite_token' not in r_prod.data

        # Staff creates single-use invite with DEBUG=True for token capture
        settings.DEBUG = True
        r_inv = fo_client.post(
            f"/api/v1/marketplace/admin/partners/{partner_a.id}/invites/",
            {"invited_email": "newpartneruser@alpha.local", "intended_org_role": OrganisationRoleChoices.ADMIN},
            format="json",
        )
        assert r_inv.status_code == status.HTTP_201_CREATED
        raw_token = r_inv.data['invite_token']
        invite_id = r_inv.data['invitation']['id']
        invite_row = PartnerInviteToken.objects.get(id=invite_id)
        assert invite_row.token_hash != raw_token
        assert len(invite_row.token_hash) == 64

        anon = APIClient()
        # Logged-in user with a different email cannot redeem someone else's invite
        other_buyer_client = _auth_client(phase4_env['buyer'], RoleChoices.BUYER)
        assert (
            other_buyer_client.post(
                "/api/v1/auth/partner/accept-invite/",
                {"token": raw_token, "current_password": "TestPassword123!"},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )

        # Valid acceptance creates user + FI_PARTNER role + org membership
        r_ok = anon.post(
            "/api/v1/auth/partner/accept-invite/",
            {
                "token": raw_token,
                "new_password": "StrongPassword123!",
                "first_name": "New",
                "last_name": "Partner",
            },
            format="json",
        )
        assert r_ok.status_code == status.HTTP_200_OK
        new_user = User.objects.get(email="newpartneruser@alpha.local")
        assert new_user.has_role(RoleChoices.FI_PARTNER)
        assert OrganisationMembership.objects.filter(
            organisation=partner_a.organisation, user=new_user, is_active=True
        ).exists()

        # Replay of consumed token rejected
        assert (
            anon.post(
                "/api/v1/auth/partner/accept-invite/",
                {"token": raw_token, "new_password": "OtherPassword123!"},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )

        # Invite targeting existing password-initialized user cannot overwrite password unauthenticated
        r_inv_existing = fo_client.post(
            f"/api/v1/marketplace/admin/partners/{partner_a.id}/invites/",
            {"invited_email": phase4_env['buyer'].email, "intended_org_role": OrganisationRoleChoices.MEMBER},
            format="json",
        )
        assert r_inv_existing.status_code == status.HTTP_201_CREATED
        r_takeover = anon.post(
            "/api/v1/auth/partner/accept-invite/",
            {
                "token": r_inv_existing.data['invite_token'],
                "new_password": "HackedPassword123!",
            },
            format="json",
        )
        assert r_takeover.status_code in (status.HTTP_400_BAD_REQUEST, status.HTTP_403_FORBIDDEN)
        phase4_env['buyer'].refresh_from_db()
        assert phase4_env['buyer'].check_password("TestPassword123!")

        # Expired invite rejected
        expired_tok, expired_raw = PartnerPortalService.create_partner_invitation(
            partner=partner_a,
            invited_email="expired@alpha.local",
            intended_org_role=OrganisationRoleChoices.MEMBER,
            actor_user=phase4_env['finance_officer'],
            allow_owner_role=True,
        )
        PartnerInviteToken.objects.filter(id=expired_tok.id).update(
            expires_at=timezone.now() - timedelta(hours=1)
        )
        assert (
            anon.post(
                "/api/v1/auth/partner/accept-invite/",
                {"token": expired_raw, "new_password": "StrongPassword123!"},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )

        # Revoked invite rejected
        rev_tok, rev_raw = PartnerPortalService.create_partner_invitation(
            partner=partner_a,
            invited_email="revoked@alpha.local",
            intended_org_role=OrganisationRoleChoices.MEMBER,
            actor_user=phase4_env['finance_officer'],
            allow_owner_role=True,
        )
        assert fo_client.post(f"/api/v1/marketplace/admin/partners/invites/{rev_tok.id}/revoke/").status_code == status.HTTP_200_OK
        assert (
            anon.post(
                "/api/v1/auth/partner/accept-invite/",
                {"token": rev_raw, "new_password": "StrongPassword123!"},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )

    def test_partner_member_revocation_invalidates_jwt_and_removes_role(self, phase4_env):
        owner_client = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        analyst_client = _auth_client(phase4_env['member_a'], RoleChoices.FI_PARTNER)
        assert analyst_client.get("/api/v1/marketplace/partner/dashboard/").status_code == status.HTTP_200_OK

        # Analyst cannot manage team
        assert analyst_client.get("/api/v1/marketplace/partner/team/").status_code == status.HTTP_403_FORBIDDEN

        # Owner revokes Analyst
        r_rev = owner_client.post(
            f"/api/v1/marketplace/partner/team/{phase4_env['member_a'].id}/revoke/",
            {"reason": "Left company"},
            format="json",
        )
        assert r_rev.status_code == status.HTTP_200_OK
        phase4_env['member_a'].refresh_from_db()
        assert not phase4_env['member_a'].has_role(RoleChoices.FI_PARTNER)

        # Old JWT rejected immediately via session_version bump
        resp = analyst_client.get("/api/v1/marketplace/partner/dashboard/")
        assert resp.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN)


@pytest.mark.django_db
class TestPhase4ReferralIsolationPIIAndQuoteWorkflow:
    def _create_referred_finance_enquiry(self, env, *, buyer, share_contact=False, refer=True):
        enq = FinanceInsuranceService.create_finance_enquiry(
            buyer=buyer,
            listing=env['listing'],
            requested_loan_amount=Decimal("18000.00"),
            loan_tenure_months=36,
            down_payment_amount=Decimal("6000.00"),
            employment_status="FULL_TIME",
            annual_income_range="£50k-£75k",
            buyer_phone=buyer.phone_number,
            buyer_notes="Interested in HP terms",
            share_contact_with_partner=share_contact,
        )
        FinanceInsuranceService.assign_partner(
            enquiry=enq,
            partner=env['partner_a'],
            staff_user=env['finance_officer'],
            notes="Assign Alpha",
        )
        if refer:
            FinanceInsuranceService.refer_to_partner(
                enquiry=enq,
                staff_user=env['finance_officer'],
                notes="Dispatch to Alpha",
            )
            enq.refresh_from_db()
        return enq

    def test_unreferred_and_cross_partner_isolation_and_pii_masking(self, phase4_env):
        # Assigned but NOT referred yet -> invisible to Partner A
        unreferred = self._create_referred_finance_enquiry(phase4_env, buyer=phase4_env['buyer'], refer=False)
        client_a = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        client_b = _auth_client(phase4_env['user_b'], RoleChoices.FI_PARTNER)

        list_a = client_a.get("/api/v1/marketplace/partner/enquiries/")
        assert list_a.status_code == status.HTTP_200_OK
        assert list_a.data['count'] == 0
        assert client_a.get(f"/api/v1/marketplace/partner/enquiries/finance/{unreferred.id}/").status_code == status.HTTP_404_NOT_FOUND

        # Refer unreferred enquiry with share_contact=False
        FinanceInsuranceService.refer_to_partner(enquiry=unreferred, staff_user=phase4_env['finance_officer'])
        unreferred.staff_internal_notes = "TOP SECRET STAFF MARGIN NOTE"
        unreferred.save(update_fields=['staff_internal_notes'])
        EnquiryReferralActivity.objects.create(
            finance_enquiry=unreferred,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.INTERNAL_NOTE_ADDED,
            actor=phase4_env['finance_officer'],
            notes="STAFF_ONLY internal underwriting check",
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.STAFF_ONLY,
        )

        # Partner B cannot see or mutate Partner A's referral
        list_b = client_b.get("/api/v1/marketplace/partner/enquiries/")
        assert list_b.data['count'] == 0
        assert client_b.get(f"/api/v1/marketplace/partner/enquiries/finance/{unreferred.id}/").status_code == status.HTTP_404_NOT_FOUND
        assert client_b.post(f"/api/v1/marketplace/partner/enquiries/finance/{unreferred.id}/accept/").status_code == status.HTTP_404_NOT_FOUND

        # Partner A sees referral, PII masked, internal notes & STAFF_ONLY activities excluded
        detail_a = client_a.get(f"/api/v1/marketplace/partner/enquiries/finance/{unreferred.id}/")
        assert detail_a.status_code == status.HTTP_200_OK
        assert detail_a.data['share_contact_with_partner'] is False
        assert phase4_env['buyer'].email not in str(detail_a.data)
        assert phase4_env['buyer'].phone_number not in str(detail_a.data)
        assert "TOP SECRET STAFF MARGIN NOTE" not in str(detail_a.data)
        assert "STAFF_ONLY internal underwriting check" not in str(detail_a.data)

        # Enquiry with share_contact=True exposes email & phone to assigned Partner A, still hides STAFF_ONLY notes
        consented = self._create_referred_finance_enquiry(
            phase4_env, buyer=phase4_env['buyer_consent'], share_contact=True, refer=True
        )
        detail_consented = client_a.get(f"/api/v1/marketplace/partner/enquiries/finance/{consented.id}/")
        assert detail_consented.status_code == status.HTTP_200_OK
        assert detail_consented.data['buyer_email'] == phase4_env['buyer_consent'].email
        assert detail_consented.data['buyer_phone'] == phase4_env['buyer_consent'].phone_number

    def test_full_quote_versioning_validation_and_staff_approval_gate(self, phase4_env):
        enq = self._create_referred_finance_enquiry(phase4_env, buyer=phase4_env['buyer'], refer=True)
        client_a = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        fo_client = _auth_client(phase4_env['finance_officer'], RoleChoices.STAFF)
        buyer_client = _auth_client(phase4_env['buyer'], RoleChoices.BUYER)

        # Partner A accepts referral
        r_acc = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq.id}/accept/",
            {"notes": "Accepted by underwriting desk"},
            format="json",
        )
        assert r_acc.status_code == status.HTTP_200_OK
        assert r_acc.data['enquiry']['status'] == EnquiryStatusChoices.IN_PROGRESS

        # Partner A updates progress
        r_prog = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq.id}/status/",
            {"new_status": EnquiryStatusChoices.IN_PROGRESS, "notes": "Awaiting proof of address"},
            format="json",
        )
        assert r_prog.status_code == status.HTTP_200_OK

        future_date = (timezone.localdate() + timedelta(days=21)).isoformat()
        past_date = (timezone.localdate() - timedelta(days=1)).isoformat()

        # Invalid negative amount / past validity rejected
        r_bad = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq.id}/quotes/",
            {
                "offered_loan_amount": "-100.00",
                "monthly_instalment": "420.00",
                "apr_percent": "7.90",
                "loan_term_months": 36,
                "valid_until": past_date,
            },
            format="json",
        )
        assert r_bad.status_code == status.HTTP_400_BAD_REQUEST

        # Partner submits v1 -> PENDING_STAFF_REVIEW, buyer approved_quote still None
        r_q1 = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq.id}/quotes/",
            {
                "external_reference": "ALPHA-Q1",
                "offered_loan_amount": "18000.00",
                "deposit_required": "6000.00",
                "interest_rate_percent": "6.50",
                "apr_percent": "7.90",
                "loan_term_months": 36,
                "monthly_instalment": "562.00",
                "valid_until": future_date,
            },
            format="json",
        )
        assert r_q1.status_code == status.HTTP_201_CREATED
        q1_id = r_q1.data['quote']['id']
        assert r_q1.data['quote']['version'] == 1
        assert r_q1.data['quote']['review_status'] == PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW

        buyer_view_before = buyer_client.get(f"/api/v1/marketplace/finance-enquiries/{enq.id}/")
        assert buyer_view_before.status_code == status.HTTP_200_OK
        assert buyer_view_before.data['approved_quote'] is None

        # Partner submits v2 -> v1 automatically marked SUPERSEDED
        r_q2 = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq.id}/quotes/",
            {
                "external_reference": "ALPHA-Q2",
                "offered_loan_amount": "18000.00",
                "deposit_required": "6000.00",
                "interest_rate_percent": "5.90",
                "apr_percent": "6.90",
                "loan_term_months": 36,
                "monthly_instalment": "548.00",
                "conditions": "Subject to income verification",
                "valid_until": future_date,
            },
            format="json",
        )
        assert r_q2.status_code == status.HTTP_201_CREATED
        q2_id = r_q2.data['quote']['id']
        assert r_q2.data['quote']['version'] == 2
        assert PartnerQuoteSubmission.objects.get(id=q1_id).review_status == PartnerQuoteReviewStatusChoices.SUPERSEDED

        # Non-authorized staff (support agent) blocked from quote review queue
        sup_client = _auth_client(phase4_env['support_agent'], RoleChoices.STAFF)
        assert sup_client.post(f"/api/v1/marketplace/admin/fi/quotes/{q2_id}/approve/").status_code == status.HTTP_403_FORBIDDEN

        # Rejecting v2 keeps approved_quote None for buyer
        assert (
            fo_client.post(
                f"/api/v1/marketplace/admin/fi/quotes/{q2_id}/reject/",
                {"review_notes": "APR rounding mismatch"},
                format="json",
            ).status_code == status.HTTP_200_OK
        )
        buyer_after_reject = buyer_client.get(f"/api/v1/marketplace/finance-enquiries/{enq.id}/")
        assert buyer_after_reject.data['approved_quote'] is None

        # Partner submits v3 -> Finance Officer approves -> buyer now sees approved_quote & status APPROVED
        r_q3 = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq.id}/quotes/",
            {
                "external_reference": "ALPHA-Q3",
                "offered_loan_amount": "18000.00",
                "deposit_required": "6000.00",
                "interest_rate_percent": "5.90",
                "apr_percent": "6.90",
                "loan_term_months": 36,
                "monthly_instalment": "548.50",
                "valid_until": future_date,
            },
            format="json",
        )
        assert r_q3.status_code == status.HTTP_201_CREATED
        q3_id = r_q3.data['quote']['id']

        r_approve = fo_client.post(
            f"/api/v1/marketplace/admin/fi/quotes/{q3_id}/approve/",
            {"review_notes": "Verified terms", "buyer_visible_remarks": "Verified Alpha Finance offer."},
            format="json",
        )
        assert r_approve.status_code == status.HTTP_200_OK
        assert r_approve.data['quote']['review_status'] == PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER

        buyer_after_approve = buyer_client.get(f"/api/v1/marketplace/finance-enquiries/{enq.id}/")
        assert buyer_after_approve.data['status'] == EnquiryStatusChoices.APPROVED
        assert buyer_after_approve.data['approved_quote'] is not None
        assert buyer_after_approve.data['approved_quote']['external_reference'] == "ALPHA-Q3"
        assert Decimal(buyer_after_approve.data['approved_quote']['monthly_instalment']) == Decimal("548.50")

    def test_insurance_quote_and_partner_decline_flow(self, phase4_env):
        ins_enq = FinanceInsuranceService.create_insurance_enquiry(
            buyer=phase4_env['buyer'],
            listing=phase4_env['listing'],
            insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
            vehicle_usage=VehicleUsageChoices.PERSONAL,
            estimated_annual_mileage=8000,
            coverage_start_date=timezone.localdate() + timedelta(days=7),
            driver_license_years=6,
            no_claims_bonus_years=4,
            buyer_phone=phase4_env['buyer'].phone_number,
        )
        FinanceInsuranceService.assign_partner(
            enquiry=ins_enq,
            partner=phase4_env['partner_a'],
            staff_user=phase4_env['finance_officer'],
        )
        FinanceInsuranceService.refer_to_partner(
            enquiry=ins_enq,
            staff_user=phase4_env['finance_officer'],
        )

        client_a = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        future_date = (timezone.localdate() + timedelta(days=14)).isoformat()

        r_ins_q = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/insurance/{ins_enq.id}/quotes/",
            {
                "external_reference": "BETA-INS-1",
                "insurer_name": "Alpha Underwriters UK",
                "annual_premium": "890.00",
                "monthly_premium": "78.00",
                "excess_amount": "250.00",
                "policy_term_months": 12,
                "valid_until": future_date,
            },
            format="json",
        )
        assert r_ins_q.status_code == status.HTTP_201_CREATED
        assert r_ins_q.data['quote']['insurer_name'] == "Alpha Underwriters UK"

        # Decline test on a second insurance enquiry
        ins_enq_2 = FinanceInsuranceService.create_insurance_enquiry(
            buyer=phase4_env['buyer_consent'],
            listing=phase4_env['listing'],
            insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
            vehicle_usage=VehicleUsageChoices.COMMERCIAL,
            estimated_annual_mileage=20000,
            coverage_start_date=timezone.localdate() + timedelta(days=7),
            driver_license_years=2,
            no_claims_bonus_years=0,
            buyer_phone=phase4_env['buyer_consent'].phone_number,
        )
        FinanceInsuranceService.assign_partner(
            enquiry=ins_enq_2, partner=phase4_env['partner_a'], staff_user=phase4_env['finance_officer']
        )
        FinanceInsuranceService.refer_to_partner(
            enquiry=ins_enq_2, staff_user=phase4_env['finance_officer']
        )
        r_dec = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/insurance/{ins_enq_2.id}/decline/",
            {"reason": "Commercial fleet risk outside underwriting appetite"},
            format="json",
        )
        assert r_dec.status_code == status.HTTP_200_OK
        assert r_dec.data['enquiry']['status'] == EnquiryStatusChoices.REJECTED


@pytest.mark.django_db
class TestPhase4AuditRemediations:
    """Regression tests covering fixes A–H from the Phase 4 read-only security audit."""

    def test_organisation_active_role_isolation_for_dual_role_and_partner(self, phase4_env):
        # 1. Pure ADMIN with ADMIN active can create FI_PARTNER / INTERNAL_OPS and change type
        admin = phase4_env['admin_user']
        admin_client = _auth_client(admin, RoleChoices.ADMIN)
        r_admin_partner = admin_client.post(
            "/api/v1/organisations/",
            {"name": "Admin Created Partner Org", "type": OrganisationTypeChoices.FI_PARTNER, "country": "GB"},
            format="json",
        )
        assert r_admin_partner.status_code == status.HTTP_201_CREATED
        created_org_id = r_admin_partner.data['id']

        r_admin_internal = admin_client.post(
            "/api/v1/organisations/",
            {"name": "Admin Created Ops Org", "type": OrganisationTypeChoices.INTERNAL_OPS, "country": "GB"},
            format="json",
        )
        assert r_admin_internal.status_code == status.HTTP_201_CREATED
        assert (
            admin_client.patch(
                f"/api/v1/organisations/{created_org_id}/",
                {"type": OrganisationTypeChoices.DEALER_GROUP},
                format="json",
            ).status_code == status.HTTP_200_OK
        )

        # 2. Dual-role ADMIN + FI_PARTNER with ADMIN active -> allowed
        admin.add_role(RoleChoices.FI_PARTNER)
        admin.add_role(RoleChoices.BUYER)
        OrganisationMembership.objects.create(
            organisation=phase4_env['org_a'],
            user=admin,
            role=OrganisationRoleChoices.ADMIN,
            is_active=True,
        )
        r_dual_admin = _auth_client(admin, RoleChoices.ADMIN).post(
            "/api/v1/organisations/",
            {"name": "Dual Active Admin Partner", "type": OrganisationTypeChoices.FI_PARTNER, "country": "GB"},
            format="json",
        )
        assert r_dual_admin.status_code == status.HTTP_201_CREATED

        # 3. Dual-role ADMIN + FI_PARTNER switched to FI_PARTNER active -> blocked from FI_PARTNER/INTERNAL_OPS creation & type mutation
        downgraded_partner = _auth_client(admin, RoleChoices.FI_PARTNER)
        assert (
            downgraded_partner.post(
                "/api/v1/organisations/",
                {"name": "Blocked Partner Org", "type": OrganisationTypeChoices.FI_PARTNER, "country": "GB"},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )
        assert (
            downgraded_partner.post(
                "/api/v1/organisations/",
                {"name": "Blocked Ops Org", "type": OrganisationTypeChoices.INTERNAL_OPS, "country": "GB"},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )
        assert (
            downgraded_partner.patch(
                f"/api/v1/organisations/{phase4_env['org_a'].id}/",
                {"type": OrganisationTypeChoices.DEALER_GROUP},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )

        # 4. Dual-role ADMIN + BUYER switched to BUYER active -> blocked from FI_PARTNER/INTERNAL_OPS creation & type mutation
        downgraded_buyer = _auth_client(admin, RoleChoices.BUYER)
        assert (
            downgraded_buyer.post(
                "/api/v1/organisations/",
                {"name": "Buyer Escalate Partner", "type": OrganisationTypeChoices.FI_PARTNER, "country": "GB"},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )
        assert (
            downgraded_buyer.patch(
                f"/api/v1/organisations/{phase4_env['org_a'].id}/",
                {"type": OrganisationTypeChoices.INTERNAL_OPS},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )

        # 5. Ordinary BUYER & pure FI_PARTNER -> blocked
        buyer_client = _auth_client(phase4_env['buyer'], RoleChoices.BUYER)
        assert (
            buyer_client.post(
                "/api/v1/organisations/",
                {"name": "Ordinary Buyer Partner", "type": OrganisationTypeChoices.FI_PARTNER, "country": "GB"},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )
        partner_client = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        assert (
            partner_client.patch(
                f"/api/v1/organisations/{phase4_env['org_a'].id}/",
                {"type": OrganisationTypeChoices.DEALER_GROUP},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
        )

    def test_generic_organisation_detail_patch_blocks_fi_partner_and_preserves_normal_orgs(self, phase4_env):
        org_a = phase4_env['org_a']
        owner_client = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)

        # Partner ADMIN
        partner_admin = User.objects.create_user(
            email="orgadmin@alpha.local",
            password="TestPassword123!",
            status=AccountStatusChoices.ACTIVE,
        )
        partner_admin.add_role(RoleChoices.FI_PARTNER)
        OrganisationMembership.objects.create(
            organisation=org_a, user=partner_admin, role=OrganisationRoleChoices.ADMIN, is_active=True
        )
        admin_member_client = _auth_client(partner_admin, RoleChoices.FI_PARTNER)
        analyst_client = _auth_client(phase4_env['member_a'], RoleChoices.FI_PARTNER)

        # GET allowed for members, PATCH forbidden for partner OWNER, ADMIN, and ANALYST/MEMBER
        for cli in (owner_client, admin_member_client, analyst_client):
            assert cli.get(f"/api/v1/organisations/{org_a.id}/").status_code == status.HTTP_200_OK
            assert (
                cli.patch(
                    f"/api/v1/organisations/{org_a.id}/",
                    {"name": "Tampered Partner Name", "country": "IN"},
                    format="json",
                ).status_code == status.HTTP_403_FORBIDDEN
            )

        # Ordinary non-partner org updates remain allowed for OWNER and blocked for MEMBER
        normal_org = Organisation.objects.create(
            name="Ordinary Garage Ltd",
            type=OrganisationTypeChoices.WORKSHOP,
            country="GB",
        )
        OrganisationMembership.objects.create(
            organisation=normal_org, user=phase4_env['seller'], role=OrganisationRoleChoices.OWNER, is_active=True
        )
        OrganisationMembership.objects.create(
            organisation=normal_org, user=phase4_env['buyer'], role=OrganisationRoleChoices.MEMBER, is_active=True
        )
        assert (
            _auth_client(phase4_env['seller'], RoleChoices.SELLER)
            .patch(f"/api/v1/organisations/{normal_org.id}/", {"name": "Renamed Garage Ltd"}, format="json")
            .status_code == status.HTTP_200_OK
        )
        assert (
            _auth_client(phase4_env['buyer'], RoleChoices.BUYER)
            .patch(f"/api/v1/organisations/{normal_org.id}/", {"name": "Hijacked"}, format="json")
            .status_code == status.HTTP_403_FORBIDDEN
        )

    def test_invitation_email_delivery_and_smtp_failure_handling(self, phase4_env, settings, monkeypatch):
        import smtplib
        from django.core import mail

        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        settings.DEBUG = False
        mail.outbox.clear()

        fo_client = _auth_client(phase4_env['finance_officer'], RoleChoices.STAFF)
        partner_a = phase4_env['partner_a']

        # 1. Successful delivery records email_sent=True and does not leak raw token when DEBUG=False
        r_ok = fo_client.post(
            f"/api/v1/marketplace/admin/partners/{partner_a.id}/invites/",
            {"invited_email": "success_email@alpha.local", "intended_org_role": OrganisationRoleChoices.MEMBER},
            format="json",
        )
        assert r_ok.status_code == status.HTTP_201_CREATED
        assert r_ok.data['email_sent'] is True
        assert r_ok.data['status'] == 'invited'
        assert 'invite_token' not in r_ok.data
        assert len(mail.outbox) == 1
        assert "/partner-invite?token=" in mail.outbox[0].body

        # 2. SMTP failure handled explicitly: does not claim delivery, preserves hashed token, blocks duplicate retry
        def _boom_send_mail(*args, **kwargs):
            raise smtplib.SMTPException("Connection refused to mail relay")

        monkeypatch.setattr("apps.marketplace.partner_portal_service.send_mail", _boom_send_mail)
        r_fail = fo_client.post(
            f"/api/v1/marketplace/admin/partners/{partner_a.id}/invites/",
            {"invited_email": "smtp_fail@alpha.local", "intended_org_role": OrganisationRoleChoices.ADMIN},
            format="json",
        )
        assert r_fail.status_code == status.HTTP_201_CREATED
        assert r_fail.data['email_sent'] is False
        assert r_fail.data['status'] == 'invited_email_failed'
        assert r_fail.data['email_error'] == 'SMTPException'
        assert 'email delivery failed' in r_fail.data['message'].lower()
        assert 'invite_token' not in r_fail.data

        # Duplicate active invite on retry is blocked without stranding a duplicate row
        r_dup = fo_client.post(
            f"/api/v1/marketplace/admin/partners/{partner_a.id}/invites/",
            {"invited_email": "smtp_fail@alpha.local", "intended_org_role": OrganisationRoleChoices.ADMIN},
            format="json",
        )
        assert r_dup.status_code == status.HTTP_400_BAD_REQUEST
        assert PartnerInviteToken.objects.filter(partner=partner_a, invited_email="smtp_fail@alpha.local").count() == 1

    def test_insurance_quote_requires_excess_and_accepts_optional_insurer_with_coverage_summary(self, phase4_env):
        ins_enq = FinanceInsuranceService.create_insurance_enquiry(
            buyer=phase4_env['buyer'],
            listing=phase4_env['listing'],
            insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
            vehicle_usage=VehicleUsageChoices.PERSONAL,
            estimated_annual_mileage=9000,
            coverage_start_date=timezone.localdate() + timedelta(days=5),
            driver_license_years=5,
            no_claims_bonus_years=3,
            buyer_phone=phase4_env['buyer'].phone_number,
        )
        FinanceInsuranceService.assign_partner(
            enquiry=ins_enq, partner=phase4_env['partner_a'], staff_user=phase4_env['finance_officer']
        )
        FinanceInsuranceService.refer_to_partner(
            enquiry=ins_enq, staff_user=phase4_env['finance_officer']
        )

        client_a = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        future_date = (timezone.localdate() + timedelta(days=14)).isoformat()

        # Missing excess_amount -> 400
        assert (
            client_a.post(
                f"/api/v1/marketplace/partner/enquiries/insurance/{ins_enq.id}/quotes/",
                {"annual_premium": "650.00", "policy_term_months": 12, "valid_until": future_date},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )

        # Valid excess_amount='0.00', blank optional insurer_name, and coverage_summary -> 201
        r_ok = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/insurance/{ins_enq.id}/quotes/",
            {
                "annual_premium": "650.00",
                "excess_amount": "0.00",
                "policy_term_months": 12,
                "coverage_summary": {"summary": "Zero excess windscreen & courtesy car"},
                "valid_until": future_date,
            },
            format="json",
        )
        assert r_ok.status_code == status.HTTP_201_CREATED
        assert r_ok.data['quote']['coverage_summary']['summary'] == "Zero excess windscreen & courtesy car"

    def test_legacy_manual_quote_consistency_accept_timestamp_and_activity_visibility(self, phase4_env):
        # 1. Accept referral sets partner_responded_at and clears overdue SLA
        enq_portal = FinanceInsuranceService.create_finance_enquiry(
            buyer=phase4_env['buyer'],
            listing=phase4_env['listing'],
            requested_loan_amount=Decimal("15000.00"),
            loan_tenure_months=36,
            down_payment_amount=Decimal("3000.00"),
            buyer_phone=phase4_env['buyer'].phone_number,
        )
        FinanceInsuranceService.assign_partner(
            enquiry=enq_portal, partner=phase4_env['partner_a'], staff_user=phase4_env['finance_officer']
        )
        FinanceInsuranceService.refer_to_partner(
            enquiry=enq_portal, staff_user=phase4_env['finance_officer']
        )
        VehicleFinanceEnquiry.objects.filter(id=enq_portal.id).update(
            referred_at=timezone.now() - timedelta(hours=72)
        )
        client_a = _auth_client(phase4_env['user_a'], RoleChoices.FI_PARTNER)
        r_acc = client_a.post(
            f"/api/v1/marketplace/partner/enquiries/finance/{enq_portal.id}/accept/",
            {"notes": "Accepted within underwriting queue"},
            format="json",
        )
        assert r_acc.status_code == status.HTTP_200_OK
        enq_portal.refresh_from_db()
        assert enq_portal.partner_responded_at is not None
        assert r_acc.data['enquiry']['is_sla_overdue'] is False

        # Submit a pending portal quote -> manual status update cannot overwrite quote or jump to APPROVED
        future_date = (timezone.localdate() + timedelta(days=10)).isoformat()
        assert (
            client_a.post(
                f"/api/v1/marketplace/partner/enquiries/finance/{enq_portal.id}/quotes/",
                {
                    "offered_loan_amount": "15000.00",
                    "apr_percent": "6.50",
                    "loan_term_months": 36,
                    "monthly_instalment": "459.00",
                    "valid_until": future_date,
                },
                format="json",
            ).status_code == status.HTTP_201_CREATED
        )

        fo_client = _auth_client(phase4_env['finance_officer'], RoleChoices.STAFF)
        assert (
            fo_client.post(
                f"/api/v1/marketplace/admin/finance-enquiries/{enq_portal.id}/update-status/",
                {
                    "new_status": EnquiryStatusChoices.APPROVED,
                    "partner_quote_details": {"apr_percent": "5.00"},
                },
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )
        assert (
            fo_client.post(
                f"/api/v1/marketplace/admin/finance-enquiries/{enq_portal.id}/update-status/",
                {"new_status": EnquiryStatusChoices.APPROVED},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST
        )

        # Buyer sees neither approved_quote nor legacy partner_quote_details before quote review approval
        buyer_client = _auth_client(phase4_env['buyer'], RoleChoices.BUYER)
        buyer_resp = buyer_client.get(f"/api/v1/marketplace/finance-enquiries/{enq_portal.id}/")
        assert buyer_resp.status_code == status.HTTP_200_OK
        assert buyer_resp.data['approved_quote'] is None
        assert buyer_resp.data['partner_quote_details'] == {}

        # 2. Legacy manual offline staff quote (when no portal quotes exist) remains supported & explicitly tagged STAFF_MANUAL
        enq_manual = FinanceInsuranceService.create_finance_enquiry(
            buyer=phase4_env['buyer_consent'],
            listing=phase4_env['listing'],
            requested_loan_amount=Decimal("12000.00"),
            loan_tenure_months=24,
            down_payment_amount=Decimal("2000.00"),
            buyer_phone=phase4_env['buyer_consent'].phone_number,
        )
        r_manual = fo_client.post(
            f"/api/v1/marketplace/admin/finance-enquiries/{enq_manual.id}/update-status/",
            {
                "new_status": EnquiryStatusChoices.APPROVED,
                "partner_quote_details": {"apr_percentage": "7.2", "monthly_payment": "538.00"},
                "buyer_visible_remarks": "Offline partner approval verified.",
            },
            format="json",
        )
        assert r_manual.status_code == status.HTTP_200_OK
        enq_manual.refresh_from_db()
        assert enq_manual.partner_quote_details['quote_source'] == 'STAFF_MANUAL'

        # 3. bulk_create enforces non-empty visibility_scope consistently
        bulk_rows = EnquiryReferralActivity.objects.bulk_create(
            [
                EnquiryReferralActivity(
                    finance_enquiry=enq_manual,
                    activity_type=EnquiryReferralActivity.ActivityTypeChoices.INTERNAL_NOTE_ADDED,
                    notes="Bulk internal check",
                    is_internal=True,
                ),
                EnquiryReferralActivity(
                    finance_enquiry=enq_manual,
                    activity_type=EnquiryReferralActivity.ActivityTypeChoices.BUYER_REMARK_ADDED,
                    notes="Bulk shared update",
                    is_internal=False,
                ),
            ]
        )
        assert bulk_rows[0].visibility_scope == EnquiryReferralActivity.VisibilityScopeChoices.STAFF_ONLY
        assert bulk_rows[1].visibility_scope == EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES
        assert (
            EnquiryReferralActivity.objects.filter(finance_enquiry=enq_manual, visibility_scope='').count() == 0
        )

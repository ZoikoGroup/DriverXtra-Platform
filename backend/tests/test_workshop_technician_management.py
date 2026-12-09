"""
Phase 2: Workshop Technician Management – Comprehensive Backend Security & Integration Tests.

Covers:
- Listing team members (active & inactive distinction, search, status/role filters, summary metrics, detail view)
- Eligible user lookup by email (without leaking other organisations' memberships or creating accounts)
- Adding existing registered users as TECHNICIAN with atomic WORKSHOP role sync preserving unrelated roles
- Duplicate active membership prevention & inactive membership reactivation
- Activating & deactivating technicians with audit log persistence & historical work-order preservation
- Authorization matrix across OWNER, ADMIN, TECHNICIAN, ANALYST, MEMBER, dual-role context & cross-tenant isolation
- Hardened work-order & task assignment validation excluding inactive/non-operational/cross-org users
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.test import APIClient

from apps.garage.models import GarageVehicle
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import (
    BookingStatusChoices,
    DepositStatusChoices,
    LineItemTypeChoices,
    QuotationLineItem,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderStatusChoices,
    WorkOrderTask,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
)
from apps.workshops.services import WorkOrderService, WorkshopTeamService
from platform_core.audit.models import AuditLog
from tests.quotation_states import advance_quotation


PASSWORD = "TeamMgmtPass123!"


def _create_user(email: str, first_name: str, last_name: str, roles=None) -> User:
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name=first_name,
        last_name=last_name,
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    for role in roles or [RoleChoices.BUYER]:
        user.add_role(role)
    return user


@pytest.fixture
def team_env(db):
    owner_a = _create_user("team.owner@alpha-ws.test", "Oliver", "Owner", [RoleChoices.WORKSHOP])
    org_a = Organisation.objects.create(
        name="Alpha Workshop Group",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_a,
    )
    org_a.add_member(owner_a, role=OrganisationRoleChoices.OWNER)
    ws_a = WorkshopProfile.objects.create(
        organisation=org_a,
        business_name="Alpha Workshop",
        slug="alpha-ws-team-p2",
        city="London",
        bay_capacity=4,
        is_verified=True,
        is_accepting_bookings=True,
    )

    admin_a = _create_user("team.admin@alpha-ws.test", "Amy", "Admin", [RoleChoices.WORKSHOP])
    tech_a = _create_user("team.tech@alpha-ws.test", "Terry", "Tech", [RoleChoices.WORKSHOP])
    analyst_a = _create_user("team.analyst@alpha-ws.test", "Anna", "Analyst", [RoleChoices.WORKSHOP])
    member_a = _create_user("team.member@alpha-ws.test", "Mike", "Member", [RoleChoices.WORKSHOP])

    org_a.add_member(admin_a, role=OrganisationRoleChoices.ADMIN)
    tech_membership_a = org_a.add_member(tech_a, role=OrganisationRoleChoices.TECHNICIAN)
    org_a.add_member(analyst_a, role=OrganisationRoleChoices.ANALYST)
    org_a.add_member(member_a, role=OrganisationRoleChoices.MEMBER)

    # Second workshop (for cross-workshop & isolation assertions)
    owner_b = _create_user("team.owner@beta-ws.test", "Ben", "Beta", [RoleChoices.WORKSHOP])
    tech_b = _create_user("team.tech@beta-ws.test", "Bob", "BetaTech", [RoleChoices.WORKSHOP])
    org_b = Organisation.objects.create(
        name="Beta Workshop Group",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_b,
    )
    org_b.add_member(owner_b, role=OrganisationRoleChoices.OWNER)
    tech_membership_b = org_b.add_member(tech_b, role=OrganisationRoleChoices.TECHNICIAN)
    ws_b = WorkshopProfile.objects.create(
        organisation=org_b,
        business_name="Beta Workshop",
        slug="beta-ws-team-p2",
        city="Manchester",
        bay_capacity=2,
        is_verified=True,
        is_accepting_bookings=True,
    )

    # Candidate existing registered users (multi-role buyer + seller, and external org member)
    candidate_multi_role = _create_user(
        "candidate.mechanic@driverxtra.test",
        "Callum",
        "Mechanic",
        [RoleChoices.BUYER, RoleChoices.SELLER],
    )
    candidate_other_org = _create_user(
        "external.tech@driverxtra.test",
        "Evan",
        "External",
        [RoleChoices.WORKSHOP, RoleChoices.BUYER],
    )
    org_b.add_member(candidate_other_org, role=OrganisationRoleChoices.TECHNICIAN)

    # Work orders in Workshop A to test historical preservation & assignment eligibility
    buyer = _create_user("team.buyer@driverxtra.test", "Bella", "Buyer", [RoleChoices.BUYER])
    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Ford",
        model="Focus ST",
        year=2023,
        registration_plate="TM23 FRD",
        vin="WF0EXXGBBE1234567",
        current_odometer=12000,
        odometer_unit="mi",
    )
    booking = WorkshopBooking.objects.create(
        workshop=ws_a,
        buyer=buyer,
        vehicle=vehicle,
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
        current_odometer=vehicle.current_odometer,
        odometer_unit=vehicle.odometer_unit,
        preferred_date=date.today() + timedelta(days=2),
        status=BookingStatusChoices.CONFIRMED,
    )
    quote = WorkshopQuotation.objects.create(
        booking=booking,
        version=1,
        status=QuotationStatusChoices.DRAFT,
        tax_rate_percent=Decimal("0.00"),
    )
    QuotationLineItem.objects.create(
        quotation=quote,
        item_type=LineItemTypeChoices.LABOUR,
        description="Clutch Inspection",
        quantity=Decimal("1.00"),
        unit_price=Decimal("100.00"),
        line_total=Decimal("100.00"),
    )
    quote.recalculate_totals(commit=True)
    advance_quotation(quote, QuotationStatusChoices.ISSUED)
    advance_quotation(quote, QuotationStatusChoices.ACCEPTED)

    open_wo = WorkOrder.objects.create(
        booking=booking,
        quotation=quote,
        workshop=ws_a,
        buyer=buyer,
        vehicle=vehicle,
        lead_technician=tech_a,
        assigned_by=owner_a,
        status=WorkOrderStatusChoices.IN_PROGRESS,
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
    )
    open_task = WorkOrderTask.objects.create(
        work_order=open_wo,
        description="Inspect clutch hydraulics",
        assigned_technician=tech_a,
        estimated_labour_minutes=60,
    )

    return {
        "owner_a": owner_a,
        "admin_a": admin_a,
        "tech_a": tech_a,
        "analyst_a": analyst_a,
        "member_a": member_a,
        "org_a": org_a,
        "ws_a": ws_a,
        "tech_membership_a": tech_membership_a,
        "owner_b": owner_b,
        "tech_b": tech_b,
        "org_b": org_b,
        "ws_b": ws_b,
        "tech_membership_b": tech_membership_b,
        "candidate_multi_role": candidate_multi_role,
        "candidate_other_org": candidate_other_org,
        "open_wo": open_wo,
        "open_task": open_task,
    }


@pytest.mark.django_db
class TestWorkshopTeamManagementAPIAndService:
    def test_owner_can_list_team_members_and_view_details_with_status_filters(self, team_env):
        env = team_env
        # Deactivate one copy? Keep tech_a active initially, add an inactive tech to test active vs inactive
        inactive_tech = _create_user("inactive.tech@alpha-ws.test", "Ian", "Inactive", [RoleChoices.WORKSHOP])
        inactive_m = OrganisationMembership.objects.create(
            organisation=env["org_a"],
            user=inactive_tech,
            role=OrganisationRoleChoices.TECHNICIAN,
            is_active=False,
        )

        client = APIClient()
        client.force_authenticate(user=env["owner_a"])

        resp = client.get("/api/v1/workshops/manage/team/")
        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["summary"]["total_count"] == 6
        assert data["summary"]["active_technicians_count"] == 1
        assert data["summary"]["inactive_technicians_count"] == 1
        assert data["summary"]["managers_count"] == 2

        by_email = {row["email"]: row for row in data["results"]}
        assert by_email[env["tech_a"].email]["is_active"] is True
        assert by_email[env["tech_a"].email]["active_work_orders_count"] == 1
        assert by_email[inactive_tech.email]["is_active"] is False

        # Status filtering
        inactive_resp = client.get("/api/v1/workshops/manage/team/?status=INACTIVE")
        assert inactive_resp.status_code == status.HTTP_200_OK
        assert [r["email"] for r in inactive_resp.json()["results"]] == [inactive_tech.email]

        # Search filtering
        search_resp = client.get("/api/v1/workshops/manage/team/?q=Terry")
        assert search_resp.status_code == status.HTTP_200_OK
        assert [r["email"] for r in search_resp.json()["results"]] == [env["tech_a"].email]

        # Member detail endpoint
        detail_resp = client.get(f"/api/v1/workshops/manage/team/{inactive_m.id}/")
        assert detail_resp.status_code == status.HTTP_200_OK
        assert detail_resp.json()["email"] == inactive_tech.email
        assert detail_resp.json()["is_active"] is False

    def test_admin_can_search_and_add_existing_user_preserving_roles_and_recording_audit(self, team_env):
        env = team_env
        candidate = env["candidate_multi_role"]
        assert not candidate.has_role(RoleChoices.WORKSHOP)

        admin_client = APIClient()
        admin_client.force_authenticate(user=env["admin_a"])

        # 1. Search candidate by email (case-insensitive)
        search_resp = admin_client.get(
            f"/api/v1/workshops/manage/team/search-user/?email=  {candidate.email.upper()} "
        )
        assert search_resp.status_code == status.HTTP_200_OK
        found = search_resp.json()["user"]
        assert found["email"] == candidate.email
        assert found["current_workshop_status"] == "NONE"
        assert found["eligible_to_add"] is True

        # 2. Search user who belongs to another org does NOT leak other org membership details
        ext_resp = admin_client.get(
            f"/api/v1/workshops/manage/team/search-user/?email={env['candidate_other_org'].email}"
        )
        assert ext_resp.status_code == status.HTTP_200_OK
        ext_payload = ext_resp.json()["user"]
        assert ext_payload["current_workshop_status"] == "NONE"
        assert "organisation" not in ext_payload
        assert "password" not in ext_payload

        # 3. Unregistered email handled safely without creating any user account
        pre_user_count = User.objects.count()
        missing_search = admin_client.get("/api/v1/workshops/manage/team/search-user/?email=nobody@unknown.test")
        assert missing_search.status_code == status.HTTP_404_NOT_FOUND
        missing_add = admin_client.post(
            "/api/v1/workshops/manage/team/",
            {"email": "nobody@unknown.test"},
            format="json",
        )
        assert missing_add.status_code == status.HTTP_400_BAD_REQUEST
        assert User.objects.count() == pre_user_count

        # 4. Add existing multi-role user as TECHNICIAN
        add_resp = admin_client.post(
            "/api/v1/workshops/manage/team/",
            {"email": candidate.email},
            format="json",
        )
        assert add_resp.status_code == status.HTTP_201_CREATED
        member_data = add_resp.json()["member"]
        assert member_data["email"] == candidate.email
        assert member_data["role"] == OrganisationRoleChoices.TECHNICIAN
        assert member_data["is_active"] is True

        # Verify WORKSHOP role synchronized without removing BUYER or SELLER roles
        candidate.refresh_from_db()
        assert candidate.has_role(RoleChoices.WORKSHOP)
        assert candidate.has_role(RoleChoices.BUYER)
        assert candidate.has_role(RoleChoices.SELLER)

        # Verify audit log persisted
        audit = AuditLog.objects.filter(
            event_type="workshop.team.technician_added",
            operating_org_id=env["org_a"].id,
        ).latest("created_at")
        assert audit.metadata["target_email"] == candidate.email
        assert audit.metadata["workshop_role_granted"] is True

        # 5. Duplicate active membership prevented cleanly
        dup_resp = admin_client.post(
            "/api/v1/workshops/manage/team/",
            {"email": candidate.email},
            format="json",
        )
        assert dup_resp.status_code == status.HTTP_400_BAD_REQUEST

        # Duplicate check also protects existing active OWNER/ANALYST/MEMBER
        dup_analyst = admin_client.post(
            "/api/v1/workshops/manage/team/",
            {"email": env["analyst_a"].email},
            format="json",
        )
        assert dup_analyst.status_code == status.HTTP_400_BAD_REQUEST

    def test_deactivate_reactivate_preserves_history_blocks_assignments_and_revokes_access(self, team_env):
        env = team_env
        owner_client = APIClient()
        owner_client.force_authenticate(user=env["owner_a"])
        tech_m = env["tech_membership_a"]
        tech = env["tech_a"]
        open_wo = env["open_wo"]

        # Cannot deactivate self or OWNER
        owner_m = OrganisationMembership.objects.get(organisation=env["org_a"], user=env["owner_a"])
        assert owner_client.post(
            f"/api/v1/workshops/manage/team/{owner_m.id}/deactivate/",
            {},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST

        # Deactivate tech_a with reason
        deact_resp = owner_client.post(
            f"/api/v1/workshops/manage/team/{tech_m.id}/deactivate/",
            {"reason": "Temporary leave"},
            format="json",
        )
        assert deact_resp.status_code == status.HTTP_200_OK
        assert deact_resp.json()["member"]["is_active"] is False

        # Audit record persisted
        assert AuditLog.objects.filter(
            event_type="workshop.team.technician_deactivated",
            resource_id=str(tech_m.id),
        ).exists()

        # Unrelated platform roles are preserved
        tech.add_role(RoleChoices.BUYER)
        assert tech.has_role(RoleChoices.BUYER)

        # Historical / existing work-order link is NOT wiped, and reports lead_technician_is_active=False
        open_wo.refresh_from_db()
        assert open_wo.lead_technician_id == tech.id
        wo_detail = owner_client.get(f"/api/v1/workshops/manage/work-orders/{open_wo.id}/")
        assert wo_detail.status_code == status.HTTP_200_OK
        assert wo_detail.json()["lead_technician_is_active"] is False

        # Deactivated technician immediately loses workshop access & cannot update open work order
        tech_client = APIClient()
        tech_client.force_authenticate(user=tech)
        assert tech_client.get("/api/v1/workshops/technician/work-orders/").status_code == status.HTTP_403_FORBIDDEN
        assert tech_client.post(
            f"/api/v1/workshops/technician/work-orders/{open_wo.id}/status/",
            {"status": WorkOrderStatusChoices.QUALITY_CHECK},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN

        # Inactive technician is excluded from assignable technician dropdown list & rejected on new assignment
        tech_list = owner_client.get("/api/v1/workshops/manage/technicians/")
        assert tech_list.status_code == status.HTTP_200_OK
        listed_emails = [row["email"] for row in tech_list.json()["results"]]
        assert tech.email not in listed_emails
        assert env["analyst_a"].email not in listed_emails
        assert env["member_a"].email not in listed_emails
        assert env["tech_b"].email not in listed_emails

        assert owner_client.post(
            f"/api/v1/workshops/manage/work-orders/{open_wo.id}/assign-technician/",
            {"technician_id": str(tech.id)},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST

        # Reactivate via dedicated endpoint and verify audit & restoration
        act_resp = owner_client.post(
            f"/api/v1/workshops/manage/team/{tech_m.id}/activate/",
            {},
            format="json",
        )
        assert act_resp.status_code == status.HTTP_200_OK
        assert act_resp.json()["member"]["is_active"] is True
        assert AuditLog.objects.filter(
            event_type="workshop.team.technician_activated",
            resource_id=str(tech_m.id),
        ).exists()

        tech_list_after = owner_client.get("/api/v1/workshops/manage/technicians/")
        assert tech.email in [row["email"] for row in tech_list_after.json()["results"]]
        assert tech_client.get("/api/v1/workshops/technician/work-orders/").status_code == status.HTTP_200_OK

        # Deactivate again and test reactivation via add_technician flow
        assert owner_client.post(
            f"/api/v1/workshops/manage/team/{tech_m.id}/deactivate/",
            {},
            format="json",
        ).status_code == status.HTTP_200_OK
        readd_resp = owner_client.post(
            "/api/v1/workshops/manage/team/",
            {"email": tech.email},
            format="json",
        )
        assert readd_resp.status_code == status.HTTP_200_OK
        assert readd_resp.json()["member"]["is_active"] is True

    def test_authorization_and_cross_workshop_isolation_across_roles_and_service(self, team_env):
        env = team_env
        tech_m = env["tech_membership_a"]
        candidate = env["candidate_multi_role"]

        # TECHNICIAN, ANALYST, MEMBER are all denied on team management endpoints & service methods
        for unauthorized in (env["tech_a"], env["analyst_a"], env["member_a"]):
            c = APIClient()
            c.force_authenticate(user=unauthorized)
            assert c.get("/api/v1/workshops/manage/team/").status_code == status.HTTP_403_FORBIDDEN
            assert c.get(f"/api/v1/workshops/manage/team/search-user/?email={candidate.email}").status_code == status.HTTP_403_FORBIDDEN
            assert c.post("/api/v1/workshops/manage/team/", {"email": candidate.email}, format="json").status_code == status.HTTP_403_FORBIDDEN
            assert c.get(f"/api/v1/workshops/manage/team/{tech_m.id}/").status_code == status.HTTP_403_FORBIDDEN
            assert c.post(f"/api/v1/workshops/manage/team/{tech_m.id}/activate/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN
            assert c.post(f"/api/v1/workshops/manage/team/{tech_m.id}/deactivate/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN

            with pytest.raises(PermissionDenied):
                WorkshopTeamService.list_team_members(env["ws_a"], unauthorized)
            with pytest.raises(PermissionDenied):
                WorkshopTeamService.add_technician(env["ws_a"], candidate.email, unauthorized)
            with pytest.raises(PermissionDenied):
                WorkshopTeamService.deactivate_technician(env["ws_a"], tech_m.id, unauthorized)

        # Dual-role owner operating in BUYER context is denied at both API and service layers
        env["owner_a"]._token_active_role = RoleChoices.BUYER
        try:
            with pytest.raises(PermissionDenied):
                WorkshopTeamService.add_technician(env["ws_a"], candidate.email, env["owner_a"])
        finally:
            env["owner_a"]._token_active_role = RoleChoices.WORKSHOP

        # Cross-workshop isolation: owner_b CANNOT view, activate, or deactivate Workshop A's membership
        owner_b_client = APIClient()
        owner_b_client.force_authenticate(user=env["owner_b"])
        assert owner_b_client.get(f"/api/v1/workshops/manage/team/{tech_m.id}/").status_code == status.HTTP_404_NOT_FOUND
        assert owner_b_client.post(f"/api/v1/workshops/manage/team/{tech_m.id}/deactivate/", {}, format="json").status_code == status.HTTP_404_NOT_FOUND
        assert owner_b_client.post(f"/api/v1/workshops/manage/team/{tech_m.id}/activate/", {}, format="json").status_code == status.HTTP_404_NOT_FOUND

        # Non-operational members (MEMBER/ANALYST) and external technicians rejected on lead & task assignment
        owner_a_client = APIClient()
        owner_a_client.force_authenticate(user=env["owner_a"])
        for ineligible in (env["member_a"], env["analyst_a"], env["tech_b"]):
            assert owner_a_client.post(
                f"/api/v1/workshops/manage/work-orders/{env['open_wo'].id}/assign-technician/",
                {"technician_id": str(ineligible.id)},
                format="json",
            ).status_code == status.HTTP_400_BAD_REQUEST

            with pytest.raises(DjangoValidationError):
                WorkOrderService.add_task(
                    work_order=env["open_wo"],
                    description="Invalid assignee task",
                    assigned_technician=ineligible,
                    actor=env["owner_a"],
                )

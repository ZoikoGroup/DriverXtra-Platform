"""
Comprehensive Workshop Phase 1 RBAC & Authorization Hardening tests.

Verifies strict role isolation across:
- Workshop OWNER / ADMIN
- Workshop TECHNICIAN (assigned vs unassigned, task/part scope, QC blocks)
- Workshop ANALYST (read-only operational data, blocked financials & mutations)
- Workshop MEMBER (read-only facility info only)
- Cross-workshop tenant isolation & cross-org SparePartListing scoping
- Dual-role JWT active_role isolation (e.g. WORKSHOP + BUYER, ADMIN + STAFF)
- Platform STAFF workshop.oversight permission gating
- Messaging conversation and cancellation refund authorization
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.garage.models import GarageVehicle
from apps.identity.models import (
    AccountStatusChoices,
    Permission,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRolePermission,
    User,
)
from apps.marketplace.models import ListingStatusChoices, SparePartListing
from apps.organisations.models import (
    Organisation,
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
    WorkshopService,
    WorkshopServiceCategory,
)
from apps.workshops.messaging_service import (
    get_or_create_conversation_for_booking,
    get_user_conversations,
)
from apps.workshops.refund_service import WorkshopRefundService
from apps.workshops.services import WorkOrderService
from tests.quotation_states import advance_quotation


PASSWORD = "WorkshopRbacPass123!"


def _make_workshop_user(email: str, org: Organisation, org_role: str, extra_platform_roles=None) -> User:
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name=org_role.title(),
        last_name="User",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    user.add_role(RoleChoices.WORKSHOP)
    for role in extra_platform_roles or []:
        user.add_role(role)
    org.add_member(user, role=org_role)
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
def workshop_rbac_env(db):
    owner = User.objects.create_user(
        email="rbac.owner@workshop-a.test",
        password=PASSWORD,
        first_name="Owner",
        last_name="Alpha",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    owner.add_role(RoleChoices.WORKSHOP)
    org_a = Organisation.objects.create(
        name="Alpha Garage Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner,
    )
    org_a.add_member(owner, role=OrganisationRoleChoices.OWNER)

    workshop_a = WorkshopProfile.objects.create(
        organisation=org_a,
        business_name="Alpha Garage",
        slug="alpha-garage-rbac",
        city="London",
        bay_capacity=4,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("20.00"),
        is_accepting_bookings=True,
        is_verified=True,
    )

    workshop_admin = _make_workshop_user("rbac.admin@workshop-a.test", org_a, OrganisationRoleChoices.ADMIN)
    lead_tech = _make_workshop_user("rbac.leadtech@workshop-a.test", org_a, OrganisationRoleChoices.TECHNICIAN)
    task_tech = _make_workshop_user("rbac.tasktech@workshop-a.test", org_a, OrganisationRoleChoices.TECHNICIAN)
    other_tech = _make_workshop_user("rbac.othertech@workshop-a.test", org_a, OrganisationRoleChoices.TECHNICIAN)
    analyst = _make_workshop_user("rbac.analyst@workshop-a.test", org_a, OrganisationRoleChoices.ANALYST)
    member = _make_workshop_user("rbac.member@workshop-a.test", org_a, OrganisationRoleChoices.MEMBER)

    # Second workshop (for cross-tenant isolation tests)
    owner_b = User.objects.create_user(
        email="rbac.owner@workshop-b.test",
        password=PASSWORD,
        first_name="Owner",
        last_name="Beta",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    owner_b.add_role(RoleChoices.WORKSHOP)
    org_b = Organisation.objects.create(
        name="Beta Garage Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_b,
    )
    org_b.add_member(owner_b, role=OrganisationRoleChoices.OWNER)
    workshop_b = WorkshopProfile.objects.create(
        organisation=org_b,
        business_name="Beta Garage",
        slug="beta-garage-rbac",
        city="Manchester",
        bay_capacity=2,
        is_accepting_bookings=True,
        is_verified=True,
    )

    buyer = User.objects.create_user(
        email="rbac.buyer@driverxtra.test",
        password=PASSWORD,
        first_name="Buyer",
        last_name="One",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    buyer.add_role(RoleChoices.BUYER)

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Audi",
        model="A4",
        year=2022,
        registration_plate="RB22 AUD",
        vin="WAUZZZ8K999000111",
        current_odometer=18000,
        odometer_unit="mi",
    )

    svc_cat = WorkshopServiceCategory.objects.create(name="Diagnostics", slug="diag-rbac")
    service = WorkshopService.objects.create(
        workshop=workshop_a,
        category=svc_cat,
        name="Full Diagnostic Scan",
        base_price=Decimal("80.00"),
        estimated_duration_minutes=60,
        is_active=True,
    )

    pending_booking = WorkshopBooking.objects.create(
        workshop=workshop_a,
        buyer=buyer,
        vehicle=vehicle,
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
        current_odometer=vehicle.current_odometer,
        odometer_unit=vehicle.odometer_unit,
        preferred_date=date.today() + timedelta(days=5),
        preferred_time_slot="Morning (09:00 - 12:00)",
        status=BookingStatusChoices.REQUESTED,
    )

    accepted_booking = WorkshopBooking.objects.create(
        workshop=workshop_a,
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
        preferred_time_slot="Afternoon (13:00 - 16:00)",
        status=BookingStatusChoices.ACCEPTED,
    )

    quote_draft = WorkshopQuotation.objects.create(
        booking=accepted_booking,
        version=1,
        status=QuotationStatusChoices.DRAFT,
        tax_rate_percent=Decimal("20.00"),
        valid_until=date.today() + timedelta(days=10),
    )
    QuotationLineItem.objects.create(
        quotation=quote_draft,
        item_type=LineItemTypeChoices.LABOUR,
        description="Brake Caliper Inspection",
        quantity=Decimal("1.00"),
        unit_price=Decimal("100.00"),
        line_total=Decimal("100.00"),
    )
    quote_draft.recalculate_totals(commit=True)

    # Accepted booking + work order assigned to lead_tech (with one task assigned to task_tech)
    wo_booking = WorkshopBooking.objects.create(
        workshop=workshop_a,
        buyer=buyer,
        vehicle=vehicle,
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
        current_odometer=vehicle.current_odometer,
        odometer_unit=vehicle.odometer_unit,
        preferred_date=date.today() + timedelta(days=1),
        preferred_time_slot="Morning (09:00 - 12:00)",
        status=BookingStatusChoices.CONFIRMED,
    )
    wo_quote = WorkshopQuotation.objects.create(
        booking=wo_booking,
        version=1,
        status=QuotationStatusChoices.DRAFT,
        tax_rate_percent=Decimal("20.00"),
        valid_until=date.today() + timedelta(days=10),
        requires_deposit=True,
        deposit_percentage=Decimal("25.00"),
    )
    QuotationLineItem.objects.create(
        quotation=wo_quote,
        item_type=LineItemTypeChoices.LABOUR,
        description="Timing Belt Replacement",
        quantity=Decimal("2.00"),
        unit_price=Decimal("90.00"),
        line_total=Decimal("180.00"),
    )
    wo_quote.recalculate_totals(commit=True)
    advance_quotation(wo_quote, QuotationStatusChoices.ISSUED)
    advance_quotation(wo_quote, QuotationStatusChoices.ACCEPTED)
    wo_quote.deposit_status = DepositStatusChoices.PAID
    wo_quote.save(update_fields=["deposit_status"])

    assigned_wo = WorkOrder.objects.create(
        booking=wo_booking,
        quotation=wo_quote,
        workshop=workshop_a,
        buyer=buyer,
        vehicle=vehicle,
        lead_technician=lead_tech,
        assigned_by=owner,
        status=WorkOrderStatusChoices.ASSIGNED,
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
    )
    lead_task = WorkOrderTask.objects.create(
        work_order=assigned_wo,
        description="Remove timing cover",
        assigned_technician=lead_tech,
        estimated_labour_minutes=60,
    )
    task_tech_task = WorkOrderTask.objects.create(
        work_order=assigned_wo,
        description="Flush coolant system",
        assigned_technician=task_tech,
        estimated_labour_minutes=45,
    )

    # Second unassigned work order on the SAME workshop (belongs to neither lead_tech nor task_tech)
    unassigned_wo = WorkOrder.objects.create(
        booking=accepted_booking,
        quotation=quote_draft,
        workshop=workshop_a,
        buyer=buyer,
        vehicle=vehicle,
        lead_technician=other_tech,
        assigned_by=owner,
        status=WorkOrderStatusChoices.ASSIGNED,
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
    )

    # Foreign inventory item in Workshop B (must NOT be accessible by Workshop A technicians)
    part_cat = PartCategory.objects.create(name="Brakes", slug="brakes-rbac")
    foreign_listing = SparePartListing.objects.create(
        organisation=org_b,
        seller=owner_b,
        category=part_cat,
        name="Beta Brake Pad Set",
        brand="Bosch",
        mpn="BP-RBAC-01",
        price=Decimal("50.00"),
        currency="GBP",
        stock_quantity=10,
        status=ListingStatusChoices.APPROVED,
    )

    return {
        "org_a": org_a,
        "org_b": org_b,
        "workshop_a": workshop_a,
        "workshop_b": workshop_b,
        "owner": owner,
        "workshop_admin": workshop_admin,
        "lead_tech": lead_tech,
        "task_tech": task_tech,
        "other_tech": other_tech,
        "analyst": analyst,
        "member": member,
        "owner_b": owner_b,
        "buyer": buyer,
        "service": service,
        "pending_booking": pending_booking,
        "accepted_booking": accepted_booking,
        "quote_draft": quote_draft,
        "wo_quote": wo_quote,
        "assigned_wo": assigned_wo,
        "unassigned_wo": unassigned_wo,
        "lead_task": lead_task,
        "task_tech_task": task_tech_task,
        "foreign_listing": foreign_listing,
    }


@pytest.mark.django_db
class TestWorkshopRoleMatrix:
    def test_booking_and_quotation_permissions_by_role(self, workshop_rbac_env):
        env = workshop_rbac_env
        pending = env["pending_booking"]
        accepted = env["accepted_booking"]
        draft_quote = env["quote_draft"]

        # TECHNICIAN: can read bookings list, blocked from mutations & management quotations/deposits
        tech_client = APIClient()
        tech_client.force_authenticate(user=env["lead_tech"])
        assert tech_client.get("/api/v1/workshops/manage/bookings/").status_code == status.HTTP_200_OK
        assert tech_client.get(f"/api/v1/workshops/manage/bookings/{pending.id}/").status_code == status.HTTP_200_OK
        assert tech_client.post(
            f"/api/v1/workshops/manage/bookings/{pending.id}/status/",
            {"action": "ACCEPT"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert tech_client.post(
            f"/api/v1/workshops/manage/bookings/{accepted.id}/quotations/",
            {"line_items": [], "tax_rate_percent": "20.00"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert tech_client.post(
            f"/api/v1/workshops/manage/quotations/{draft_quote.id}/issue/",
            {},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert tech_client.get(f"/api/v1/workshops/manage/quotations/{draft_quote.id}/").status_code == status.HTTP_403_FORBIDDEN
        assert tech_client.get(f"/api/v1/workshops/quotations/{draft_quote.id}/deposit/").status_code == status.HTTP_403_FORBIDDEN

        # ANALYST: read-only bookings, blocked from all mutations and management quotations/deposits
        analyst_client = APIClient()
        analyst_client.force_authenticate(user=env["analyst"])
        assert analyst_client.get("/api/v1/workshops/manage/bookings/").status_code == status.HTTP_200_OK
        assert analyst_client.post(
            f"/api/v1/workshops/manage/bookings/{pending.id}/status/",
            {"action": "ACCEPT"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert analyst_client.get(f"/api/v1/workshops/manage/quotations/{draft_quote.id}/").status_code == status.HTTP_403_FORBIDDEN
        assert analyst_client.get(f"/api/v1/workshops/quotations/{draft_quote.id}/deposit/").status_code == status.HTTP_403_FORBIDDEN

        # MEMBER: blocked from bookings & quotations; read-only facility endpoints only
        member_client = APIClient()
        member_client.force_authenticate(user=env["member"])
        assert member_client.get("/api/v1/workshops/manage/profile/").status_code == status.HTTP_200_OK
        assert member_client.get("/api/v1/workshops/manage/services/").status_code == status.HTTP_200_OK
        assert member_client.get("/api/v1/workshops/manage/operating-hours/").status_code == status.HTTP_200_OK
        assert member_client.patch(
            "/api/v1/workshops/manage/profile/",
            {"city": "Bristol"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert member_client.get("/api/v1/workshops/manage/bookings/").status_code == status.HTTP_403_FORBIDDEN
        assert member_client.get(f"/api/v1/workshops/manage/bookings/{pending.id}/").status_code == status.HTTP_403_FORBIDDEN

        # WORKSHOP ADMIN: full quotation and booking management access
        admin_client = APIClient()
        admin_client.force_authenticate(user=env["workshop_admin"])
        assert admin_client.get(f"/api/v1/workshops/manage/quotations/{draft_quote.id}/").status_code == status.HTTP_200_OK
        assert admin_client.get(f"/api/v1/workshops/quotations/{draft_quote.id}/deposit/").status_code == status.HTTP_200_OK
        assert admin_client.post(
            f"/api/v1/workshops/manage/bookings/{pending.id}/status/",
            {"action": "ACCEPT"},
            format="json",
        ).status_code == status.HTTP_200_OK
        assert admin_client.post(
            f"/api/v1/workshops/manage/quotations/{draft_quote.id}/issue/",
            {},
            format="json",
        ).status_code == status.HTTP_200_OK

    def test_settlements_and_invoices_blocked_for_non_managers(self, workshop_rbac_env):
        env = workshop_rbac_env
        wo = env["assigned_wo"]

        for non_manager in (env["lead_tech"], env["analyst"], env["member"]):
            c = APIClient()
            c.force_authenticate(user=non_manager)
            assert c.get("/api/v1/workshops/manage/settlements/").status_code == status.HTTP_403_FORBIDDEN
            assert c.get("/api/v1/workshops/manage/invoices/").status_code == status.HTTP_403_FORBIDDEN
            assert c.get(f"/api/v1/workshops/work-orders/{wo.id}/settle/").status_code == status.HTTP_403_FORBIDDEN
            assert c.get(f"/api/v1/workshops/work-orders/{wo.id}/invoice/").status_code == status.HTTP_403_FORBIDDEN

        # Competitor workshop owner sees only their own empty settlement list and gets 403 on Workshop A work orders
        comp_client = APIClient()
        comp_client.force_authenticate(user=env["owner_b"])
        comp_list = comp_client.get("/api/v1/workshops/manage/settlements/")
        assert comp_list.status_code == status.HTTP_200_OK
        assert comp_list.json()["count"] == 0
        assert comp_client.get(f"/api/v1/workshops/work-orders/{wo.id}/settle/").status_code == status.HTTP_403_FORBIDDEN
        assert comp_client.get(f"/api/v1/workshops/work-orders/{wo.id}/invoice/").status_code == status.HTTP_403_FORBIDDEN

        for manager in (env["owner"], env["workshop_admin"]):
            c = APIClient()
            c.force_authenticate(user=manager)
            assert c.get("/api/v1/workshops/manage/settlements/").status_code == status.HTTP_200_OK
            assert c.get("/api/v1/workshops/manage/invoices/").status_code == status.HTTP_200_OK
            assert c.get(f"/api/v1/workshops/work-orders/{wo.id}/settle/").status_code == status.HTTP_200_OK
            assert c.get(f"/api/v1/workshops/work-orders/{wo.id}/invoice/").status_code == status.HTTP_200_OK

        # Buyer retains settlement & invoice visibility for own work order
        buyer_client = APIClient()
        buyer_client.force_authenticate(user=env["buyer"])
        assert buyer_client.get(f"/api/v1/workshops/work-orders/{wo.id}/settle/").status_code == status.HTTP_200_OK
        assert buyer_client.get(f"/api/v1/workshops/work-orders/{wo.id}/invoice/").status_code == status.HTTP_200_OK

    def test_technician_assigned_scoping_task_limits_and_qc_isolation(self, workshop_rbac_env):
        env = workshop_rbac_env
        assigned_wo = env["assigned_wo"]
        unassigned_wo = env["unassigned_wo"]
        lead_task = env["lead_task"]
        task_tech_task = env["task_tech_task"]

        # lead_tech & task_tech both see ONLY assigned_wo in manage and technician lists
        for tech in (env["lead_tech"], env["task_tech"]):
            tc = APIClient()
            tc.force_authenticate(user=tech)

            list_manage = tc.get("/api/v1/workshops/manage/work-orders/")
            assert list_manage.status_code == status.HTTP_200_OK
            returned_ids = {row["id"] for row in list_manage.json()["results"]}
            assert str(assigned_wo.id) in returned_ids
            assert str(unassigned_wo.id) not in returned_ids

            # Assigned task IDs are exposed in WorkOrderListSerializer
            assigned_row = next(r for r in list_manage.json()["results"] if r["id"] == str(assigned_wo.id))
            assert str(env["task_tech"].id) in assigned_row["assigned_technician_ids"]

            list_mob = tc.get("/api/v1/workshops/technician/work-orders/")
            assert list_mob.status_code == status.HTTP_200_OK
            mob_ids = {row["id"] for row in list_mob.json()["results"]}
            assert mob_ids == {str(assigned_wo.id)}

            # show_all=true cannot bypass technician scoping
            list_mob_all = tc.get("/api/v1/workshops/technician/work-orders/?all=true")
            assert list_mob_all.status_code == status.HTTP_200_OK
            assert {row["id"] for row in list_mob_all.json()["results"]} == {str(assigned_wo.id)}

            # Unassigned work orders return 403 on both /manage/ and /technician/
            assert tc.get(f"/api/v1/workshops/manage/work-orders/{unassigned_wo.id}/").status_code == status.HTTP_403_FORBIDDEN
            assert tc.get(f"/api/v1/workshops/technician/work-orders/{unassigned_wo.id}/").status_code == status.HTTP_403_FORBIDDEN
            assert tc.post(
                f"/api/v1/workshops/technician/work-orders/{unassigned_wo.id}/status/",
                {"status": "IN_PROGRESS"},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN

            # Directory, lead tech assignment, task creation/deletion, part deletion, and change orders are 403
            assert tc.get("/api/v1/workshops/manage/technicians/").status_code == status.HTTP_403_FORBIDDEN
            assert tc.post(
                f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/assign-technician/",
                {"technician_id": str(env["other_tech"].id)},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
            assert tc.post(
                f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/tasks/",
                {"description": "Unauthorized task"},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN
            assert tc.delete(
                f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/tasks/{lead_task.id}/"
            ).status_code == status.HTTP_403_FORBIDDEN
            assert tc.post(
                f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/change-orders/",
                {"reason": "Tech trying to add charge", "line_items": [{"item_type": "LABOUR", "description": "Extra", "quantity": "1.00", "unit_price": "50.00"}]},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN

        # Non-lead task_tech CANNOT update lead_task or alter assignment/description on own task
        task_tech_client = APIClient()
        task_tech_client.force_authenticate(user=env["task_tech"])
        assert task_tech_client.patch(
            f"/api/v1/workshops/technician/work-orders/{assigned_wo.id}/tasks/{lead_task.id}/",
            {"status": "IN_PROGRESS"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert task_tech_client.patch(
            f"/api/v1/workshops/technician/work-orders/{assigned_wo.id}/tasks/{task_tech_task.id}/",
            {"assigned_technician_id": str(env["other_tech"].id)},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert task_tech_client.patch(
            f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/tasks/{task_tech_task.id}/",
            {"description": "Tampered desc"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN

        # Allowed execution update on own task
        assert task_tech_client.patch(
            f"/api/v1/workshops/technician/work-orders/{assigned_wo.id}/tasks/{task_tech_task.id}/",
            {"status": "COMPLETED", "actual_labour_minutes": 40},
            format="json",
        ).status_code == status.HTTP_200_OK

        # Cross-organisation SparePartListing cannot be consumed by technician
        assert task_tech_client.post(
            f"/api/v1/workshops/technician/work-orders/{assigned_wo.id}/parts/",
            {
                "part_name": "Stolen Org B Part",
                "quantity": "1.00",
                "unit_cost": "50.00",
                "inventory_item_id": str(env["foreign_listing"].id),
            },
            format="json",
        ).status_code == status.HTTP_404_NOT_FOUND

        # Quality inspection sign-off transitions
        lead_client = APIClient()
        lead_client.force_authenticate(user=env["lead_tech"])
        assert lead_client.post(
            f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/status/",
            {"status": "IN_PROGRESS"},
            format="json",
        ).status_code == status.HTTP_200_OK
        assert lead_client.post(
            f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/status/",
            {"status": "QUALITY_CHECK"},
            format="json",
        ).status_code == status.HTTP_200_OK

        # Mobile detail available_transitions hides COMPLETED, CANCELLED, and IN_PROGRESS rework for technician
        mob_detail = lead_client.get(f"/api/v1/workshops/technician/work-orders/{assigned_wo.id}/")
        assert mob_detail.status_code == status.HTTP_200_OK
        assert mob_detail.json()["available_transitions"] == []

        # Technician CANNOT complete, fail QC back to IN_PROGRESS, or cancel
        for forbidden_target in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.IN_PROGRESS, WorkOrderStatusChoices.CANCELLED):
            assert lead_client.post(
                f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/status/",
                {"status": forbidden_target},
                format="json",
            ).status_code == status.HTTP_403_FORBIDDEN

        # Workshop Admin CAN fail back for rework or (once tasks complete) sign off COMPLETED
        lead_client.patch(
            f"/api/v1/workshops/technician/work-orders/{assigned_wo.id}/tasks/{lead_task.id}/",
            {"status": "COMPLETED", "actual_labour_minutes": 50},
            format="json",
        )
        admin_client = APIClient()
        admin_client.force_authenticate(user=env["workshop_admin"])
        qc_pass_resp = admin_client.post(
            f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/status/",
            {"status": "COMPLETED", "quality_notes": "Admin QC pass"},
            format="json",
        )
        assert qc_pass_resp.status_code == status.HTTP_200_OK, qc_pass_resp.content

    def test_analyst_and_member_work_order_boundaries(self, workshop_rbac_env):
        env = workshop_rbac_env
        assigned_wo = env["assigned_wo"]

        # ANALYST: read-only visibility on work orders/parts/change orders/technicians, zero mutations, no mobile routes
        analyst_client = APIClient()
        analyst_client.force_authenticate(user=env["analyst"])
        assert analyst_client.get("/api/v1/workshops/manage/work-orders/").status_code == status.HTTP_200_OK
        assert analyst_client.get(f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/").status_code == status.HTTP_200_OK
        assert analyst_client.get(f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/parts/").status_code == status.HTTP_200_OK
        assert analyst_client.get(f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/change-orders/").status_code == status.HTTP_200_OK
        assert analyst_client.get("/api/v1/workshops/manage/technicians/").status_code == status.HTTP_200_OK

        assert analyst_client.get("/api/v1/workshops/technician/work-orders/").status_code == status.HTTP_403_FORBIDDEN
        assert analyst_client.post(
            f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/status/",
            {"status": "IN_PROGRESS"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN
        assert analyst_client.post(
            f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/parts/",
            {"part_name": "Oil", "quantity": "1.00", "unit_cost": "10.00"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN

        # MEMBER: blocked from ALL operational work order, technician, and change order endpoints
        member_client = APIClient()
        member_client.force_authenticate(user=env["member"])
        assert member_client.get("/api/v1/workshops/manage/work-orders/").status_code == status.HTTP_403_FORBIDDEN
        assert member_client.get(f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/").status_code == status.HTTP_403_FORBIDDEN
        assert member_client.get("/api/v1/workshops/manage/technicians/").status_code == status.HTTP_403_FORBIDDEN
        assert member_client.get("/api/v1/workshops/technician/work-orders/").status_code == status.HTTP_403_FORBIDDEN
        assert member_client.get(f"/api/v1/workshops/manage/work-orders/{assigned_wo.id}/change-orders/").status_code == status.HTTP_403_FORBIDDEN

    def test_dual_role_jwt_context_and_platform_staff_oversight_isolation(self, workshop_rbac_env):
        env = workshop_rbac_env

        # Give workshop owner dual BUYER role
        dual_owner = env["owner"]
        dual_owner.add_role(RoleChoices.BUYER)

        login_data = _jwt_login(dual_owner.email)
        workshop_token = login_data["tokens"]["access"]
        refresh_token = login_data["tokens"]["refresh"]
        if login_data["active_role"] != RoleChoices.WORKSHOP:
            sw = _bearer_client(workshop_token).post(
                "/api/v1/auth/switch-role/",
                {"role": RoleChoices.WORKSHOP, "refresh": refresh_token},
                format="json",
            )
            assert sw.status_code == status.HTTP_200_OK
            workshop_token = sw.json()["tokens"]["access"]
            refresh_token = sw.json()["tokens"]["refresh"]

        ws_client = _bearer_client(workshop_token)
        assert ws_client.get("/api/v1/workshops/manage/bookings/").status_code == status.HTTP_200_OK
        assert ws_client.get("/api/v1/workshops/manage/settlements/").status_code == status.HTTP_200_OK

        # Switch dual user into BUYER mode: ALL workshop management & technician routes must return 403
        sw_buyer = ws_client.post(
            "/api/v1/auth/switch-role/",
            {"role": RoleChoices.BUYER, "refresh": refresh_token},
            format="json",
        )
        assert sw_buyer.status_code == status.HTTP_200_OK
        buyer_mode_client = _bearer_client(sw_buyer.json()["tokens"]["access"])
        assert buyer_mode_client.get("/api/v1/workshops/manage/profile/").status_code == status.HTTP_403_FORBIDDEN
        assert buyer_mode_client.get("/api/v1/workshops/manage/bookings/").status_code == status.HTTP_403_FORBIDDEN
        assert buyer_mode_client.get("/api/v1/workshops/manage/work-orders/").status_code == status.HTTP_403_FORBIDDEN
        assert buyer_mode_client.get("/api/v1/workshops/manage/settlements/").status_code == status.HTTP_403_FORBIDDEN
        assert buyer_mode_client.get(
            f"/api/v1/workshops/technician/work-orders/{env['assigned_wo'].id}/"
        ).status_code == status.HTTP_403_FORBIDDEN
        assert buyer_mode_client.get(
            f"/api/v1/workshops/work-orders/{env['assigned_wo'].id}/settle/"
        ).status_code == status.HTTP_403_FORBIDDEN

        # Platform STAFF without workshop.oversight permission gets 403 everywhere in workshop management
        support_perm, _ = Permission.objects.get_or_create(
            code="support.ticket.manage",
            defaults={"name": "Support Ticket Manage", "category": "SUPPORT"},
        )
        oversight_perm, _ = Permission.objects.get_or_create(
            code="workshop.oversight",
            defaults={"name": "Workshop Oversight", "category": "WORKSHOPS"},
        )
        limited_role = StaffRole.objects.create(
            code="LIMITED_SUPPORT_WORKSHOP_TEST",
            name="Limited Support Test",
        )
        StaffRolePermission.objects.create(staff_role=limited_role, permission=support_perm)
        limited_staff = User.objects.create_user(
            email="limited.staff@driverxtra.test",
            password=PASSWORD,
            is_staff=True,
            is_email_verified=True,
            status=AccountStatusChoices.ACTIVE,
        )
        limited_staff.add_role(RoleChoices.STAFF)
        StaffProfile.objects.create(user=limited_staff, staff_role=limited_role)

        limited_client = APIClient()
        limited_client.force_authenticate(user=limited_staff)
        assert limited_client.get("/api/v1/workshops/manage/bookings/").status_code == status.HTTP_403_FORBIDDEN
        assert limited_client.get("/api/v1/workshops/manage/settlements/").status_code == status.HTTP_403_FORBIDDEN
        assert limited_client.get("/api/v1/workshops/admin/bookings/").status_code == status.HTTP_403_FORBIDDEN

        # Platform STAFF WITH workshop.oversight receives management oversight access
        oversight_role = StaffRole.objects.create(
            code="WORKSHOP_OVERSIGHT_TEST",
            name="Workshop Oversight Test",
        )
        StaffRolePermission.objects.create(staff_role=oversight_role, permission=oversight_perm)
        oversight_staff = User.objects.create_user(
            email="oversight.staff@driverxtra.test",
            password=PASSWORD,
            is_staff=True,
            is_email_verified=True,
            status=AccountStatusChoices.ACTIVE,
        )
        oversight_staff.add_role(RoleChoices.STAFF)
        StaffProfile.objects.create(user=oversight_staff, staff_role=oversight_role)

        oversight_client = APIClient()
        oversight_client.force_authenticate(user=oversight_staff)
        assert oversight_client.get(
            f"/api/v1/workshops/manage/bookings/?organisation_id={env['org_a'].id}"
        ).status_code == status.HTTP_200_OK
        assert oversight_client.get(
            f"/api/v1/workshops/manage/settlements/?organisation_id={env['org_a'].id}"
        ).status_code == status.HTTP_200_OK

    def test_messaging_and_refund_service_role_isolation(self, workshop_rbac_env):
        env = workshop_rbac_env
        booking = env["accepted_booking"]

        # Create conversation as workshop owner
        conv = get_or_create_conversation_for_booking(booking, env["owner"])
        assert conv is not None

        # MEMBER and ANALYST are blocked from opening booking conversations and see empty inbox
        for non_op in (env["member"], env["analyst"]):
            with pytest.raises(PermissionDenied):
                get_or_create_conversation_for_booking(booking, non_op)
            assert get_user_conversations(non_op).count() == 0

        # TECHNICIAN cannot initiate booking cancellation refund
        with pytest.raises(DjangoValidationError):
            WorkshopRefundService.process_booking_cancellation_refunds(
                booking,
                reason="Tech unauthorized cancel attempt",
                actor=env["lead_tech"],
            )


@pytest.mark.django_db
class TestWorkOrderServiceStatusAuthorization:
    """Direct service-layer RBAC and transition enforcement for WorkOrderService.update_status."""

    def test_assigned_technician_permitted_vs_prohibited_direct_service_transitions(self, workshop_rbac_env):
        env = workshop_rbac_env
        wo = env["assigned_wo"]

        # Unauthenticated / None actor is always rejected
        with pytest.raises(PermissionDenied):
            WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=None)

        # Assigned task technician can start and hold for parts via direct service call
        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=env["task_tech"])
        assert wo.status == WorkOrderStatusChoices.IN_PROGRESS

        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.AWAITING_PARTS, actor=env["task_tech"])
        assert wo.status == WorkOrderStatusChoices.AWAITING_PARTS

        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=env["lead_tech"])
        assert wo.status == WorkOrderStatusChoices.IN_PROGRESS

        # Assigned technician CANNOT cancel or complete even via direct service call
        for forbidden in (WorkOrderStatusChoices.CANCELLED, WorkOrderStatusChoices.COMPLETED):
            with pytest.raises(PermissionDenied):
                WorkOrderService.update_status(
                    wo,
                    forbidden,
                    actor=env["lead_tech"],
                    cancellation_reason="Tech bypass attempt",
                    quality_notes="Tech bypass attempt",
                )
            wo.refresh_from_db()
            assert wo.status == WorkOrderStatusChoices.IN_PROGRESS

        # Assigned technician CAN submit to QUALITY_CHECK
        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.QUALITY_CHECK, actor=env["lead_tech"])
        assert wo.status == WorkOrderStatusChoices.QUALITY_CHECK

        # Once in QUALITY_CHECK, assigned technician CANNOT reopen (IN_PROGRESS), complete (COMPLETED), or cancel (CANCELLED)
        for tech in (env["lead_tech"], env["task_tech"]):
            for forbidden in (
                WorkOrderStatusChoices.IN_PROGRESS,
                WorkOrderStatusChoices.COMPLETED,
                WorkOrderStatusChoices.CANCELLED,
            ):
                with pytest.raises(PermissionDenied):
                    WorkOrderService.update_status(wo, forbidden, actor=tech)
                wo.refresh_from_db()
                assert wo.status == WorkOrderStatusChoices.QUALITY_CHECK

                # Verify API endpoints and service-layer enforce identical 403 outcomes
                tc = APIClient()
                tc.force_authenticate(user=tech)
                assert tc.post(
                    f"/api/v1/workshops/manage/work-orders/{wo.id}/status/",
                    {"status": forbidden},
                    format="json",
                ).status_code == status.HTTP_403_FORBIDDEN
                assert tc.post(
                    f"/api/v1/workshops/technician/work-orders/{wo.id}/status/",
                    {"status": forbidden},
                    format="json",
                ).status_code == status.HTTP_403_FORBIDDEN

    def test_unassigned_technician_non_operational_roles_and_cross_tenant_blocked(self, workshop_rbac_env):
        env = workshop_rbac_env
        wo = env["assigned_wo"]

        blocked_actors = (
            env["other_tech"],  # Unassigned technician in same workshop
            env["analyst"],     # Read-only analyst
            env["member"],      # Read-only facility member
            env["buyer"],       # Customer
            env["owner_b"],     # Owner of another workshop
        )
        for actor in blocked_actors:
            for target_status in (
                WorkOrderStatusChoices.IN_PROGRESS,
                WorkOrderStatusChoices.QUALITY_CHECK,
                WorkOrderStatusChoices.COMPLETED,
                WorkOrderStatusChoices.CANCELLED,
            ):
                with pytest.raises(PermissionDenied):
                    WorkOrderService.update_status(wo, target_status, actor=actor)
                wo.refresh_from_db()
                assert wo.status == WorkOrderStatusChoices.ASSIGNED

    def test_owner_workshop_admin_and_platform_oversight_preserved_and_context_isolated(self, workshop_rbac_env):
        env = workshop_rbac_env
        wo = env["assigned_wo"]
        unassigned_wo = env["unassigned_wo"]

        # Create effective platform admin, permitted oversight staff, and non-oversight staff
        oversight_perm, _ = Permission.objects.get_or_create(
            code="workshop.oversight",
            defaults={"name": "Workshop Oversight", "category": "WORKSHOPS"},
        )
        support_perm, _ = Permission.objects.get_or_create(
            code="support.ticket.manage",
            defaults={"name": "Support Ticket Manage", "category": "SUPPORT"},
        )

        limited_role = StaffRole.objects.create(
            code="LIMITED_SERVICE_TEST",
            name="Limited Service Test",
        )
        StaffRolePermission.objects.create(staff_role=limited_role, permission=support_perm)
        limited_staff = User.objects.create_user(
            email="svc.limited@driverxtra.test",
            password=PASSWORD,
            is_staff=True,
            is_email_verified=True,
            status=AccountStatusChoices.ACTIVE,
        )
        limited_staff.add_role(RoleChoices.STAFF)
        StaffProfile.objects.create(user=limited_staff, staff_role=limited_role)

        oversight_role = StaffRole.objects.create(
            code="OVERSIGHT_SERVICE_TEST",
            name="Oversight Service Test",
        )
        StaffRolePermission.objects.create(staff_role=oversight_role, permission=oversight_perm)
        oversight_staff = User.objects.create_user(
            email="svc.oversight@driverxtra.test",
            password=PASSWORD,
            is_staff=True,
            is_email_verified=True,
            status=AccountStatusChoices.ACTIVE,
        )
        oversight_staff.add_role(RoleChoices.STAFF)
        StaffProfile.objects.create(user=oversight_staff, staff_role=oversight_role)

        platform_admin = User.objects.create_user(
            email="svc.admin@driverxtra.test",
            password=PASSWORD,
            is_staff=True,
            is_superuser=True,
            is_email_verified=True,
            status=AccountStatusChoices.ACTIVE,
        )
        platform_admin.add_role(RoleChoices.ADMIN)

        # Limited staff WITHOUT workshop.oversight must fail with PermissionDenied
        with pytest.raises(PermissionDenied):
            WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=limited_staff)

        # Dual-role owner switched into BUYER context must fail with PermissionDenied
        env["owner"]._token_active_role = RoleChoices.BUYER
        try:
            with pytest.raises(PermissionDenied):
                WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=env["owner"])
        finally:
            env["owner"]._token_active_role = RoleChoices.WORKSHOP

        # Dual-role oversight staff switched into BUYER context must fail with PermissionDenied
        oversight_staff._token_active_role = RoleChoices.BUYER
        try:
            with pytest.raises(PermissionDenied):
                WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=oversight_staff)
        finally:
            oversight_staff._token_active_role = RoleChoices.STAFF

        # Permitted managers & oversight preserve rework, completion, and cancellation
        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=env["workshop_admin"])
        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.QUALITY_CHECK, actor=env["lead_tech"])
        # Workshop ADMIN fails inspection back to IN_PROGRESS (rework)
        wo = WorkOrderService.update_status(
            wo,
            WorkOrderStatusChoices.IN_PROGRESS,
            actor=env["workshop_admin"],
            internal_notes="Needs torque re-check",
        )
        assert wo.status == WorkOrderStatusChoices.IN_PROGRESS

        # Resubmit and complete via oversight staff
        wo = WorkOrderService.update_status(wo, WorkOrderStatusChoices.QUALITY_CHECK, actor=env["lead_tech"])
        wo = WorkOrderService.update_status(
            wo,
            WorkOrderStatusChoices.COMPLETED,
            actor=oversight_staff,
            quality_notes="Authorized platform oversight sign-off",
        )
        assert wo.status == WorkOrderStatusChoices.COMPLETED

        # Workshop OWNER or effective platform ADMIN can cancel
        unassigned_wo = WorkOrderService.update_status(
            unassigned_wo,
            WorkOrderStatusChoices.CANCELLED,
            actor=platform_admin,
            cancellation_reason="Admin-authorized cancellation",
        )
        assert unassigned_wo.status == WorkOrderStatusChoices.CANCELLED

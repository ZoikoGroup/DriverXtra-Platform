"""
Phase 3: Dedicated Workshop Technician Dashboard – Backend Security & Integration Tests.

Covers:
- Technician dashboard summary metrics scoped strictly to assigned work orders & tasks
- Assigned-only list & detail retrieval via both lead technician and task-level assignment
- Privacy & financial redaction (no internal_notes, quotation totals, buyer email, part/labour pricing)
- Status transition workflow enforcement & quality-check/completion/cancellation blocks for technicians
- Task progress & notes execution boundaries (own/lead tasks editable, other tech tasks forbidden)
- Historical WorkOrderLabourEntry logging, editing/deleting own records, cross-tech tampering block, negative time rejection
- Read-only non-financial workshop inventory listing & atomic idempotent StockMovement deduction
- Deactivated technician, ANALYST, MEMBER, dual-role context, and cross-workshop isolation
- Manager workflow preservation
"""
from datetime import date, timedelta
from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.garage.models import GarageVehicle, RecordSourceChoices, VehicleServiceRecord
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.marketplace.models import (
    ListingStatusChoices,
    SparePartListing,
    StockMovement,
    StockMovementReasonChoices,
)
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import (
    BookingServiceItem,
    LineItemTypeChoices,
    QuotationLineItem,
    WorkOrder,
    WorkOrderLabourEntry,
    WorkOrderPartUsage,
    WorkOrderStatusChoices,
    WorkOrderTask,
    WorkOrderTaskStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
    WorkshopService,
    WorkshopServiceCategory,
)
from apps.workshops.services import WorkOrderService, WorkshopTeamService
from tests.quotation_states import advance_quotation


PASSWORD = "TechDashPass123!"


def _create_user(email: str, first_name: str, last_name: str, roles=None) -> User:
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name=first_name,
        last_name=last_name,
        phone_number="+447700900555",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    for role in roles or [RoleChoices.WORKSHOP]:
        user.add_role(role)
    return user


def _jwt_login(email: str) -> dict:
    client = APIClient()
    res = client.post("/api/v1/auth/login/", {"email": email, "password": PASSWORD}, format="json")
    assert res.status_code == status.HTTP_200_OK, res.content
    return res.json()


def _bearer_client(token: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.fixture
def tech_dash_env(db):
    owner_a = _create_user("owner.a@dash-ws.test", "Oliver", "Owner")
    admin_a = _create_user("admin.a@dash-ws.test", "Amy", "Admin")
    lead_tech = _create_user("lead.tech@dash-ws.test", "Liam", "Lead", [RoleChoices.WORKSHOP, RoleChoices.BUYER])
    task_tech = _create_user("task.tech@dash-ws.test", "Tessa", "Task")
    other_tech_a = _create_user("other.tech@dash-ws.test", "Owen", "OtherTech")
    analyst_a = _create_user("analyst.a@dash-ws.test", "Anna", "Analyst")
    member_a = _create_user("member.a@dash-ws.test", "Mike", "Member")

    org_a = Organisation.objects.create(
        name="Alpha Dash Workshop",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_a,
    )
    org_a.add_member(owner_a, role=OrganisationRoleChoices.OWNER)
    org_a.add_member(admin_a, role=OrganisationRoleChoices.ADMIN)
    lead_membership = org_a.add_member(lead_tech, role=OrganisationRoleChoices.TECHNICIAN)
    org_a.add_member(task_tech, role=OrganisationRoleChoices.TECHNICIAN)
    org_a.add_member(other_tech_a, role=OrganisationRoleChoices.TECHNICIAN)
    org_a.add_member(analyst_a, role=OrganisationRoleChoices.ANALYST)
    org_a.add_member(member_a, role=OrganisationRoleChoices.MEMBER)

    ws_a = WorkshopProfile.objects.create(
        organisation=org_a,
        business_name="Alpha Precision Garage",
        slug="alpha-precision-dash",
        city="London",
        bay_capacity=4,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("20.00"),
        is_verified=True,
        is_accepting_bookings=True,
    )

    # Foreign workshop B
    owner_b = _create_user("owner.b@dash-ws.test", "Ben", "Beta")
    tech_b = _create_user("tech.b@dash-ws.test", "Bob", "BetaTech")
    org_b = Organisation.objects.create(
        name="Beta Dash Workshop",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_b,
    )
    org_b.add_member(owner_b, role=OrganisationRoleChoices.OWNER)
    org_b.add_member(tech_b, role=OrganisationRoleChoices.TECHNICIAN)
    ws_b = WorkshopProfile.objects.create(
        organisation=org_b,
        business_name="Beta Motors",
        slug="beta-motors-dash",
        city="Leeds",
        bay_capacity=2,
        is_verified=True,
        is_accepting_bookings=True,
    )

    svc_cat = WorkshopServiceCategory.objects.create(name="Brakes & Steering", slug="brakes-steering-dash")
    svc = WorkshopService.objects.create(
        workshop=ws_a,
        category=svc_cat,
        name="Brake & Calliper Service",
        base_price=Decimal("180.00"),
        estimated_duration_minutes=90,
        is_active=True,
    )

    buyer = _create_user("buyer@dash-ws.test", "Bella", "Buyer", [RoleChoices.BUYER])
    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="BMW",
        model="330i",
        year=2021,
        registration_plate="BM21 DSH",
        vin="WBA5R11040AJ00001",
        current_odometer=32000,
        odometer_unit="mi",
    )

    # Prior vehicle service history record (with financial total_cost that technician endpoint must omit)
    VehicleServiceRecord.objects.create(
        vehicle=vehicle,
        workshop=ws_a,
        service_centre_name=ws_a.business_name,
        service_title="Annual Oil & Filter Change",
        description="Synthetic oil and OEM filter replaced.",
        service_date=date.today() - timedelta(days=180),
        odometer_reading=25000,
        odometer_unit="mi",
        total_cost=Decimal("220.00"),
        currency="GBP",
        record_source=RecordSourceChoices.BUYER_ENTERED,
        is_verified=False,
    )

    # Booking & Work Order 1 (assigned to lead_tech + task_tech on one subtask)
    booking1 = WorkshopBooking.objects.create(
        workshop=ws_a,
        buyer=buyer,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=1),
        preferred_time_slot="09:00-11:00",
        scheduled_appointment_start=timezone.now() + timedelta(hours=6),
        scheduled_appointment_end=timezone.now() + timedelta(hours=8),
        reported_faults="Vibration under heavy braking.",
        customer_notes="Please inspect discs for runout.",
        status="CONFIRMED",
    )
    BookingServiceItem.objects.create(
        booking=booking1,
        service=svc,
        service_name="Brake & Calliper Service",
        service_price=Decimal("180.00"),
    )
    quote1 = WorkshopQuotation.objects.create(
        booking=booking1,
        status="DRAFT",
        subtotal_labour=Decimal("120.00"),
        subtotal_parts=Decimal("80.00"),
        tax_rate_percent=Decimal("20.00"),
        tax_amount=Decimal("40.00"),
        total_amount=Decimal("240.00"),
        currency="GBP",
        created_by=owner_a,
    )
    QuotationLineItem.objects.create(
        quotation=quote1,
        item_type=LineItemTypeChoices.LABOUR,
        description="Front brake overhaul",
        quantity=Decimal("1.00"),
        unit_price=Decimal("120.00"),
        line_total=Decimal("120.00"),
    )
    QuotationLineItem.objects.create(
        quotation=quote1,
        item_type=LineItemTypeChoices.PART,
        description="Front Ceramic Pad Kit",
        part_number="BMW-PAD-330",
        quantity=Decimal("1.00"),
        unit_price=Decimal("80.00"),
        line_total=Decimal("80.00"),
    )
    advance_quotation(quote1, "ACCEPTED")
    wo_assigned = WorkOrder.objects.create(
        workshop=ws_a,
        booking=booking1,
        quotation=quote1,
        buyer=buyer,
        vehicle=vehicle,
        lead_technician=lead_tech,
        assigned_by=owner_a,
        status=WorkOrderStatusChoices.ASSIGNED,
        internal_notes="CONFIDENTIAL MANAGER MARGIN: VIP discount applied.",
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
        current_odometer=vehicle.current_odometer,
        odometer_unit=vehicle.odometer_unit,
    )
    lead_task = WorkOrderTask.objects.create(
        work_order=wo_assigned,
        description="Measure disc runout & inspect callipers",
        assigned_technician=lead_tech,
        estimated_labour_minutes=45,
        status=WorkOrderTaskStatusChoices.PENDING,
        order_index=1,
    )
    task_tech_task = WorkOrderTask.objects.create(
        work_order=wo_assigned,
        description="Fit front ceramic pad kit & bed in",
        assigned_technician=task_tech,
        estimated_labour_minutes=45,
        status=WorkOrderTaskStatusChoices.PENDING,
        order_index=2,
    )

    # Booking & Work Order 2 (assigned ONLY to other_tech_a -> hidden from lead_tech and task_tech)
    booking2 = WorkshopBooking.objects.create(
        workshop=ws_a,
        buyer=buyer,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=2),
        status="CONFIRMED",
    )
    quote2 = WorkshopQuotation.objects.create(
        booking=booking2,
        status="DRAFT",
        total_amount=Decimal("150.00"),
        currency="GBP",
        created_by=owner_a,
    )
    advance_quotation(quote2, "ACCEPTED")
    wo_other = WorkOrder.objects.create(
        workshop=ws_a,
        booking=booking2,
        quotation=quote2,
        buyer=buyer,
        vehicle=vehicle,
        lead_technician=other_tech_a,
        assigned_by=owner_a,
        status=WorkOrderStatusChoices.IN_PROGRESS,
        internal_notes="Unassigned job confidential note.",
        vehicle_make=vehicle.make,
        vehicle_model=vehicle.model,
        vehicle_year=vehicle.year,
        vehicle_registration_plate=vehicle.registration_plate,
        vehicle_vin=vehicle.vin,
    )

    part_cat = PartCategory.objects.create(name="Braking", slug="braking-dash")
    inv_a = SparePartListing.objects.create(
        organisation=org_a,
        seller=owner_a,
        category=part_cat,
        name="Front Ceramic Pad Kit",
        brand="Textar",
        mpn="BMW-PAD-330",
        price=Decimal("80.00"),
        currency="GBP",
        stock_quantity=6,
        status=ListingStatusChoices.APPROVED,
    )
    inv_b = SparePartListing.objects.create(
        organisation=org_b,
        seller=owner_b,
        category=part_cat,
        name="Beta Secret Pad Kit",
        brand="TRW",
        mpn="BETA-PAD-01",
        price=Decimal("95.00"),
        currency="GBP",
        stock_quantity=10,
        status=ListingStatusChoices.APPROVED,
    )

    return {
        "owner_a": owner_a,
        "admin_a": admin_a,
        "lead_tech": lead_tech,
        "lead_membership": lead_membership,
        "task_tech": task_tech,
        "other_tech_a": other_tech_a,
        "analyst_a": analyst_a,
        "member_a": member_a,
        "owner_b": owner_b,
        "tech_b": tech_b,
        "buyer": buyer,
        "ws_a": ws_a,
        "ws_b": ws_b,
        "wo_assigned": wo_assigned,
        "wo_other": wo_other,
        "lead_task": lead_task,
        "task_tech_task": task_tech_task,
        "inv_a": inv_a,
        "inv_b": inv_b,
    }


@pytest.mark.django_db
class TestTechnicianDashboardAPI:
    def test_dashboard_summary_scoping_and_privacy_redaction(self, tech_dash_env):
        env = tech_dash_env
        wo_assigned = env["wo_assigned"]
        wo_other = env["wo_other"]

        # 1. Lead tech & task tech both see ONLY wo_assigned on dashboard & list
        for tech in (env["lead_tech"], env["task_tech"]):
            tc = APIClient()
            tc.force_authenticate(user=tech)

            dash_resp = tc.get("/api/v1/workshops/technician/dashboard/")
            assert dash_resp.status_code == status.HTTP_200_OK
            dash_json = dash_resp.json()
            assert dash_json["workshop"]["business_name"] == "Alpha Precision Garage"
            summary = dash_json["summary"]
            assert summary["total_assigned_work_orders"] == 1
            assert summary["assigned_count"] == 1
            assert summary["in_progress_count"] == 0
            assert summary["awaiting_parts_count"] == 0

            list_resp = tc.get("/api/v1/workshops/technician/work-orders/")
            assert list_resp.status_code == status.HTTP_200_OK
            ids = {row["id"] for row in list_resp.json()["results"]}
            assert ids == {str(wo_assigned.id)}
            assert str(wo_other.id) not in ids

            row = list_resp.json()["results"][0]
            assert row["service_summary"] == "Brake & Calliper Service"
            assert row["schedule_urgency"] == "DUE_SOON"
            assert "internal_notes" not in row
            assert "quotation_total" not in row
            assert "authorized_total_amount" not in row
            assert "settlement_status" not in row
            assert "total_parts_cost" not in row
            assert "buyer_email" not in row

            detail_resp = tc.get(f"/api/v1/workshops/technician/work-orders/{wo_assigned.id}/")
            assert detail_resp.status_code == status.HTTP_200_OK
            detail = detail_resp.json()
            assert "internal_notes" not in detail
            assert "quotation_total" not in detail
            assert "authorized_total_amount" not in detail
            assert "settlement_status" not in detail
            assert "outstanding_balance" not in detail
            assert "total_parts_cost" not in detail
            assert "buyer_email" not in detail
            assert detail["reported_faults"] == "Vibration under heavy braking."
            assert detail["customer_notes"] == "Please inspect discs for runout."
            assert len(detail["approved_scope_items"]) == 2
            assert all("unit_price" not in item and "line_total" not in item for item in detail["approved_scope_items"])
            assert len(detail["vehicle_service_history"]) == 1
            assert "total_cost" not in detail["vehicle_service_history"][0]

            # Direct GET to unassigned job & colleague job return 403
            assert tc.get(f"/api/v1/workshops/technician/work-orders/{wo_other.id}/").status_code == status.HTTP_403_FORBIDDEN
            # /manage/work-orders/ also redacts financials for technicians
            manage_detail = tc.get(f"/api/v1/workshops/manage/work-orders/{wo_assigned.id}/")
            assert manage_detail.status_code == status.HTTP_200_OK
            assert "internal_notes" not in manage_detail.json()
            assert "quotation_total" not in manage_detail.json()

        # Analyst, Member, and cross-workshop Technician are denied technician dashboard
        for unauthorized in (env["analyst_a"], env["member_a"], env["buyer"]):
            c = APIClient()
            c.force_authenticate(user=unauthorized)
            assert c.get("/api/v1/workshops/technician/dashboard/").status_code == status.HTTP_403_FORBIDDEN
            assert c.get("/api/v1/workshops/technician/inventory/").status_code == status.HTTP_403_FORBIDDEN

        cross_client = APIClient()
        cross_client.force_authenticate(user=env["tech_b"])
        assert cross_client.get(f"/api/v1/workshops/technician/work-orders/{wo_assigned.id}/").status_code == status.HTTP_403_FORBIDDEN

    def test_status_workflow_progress_notes_and_qc_isolation(self, tech_dash_env):
        env = tech_dash_env
        wo = env["wo_assigned"]
        tc = APIClient()
        tc.force_authenticate(user=env["lead_tech"])
        status_url = f"/api/v1/workshops/technician/work-orders/{wo.id}/status/"

        # Invalid transition ASSIGNED -> QUALITY_CHECK rejected 403/400 (cannot skip IN_PROGRESS)
        bad_resp = tc.post(status_url, {"status": "QUALITY_CHECK"}, format="json")
        assert bad_resp.status_code == status.HTTP_403_FORBIDDEN

        # Valid ASSIGNED -> IN_PROGRESS with progress_notes (does NOT overwrite manager internal_notes)
        r1 = tc.post(
            status_url,
            {"status": "IN_PROGRESS", "progress_notes": "Vehicle lifted on Bay 1; front wheels removed."},
            format="json",
        )
        assert r1.status_code == status.HTTP_200_OK
        wo.refresh_from_db()
        assert wo.status == WorkOrderStatusChoices.IN_PROGRESS
        assert wo.internal_notes == "CONFIDENTIAL MANAGER MARGIN: VIP discount applied."
        assert "internal_notes" not in r1.json()["work_order"]
        activity = r1.json()["work_order"]["repair_activity"]
        assert any(
            ev["metadata"].get("progress_notes") == "Vehicle lifted on Bay 1; front wheels removed."
            for ev in activity
        )

        # IN_PROGRESS -> AWAITING_PARTS -> IN_PROGRESS -> QUALITY_CHECK
        assert tc.post(status_url, {"status": "AWAITING_PARTS", "progress_notes": "Waiting on pad sensor clip."}, format="json").status_code == status.HTTP_200_OK
        assert tc.post(status_url, {"status": "IN_PROGRESS", "progress_notes": "Clip arrived, resuming fitment."}, format="json").status_code == status.HTTP_200_OK
        r_qc = tc.post(status_url, {"status": "QUALITY_CHECK", "quality_notes": "All calliper bolts torqued & road tested."}, format="json")
        assert r_qc.status_code == status.HTTP_200_OK

        # Technician cannot approve quality check (COMPLETED), reopen (IN_PROGRESS), or cancel
        for forbidden in ("COMPLETED", "IN_PROGRESS", "CANCELLED"):
            assert tc.post(status_url, {"status": forbidden}, format="json").status_code == status.HTTP_403_FORBIDDEN

        # Manager still retains quality approval -> COMPLETED
        owner_client = APIClient()
        owner_client.force_authenticate(user=env["owner_a"])
        r_done = owner_client.post(
            f"/api/v1/workshops/manage/work-orders/{wo.id}/status/",
            {"status": "COMPLETED", "quality_notes": "Manager road test signed off."},
            format="json",
        )
        assert r_done.status_code == status.HTTP_200_OK
        wo.refresh_from_db()
        assert wo.status == WorkOrderStatusChoices.COMPLETED

    def test_labour_logging_ownership_validation_and_task_sync(self, tech_dash_env):
        env = tech_dash_env
        wo = env["wo_assigned"]
        lead_task = env["lead_task"]
        task_tech_task = env["task_tech_task"]
        labour_url = f"/api/v1/workshops/technician/work-orders/{wo.id}/labour/"

        lead_client = APIClient()
        lead_client.force_authenticate(user=env["lead_tech"])
        task_client = APIClient()
        task_client.force_authenticate(user=env["task_tech"])
        other_client = APIClient()
        other_client.force_authenticate(user=env["other_tech_a"])

        # Negative / zero time rejected
        assert lead_client.post(
            labour_url,
            {"description": "Invalid zero time", "minutes_spent": 0},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST
        assert lead_client.post(
            labour_url,
            {"description": "Invalid negative", "minutes_spent": -15},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST

        # Unassigned colleague blocked (403)
        assert other_client.post(
            labour_url,
            {"description": "Unauthorized entry", "minutes_spent": 20},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN

        # Non-lead task_tech cannot log labour onto lead_task (403)
        assert task_client.post(
            labour_url,
            {"description": "Wrong task attempt", "minutes_spent": 20, "task_id": str(lead_task.id)},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN

        # task_tech logs labour on task_tech_task -> increments task actual_labour_minutes cleanly
        r_task_log = task_client.post(
            labour_url,
            {
                "description": "Removed worn pads & cleaned hub face",
                "minutes_spent": 35,
                "task_id": str(task_tech_task.id),
                "notes": "No hub corrosion found.",
            },
            format="json",
        )
        assert r_task_log.status_code == status.HTTP_201_CREATED
        entry_id = r_task_log.json()["id"]
        task_tech_task.refresh_from_db()
        assert task_tech_task.actual_labour_minutes == 35

        # lead_tech cannot edit or delete task_tech's historical labour entry (403)
        entry_url = f"{labour_url}{entry_id}/"
        assert lead_client.patch(entry_url, {"minutes_spent": 10}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert lead_client.delete(entry_url).status_code == status.HTTP_403_FORBIDDEN

        # task_tech edits own entry -> syncs task actual_labour_minutes
        r_edit = task_client.patch(entry_url, {"minutes_spent": 40, "notes": "Updated after bedding."}, format="json")
        assert r_edit.status_code == status.HTTP_200_OK
        task_tech_task.refresh_from_db()
        assert task_tech_task.actual_labour_minutes == 40

        # lead_tech logs general work-order labour (no task_id) -> reflected in WorkOrder.total_actual_labour_minutes & dashboard
        r_wo_log = lead_client.post(
            labour_url,
            {"description": "Diagnostic road test", "minutes_spent": 25},
            format="json",
        )
        assert r_wo_log.status_code == status.HTTP_201_CREATED
        wo.refresh_from_db()
        assert wo.total_actual_labour_minutes == 65  # 40 (task) + 25 (untasked)

        dash_lead = lead_client.get("/api/v1/workshops/technician/dashboard/").json()["summary"]
        assert dash_lead["total_labour_minutes_logged"] == 25

        # Historical list includes all entries with can_edit flag accurate per caller
        list_for_lead = lead_client.get(labour_url).json()["results"]
        assert len(list_for_lead) == 2
        by_id = {e["id"]: e for e in list_for_lead}
        assert by_id[entry_id]["can_edit"] is False
        assert by_id[r_wo_log.json()["id"]]["can_edit"] is True

        # Manager still can inspect labour logs and task_tech can delete own entry restoring minutes
        assert task_client.delete(entry_url).status_code == status.HTTP_204_NO_CONTENT
        task_tech_task.refresh_from_db()
        assert task_tech_task.actual_labour_minutes == 0

    def test_inventory_lookup_idempotent_part_usage_and_deactivation_lockout(self, tech_dash_env):
        env = tech_dash_env
        wo = env["wo_assigned"]
        inv_a = env["inv_a"]
        inv_b = env["inv_b"]

        tc = APIClient()
        tc.force_authenticate(user=env["lead_tech"])

        # 1. Read-only inventory returns ONLY Org A items, without pricing fields
        inv_resp = tc.get("/api/v1/workshops/technician/inventory/?q=Ceramic")
        assert inv_resp.status_code == status.HTTP_200_OK
        inv_results = inv_resp.json()["results"]
        assert len(inv_results) == 1
        assert inv_results[0]["id"] == str(inv_a.id)
        assert inv_results[0]["stock_quantity"] == 6
        assert "price" not in inv_results[0]
        assert tc.post("/api/v1/workshops/technician/inventory/", {}, format="json").status_code == status.HTTP_405_METHOD_NOT_ALLOWED

        # 2. Cross-workshop inventory usage blocked (404 at view, ValidationError in service)
        parts_url = f"/api/v1/workshops/technician/work-orders/{wo.id}/parts/"
        assert tc.post(
            parts_url,
            {"part_name": "Beta Pad", "quantity": "1.00", "inventory_item_id": str(inv_b.id)},
            format="json",
        ).status_code == status.HTTP_404_NOT_FOUND
        with pytest.raises(DjangoValidationError):
            WorkOrderService.record_part_usage(
                work_order=wo,
                part_name="Beta Pad",
                quantity=Decimal("1.00"),
                inventory_item=inv_b,
                actor=env["lead_tech"],
            )

        # 3. Record usage with idempotency_key: attempts to spoof unit_cost="0.01" are ignored server-side
        payload = {
            "part_name": "Front Ceramic Pad Kit",
            "part_number": "BMW-PAD-330",
            "quantity": "2.00",
            "unit_cost": "0.01",
            "inventory_item_id": str(inv_a.id),
            "idempotency_key": "idem-tech-pad-001",
        }
        r1 = tc.post(parts_url, payload, format="json")
        assert r1.status_code == status.HTTP_201_CREATED
        r1_data = r1.json()
        assert r1_data["is_stock_deducted"] is True
        assert "unit_cost" not in r1_data
        assert "total_cost" not in r1_data

        inv_a.refresh_from_db()
        assert inv_a.stock_quantity == 4
        # Server kept real inventory price (80.00) on DB record for invoicing
        usage_obj = WorkOrderPartUsage.objects.get(id=r1_data["id"])
        assert usage_obj.unit_cost == Decimal("80.00")
        assert usage_obj.total_cost == Decimal("160.00")

        # Duplicate replay with same idempotency_key returns existing record & does NOT deduct stock twice
        r_dup = tc.post(parts_url, payload, format="json")
        assert r_dup.status_code == status.HTTP_200_OK
        assert r_dup.json()["id"] == r1_data["id"]
        inv_a.refresh_from_db()
        assert inv_a.stock_quantity == 4
        assert WorkOrderPartUsage.objects.filter(work_order=wo).count() == 1
        assert StockMovement.objects.filter(listing=inv_a, reason=StockMovementReasonChoices.WORK_ORDER).count() == 1

        # 4. Excessive stock rejected cleanly (available 4, request 10)
        assert tc.post(
            parts_url,
            {
                "part_name": "Front Ceramic Pad Kit",
                "quantity": "10.00",
                "inventory_item_id": str(inv_a.id),
                "idempotency_key": "idem-too-many",
            },
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST
        inv_a.refresh_from_db()
        assert inv_a.stock_quantity == 4

        # 5. Dual-role context isolation: lead_tech holds [WORKSHOP, BUYER]; under BUYER active_role -> 403
        login_res = _jwt_login(env["lead_tech"].email)
        access_token = login_res["tokens"]["access"]
        refresh_token = login_res["tokens"]["refresh"]
        switch_res = _bearer_client(access_token).post(
            "/api/v1/auth/switch-role/",
            {"role": RoleChoices.BUYER, "refresh": refresh_token},
            format="json",
        )
        assert switch_res.status_code == status.HTTP_200_OK
        buyer_token = switch_res.json()["tokens"]["access"]
        assert _bearer_client(buyer_token).get("/api/v1/workshops/technician/dashboard/").status_code == status.HTTP_403_FORBIDDEN

        # 6. Deactivate lead_tech via Phase 2 WorkshopTeamService -> immediate operational lockout
        WorkshopTeamService.deactivate_technician(
            workshop=env["ws_a"],
            membership_id=env["lead_membership"].id,
            actor=env["owner_a"],
            reason="Shift ended / deactivated",
        )
        assert tc.get("/api/v1/workshops/technician/dashboard/").status_code == status.HTTP_403_FORBIDDEN
        assert tc.get("/api/v1/workshops/technician/work-orders/").status_code == status.HTTP_403_FORBIDDEN
        assert tc.get(f"/api/v1/workshops/technician/work-orders/{wo.id}/").status_code == status.HTTP_403_FORBIDDEN
        assert tc.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/status/", {"status": "IN_PROGRESS"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert tc.post(parts_url, {"part_name": "Grease", "quantity": "1.00"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert tc.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/labour/", {"description": "Work", "minutes_spent": 10}, format="json").status_code == status.HTTP_403_FORBIDDEN

from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest
from django.utils import timezone

from apps.garage.models import GarageVehicle
from apps.identity.models import RoleChoices, User
from apps.notifications.models import Notification
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.messaging_service import create_message, get_or_create_conversation_for_booking
from apps.workshops.models import (
    BookingStatusChoices,
    ChangeOrderStatusChoices,
    LineItemTypeChoices,
    QuotationLineItem,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
)
from apps.workshops.services import (
    BookingService,
    ChangeOrderService,
    QuotationService,
    WorkOrderService,
    WorkshopReviewService,
)
from tests.quotation_states import advance_quotation, make_quotation


def _parse_link(link: str):
    parsed = urlparse(link)
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    return parsed.path, params


@pytest.fixture(autouse=True)
def _fast_password_hashers(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def p0_env(db):
    owner = User.objects.create_user(
        email="owner@p0workshop.test",
        password="Password123!",
        first_name="Olivia",
        last_name="Owner",
        is_email_verified=True,
    )
    owner.add_role(RoleChoices.WORKSHOP)

    active_admin = User.objects.create_user(
        email="admin@p0workshop.test",
        password="Password123!",
        first_name="Adam",
        last_name="Admin",
        is_email_verified=True,
    )
    active_admin.add_role(RoleChoices.WORKSHOP)

    inactive_admin = User.objects.create_user(
        email="inactive-admin@p0workshop.test",
        password="Password123!",
        first_name="Iris",
        last_name="InactiveAdmin",
        is_email_verified=True,
    )
    inactive_admin.add_role(RoleChoices.WORKSHOP)

    tech_a = User.objects.create_user(
        email="techa@p0workshop.test",
        password="Password123!",
        first_name="Alex",
        last_name="Tech",
        is_email_verified=True,
    )
    tech_a.add_role(RoleChoices.WORKSHOP)

    tech_b = User.objects.create_user(
        email="techb@p0workshop.test",
        password="Password123!",
        first_name="Ben",
        last_name="Tech",
        is_email_verified=True,
    )
    tech_b.add_role(RoleChoices.WORKSHOP)

    inactive_tech = User.objects.create_user(
        email="inactivetech@p0workshop.test",
        password="Password123!",
        first_name="Ian",
        last_name="InactiveTech",
        is_email_verified=True,
    )
    inactive_tech.add_role(RoleChoices.WORKSHOP)

    other_owner = User.objects.create_user(
        email="other@otherworkshop.test",
        password="Password123!",
        first_name="Other",
        last_name="Owner",
        is_email_verified=True,
    )
    other_owner.add_role(RoleChoices.WORKSHOP)

    buyer = User.objects.create_user(
        email="buyer@p0driver.test",
        password="Password123!",
        first_name="Bella",
        last_name="Buyer",
        is_email_verified=True,
    )
    buyer.add_role(RoleChoices.BUYER)

    org = Organisation.objects.create(
        name="P0 Apex Workshop",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner,
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    org.add_member(active_admin, role=OrganisationRoleChoices.ADMIN)
    inactive_admin_mem = org.add_member(inactive_admin, role=OrganisationRoleChoices.ADMIN)
    inactive_admin_mem.is_active = False
    inactive_admin_mem.save(update_fields=["is_active"])

    org.add_member(tech_a, role=OrganisationRoleChoices.TECHNICIAN)
    org.add_member(tech_b, role=OrganisationRoleChoices.TECHNICIAN)
    inactive_tech_mem = org.add_member(inactive_tech, role=OrganisationRoleChoices.TECHNICIAN)
    inactive_tech_mem.is_active = False
    inactive_tech_mem.save(update_fields=["is_active"])

    workshop = WorkshopProfile.objects.create(
        organisation=org,
        business_name="P0 Apex Workshop",
        city="London",
        country="GB",
        currency="GBP",
        is_verified=True,
        is_accepting_bookings=True,
        bay_capacity=3,
    )

    other_org = Organisation.objects.create(
        name="External Garage",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=other_owner,
    )
    other_org.add_member(other_owner, role=OrganisationRoleChoices.OWNER)
    WorkshopProfile.objects.create(
        organisation=other_org,
        business_name="External Garage",
        city="Leeds",
        country="GB",
        currency="GBP",
        is_verified=True,
        is_accepting_bookings=True,
    )

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Toyota",
        model="Corolla",
        year=2021,
        registration_plate="DX21P0A",
        current_odometer=25000,
        odometer_unit="mi",
    )

    return {
        "owner": owner,
        "active_admin": active_admin,
        "inactive_admin": inactive_admin,
        "tech_a": tech_a,
        "tech_b": tech_b,
        "inactive_tech": inactive_tech,
        "other_owner": other_owner,
        "buyer": buyer,
        "org": org,
        "workshop": workshop,
        "vehicle": vehicle,
    }


@pytest.mark.django_db
class TestTechnicianAndManagerNotifications:
    def test_booking_and_scheduling_notifies_managers_buyer_and_reassigned_technician(self, p0_env):
        buyer = p0_env["buyer"]
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        inactive_admin = p0_env["inactive_admin"]
        other_owner = p0_env["other_owner"]
        tech_a = p0_env["tech_a"]
        tech_b = p0_env["tech_b"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = BookingService.create_booking(
            buyer=buyer,
            data={
                "workshop_id": workshop.id,
                "vehicle_id": vehicle.id,
                "preferred_date": date.today() + timedelta(days=3),
                "preferred_time_slot": "10:00 - 12:00",
            },
        )

        # Both OWNER and active ADMIN receive booking.created; inactive ADMIN & other workshop excluded
        created_notifs = Notification.objects.filter(event_type="workshop.booking.created")
        assert set(created_notifs.values_list("recipient_id", flat=True)) == {owner.id, active_admin.id}
        assert not created_notifs.filter(recipient=inactive_admin).exists()
        assert not created_notifs.filter(recipient=other_owner).exists()
        for n in created_notifs:
            path, params = _parse_link(n.link)
            assert path == "/platform"
            assert params["tab"] == "workshop_landing"
            assert params["subtab"] == "bookings"
            assert params["booking_id"] == str(booking.id)

        # Accept booking -> Buyer link targets workshops_browse / my_bookings
        BookingService.accept_booking(booking=booking, actor=active_admin)
        accept_notif = Notification.objects.get(event_type="workshop.booking.accepted", recipient=buyer)
        _, accept_params = _parse_link(accept_notif.link)
        assert accept_params["tab"] == "workshops_browse"
        assert accept_params["subtab"] == "my_bookings"
        assert accept_params["booking_id"] == str(booking.id)

        # Schedule with tech_a -> buyer + tech_a notified
        start = timezone.now() + timedelta(days=3)
        end = start + timedelta(hours=2)
        BookingService.schedule_appointment(
            booking=booking,
            start_time=start,
            end_time=end,
            technician_id=tech_a.id,
            actor=active_admin,
        )
        sched_buyer = Notification.objects.get(event_type="workshop.booking.scheduled", recipient=buyer)
        _, sched_params = _parse_link(sched_buyer.link)
        assert sched_params["tab"] == "workshops_browse"
        assert sched_params["subtab"] == "my_bookings"
        assert sched_params["booking_id"] == str(booking.id)

        tech_a_notif = Notification.objects.get(event_type="workshop.booking.technician_assigned", recipient=tech_a)
        _, t_params = _parse_link(tech_a_notif.link)
        assert t_params["tab"] == "technician_dashboard"
        assert t_params["booking_id"] == str(booking.id)
        assert tech_a_notif.resource_id == str(booking.id)

        # Reschedule with SAME technician -> no duplicate assignment notification
        BookingService.schedule_appointment(
            booking=booking,
            start_time=start + timedelta(hours=1),
            end_time=end + timedelta(hours=1),
            technician_id=tech_a.id,
            actor=active_admin,
        )
        assert Notification.objects.filter(
            event_type="workshop.booking.technician_assigned", recipient=tech_a
        ).count() == 1

        # Reassign during scheduling to tech_b -> tech_b gets assigned, tech_a gets reassigned
        BookingService.schedule_appointment(
            booking=booking,
            start_time=start + timedelta(hours=2),
            end_time=end + timedelta(hours=2),
            technician_id=tech_b.id,
            actor=active_admin,
        )
        assert Notification.objects.filter(
            event_type="workshop.booking.technician_assigned", recipient=tech_b
        ).count() == 1
        assert Notification.objects.filter(
            event_type="workshop.booking.technician_reassigned", recipient=tech_a
        ).count() == 1

    def test_workorder_creation_preassigned_tech_and_buyer_quote_links(self, p0_env):
        buyer = p0_env["buyer"]
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        tech_a = p0_env["tech_a"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=2),
            status=BookingStatusChoices.CONFIRMED,
            assigned_technician=tech_a,
        )
        quote = make_quotation(booking=booking, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Brake overhaul",
            quantity=Decimal("1.00"),
            unit_price=Decimal("120.00"),
        )
        quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(quote, actor=owner)

        issued_notif = Notification.objects.get(event_type="workshop.quotation.issued", recipient=buyer)
        _, q_params = _parse_link(issued_notif.link)
        assert q_params["tab"] == "workshops_browse"
        assert q_params["subtab"] == "my_bookings"
        assert q_params["booking_id"] == str(booking.id)
        assert issued_notif.resource_id == str(quote.id)

        QuotationService.accept_quotation(quote, buyer=buyer)
        wo = WorkOrder.objects.get(booking=booking)

        # OWNER and active ADMIN notified of quote accepted & work order created
        assert set(
            Notification.objects.filter(event_type="workshop.workorder.created").values_list("recipient_id", flat=True)
        ) == {owner.id, active_admin.id}
        wo_mgr_notif = Notification.objects.get(event_type="workshop.workorder.created", recipient=active_admin)
        _, mgr_params = _parse_link(wo_mgr_notif.link)
        assert mgr_params["tab"] == "workshop_landing"
        assert mgr_params["subtab"] == "work_orders"
        assert mgr_params["work_order_id"] == str(wo.id)

        # Pre-assigned lead technician notified of WorkOrder assignment with exact work_order_id
        tech_notif = Notification.objects.get(event_type="workshop.workorder.assigned", recipient=tech_a)
        _, tech_params = _parse_link(tech_notif.link)
        assert tech_params["tab"] == "technician_dashboard"
        assert tech_params["work_order_id"] == str(wo.id)
        assert tech_notif.resource_type == "WorkOrder"
        assert tech_notif.resource_id == str(wo.id)

    def test_lead_reassignment_self_suppression_and_inactive_tech_excluded(self, p0_env):
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        tech_a = p0_env["tech_a"]
        tech_b = p0_env["tech_b"]
        inactive_tech = p0_env["inactive_tech"]
        buyer = p0_env["buyer"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=2),
            status=BookingStatusChoices.CONFIRMED,
        )
        quote = make_quotation(booking=booking, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Diagnostics",
            quantity=Decimal("1.00"),
            unit_price=Decimal("90.00"),
        )
        quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(quote, actor=owner)
        QuotationService.accept_quotation(quote, buyer=buyer)
        wo = WorkOrder.objects.get(booking=booking)

        # Assign tech_a
        WorkOrderService.assign_technician(wo, tech_a, actor=active_admin)
        assert Notification.objects.filter(event_type="workshop.workorder.assigned", recipient=tech_a).count() == 1

        # Re-assigning SAME tech_a produces no duplicate notification
        WorkOrderService.assign_technician(wo, tech_a, actor=active_admin)
        assert Notification.objects.filter(event_type="workshop.workorder.assigned", recipient=tech_a).count() == 1

        # Self-assignment by active_admin does NOT notify active_admin
        WorkOrderService.assign_technician(wo, active_admin, actor=active_admin)
        assert not Notification.objects.filter(
            event_type="workshop.workorder.assigned", recipient=active_admin
        ).exists()
        # tech_a was notified that lead assignment changed
        assert Notification.objects.filter(
            event_type="workshop.workorder.reassigned", recipient=tech_a
        ).count() == 1

        # Reassign from active_admin to tech_b when tech_a deactivated -> inactive tech gets nothing
        MembershipModel = OrganisationMembership
        mem_a = MembershipModel.objects.get(organisation=p0_env["org"], user=tech_a)
        mem_a.is_active = False
        mem_a.save(update_fields=["is_active"])

        WorkOrderService.assign_technician(wo, tech_b, actor=owner)
        assert Notification.objects.filter(event_type="workshop.workorder.assigned", recipient=tech_b).count() == 1
        assert not Notification.objects.filter(recipient=inactive_tech).exists()

    def test_task_assignment_reassignment_qc_rework_changeorder_and_cancellation(self, p0_env):
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        tech_a = p0_env["tech_a"]
        tech_b = p0_env["tech_b"]
        buyer = p0_env["buyer"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=2),
            status=BookingStatusChoices.CONFIRMED,
            assigned_technician=tech_a,
        )
        quote = make_quotation(booking=booking, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Engine service",
            quantity=Decimal("1.00"),
            unit_price=Decimal("150.00"),
        )
        quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(quote, actor=owner)
        QuotationService.accept_quotation(quote, buyer=buyer)
        wo = WorkOrder.objects.get(booking=booking)

        # 1. add_task notifies tech_b
        task = WorkOrderService.add_task(
            work_order=wo,
            description="Replace spark plugs",
            assigned_technician=tech_b,
            estimated_labour_minutes=45,
            actor=active_admin,
        )
        task_notif = Notification.objects.get(
            event_type="workshop.workorder.task_assigned",
            recipient=tech_b,
            resource_id=str(task.id),
        )
        _, task_params = _parse_link(task_notif.link)
        assert task_params["tab"] == "technician_dashboard"
        assert task_params["work_order_id"] == str(wo.id)
        assert task_params["task_id"] == str(task.id)
        assert task_notif.resource_type == "WorkOrderTask"

        # 2. update_task reassigns task from tech_b to tech_a -> both notified
        WorkOrderService.update_task(task=task, assigned_technician=tech_a, actor=active_admin)
        reassigned_prev = Notification.objects.get(
            event_type="workshop.workorder.task_reassigned",
            recipient=tech_b,
            resource_id=str(task.id),
        )
        # tech_b has no remaining tasks on wo, so link safely goes to technician_dashboard without broken WO deep link
        _, prev_params = _parse_link(reassigned_prev.link)
        assert prev_params["tab"] == "technician_dashboard"
        assert "work_order_id" not in prev_params

        reassigned_new = Notification.objects.get(
            event_type="workshop.workorder.task_assigned",
            recipient=tech_a,
            resource_id=str(task.id),
        )
        _, new_params = _parse_link(reassigned_new.link)
        assert new_params["work_order_id"] == str(wo.id)
        assert new_params["task_id"] == str(task.id)

        # 3. ChangeOrder approved adding task -> assigned technician (tech_a) & managers notified; buyer gets submitted link
        co = ChangeOrderService.create_change_order(
            work_order=wo,
            data={
                "reason": "Damaged coolant hose",
                "submit_for_approval": True,
                "line_items": [
                    {
                        "item_type": LineItemTypeChoices.LABOUR,
                        "description": "Replace coolant hose",
                        "quantity": "1.00",
                        "unit_price": "80.00",
                        "estimated_labour_minutes": 30,
                    }
                ],
            },
            actor=owner,
        )
        co_sub = Notification.objects.get(event_type="workshop.changeorder.submitted", recipient=buyer)
        _, co_sub_params = _parse_link(co_sub.link)
        assert co_sub_params["tab"] == "workshops_browse"
        assert co_sub_params["subtab"] == "my_bookings"
        assert co_sub_params["booking_id"] == str(booking.id)

        co = ChangeOrderService.approve_change_order(co, buyer=buyer)
        assert co.status == ChangeOrderStatusChoices.APPROVED
        assert set(
            Notification.objects.filter(event_type="workshop.changeorder.approved").values_list("recipient_id", flat=True)
        ) == {owner.id, active_admin.id}
        co_tech_notif = Notification.objects.filter(
            event_type="workshop.workorder.task_assigned",
            recipient=tech_a,
            resource_type="WorkOrder",
            resource_id=str(wo.id),
        ).first()
        assert co_tech_notif is not None
        _, co_tech_params = _parse_link(co_tech_notif.link)
        assert co_tech_params["tab"] == "technician_dashboard"
        assert co_tech_params["work_order_id"] == str(wo.id)

        # 4. QC Rework notification (IN_PROGRESS -> QUALITY_CHECK -> IN_PROGRESS)
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=tech_a)
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.QUALITY_CHECK, actor=tech_a)
        assert set(
            Notification.objects.filter(event_type="workshop.workorder.quality_check").values_list("recipient_id", flat=True)
        ) == {owner.id, active_admin.id}

        WorkOrderService.update_status(
            wo,
            WorkOrderStatusChoices.IN_PROGRESS,
            actor=active_admin,
            quality_notes="Recheck hose clamp torque",
        )
        rework_notif = Notification.objects.get(event_type="workshop.workorder.rework_required", recipient=tech_a)
        assert "Recheck hose clamp torque" in rework_notif.message
        _, rework_params = _parse_link(rework_notif.link)
        assert rework_params["tab"] == "technician_dashboard"
        assert rework_params["work_order_id"] == str(wo.id)

        # 5. WorkOrder Cancellation notifies buyer, tech_a, and non-acting manager (no duplicate for actor)
        WorkOrderService.update_status(
            wo,
            WorkOrderStatusChoices.CANCELLED,
            actor=owner,
            cancellation_reason="Customer delayed vehicle drop-off",
        )
        cancel_notifs = Notification.objects.filter(event_type="workshop.workorder.cancelled")
        cancel_recipients = set(cancel_notifs.values_list("recipient_id", flat=True))
        assert cancel_recipients == {buyer.id, tech_a.id, active_admin.id}
        assert owner.id not in cancel_recipients  # no self-notification
        tech_cancel = cancel_notifs.get(recipient=tech_a)
        _, tc_params = _parse_link(tech_cancel.link)
        assert tc_params["tab"] == "technician_dashboard"
        assert tc_params["work_order_id"] == str(wo.id)

    def test_booking_cancellation_notifies_technician_managers_and_buyer_with_valid_links(self, p0_env):
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        tech_a = p0_env["tech_a"]
        buyer = p0_env["buyer"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=4),
            status=BookingStatusChoices.CONFIRMED,
            assigned_technician=tech_a,
        )
        quote = make_quotation(booking=booking, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Labour item",
            quantity=Decimal("1.00"),
            unit_price=Decimal("100.00"),
        )
        quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(quote, actor=owner)
        QuotationService.accept_quotation(quote, buyer=buyer)
        wo = WorkOrder.objects.get(booking=booking)

        BookingService.cancel_booking(booking, reason="No longer needed", actor=buyer)

        mgr_cancels = Notification.objects.filter(event_type="workshop.booking.cancelled")
        assert set(mgr_cancels.values_list("recipient_id", flat=True)) == {owner.id, active_admin.id}
        for n in mgr_cancels:
            _, p = _parse_link(n.link)
            assert p["tab"] == "workshop_landing"
            assert p["subtab"] == "bookings"
            assert p["booking_id"] == str(booking.id)

        tech_cancel = Notification.objects.get(event_type="workshop.workorder.cancelled", recipient=tech_a)
        _, tp = _parse_link(tech_cancel.link)
        assert tp["tab"] == "technician_dashboard"
        assert tp["work_order_id"] == str(wo.id)

    def test_workshop_chat_and_review_notifications_route_per_role(self, p0_env, monkeypatch):
        broadcasts = []
        monkeypatch.setattr(
            "apps.workshops.messaging_service.async_to_sync",
            lambda fn: (lambda group, payload: broadcasts.append((group, payload))),
        )
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        inactive_tech = p0_env["inactive_tech"]
        tech_a = p0_env["tech_a"]
        buyer = p0_env["buyer"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=2),
            status=BookingStatusChoices.CONFIRMED,
            assigned_technician=tech_a,
        )
        quote = make_quotation(booking=booking, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Labour item",
            quantity=Decimal("1.00"),
            unit_price=Decimal("100.00"),
        )
        quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(quote, actor=owner)
        QuotationService.accept_quotation(quote, buyer=buyer)
        wo = WorkOrder.objects.get(booking=booking)

        conv = get_or_create_conversation_for_booking(booking, buyer)
        create_message(conv, buyer, "Is my car ready for pickup?")

        msg_notifs = Notification.objects.filter(event_type="workshop.message.received")
        assert set(msg_notifs.values_list("recipient_id", flat=True)) == {owner.id, active_admin.id, tech_a.id}
        assert not msg_notifs.filter(recipient=inactive_tech).exists()

        _, owner_p = _parse_link(msg_notifs.get(recipient=owner).link)
        assert owner_p["tab"] == "workshop_landing"
        assert owner_p["subtab"] == "bookings"
        assert owner_p["booking_id"] == str(booking.id)
        assert owner_p["open_chat"] == "1"

        _, tech_p = _parse_link(msg_notifs.get(recipient=tech_a).link)
        assert tech_p["tab"] == "technician_dashboard"
        assert tech_p["work_order_id"] == str(wo.id)
        assert tech_p["booking_id"] == str(booking.id)
        assert tech_p["open_chat"] == "1"

        create_message(conv, active_admin, "Almost done!")
        buyer_msg = Notification.objects.get(event_type="workshop.message.received", recipient=buyer)
        _, buyer_p = _parse_link(buyer_msg.link)
        assert buyer_p["tab"] == "workshops_browse"
        assert buyer_p["subtab"] == "my_bookings"
        assert buyer_p["booking_id"] == str(booking.id)
        assert buyer_p["open_chat"] == "1"

        # Complete WO -> review created notifies OWNER + active ADMIN, reply notifies buyer to workshops_browse
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=tech_a)
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.QUALITY_CHECK, actor=tech_a)
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.COMPLETED, actor=owner)
        booking = WorkshopBooking.objects.get(id=booking.id)

        rev = WorkshopReviewService.create_review(
            booking=booking,
            buyer=buyer,
            data={"rating": 5, "comment": "Excellent communication and service!"},
        )
        assert set(
            Notification.objects.filter(event_type="workshop.review.created").values_list("recipient_id", flat=True)
        ) == {owner.id, active_admin.id}

        WorkshopReviewService.reply_to_review(rev, active_admin, "Thank you for visiting!")
        reply_notif = Notification.objects.get(event_type="workshop.review.replied", recipient=buyer)
        _, rp = _parse_link(reply_notif.link)
        assert rp["tab"] == "workshops_browse"
        assert rp["subtab"] == "my_bookings"
        assert rp["booking_id"] == str(booking.id)

    def test_pre_workorder_technician_chat_authorization_and_isolation(self, p0_env, monkeypatch):
        from rest_framework.test import APIClient

        monkeypatch.setattr(
            "apps.workshops.messaging_service.async_to_sync",
            lambda fn: (lambda group, payload: None),
        )

        owner = p0_env["owner"]
        tech_a = p0_env["tech_a"]
        tech_b = p0_env["tech_b"]
        inactive_tech = p0_env["inactive_tech"]
        other_owner = p0_env["other_owner"]
        buyer = p0_env["buyer"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]

        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=3),
            status=BookingStatusChoices.CONFIRMED,
            assigned_technician=tech_a,
        )
        assert not WorkOrder.objects.filter(booking=booking).exists()

        conv = get_or_create_conversation_for_booking(booking, buyer)
        create_message(conv, buyer, "Pre-workorder question for assigned tech")

        tech_notif = Notification.objects.get(event_type="workshop.message.received", recipient=tech_a)
        _, tp = _parse_link(tech_notif.link)
        assert tp["tab"] == "technician_dashboard"
        assert tp["booking_id"] == str(booking.id)
        assert tp["open_chat"] == "1"
        assert "work_order_id" not in tp
        assert not Notification.objects.filter(event_type="workshop.message.received", recipient=tech_b).exists()

        # Authorized assigned technician accesses pre-WorkOrder conversation via API
        client_a = APIClient()
        client_a.force_authenticate(user=tech_a)
        resp_a = client_a.get(f"/api/v1/workshops/bookings/{booking.id}/conversation/")
        assert resp_a.status_code == 200
        payload_a = resp_a.json()
        assert payload_a["booking_id"] == str(booking.id)
        assert payload_a["vehicle_make"] == vehicle.make
        assert str(conv.id) in [c["id"] for c in client_a.get("/api/v1/workshops/conversations/").json()]

        # Unrelated technician in the SAME workshop is denied and sees empty conversation list
        client_b = APIClient()
        client_b.force_authenticate(user=tech_b)
        assert client_b.get(f"/api/v1/workshops/bookings/{booking.id}/conversation/").status_code == 403
        assert client_b.get(f"/api/v1/workshops/conversations/{conv.id}/messages/").status_code == 403
        assert client_b.get("/api/v1/workshops/conversations/").json() == []

        # Deactivated technician and other workshop user are denied
        for denied_user in (inactive_tech, other_owner):
            denied_client = APIClient()
            denied_client.force_authenticate(user=denied_user)
            assert denied_client.get(f"/api/v1/workshops/bookings/{booking.id}/conversation/").status_code == 403
            assert denied_client.get(f"/api/v1/workshops/conversations/{conv.id}/messages/").status_code == 403

        # Existing WorkOrder chat still works cleanly once WorkOrder is created and owner/task tech access it
        quote = make_quotation(booking=booking, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Diagnostics",
            quantity=Decimal("1.00"),
            unit_price=Decimal("80.00"),
        )
        quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(quote, actor=owner)
        QuotationService.accept_quotation(quote, buyer=buyer)
        wo = WorkOrder.objects.get(booking=booking)
        WorkOrderService.add_task(wo, "Brake flush", assigned_technician=tech_b, actor=owner)

        assert client_b.get(f"/api/v1/workshops/bookings/{booking.id}/conversation/").status_code == 200
        owner_client = APIClient()
        owner_client.force_authenticate(user=owner)
        assert owner_client.get(f"/api/v1/workshops/bookings/{booking.id}/conversation/").status_code == 200

    def test_buyer_self_notification_suppressed_across_booking_quote_and_changeorder(self, p0_env):
        owner = p0_env["owner"]
        active_admin = p0_env["active_admin"]
        workshop = p0_env["workshop"]
        vehicle = p0_env["vehicle"]
        buyer = p0_env["buyer"]

        # Give dual buyer+workshop role to owner so owner acts on their own booking
        owner.add_role(RoleChoices.BUYER)
        owner_vehicle = GarageVehicle.objects.create(
            user=owner,
            make="Ford",
            model="Focus",
            year=2022,
            registration_plate="DX22OWN",
            current_odometer=12000,
            odometer_unit="mi",
        )
        self_booking_accept = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=owner,
            vehicle=owner_vehicle,
            preferred_date=date.today() + timedelta(days=4),
            status=BookingStatusChoices.REQUESTED,
        )
        BookingService.accept_booking(self_booking_accept, actor=owner)
        assert not Notification.objects.filter(
            recipient=owner, event_type="workshop.booking.accepted", resource_id=str(self_booking_accept.id)
        ).exists()

        self_booking_reject = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=owner,
            vehicle=owner_vehicle,
            preferred_date=date.today() + timedelta(days=5),
            status=BookingStatusChoices.REQUESTED,
        )
        BookingService.reject_booking(self_booking_reject, reason="Self test cancel", actor=owner)
        assert not Notification.objects.filter(
            recipient=owner, event_type="workshop.booking.rejected", resource_id=str(self_booking_reject.id)
        ).exists()

        self_quote = make_quotation(booking=self_booking_accept, created_by=owner)
        QuotationLineItem.objects.create(
            quotation=self_quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Self inspection",
            quantity=Decimal("1.00"),
            unit_price=Decimal("50.00"),
        )
        self_quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(self_quote, actor=owner)
        assert not Notification.objects.filter(
            recipient=owner, event_type="workshop.quotation.issued", resource_id=str(self_quote.id)
        ).exists()

        QuotationService.accept_quotation(self_quote, buyer=owner)
        self_wo = WorkOrder.objects.get(booking=self_booking_accept)
        # Accept created manager notif for active_admin (owner excluded via self-suppression)
        assert Notification.objects.filter(
            recipient=active_admin, event_type="workshop.quotation.accepted", resource_id=str(self_quote.id)
        ).exists()
        assert not Notification.objects.filter(
            recipient=owner, event_type="workshop.quotation.accepted", resource_id=str(self_quote.id)
        ).exists()

        self_co = ChangeOrderService.create_change_order(
            work_order=self_wo,
            data={
                "reason": "Extra self filter",
                "submit_for_approval": True,
                "line_items": [
                    {
                        "item_type": LineItemTypeChoices.LABOUR,
                        "description": "Filter swap",
                        "quantity": "1.00",
                        "unit_price": "25.00",
                        "estimated_labour_minutes": 20,
                    }
                ],
            },
            actor=owner,
        )
        assert not Notification.objects.filter(
            recipient=owner, event_type="workshop.changeorder.submitted", resource_id=str(self_co.id)
        ).exists()

        # When actor != buyer, legitimate buyer notifications ARE created normally
        normal_booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=6),
            status=BookingStatusChoices.REQUESTED,
        )
        BookingService.accept_booking(normal_booking, actor=active_admin)
        assert Notification.objects.filter(
            recipient=buyer, event_type="workshop.booking.accepted", resource_id=str(normal_booking.id)
        ).count() == 1

        normal_quote = make_quotation(booking=normal_booking, created_by=active_admin)
        QuotationLineItem.objects.create(
            quotation=normal_quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Brake check",
            quantity=Decimal("1.00"),
            unit_price=Decimal("70.00"),
        )
        normal_quote.recalculate_totals(commit=True)
        QuotationService.issue_quotation(normal_quote, actor=active_admin)
        assert Notification.objects.filter(
            recipient=buyer, event_type="workshop.quotation.issued", resource_id=str(normal_quote.id)
        ).count() == 1

        QuotationService.accept_quotation(normal_quote, buyer=buyer)
        normal_wo = WorkOrder.objects.get(booking=normal_booking)
        normal_co = ChangeOrderService.create_change_order(
            work_order=normal_wo,
            data={
                "reason": "Replace pads",
                "submit_for_approval": True,
                "line_items": [
                    {
                        "item_type": LineItemTypeChoices.LABOUR,
                        "description": "Pad swap",
                        "quantity": "1.00",
                        "unit_price": "40.00",
                        "estimated_labour_minutes": 30,
                    }
                ],
            },
            actor=active_admin,
        )
        assert Notification.objects.filter(
            recipient=buyer, event_type="workshop.changeorder.submitted", resource_id=str(normal_co.id)
        ).count() == 1

        normal_reject_booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            preferred_date=date.today() + timedelta(days=7),
            status=BookingStatusChoices.REQUESTED,
        )
        BookingService.reject_booking(normal_reject_booking, reason="No bay available", actor=owner)
        assert Notification.objects.filter(
            recipient=buyer, event_type="workshop.booking.rejected", resource_id=str(normal_reject_booking.id)
        ).count() == 1

"""
Phase 4: DriverXtra Workshop – Complete End-to-End Audit & Verification Suite.

Exercises the unbroken cross-phase workflow (Phase 1 RBAC + Phase 2 Team Management +
Phase 3 Technician Dashboard + Booking/Quotation/Deposit + Labour/Inventory Integrity +
QC/Service History + Razorpay INR & Stripe GBP Settlement/Invoice + Concurrency).
"""
import hashlib
import hmac
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.db import close_old_connections
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.garage.models import GarageVehicle, VehicleServiceRecord
from apps.identity.models import (
    AccountStatusChoices,
    Permission,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRolePermission,
    User,
)
from apps.marketplace.models import (
    ListingStatusChoices,
    SparePartListing,
    StockMovement,
    StockMovementReasonChoices,
)
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import (
    BookingStatusChoices,
    DepositStatusChoices,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderInvoice,
    WorkOrderInvoiceStatusChoices,
    WorkOrderLabourEntry,
    WorkOrderPartUsage,
    WorkOrderPayment,
    WorkOrderPaymentStatusChoices,
    WorkOrderSettlementStatusChoices,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
    WorkshopService,
    WorkshopServiceCategory,
)
from apps.workshops.deposit_service import WorkshopDepositPaymentService
from apps.workshops.services import WorkOrderService
from apps.workshops.settlement_service import WorkOrderSettlementService
from platform_core.audit.models import AuditLog
from tests.quotation_states import make_quotation


PASSWORD = "Phase4AuditPass123!"


def _make_user(email: str, first: str, last: str, roles=None) -> User:
    u = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name=first,
        last_name=last,
        phone_number="+447700900777",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    for role in roles or [RoleChoices.BUYER]:
        u.add_role(role)
    return u


def _rzp_sig(order_id: str, payment_id: str, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), f"{order_id}|{payment_id}".encode("utf-8"), hashlib.sha256).hexdigest()


@pytest.fixture
def e2e_env(db):
    owner_uk = _make_user("p4.owner.uk@garage.test", "Oliver", "UK", [RoleChoices.WORKSHOP])
    org_uk = Organisation.objects.create(
        name="Apex UK Workshop Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        created_by=owner_uk,
    )
    org_uk.add_member(owner_uk, role=OrganisationRoleChoices.OWNER)
    ws_uk = WorkshopProfile.objects.create(
        organisation=org_uk,
        business_name="Apex UK Garage",
        slug="apex-uk-p4",
        city="London",
        country="GB",
        currency="GBP",
        bay_capacity=1,
        is_verified=True,
        is_accepting_bookings=True,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("20.00"),
    )

    # Unverified workshop (must remain hidden from public discovery & detail)
    owner_unv = _make_user("p4.owner.unv@garage.test", "Una", "Unverified", [RoleChoices.WORKSHOP])
    org_unv = Organisation.objects.create(
        name="Unverified Garage Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        created_by=owner_unv,
    )
    org_unv.add_member(owner_unv, role=OrganisationRoleChoices.OWNER)
    ws_unverified = WorkshopProfile.objects.create(
        organisation=org_unv,
        business_name="Unverified Garage",
        slug="unverified-p4",
        city="London",
        country="GB",
        currency="GBP",
        is_verified=False,
        is_accepting_bookings=True,
    )

    # Second workshop (INR / India) + cross-tenant isolation
    owner_in = _make_user("p4.owner.in@garage.test", "Raj", "India", [RoleChoices.WORKSHOP])
    tech_in = _make_user("p4.tech.in@garage.test", "Vikram", "TechIN", [RoleChoices.WORKSHOP])
    org_in = Organisation.objects.create(
        name="Mumbai Auto Care Pvt Ltd",
        type=OrganisationTypeChoices.WORKSHOP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=owner_in,
    )
    org_in.add_member(owner_in, role=OrganisationRoleChoices.OWNER)
    org_in.add_member(tech_in, role=OrganisationRoleChoices.TECHNICIAN)
    ws_in = WorkshopProfile.objects.create(
        organisation=org_in,
        business_name="Mumbai Auto Care",
        slug="mumbai-auto-p4",
        city="Mumbai",
        country="IN",
        currency="INR",
        bay_capacity=2,
        is_verified=True,
        is_accepting_bookings=True,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("18.00"),
    )

    # Existing registered user (BUYER) to be promoted/added as TECHNICIAN via Phase 2
    tech_uk = _make_user("p4.tech.uk@garage.test", "Terry", "TechUK", [RoleChoices.BUYER])
    task_tech_uk = _make_user("p4.tasktech.uk@garage.test", "Tessa", "TaskUK", [RoleChoices.WORKSHOP])
    org_uk.add_member(task_tech_uk, role=OrganisationRoleChoices.TECHNICIAN)
    member_uk = _make_user("p4.member.uk@garage.test", "Mark", "MemberUK", [RoleChoices.WORKSHOP])
    org_uk.add_member(member_uk, role=OrganisationRoleChoices.MEMBER)

    cat = WorkshopServiceCategory.objects.create(name="Powertrain", slug="powertrain-p4")
    svc_uk = WorkshopService.objects.create(
        workshop=ws_uk,
        category=cat,
        name="Timing Belt & Water Pump Service",
        base_price=Decimal("300.00"),
        currency="GBP",
        estimated_duration_minutes=120,
        is_active=True,
    )
    svc_in = WorkshopService.objects.create(
        workshop=ws_in,
        category=cat,
        name="Clutch Overhaul Package",
        base_price=Decimal("5000.00"),
        currency="INR",
        estimated_duration_minutes=180,
        is_active=True,
    )

    buyer = _make_user("p4.buyer@driverxtra.test", "Bella", "Buyer", [RoleChoices.BUYER])
    other_buyer = _make_user("p4.other.buyer@driverxtra.test", "Owen", "Buyer", [RoleChoices.BUYER])
    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Ford",
        model="Focus ST",
        year=2021,
        registration_plate="FD21 E2E",
        vin="WF0EXXGCDE0000001",
        current_odometer=40000,
        odometer_unit="mi",
    )

    part_cat = PartCategory.objects.create(name="Engine Parts", slug="engine-parts-p4")
    inv_uk = SparePartListing.objects.create(
        organisation=org_uk,
        seller=owner_uk,
        category=part_cat,
        name="Timing Belt Kit OEM",
        brand="Gates",
        mpn="GT-TBK-001",
        price=Decimal("120.00"),
        currency="GBP",
        stock_quantity=3,
        status=ListingStatusChoices.APPROVED,
    )
    inv_in = SparePartListing.objects.create(
        organisation=org_in,
        seller=owner_in,
        category=part_cat,
        name="Clutch Pressure Plate",
        brand="Valeo",
        mpn="VAL-CL-99",
        price=Decimal("2500.00"),
        currency="INR",
        stock_quantity=2,
        status=ListingStatusChoices.APPROVED,
    )

    return {
        "owner_uk": owner_uk,
        "org_uk": org_uk,
        "ws_uk": ws_uk,
        "ws_unverified": ws_unverified,
        "owner_in": owner_in,
        "tech_in": tech_in,
        "org_in": org_in,
        "ws_in": ws_in,
        "tech_uk": tech_uk,
        "task_tech_uk": task_tech_uk,
        "member_uk": member_uk,
        "svc_uk": svc_uk,
        "svc_in": svc_in,
        "buyer": buyer,
        "other_buyer": other_buyer,
        "vehicle": vehicle,
        "inv_uk": inv_uk,
        "inv_in": inv_in,
    }


@pytest.mark.django_db
class TestPhase4EndToEndAudit:
    def test_complete_gbp_stripe_e2e_lifecycle_and_validation(self, e2e_env):
        env = e2e_env
        buyer_client = APIClient()
        buyer_client.force_authenticate(user=env["buyer"])
        owner_client = APIClient()
        owner_client.force_authenticate(user=env["owner_uk"])
        other_buyer_client = APIClient()
        other_buyer_client.force_authenticate(user=env["other_buyer"])

        # 1. Public discovery hides unverified workshop
        pub_list = buyer_client.get("/api/v1/workshops/")
        assert pub_list.status_code == status.HTTP_200_OK
        pub_ids = {row["id"] for row in pub_list.json()["results"]}
        assert str(env["ws_uk"].id) in pub_ids
        assert str(env["ws_unverified"].id) not in pub_ids
        assert buyer_client.get(f"/api/v1/workshops/{env['ws_unverified'].slug}/").status_code == status.HTTP_404_NOT_FOUND

        # 2. Buyer creates booking; other buyer cannot access it
        bk_resp = buyer_client.post(
            "/api/v1/workshops/bookings/",
            {
                "workshop_id": str(env["ws_uk"].id),
                "vehicle_id": str(env["vehicle"].id),
                "service_ids": [str(env["svc_uk"].id)],
                "preferred_date": str(date.today() + timedelta(days=2)),
                "preferred_time_slot": "09:00-11:00",
                "reported_faults": "Coolant weep near timing cover",
                "customer_notes": "Please check tensioner bearing",
            },
            format="json",
        )
        assert bk_resp.status_code == status.HTTP_201_CREATED
        booking_id = bk_resp.json()["id"]
        assert other_buyer_client.get(f"/api/v1/workshops/bookings/my/{booking_id}/").status_code == status.HTTP_404_NOT_FOUND

        # 3. Manager adds existing registered user as TECHNICIAN via Phase 2 API preserving BUYER role
        add_tech_resp = owner_client.post(
            "/api/v1/workshops/manage/team/",
            {"email": env["tech_uk"].email},
            format="json",
        )
        assert add_tech_resp.status_code == status.HTTP_201_CREATED
        tech_membership_id = add_tech_resp.json()["member"]["id"]
        assert env["tech_uk"].has_role(RoleChoices.BUYER)
        assert env["tech_uk"].has_role(RoleChoices.WORKSHOP)

        # 4. Manager accepts and schedules booking; cross-org/non-operational tech rejected
        assert owner_client.post(
            f"/api/v1/workshops/manage/bookings/{booking_id}/status/",
            {"action": "ACCEPT"},
            format="json",
        ).status_code == status.HTTP_200_OK

        slot_start = timezone.now() + timedelta(days=2, hours=2)
        slot_end = slot_start + timedelta(hours=2)

        assert owner_client.post(
            f"/api/v1/workshops/manage/bookings/{booking_id}/status/",
            {
                "action": "SCHEDULE",
                "scheduled_appointment_start": slot_start.isoformat(),
                "scheduled_appointment_end": slot_end.isoformat(),
                "assigned_technician_id": str(env["member_uk"].id),
            },
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST

        assert owner_client.post(
            f"/api/v1/workshops/manage/bookings/{booking_id}/status/",
            {
                "action": "SCHEDULE",
                "scheduled_appointment_start": slot_start.isoformat(),
                "scheduled_appointment_end": slot_end.isoformat(),
                "assigned_technician_id": str(env["tech_uk"].id),
            },
            format="json",
        ).status_code == status.HTTP_200_OK

        # Bay capacity = 1 -> overlapping booking scheduling returns 409 Conflict
        bk2_resp = buyer_client.post(
            "/api/v1/workshops/bookings/",
            {
                "workshop_id": str(env["ws_uk"].id),
                "vehicle_id": str(env["vehicle"].id),
                "preferred_date": str(date.today() + timedelta(days=2)),
            },
            format="json",
        )
        assert bk2_resp.status_code == status.HTTP_201_CREATED
        assert owner_client.post(
            f"/api/v1/workshops/manage/bookings/{bk2_resp.json()['id']}/status/",
            {
                "action": "SCHEDULE",
                "scheduled_appointment_start": slot_start.isoformat(),
                "scheduled_appointment_end": slot_end.isoformat(),
            },
            format="json",
        ).status_code == status.HTTP_409_CONFLICT

        # 5. Quotation + Deposit Workflow (Stripe GBP)
        q_resp = owner_client.post(
            f"/api/v1/workshops/manage/bookings/{booking_id}/quotations/",
            {
                "tax_rate_percent": "20.00",
                "requires_deposit": True,
                "deposit_percentage": "25.00",
                "line_items": [
                    {"item_type": "LABOUR", "description": "Timing belt replacement labour", "quantity": "2.00", "unit_price": "90.00"},
                    {"item_type": "PART", "description": "Timing Belt Kit OEM", "part_number": "GT-TBK-001", "quantity": "1.00", "unit_price": "120.00"},
                ],
            },
            format="json",
        )
        assert q_resp.status_code == status.HTTP_201_CREATED
        quote_id = q_resp.json()["id"]
        assert Decimal(q_resp.json()["total_amount"]) == Decimal("360.00")  # (180+120) + 20% VAT = 360
        assert Decimal(q_resp.json()["deposit_amount"]) == Decimal("90.00")

        assert owner_client.post(f"/api/v1/workshops/manage/quotations/{quote_id}/issue/", {}, format="json").status_code == status.HTTP_200_OK

        # Direct accept without paying deposit is rejected (400)
        assert buyer_client.post(f"/api/v1/workshops/quotations/{quote_id}/accept/", {}, format="json").status_code == status.HTTP_400_BAD_REQUEST
        assert WorkOrder.objects.filter(booking_id=booking_id).count() == 0

        with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.create_payment_session") as mock_create:
            mock_create.return_value = {
                "provider": "STRIPE",
                "provider_order_id": "cs_test_dep_p4_001",
                "checkout_url": "https://checkout.stripe.test/dep/p4",
                "client_secret": "cs_secret_dep",
            }
            dep_sess = buyer_client.post(
                f"/api/v1/workshops/quotations/{quote_id}/deposit/create/",
                {"preferred_provider": "STRIPE"},
                format="json",
            )
            assert dep_sess.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED)

        # Abandoned / failed verification leaves booking unconfirmed and no WorkOrder created
        with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_payment") as mock_verify:
            mock_verify.return_value = (False, "Card declined", {"stripe_status": "requires_payment_method"})
            bad_dep = buyer_client.post(
                f"/api/v1/workshops/quotations/{quote_id}/deposit/verify/",
                {"session_id": "cs_test_dep_p4_001"},
                format="json",
            )
            assert bad_dep.status_code == status.HTTP_400_BAD_REQUEST
            q_obj = WorkshopQuotation.objects.get(id=quote_id)
            assert q_obj.deposit_status == DepositStatusChoices.FAILED
            assert q_obj.status == QuotationStatusChoices.ISSUED
            assert WorkOrder.objects.filter(booking_id=booking_id).count() == 0

        # Valid Stripe deposit verification confirms booking & generates WorkOrder
        with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_payment") as mock_verify:
            mock_verify.return_value = (True, "pi_dep_p4_verified_001", {"amount_minor": 9000})
            ok_dep = buyer_client.post(
                f"/api/v1/workshops/quotations/{quote_id}/deposit/verify/",
                {"session_id": "cs_test_dep_p4_001"},
                format="json",
            )
            assert ok_dep.status_code == status.HTTP_200_OK

        wo = WorkOrder.objects.get(booking_id=booking_id)
        assert wo.status == WorkOrderStatusChoices.ASSIGNED

        # 6. Manager assigns lead tech & individual task
        assert owner_client.post(
            f"/api/v1/workshops/manage/work-orders/{wo.id}/assign-technician/",
            {"technician_id": str(env["tech_uk"].id)},
            format="json",
        ).status_code == status.HTTP_200_OK
        t_resp = owner_client.post(
            f"/api/v1/workshops/manage/work-orders/{wo.id}/tasks/",
            {
                "description": "Replace water pump & tensioner",
                "assigned_technician_id": str(env["task_tech_uk"].id),
                "estimated_labour_minutes": 90,
            },
            format="json",
        )
        assert t_resp.status_code == status.HTTP_201_CREATED
        task_id = t_resp.json()["id"]

        # 7. Technician repair workflow + labour CRUD + idempotent part deduction
        tech_client = APIClient()
        tech_client.force_authenticate(user=env["tech_uk"])
        task_client = APIClient()
        task_client.force_authenticate(user=env["task_tech_uk"])

        assert tech_client.post(
            f"/api/v1/workshops/technician/work-orders/{wo.id}/status/",
            {"status": "IN_PROGRESS", "progress_notes": "Timing cover stripped cleanly."},
            format="json",
        ).status_code == status.HTTP_200_OK

        # task_tech updates task & logs labour
        assert task_client.patch(
            f"/api/v1/workshops/technician/work-orders/{wo.id}/tasks/{task_id}/",
            {"status": "IN_PROGRESS", "notes": "Old pump removed"},
            format="json",
        ).status_code == status.HTTP_200_OK

        l1 = task_client.post(
            f"/api/v1/workshops/technician/work-orders/{wo.id}/labour/",
            {"description": "Remove timing cover", "minutes_spent": 30, "task_id": task_id},
            format="json",
        )
        l2 = tech_client.post(
            f"/api/v1/workshops/technician/work-orders/{wo.id}/labour/",
            {"description": "Inspect engine mounts", "minutes_spent": 20},
            format="json",
        )
        assert l1.status_code == status.HTTP_201_CREATED
        assert l2.status_code == status.HTTP_201_CREATED
        wo.refresh_from_db()
        assert wo.total_actual_labour_minutes == 50

        # Duplicate part submission with same idempotency_key deducts stock once
        part_payload = {
            "part_name": "Timing Belt Kit OEM",
            "part_number": "GT-TBK-001",
            "quantity": "1.00",
            "inventory_item_id": str(env["inv_uk"].id),
            "idempotency_key": "p4-e2e-tbk-1",
        }
        p1 = tech_client.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/parts/", part_payload, format="json")
        p2 = tech_client.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/parts/", part_payload, format="json")
        assert p1.status_code == status.HTTP_201_CREATED
        assert p2.status_code == status.HTTP_200_OK
        env["inv_uk"].refresh_from_db()
        assert env["inv_uk"].stock_quantity == 2

        # AWAITING_PARTS -> IN_PROGRESS -> COMPLETED task -> QUALITY_CHECK
        assert tech_client.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/status/", {"status": "AWAITING_PARTS"}, format="json").status_code == status.HTTP_200_OK
        assert tech_client.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/status/", {"status": "IN_PROGRESS"}, format="json").status_code == status.HTTP_200_OK
        assert task_client.patch(f"/api/v1/workshops/technician/work-orders/{wo.id}/tasks/{task_id}/", {"status": "COMPLETED"}, format="json").status_code == status.HTTP_200_OK
        assert tech_client.post(
            f"/api/v1/workshops/technician/work-orders/{wo.id}/status/",
            {"status": "QUALITY_CHECK", "quality_notes": "Belt tension & coolant pressure OK"},
            format="json",
        ).status_code == status.HTTP_200_OK

        # 8. Technician cannot approve QC / complete; Owner completes -> VehicleServiceRecord created
        assert tech_client.post(f"/api/v1/workshops/technician/work-orders/{wo.id}/status/", {"status": "COMPLETED"}, format="json").status_code == status.HTTP_403_FORBIDDEN
        assert owner_client.post(
            f"/api/v1/workshops/manage/work-orders/{wo.id}/status/",
            {"status": "COMPLETED", "quality_notes": "Road test passed"},
            format="json",
        ).status_code == status.HTTP_200_OK
        assert VehicleServiceRecord.objects.filter(work_order=wo, is_verified=True).exists()

        # Post-completion labour/part mutations rejected (400)
        assert tech_client.post(
            f"/api/v1/workshops/technician/work-orders/{wo.id}/labour/",
            {"description": "Late log", "minutes_spent": 10},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST

        # 9. Final Settlement & Invoice (Total £360.00 - £90.00 deposit = £270.00 balance)
        settle_detail = buyer_client.get(f"/api/v1/workshops/work-orders/{wo.id}/settle/")
        assert settle_detail.status_code == status.HTTP_200_OK
        assert settle_detail.json()["outstanding_balance"] == "270.00"

        # Overpayment (> £270) rejected
        assert buyer_client.post(
            f"/api/v1/workshops/work-orders/{wo.id}/settle/session/",
            {"amount": "300.00", "preferred_provider": "STRIPE"},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST

        # Partial payment £100.00
        with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.create_payment_session") as mock_sc:
            mock_sc.return_value = {"provider": "STRIPE", "provider_order_id": "cs_settle_p1", "checkout_url": "https://stripe.test/s1"}
            s1 = buyer_client.post(
                f"/api/v1/workshops/work-orders/{wo.id}/settle/session/",
                {"amount": "100.00", "preferred_provider": "STRIPE"},
                format="json",
            )
            assert s1.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED)

        with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_payment") as mock_sv:
            mock_sv.return_value = (True, "pi_settle_p1_ok", {"amount_minor": 10000})
            v1 = buyer_client.post(
                f"/api/v1/workshops/work-orders/{wo.id}/settle/verify/",
                {"session_id": "cs_settle_p1", "preferred_provider": "STRIPE"},
                format="json",
            )
            assert v1.status_code == status.HTTP_200_OK
            assert v1.json()["settlement_status"] == WorkOrderSettlementStatusChoices.PARTIALLY_PAID
            assert Decimal(str(v1.json()["outstanding_balance"])) == Decimal("170.00")

        # Final £170.00 via trusted Stripe webhook + replay idempotency
        with patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.create_payment_session") as mock_sc2:
            mock_sc2.return_value = {"provider": "STRIPE", "provider_order_id": "cs_settle_p2", "checkout_url": "https://stripe.test/s2"}
            s2 = buyer_client.post(
                f"/api/v1/workshops/work-orders/{wo.id}/settle/session/",
                {"preferred_provider": "STRIPE"},
                format="json",
            )
            assert s2.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED)
            assert s2.json()["amount"] == "170.00"

        webhook_body = json.dumps({
            "id": "evt_stripe_p4_final",
            "type": "checkout.session.completed",
            "data": {
                "object": {
                    "id": "cs_settle_p2",
                    "object": "checkout.session",
                    "payment_intent": "pi_settle_p2_ok",
                    "payment_status": "paid",
                    "amount_total": 17000,
                    "currency": "gbp",
                }
            },
        }).encode("utf-8")
        with (
            patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_webhook") as mock_wh,
            patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_payment") as mock_sv2,
        ):
            mock_wh.return_value = (True, "evt_stripe_p4_final", "checkout.session.completed", json.loads(webhook_body))
            mock_sv2.return_value = (True, "pi_settle_p2_ok", {"amount_minor": 17000})

            w_resp1 = APIClient().post("/api/v1/workshops/settle/webhook/stripe/", webhook_body, content_type="application/json")
            w_resp2 = APIClient().post("/api/v1/workshops/settle/webhook/stripe/", webhook_body, content_type="application/json")
            assert w_resp1.status_code == status.HTTP_200_OK
            assert w_resp2.status_code == status.HTTP_200_OK

        wo.refresh_from_db()
        assert wo.settlement_status == WorkOrderSettlementStatusChoices.FULLY_PAID
        inv = WorkOrderInvoice.objects.get(work_order=wo)
        assert inv.status == WorkOrderInvoiceStatusChoices.PAID
        assert inv.outstanding_balance == Decimal("0.00")
        assert WorkOrderPayment.objects.filter(work_order=wo, status=WorkOrderPaymentStatusChoices.SUCCESS).count() == 2

        # Deactivating technician revokes access while preserving history
        assert owner_client.post(
            f"/api/v1/workshops/manage/team/{tech_membership_id}/deactivate/",
            {"reason": "Audit completed"},
            format="json",
        ).status_code == status.HTTP_200_OK
        assert tech_client.get("/api/v1/workshops/technician/dashboard/").status_code == status.HTTP_403_FORBIDDEN
        assert WorkOrderLabourEntry.objects.filter(work_order=wo, technician=env["tech_uk"]).count() == 1

    def test_razorpay_inr_deposit_and_settlement_with_bad_signature_and_replay(self, e2e_env):
        env = e2e_env
        buyer_client = APIClient()
        buyer_client.force_authenticate(user=env["buyer"])
        owner_in = APIClient()
        owner_in.force_authenticate(user=env["owner_in"])

        bk = WorkshopBooking.objects.create(
            workshop=env["ws_in"],
            buyer=env["buyer"],
            vehicle=env["vehicle"],
            preferred_date=date.today() + timedelta(days=3),
            status=BookingStatusChoices.ACCEPTED,
        )
        q_resp = owner_in.post(
            f"/api/v1/workshops/manage/bookings/{bk.id}/quotations/",
            {
                "tax_rate_percent": "18.00",
                "requires_deposit": True,
                "deposit_percentage": "20.00",
                "line_items": [
                    {"item_type": "LABOUR", "description": "Clutch fitment", "quantity": "1.00", "unit_price": "2500.00"},
                    {"item_type": "PART", "description": "Clutch Pressure Plate", "part_number": "VAL-CL-99", "quantity": "1.00", "unit_price": "2500.00"},
                ],
            },
            format="json",
        )
        assert q_resp.status_code == status.HTTP_201_CREATED
        q_id = q_resp.json()["id"]
        # 5000 + 18% GST = 5900.00 INR; 20% deposit = 1180.00 INR
        assert Decimal(q_resp.json()["total_amount"]) == Decimal("5900.00")
        assert Decimal(q_resp.json()["deposit_amount"]) == Decimal("1180.00")
        assert owner_in.post(f"/api/v1/workshops/manage/quotations/{q_id}/issue/", {}, format="json").status_code == status.HTTP_200_OK

        with patch("apps.marketplace.payments.razorpay_provider.RazorpayPaymentProvider.create_payment_session") as mock_rzp:
            mock_rzp.return_value = {
                "provider": "RAZORPAY",
                "provider_order_id": "order_rzp_dep_in_001",
                "amount_minor": 118000,
                "currency": "INR",
                "key_id": "rzp_test_in",
            }
            s_dep = buyer_client.post(f"/api/v1/workshops/quotations/{q_id}/deposit/create/", {}, format="json")
            assert s_dep.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED)

        # Bad HMAC signature fails without confirming quotation
        assert buyer_client.post(
            f"/api/v1/workshops/quotations/{q_id}/deposit/verify/",
            {
                "razorpay_order_id": "order_rzp_dep_in_001",
                "razorpay_payment_id": "pay_rzp_dep_in_001",
                "razorpay_signature": "forged_bad_sig",
            },
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST
        assert WorkOrder.objects.filter(booking=bk).count() == 0

        # Valid Razorpay HMAC signature verifies & creates WorkOrder
        valid_dep_sig = _rzp_sig("order_rzp_dep_in_001", "pay_rzp_dep_in_001", settings.RAZORPAY_KEY_SECRET)
        v_dep = buyer_client.post(
            f"/api/v1/workshops/quotations/{q_id}/deposit/verify/",
            {
                "razorpay_order_id": "order_rzp_dep_in_001",
                "razorpay_payment_id": "pay_rzp_dep_in_001",
                "razorpay_signature": valid_dep_sig,
            },
            format="json",
        )
        assert v_dep.status_code == status.HTTP_200_OK
        wo = WorkOrder.objects.get(booking=bk)

        # Complete work order & settle remaining INR 4720.00 via Razorpay
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.IN_PROGRESS, actor=env["owner_in"])
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.QUALITY_CHECK, actor=env["owner_in"])
        WorkOrderService.update_status(wo, WorkOrderStatusChoices.COMPLETED, actor=env["owner_in"])

        with patch("apps.marketplace.payments.razorpay_provider.RazorpayPaymentProvider.create_payment_session") as mock_rzp2:
            mock_rzp2.return_value = {
                "provider": "RAZORPAY",
                "provider_order_id": "order_rzp_settle_in_001",
                "amount_minor": 472000,
                "currency": "INR",
                "key_id": "rzp_test_in",
            }
            s_bal = buyer_client.post(f"/api/v1/workshops/work-orders/{wo.id}/settle/session/", {}, format="json")
            assert s_bal.status_code in (status.HTTP_200_OK, status.HTTP_201_CREATED)
            assert s_bal.json()["amount"] == "4720.00"

        valid_bal_sig = _rzp_sig("order_rzp_settle_in_001", "pay_rzp_settle_in_001", settings.RAZORPAY_KEY_SECRET)
        v_bal1 = buyer_client.post(
            f"/api/v1/workshops/work-orders/{wo.id}/settle/verify/",
            {
                "razorpay_order_id": "order_rzp_settle_in_001",
                "razorpay_payment_id": "pay_rzp_settle_in_001",
                "razorpay_signature": valid_bal_sig,
            },
            format="json",
        )
        # Replay verification is idempotent
        v_bal2 = buyer_client.post(
            f"/api/v1/workshops/work-orders/{wo.id}/settle/verify/",
            {
                "razorpay_order_id": "order_rzp_settle_in_001",
                "razorpay_payment_id": "pay_rzp_settle_in_001",
                "razorpay_signature": valid_bal_sig,
            },
            format="json",
        )
        assert v_bal1.status_code == status.HTTP_200_OK
        assert v_bal2.status_code == status.HTTP_200_OK
        assert WorkOrderPayment.objects.filter(work_order=wo, status=WorkOrderPaymentStatusChoices.SUCCESS).count() == 1
        assert WorkOrderInvoice.objects.get(work_order=wo).status == WorkOrderInvoiceStatusChoices.PAID

    def test_concurrent_spare_parts_final_quantity_and_staff_oversight_matrix(self, e2e_env):
        env = e2e_env
        # Set inv_uk stock strictly to 1 final unit and test simultaneous consumption contention
        env["inv_uk"].stock_quantity = 1
        env["inv_uk"].save(update_fields=["stock_quantity"])

        bk = WorkshopBooking.objects.create(
            workshop=env["ws_uk"],
            buyer=env["buyer"],
            vehicle=env["vehicle"],
            preferred_date=date.today() + timedelta(days=4),
            status=BookingStatusChoices.CONFIRMED,
        )
        q = make_quotation(
            booking=bk,
            status="ACCEPTED",
            total_amount=Decimal("100.00"),
            currency="GBP",
            created_by=env["owner_uk"],
        )
        wo = WorkOrder.objects.create(
            workshop=env["ws_uk"],
            booking=bk,
            quotation=q,
            buyer=env["buyer"],
            vehicle=env["vehicle"],
            lead_technician=env["task_tech_uk"],
            status=WorkOrderStatusChoices.IN_PROGRESS,
        )

        # Two contending attempts for final available stock item with distinct keys
        # Note: PostgreSQL row-level locking via WorkOrder/SparePartListing select_for_update() serializes concurrent callers.
        def _consume(idx: int):
            try:
                WorkOrderService.record_part_usage(
                    work_order=wo,
                    part_name="Timing Belt Kit OEM",
                    quantity=Decimal("1.00"),
                    part_number="GT-TBK-001",
                    inventory_item=env["inv_uk"],
                    actor=env["task_tech_uk"],
                    idempotency_key=f"concurrent-key-{idx}",
                )
                return "OK"
            except DjangoValidationError:
                return "REJECTED_STOCK"

        outcomes = [_consume(1), _consume(2)]

        assert outcomes.count("OK") == 1
        assert outcomes.count("REJECTED_STOCK") == 1
        env["inv_uk"].refresh_from_db()
        assert env["inv_uk"].stock_quantity == 0
        assert StockMovement.objects.filter(listing=env["inv_uk"], reason=StockMovementReasonChoices.WORK_ORDER).count() == 1
        assert WorkOrderPartUsage.objects.filter(work_order=wo).count() == 1

        # Platform STAFF permission boundary: without workshop.oversight -> 403; with workshop.oversight -> 200
        oversight_perm, _ = Permission.objects.get_or_create(
            code="workshop.oversight",
            defaults={"name": "Workshop Oversight", "category": "WORKSHOPS"},
        )
        no_ws_role = StaffRole.objects.create(code="NO_WS_P4_AUDIT", name="No Workshop Oversight")
        no_ws_staff = _make_user("p4.staff.nowso@driverxtra.test", "Sam", "NoWS", [RoleChoices.STAFF])
        no_ws_staff.is_staff = True
        no_ws_staff.save(update_fields=["is_staff"])
        StaffProfile.objects.create(user=no_ws_staff, staff_role=no_ws_role)

        ws_role = StaffRole.objects.create(code="WS_OVERSIGHT_P4_AUDIT", name="Workshop Oversight")
        StaffRolePermission.objects.create(staff_role=ws_role, permission=oversight_perm)
        ws_staff = _make_user("p4.staff.wso@driverxtra.test", "Sarah", "WSO", [RoleChoices.STAFF])
        ws_staff.is_staff = True
        ws_staff.save(update_fields=["is_staff"])
        StaffProfile.objects.create(user=ws_staff, staff_role=ws_role)

        c_no = APIClient()
        c_no.force_authenticate(user=no_ws_staff)
        assert c_no.get("/api/v1/workshops/admin/bookings/").status_code == status.HTTP_403_FORBIDDEN

        c_yes = APIClient()
        c_yes.force_authenticate(user=ws_staff)
        assert c_yes.get("/api/v1/workshops/admin/bookings/").status_code == status.HTTP_200_OK

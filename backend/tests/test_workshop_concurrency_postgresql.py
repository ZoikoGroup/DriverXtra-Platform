"""
Phase 5: Real PostgreSQL Concurrency Verification for DriverXtra Workshop.

Exercises true concurrent database connections and row-level locking (`SELECT ... FOR UPDATE`)
against PostgreSQL for:
  1. Spare-parts stock decrement (final unit contention, no negative stock)
  2. Spare-parts idempotency under concurrent replay
  3. Work-order settlement verification (duplicate payment ID & competing balance payments)
  4. Workshop cancellation & refund concurrency (cannot refund > refundable amount)

Skipped on SQLite; run with `TEST_USE_SQLITE=False`.
"""
import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import close_old_connections, connection
from django.db.models import Sum

from apps.catalogue.models import PartCategory
from apps.garage.models import GarageVehicle
from apps.identity.models import AccountStatusChoices, RoleChoices, User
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
    WorkOrder,
    WorkOrderInvoice,
    WorkOrderInvoiceStatusChoices,
    WorkOrderPartUsage,
    WorkOrderPayment,
    WorkOrderPaymentStatusChoices,
    WorkOrderSettlementStatusChoices,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopRefund,
    WorkshopRefundStatusChoices,
)
from apps.workshops.refund_service import WorkshopRefundService
from apps.workshops.services import WorkOrderService
from apps.workshops.settlement_service import WorkOrderSettlementService
from platform_core.audit.models import AuditLog
from tests.quotation_states import make_quotation


pytestmark = [
    pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="PostgreSQL row-lock concurrency tests; run with TEST_USE_SQLITE=False against PostgreSQL.",
    ),
    pytest.mark.django_db(transaction=True),
]


def _make_pg_fixture():
    suffix = uuid.uuid4().hex[:8]
    owner = User.objects.create_user(
        email=f"pg.owner.{suffix}@garage.test",
        password="PgConcurrencyPass123!",
        first_name="PG",
        last_name="Owner",
        phone_number="+447700900111",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    owner.add_role(RoleChoices.WORKSHOP)

    tech = User.objects.create_user(
        email=f"pg.tech.{suffix}@garage.test",
        password="PgConcurrencyPass123!",
        first_name="PG",
        last_name="Tech",
        phone_number="+447700900222",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    tech.add_role(RoleChoices.WORKSHOP)

    buyer = User.objects.create_user(
        email=f"pg.buyer.{suffix}@driverxtra.test",
        password="PgConcurrencyPass123!",
        first_name="PG",
        last_name="Buyer",
        phone_number="+447700900333",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    buyer.add_role(RoleChoices.BUYER)

    org = Organisation.objects.create(
        name=f"PG Garage {suffix}",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        created_by=owner,
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    org.add_member(tech, role=OrganisationRoleChoices.TECHNICIAN)

    workshop = WorkshopProfile.objects.create(
        organisation=org,
        business_name=f"PG Workshop {suffix}",
        slug=f"pg-workshop-{suffix}",
        city="London",
        country="GB",
        currency="GBP",
        bay_capacity=3,
        is_verified=True,
        is_accepting_bookings=True,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("20.00"),
    )

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="BMW",
        model="330i",
        year=2022,
        registration_plate=f"PG{suffix[:4].upper()}",
        vin=f"WBA{suffix.upper()}0000001"[:17],
        current_odometer=15000,
        odometer_unit="mi",
    )

    part_cat, _ = PartCategory.objects.get_or_create(
        slug="pg-conc-parts",
        defaults={"name": "PG Concurrency Parts"},
    )
    part_listing = SparePartListing.objects.create(
        organisation=org,
        seller=owner,
        category=part_cat,
        name="Bosch Brake Caliper",
        brand="Bosch",
        mpn=f"BSH-{suffix}",
        price=Decimal("80.00"),
        currency="GBP",
        stock_quantity=1,
        status=ListingStatusChoices.APPROVED,
    )

    booking = WorkshopBooking.objects.create(
        workshop=workshop,
        buyer=buyer,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=2),
        status=BookingStatusChoices.CONFIRMED,
    )
    quotation = make_quotation(
        booking=booking,
        status="ACCEPTED",
        total_amount=Decimal("200.00"),
        currency="GBP",
        requires_deposit=True,
        deposit_percentage=Decimal("25.00"),
        deposit_amount=Decimal("50.00"),
        deposit_status=DepositStatusChoices.PAID,
        deposit_provider="STRIPE",
        deposit_order_id=f"cs_dep_{suffix}",
        deposit_transaction_id=f"pi_dep_{suffix}",
        created_by=owner,
    )
    wo = WorkOrder.objects.create(
        workshop=workshop,
        booking=booking,
        quotation=quotation,
        buyer=buyer,
        vehicle=vehicle,
        lead_technician=tech,
        status=WorkOrderStatusChoices.IN_PROGRESS,
    )
    return {
        "owner": owner,
        "tech": tech,
        "buyer": buyer,
        "workshop": workshop,
        "booking": booking,
        "quotation": quotation,
        "wo": wo,
        "part_listing": part_listing,
    }


def test_pg_concurrent_spare_parts_final_unit_prevents_negative_stock():
    env = _make_pg_fixture()
    part = env["part_listing"]
    assert part.stock_quantity == 1

    barrier = threading.Barrier(2)
    results = []
    lock = threading.Lock()

    def worker(idx: int):
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            WorkOrderService.record_part_usage(
                work_order=env["wo"],
                part_name="Bosch Brake Caliper",
                quantity=Decimal("1.00"),
                part_number=part.mpn,
                inventory_item=part,
                actor=env["tech"],
                idempotency_key=f"pg-unit-race-{idx}",
            )
            outcome = ("OK", None)
        except Exception as exc:
            outcome = ("ERR", f"{type(exc).__name__}: {exc}")
        finally:
            close_old_connections()
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker, args=(1,)), threading.Thread(target=worker, args=(2,))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert len(results) == 2
    ok_count = sum(1 for tag, _ in results if tag == "OK")
    err_msgs = [msg for tag, msg in results if tag == "ERR"]
    assert ok_count == 1, f"Expected exactly 1 success under Postgres row lock, got {results}"
    assert len(err_msgs) == 1 and "Insufficient inventory stock" in err_msgs[0]

    part.refresh_from_db()
    assert part.stock_quantity == 0
    assert StockMovement.objects.filter(listing=part, reason=StockMovementReasonChoices.WORK_ORDER).count() == 1
    assert WorkOrderPartUsage.objects.filter(work_order=env["wo"]).count() == 1


def test_pg_concurrent_part_usage_idempotency_deducts_once():
    env = _make_pg_fixture()
    part = env["part_listing"]
    part.stock_quantity = 3
    part.save(update_fields=["stock_quantity"])

    barrier = threading.Barrier(2)
    outcomes = []
    lock = threading.Lock()

    def worker():
        close_old_connections()
        try:
            barrier.wait(timeout=10)
            usage = WorkOrderService.record_part_usage(
                work_order=env["wo"],
                part_name="Bosch Brake Caliper",
                quantity=Decimal("1.00"),
                part_number=part.mpn,
                inventory_item=part,
                actor=env["tech"],
                idempotency_key="pg-shared-idem-key",
            )
            res = ("OK", str(usage.id), bool(getattr(usage, "_idempotent_replay", False)))
        except Exception as exc:
            res = ("ERR", f"{type(exc).__name__}: {exc}", False)
        finally:
            close_old_connections()
        with lock:
            outcomes.append(res)

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert len(outcomes) == 2
    assert all(tag == "OK" for tag, _, _ in outcomes), outcomes
    assert len({uid for _, uid, _ in outcomes}) == 1
    assert any(replay for _, _, replay in outcomes)

    part.refresh_from_db()
    assert part.stock_quantity == 2
    assert StockMovement.objects.filter(listing=part, reason=StockMovementReasonChoices.WORK_ORDER).count() == 1
    assert WorkOrderPartUsage.objects.filter(work_order=env["wo"]).count() == 1


def test_pg_concurrent_settlement_verification_duplicate_and_competing_payments():
    # Case A: Same payment_id verified concurrently -> single ledger row, idempotent return
    env_a = _make_pg_fixture()
    wo_a = env_a["wo"]
    WorkOrderService.update_status(wo_a, WorkOrderStatusChoices.QUALITY_CHECK, actor=env_a["owner"])
    WorkOrderService.update_status(wo_a, WorkOrderStatusChoices.COMPLETED, actor=env_a["owner"])

    WorkOrderPayment.objects.create(
        work_order=wo_a,
        payment_number=f"PAY-PG-A-{uuid.uuid4().hex[:6]}",
        amount=Decimal("150.00"),
        currency="GBP",
        provider="STRIPE",
        provider_order_id="cs_pg_dup_a",
        status=WorkOrderPaymentStatusChoices.PENDING,
        created_by=env_a["buyer"],
    )

    barrier_a = threading.Barrier(2)
    results_a = []
    lock_a = threading.Lock()

    with patch(
        "apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_payment",
        return_value=(True, "pi_pg_dup_a_ok", {"amount_minor": 15000}),
    ):
        def worker_a():
            close_old_connections()
            try:
                barrier_a.wait(timeout=10)
                _, payment = WorkOrderSettlementService.verify_settlement_payment(
                    work_order_id=wo_a.id,
                    payload={"session_id": "cs_pg_dup_a", "preferred_provider": "STRIPE"},
                    actor=env_a["buyer"],
                    preferred_provider="STRIPE",
                )
                out = ("OK", str(payment.id))
            except Exception as exc:
                out = ("ERR", f"{type(exc).__name__}: {exc}")
            finally:
                close_old_connections()
            with lock_a:
                results_a.append(out)

        threads = [threading.Thread(target=worker_a), threading.Thread(target=worker_a)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert len(results_a) == 2
    assert all(tag == "OK" for tag, _ in results_a), results_a
    assert len({pid for _, pid in results_a}) == 1
    assert WorkOrderPayment.objects.filter(work_order=wo_a, status=WorkOrderPaymentStatusChoices.SUCCESS).count() == 1
    wo_a.refresh_from_db()
    assert wo_a.settlement_status == WorkOrderSettlementStatusChoices.FULLY_PAID
    inv_a = WorkOrderInvoice.objects.get(work_order=wo_a)
    assert inv_a.status == WorkOrderInvoiceStatusChoices.PAID
    assert inv_a.outstanding_balance == Decimal("0.00")

    # Case B: Two distinct sessions both succeed at PSP concurrently -> only 1 settles balance; 2nd triggers auto-refund
    env_b = _make_pg_fixture()
    wo_b = env_b["wo"]
    WorkOrderService.update_status(wo_b, WorkOrderStatusChoices.QUALITY_CHECK, actor=env_b["owner"])
    WorkOrderService.update_status(wo_b, WorkOrderStatusChoices.COMPLETED, actor=env_b["owner"])

    for idx in (1, 2):
        WorkOrderPayment.objects.create(
            work_order=wo_b,
            payment_number=f"PAY-PG-B{idx}-{uuid.uuid4().hex[:5]}",
            amount=Decimal("150.00"),
            currency="GBP",
            provider="STRIPE",
            provider_order_id=f"cs_pg_race_{idx}",
            status=WorkOrderPaymentStatusChoices.PENDING,
            created_by=env_b["buyer"],
        )

    barrier_b = threading.Barrier(2)
    results_b = []
    lock_b = threading.Lock()

    def mock_verify(adapter, payload):
        sid = payload.get("session_id", "")
        pid = "pi_pg_race_1" if sid == "cs_pg_race_1" else "pi_pg_race_2"
        return (True, pid, {"amount_minor": 15000})

    with (
        patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_payment", side_effect=mock_verify),
        patch(
            "apps.marketplace.payments.stripe_provider.StripePaymentProvider.issue_refund",
            return_value=(True, "re_pg_late_auto_1", {"status": "succeeded"}),
        ),
    ):
        def worker_b(idx: int):
            close_old_connections()
            try:
                barrier_b.wait(timeout=10)
                _, payment = WorkOrderSettlementService.verify_settlement_payment(
                    work_order_id=wo_b.id,
                    payload={"session_id": f"cs_pg_race_{idx}", "preferred_provider": "STRIPE"},
                    actor=env_b["buyer"],
                    preferred_provider="STRIPE",
                )
                out = ("OK", payment.status)
            except Exception as exc:
                out = ("ERR", f"{type(exc).__name__}: {exc}")
            finally:
                close_old_connections()
            with lock_b:
                results_b.append(out)

        threads = [threading.Thread(target=worker_b, args=(1,)), threading.Thread(target=worker_b, args=(2,))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert len(results_b) == 2
    assert all(tag == "OK" for tag, _ in results_b), results_b
    assert WorkOrderPayment.objects.filter(work_order=wo_b, status=WorkOrderPaymentStatusChoices.SUCCESS).count() == 1
    late_payment = WorkOrderPayment.objects.get(work_order=wo_b, status=WorkOrderPaymentStatusChoices.REFUNDED)
    assert late_payment.is_late_payment is True
    assert "re_pg_late_auto_1" in (late_payment.error_message or "")
    assert AuditLog.objects.filter(
        resource_id=str(wo_b.id),
        event_type="workshop.work_order.late_settlement_refunded",
    ).count() == 1
    inv_b = WorkOrderInvoice.objects.get(work_order=wo_b)
    assert inv_b.outstanding_balance == Decimal("0.00")


def test_pg_concurrent_workshop_cancellation_cannot_double_refund():
    env = _make_pg_fixture()
    wo = env["wo"]
    part = env["part_listing"]

    # Record 1 part consumption and 1 partial settlement payment (75.00 GBP on top of 50.00 GBP deposit = 125.00 GBP refundable)
    WorkOrderService.record_part_usage(
        work_order=wo,
        part_name="Bosch Brake Caliper",
        quantity=Decimal("1.00"),
        part_number=part.mpn,
        inventory_item=part,
        actor=env["tech"],
        idempotency_key="pg-cancel-part-1",
    )
    WorkOrderPayment.objects.create(
        work_order=wo,
        payment_number=f"PAY-PG-REF-{uuid.uuid4().hex[:6]}",
        amount=Decimal("75.00"),
        currency="GBP",
        provider="STRIPE",
        provider_order_id="cs_pg_refund_p1",
        provider_payment_id="pi_pg_refund_p1",
        status=WorkOrderPaymentStatusChoices.SUCCESS,
        created_by=env["buyer"],
    )

    barrier = threading.Barrier(2)
    outcomes = []
    lock = threading.Lock()

    with patch(
        "apps.marketplace.payments.stripe_provider.StripePaymentProvider.issue_refund",
        side_effect=[
            (True, "re_pg_dep_1", {"status": "succeeded"}),
            (True, "re_pg_wop_1", {"status": "succeeded"}),
            (True, "re_pg_unexpected_extra", {"status": "succeeded"}),
        ],
    ):
        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                WorkshopRefundService.process_booking_cancellation_refunds(
                    booking=env["booking"],
                    reason="Concurrent buyer cancel race",
                    actor=env["buyer"],
                )
                out = ("OK", None)
            except Exception as exc:
                out = ("ERR", str(exc))
            finally:
                close_old_connections()
            with lock:
                outcomes.append(out)

        threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert len(outcomes) == 2
    assert sum(1 for tag, _ in outcomes if tag == "OK") == 1, outcomes
    assert sum(1 for tag, msg in outcomes if tag == "ERR" and "already cancelled" in msg.lower()) == 1, outcomes

    total_refunded = (
        WorkshopRefund.objects.filter(
            booking=env["booking"],
            status=WorkshopRefundStatusChoices.SUCCEEDED,
        ).aggregate(total=Sum("amount"))["total"]
        or Decimal("0.00")
    )
    assert total_refunded == Decimal("125.00")
    part.refresh_from_db()
    assert part.stock_quantity == 1
    assert AuditLog.objects.filter(
        resource_type="WorkshopBooking",
        resource_id=str(env["booking"].id),
        event_type="workshop.booking.cancelled",
    ).count() == 1

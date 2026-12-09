"""
Phase 6: Production Security Hardening & Deployment Readiness Tests.

Covers:
  1. Production SECRET_KEY validation and HTTPS/HSTS/cookie/CSRF defaults when DEBUG=False.
  2. Sensitive log redaction filter.
  3. Razorpay fail-closed API verification (removes HMAC-only bypass on HTTPError/network error
     and blocks pay_mock_/pay_test_ shortcuts in production).
  4. Stripe fail-closed 404 handling, placeholder webhook secret rejection, and timestamp replay tolerance.
  5. Workshop deposit & settlement webhook handling for checkout.session.completed,
     unpaid sessions, failed/expired payment events, and audit trail integrity.
"""
import hashlib
import hmac
import io
import json
import logging
import os
import subprocess
import sys
import time
import urllib.error
import uuid
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.conf import settings
from django.utils import timezone

from apps.garage.models import GarageVehicle
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider
from apps.marketplace.payments.stripe_provider import StripePaymentProvider
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.deposit_service import WorkshopDepositPaymentService
from apps.workshops.models import (
    BookingStatusChoices,
    DepositStatusChoices,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderInvoice,
    WorkOrderInvoiceStatusChoices,
    WorkOrderPayment,
    WorkOrderPaymentStatusChoices,
    WorkOrderSettlementStatusChoices,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
)
from apps.workshops.settlement_service import WorkOrderSettlementService
from common.security import (
    SensitiveDataRedactionFilter,
    is_placeholder_secret,
    validate_secret_key_for_runtime,
)
from platform_core.audit.models import AuditLog
from tests.quotation_states import make_quotation


def test_secret_key_validation_and_placeholder_detection():
    assert is_placeholder_secret("") is True
    assert is_placeholder_secret("whsec_test_placeholder_secret") is True
    assert is_placeholder_secret("rzp_test_webhook_secret") is True
    assert is_placeholder_secret("django-insecure-abc123") is True
    assert is_placeholder_secret("c7c763cb99d851aa2c0b35f2d260fd4651aa2c7c763cb") is False

    # Dev/testing allows short/dev keys as long as non-empty
    validate_secret_key_for_runtime("django-insecure-local-dev", debug=True, is_testing=False)

    # Production rejects empty, placeholder, or short SECRET_KEY
    with pytest.raises(ValueError):
        validate_secret_key_for_runtime("django-insecure-local-dev", debug=False, is_testing=False)
    with pytest.raises(ValueError):
        validate_secret_key_for_runtime("short-key", debug=False, is_testing=False)

    # Strong >= 32-char non-default key succeeds in production
    validate_secret_key_for_runtime("k9P2mX7vQ4wL8nR3tY6zB1cV5fH0jD4sA9eU2", debug=False, is_testing=False)


def test_sensitive_data_redaction_filter_masks_credentials():
    logger = logging.getLogger("phase6.redaction.test")
    record = logger.makeRecord(
        name="phase6.redaction.test",
        level=logging.INFO,
        fn=__file__,
        lno=1,
        msg="Auth header Bearer eyJhbGciOiJIUzI1NiJ9.secret.sig key=%s razorpay_signature=%s",
        args=("sk_live_realKey987654", "deadbeef123456"),
        exc_info=None,
    )
    redactor = SensitiveDataRedactionFilter()
    assert redactor.filter(record) is True
    rendered = record.getMessage()
    assert "eyJhbGciOiJIUzI1NiJ9" not in rendered
    assert "realKey987654" not in rendered
    assert "deadbeef123456" not in rendered
    assert "[REDACTED]" in rendered


def test_production_settings_hardening_via_clean_subprocess():
    backend_dir = str(settings.BASE_DIR)

    # 1. Default insecure SECRET_KEY must fail fast when DEBUG=False and IS_TESTING=False
    bad_env = {
        **os.environ,
        "DEBUG": "False",
        "IS_TESTING": "False",
        "USE_SQLITE": "True",
        "SECRET_KEY": "django-insecure-driverxtra-phase1-super-secret-key-change-in-production",
    }
    bad_proc = subprocess.run(
        [sys.executable, "-c", "import config.settings"],
        cwd=backend_dir,
        env=bad_env,
        capture_output=True,
        text=True,
    )
    assert bad_proc.returncode != 0
    assert "SECRET_KEY" in bad_proc.stderr

    # 2. Strong production env configures HTTPS, cookies, HSTS, CSRF, and clears gateway placeholder defaults
    good_env = {
        **os.environ,
        "DEBUG": "False",
        "IS_TESTING": "False",
        "USE_SQLITE": "True",
        "SECRET_KEY": "P9xK4mV2qL8nR7tY1zB6cW3fH5jD0sA8eU2gN4pQ",
        "ALLOWED_HOSTS": "api.driverxtra.com",
        "CORS_ALLOWED_ORIGINS": "https://app.driverxtra.com",
    }
    for key in (
        "STRIPE_SECRET_KEY",
        "STRIPE_PUBLISHABLE_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "RAZORPAY_KEY_ID",
        "RAZORPAY_KEY_SECRET",
        "RAZORPAY_WEBHOOK_SECRET",
        "CSRF_TRUSTED_ORIGINS",
        "SECURE_SSL_REDIRECT",
        "SESSION_COOKIE_SECURE",
        "CSRF_COOKIE_SECURE",
        "SECURE_HSTS_SECONDS",
    ):
        good_env.pop(key, None)

    probe = (
        "import json, django; "
        "from django.conf import settings; "
        "import os; os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings'); "
        "django.setup(); "
        "print(json.dumps({"
        "'debug': settings.DEBUG, "
        "'ssl_redirect': settings.SECURE_SSL_REDIRECT, "
        "'session_secure': settings.SESSION_COOKIE_SECURE, "
        "'csrf_secure': settings.CSRF_COOKIE_SECURE, "
        "'hsts': settings.SECURE_HSTS_SECONDS, "
        "'x_frame': settings.X_FRAME_OPTIONS, "
        "'csrf_origins': settings.CSRF_TRUSTED_ORIGINS, "
        "'payment_test_mode': settings.PAYMENT_TEST_MODE, "
        "'stripe_wh': settings.STRIPE_WEBHOOK_SECRET, "
        "'rzp_wh': settings.RAZORPAY_WEBHOOK_SECRET"
        "}))"
    )
    good_proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=backend_dir,
        env=good_env,
        capture_output=True,
        text=True,
    )
    assert good_proc.returncode == 0, good_proc.stderr
    parsed = json.loads(good_proc.stdout.strip().splitlines()[-1])
    assert parsed["debug"] is False
    assert parsed["ssl_redirect"] is True
    assert parsed["session_secure"] is True
    assert parsed["csrf_secure"] is True
    assert parsed["hsts"] == 31536000
    assert parsed["x_frame"] == "DENY"
    assert parsed["csrf_origins"] == ["https://app.driverxtra.com"]
    assert parsed["payment_test_mode"] is False
    assert parsed["stripe_wh"] == ""
    assert parsed["rzp_wh"] == ""


def test_razorpay_production_verification_fails_closed_without_hmac_fallback(monkeypatch):
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "IS_TESTING", False)
    monkeypatch.setattr(settings, "PAYMENT_TEST_MODE", True)

    provider = RazorpayPaymentProvider(
        key_id="rzp_live_1234567890",
        key_secret="real_live_secret_123456",
        webhook_secret="wh_live_secret_987654",
    )
    assert provider.test_mode is False

    order_id = "order_live_001"
    pay_id = "pay_test_spoofed_123"
    sig = hmac.new(
        provider.key_secret.encode("utf-8"),
        f"{order_id}|{pay_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    order = SimpleNamespace(
        id=uuid.uuid4(),
        order_number="ORD-RZP-1",
        total_amount=Decimal("500.00"),
        currency="INR",
        payment_reference=order_id,
    )

    # Even with valid HMAC + pay_test_ prefix, HTTPError 404 must fail closed (never succeed)
    http_404 = urllib.error.HTTPError(
        url="https://api.razorpay.com/v1/payments/pay_test_spoofed_123",
        code=404,
        msg="Not Found",
        hdrs=None,
        fp=io.BytesIO(b'{"error": {"description": "No payment found"}}'),
    )
    with patch("urllib.request.urlopen", side_effect=http_404):
        ok, msg, details = provider.verify_payment(
            order,
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": pay_id,
                "razorpay_signature": sig,
            },
        )
    assert ok is False
    assert "404" in msg
    assert details.get("http_code") == 404

    # Network error must also fail closed
    with patch("urllib.request.urlopen", side_effect=ConnectionError("upstream timeout")):
        ok_net, msg_net, _ = provider.verify_payment(
            order,
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": pay_id,
                "razorpay_signature": sig,
            },
        )
    assert ok_net is False
    assert "Failed to verify payment" in msg_net

    # Placeholder webhook secret rejected in production
    bad_wh_provider = RazorpayPaymentProvider(
        key_id="rzp_live_1234567890",
        key_secret="real_live_secret_123456",
        webhook_secret="rzp_test_webhook_secret",
    )
    wh_body = b'{"event": "payment.captured"}'
    forged_sig = hmac.new(b"rzp_test_webhook_secret", wh_body, hashlib.sha256).hexdigest()
    ok_wh, _, _, err_wh = bad_wh_provider.verify_webhook(wh_body, {"X-Razorpay-Signature": forged_sig})
    assert ok_wh is False
    assert "not configured securely" in err_wh.get("error", "")


def test_stripe_production_404_placeholder_webhook_and_replay_window(monkeypatch):
    monkeypatch.setattr(settings, "DEBUG", False)
    monkeypatch.setattr(settings, "IS_TESTING", False)
    monkeypatch.setattr(settings, "PAYMENT_TEST_MODE", True)

    provider = StripePaymentProvider(
        publishable_key="pk_live_1234567890",
        secret_key="sk_live_1234567890",
        webhook_secret="whsec_test_placeholder_secret",
    )
    assert provider.test_mode is False

    # 1. Placeholder webhook secret must fail closed in production even if signed with placeholder string
    body = json.dumps({"id": "evt_1", "type": "checkout.session.completed"}).encode("utf-8")
    ts = str(int(time.time()))
    forged_v1 = hmac.new(
        b"whsec_test_placeholder_secret",
        f"{ts}.{body.decode()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    ok_ph, _, _, err_ph = provider.verify_webhook(body, {"Stripe-Signature": f"t={ts},v1={forged_v1}"})
    assert ok_ph is False
    assert "not configured securely" in err_ph.get("error", "")

    # 2. Stale webhook timestamp outside tolerance must fail closed
    real_wh_provider = StripePaymentProvider(
        publishable_key="pk_live_1234567890",
        secret_key="sk_live_1234567890",
        webhook_secret="whsec_live_real_secret_987654",
    )
    old_ts = str(int(time.time()) - 900)
    old_v1 = hmac.new(
        b"whsec_live_real_secret_987654",
        f"{old_ts}.{body.decode()}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    ok_old, _, _, err_old = real_wh_provider.verify_webhook(body, {"Stripe-Signature": f"t={old_ts},v1={old_v1}"})
    assert ok_old is False
    assert "tolerance" in err_old.get("error", "")

    # 3. Real Stripe 404 on session verify must fail closed even in DEBUG=True local test mode
    monkeypatch.setattr(settings, "DEBUG", True)
    dev_real_stripe = StripePaymentProvider(
        publishable_key="pk_test_1234567890",
        secret_key="sk_test_realkey_1234567890",
        webhook_secret="whsec_dev_secret_987654",
        test_mode=True,
    )
    order = SimpleNamespace(
        id=uuid.uuid4(),
        order_number="ORD-ST-404",
        total_amount=Decimal("50.00"),
        currency="GBP",
        buyer=SimpleNamespace(email="buyer@example.com"),
        payment_reference="cs_test_nonexistent_123",
    )
    http_404 = urllib.error.HTTPError(
        url="https://api.stripe.com/v1/checkout/sessions/cs_test_nonexistent_123",
        code=404,
        msg="Not Found",
        hdrs=None,
        fp=io.BytesIO(b'{"error": {"message": "No such checkout.session"}}'),
    )
    with patch("urllib.request.urlopen", side_effect=http_404):
        ok_404, msg_404, _ = dev_real_stripe.verify_payment(order, {"session_id": "cs_test_nonexistent_123"})
    assert ok_404 is False
    assert "404" in msg_404


@pytest.mark.django_db
def test_workshop_deposit_and_settlement_webhooks_hardened():
    owner = User.objects.create_user(
        email="p6.owner@garage.test",
        password="Phase6Password123!",
        first_name="Owner",
        last_name="P6",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    owner.add_role(RoleChoices.WORKSHOP)
    buyer = User.objects.create_user(
        email="p6.buyer@driverxtra.test",
        password="Phase6Password123!",
        first_name="Buyer",
        last_name="P6",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    buyer.add_role(RoleChoices.BUYER)

    org = Organisation.objects.create(
        name="Phase 6 Garage",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        created_by=owner,
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    ws = WorkshopProfile.objects.create(
        organisation=org,
        business_name="Phase 6 Garage",
        slug="phase-6-garage",
        city="London",
        country="GB",
        currency="GBP",
        is_verified=True,
        is_accepting_bookings=True,
    )
    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Audi",
        model="A4",
        year=2022,
        registration_plate="P6AUDI",
        vin="WAUZZZ8K000000001",
        current_odometer=10000,
        odometer_unit="mi",
    )

    booking = WorkshopBooking.objects.create(
        workshop=ws,
        buyer=buyer,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=2),
        status=BookingStatusChoices.ACCEPTED,
    )
    quotation = make_quotation(
        booking=booking,
        status=QuotationStatusChoices.ISSUED,
        total_amount=Decimal("200.00"),
        currency="GBP",
        requires_deposit=True,
        deposit_percentage=Decimal("25.00"),
        deposit_amount=Decimal("50.00"),
        deposit_status=DepositStatusChoices.PENDING,
        deposit_provider="STRIPE",
        deposit_order_id="cs_p6_dep_1",
        created_by=owner,
    )

    # 1. Unpaid checkout.session.completed must NOT confirm deposit or create WorkOrder
    unpaid_dep_body = json.dumps({
        "id": "evt_dep_unpaid",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_p6_dep_1", "payment_intent": "pi_p6_unpaid", "payment_status": "unpaid"}},
    }).encode("utf-8")
    ok_unpaid, _ = WorkshopDepositPaymentService.process_deposit_webhook(
        "STRIPE", unpaid_dep_body, {"stripe-signature": "test_stripe_sig_valid"}
    )
    assert ok_unpaid is False
    quotation.refresh_from_db()
    assert quotation.deposit_status == DepositStatusChoices.PENDING
    assert WorkOrder.objects.filter(booking=booking).count() == 0

    # 2. Paid checkout.session.completed confirms deposit, stores payment_intent, accepts quote, creates WorkOrder
    paid_dep_body = json.dumps({
        "id": "evt_dep_paid",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_p6_dep_1",
                "payment_intent": "pi_p6_dep_1",
                "payment_status": "paid",
                "amount_total": 5000,
                "currency": "gbp",
            }
        },
    }).encode("utf-8")
    ok_paid, _ = WorkshopDepositPaymentService.process_deposit_webhook(
        "STRIPE", paid_dep_body, {"stripe-signature": "test_stripe_sig_valid"}
    )
    assert ok_paid is True
    quotation.refresh_from_db()
    assert quotation.deposit_status == DepositStatusChoices.PAID
    assert quotation.deposit_transaction_id == "pi_p6_dep_1"
    wo = WorkOrder.objects.get(booking=booking)
    wo.status = WorkOrderStatusChoices.COMPLETED
    wo.completed_at = timezone.now()
    wo.save(update_fields=["status", "completed_at", "updated_at"])

    # 3. Settlement failed webhook marks PENDING payment as FAILED (never verifies success)
    pending_pay = WorkOrderPayment.objects.create(
        work_order=wo,
        payment_number="PAY-P6-FAIL-1",
        amount=Decimal("150.00"),
        currency="GBP",
        provider="STRIPE",
        provider_order_id="cs_p6_settle_1",
        status=WorkOrderPaymentStatusChoices.PENDING,
        created_by=buyer,
    )
    fail_wh_body = json.dumps({
        "id": "evt_settle_expired",
        "type": "checkout.session.expired",
        "data": {"object": {"id": "cs_p6_settle_1", "payment_status": "unpaid"}},
    }).encode("utf-8")
    ok_exp, _ = WorkOrderSettlementService.process_settlement_webhook(
        "STRIPE", fail_wh_body, {"stripe-signature": "test_stripe_sig_valid"}
    )
    assert ok_exp is True
    pending_pay.refresh_from_db()
    assert pending_pay.status == WorkOrderPaymentStatusChoices.FAILED
    assert AuditLog.objects.filter(resource_id=str(wo.id), event_type="workshop.work_order.settlement_failed").exists()
    wo.refresh_from_db()
    assert wo.settlement_status == WorkOrderSettlementStatusChoices.UNPAID

    # 4. New session settled by Stripe checkout.session.completed without mocking verify_settlement_payment
    ok_pay = WorkOrderPayment.objects.create(
        work_order=wo,
        payment_number="PAY-P6-OK-1",
        amount=Decimal("150.00"),
        currency="GBP",
        provider="STRIPE",
        provider_order_id="cs_p6_settle_2",
        status=WorkOrderPaymentStatusChoices.PENDING,
        created_by=buyer,
    )
    settle_ok_body = json.dumps({
        "id": "evt_settle_ok",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_p6_settle_2",
                "object": "checkout.session",
                "payment_intent": "pi_p6_settle_2",
                "payment_status": "paid",
            }
        },
    }).encode("utf-8")
    with patch("urllib.request.urlopen") as mock_open:
        # In test_mode without mock urlopen, provider.verify_payment resolves pi_cs_... or payment_intent;
        # avoid hitting live network by making _is_urlopen_mocked return False or simulating Stripe session JSON.
        mock_open.return_value.__enter__.return_value.read.return_value = json.dumps({
            "id": "cs_p6_settle_2",
            "status": "complete",
            "payment_status": "paid",
            "amount_total": 15000,
            "currency": "gbp",
            "payment_intent": "pi_p6_settle_2",
            "client_reference_id": str(wo.id),
            "metadata": {"order_number": wo.work_order_number},
        }).encode("utf-8")
        ok_s, msg_s = WorkOrderSettlementService.process_settlement_webhook(
            "STRIPE", settle_ok_body, {"stripe-signature": "test_stripe_sig_valid"}
        )
    assert ok_s is True, msg_s
    ok_pay.refresh_from_db()
    assert ok_pay.status == WorkOrderPaymentStatusChoices.SUCCESS
    wo.refresh_from_db()
    assert wo.settlement_status == WorkOrderSettlementStatusChoices.FULLY_PAID
    assert WorkOrderInvoice.objects.get(work_order=wo).status == WorkOrderInvoiceStatusChoices.PAID


@pytest.mark.django_db
def test_workshop_deposit_webhook_amount_currency_signature_and_replay_validation():
    from apps.workshops.models import WorkshopDepositWebhookEvent

    owner = User.objects.create_user(
        email="p6.dep.owner@garage.test",
        password="Phase6Password123!",
        first_name="Owner",
        last_name="Dep",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    owner.add_role(RoleChoices.WORKSHOP)
    buyer = User.objects.create_user(
        email="p6.dep.buyer@driverxtra.test",
        password="Phase6Password123!",
        first_name="Buyer",
        last_name="Dep",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    buyer.add_role(RoleChoices.BUYER)

    org_gb = Organisation.objects.create(
        name="Phase 6 UK Dep Garage",
        type=OrganisationTypeChoices.WORKSHOP,
        country="GB",
        created_by=owner,
    )
    org_gb.add_member(owner, role=OrganisationRoleChoices.OWNER)
    ws_gb = WorkshopProfile.objects.create(
        organisation=org_gb,
        business_name="Phase 6 UK Dep Garage",
        slug="phase-6-uk-dep",
        city="London",
        country="GB",
        currency="GBP",
        is_verified=True,
        is_accepting_bookings=True,
    )

    org_in = Organisation.objects.create(
        name="Phase 6 IN Dep Garage",
        type=OrganisationTypeChoices.WORKSHOP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=owner,
    )
    org_in.add_member(owner, role=OrganisationRoleChoices.OWNER)
    ws_in = WorkshopProfile.objects.create(
        organisation=org_in,
        business_name="Phase 6 IN Dep Garage",
        slug="phase-6-in-dep",
        city="Mumbai",
        country="IN",
        currency="INR",
        is_verified=True,
        is_accepting_bookings=True,
    )

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="BMW",
        model="320d",
        year=2021,
        registration_plate="P6DEP1",
        vin="WBAP6DEP000000001",
        current_odometer=12000,
        odometer_unit="mi",
    )

    # --- Stripe GBP quotation (expected deposit: £75.00 = 7500 pence) ---
    bk_gb = WorkshopBooking.objects.create(
        workshop=ws_gb,
        buyer=buyer,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=3),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_gb = make_quotation(
        booking=bk_gb,
        status=QuotationStatusChoices.ISSUED,
        total_amount=Decimal("300.00"),
        currency="GBP",
        requires_deposit=True,
        deposit_percentage=Decimal("25.00"),
        deposit_amount=Decimal("75.00"),
        deposit_status=DepositStatusChoices.PENDING,
        deposit_provider="STRIPE",
        deposit_order_id="cs_p6_val_gbp",
        created_by=owner,
    )

    # 1. Invalid signature rejected -> deposit stays PENDING, 0 WorkOrders
    bad_sig_body = json.dumps({
        "id": "evt_gbp_bad_sig",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_p6_val_gbp", "payment_intent": "pi_gbp_1", "payment_status": "paid", "amount_total": 7500, "currency": "gbp"}},
    }).encode("utf-8")
    ok_bad_sig, msg_bad_sig = WorkshopDepositPaymentService.process_deposit_webhook(
        "STRIPE", bad_sig_body, {"Stripe-Signature": "t=1700000000,v1=forged_invalid_hmac"}
    )
    assert ok_bad_sig is False
    assert "invalid webhook signature" in msg_bad_sig.lower()
    q_gb.refresh_from_db()
    assert q_gb.deposit_status == DepositStatusChoices.PENDING

    # 2. Incorrect currency rejected ("usd" instead of "gbp")
    bad_curr_body = json.dumps({
        "id": "evt_gbp_bad_curr",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_p6_val_gbp", "payment_intent": "pi_gbp_1", "payment_status": "paid", "amount_total": 7500, "currency": "usd"}},
    }).encode("utf-8")
    ok_curr, msg_curr = WorkshopDepositPaymentService.process_deposit_webhook(
        "STRIPE", bad_curr_body, {"stripe-signature": "test_stripe_sig_valid"}
    )
    assert ok_curr is False
    assert "currency mismatch" in msg_curr.lower()
    q_gb.refresh_from_db()
    assert q_gb.deposit_status == DepositStatusChoices.PENDING
    assert q_gb.status == QuotationStatusChoices.ISSUED
    assert WorkOrder.objects.filter(booking=bk_gb).count() == 0

    # 3. Incorrect amount rejected (7000 instead of 7500) & missing amount rejected
    for eid, amt in (("evt_gbp_bad_amt", 7000), ("evt_gbp_no_amt", None)):
        obj = {"id": "cs_p6_val_gbp", "payment_intent": "pi_gbp_1", "payment_status": "paid", "currency": "gbp"}
        if amt is not None:
            obj["amount_total"] = amt
        body = json.dumps({"id": eid, "type": "checkout.session.completed", "data": {"object": obj}}).encode("utf-8")
        ok_amt, msg_amt = WorkshopDepositPaymentService.process_deposit_webhook(
            "STRIPE", body, {"stripe-signature": "test_stripe_sig_valid"}
        )
        assert ok_amt is False
        assert "amount" in msg_amt.lower()
        q_gb.refresh_from_db()
        assert q_gb.deposit_status == DepositStatusChoices.PENDING
        assert WorkOrder.objects.filter(booking=bk_gb).count() == 0

    assert AuditLog.objects.filter(
        resource_id=str(q_gb.id),
        event_type="workshop.quotation.deposit_webhook_rejected",
    ).count() == 3

    # 4. Valid Stripe GBP deposit webhook confirms PAID & creates 1 WorkOrder
    good_gbp_body = json.dumps({
        "id": "evt_gbp_valid_1",
        "type": "checkout.session.completed",
        "data": {"object": {"id": "cs_p6_val_gbp", "payment_intent": "pi_gbp_valid_1", "payment_status": "paid", "amount_total": 7500, "currency": "gbp"}},
    }).encode("utf-8")
    ok_good, _ = WorkshopDepositPaymentService.process_deposit_webhook(
        "STRIPE", good_gbp_body, {"stripe-signature": "test_stripe_sig_valid"}
    )
    assert ok_good is True
    q_gb.refresh_from_db()
    assert q_gb.deposit_status == DepositStatusChoices.PAID
    assert q_gb.status == QuotationStatusChoices.ACCEPTED
    assert WorkOrder.objects.filter(booking=bk_gb).count() == 1

    # 5. Duplicate webhook replay returns idempotent success without duplicate WorkOrder or audit
    ok_dup, msg_dup = WorkshopDepositPaymentService.process_deposit_webhook(
        "STRIPE", good_gbp_body, {"stripe-signature": "test_stripe_sig_valid"}
    )
    assert ok_dup is True
    assert "already processed" in msg_dup.lower()
    assert WorkOrder.objects.filter(booking=bk_gb).count() == 1
    assert AuditLog.objects.filter(resource_id=str(q_gb.id), event_type="workshop.quotation.deposit_paid").count() == 1

    # --- Razorpay INR quotation (expected deposit: ₹1000.00 = 100000 paise) ---
    bk_in = WorkshopBooking.objects.create(
        workshop=ws_in,
        buyer=buyer,
        vehicle=vehicle,
        preferred_date=date.today() + timedelta(days=4),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_in = make_quotation(
        booking=bk_in,
        status=QuotationStatusChoices.ISSUED,
        total_amount=Decimal("4000.00"),
        currency="INR",
        requires_deposit=True,
        deposit_percentage=Decimal("25.00"),
        deposit_amount=Decimal("1000.00"),
        deposit_status=DepositStatusChoices.PENDING,
        deposit_provider="RAZORPAY",
        deposit_order_id="order_p6_val_inr",
        created_by=owner,
    )

    def _rzp_headers(raw: bytes) -> dict:
        sig = hmac.new(settings.RAZORPAY_WEBHOOK_SECRET.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        return {"X-Razorpay-Signature": sig}

    # Incorrect Razorpay amount (90000 paise instead of 100000) & incorrect currency ("USD")
    rzp_bad_amt = json.dumps({
        "event": "payment.captured",
        "event_id": "evt_rzp_bad_amt",
        "payload": {"payment": {"entity": {"id": "pay_rzp_1", "order_id": "order_p6_val_inr", "amount": 90000, "currency": "INR", "status": "captured"}}},
    }).encode("utf-8")
    ok_r1, msg_r1 = WorkshopDepositPaymentService.process_deposit_webhook("RAZORPAY", rzp_bad_amt, _rzp_headers(rzp_bad_amt))
    assert ok_r1 is False and "amount mismatch" in msg_r1.lower()

    rzp_bad_curr = json.dumps({
        "event": "payment.captured",
        "event_id": "evt_rzp_bad_curr",
        "payload": {"payment": {"entity": {"id": "pay_rzp_1", "order_id": "order_p6_val_inr", "amount": 100000, "currency": "USD", "status": "captured"}}},
    }).encode("utf-8")
    ok_r2, msg_r2 = WorkshopDepositPaymentService.process_deposit_webhook("RAZORPAY", rzp_bad_curr, _rzp_headers(rzp_bad_curr))
    assert ok_r2 is False and "currency mismatch" in msg_r2.lower()

    q_in.refresh_from_db()
    assert q_in.deposit_status == DepositStatusChoices.PENDING
    assert WorkOrder.objects.filter(booking=bk_in).count() == 0

    # Valid Razorpay capture + duplicate replay
    rzp_good = json.dumps({
        "event": "payment.captured",
        "event_id": "evt_rzp_good_1",
        "payload": {"payment": {"entity": {"id": "pay_rzp_good_1", "order_id": "order_p6_val_inr", "amount": 100000, "currency": "INR", "status": "captured"}}},
    }).encode("utf-8")
    ok_r3, _ = WorkshopDepositPaymentService.process_deposit_webhook("RAZORPAY", rzp_good, _rzp_headers(rzp_good))
    ok_r4, msg_r4 = WorkshopDepositPaymentService.process_deposit_webhook("RAZORPAY", rzp_good, _rzp_headers(rzp_good))
    assert ok_r3 is True and ok_r4 is True and "already processed" in msg_r4.lower()
    q_in.refresh_from_db()
    assert q_in.deposit_status == DepositStatusChoices.PAID
    assert WorkOrder.objects.filter(booking=bk_in).count() == 1
    assert WorkshopDepositWebhookEvent.objects.get(event_id="evt_rzp_bad_amt").error_message != ""

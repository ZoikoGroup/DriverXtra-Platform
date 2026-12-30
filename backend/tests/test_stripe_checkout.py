import hashlib
import hmac
import io
import json
import time
import urllib.parse
import uuid
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from django.conf import settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.identity.models import User, RoleChoices
from apps.marketplace.models import (
    ListingStatusChoices,
    Order,
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    PaymentTransaction,
    PaymentWebhookEvent,
    SparePartListing,
)
from apps.marketplace.payments.service import PaymentService
from apps.marketplace.payments.stripe_provider import StripePaymentProvider
from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider


def generate_stripe_signature(payload_bytes: bytes, secret: str, timestamp: int = None) -> str:
    ts = timestamp or int(time.time())
    signed_payload = f"{ts}.{payload_bytes.decode('utf-8')}".encode('utf-8')
    sig = hmac.new(secret.encode('utf-8'), signed_payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def generate_razorpay_signature(order_id: str, payment_id: str, secret: str) -> str:
    msg = f"{order_id}|{payment_id}".encode('utf-8')
    return hmac.new(secret.encode('utf-8'), msg, hashlib.sha256).hexdigest()


@pytest.fixture
def brake_cat(db):
    return PartCategory.objects.create(name="Braking Systems", slug="braking-sys-stripe")


@pytest.fixture
def uk_part_listing(db, seller_user, brake_cat):
    return SparePartListing.objects.create(
        seller=seller_user,
        name="Brembo Front Brake Disc (UK)",
        brand="Brembo",
        mpn="BR-FD-UK-100",
        category=brake_cat,
        price=Decimal("150.00"),
        currency="GBP",
        hsn_code="8708",
        gst_rate=Decimal("0.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=10,
    )


@pytest.fixture
def in_part_listing(db, seller_user, brake_cat):
    return SparePartListing.objects.create(
        seller=seller_user,
        name="Brembo Front Brake Disc (India)",
        brand="Brembo",
        mpn="BR-FD-IN-100",
        category=brake_cat,
        price=Decimal("5000.00"),
        currency="INR",
        hsn_code="8708",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=10,
    )


@pytest.fixture
def buyer_client(buyer_user):
    client = APIClient()
    client.force_authenticate(user=buyer_user)
    return client


@pytest.fixture
def gbp_order(db, buyer_user, uk_part_listing):
    order = Order.objects.create(
        order_number=f"ORD-UK-{uuid.uuid4().hex[:8].upper()}",
        buyer=buyer_user,
        subtotal_taxable_amount=Decimal("150.00"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("150.00"),
        currency="GBP",
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        payment_status=PaymentStatusChoices.PENDING,
        payment_method=PaymentMethodChoices.ONLINE,
        shipping_name="John Buyer",
        shipping_phone="+447000000001",
        shipping_address_line1="10 Downing Street",
        shipping_city="London",
        shipping_state="London",
        shipping_postal_code="SW1A 2AA",
        shipping_country="United Kingdom",
    )
    OrderItem.objects.create(
        order=order,
        listing=uk_part_listing,
        title="Brembo Front Brake Disc (UK)",
        quantity=1,
        unit_price=Decimal("150.00"),
        taxable_amount=Decimal("150.00"),
        tax_amount=Decimal("0.00"),
        total_amount=Decimal("150.00"),
    )
    return order


# --------------------------------------------------------------------------
# 1. PROVIDER CURRENCY VALIDATION & PENCE CONVERSION
# --------------------------------------------------------------------------

@pytest.mark.django_db
def test_stripe_provider_currency_validation(gbp_order):
    provider = StripePaymentProvider()
    assert provider.supports_currency("GBP") is True
    assert provider.supports_currency("gbp") is True
    assert provider.supports_currency("USD") is True
    assert provider.supports_currency("EUR") is True
    assert provider.supports_currency("AUD") is True
    assert provider.supports_currency("CAD") is True
    assert provider.supports_currency("AED") is True
    assert provider.supports_currency("SGD") is True
    assert provider.supports_currency("INR") is False
    assert provider.supports_currency("JPY") is False

    # Attempting to create a session with an invalid currency order raises ValueError
    gbp_order.currency = "INR"
    with pytest.raises(ValueError, match="does not support currency 'INR'"):
        provider.create_payment_session(gbp_order)


@pytest.mark.django_db
def test_stripe_to_pence_conversion():
    provider = StripePaymentProvider()
    assert provider._to_pence(Decimal("150.00")) == 15000
    assert provider._to_pence(Decimal("0.99")) == 99
    assert provider._to_pence(Decimal("12.34")) == 1234
    assert provider._to_pence(Decimal("0.01")) == 1


# --------------------------------------------------------------------------
# 2. STRIPE CHECKOUT SESSION CREATION
# --------------------------------------------------------------------------

@pytest.mark.django_db
def test_stripe_checkout_session_creation_test_mode(gbp_order):
    provider = StripePaymentProvider(test_mode=True)
    session = provider.create_payment_session(
        gbp_order,
        return_url="https://driverxtra.com/platform?tab=orders&stripe_checkout=true",
        cancel_url="https://driverxtra.com/platform?tab=orders&stripe_checkout=cancelled",
    )

    assert session["provider"] == "STRIPE"
    assert session["currency"] == "GBP"
    assert session["amount"] == "150.00"
    assert session["amount_minor"] == 15000
    assert "checkout_url" in session
    assert "session_id=" in session["checkout_url"]
    assert session["session_id"].startswith("cs_test_")
    assert session["provider_order_id"].startswith("cs_test_")
    assert session["payment_intent_id"].startswith("pi_test_")


@pytest.mark.django_db
def test_stripe_checkout_session_creation_via_payment_service(gbp_order):
    session = PaymentService.create_payment_session(
        gbp_order,
        return_url="https://driverxtra.com/platform?tab=orders&stripe_checkout=true",
        cancel_url="https://driverxtra.com/platform?tab=orders&stripe_checkout=cancelled",
    )

    assert session["provider"] == "STRIPE"
    assert "checkout_url" in session
    assert gbp_order.payment_reference == session["provider_order_id"]

    # Verify PaymentTransaction was recorded in PENDING state
    tx = PaymentTransaction.objects.filter(order=gbp_order).first()
    assert tx is not None
    assert tx.provider == "STRIPE"
    assert tx.status == PaymentTransaction.StatusChoices.PENDING
    assert tx.provider_order_id == session["provider_order_id"]
    assert tx.amount == Decimal("150.00")
    assert tx.currency == "GBP"


@pytest.mark.django_db
def test_stripe_checkout_session_creation_live_api_mock(gbp_order):
    fake_stripe_session = {
        "id": "cs_live_realcheckoutsession123",
        "url": "https://checkout.stripe.com/c/pay/cs_live_realcheckoutsession123",
        "payment_intent": "pi_live_realintent456",
        "client_secret": "cs_live_realcheckoutsession123_secret_xyz",
        "payment_status": "unpaid",
        "amount_total": 15000,
        "currency": "gbp",
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_session).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        provider = StripePaymentProvider(secret_key="sk_live_genuine_test_key_12345")
        session = provider.create_payment_session(gbp_order)

        assert mock_urlopen.called
        req = mock_urlopen.call_args[0][0]
        assert req.get_full_url() == "https://api.stripe.com/v1/checkout/sessions"
        assert req.get_method() == "POST"

        assert session["session_id"] == "cs_live_realcheckoutsession123"
        assert session["checkout_url"] == "https://checkout.stripe.com/c/pay/cs_live_realcheckoutsession123"
        assert session["provider_order_id"] == "cs_live_realcheckoutsession123"
        assert session["payment_intent_id"] == "pi_live_realintent456"


# --------------------------------------------------------------------------
# 3. SERVER-SIDE PAYMENT VERIFICATION
# --------------------------------------------------------------------------

@pytest.mark.django_db
def test_server_side_verification_paid_session(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
        "payment_intent": "pi_live_verified_intent_789",
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid is True
    assert ref_or_err == "pi_live_verified_intent_789"
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PAID
    assert gbp_order.status == OrderStatusChoices.CONFIRMED
    assert gbp_order.paid_at is not None

    tx = PaymentTransaction.objects.filter(order=gbp_order, status=PaymentTransaction.StatusChoices.SUCCESS).first()
    assert tx is not None
    assert tx.provider == "STRIPE"
    assert tx.provider_transaction_id == "pi_live_verified_intent_789"


@pytest.mark.django_db
def test_server_side_verification_unpaid_session_rejected(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "unpaid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid is False
    assert "unpaid" in ref_or_err.lower()
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING

    tx = PaymentTransaction.objects.filter(order=gbp_order, status=PaymentTransaction.StatusChoices.FAILED).first()
    assert tx is not None
    assert "unpaid" in tx.error_message.lower()


@pytest.mark.django_db
def test_server_side_verification_amount_mismatch_rejected(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 5000,  # 50.00 GBP instead of 150.00 GBP
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid is False
    assert "does not match order amount" in ref_or_err
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_rejects_unmatched_session(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)

    # Caller attempts to verify with a fabricated session ID
    fabricated_session = "cs_fabricated_attacker_session_999"
    is_valid, ref_or_err, extra = PaymentService.verify_payment(
        order=gbp_order,
        payload={"session_id": fabricated_session},
    )

    assert is_valid is False
    assert "does not match the active session" in ref_or_err
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_with_associated_payment_intent(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]
    associated_pi = "pi_live_real_intent_matched_101"

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
        "payment_intent": associated_pi,
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id, "payment_intent_id": associated_pi},
            )

    assert is_valid is True
    assert ref_or_err == associated_pi
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PAID


@pytest.mark.django_db
def test_server_side_verification_rejects_fabricated_payment_intent(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
        "payment_intent": "pi_live_real_intent_matched_101",
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id, "payment_intent_id": "pi_fabricated_attacker_999"},
            )

    assert is_valid is False
    assert "does not match the active session" in ref_or_err
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_rejects_payment_intent_of_another_order(gbp_order, buyer_user, uk_part_listing):
    session_a = PaymentService.create_payment_session(gbp_order)

    order_b = Order.objects.create(
        order_number=f"ORD-UK-B-{uuid.uuid4().hex[:6].upper()}",
        buyer=buyer_user,
        subtotal_taxable_amount=Decimal("150.00"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("150.00"),
        currency="GBP",
        shipping_country="United Kingdom",
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        payment_status=PaymentStatusChoices.PENDING,
        payment_method=PaymentMethodChoices.ONLINE,
    )
    session_b = PaymentService.create_payment_session(order_b)

    # Attempt to verify Order A using Order B's session or payment intent
    is_valid, ref_or_err, extra = PaymentService.verify_payment(
        order=gbp_order,
        payload={"session_id": session_b["session_id"], "payment_intent_id": session_b["payment_intent_id"]},
    )
    assert is_valid is False
    assert "does not match the active session" in ref_or_err
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_rejects_session_belonging_to_another_buyer(gbp_order, seller_user):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(uuid.uuid4()),  # Another buyer's ID
        "metadata": {
            "order_number": "ORD-ANOTHER-BUYER-001",
            "buyer_email": "attacker@example.com",
        },
        "customer_email": "attacker@example.com",
        "payment_intent": "pi_live_intent_other_buyer",
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid is False
    assert "does not match order" in ref_or_err.lower() or "customer" in ref_or_err.lower()
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_rejects_expired_session(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "status": "expired",
        "payment_status": "unpaid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid is False
    assert "expired" in ref_or_err.lower() or "unpaid" in ref_or_err.lower()
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_rejects_currency_mismatch(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 15000,
        "currency": "usd",  # USD instead of GBP
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
        "payment_intent": "pi_live_usd_intent",
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid, ref_or_err, extra = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid is False
    assert "currency" in ref_or_err.lower()
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PENDING


@pytest.mark.django_db
def test_server_side_verification_idempotent_repeated_request(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]
    pi_id = "pi_live_idempotent_intent_999"

    fake_stripe_checkout = {
        "id": session_id,
        "payment_status": "paid",
        "amount_total": 15000,
        "currency": "gbp",
        "client_reference_id": str(gbp_order.id),
        "metadata": {"order_number": gbp_order.order_number},
        "payment_intent": pi_id,
    }

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_checkout).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    # First verification: succeeds and marks order as PAID
    with patch("urllib.request.urlopen", return_value=mock_resp):
        with patch.object(settings, "STRIPE_SECRET_KEY", "sk_live_test_key_12345678"):
            is_valid_1, ref_1, extra_1 = PaymentService.verify_payment(
                order=gbp_order,
                payload={"session_id": session_id},
            )

    assert is_valid_1 is True
    assert ref_1 == pi_id
    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PAID

    # Second verification: repeated request is idempotent, returns already paid
    is_valid_2, ref_2, extra_2 = PaymentService.verify_payment(
        order=gbp_order,
        payload={"session_id": session_id},
    )
    assert is_valid_2 is True
    assert extra_2.get("already_paid") is True


# --------------------------------------------------------------------------
# 4. STRIPE WEBHOOK PROCESSING
# --------------------------------------------------------------------------

@pytest.mark.django_db
def test_stripe_webhook_signature_verification():
    provider = StripePaymentProvider(webhook_secret="whsec_test_secret_12345")
    payload = {"id": "evt_test_1", "type": "checkout.session.completed"}
    payload_bytes = json.dumps(payload).encode("utf-8")

    valid_header = generate_stripe_signature(payload_bytes, "whsec_test_secret_12345")
    is_valid, event_id, event_type, data = provider.verify_webhook(
        payload_bytes,
        {"HTTP_STRIPE_SIGNATURE": valid_header},
    )
    assert is_valid is True
    assert event_id == "evt_test_1"
    assert event_type == "checkout.session.completed"

    # Tampered signature
    invalid_header = "t=12345,v1=bad_signature_hash"
    is_valid, event_id, event_type, data = provider.verify_webhook(
        payload_bytes,
        {"HTTP_STRIPE_SIGNATURE": invalid_header},
    )
    assert is_valid is False


@pytest.mark.django_db
def test_stripe_webhook_checkout_session_completed(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]
    pi_id = "pi_live_completed_via_webhook_001"

    webhook_payload = {
        "id": "evt_completed_123",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": session_id,
                "object": "checkout.session",
                "payment_status": "paid",
                "amount_total": 15000,
                "currency": "gbp",
                "client_reference_id": str(gbp_order.id),
                "metadata": {"order_number": gbp_order.order_number},
                "payment_intent": pi_id,
            }
        }
    }
    raw_body = json.dumps(webhook_payload).encode("utf-8")
    sig_header = generate_stripe_signature(raw_body, getattr(settings, 'STRIPE_WEBHOOK_SECRET', 'whsec_test_stripe_secret'))

    success, code, res = PaymentService.process_webhook(
        provider_name="STRIPE",
        request_body=raw_body,
        headers={"HTTP_STRIPE_SIGNATURE": sig_header},
    )

    assert success is True
    assert code == 200

    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.PAID
    assert gbp_order.status == OrderStatusChoices.CONFIRMED

    # Verify transaction record
    tx = PaymentTransaction.objects.filter(order=gbp_order, status=PaymentTransaction.StatusChoices.SUCCESS).first()
    assert tx is not None
    assert tx.provider_transaction_id == pi_id


@pytest.mark.django_db
def test_stripe_webhook_idempotency(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    webhook_payload = {
        "id": "evt_idempotent_test_456",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": session_id,
                "object": "checkout.session",
                "payment_status": "paid",
                "amount_total": 15000,
                "currency": "gbp",
                "client_reference_id": str(gbp_order.id),
                "metadata": {"order_number": gbp_order.order_number},
                "payment_intent": "pi_idemp_111",
            }
        }
    }
    raw_body = json.dumps(webhook_payload).encode("utf-8")
    sig_header = generate_stripe_signature(raw_body, getattr(settings, 'STRIPE_WEBHOOK_SECRET', 'whsec_test_stripe_secret'))

    # First delivery
    success1, code1, res1 = PaymentService.process_webhook("STRIPE", raw_body, {"HTTP_STRIPE_SIGNATURE": sig_header})
    assert success1 is True
    assert code1 == 200

    success_tx_count1 = PaymentTransaction.objects.filter(order=gbp_order, status=PaymentTransaction.StatusChoices.SUCCESS).count()
    assert success_tx_count1 == 1

    # Replayed duplicate delivery
    success2, code2, res2 = PaymentService.process_webhook("STRIPE", raw_body, {"HTTP_STRIPE_SIGNATURE": sig_header})
    assert success2 is True
    assert code2 == 200
    assert res2.get("replayed") is True or res2.get("status") == "already_processed"

    # Transaction count remains exactly 1 (no duplicates)
    success_tx_count2 = PaymentTransaction.objects.filter(order=gbp_order, status=PaymentTransaction.StatusChoices.SUCCESS).count()
    assert success_tx_count2 == 1


@pytest.mark.django_db
def test_stripe_webhook_checkout_session_expired(gbp_order, uk_part_listing):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]
    initial_stock = uk_part_listing.stock_quantity

    webhook_payload = {
        "id": "evt_expired_789",
        "type": "checkout.session.expired",
        "data": {
            "object": {
                "id": session_id,
                "object": "checkout.session",
                "payment_status": "unpaid",
                "amount_total": 15000,
                "currency": "gbp",
                "client_reference_id": str(gbp_order.id),
                "metadata": {"order_number": gbp_order.order_number},
            }
        }
    }
    raw_body = json.dumps(webhook_payload).encode("utf-8")
    sig_header = generate_stripe_signature(raw_body, getattr(settings, 'STRIPE_WEBHOOK_SECRET', 'whsec_test_stripe_secret'))

    success, code, res = PaymentService.process_webhook("STRIPE", raw_body, {"HTTP_STRIPE_SIGNATURE": sig_header})
    assert success is True

    gbp_order.refresh_from_db()
    assert gbp_order.status == OrderStatusChoices.CANCELLED
    assert gbp_order.payment_status == PaymentStatusChoices.CANCELLED

    # Reserved inventory returned
    uk_part_listing.refresh_from_db()
    assert uk_part_listing.stock_quantity == initial_stock + 1


@pytest.mark.django_db
def test_stripe_webhook_payment_intent_failed(gbp_order):
    session = PaymentService.create_payment_session(gbp_order)
    session_id = session["session_id"]

    webhook_payload = {
        "id": "evt_failed_001",
        "type": "payment_intent.payment_failed",
        "data": {
            "object": {
                "id": "pi_failed_intent_123",
                "object": "payment_intent",
                "amount": 15000,
                "currency": "gbp",
                "metadata": {"order_number": gbp_order.order_number},
                "last_payment_error": {"message": "Card was declined"},
            }
        }
    }
    raw_body = json.dumps(webhook_payload).encode("utf-8")
    sig_header = generate_stripe_signature(raw_body, getattr(settings, 'STRIPE_WEBHOOK_SECRET', 'whsec_test_stripe_secret'))

    success, code, res = PaymentService.process_webhook("STRIPE", raw_body, {"HTTP_STRIPE_SIGNATURE": sig_header})
    assert success is True

    gbp_order.refresh_from_db()
    assert gbp_order.payment_status == PaymentStatusChoices.FAILED


# --------------------------------------------------------------------------
# 5. MARKETPLACE API ENDPOINTS & RAZORPAY NON-REGRESSION
# --------------------------------------------------------------------------

@pytest.mark.django_db
def test_marketplace_checkout_uk_returns_stripe_checkout_url(buyer_client, uk_part_listing):
    payload = {
        "items": [{"listing_id": str(uk_part_listing.id), "quantity": 1}],
        "currency": "GBP",
        "payment_method": "ONLINE",
        "shipping_name": "Arthur Pendelton",
        "shipping_phone": "+44 7911 123456",
        "shipping_address_line1": "221B Baker Street",
        "shipping_city": "London",
        "shipping_state": "London",
        "shipping_postal_code": "NW1 6XE",
        "shipping_country": "United Kingdom",
        "return_url": "https://driverxtra.com/platform?tab=orders&stripe_checkout=true",
        "cancel_url": "https://driverxtra.com/platform?tab=orders&stripe_checkout=cancelled",
    }
    response = buyer_client.post("/api/v1/marketplace/orders/checkout/", payload, format="json")
    assert response.status_code == status.HTTP_201_CREATED

    data = response.json()
    assert data["status"] == "success"
    assert "order" in data
    assert data["order"]["currency"] == "GBP"
    assert data["order"]["payment_status"] == "PENDING"

    session = data.get("payment_session")
    assert session is not None
    assert session["provider"] == "STRIPE"
    assert "checkout_url" in session
    assert session["session_id"].startswith("cs_")


@pytest.mark.django_db
def test_marketplace_checkout_india_preserves_razorpay(buyer_client, in_part_listing):
    payload = {
        "items": [{"listing_id": str(in_part_listing.id), "quantity": 1}],
        "currency": "INR",
        "payment_method": "ONLINE",
        "place_of_supply": "MH",
        "shipping_name": "Rohan Gupta",
        "shipping_phone": "+91 9876543210",
        "shipping_address_line1": "Flat 4B, Greenfield Heights",
        "shipping_city": "Mumbai",
        "shipping_state": "MH",
        "shipping_postal_code": "400050",
        "shipping_country": "India",
    }
    response = buyer_client.post("/api/v1/marketplace/orders/checkout/", payload, format="json")
    assert response.status_code == status.HTTP_201_CREATED

    data = response.json()
    assert data["status"] == "success"
    session = data.get("payment_session")
    assert session is not None
    assert session["provider"] == "RAZORPAY"
    assert session["currency"] == "INR"
    assert "order_id" in session or "provider_order_id" in session

    order_id = data["order"]["id"]
    rzp_order_id = session.get("provider_order_id") or session.get("order_id")
    rzp_payment_id = "pay_test_inr_123456"
    valid_sig = generate_razorpay_signature(rzp_order_id, rzp_payment_id, getattr(settings, 'RAZORPAY_KEY_SECRET', 'rzp_test_placeholder_secret'))

    verify_resp = buyer_client.post(
        f"/api/v1/marketplace/orders/{order_id}/payment/verify/",
        {
            "razorpay_order_id": rzp_order_id,
            "razorpay_payment_id": rzp_payment_id,
            "razorpay_signature": valid_sig,
        },
        format="json",
    )
    assert verify_resp.status_code == status.HTTP_200_OK
    assert verify_resp.json()["status"] == "success"
    assert verify_resp.json()["payment_status"] == "PAID"


@pytest.mark.django_db
def test_stripe_return_url_normalizes_tab_orders_and_appends_order_id(buyer_client, uk_part_listing):
    """
    Ensure that passing tab=orders is normalized to tab=my_orders and
    order_id is appended to the return URL as a navigation hint.
    """
    payload = {
        "items": [{"listing_id": str(uk_part_listing.id), "quantity": 1}],
        "currency": "GBP",
        "payment_method": "ONLINE",
        "shipping_name": "Oliver Twist",
        "shipping_phone": "+44 7911 654321",
        "shipping_address_line1": "48 Doughty Street",
        "shipping_city": "London",
        "shipping_state": "London",
        "shipping_postal_code": "WC1N 2LX",
        "shipping_country": "United Kingdom",
        "return_url": "http://localhost:3000/platform?tab=orders&stripe_checkout=true",
        "cancel_url": "http://localhost:3000/platform?tab=orders&stripe_checkout=cancelled",
    }
    response = buyer_client.post("/api/v1/marketplace/orders/checkout/", payload, format="json")
    assert response.status_code == status.HTTP_201_CREATED

    data = response.json()
    assert data["status"] == "success"
    order_id = str(data["order"]["id"])

    session = data.get("payment_session")
    assert session is not None
    checkout_url = session.get("checkout_url", "")

    # Must have normalized tab=orders to tab=my_orders
    assert "tab=my_orders" in checkout_url
    assert "tab=orders&" not in checkout_url and not checkout_url.endswith("tab=orders")

    # Must contain order_id hint
    assert f"order_id={order_id}" in checkout_url
    assert "session_id=cs_test_" in checkout_url


@pytest.mark.django_db
def test_stripe_fallback_urls_use_frontend_url_and_my_orders(gbp_order):
    """
    Ensure that when return_url is omitted, Stripe provider falls back to
    FRONTEND_URL with tab=my_orders and includes order_id.
    """
    fake_stripe_session = {
        "id": "cs_test_mock_fallback_session_id",
        "url": "https://checkout.stripe.com/c/pay/cs_test_mock_fallback_session_id",
        "client_secret": "cs_test_mock_fallback_session_id_secret_12345",
        "payment_intent": "pi_mock_fallback_intent",
        "amount_total": 15000,
        "currency": "gbp",
    }
    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_session).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        provider = StripePaymentProvider(secret_key="sk_live_genuine_test_key_12345")
        result = provider.create_payment_session(gbp_order, return_url=None, cancel_url=None)

        assert mock_urlopen.called
        # Inspect the params passed to Stripe API
        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        posted_data = urllib.parse.parse_qs(req.data.decode('utf-8'))

        success_url = posted_data["success_url"][0]
        cancel_url = posted_data["cancel_url"][0]

        frontend_base = getattr(settings, 'FRONTEND_URL', 'http://localhost:3000').rstrip('/')
        assert success_url.startswith(frontend_base)
        assert "tab=my_orders" in success_url
        assert "tab=orders" not in success_url.replace("tab=my_orders", "")
        assert f"order_id={gbp_order.id}" in success_url
        assert "session_id={CHECKOUT_SESSION_ID}" in success_url

        assert cancel_url.startswith(frontend_base)
        assert "tab=my_orders" in cancel_url
        assert "tab=orders" not in cancel_url.replace("tab=my_orders", "")



# --------------------------------------------------------------------------
# 10. INTERNATIONAL STRIPE CHECKOUT & CURRENCY REGISTRY VALIDATION
# --------------------------------------------------------------------------

@pytest.mark.django_db
def test_stripe_checkout_session_creation_international_currencies(buyer_user, brake_cat):
    """
    Validates Stripe Checkout session creation for multiple international currencies:
    USD ($250.00), EUR (€180.50), AUD ($320.00), CAD ($400.00).
    """
    provider = StripePaymentProvider(test_mode=True)
    currencies_and_amounts = [
        ("USD", Decimal("250.00"), 25000),
        ("EUR", Decimal("180.50"), 18050),
        ("AUD", Decimal("320.00"), 32000),
        ("CAD", Decimal("400.00"), 40000),
        ("AED", Decimal("500.00"), 50000),
        ("SGD", Decimal("125.75"), 12575),
    ]

    for curr, total, expected_minor in currencies_and_amounts:
        country_map = {
            "USD": "United States",
            "EUR": "Germany",
            "AUD": "Australia",
            "CAD": "Canada",
            "AED": "United Arab Emirates",
            "SGD": "Singapore",
        }
        order = Order.objects.create(
            order_number=f"ORD-INTL-{curr}-{uuid.uuid4().hex[:6].upper()}",
            buyer=buyer_user,
            subtotal_taxable_amount=total,
            total_tax_amount=Decimal("0.00"),
            total_amount=total,
            currency=curr,
            status=OrderStatusChoices.PENDING_CONFIRMATION,
            payment_status=PaymentStatusChoices.PENDING,
            payment_method=PaymentMethodChoices.ONLINE,
            shipping_name="International Buyer",
            shipping_country=country_map[curr],
        )
        session = provider.create_payment_session(order)
        assert session is not None
        assert session["currency"] == curr
        assert session["amount_minor"] == expected_minor
        assert session["checkout_url"].startswith("http")
        assert "cs_test_" in session["checkout_url"]
        assert session["provider_order_id"].startswith("cs_test_")


@pytest.mark.django_db
def test_stripe_international_currency_live_payload_generation(buyer_user):
    """
    Verifies that when Stripe API is called, params pass correct lowercase currency,
    unit_amount in minor units, and client_reference_id.
    """
    order = Order.objects.create(
        order_number=f"ORD-EUR-{uuid.uuid4().hex[:6].upper()}",
        buyer=buyer_user,
        subtotal_taxable_amount=Decimal("200.00"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("200.00"),
        currency="EUR",
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        payment_status=PaymentStatusChoices.PENDING,
        payment_method=PaymentMethodChoices.ONLINE,
        shipping_name="Euro Buyer",
        shipping_country="France",
    )

    fake_stripe_session = {
        "id": "cs_test_mock_eur_session",
        "url": "https://checkout.stripe.com/c/pay/cs_test_mock_eur_session",
        "client_secret": "cs_test_mock_eur_session_secret_123",
        "payment_intent": "pi_mock_eur_intent",
        "amount_total": 20000,
        "currency": "eur",
    }
    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps(fake_stripe_session).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp) as mock_urlopen:
        provider = StripePaymentProvider(secret_key="sk_live_genuine_test_key_12345")
        result = provider.create_payment_session(order)

        assert mock_urlopen.called
        call_args = mock_urlopen.call_args
        req = call_args[0][0]
        posted_data = urllib.parse.parse_qs(req.data.decode('utf-8'))

        assert posted_data["line_items[0][price_data][currency]"][0] == "eur"
        assert posted_data["line_items[0][price_data][unit_amount]"][0] == "20000"
        assert posted_data["client_reference_id"][0] == str(order.id)
        assert result["provider_order_id"] == "cs_test_mock_eur_session"
        assert result["currency"] == "EUR"


@pytest.mark.django_db
def test_stripe_server_side_verification_international_currency(buyer_user):
    """
    Verifies server-side payment verification for international currencies (USD).
    """
    order = Order.objects.create(
        order_number=f"ORD-USD-{uuid.uuid4().hex[:6].upper()}",
        buyer=buyer_user,
        subtotal_taxable_amount=Decimal("99.50"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("99.50"),
        currency="USD",
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        payment_status=PaymentStatusChoices.PENDING,
        payment_method=PaymentMethodChoices.ONLINE,
        payment_reference="cs_test_usd_session_12345",
        shipping_name="US Customer",
        shipping_country="United States",
    )
    provider = StripePaymentProvider(test_mode=True)
    is_valid, resolved_ref, meta = provider.verify_payment(
        order,
        {"session_id": "cs_test_usd_session_12345", "currency": "USD", "amount": "99.50"}
    )
    assert is_valid is True
    assert resolved_ref == "pi_test_usd_session_12345"
    assert meta["verified"] is True


@pytest.mark.django_db
def test_stripe_verification_rejects_currency_mismatch(buyer_user):
    """
    Verifies that a USD order verified with payload declaring EUR is cleanly rejected.
    """
    order = Order.objects.create(
        order_number=f"ORD-USD-{uuid.uuid4().hex[:6].upper()}",
        buyer=buyer_user,
        subtotal_taxable_amount=Decimal("50.00"),
        total_tax_amount=Decimal("0.00"),
        total_amount=Decimal("50.00"),
        currency="USD",
        status=OrderStatusChoices.PENDING_CONFIRMATION,
        payment_status=PaymentStatusChoices.PENDING,
        payment_method=PaymentMethodChoices.ONLINE,
        payment_reference="cs_test_usd_session_555",
        shipping_name="US Customer",
        shipping_country="United States",
    )
    provider = StripePaymentProvider(test_mode=True)
    is_valid, msg, meta = provider.verify_payment(
        order,
        {"session_id": "cs_test_usd_session_555", "currency": "EUR", "amount": "50.00"}
    )
    assert is_valid is False
    assert "invalid currency" in msg.lower()


def test_centralized_currency_registry_mappings():
    """
    Tests sovereign country-to-currency and provider mappings in currency_registry.py.
    """
    from apps.marketplace.payments.currency_registry import (
        normalize_country,
        get_required_currency_for_country,
        get_payment_provider_for_country_and_currency,
        is_country_supported,
        get_currency_symbol,
    )

    # India -> INR -> Razorpay
    code, name = normalize_country("India")
    assert code == "IN" and name == "India"
    assert get_required_currency_for_country("India") == "INR"
    prov, err = get_payment_provider_for_country_and_currency("India", "INR")
    assert prov == "RAZORPAY" and err is None

    # UK -> GBP -> Stripe
    code, name = normalize_country("United Kingdom")
    assert code == "GB" and name == "United Kingdom"
    assert get_required_currency_for_country("UK") == "GBP"
    prov, err = get_payment_provider_for_country_and_currency("United Kingdom", "GBP")
    assert prov == "STRIPE" and err is None

    # USA -> USD -> Stripe
    assert get_required_currency_for_country("United States") == "USD"
    prov, err = get_payment_provider_for_country_and_currency("USA", "USD")
    assert prov == "STRIPE" and err is None

    # Germany -> EUR -> Stripe
    assert get_required_currency_for_country("Germany") == "EUR"
    prov, err = get_payment_provider_for_country_and_currency("DE", "EUR")
    assert prov == "STRIPE" and err is None

    # Australia -> AUD -> Stripe
    assert get_required_currency_for_country("Australia") == "AUD"
    prov, err = get_payment_provider_for_country_and_currency("AU", "AUD")
    assert prov == "STRIPE" and err is None

    # Canada -> CAD -> Stripe
    assert get_required_currency_for_country("Canada") == "CAD"
    prov, err = get_payment_provider_for_country_and_currency("CA", "CAD")
    assert prov == "STRIPE" and err is None

    # Currency mismatch rejection
    prov, err = get_payment_provider_for_country_and_currency("India", "GBP")
    assert prov is None and "GBP currency cannot be used" in err

    # Symbols
    assert get_currency_symbol("GBP") == "£"
    assert get_currency_symbol("INR") == "₹"
    assert get_currency_symbol("USD") == "$"
    assert get_currency_symbol("EUR") == "€"


@pytest.mark.django_db
def test_workshop_settlement_service_resolves_stripe_for_international():
    """
    Verifies that WorkOrderSettlementService.get_provider routes international
    quotations/workshops (GBP, USD, EUR) to StripePaymentProvider.
    """
    from apps.workshops.settlement_service import WorkOrderSettlementService
    from apps.marketplace.payments.stripe_provider import StripePaymentProvider
    from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider

    mock_wo_usd = MagicMock()
    mock_wo_usd.quotation.currency = "USD"
    mock_wo_usd.workshop.currency = "USD"
    mock_wo_usd.workshop.country = "US"

    provider = WorkOrderSettlementService.get_provider(mock_wo_usd)
    assert isinstance(provider, StripePaymentProvider)
    assert provider.supports_currency("USD")

    mock_wo_inr = MagicMock()
    mock_wo_inr.quotation.currency = "INR"
    mock_wo_inr.workshop.currency = "INR"
    mock_wo_inr.workshop.country = "IN"

    provider_inr = WorkOrderSettlementService.get_provider(mock_wo_inr)
    assert isinstance(provider_inr, RazorpayPaymentProvider)

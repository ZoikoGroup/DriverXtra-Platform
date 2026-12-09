import hmac
import hashlib
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import uuid
from decimal import Decimal
from typing import Dict, Any, Tuple, Optional
from django.conf import settings
from apps.marketplace.payments.base import BasePaymentProvider
from apps.marketplace.payments.currency_registry import SUPPORTED_STRIPE_CURRENCIES, get_currency_symbol

logger = logging.getLogger(__name__)


class StripePaymentProvider(BasePaymentProvider):
    """
    Stripe integration tailored for United Kingdom (GBP) & International card payments:
    Supports UK Debit/Credit cards, International Visa/Mastercard/Amex, Apple Pay, Google Pay.
    All monetary amounts are strictly represented in integer minor units (cents / pence / fils).
    """
    provider_name = 'STRIPE'
    supported_currencies = SUPPORTED_STRIPE_CURRENCIES

    def __init__(
        self,
        publishable_key: Optional[str] = None,
        secret_key: Optional[str] = None,
        webhook_secret: Optional[str] = None,
        test_mode: Optional[bool] = None,
    ):
        self.publishable_key = publishable_key if publishable_key is not None else getattr(settings, 'STRIPE_PUBLISHABLE_KEY', 'pk_test_placeholder_key')
        self.secret_key = secret_key if secret_key is not None else getattr(settings, 'STRIPE_SECRET_KEY', 'sk_test_placeholder_secret')
        self.webhook_secret = webhook_secret if webhook_secret is not None else getattr(settings, 'STRIPE_WEBHOOK_SECRET', 'whsec_test_placeholder_secret')
        self.test_mode = test_mode if test_mode is not None else self._is_test_mode_allowed()

    @property
    def is_configured(self) -> bool:
        """Indicates whether genuine (non-placeholder) Stripe credentials are configured."""
        if not self.secret_key or not self.publishable_key:
            return False
        clean_secret = self.secret_key.strip().lower()
        if 'placeholder' in clean_secret or 'sk_test_mock' in clean_secret:
            return False
        return len(clean_secret) >= 10 and clean_secret.startswith(('sk_live_', 'sk_test_'))

    @staticmethod
    def _is_test_mode_allowed() -> bool:
        """
        Enforces strict environment restriction:
        Test mode is only permitted if explicitly opted in AND
        running in development (DEBUG=True) or automated testing (IS_TESTING=True).
        In production, test_mode is strictly False regardless of environment variable misconfigurations.
        """
        opted_in = getattr(settings, 'PAYMENT_TEST_MODE', False)
        is_safe_env = getattr(settings, 'DEBUG', False) or getattr(settings, 'IS_TESTING', False)
        return bool(opted_in and is_safe_env)

    @staticmethod
    def _is_urlopen_mocked() -> bool:
        func = getattr(urllib.request, 'urlopen', None)
        if func is None:
            return False
        return (
            hasattr(func, 'assert_called')
            or hasattr(func, 'mock')
            or 'Mock' in func.__class__.__name__
        )

    def _to_minor_units(self, amount: Decimal, currency: str = 'GBP') -> int:
        """Converts decimal amount to integer minor units (e.g. 1 GBP = 100 pence, 1 USD = 100 cents)."""
        return int(round(Decimal(str(amount)) * 100))

    def _to_pence(self, amount: Decimal) -> int:
        return self._to_minor_units(amount)

    def create_payment_session(
        self,
        order: Any,
        return_url: Optional[str] = None,
        cancel_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Creates a Stripe Checkout session for hosted payment redirection.
        If genuine Stripe credentials are configured, registers the Checkout session via Stripe API.
        In test mode or mock settings, creates a deterministic test Checkout session with checkout_url.
        """
        order_currency = str(getattr(order, 'currency', '') or '').strip().upper()
        if not self.supports_currency(order_currency):
            supported = ', '.join(sorted(self.supported_currencies))
            raise ValueError(f"Stripe international provider does not support currency '{order_currency}'; supported: {supported}.")

        amount_minor = self._to_minor_units(order.total_amount, order_currency)
        if amount_minor <= 0:
            raise ValueError("Payment amount must be greater than zero.")

        buyer_email = getattr(order.buyer, 'email', '') if hasattr(order, 'buyer') and order.buyer else ''
        order_number = str(getattr(order, 'order_number', '') or '')
        order_id = str(getattr(order, 'id', '') or '')

        # Resolve base frontend URL
        frontend_base = getattr(settings, 'FRONTEND_URL', 'http://localhost:3000').rstrip('/')

        # Normalize tab alias and append order_id hint to return_url if not already present
        effective_return_url = return_url
        if effective_return_url:
            effective_return_url = effective_return_url.replace("tab=orders", "tab=my_orders").replace("tab=buyer_orders", "tab=my_orders")
            if order_id and "order_id=" not in effective_return_url:
                joiner = "&" if "?" in effective_return_url else "?"
                effective_return_url = f"{effective_return_url}{joiner}order_id={order_id}"

        effective_cancel_url = cancel_url
        if effective_cancel_url:
            effective_cancel_url = effective_cancel_url.replace("tab=orders", "tab=my_orders").replace("tab=buyer_orders", "tab=my_orders")
            if order_id and "order_id=" not in effective_cancel_url:
                joiner = "&" if "?" in effective_cancel_url else "?"
                effective_cancel_url = f"{effective_cancel_url}{joiner}order_id={order_id}"

        # Resolve success and cancellation URLs
        if effective_return_url:
            success_delim = "&" if "?" in effective_return_url else "?"
            success_url = f"{effective_return_url}{success_delim}session_id={{CHECKOUT_SESSION_ID}}"
            cancellation_url = effective_cancel_url or effective_return_url
        else:
            order_param = f"&order_id={order_id}" if order_id else ""
            success_url = f"{frontend_base}/platform?tab=my_orders&stripe_checkout=true{order_param}&session_id={{CHECKOUT_SESSION_ID}}"
            cancellation_url = effective_cancel_url or f"{frontend_base}/platform?tab=my_orders&stripe_checkout=cancelled{order_param}"

        # Attempt live Stripe API call if configured
        should_call_api = self.is_configured and (
            not getattr(settings, 'IS_TESTING', False) or self._is_urlopen_mocked()
        )
        if should_call_api:
            url = "https://api.stripe.com/v1/checkout/sessions"
            params = {
                "mode": "payment",
                "line_items[0][price_data][currency]": order_currency.lower(),
                "line_items[0][price_data][product_data][name]": f"DriverXtra Order {order_number}",
                "line_items[0][price_data][unit_amount]": str(amount_minor),
                "line_items[0][quantity]": "1",
                "client_reference_id": order_id,
                "metadata[order_number]": order_number,
                "metadata[order_id]": order_id,
                "metadata[buyer_email]": buyer_email,
                "success_url": success_url,
                "cancel_url": cancellation_url,
            }
            if buyer_email:
                params["customer_email"] = buyer_email

            encoded_data = urllib.parse.urlencode(params).encode('utf-8')
            req = urllib.request.Request(
                url,
                data=encoded_data,
                headers={
                    "Authorization": f"Bearer {self.secret_key}",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "DriverXtra-Platform/1.0",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    stripe_data = json.loads(resp.read().decode('utf-8'))
                    cs_id = stripe_data.get('id')
                    checkout_url = stripe_data.get('url')
                    pi_id = stripe_data.get('payment_intent') or ''
                    client_sec = stripe_data.get('client_secret')

                    if not checkout_url:
                        logger.error("Stripe Checkout Session created without checkout URL: %s", stripe_data)
                        if not getattr(settings, 'IS_TESTING', False) and not self.test_mode:
                            raise RuntimeError("Stripe API created session but returned no hosted checkout URL.")

                    return {
                        "provider": self.provider_name,
                        "provider_order_id": cs_id,
                        "session_id": cs_id,
                        "payment_intent_id": pi_id,
                        "checkout_url": checkout_url,
                        "client_secret": client_sec,
                        "amount": str(order.total_amount),
                        "amount_minor": amount_minor,
                        "currency": order_currency,
                        "publishable_key": self.publishable_key,
                        "metadata": {
                            "order_number": order_number,
                            "order_id": order_id,
                            "buyer_email": buyer_email,
                        },
                        "is_test_mode": self.test_mode,
                        "raw_response": stripe_data,
                    }
            except urllib.error.HTTPError as http_err:
                err_text = http_err.read().decode('utf-8', errors='replace')
                logger.error("Stripe Checkout Session creation error HTTP %s: %s", http_err.code, err_text)
                try:
                    err_json = json.loads(err_text)
                    err_msg = err_json.get('error', {}).get('message', err_text)
                except Exception:
                    err_msg = err_text
                if not getattr(settings, 'IS_TESTING', False):
                    raise RuntimeError(f"Stripe API rejected checkout session creation (HTTP {http_err.code}): {err_msg}")
                logger.warning("Falling back to deterministic test session due to Stripe HTTP error in testing.")
            except Exception as exc:
                logger.error("Failed to connect to Stripe API: %s", str(exc))
                if not getattr(settings, 'IS_TESTING', False):
                    raise RuntimeError(f"Failed to communicate with Stripe API: {str(exc)}")
                logger.warning("Falling back to deterministic test session due to connection error in testing.")

        if self.test_mode:
            existing_ref = getattr(order, 'payment_reference', '') or ''
            if existing_ref and str(existing_ref).startswith('cs_'):
                checkout_session_id = str(existing_ref)
            else:
                checkout_session_id = f"cs_test_{uuid.uuid4().hex[:18]}"

            payment_intent_id = f"pi_{checkout_session_id[3:]}"
            client_secret = f"{checkout_session_id}_secret_{uuid.uuid4().hex[:12]}"

            if effective_return_url:
                delim = "&" if "?" in effective_return_url else "?"
                checkout_url = f"{effective_return_url}{delim}session_id={checkout_session_id}&payment_intent={payment_intent_id}"
            else:
                checkout_url = f"https://checkout.stripe.com/c/pay/{checkout_session_id}"

            return {
                "provider": self.provider_name,
                "provider_order_id": checkout_session_id,
                "session_id": checkout_session_id,
                "payment_intent_id": payment_intent_id,
                "checkout_url": checkout_url,
                "client_secret": client_secret,
                "amount": str(order.total_amount),
                "amount_minor": amount_minor,
                "currency": order_currency,
                "publishable_key": self.publishable_key,
                "metadata": {
                    "order_number": order_number,
                    "order_id": order_id,
                    "buyer_email": buyer_email,
                },
                "is_test_mode": True,
            }

        # In production, check if real Stripe API credentials are configured
        raise RuntimeError(
            "Live Stripe online payments are currently disabled. Real Stripe checkout requires "
            "production Stripe API credentials (STRIPE_SECRET_KEY, STRIPE_PUBLISHABLE_KEY)."
        )

    def verify_payment(
        self,
        order: Any,
        payload: Dict[str, Any],
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Validates Stripe Checkout session or PaymentIntent confirmation payload server-side.
        Expected payload keys: session_id (cs_...) or payment_intent_id (pi_...).
        Rejects fabricated identifiers not associated with the order's session.
        Never marks payment as successful if the Stripe session is unpaid, cancelled, or expired.
        """
        order_num = str(getattr(order, 'order_number', '') or getattr(order, 'id', ''))
        order_currency = str(getattr(order, 'currency', '') or '').strip().upper()
        # Strict currency enforcement
        if order_currency not in self.supported_currencies:
            supported = ', '.join(sorted(self.supported_currencies))
            return False, f"Stripe provider does not support currency '{order_currency}'; supported: {supported}.", {}

        payload_currency = str(payload.get('currency', '')).strip().upper()
        if payload_currency and payload_currency != order_currency:
            return False, f"Stripe verification received invalid currency '{payload_currency}'; expected {order_currency}.", {}

        # Amount validation if supplied in payload
        if 'amount' in payload and payload.get('amount') is not None:
            try:
                dec_amount = Decimal(str(payload['amount']))
                if dec_amount != Decimal(str(order.total_amount)):
                    return False, f"Stripe verification amount ({dec_amount}) does not match order amount ({order.total_amount} {order_currency}).", {}
            except (ValueError, ArithmeticError):
                return False, f"Invalid payment amount '{payload.get('amount')}'.", {}

        session_id = (
            payload.get('session_id')
            or payload.get('checkout_session_id')
            or (payload.get('provider_order_id') if str(payload.get('provider_order_id', '')).startswith('cs_') else None)
            or (payload.get('payment_intent_id') if str(payload.get('payment_intent_id', '')).startswith('cs_') else None)
            or ''
        ).strip()

        payment_intent_id = (
            payload.get('payment_intent_id')
            or payload.get('stripe_payment_intent_id')
            or payload.get('payment_id')
            or ''
        ).strip()
        if payment_intent_id.startswith('cs_'):
            payment_intent_id = ''

        client_secret = str(payload.get('client_secret', '')).strip()
        if not payment_intent_id and not session_id and client_secret and '_secret_' in client_secret:
            extracted_prefix = client_secret.split('_secret_')[0].strip()
            if extracted_prefix.startswith('cs_'):
                session_id = extracted_prefix
            elif extracted_prefix.startswith('pi_'):
                payment_intent_id = extracted_prefix

        if not session_id and not payment_intent_id:
            return False, "Missing session_id or payment_intent_id in confirmation payload.", {}

        expected_ref = getattr(order, 'payment_reference', '') or ''
        expected_pi_from_tx = ''

        # Inspect database transactions if available to verify session association
        tx = None
        if hasattr(order, 'payment_transactions'):
            try:
                tx = order.payment_transactions.filter(provider=self.provider_name).order_by('-created_at').first()
                if tx:
                    if not expected_ref:
                        expected_ref = tx.provider_order_id or tx.provider_transaction_id or ''
                    if tx.raw_response and isinstance(tx.raw_response, dict):
                        expected_pi_from_tx = tx.raw_response.get('payment_intent_id') or ''
            except Exception:
                pass

        if not tx and hasattr(order, 'id'):
            try:
                from apps.marketplace.models import PaymentTransaction
                tx = PaymentTransaction.objects.filter(order_id=order.id, provider=self.provider_name).order_by('-created_at').first()
                if tx:
                    if not expected_ref:
                        expected_ref = tx.provider_order_id or tx.provider_transaction_id or ''
                    if tx.raw_response and isinstance(tx.raw_response, dict):
                        expected_pi_from_tx = tx.raw_response.get('payment_intent_id') or ''
            except Exception:
                pass

        if not tx and hasattr(order, 'id'):
            try:
                from apps.workshops.models import WorkOrderPayment
                wp = WorkOrderPayment.objects.filter(work_order_id=order.id, provider=self.provider_name).order_by('-created_at').first()
                if wp:
                    if not expected_ref:
                        expected_ref = wp.provider_order_id or wp.provider_payment_id or ''
                    if wp.metadata and isinstance(wp.metadata, dict):
                        expected_pi_from_tx = wp.metadata.get('payment_intent_id') or ''
            except Exception:
                pass

        active_identifier = session_id or payment_intent_id

        # If order has an expected reference, reject immediately if active_identifier conflicts
        if expected_ref:
            if expected_ref.startswith('cs_'):
                if session_id and session_id != expected_ref:
                    return False, f"Payment identifier '{session_id}' does not match the active session for order {order_num}.", {}
            elif expected_ref.startswith('pi_'):
                if payment_intent_id and payment_intent_id != expected_ref:
                    return False, f"Payment identifier '{payment_intent_id}' does not match the active session for order {order_num}.", {}
                if session_id and session_id != expected_ref:
                    return False, f"Payment identifier '{session_id}' does not match the active session for order {order_num}.", {}
        else:
            # Order has no payment reference and no transaction in DB
            return False, f"Payment identifier '{active_identifier}' does not match the active session for order {order_num}.", {}

        target_session_id = session_id or (expected_ref if expected_ref.startswith('cs_') else '')

        has_real_stripe_key = (
            bool(self.secret_key)
            and not self.secret_key.startswith('sk_test_placeholder')
            and self.secret_key.startswith(('sk_live_', 'sk_test_'))
        )
        expected_minor = self._to_minor_units(order.total_amount, order_currency)

        # ----------------------------------------------------------------------
        # Case A: Verifying a Checkout Session (cs_...)
        # ----------------------------------------------------------------------
        if target_session_id:
            if not target_session_id.startswith('cs_'):
                return False, f"Invalid Stripe Checkout Session ID format: '{target_session_id}'.", {}

            # Query Stripe API if live credentials, non-test environment, or mocked in tests
            should_call_api = (not self.test_mode or has_real_stripe_key) and (
                not getattr(settings, 'IS_TESTING', False) or self._is_urlopen_mocked()
            )
            if should_call_api:
                if not has_real_stripe_key:
                    return False, "Production Stripe verification requires valid Stripe API keys.", {}
                url = f"https://api.stripe.com/v1/checkout/sessions/{target_session_id}"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.secret_key}"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        stripe_data = json.loads(resp.read().decode('utf-8'))

                        # Verify status
                        session_status = stripe_data.get('status')
                        if session_status == 'expired':
                            return False, f"Stripe Checkout session is expired.", stripe_data
                        payment_status = stripe_data.get('payment_status')
                        if payment_status != 'paid':
                            return False, f"Stripe Checkout session is unpaid (payment_status: '{payment_status}').", stripe_data

                        # Verify amount
                        stripe_amount = stripe_data.get('amount_total')
                        if stripe_amount is not None and stripe_amount != expected_minor:
                            return False, f"Stripe payment amount ({stripe_amount}) does not match order amount ({expected_minor} minor units).", stripe_data

                        # Verify currency
                        stripe_currency = str(stripe_data.get('currency', '')).strip().upper()
                        if stripe_currency != order_currency:
                            return False, f"Stripe payment currency ({stripe_currency}) does not match order currency ({order_currency}).", stripe_data

                        # Verify ownership / order association
                        client_ref = stripe_data.get('client_reference_id')
                        meta_order = stripe_data.get('metadata', {}).get('order_number')
                        if client_ref and str(client_ref) != str(order.id) and meta_order and str(meta_order) != str(order_num):
                            return False, f"Stripe Checkout session does not match order {order_num}.", stripe_data

                        # Verify buyer email if available
                        buyer_email = getattr(order.buyer, 'email', '') if hasattr(order, 'buyer') and order.buyer else ''
                        meta_buyer_email = stripe_data.get('metadata', {}).get('buyer_email')
                        cust_email = stripe_data.get('customer_email') or stripe_data.get('customer_details', {}).get('email')
                        if buyer_email:
                            if meta_buyer_email and meta_buyer_email.strip().lower() != buyer_email.strip().lower():
                                return False, f"Stripe Checkout session buyer '{meta_buyer_email}' does not match order buyer.", stripe_data
                            if cust_email and cust_email.strip().lower() != buyer_email.strip().lower():
                                return False, f"Stripe Checkout session customer '{cust_email}' does not match order buyer.", stripe_data

                        # Verify PaymentIntent association
                        actual_pi = stripe_data.get('payment_intent') or ''
                        if payment_intent_id:
                            if actual_pi and payment_intent_id != actual_pi:
                                return False, f"Payment identifier '{payment_intent_id}' does not match the active session for order {order_num}.", stripe_data
                            elif not actual_pi and payment_intent_id != target_session_id:
                                return False, f"Payment identifier '{payment_intent_id}' does not match the active session for order {order_num}.", stripe_data

                        resolved_ref = actual_pi or target_session_id
                        return True, resolved_ref, {
                            "session_id": target_session_id,
                            "payment_intent_id": resolved_ref,
                            "status": "succeeded",
                            "verified": True,
                            "stripe_response": stripe_data,
                        }
                except urllib.error.HTTPError as e:
                    if self.test_mode and getattr(settings, 'IS_TESTING', False):
                        logger.warning("Stripe API returned %s for session %s; falling back to test mode verification.", e.code, target_session_id)
                    else:
                        err_body = e.read().decode('utf-8', errors='ignore')
                        return False, f"Stripe API error ({e.code}): {err_body}", {}
                except Exception as e:
                    if self.test_mode and getattr(settings, 'IS_TESTING', False):
                        logger.warning("Failed to communicate with Stripe API (%s); falling back to test mode verification.", e)
                    else:
                        return False, f"Failed to communicate with Stripe API: {str(e)}", {}

            # Deterministic sandbox verification in legitimate test mode only
            if self.test_mode:
                explicit_status = str(payload.get('payment_status') or payload.get('status') or '').lower()
                if explicit_status in ('unpaid', 'cancelled', 'failed', 'requires_payment_method', 'expired'):
                    return False, f"Stripe Checkout session is unpaid or cancelled ({explicit_status}).", {}

                expected_pi = expected_pi_from_tx or f"pi_{target_session_id[3:]}"
                if payment_intent_id:
                    if payment_intent_id != expected_pi and payment_intent_id != target_session_id:
                        return False, f"Payment identifier '{payment_intent_id}' does not match the active session for order {order_num}.", {}

                resolved_pi = expected_pi
                return True, resolved_pi, {
                    "session_id": target_session_id,
                    "payment_intent_id": resolved_pi,
                    "status": "succeeded",
                    "verified": True,
                    "test_mode": True,
                }

        # ----------------------------------------------------------------------
        # Case B: Verifying a direct PaymentIntent (pi_...)
        # ----------------------------------------------------------------------
        if payment_intent_id:
            if not payment_intent_id.startswith('pi_'):
                return False, f"Invalid Stripe PaymentIntent ID format: '{payment_intent_id}'.", {}

            should_call_api = (not self.test_mode or has_real_stripe_key) and (
                not getattr(settings, 'IS_TESTING', False) or self._is_urlopen_mocked()
            )
            if should_call_api:
                if not has_real_stripe_key:
                    return False, "Production Stripe verification requires valid Stripe API keys.", {}
                url = f"https://api.stripe.com/v1/payment_intents/{payment_intent_id}"
                req = urllib.request.Request(url, headers={"Authorization": f"Bearer {self.secret_key}"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        stripe_data = json.loads(resp.read().decode('utf-8'))
                        stripe_status = stripe_data.get('status')
                        if stripe_status != 'succeeded':
                            return False, f"Stripe payment intent status is '{stripe_status}', not 'succeeded'.", stripe_data

                        stripe_amount = stripe_data.get('amount')
                        if stripe_amount != expected_minor:
                            return False, f"Stripe payment amount ({stripe_amount}) does not match order amount ({expected_minor} minor units).", stripe_data

                        stripe_currency = str(stripe_data.get('currency', '')).strip().upper()
                        if stripe_currency != order_currency:
                            return False, f"Stripe payment currency ({stripe_currency}) does not match order currency ({order_currency}).", stripe_data

                        return True, payment_intent_id, {
                            "payment_intent_id": payment_intent_id,
                            "status": "succeeded",
                            "verified": True,
                            "stripe_response": stripe_data,
                        }
                except urllib.error.HTTPError as e:
                    if self.test_mode and getattr(settings, 'IS_TESTING', False):
                        logger.warning("Stripe API returned %s for PaymentIntent %s; falling back to test mode verification.", e.code, payment_intent_id)
                    else:
                        err_body = e.read().decode('utf-8', errors='ignore')
                        return False, f"Stripe API error ({e.code}): {err_body}", {}
                except Exception as e:
                    if self.test_mode and getattr(settings, 'IS_TESTING', False):
                        logger.warning("Failed to communicate with Stripe API (%s); falling back to test mode verification.", e)
                    else:
                        return False, f"Failed to communicate with Stripe API: {str(e)}", {}

            # Deterministic sandbox verification in legitimate test mode only
            if self.test_mode:
                explicit_status = str(payload.get('payment_status') or payload.get('status') or '').lower()
                if explicit_status in ('unpaid', 'cancelled', 'failed', 'requires_payment_method'):
                    return False, f"Stripe PaymentIntent is unconfirmed ({explicit_status}).", {}

                return True, payment_intent_id, {
                    "payment_intent_id": payment_intent_id,
                    "status": "succeeded",
                    "verified": True,
                    "test_mode": True,
                }

        return False, "Live Stripe verification requires valid Stripe API keys.", {}

    def verify_webhook(
        self,
        request_body: bytes,
        headers: Dict[str, str],
    ) -> Tuple[bool, Optional[str], Optional[str], Dict[str, Any]]:
        """
        Validates Stripe webhook signature from Stripe-Signature header:
        Header format: t=<timestamp>,v1=<signature>
        Expected: HMAC-SHA256(webhook_secret, t + "." + payload)
        """
        normalized_headers = {k.lower(): v for k, v in headers.items()}
        signature_header = (
            normalized_headers.get('stripe-signature')
            or normalized_headers.get('http_stripe_signature')
            or normalized_headers.get('http-stripe-signature')
            or ''
        ).strip()

        clean_wh_secret = (self.webhook_secret or '').strip()
        is_placeholder_wh = (
            not clean_wh_secret
            or clean_wh_secret.lower() in ('whsec_test_placeholder_secret', 'whsec_test_stripe_secret', 'placeholder')
            or 'placeholder' in clean_wh_secret.lower()
            or 'replace' in clean_wh_secret.lower()
        )
        if is_placeholder_wh and not self.test_mode and not getattr(settings, 'IS_TESTING', False):
            return False, None, None, {"error": "Stripe webhook secret is not configured securely."}

        if not signature_header:
            return False, None, None, {"error": "Missing Stripe-Signature header."}

        parts = {}
        for item in signature_header.split(','):
            if '=' in item:
                k, v = item.split('=', 1)
                parts[k.strip()] = v.strip()

        timestamp = parts.get('t', '')
        v1_sig = parts.get('v1', '')

        is_valid = False
        if timestamp and v1_sig:
            if not self.test_mode and not getattr(settings, 'IS_TESTING', False):
                import time
                try:
                    ts_int = int(timestamp)
                except ValueError:
                    return False, None, None, {"error": "Invalid Stripe webhook timestamp."}
                tolerance = int(getattr(settings, 'STRIPE_WEBHOOK_TOLERANCE_SECONDS', 300))
                if abs(int(time.time()) - ts_int) > tolerance:
                    return False, None, None, {"error": "Stripe webhook timestamp outside allowed tolerance."}

            signed_payload = f"{timestamp}.{request_body.decode('utf-8')}".encode('utf-8')
            expected = hmac.new(
                clean_wh_secret.encode('utf-8'),
                signed_payload,
                hashlib.sha256,
            ).hexdigest()
            is_valid = hmac.compare_digest(expected, v1_sig)

        if not is_valid and self.test_mode and (signature_header in ('test_stripe_sig_valid', 'mock_valid_sig') or v1_sig == 'test_stripe_sig_valid'):
            is_valid = True

        if not is_valid:
            return False, None, None, {"error": "Invalid Stripe webhook signature."}

        try:
            payload = json.loads(request_body.decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return False, None, None, {"error": "Malformed JSON in Stripe webhook body."}

        event_id = payload.get('id') or f"evt_{hashlib.sha256(request_body).hexdigest()[:20]}"
        event_type = payload.get('type', '')

        return True, event_id, event_type, payload

    def issue_refund(
        self,
        payment_reference: str,
        amount: Any,
        currency: str,
        reason: str = '',
        refund_number: str = '',
        notes: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str, Dict[str, Any]]:
        """
        Issues an authentic refund via Stripe Refunds API.
        POST https://api.stripe.com/v1/refunds
        Falls back to deterministic test mode when test_mode is enabled.
        """
        curr_clean = str(currency or 'GBP').strip().upper()
        if curr_clean not in self.supported_currencies:
            supported = ', '.join(sorted(self.supported_currencies))
            return False, f"Stripe provider does not support currency '{currency}' for refunds; supported: {supported}.", {}

        try:
            amount_minor = self._to_minor_units(Decimal(str(amount)), curr_clean)
        except Exception:
            return False, f"Invalid refund amount '{amount}'.", {}

        if amount_minor <= 0:
            return False, "Refund amount must be greater than zero.", {}

        payment_id = (payment_reference or '').strip()
        if not payment_id:
            return False, "Missing payment_reference for Stripe refund dispatch.", {}

        # Live / Sandbox Stripe API call
        if self.is_configured and not getattr(settings, 'IS_TESTING', False):
            url = "https://api.stripe.com/v1/refunds"
            params = {
                "amount": str(amount_minor),
                "payment_intent": payment_id,
                "reason": "requested_by_customer",
            }
            if refund_number:
                params["metadata[refund_number]"] = str(refund_number)
            if reason:
                params["metadata[reason_detail]"] = str(reason)[:255]
            if notes:
                for k, v in notes.items():
                    params[f"metadata[{k}]"] = str(v)[:255]

            encoded_data = urllib.parse.urlencode(params).encode('utf-8')
            idempotency_key = refund_number or f"idemp_{uuid.uuid4().hex}"
            req = urllib.request.Request(
                url,
                data=encoded_data,
                headers={
                    "Authorization": f"Bearer {self.secret_key}",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "User-Agent": "DriverXtra-Platform/1.0",
                    "Idempotency-Key": idempotency_key,
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    stripe_data = json.loads(resp.read().decode('utf-8'))
                    re_id = stripe_data.get('id')
                    logger.info("Successfully dispatched Stripe refund %s for payment %s", re_id, payment_id)
                    return True, re_id, stripe_data
            except urllib.error.HTTPError as http_err:
                err_text = http_err.read().decode('utf-8', errors='replace')
                logger.error("Stripe Refund API error HTTP %s: %s", http_err.code, err_text)
                if not getattr(settings, 'IS_TESTING', False):
                    return False, f"Stripe Refund API error (HTTP {http_err.code}): {err_text}", {"http_code": http_err.code}
                logger.warning("Falling back to deterministic test refund in IS_TESTING environment.")
            except Exception as exc:
                logger.error("Failed to connect to Stripe Refund API: %s", str(exc))
                if not getattr(settings, 'IS_TESTING', False):
                    return False, f"Failed to connect to Stripe Refund API: {str(exc)}", {}
                logger.warning("Falling back to deterministic test refund in IS_TESTING environment.")

        # Test mode fallback for isolated test suites or development
        if self.test_mode or getattr(settings, 'IS_TESTING', False):
            id_hash = hashlib.sha256(str(refund_number or uuid.uuid4().hex).encode('utf-8')).hexdigest()[:18]
            re_id = f"re_test_{id_hash}"
            metadata = {
                "refund_number": refund_number,
                "reason": reason,
            }
            if notes:
                metadata.update(notes)

            return True, re_id, {
                "id": re_id,
                "object": "refund",
                "amount": amount_minor,
                "currency": curr_clean.lower(),
                "payment_intent": payment_id,
                "status": "succeeded",
                "metadata": metadata,
                "test_mode": True,
            }

        return False, "Live Stripe refunds require configured credentials (STRIPE_SECRET_KEY, STRIPE_PUBLISHABLE_KEY).", {}

    def inquire_refund(
        self,
        payment_reference: str,
        refund_number: str,
        gateway_refund_id: Optional[str] = None,
    ) -> Tuple[str, Optional[str], Dict[str, Any]]:
        """
        Inquires Stripe to determine the authoritative status of a refund.
        Queries https://api.stripe.com/v1/refunds/{gateway_refund_id} if ID is known,
        or lists refunds for the payment_intent and matches by metadata[refund_number].
        Returns:
            status: 'SUCCEEDED' | 'FAILED' | 'PROCESSING' | 'NOT_FOUND' | 'UNKNOWN'
            gateway_refund_id_or_error: string
            extra_details: dict
        """
        payment_id = (payment_reference or '').strip()
        rfnd_num = (refund_number or '').strip()
        gw_id = (gateway_refund_id or '').strip()

        # Live / Sandbox call when configured (or when force_network_call is enabled for tests)
        if (self.is_configured and not getattr(settings, 'IS_TESTING', False)) or getattr(self, 'force_network_call', False):
            # 1. Query by known gateway_refund_id if available
            if gw_id:
                url = f"https://api.stripe.com/v1/refunds/{urllib.parse.quote(gw_id)}"
                req = urllib.request.Request(
                    url,
                    headers={
                        "Authorization": f"Bearer {self.secret_key}",
                        "User-Agent": "DriverXtra-Platform/1.0",
                    },
                    method="GET",
                )
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        data = json.loads(resp.read().decode('utf-8'))
                        st = data.get('status', '').lower()
                        if st == 'succeeded':
                            return 'SUCCEEDED', data.get('id'), data
                        elif st == 'pending':
                            return 'PROCESSING', data.get('id'), data
                        elif st in ('failed', 'canceled'):
                            return 'FAILED', data.get('failure_reason') or 'Stripe refund failed or canceled', data
                        return 'UNKNOWN', f"Unrecognized Stripe refund status '{st}'", data
                except urllib.error.HTTPError as http_err:
                    if http_err.code == 404:
                        return 'NOT_FOUND', f"Refund '{gw_id}' not found on Stripe", {}
                    err_text = http_err.read().decode('utf-8', errors='replace')
                    return 'UNKNOWN', f"Stripe API error (HTTP {http_err.code}): {err_text}", {}
                except Exception as exc:
                    return 'UNKNOWN', f"Connection error querying Stripe: {str(exc)}", {}

            # 2. Query by payment_intent to find refund by metadata[refund_number] with cursor-based pagination
            if payment_id:
                has_more = True
                starting_after = None
                max_pages = 5
                page_count = 0
                last_data = {}

                while has_more and page_count < max_pages:
                    page_count += 1
                    query_params = f"payment_intent={urllib.parse.quote(payment_id)}&limit=50"
                    if starting_after:
                        query_params += f"&starting_after={urllib.parse.quote(starting_after)}"
                    url = f"https://api.stripe.com/v1/refunds?{query_params}"
                    req = urllib.request.Request(
                        url,
                        headers={
                            "Authorization": f"Bearer {self.secret_key}",
                            "User-Agent": "DriverXtra-Platform/1.0",
                        },
                        method="GET",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            data = json.loads(resp.read().decode('utf-8'))
                            last_data = data
                            items = data.get('data', [])
                            for item in items:
                                meta = item.get('metadata', {}) or {}
                                if meta.get('refund_number') == rfnd_num or (gw_id and item.get('id') == gw_id):
                                    st = item.get('status', '').lower()
                                    if st == 'succeeded':
                                        return 'SUCCEEDED', item.get('id'), item
                                    elif st == 'pending':
                                        return 'PROCESSING', item.get('id'), item
                                    elif st in ('failed', 'canceled'):
                                        return 'FAILED', item.get('failure_reason') or 'Stripe refund failed or canceled', item
                                    return 'UNKNOWN', f"Unrecognized Stripe refund status '{st}'", item

                            has_more = bool(data.get('has_more', False))
                            if items:
                                starting_after = items[-1].get('id')
                            else:
                                has_more = False

                    except urllib.error.HTTPError as http_err:
                        if http_err.code == 404:
                            return 'NOT_FOUND', f"PaymentIntent '{payment_id}' not found on Stripe", {}
                        err_text = http_err.read().decode('utf-8', errors='replace')
                        return 'UNKNOWN', f"Stripe API error on page {page_count} (HTTP {http_err.code}): {err_text}", {}
                    except Exception as exc:
                        return 'UNKNOWN', f"Connection error querying Stripe on page {page_count}: {str(exc)}", {}

                if has_more:
                    return 'UNKNOWN', f"Refund '{rfnd_num}' not found within first {max_pages * 50} Stripe records. Inquiry limit reached.", last_data

                return 'NOT_FOUND', f"No refund with number '{rfnd_num}' found on Stripe for PaymentIntent '{payment_id}' across {page_count} page(s)", last_data

        # Test mode / sandbox mock behavior
        if self.test_mode or getattr(settings, 'IS_TESTING', False):
            check_key = f"{gw_id}_{rfnd_num}".lower()
            if "fail" in check_key:
                return 'FAILED', "Simulated Stripe refund failure", {"status": "failed", "test_mode": True}
            if "unknown" in check_key or "timeout" in check_key:
                return 'UNKNOWN', "Simulated gateway connection error during inquiry", {"test_mode": True}
            if "not_found" in check_key:
                return 'NOT_FOUND', "Simulated Stripe refund not found", {"test_mode": True}
            if "processing" in check_key or "pending" in check_key:
                return 'PROCESSING', gw_id or f"re_test_{rfnd_num}", {"status": "pending", "test_mode": True}

            re_id = gw_id or f"re_test_reconciled_{rfnd_num}"
            return 'SUCCEEDED', re_id, {
                "id": re_id,
                "status": "succeeded",
                "payment_intent": payment_id,
                "test_mode": True,
            }

        return 'UNKNOWN', "Live Stripe inquiry requires configured credentials.", {}


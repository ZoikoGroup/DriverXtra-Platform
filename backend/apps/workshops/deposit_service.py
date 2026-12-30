import logging
from decimal import Decimal
from typing import Dict, Any, Tuple, Optional
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction, models
from django.utils import timezone

from apps.identity.models import User
from apps.marketplace.payments.base import BasePaymentProvider
from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider
from apps.marketplace.payments.stripe_provider import StripePaymentProvider
from apps.marketplace.payments.service import PaymentService
from apps.workshops.models import (
    WorkshopQuotation,
    WorkshopBooking,
    BookingStatusChoices,
    QuotationStatusChoices,
    DepositStatusChoices,
    WorkshopDepositWebhookEvent,
)
from platform_core.audit.writer import record_audit_entry
from apps.notifications.services import create_notification
from apps.workshops.notification_helpers import (
    buyer_workshop_booking_link,
    dispatch_notifications,
    get_workshop_manager_recipients,
    workshop_manager_booking_link,
)

logger = logging.getLogger(__name__)


class QuotationDepositAdapter:
    """
    Adapter presenting a WorkshopQuotation deposit obligation
    as an order-like entity compatible with BasePaymentProvider implementations
    (RazorpayPaymentProvider and StripePaymentProvider).
    """
    def __init__(self, quotation: WorkshopQuotation, buyer: User):
        self.id = quotation.id
        self.order_number = f"DEP-{quotation.quotation_number}"
        self.total_amount = quotation.deposit_amount
        self.currency = quotation.currency
        self.buyer = buyer
        self.payment_reference = quotation.deposit_order_id
        self.shipping_name = (
            buyer.full_name
            if hasattr(buyer, 'full_name') and buyer.full_name
            else (buyer.get_full_name() if hasattr(buyer, 'get_full_name') else '')
            or getattr(buyer, 'username', '')
            or 'Valued Customer'
        )
        self.shipping_phone = getattr(buyer, 'phone_number', '') or ''
        workshop = getattr(quotation.booking, 'workshop', None)
        raw_ws_country = getattr(workshop, 'country', '') if workshop else ''
        self.country_code = raw_ws_country.strip() if isinstance(raw_ws_country, str) and raw_ws_country.strip() else ''
        self.shipping_country = self.country_code


class WorkshopDepositPaymentService:
    """
    Authoritative orchestration service for workshop quotation deposit payments.
    Integrates directly with DriverXtra payment infrastructure (Razorpay for INR, Stripe for GBP),
    cryptographic HMAC signature verification, idempotent webhooks, and atomic booking confirmation.
    """

    @classmethod
    def get_provider(cls, quotation: WorkshopQuotation, preferred_provider: Optional[str] = None) -> BasePaymentProvider:
        """
        Resolves payment gateway provider for quotation deposit from authoritative currency/country,
        rejecting explicit preferred_provider overrides that conflict with transaction currency/country.
        """
        workshop = getattr(quotation.booking, 'workshop', None)
        country = getattr(workshop, 'country', None) if workshop else None
        currency = str(
            quotation.currency
            or (getattr(workshop, 'currency', '') if workshop else '')
            or ''
        ).strip().upper()
        if not currency:
            raise DjangoValidationError("Quotation or workshop currency is required to determine payment provider.")
        authoritative_provider = PaymentService.get_provider_for_currency_and_country(currency, country)

        if preferred_provider and str(preferred_provider).strip():
            p_clean = str(preferred_provider).strip().upper()
            if p_clean not in ('RAZORPAY', 'STRIPE'):
                raise DjangoValidationError(f"Unsupported payment provider '{preferred_provider}'.")
            if p_clean != authoritative_provider.provider_name:
                country_code = PaymentService.normalize_country_code(country) or country or 'UNKNOWN'
                raise DjangoValidationError(
                    f"Payment provider '{p_clean}' is not permitted for currency '{currency}' "
                    f"in country '{country_code}'. Expected '{authoritative_provider.provider_name}'."
                )

        return authoritative_provider

    @classmethod
    def create_deposit_session(
        cls,
        quotation: WorkshopQuotation,
        buyer: User,
        preferred_provider: Optional[str] = None,
        return_url: Optional[str] = None,
        cancel_url: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Initiates an authoritative payment session for a workshop quotation deposit.
        Validates quotation eligibility, creates order in payment gateway (Razorpay/Stripe),
        and records deposit session state on the quotation atomically.
        """
        if quotation.booking.buyer_id != buyer.id:
            raise DjangoValidationError("Only the buyer who booked this service can initiate deposit payment.")

        from platform_core.regional.specs import is_country_gate_enabled

        workshop = getattr(quotation.booking, 'workshop', None)
        ws_country = getattr(workshop, 'country', None) if workshop else None
        ws_currency = (quotation.currency or (getattr(workshop, 'currency', '') if workshop else '')).strip().upper()
        if ws_country:
            gate_ok, gate_reason = is_country_gate_enabled(
                ws_country,
                vertical='SERVICES',
                capability='BINDING_QUOTE',
                currency=ws_currency,
            )
            if not gate_ok:
                raise DjangoValidationError(gate_reason or f"Workshop deposit payments are not enabled in '{ws_country}'.")

        if quotation.booking.status == BookingStatusChoices.CANCELLED:
            raise DjangoValidationError(f"Cannot pay deposit for cancelled booking #{quotation.booking.booking_number}.")

        if quotation.deposit_status == DepositStatusChoices.PAID:
            raise DjangoValidationError(
                f"Deposit for quotation #{quotation.quotation_number} has already been paid."
            )

        if quotation.status != QuotationStatusChoices.ISSUED:
            raise DjangoValidationError(
                f"Quotation #{quotation.quotation_number} is in '{quotation.status}' status (must be ISSUED)."
            )

        if not quotation.requires_deposit:
            raise DjangoValidationError(
                f"Quotation #{quotation.quotation_number} does not require an upfront deposit."
            )

        if quotation.deposit_amount <= Decimal('0.00'):
            raise DjangoValidationError("Deposit amount must be greater than zero.")

        provider = cls.get_provider(quotation, preferred_provider=preferred_provider)
        eligibility = PaymentService.check_country_payment_eligibility(ws_country, ws_currency, provider)
        if eligibility:
            raise DjangoValidationError(eligibility[1])
        if not provider.is_ready:
            raise DjangoValidationError(
                f"Payment provider '{provider.provider_name}' is not configured securely for workshop deposit payments."
            )
        adapter = QuotationDepositAdapter(quotation, buyer)

        # Call payment gateway provider to create order/session
        session = provider.create_payment_session(
            order=adapter,
            return_url=return_url,
            cancel_url=cancel_url,
        )
        if return_url and 'return_url' not in session:
            session['return_url'] = return_url
        if cancel_url and 'cancel_url' not in session:
            session['cancel_url'] = cancel_url

        provider_order_id = session.get('provider_order_id', '')

        with transaction.atomic():
            locked_q = WorkshopQuotation.objects.select_for_update().get(id=quotation.id)
            locked_q.deposit_order_id = provider_order_id
            locked_q.deposit_provider = provider.provider_name
            locked_q.deposit_status = DepositStatusChoices.PROCESSING
            locked_q.save(update_fields=['deposit_order_id', 'deposit_provider', 'deposit_status', 'updated_at'])

            record_audit_entry(
                event_type="workshop.quotation.deposit_session_created",
                action="workshop:quotation.deposit_session_create",
                resource_type="WorkshopQuotation",
                resource_id=str(locked_q.id),
                actor_id=buyer.id,
                metadata={
                    "quotation_number": locked_q.quotation_number,
                    "booking_number": locked_q.booking.booking_number,
                    "provider": provider.provider_name,
                    "provider_order_id": provider_order_id,
                    "deposit_amount": str(locked_q.deposit_amount),
                    "currency": locked_q.currency,
                },
            )

        return {
            "status": "success",
            "quotation_id": str(quotation.id),
            "quotation_number": quotation.quotation_number,
            "deposit_amount": str(quotation.deposit_amount),
            "total_amount": str(quotation.total_amount),
            "currency": quotation.currency,
            "deposit_status": DepositStatusChoices.PROCESSING,
            "payment_session": session,
        }

    @classmethod
    def verify_deposit_payment(
        cls,
        quotation_id: Any,
        payload: Dict[str, Any],
        actor: User,
        preferred_provider: Optional[str] = None,
    ) -> WorkshopQuotation:
        """
        Cryptographically verifies payment signature (Razorpay HMAC-SHA256 or Stripe PaymentIntent),
        updates deposit state to PAID, marks quotation as ACCEPTED, confirms booking,
        and triggers WorkOrder creation.
        """
        from apps.workshops.services import QuotationService

        # Initial validation and verification check
        quotation = (
            WorkshopQuotation.objects.select_related('booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation')
            .get(id=quotation_id)
        )

        # Idempotency: If already verified and paid, return gracefully without duplicate operations
        if quotation.deposit_status == DepositStatusChoices.PAID:
            logger.info(
                "Deposit for quotation %s already verified and marked PAID. Returning idempotent state.",
                quotation.quotation_number,
            )
            return quotation

        # Verify buyer ownership
        if quotation.booking.buyer_id != actor.id:
            raise DjangoValidationError("Only the customer who booked this appointment can verify deposit payment.")

        if quotation.booking.status == BookingStatusChoices.CANCELLED:
            raise DjangoValidationError(f"Cannot verify deposit for cancelled booking #{quotation.booking.booking_number}.")

        if quotation.status != QuotationStatusChoices.ISSUED:
            raise DjangoValidationError(
                f"Quotation #{quotation.quotation_number} cannot be verified in '{quotation.status}' status (must be ISSUED)."
            )

        if not quotation.requires_deposit:
            raise DjangoValidationError("This quotation does not require a deposit payment.")

        # Validate matching active order/session reference if provided
        client_order_id = (
            payload.get('razorpay_order_id')
            or payload.get('provider_order_id')
            or payload.get('session_id')
            or payload.get('checkout_session_id')
            or (
                payload.get('payment_intent_id')
                if str(payload.get('payment_intent_id', '')).startswith('cs_')
                else ''
            )
            or ''
        ).strip()
        if not client_order_id and not str(quotation.deposit_order_id or '').startswith('cs_'):
            client_order_id = (
                payload.get('payment_intent_id')
                or payload.get('stripe_payment_intent_id')
                or ''
            ).strip()

        if quotation.deposit_order_id and client_order_id and quotation.deposit_order_id != client_order_id:
            raise DjangoValidationError(
                f"Provided gateway order reference '{client_order_id}' does not match quotation active session '{quotation.deposit_order_id}'."
            )

        provider = cls.get_provider(quotation, preferred_provider=preferred_provider)
        adapter = QuotationDepositAdapter(quotation, actor)

        # Cryptographic signature validation
        is_valid, txn_or_err, extra_details = provider.verify_payment(adapter, payload)
        if not is_valid:
            with transaction.atomic():
                q_failed = WorkshopQuotation.objects.select_for_update().get(id=quotation.id)
                q_failed.deposit_status = DepositStatusChoices.FAILED
                q_failed.save(update_fields=['deposit_status', 'updated_at'])

                record_audit_entry(
                    event_type="workshop.quotation.deposit_failed",
                    action="workshop:quotation.deposit_failed",
                    resource_type="WorkshopQuotation",
                    resource_id=str(q_failed.id),
                    actor_id=actor.id,
                    metadata={
                        "quotation_number": q_failed.quotation_number,
                        "error": txn_or_err,
                        "provider": provider.provider_name,
                        "extra_details": extra_details,
                    },
                )
            raise DjangoValidationError(f"Deposit payment verification failed: {txn_or_err}")

        # Verification successful: atomically transition deposit, quotation, booking, and work order
        with transaction.atomic():
            locked_q = (
                WorkshopQuotation.objects.select_for_update()
                .select_related('booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation')
                .get(id=quotation.id)
            )

            if locked_q.deposit_status == DepositStatusChoices.PAID:
                return locked_q

            transaction_id = txn_or_err
            signature_snapshot = (
                payload.get('razorpay_signature')
                or payload.get('client_secret')
                or ''
            )

            locked_q.deposit_status = DepositStatusChoices.PAID
            locked_q.deposit_transaction_id = transaction_id
            locked_q.deposit_signature = signature_snapshot
            locked_q.deposit_paid_at = timezone.now()
            locked_q.deposit_provider = provider.provider_name
            if client_order_id and not locked_q.deposit_order_id:
                locked_q.deposit_order_id = client_order_id
            locked_q.save(update_fields=[
                'deposit_status',
                'deposit_transaction_id',
                'deposit_signature',
                'deposit_paid_at',
                'deposit_provider',
                'deposit_order_id',
                'updated_at',
            ])

            # Transition quotation to ACCEPTED (which also CONFIRMS booking and creates WorkOrder)
            QuotationService.accept_quotation(quotation=locked_q, buyer=actor)

            # Financial audit entry
            audit = record_audit_entry(
                event_type="workshop.quotation.deposit_paid",
                action="workshop:quotation.deposit_paid",
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                actor_id=actor.id,
                metadata={
                    "quotation_number": quotation.quotation_number,
                    "booking_number": quotation.booking.booking_number,
                    "deposit_amount": str(quotation.deposit_amount),
                    "total_amount": str(quotation.total_amount),
                    "currency": quotation.currency,
                    "provider": provider.provider_name,
                    "transaction_id": transaction_id,
                },
            )

            # Customer & Workshop notifications
            try:
                if audit:
                    # Notify buyer
                    create_notification(
                        recipient=actor,
                        audit_entry=audit,
                        title=f"Deposit Confirmed #{quotation.quotation_number}",
                        message=f"Your deposit payment of {quotation.currency} {quotation.deposit_amount} for #{quotation.quotation_number} was successfully processed. Your booking is confirmed!",
                        link=buyer_workshop_booking_link(quotation.booking_id),
                        resource_type="WorkshopQuotation",
                        resource_id=str(quotation.id),
                        event_type="workshop.quotation.deposit_paid",
                    )
                    # Notify active workshop managers (OWNER + ADMIN)
                    managers = get_workshop_manager_recipients(
                        quotation.booking.workshop,
                        exclude_user_id=actor.id,
                    )
                    dispatch_notifications(
                        managers,
                        audit_entry=audit,
                        title=f"Quotation Deposit Received #{quotation.quotation_number}",
                        message=f"Customer {actor.full_name or actor.email} has paid the upfront deposit of {quotation.currency} {quotation.deposit_amount} for #{quotation.quotation_number}.",
                        link=workshop_manager_booking_link(quotation.booking_id),
                        resource_type="WorkshopQuotation",
                        resource_id=str(quotation.id),
                        event_type="workshop.quotation.deposit_paid",
                    )
            except Exception as notify_exc:
                logger.warning("Failed to dispatch deposit payment notifications: %s", notify_exc)

            return quotation

    @classmethod
    def process_deposit_webhook(
        cls,
        provider_name: str,
        request_body: bytes,
        headers: Dict[str, str],
    ) -> Tuple[bool, str]:
        """
        Idempotently processes incoming payment gateway webhook events for workshop deposits.
        Guarantees replay protection using WorkshopDepositWebhookEvent tracking.
        """
        from apps.workshops.services import QuotationService

        p_name = provider_name.strip().upper()
        if p_name == 'RAZORPAY':
            provider: BasePaymentProvider = RazorpayPaymentProvider()
        elif p_name == 'STRIPE':
            provider = StripePaymentProvider()
        else:
            return False, f"Unsupported webhook payment provider '{provider_name}'."

        is_valid, event_id, event_type, payload = provider.verify_webhook(request_body, headers)
        if not is_valid:
            err_msg = payload.get('error', 'Cryptographic signature verification failed.') if isinstance(payload, dict) else 'Signature verification failed.'
            return False, f"Invalid webhook signature: {err_msg}"

        if not event_id:
            return False, "Could not extract authoritative event_id from webhook payload."

        # Idempotent event check
        event_record, created = WorkshopDepositWebhookEvent.objects.get_or_create(
            event_id=event_id,
            defaults={
                'provider': provider.provider_name,
                'event_type': event_type or 'unknown',
                'payload': payload if isinstance(payload, dict) else {},
            },
        )

        if not created and event_record.processed:
            logger.info("Workshop deposit webhook event %s was already processed. Skipping.", event_id)
            return True, f"Webhook event {event_id} already processed (idempotent)."

        # Extract gateway order reference, payment reference, and confirmed amount/currency/status
        order_id = ''
        payment_id = ''
        confirmed_currency = ''
        confirmed_minor_raw = None
        confirmed_status_ok = False
        status_reject_reason = ''

        if provider.provider_name == 'RAZORPAY':
            rzp_payload = payload.get('payload', {}) or {}
            payment_entity = rzp_payload.get('payment', {}).get('entity', {}) or {}
            order_entity = rzp_payload.get('order', {}).get('entity', {}) or {}
            order_id = payment_entity.get('order_id') or order_entity.get('id') or ''
            payment_id = payment_entity.get('id', '')

            if event_type in ('payment.captured', 'order.paid'):
                if payment_entity:
                    rzp_status = str(payment_entity.get('status') or '').strip().lower()
                    confirmed_status_ok = rzp_status in ('captured', 'authorized')
                    if not confirmed_status_ok:
                        status_reject_reason = f"Razorpay payment status is '{rzp_status}', expected 'captured' or 'authorized'."
                    confirmed_minor_raw = payment_entity.get('amount')
                    confirmed_currency = str(payment_entity.get('currency') or order_entity.get('currency') or '').strip().upper()
                elif order_entity:
                    rzp_order_status = str(order_entity.get('status') or '').strip().lower()
                    confirmed_status_ok = rzp_order_status == 'paid'
                    if not confirmed_status_ok:
                        status_reject_reason = f"Razorpay order status is '{rzp_order_status}', expected 'paid'."
                    confirmed_minor_raw = (
                        order_entity.get('amount_paid')
                        if order_entity.get('amount_paid') is not None
                        else order_entity.get('amount')
                    )
                    confirmed_currency = str(order_entity.get('currency') or '').strip().upper()
                else:
                    status_reject_reason = "Missing Razorpay payment/order entity in webhook payload."
        elif provider.provider_name == 'STRIPE':
            data_obj = payload.get('data', {}).get('object', {}) or {}
            order_id = data_obj.get('id', '')
            payment_id = data_obj.get('payment_intent') or data_obj.get('id', '')

            if event_type in ('checkout.session.completed', 'checkout.session.async_payment_succeeded'):
                stripe_pay_status = str(data_obj.get('payment_status') or '').strip().lower()
                confirmed_status_ok = stripe_pay_status == 'paid'
                if not confirmed_status_ok:
                    status_reject_reason = f"Stripe {event_type} rejected: payment_status is '{data_obj.get('payment_status')}'."
                confirmed_minor_raw = data_obj.get('amount_total')
                confirmed_currency = str(data_obj.get('currency') or '').strip().upper()
            elif event_type == 'payment_intent.succeeded':
                pi_status = str(data_obj.get('status') or '').strip().lower()
                confirmed_status_ok = pi_status == 'succeeded'
                if not confirmed_status_ok:
                    status_reject_reason = f"Stripe payment_intent.succeeded rejected: status is '{data_obj.get('status')}'."
                confirmed_minor_raw = (
                    data_obj.get('amount_received')
                    if data_obj.get('amount_received') is not None
                    else data_obj.get('amount')
                )
                confirmed_currency = str(data_obj.get('currency') or '').strip().upper()

        quotation = None
        if order_id:
            quotation = WorkshopQuotation.objects.filter(deposit_order_id=order_id).select_related(
                'booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation'
            ).first()

        if quotation:
            event_record.quotation = quotation

            # Handle payment capture / success
            if event_type in (
                'payment.captured',
                'order.paid',
                'checkout.session.completed',
                'checkout.session.async_payment_succeeded',
                'payment_intent.succeeded',
            ):
                if not confirmed_status_ok:
                    err_msg = status_reject_reason or f"Unconfirmed payment state for webhook event '{event_type}'."
                    event_record.error_message = err_msg
                    event_record.processed = True
                    event_record.save(update_fields=['quotation', 'error_message', 'processed', 'updated_at'])
                    return False, err_msg

                with transaction.atomic():
                    locked_q = WorkshopQuotation.objects.select_for_update().select_related(
                        'booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation'
                    ).get(id=quotation.id)

                    expected_currency = str(locked_q.currency or '').strip().upper()
                    from platform_core.regional.money import (
                        to_minor_units as regional_to_minor,
                        to_stripe_presentment_amount,
                    )

                    if provider.provider_name == 'STRIPE':
                        expected_minor = to_stripe_presentment_amount(locked_q.deposit_amount or Decimal('0.00'), expected_currency)
                    else:
                        expected_minor = regional_to_minor(locked_q.deposit_amount or Decimal('0.00'), expected_currency)

                    def _reject_capture(err_msg: str) -> Tuple[bool, str]:
                        record_audit_entry(
                            event_type="workshop.quotation.deposit_webhook_rejected",
                            action="workshop:quotation.deposit_webhook_reject",
                            resource_type="WorkshopQuotation",
                            resource_id=str(locked_q.id),
                            actor_id=locked_q.booking.buyer_id,
                            metadata={
                                "quotation_number": locked_q.quotation_number,
                                "webhook_event_id": event_id,
                                "provider": provider.provider_name,
                                "reason": err_msg,
                            },
                        )
                        event_record.error_message = err_msg
                        event_record.processed = True
                        event_record.save(update_fields=['quotation', 'error_message', 'processed', 'updated_at'])
                        return False, err_msg

                    if not confirmed_currency or confirmed_currency != expected_currency:
                        return _reject_capture(
                            f"Deposit webhook currency mismatch: expected '{expected_currency}', "
                            f"received '{confirmed_currency or 'MISSING'}'."
                        )

                    try:
                        if confirmed_minor_raw is None or isinstance(confirmed_minor_raw, bool):
                            raise ValueError("missing minor amount")
                        confirmed_minor = int(confirmed_minor_raw)
                    except (TypeError, ValueError):
                        return _reject_capture(
                            f"Deposit webhook missing or invalid payment amount: '{confirmed_minor_raw}'."
                        )

                    if expected_minor <= 0 or confirmed_minor != expected_minor:
                        return _reject_capture(
                            f"Deposit webhook amount mismatch: expected {expected_minor} minor units "
                            f"({expected_currency}), received {confirmed_minor}."
                        )

                    if locked_q.deposit_status != DepositStatusChoices.PAID:
                        locked_q.deposit_status = DepositStatusChoices.PAID
                        locked_q.deposit_transaction_id = payment_id or locked_q.deposit_transaction_id
                        locked_q.deposit_paid_at = timezone.now()
                        locked_q.save(update_fields=['deposit_status', 'deposit_transaction_id', 'deposit_paid_at', 'updated_at'])

                        # Automatically accept quotation
                        QuotationService.accept_quotation(quotation=locked_q, buyer=locked_q.booking.buyer)

                        record_audit_entry(
                            event_type="workshop.quotation.deposit_paid",
                            action="workshop:quotation.deposit_paid",
                            resource_type="WorkshopQuotation",
                            resource_id=str(locked_q.id),
                            actor_id=locked_q.booking.buyer_id,
                            metadata={
                                "quotation_number": locked_q.quotation_number,
                                "deposit_amount": str(locked_q.deposit_amount),
                                "currency": locked_q.currency,
                                "webhook_event_id": event_id,
                                "provider": provider.provider_name,
                            },
                        )
            elif event_type in ('refund.processed', 'charge.refunded', 'refund.created', 'refund.updated'):
                from apps.workshops.models import WorkshopRefund, WorkshopRefundStatusChoices
                rfnd = WorkshopRefund.objects.filter(
                    models.Q(quotation=quotation) | models.Q(payment_reference=payment_id)
                ).first()
                if rfnd and rfnd.status != WorkshopRefundStatusChoices.SUCCEEDED:
                    rfnd.status = WorkshopRefundStatusChoices.SUCCEEDED
                    rfnd.processed_at = timezone.now()
                    rfnd.save(update_fields=['status', 'processed_at', 'updated_at'])
                with transaction.atomic():
                    locked_q = WorkshopQuotation.objects.select_for_update().get(id=quotation.id)
                    q_refunded_total = WorkshopRefund.objects.filter(
                        quotation=locked_q,
                        status=WorkshopRefundStatusChoices.SUCCEEDED,
                    ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0.00')
                    if q_refunded_total >= (locked_q.deposit_amount or Decimal('0.00')):
                        locked_q.deposit_status = DepositStatusChoices.REFUNDED
                        locked_q.save(update_fields=['deposit_status', 'updated_at'])
            elif event_type == 'payment_intent.processing':
                event_record.processed = True
                event_record.save(update_fields=['quotation', 'processed', 'updated_at'])
                return True, f"Webhook {event_id} recorded async deposit payment in processing state."
            elif event_type in ('payment.failed', 'payment_intent.payment_failed', 'checkout.session.expired', 'checkout.session.async_payment_failed'):
                with transaction.atomic():
                    locked_q = WorkshopQuotation.objects.select_for_update().get(id=quotation.id)
                    if locked_q.deposit_status != DepositStatusChoices.PAID:
                        locked_q.deposit_status = DepositStatusChoices.FAILED
                        locked_q.save(update_fields=['deposit_status', 'updated_at'])

        event_record.processed = True
        event_record.save(update_fields=['quotation', 'processed', 'updated_at'])

        return True, f"Webhook {event_id} processed successfully."

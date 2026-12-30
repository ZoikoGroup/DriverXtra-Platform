"""H6 Consent Receipts, Signed Referrals, S2S Callbacks & Commission Ledger Assurance (§07, §08, §09, COM/FIN)."""

import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, Optional

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from platform_core.audit.writer import record_audit_entry
from platform_core.regional.specs import is_supported_country, normalize_global_country_code

from .models import (
    COMMISSION_LEDGER_TRANSITIONS,
    CommissionLedger,
    CommissionStatusChoices,
    ConsentReceipt,
    EconomicTriggerChoices,
    EvidenceTypeChoices,
    LeadDeliveryStatusChoices,
    PartnerAgreement,
    PartnerCallbackEventTypeChoices,
    PartnerOfferRef,
    PartnerOfferStatusChoices,
    PartnerTransactionEvent,
    ReferralAttribution,
    ReferralAttributionStatusChoices,
    SearchIntentLog,
    SourcingRequest,
    TransactionModeChoices,
)
from .observability import emit_search_outbox_event, record_metric


def calculate_commission_due_minor(
    *,
    agreement: PartnerAgreement,
    gross_amount_minor: int,
    tax_amount_minor: int = 0,
    delivery_amount_minor: int = 0,
    discount_amount_minor: int = 0,
    refund_amount_minor: int = 0,
    chargeback_amount_minor: int = 0,
    adjustments_minor: int = 0,
) -> tuple[int, int]:
    """Implements §8.1 minor-unit contract commission formula.

    Returns (eligible_base_minor, commission_due_minor).
    NO CONTRACT or NO VERIFIED TRIGGER => commission_due_minor = 0.
    """
    if not agreement or agreement.economic_trigger == EconomicTriggerChoices.NONE:
        return 0, 0

    rules = agreement.eligible_base_rules or {}
    base = int(gross_amount_minor)
    if rules.get('exclude_taxes', True):
        base -= int(tax_amount_minor)
    if rules.get('exclude_delivery', True):
        base -= int(delivery_amount_minor)
    if rules.get('exclude_discounts', True):
        base -= int(discount_amount_minor)
    if rules.get('exclude_refunds', True):
        base -= int(refund_amount_minor)
    if rules.get('exclude_chargebacks', True):
        base -= int(chargeback_amount_minor)
    eligible_base = max(0, base)

    if eligible_base == 0 and agreement.approved_fixed_fee_minor == 0:
        return 0, 0

    rate_bps = int(agreement.agreed_rate_bps or 0)
    fixed_fee = int(agreement.approved_fixed_fee_minor or 0)
    # Integer minor-unit rounding using HALF_UP policy
    variable_part = int(
        ((Decimal(eligible_base) * Decimal(rate_bps)) / Decimal(10000)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    )
    due = max(0, variable_part + fixed_fee - int(adjustments_minor or 0))
    return eligible_base, due


class ConsentAndReferralService:
    """Manages customer-authorized partner introductions, consent receipts & signed referrals."""

    @staticmethod
    def _hash_consent_token(raw_token: str) -> str:
        clean = str(raw_token or '').strip()
        if not clean:
            return ''
        if clean.startswith('ctok:'):
            return clean
        return f"ctok:{hashlib.sha256(clean.encode('utf-8')).hexdigest()}"

    @classmethod
    def _verify_consent_ownership(
        cls,
        *,
        receipt: ConsentReceipt,
        user=None,
        anonymous_ref: str = '',
    ) -> None:
        if user and getattr(user, 'is_authenticated', False):
            if receipt.user_id != user.id:
                raise DjangoValidationError(
                    "ConsentReceipt belongs to a different user or lacks authenticated ownership."
                )
            return
        if receipt.user_id is not None:
            raise DjangoValidationError("Authenticated user ownership required for this ConsentReceipt.")
        if not receipt.anonymous_ref or not anonymous_ref:
            raise DjangoValidationError("Valid anonymous consent token is required to bind this ConsentReceipt.")
        if not hmac.compare_digest(cls._hash_consent_token(anonymous_ref), receipt.anonymous_ref):
            raise DjangoValidationError("Invalid anonymous consent token for ConsentReceipt.")

    @classmethod
    @transaction.atomic
    def record_consent_receipt(
        cls,
        *,
        user=None,
        anonymous_ref: str = '',
        sourcing_request: Optional[SourcingRequest] = None,
        named_recipient_type: str,
        named_recipient_id: str,
        named_recipient_name: str,
        information_categories: list,
        purpose: str,
        commercial_relationship: str,
        policy_version: str = 'DX-SRCH-POL-1',
        granted: bool = True,
    ) -> ConsentReceipt:
        if not named_recipient_name or not information_categories or not purpose or not commercial_relationship:
            raise DjangoValidationError(
                "Consent disclosure requires named_recipient_name, information_categories, purpose, and commercial_relationship."
            )
        auth_user = user if (user and getattr(user, 'is_authenticated', False)) else None
        plain_token = ''
        stored_anon = ''
        if auth_user is None:
            plain_token = (anonymous_ref or '').strip() or secrets.token_urlsafe(24)
            stored_anon = cls._hash_consent_token(plain_token)

        receipt = ConsentReceipt.objects.create(
            user=auth_user,
            anonymous_ref=stored_anon[:128],
            sourcing_request=sourcing_request,
            named_recipient_type=named_recipient_type,
            named_recipient_id=str(named_recipient_id),
            named_recipient_name=named_recipient_name[:255],
            information_categories=list(information_categories),
            purpose=purpose[:255],
            commercial_relationship=commercial_relationship[:255],
            policy_version=policy_version[:50],
            granted=bool(granted),
        )
        if plain_token:
            receipt._plain_anonymous_token = plain_token
        return receipt

    @classmethod
    @transaction.atomic
    def withdraw_consent(cls, receipt: ConsentReceipt, *, actor=None, reason: str = '') -> ConsentReceipt:
        is_admin = bool(actor and getattr(actor, 'is_effective_admin', False))
        actor_id = getattr(actor, 'id', None) if (actor and getattr(actor, 'is_authenticated', False)) else None
        if not is_admin and (not receipt.user_id or receipt.user_id != actor_id):
            raise DjangoValidationError("You can only withdraw your own consent receipt.")
        receipt.granted = False
        receipt.withdrawn_at = timezone.now()
        receipt.withdrawal_reason = reason[:500]
        receipt.save(update_fields=['granted', 'withdrawn_at', 'withdrawal_reason', 'updated_at'])

        ReferralAttribution.objects.filter(
            consent_receipt=receipt,
            status=ReferralAttributionStatusChoices.ACTIVE,
        ).update(status=ReferralAttributionStatusChoices.REVOKED)
        return receipt

    @classmethod
    @transaction.atomic
    def create_referral_intent(
        cls,
        *,
        partner_agreement: PartnerAgreement,
        transaction_mode: str,
        market_country: str,
        user=None,
        anonymous_ref: str = '',
        search_id: str = '',
        partner_offer: Optional[PartnerOfferRef] = None,
        consent_receipt: Optional[ConsentReceipt] = None,
        lead_payload_summary: Optional[dict] = None,
        click_fingerprint: str = '',
    ) -> ReferralAttribution:
        if transaction_mode == TransactionModeChoices.T5_DISCOVERY_ONLY:
            raise DjangoValidationError(
                "T5 discovery-only external links cannot create tracked referral intents or orders."
            )

        clean_country = normalize_global_country_code(market_country)
        if not clean_country or not is_supported_country(clean_country):
            raise DjangoValidationError(f"Market '{market_country}' is not enabled.")

        if not partner_agreement.has_active_rights(market=clean_country):
            raise DjangoValidationError("PartnerAgreement is not active or lacks rights for the requested market.")

        if transaction_mode != partner_agreement.transaction_model:
            raise DjangoValidationError(
                f"Requested transaction_mode '{transaction_mode}' conflicts with contract operating model '{partner_agreement.transaction_model}'."
            )

        if partner_offer is not None:
            if partner_offer.partner_agreement_id != partner_agreement.id:
                raise DjangoValidationError("PartnerOfferRef does not belong to the supplied PartnerAgreement.")
            if partner_offer.status != PartnerOfferStatusChoices.PUBLISHED:
                raise DjangoValidationError("PartnerOfferRef is not published.")
            if partner_offer.valid_until and partner_offer.valid_until <= timezone.now():
                raise DjangoValidationError("PartnerOfferRef has expired.")

        # Transferring customer lead/inquiry info requires valid granted consent receipt (Part 6 / §7.1)
        if transaction_mode in (TransactionModeChoices.T2_PARTNER_HOSTED, TransactionModeChoices.T4_MANUAL_INQUIRY) or lead_payload_summary:
            if not consent_receipt or not consent_receipt.granted or consent_receipt.withdrawn_at is not None:
                raise DjangoValidationError("Explicit granted ConsentReceipt is required before customer-to-partner handoff.")

        if consent_receipt is not None:
            if not consent_receipt.granted or consent_receipt.withdrawn_at is not None:
                raise DjangoValidationError("ConsentReceipt has been withdrawn or is not granted.")
            cls._verify_consent_ownership(
                receipt=consent_receipt,
                user=user,
                anonymous_ref=anonymous_ref,
            )
            rec_type = str(consent_receipt.named_recipient_type or '').strip().upper()
            rec_id = str(consent_receipt.named_recipient_id or '').strip()
            valid_recipient = (
                (rec_type == 'PARTNER_AGREEMENT' and rec_id == str(partner_agreement.id))
                or (rec_type == 'ORGANISATION' and rec_id == str(partner_agreement.organisation_id))
            )
            if not valid_recipient:
                raise DjangoValidationError("ConsentReceipt recipient does not match the target PartnerAgreement.")

        # Self-referral detection (§08.2)
        if user and getattr(user, 'is_authenticated', False):
            is_partner_member = partner_agreement.organisation.memberships.filter(
                user=user,
                is_active=True,
            ).exists()
            if is_partner_member:
                raise DjangoValidationError("Self-referral detected: organisation member cannot refer themselves.")

        # Duplicate click/lead suppression within 5 minutes
        fp_hash = hashlib.sha256((click_fingerprint or '').encode('utf-8')).hexdigest() if click_fingerprint else ''
        if fp_hash:
            recent_dup = ReferralAttribution.objects.filter(
                partner_agreement=partner_agreement,
                click_fingerprint_hash=fp_hash,
                created_at__gte=timezone.now() - timedelta(minutes=5),
                status=ReferralAttributionStatusChoices.ACTIVE,
            ).exists()
            if recent_dup:
                raise DjangoValidationError("Duplicate referral click/lead suppressed (COM-03).")

        # Minimize transferred payload fields (no financial secrets or raw credentials)
        allowed_min_keys = {'category', 'city', 'vehicle_summary', 'part_mpn', 'buyer_first_name', 'enquiry_note'}
        minimized_lead = {
            k: v for k, v in (lead_payload_summary or {}).items()
            if k in allowed_min_keys
        }

        att_id = f"att_{uuid.uuid4().hex[:16]}"
        sig = ReferralAttribution.compute_signature(
            attribution_id=att_id,
            partner_agreement_id=str(partner_agreement.id),
            contract_version=partner_agreement.agreement_version,
            market_country=clean_country,
        )
        search_intent = SearchIntentLog.objects.filter(search_id=search_id).first() if search_id else None

        attribution = ReferralAttribution.objects.create(
            attribution_id=att_id,
            hmac_signature=sig,
            search_intent=search_intent,
            partner_agreement=partner_agreement,
            partner_offer=partner_offer,
            market_country=clean_country,
            transaction_mode=transaction_mode,
            contract_version=partner_agreement.agreement_version,
            consent_receipt=consent_receipt,
            user=user if (user and getattr(user, 'is_authenticated', False)) else None,
            anonymous_ref=anonymous_ref[:128],
            lead_payload_summary=minimized_lead,
            lead_delivery_status=(
                LeadDeliveryStatusChoices.ACCEPTED
                if transaction_mode in (TransactionModeChoices.T2_PARTNER_HOSTED, TransactionModeChoices.T4_MANUAL_INQUIRY)
                else LeadDeliveryStatusChoices.PENDING
            ),
            status=ReferralAttributionStatusChoices.ACTIVE,
            click_fingerprint_hash=fp_hash,
            expires_at=timezone.now() + timedelta(days=int(partner_agreement.attribution_window_days or 30)),
        )
        record_metric('referrals_created')
        emit_search_outbox_event(
            'referral.created',
            aggregate_type='ReferralAttribution',
            aggregate_id=attribution.id,
            market_id=clean_country,
            organisation_id=str(partner_agreement.organisation_id),
            payload={
                'attribution_id': attribution.attribution_id,
                'transaction_mode': transaction_mode,
                'contract_version': attribution.contract_version,
            },
            idempotency_key=f"referral.created:{attribution.id}",
            actor_id=getattr(user, 'id', None) if (user and getattr(user, 'is_authenticated', False)) else None,
        )
        return attribution

    @classmethod
    @transaction.atomic
    def record_lead_delivery_status(
        cls,
        attribution: ReferralAttribution,
        delivery_status: str,
        *,
        actor=None,
    ) -> ReferralAttribution:
        """Tracks ACCEPTED / DELIVERED / REJECTED / UNKNOWN independently (COM-04)."""
        if delivery_status not in LeadDeliveryStatusChoices.values:
            raise DjangoValidationError(f"Invalid delivery status '{delivery_status}'.")
        attribution.lead_delivery_status = delivery_status
        attribution.save(update_fields=['lead_delivery_status', 'updated_at'])
        if delivery_status == LeadDeliveryStatusChoices.DELIVERED:
            record_metric('referrals_delivered')
            emit_search_outbox_event(
                'referral.delivered',
                aggregate_type='ReferralAttribution',
                aggregate_id=attribution.id,
                market_id=attribution.market_country,
                organisation_id=str(attribution.partner_agreement.organisation_id),
                payload={'attribution_id': attribution.attribution_id, 'lead_delivery_status': delivery_status},
                idempotency_key=f"referral.delivered:{attribution.id}",
                actor_id=getattr(actor, 'id', None),
            )
        return attribution


class PartnerEventAndCommissionService:
    """Verifies S2S callbacks, enforces idempotency/anti-fraud, and runs the CommissionLedger state machine."""

    @staticmethod
    def verify_callback_signature(agreement: PartnerAgreement, raw_body: bytes, provided_signature: str) -> bool:
        secret = (agreement.callback_hmac_secret or '').strip()
        if not secret or not provided_signature:
            return False
        expected = hmac.new(secret.encode('utf-8'), raw_body, hashlib.sha256).hexdigest()
        clean_sig = provided_signature.strip()
        if clean_sig.startswith('sha256='):
            clean_sig = clean_sig[7:]
        return hmac.compare_digest(expected, clean_sig)

    @classmethod
    @transaction.atomic
    def process_partner_event(
        cls,
        *,
        agreement: PartnerAgreement,
        raw_body: bytes,
        provided_signature: str,
        payload: dict,
    ) -> Dict[str, Any]:
        agreement = PartnerAgreement.objects.select_related('organisation').get(pk=agreement.pk)
        if not cls.verify_callback_signature(agreement, raw_body, provided_signature):
            raise DjangoValidationError("Invalid or missing partner callback signature.")

        idem_key = str(payload.get('idempotency_key') or '').strip()
        if not idem_key:
            raise DjangoValidationError("idempotency_key is required on partner callbacks.")

        existing_evt = PartnerTransactionEvent.objects.filter(
            partner_agreement=agreement,
            idempotency_key=idem_key,
        ).first()
        if existing_evt:
            existing_ledger = CommissionLedger.objects.filter(partner_event=existing_evt).first()
            return {
                'idempotent_replay': True,
                'event': existing_evt,
                'ledger': existing_ledger,
            }

        evidence_type = str(payload.get('evidence_type') or EvidenceTypeChoices.SIGNED_WEBHOOK).upper()
        if evidence_type == EvidenceTypeChoices.MANUAL_SCREENSHOT:
            raise DjangoValidationError("Unverified payment screenshot is rejected as payment proof (FIN-07).")

        att_id = str(payload.get('attribution_id') or '').strip()
        attribution = ReferralAttribution.objects.select_for_update().filter(
            attribution_id=att_id,
            partner_agreement=agreement,
        ).first()
        if not attribution:
            raise DjangoValidationError(f"Unknown attribution_id '{att_id}' for partner agreement.")

        # Verify signed attribution integrity (COM-03)
        expected_att_sig = ReferralAttribution.compute_signature(
            attribution_id=attribution.attribution_id,
            partner_agreement_id=str(agreement.id),
            contract_version=attribution.contract_version,
            market_country=attribution.market_country,
        )
        if not hmac.compare_digest(expected_att_sig, attribution.hmac_signature):
            raise DjangoValidationError("ReferralAttribution HMAC signature verification failed.")

        if attribution.status == ReferralAttributionStatusChoices.INVALIDATED_DUPLICATE:
            raise DjangoValidationError("ReferralAttribution has been invalidated as duplicate or fraudulent.")

        now = timezone.now()
        occurred_at = payload.get('occurred_at') or now
        if occurred_at > now + timedelta(minutes=5):
            raise DjangoValidationError("Callback occurred_at timestamp cannot be in the future.")

        event_type = str(payload.get('event_type') or '').upper()
        is_reversal_or_chargeback = event_type in (
            PartnerCallbackEventTypeChoices.ORDER_REFUNDED,
            PartnerCallbackEventTypeChoices.ORDER_CANCELLED,
            PartnerCallbackEventTypeChoices.CHARGEBACK,
        )

        # Positive/earning callbacks must verify live attribution, consent & agreement rights
        if not is_reversal_or_chargeback:
            if attribution.status in (
                ReferralAttributionStatusChoices.REVOKED,
                ReferralAttributionStatusChoices.EXPIRED,
            ):
                raise DjangoValidationError(
                    f"ReferralAttribution status '{attribution.status}' is not eligible for commission."
                )
            if occurred_at > attribution.expires_at:
                raise DjangoValidationError("ReferralAttribution expired prior to event occurred_at.")
            if attribution.consent_receipt and (
                not attribution.consent_receipt.granted or attribution.consent_receipt.withdrawn_at is not None
            ):
                raise DjangoValidationError("Associated ConsentReceipt has been withdrawn.")
            if not agreement.has_active_rights(market=attribution.market_country, at_time=occurred_at):
                raise DjangoValidationError("PartnerAgreement is inactive or lacks active rights for this event.")

        # Expired offer check (COM-08)
        if attribution.partner_offer and attribution.partner_offer.valid_until and occurred_at > attribution.partner_offer.valid_until:
            raise DjangoValidationError("Offer expired prior to event occurred_at (COM-08).")

        partner_order_id = str(payload.get('partner_order_id') or '').strip()
        gross_minor = int(payload.get('gross_amount_minor') or 0)
        tax_minor = int(payload.get('tax_amount_minor') or 0)
        delivery_minor = int(payload.get('delivery_amount_minor') or 0)
        discount_minor = int(payload.get('discount_amount_minor') or 0)
        refund_minor = int(payload.get('refund_amount_minor') or 0)
        chargeback_minor = int(payload.get('chargeback_amount_minor') or 0)
        if min(gross_minor, tax_minor, delivery_minor, discount_minor, refund_minor, chargeback_minor) < 0:
            raise DjangoValidationError("Monetary callback fields cannot be negative.")
        currency = str(payload.get('currency') or agreement.currency).upper()
        if agreement.currency and currency != agreement.currency.upper():
            # Retain original currency & optional approved FX metadata if explicit
            fx_rate = payload.get('fx_applied_rate')
            if fx_rate is None or Decimal(str(fx_rate)) <= 0:
                raise DjangoValidationError(f"Callback currency '{currency}' mismatches agreement currency '{agreement.currency}' without positive approved FX metadata.")
        else:
            fx_rate = None

        raw_hash = hashlib.sha256(raw_body).hexdigest()
        try:
            evt = PartnerTransactionEvent.objects.create(
                event_id=f"pevt_{uuid.uuid4().hex[:14]}",
                partner_agreement=agreement,
                attribution=attribution,
                partner_order_id=partner_order_id,
                idempotency_key=idem_key,
                event_type=event_type,
                evidence_type=evidence_type,
                gross_amount_minor=gross_minor,
                tax_amount_minor=tax_minor,
                delivery_amount_minor=delivery_minor,
                discount_amount_minor=discount_minor,
                refund_amount_minor=refund_minor,
                chargeback_amount_minor=chargeback_minor,
                currency=currency,
                signature_verified=True,
                source_trusted=True,
                occurred_at=occurred_at,
                raw_payload_hash=raw_hash,
                processing_status='PROCESSED',
            )
        except IntegrityError:
            existing_evt = PartnerTransactionEvent.objects.get(partner_agreement=agreement, idempotency_key=idem_key)
            return {
                'idempotent_replay': True,
                'event': existing_evt,
                'ledger': CommissionLedger.objects.filter(partner_event=existing_evt).first(),
            }

        ledger = cls._apply_event_to_ledger(
            agreement=agreement,
            attribution=attribution,
            evt=evt,
            fx_applied_rate=Decimal(str(fx_rate)) if fx_rate is not None else None,
        )
        record_metric('commission_reconciliations')
        return {'idempotent_replay': False, 'event': evt, 'ledger': ledger}

    @classmethod
    def _apply_event_to_ledger(
        cls,
        *,
        agreement: PartnerAgreement,
        attribution: ReferralAttribution,
        evt: PartnerTransactionEvent,
        fx_applied_rate: Optional[Decimal] = None,
    ) -> CommissionLedger:
        prior_entries = CommissionLedger.objects.select_for_update().filter(
            attribution=attribution,
            partner_order_id=evt.partner_order_id,
        ).order_by('-created_at')
        prior = prior_entries.first()
        has_terminal_reversal = prior_entries.filter(
            status__in=[CommissionStatusChoices.REVERSED, CommissionStatusChoices.ADJUSTED]
        ).exists()
        already_earned = prior_entries.filter(
            status__in=[
                CommissionStatusChoices.EARNED,
                CommissionStatusChoices.INVOICED,
                CommissionStatusChoices.PAYABLE,
                CommissionStatusChoices.PAID,
            ]
        ).exists()

        # Out-of-order protection: if a refund/cancellation/chargeback already exists for this order,
        # delayed positive/capture events must NOT earn commission.
        if evt.event_type not in (
            PartnerCallbackEventTypeChoices.ORDER_REFUNDED,
            PartnerCallbackEventTypeChoices.ORDER_CANCELLED,
            PartnerCallbackEventTypeChoices.CHARGEBACK,
        ) and has_terminal_reversal:
            return CommissionLedger.objects.create(
                ledger_entry_id=f"com_{uuid.uuid4().hex[:14]}",
                attribution=attribution,
                partner_agreement=agreement,
                partner_event=evt,
                parent_entry=prior,
                partner_order_id=evt.partner_order_id,
                status=CommissionStatusChoices.REVERSED,
                currency=evt.currency,
                gross_amount_minor=evt.gross_amount_minor,
                eligible_base_minor=0,
                agreed_rate_bps=agreement.agreed_rate_bps,
                approved_fixed_fee_minor=0,
                adjustments_minor=0,
                commission_due_minor=0,
                rate_plan_version=agreement.agreement_version,
                reversal_reason=f"Out-of-order {evt.event_type} ignored after prior {prior.status} on {evt.partner_order_id}",
            )

        # Uncaptured payment authorization or unaccepted booking MUST NOT earn commission (COM-06, COM-07)
        if evt.event_type in (
            PartnerCallbackEventTypeChoices.PAYMENT_AUTHORIZED,
            PartnerCallbackEventTypeChoices.BOOKING_REQUESTED,
        ):
            entry = prior or CommissionLedger.objects.create(
                ledger_entry_id=f"com_{uuid.uuid4().hex[:14]}",
                attribution=attribution,
                partner_agreement=agreement,
                partner_event=evt,
                partner_order_id=evt.partner_order_id,
                status=CommissionStatusChoices.ATTRIBUTED,
                currency=evt.currency,
                gross_amount_minor=evt.gross_amount_minor,
                eligible_base_minor=0,
                agreed_rate_bps=agreement.agreed_rate_bps,
                approved_fixed_fee_minor=0,
                commission_due_minor=0,
                rate_plan_version=agreement.agreement_version,
            )
            return entry

        # Refund / cancellation reverses provisional or earned commission (FIN-03)
        if evt.event_type in (
            PartnerCallbackEventTypeChoices.ORDER_REFUNDED,
            PartnerCallbackEventTypeChoices.ORDER_CANCELLED,
        ):
            target_status = CommissionStatusChoices.REVERSED
            rev_entry = CommissionLedger.objects.create(
                ledger_entry_id=f"com_{uuid.uuid4().hex[:14]}",
                attribution=attribution,
                partner_agreement=agreement,
                partner_event=evt,
                parent_entry=prior,
                partner_order_id=evt.partner_order_id,
                status=target_status,
                currency=evt.currency,
                gross_amount_minor=evt.gross_amount_minor,
                eligible_base_minor=0,
                agreed_rate_bps=agreement.agreed_rate_bps,
                approved_fixed_fee_minor=0,
                adjustments_minor=prior.commission_due_minor if (prior and prior.commission_due_minor > 0) else 0,
                commission_due_minor=0,
                rate_plan_version=agreement.agreement_version,
                reversal_reason=f"{evt.event_type} event {evt.event_id}",
            )
            emit_search_outbox_event(
                'partner.order_reversed',
                aggregate_type='PartnerTransactionEvent',
                aggregate_id=evt.id,
                market_id=attribution.market_country,
                payload={'partner_order_id': evt.partner_order_id, 'reason': evt.event_type},
                idempotency_key=f"partner.order_reversed:{evt.id}",
            )
            emit_search_outbox_event(
                'commission.reversed',
                aggregate_type='CommissionLedger',
                aggregate_id=rev_entry.id,
                market_id=attribution.market_country,
                payload={'ledger_entry_id': rev_entry.ledger_entry_id, 'commission_due_minor': 0},
                idempotency_key=f"commission.reversed:{rev_entry.id}",
            )
            return rev_entry

        # Chargeback after payout creates an adjustment/recovery entry (FIN-04)
        if evt.event_type == PartnerCallbackEventTypeChoices.CHARGEBACK:
            prior_due = prior.commission_due_minor if (prior and prior.commission_due_minor > 0) else 0
            adj_entry = CommissionLedger.objects.create(
                ledger_entry_id=f"com_{uuid.uuid4().hex[:14]}",
                attribution=attribution,
                partner_agreement=agreement,
                partner_event=evt,
                parent_entry=prior,
                partner_order_id=evt.partner_order_id,
                status=CommissionStatusChoices.ADJUSTED,
                currency=evt.currency,
                gross_amount_minor=evt.gross_amount_minor,
                eligible_base_minor=0,
                agreed_rate_bps=agreement.agreed_rate_bps,
                approved_fixed_fee_minor=0,
                adjustments_minor=prior_due,
                commission_due_minor=-abs(prior_due) if prior_due > 0 else 0,
                rate_plan_version=agreement.agreement_version,
                reversal_reason=f"CHARGEBACK recovery for {evt.partner_order_id}",
            )
            emit_search_outbox_event(
                'commission.reversed',
                aggregate_type='CommissionLedger',
                aggregate_id=adj_entry.id,
                market_id=attribution.market_country,
                payload={'ledger_entry_id': adj_entry.ledger_entry_id, 'recovery_minor': adj_entry.commission_due_minor},
                idempotency_key=f"commission.chargeback:{adj_entry.id}",
            )
            return adj_entry

        # Authoritative confirmation/capture/fulfillment event
        if already_earned:
            return CommissionLedger.objects.create(
                ledger_entry_id=f"com_{uuid.uuid4().hex[:14]}",
                attribution=attribution,
                partner_agreement=agreement,
                partner_event=evt,
                parent_entry=prior,
                partner_order_id=evt.partner_order_id,
                status=CommissionStatusChoices.NOT_ELIGIBLE,
                currency=evt.currency,
                gross_amount_minor=evt.gross_amount_minor,
                eligible_base_minor=0,
                agreed_rate_bps=agreement.agreed_rate_bps,
                approved_fixed_fee_minor=0,
                commission_due_minor=0,
                rate_plan_version=agreement.agreement_version,
                reversal_reason=f"Duplicate confirmation {evt.event_type} for already-earned order {evt.partner_order_id}",
            )

        eligible_base, due_minor = calculate_commission_due_minor(
            agreement=agreement,
            gross_amount_minor=evt.gross_amount_minor,
            tax_amount_minor=evt.tax_amount_minor,
            delivery_amount_minor=evt.delivery_amount_minor,
            discount_amount_minor=evt.discount_amount_minor,
            refund_amount_minor=evt.refund_amount_minor,
            chargeback_amount_minor=evt.chargeback_amount_minor,
        )
        is_final_trigger = (
            evt.event_type == PartnerCallbackEventTypeChoices.ORDER_FULFILLED
            or (agreement.economic_trigger == EconomicTriggerChoices.VERIFIED_BOOKING and evt.event_type == PartnerCallbackEventTypeChoices.BOOKING_ACCEPTED)
            or (agreement.economic_trigger == EconomicTriggerChoices.NET_COMPLETED_SALE and evt.event_type == PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED)
        )
        target_status = (
            CommissionStatusChoices.EARNED
            if (is_final_trigger and due_minor > 0)
            else (CommissionStatusChoices.PROVISIONALLY_EARNED if due_minor > 0 else CommissionStatusChoices.NOT_ELIGIBLE)
        )
        ledger = CommissionLedger.objects.create(
            ledger_entry_id=f"com_{uuid.uuid4().hex[:14]}",
            attribution=attribution,
            partner_agreement=agreement,
            partner_event=evt,
            parent_entry=prior,
            partner_order_id=evt.partner_order_id,
            status=target_status,
            currency=evt.currency,
            gross_amount_minor=evt.gross_amount_minor,
            eligible_base_minor=eligible_base,
            agreed_rate_bps=agreement.agreed_rate_bps,
            approved_fixed_fee_minor=agreement.approved_fixed_fee_minor,
            commission_due_minor=due_minor,
            fx_source_currency=evt.currency if fx_applied_rate else '',
            fx_target_currency=agreement.currency if fx_applied_rate else '',
            fx_applied_rate=fx_applied_rate,
            rate_plan_version=agreement.agreement_version,
            psp_settlement_ref=evt.event_id,
        )
        attribution.status = ReferralAttributionStatusChoices.CONVERTED
        attribution.save(update_fields=['status', 'updated_at'])
        record_metric('partner_conversions')

        emit_search_outbox_event(
            'partner.order_confirmed',
            aggregate_type='PartnerTransactionEvent',
            aggregate_id=evt.id,
            market_id=attribution.market_country,
            payload={'partner_order_id': evt.partner_order_id, 'event_type': evt.event_type},
            idempotency_key=f"partner.order_confirmed:{evt.id}",
        )
        topic = 'commission.earned' if target_status == CommissionStatusChoices.EARNED else 'commission.provisional'
        emit_search_outbox_event(
            topic,
            aggregate_type='CommissionLedger',
            aggregate_id=ledger.id,
            market_id=attribution.market_country,
            payload={'ledger_entry_id': ledger.ledger_entry_id, 'commission_due_minor': due_minor, 'currency': ledger.currency},
            idempotency_key=f"{topic}:{ledger.id}",
        )
        return ledger

    @classmethod
    @transaction.atomic
    def transition_ledger_status(
        cls,
        entry: CommissionLedger,
        *,
        to_status: str,
        actor,
        psp_settlement_ref: str = '',
        reason: str = '',
    ) -> CommissionLedger:
        locked = CommissionLedger.objects.select_for_update().get(pk=entry.pk)
        if to_status not in COMMISSION_LEDGER_TRANSITIONS.get(locked.status, set()):
            raise DjangoValidationError(f"Invalid CommissionLedger transition {locked.status} -> {to_status}.")

        if to_status in (CommissionStatusChoices.INVOICED, CommissionStatusChoices.PAYABLE, CommissionStatusChoices.PAID):
            if not getattr(settings, 'SEARCH_COMMISSION_PAYOUT_ENABLED', False) and to_status == CommissionStatusChoices.PAID:
                raise DjangoValidationError("Commission payouts remain disabled until Finance and Legal approvals are enabled.")
            if locked.commission_due_minor <= 0:
                raise DjangoValidationError("Cannot invoice/pay a zero or negative commission entry.")

        locked.status = to_status
        if psp_settlement_ref:
            locked.psp_settlement_ref = psp_settlement_ref
        if reason:
            locked.reversal_reason = reason
        locked.save()
        record_audit_entry(
            event_type='search.commission_ledger.transitioned',
            action='search:commission.transition',
            resource_type='CommissionLedger',
            resource_id=locked.ledger_entry_id,
            actor_id=getattr(actor, 'id', None),
            metadata={'status': to_status, 'due_minor': locked.commission_due_minor, 'currency': locked.currency},
        )
        return locked

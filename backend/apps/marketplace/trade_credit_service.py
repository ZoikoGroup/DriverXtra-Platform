"""B2B Trade Credit, Credit Limits, Invoicing and Accounts Receivable Service.

Provides complete financial governance, Maker-Checker authorization, immutable credit ledger,
credit-based checkout integration, invoice generation, payment settlement, and PDF generation.
"""

import io
import logging
import uuid
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from apps.identity.approval_service import ApprovalService
from apps.marketplace.models import (
    B2BInvoice,
    CreditAccountStatusChoices,
    CreditLedgerEntry,
    CreditLedgerEntryTypeChoices,
    DealerCreditAccount,
    DealerOrganisationProfile,
    DealerOrganisationStatusChoices,
    ImmutableRecordError,
    InvoicePayment,
    InvoiceStatusChoices,
    Order,
    OrderStatusChoices,
    PaymentTermsChoices,
    PurchaseOrder,
)
from platform_core.audit.writer import record_audit_entry

logger = logging.getLogger(__name__)


class TradeCreditService:
    """Service layer governing dealer credit accounts, ledger, and B2B invoices."""

    # -------------------------------------------------------------------------
    # Helper & Identifier Utilities
    # -------------------------------------------------------------------------
    @staticmethod
    def generate_credit_account_number() -> str:
        date_str = timezone.now().strftime("%Y%m%d")
        suffix = uuid.uuid4().hex[:6].upper()
        return f"DX-CR-{date_str}-{suffix}"

    @staticmethod
    def generate_invoice_number() -> str:
        date_str = timezone.now().strftime("%Y%m%d")
        suffix = uuid.uuid4().hex[:6].upper()
        return f"DX-INV-{date_str}-{suffix}"

    @staticmethod
    def calculate_due_date(invoice_date: Any, payment_terms: str) -> Any:
        days_map = {
            PaymentTermsChoices.PREPAID: 0,
            PaymentTermsChoices.NET_15: 15,
            PaymentTermsChoices.NET_30: 30,
            PaymentTermsChoices.NET_60: 60,
        }
        days = days_map.get(payment_terms, 30)
        return invoice_date + timedelta(days=days)

    # -------------------------------------------------------------------------
    # Credit Account Lifecycle
    # -------------------------------------------------------------------------
    @classmethod
    def get_or_create_credit_account(
        cls,
        dealer_org: DealerOrganisationProfile,
        currency: str = "GBP",
    ) -> DealerCreditAccount:
        """Retrieves or provisions a credit account for a dealer organisation."""
        if dealer_org.status != DealerOrganisationStatusChoices.ACTIVE:
            raise ValidationError(
                "Only verified dealer organisations are eligible to hold a trade credit account."
            )

        account = DealerCreditAccount.objects.filter(dealer_organisation=dealer_org).first()
        if not account:
            account = DealerCreditAccount.objects.create(
                dealer_organisation=dealer_org,
                account_number=cls.generate_credit_account_number(),
                credit_limit=Decimal("0.00"),
                available_credit=Decimal("0.00"),
                reserved_credit=Decimal("0.00"),
                outstanding_balance=Decimal("0.00"),
                currency=currency.upper(),
                status=CreditAccountStatusChoices.PENDING_APPROVAL,
                payment_terms=PaymentTermsChoices.PREPAID,
            )
            record_audit_entry(
                event_type="b2b.trade_credit.account_created",
                action="b2b:trade_credit.create",
                resource_type="DealerCreditAccount",
                resource_id=str(account.id),
                actor_id=None,
                metadata={
                    "account_number": account.account_number,
                    "organisation_id": str(dealer_org.id),
                    "organisation_name": dealer_org.organisation.name,
                    "currency": account.currency,
                },
            )
        return account

    @classmethod
    def request_credit_limit(
        cls,
        dealer_org: DealerOrganisationProfile,
        requested_limit: Decimal,
        requested_terms: str,
        reason: str,
        requester: Any,
    ) -> DealerCreditAccount:
        """Submits a trade credit limit and payment terms request for Maker-Checker review."""
        if requested_limit <= Decimal("0.00"):
            raise ValidationError("Requested credit limit must be greater than zero.")

        if requested_terms not in [
            PaymentTermsChoices.NET_15,
            PaymentTermsChoices.NET_30,
            PaymentTermsChoices.NET_60,
        ]:
            raise ValidationError(
                f"Invalid payment terms '{requested_terms}'. Trade credit requires NET_15, NET_30, or NET_60."
            )

        # Ensure requester is verified member with manager role in dealer organisation
        is_member = requester.organisation_memberships.filter(
            organisation=dealer_org.organisation,
            role__in=["OWNER", "ADMIN"],
            is_active=True,
        ).exists() or ApprovalService.is_platform_admin(requester)

        if not is_member:
            raise ValidationError(
                "Only organisation managers (OWNER or ADMIN) can request trade credit."
            )

        account = cls.get_or_create_credit_account(dealer_org, currency=getattr(account, 'currency', 'GBP') if 'account' in locals() else 'GBP')

        if account.status == CreditAccountStatusChoices.CLOSED:
            raise ValidationError("Closed credit accounts cannot request credit limits.")

        account.requested_credit_limit = requested_limit
        account.requested_payment_terms = requested_terms
        account.request_reason = reason or ""
        account.status = CreditAccountStatusChoices.PENDING_APPROVAL

        # Integrate with Maker-Checker Approval Engine
        req = ApprovalService.create_request(
            requester=requester,
            action_type="B2B_TRADE_CREDIT_APPROVAL",
            target_type="DealerCreditAccount",
            target_id=str(account.id),
            amount=requested_limit,
            currency=account.currency,
            reason=f"Trade credit request of {requested_limit} {account.currency} ({requested_terms}) for {dealer_org.organisation.name}",
            payload={
                "account_id": str(account.id),
                "account_number": account.account_number,
                "organisation_id": str(dealer_org.id),
                "organisation_name": dealer_org.organisation.name,
                "requested_limit": str(requested_limit),
                "requested_terms": requested_terms,
                "request_reason": reason,
            },
        )
        account.approval_request = req
        account.save(update_fields=[
            "requested_credit_limit",
            "requested_payment_terms",
            "request_reason",
            "status",
            "approval_request",
            "updated_at",
        ])

        record_audit_entry(
            event_type="b2b.trade_credit.requested",
            action="b2b:trade_credit.request",
            resource_type="DealerCreditAccount",
            resource_id=str(account.id),
            actor_id=requester.id,
            metadata={
                "account_number": account.account_number,
                "requested_limit": str(requested_limit),
                "requested_terms": requested_terms,
                "approval_request_id": str(req.id) if req else None,
            },
        )
        return account

    @classmethod
    def approve_credit_limit(
        cls,
        account: DealerCreditAccount,
        approved_limit: Decimal,
        approved_terms: str,
        approver: Any,
        notes: str = "",
    ) -> DealerCreditAccount:
        """Approves dealer credit limit and payment terms with strict Maker-Checker enforcement."""
        if approved_limit <= Decimal("0.00"):
            raise ValidationError("Approved credit limit must be greater than zero.")

        if approved_terms not in [
            PaymentTermsChoices.NET_15,
            PaymentTermsChoices.NET_30,
            PaymentTermsChoices.NET_60,
        ]:
            raise ValidationError("Approved payment terms must be NET_15, NET_30, or NET_60.")

        # Maker-Checker Dual Authorization Rule:
        if account.approval_request and account.approval_request.requester_id == approver.id:
            raise ValidationError("Maker-checker violation: You cannot approve a credit request that you created.")

        # Organization segregation: Dealer organisation members cannot approve their own credit
        is_dealer_member = approver.organisation_memberships.filter(
            organisation=account.dealer_organisation.organisation
        ).exists()
        if is_dealer_member and not ApprovalService.is_platform_admin(approver):
            raise ValidationError(
                "Maker-checker violation: Dealer organisation members cannot approve trade credit for their own organisation."
            )

        # Approver must be Finance Officer or Admin
        is_staff_finance = (
            getattr(approver, "is_superuser", False)
            or ApprovalService.is_platform_admin(approver)
            or (hasattr(approver, "staff_role") and getattr(approver.staff_role, "code", "") == "FINANCE_OFFICER")
            or (hasattr(approver, "has_permission") and approver.has_permission("finance.payout"))
        )
        if not is_staff_finance:
            raise ValidationError("Only authorized Finance Officers or Administrators can approve trade credit.")

        with transaction.atomic():
            locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)
            previous_limit = locked_account.credit_limit
            limit_delta = approved_limit - previous_limit

            locked_account.credit_limit = approved_limit
            # Available credit increases by the delta
            locked_account.available_credit = max(Decimal("0.00"), locked_account.available_credit + limit_delta)
            locked_account.payment_terms = approved_terms
            locked_account.status = CreditAccountStatusChoices.ACTIVE
            locked_account.approved_by = approver
            locked_account.approved_at = timezone.now()
            locked_account.approval_notes = notes or ""
            locked_account.rejection_reason = ""
            locked_account.save(update_fields=[
                "credit_limit",
                "available_credit",
                "payment_terms",
                "status",
                "approved_by",
                "approved_at",
                "approval_notes",
                "rejection_reason",
                "updated_at",
            ])

            # Sync ApprovalRequest if attached
            if locked_account.approval_request and locked_account.approval_request.status == "PENDING":
                try:
                    ApprovalService.approve_request(
                        approval_request_id=locked_account.approval_request_id,
                        approver=approver,
                        notes=notes,
                    )
                except Exception as exc:
                    logger.warning("Could not sync ApprovalRequest %s: %s", locked_account.approval_request_id, exc)

            # Record immutable CreditLedgerEntry
            entry_type = (
                CreditLedgerEntryTypeChoices.LIMIT_APPROVED
                if previous_limit == Decimal("0.00")
                else CreditLedgerEntryTypeChoices.LIMIT_ADJUSTED
            )
            CreditLedgerEntry.objects.create(
                credit_account=locked_account,
                entry_type=entry_type,
                amount=approved_limit,
                balance_after=locked_account.available_credit,
                outstanding_after=locked_account.outstanding_balance,
                currency=locked_account.currency,
                actor=approver,
                reference=f"LIMIT-APPROVAL-{locked_account.account_number}",
                notes=f"Approved credit limit {approved_limit} {locked_account.currency} ({approved_terms}). {notes}".strip(),
            )

            record_audit_entry(
                event_type="b2b.trade_credit.approved",
                action="b2b:trade_credit.approve",
                resource_type="DealerCreditAccount",
                resource_id=str(locked_account.id),
                actor_id=approver.id,
                metadata={
                    "account_number": locked_account.account_number,
                    "previous_limit": str(previous_limit),
                    "approved_limit": str(approved_limit),
                    "available_credit": str(locked_account.available_credit),
                    "payment_terms": approved_terms,
                },
            )
            return locked_account

    @classmethod
    def reject_credit_limit(
        cls,
        account: DealerCreditAccount,
        rejection_reason: str,
        rejecter: Any,
    ) -> DealerCreditAccount:
        """Rejects a dealer credit request with mandatory reason and Maker-Checker enforcement."""
        if not rejection_reason or not rejection_reason.strip():
            raise ValidationError("A rejection reason is mandatory.")

        if account.approval_request and account.approval_request.requester_id == rejecter.id:
            raise ValidationError("Maker-checker violation: You cannot reject a credit request that you created.")

        with transaction.atomic():
            locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)
            locked_account.rejected_by = rejecter
            locked_account.rejected_at = timezone.now()
            locked_account.rejection_reason = rejection_reason.strip()
            # If account has no credit limit, remain in PENDING_APPROVAL or SUSPENDED
            if locked_account.credit_limit == Decimal("0.00"):
                locked_account.status = CreditAccountStatusChoices.PENDING_APPROVAL

            locked_account.save(update_fields=[
                "rejected_by",
                "rejected_at",
                "rejection_reason",
                "status",
                "updated_at",
            ])

            if locked_account.approval_request and locked_account.approval_request.status == "PENDING":
                try:
                    ApprovalService.reject_request(
                        approval_request_id=locked_account.approval_request_id,
                        reviewer=rejecter,
                        rejection_reason=rejection_reason.strip(),
                    )
                except Exception as exc:
                    logger.warning("Could not sync ApprovalRequest %s: %s", locked_account.approval_request_id, exc)

            record_audit_entry(
                event_type="b2b.trade_credit.rejected",
                action="b2b:trade_credit.reject",
                resource_type="DealerCreditAccount",
                resource_id=str(locked_account.id),
                actor_id=rejecter.id,
                metadata={
                    "account_number": locked_account.account_number,
                    "rejection_reason": rejection_reason.strip(),
                },
            )
            return locked_account

    @classmethod
    def suspend_credit_account(
        cls,
        account: DealerCreditAccount,
        actor: Any,
        reason: str,
    ) -> DealerCreditAccount:
        """Suspends trade credit account, preventing new credit-based checkouts."""
        with transaction.atomic():
            locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)
            locked_account.status = CreditAccountStatusChoices.SUSPENDED
            locked_account.save(update_fields=["status", "updated_at"])

            record_audit_entry(
                event_type="b2b.trade_credit.suspended",
                action="b2b:trade_credit.suspend",
                resource_type="DealerCreditAccount",
                resource_id=str(locked_account.id),
                actor_id=actor.id if actor else None,
                metadata={
                    "account_number": locked_account.account_number,
                    "reason": reason,
                },
            )
            return locked_account

    @classmethod
    def reactivate_credit_account(
        cls,
        account: DealerCreditAccount,
        actor: Any,
        reason: str,
    ) -> DealerCreditAccount:
        """Reactivates a suspended trade credit account."""
        with transaction.atomic():
            locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)
            if locked_account.credit_limit <= Decimal("0.00"):
                raise ValidationError("Cannot reactivate account with zero credit limit.")

            locked_account.status = CreditAccountStatusChoices.ACTIVE
            locked_account.save(update_fields=["status", "updated_at"])

            record_audit_entry(
                event_type="b2b.trade_credit.reactivated",
                action="b2b:trade_credit.reactivate",
                resource_type="DealerCreditAccount",
                resource_id=str(locked_account.id),
                actor_id=actor.id if actor else None,
                metadata={
                    "account_number": locked_account.account_number,
                    "reason": reason,
                },
            )
            return locked_account

    # -------------------------------------------------------------------------
    # Credit-Based Checkout Operations
    # -------------------------------------------------------------------------
    @classmethod
    def check_trade_credit_eligibility(
        cls,
        user: Any,
        organisation_id: Optional[str],
        amount: Decimal,
        currency: str = "GBP",
    ) -> Tuple[bool, str, Optional[DealerCreditAccount]]:
        """Verifies if dealer can check out using trade credit for the requested amount."""
        if not user or not user.is_authenticated:
            return False, "Authentication required.", None

        if not organisation_id:
            return False, "Trade credit requires an associated dealer organisation.", None

        dealer_org = DealerOrganisationProfile.objects.filter(
            Q(id=organisation_id) | Q(organisation_id=organisation_id)
        ).first()

        if not dealer_org or dealer_org.status != DealerOrganisationStatusChoices.ACTIVE:
            return False, "Organisation is not a verified dealer.", None

        # Check user membership
        is_member = user.organisation_memberships.filter(
            organisation=dealer_org.organisation,
            is_active=True,
        ).exists()
        if not is_member and not ApprovalService.is_platform_admin(user):
            return False, "You are not an authorized member of this dealer organisation.", None

        account = DealerCreditAccount.objects.filter(dealer_organisation=dealer_org).first()
        if not account:
            return False, "No trade credit account exists for this organisation.", None

        if account.status != CreditAccountStatusChoices.ACTIVE:
            return False, f"Trade credit account is {account.status.lower()} and unavailable for checkout.", account

        if account.payment_terms == PaymentTermsChoices.PREPAID:
            return False, "Trade credit payment terms are set to PREPAID. Invoice financing is not approved.", account

        if account.currency.upper() != currency.upper():
            return False, f"Currency mismatch: Credit account is {account.currency}, order is {currency}.", account

        if account.available_credit < amount:
            return (
                False,
                f"Insufficient trade credit. Required: {amount} {account.currency}, Available: {account.available_credit} {account.currency}.",
                account,
            )

        return True, "", account

    @classmethod
    def reserve_and_consume_credit_for_order(
        cls,
        account: DealerCreditAccount,
        order: Order,
        purchase_order: Optional[PurchaseOrder] = None,
        actor: Optional[Any] = None,
    ) -> Tuple[DealerCreditAccount, B2BInvoice]:
        """Atomically reserves and consumes trade credit, records ledger entries, and issues B2B invoice."""
        with transaction.atomic():
            locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)

            if locked_account.status != CreditAccountStatusChoices.ACTIVE:
                raise ValidationError(f"Credit account is {locked_account.status} and cannot be used for checkout.")

            if locked_account.available_credit < order.total_amount:
                raise ValidationError(
                    f"Insufficient available credit. Required: {order.total_amount} {locked_account.currency}, Available: {locked_account.available_credit} {locked_account.currency}."
                )

            # Prevent duplicate credit consumption for the same order
            existing_invoice = B2BInvoice.objects.filter(order=order).first()
            if existing_invoice:
                return locked_account, existing_invoice

            # 1. Reserve credit
            locked_account.available_credit -= order.total_amount
            locked_account.reserved_credit += order.total_amount
            locked_account.save(update_fields=["available_credit", "reserved_credit", "updated_at"])

            CreditLedgerEntry.objects.create(
                credit_account=locked_account,
                entry_type=CreditLedgerEntryTypeChoices.CREDIT_RESERVED,
                amount=order.total_amount,
                balance_after=locked_account.available_credit,
                outstanding_after=locked_account.outstanding_balance,
                currency=locked_account.currency,
                order=order,
                actor=actor,
                reference=f"RESERVE-{order.order_number}",
                notes=f"Credit reserved for checkout order {order.order_number}",
            )

            # 2. Consume credit into outstanding balance
            locked_account.reserved_credit = max(Decimal("0.00"), locked_account.reserved_credit - order.total_amount)
            locked_account.outstanding_balance += order.total_amount
            locked_account.save(update_fields=["reserved_credit", "outstanding_balance", "updated_at"])

            # 3. Generate B2B Invoice
            invoice_date = timezone.now()
            due_date = cls.calculate_due_date(invoice_date, locked_account.payment_terms)

            # Build item snapshots
            item_snapshots = []
            for item in order.items.all():
                item_snapshots.append({
                    "item_id": str(item.id),
                    "listing_id": str(item.listing_id) if item.listing_id else None,
                    "title": item.title,
                    "brand": getattr(item, "brand", ""),
                    "mpn": getattr(item, "mpn", ""),
                    "quantity": item.quantity,
                    "unit_price": str(item.unit_price),
                    "retail_unit_price": str(getattr(item, "retail_unit_price", item.unit_price)),
                    "discount_amount": str(getattr(item, "discount_amount", Decimal("0.00"))),
                    "pricing_tier": getattr(item, "pricing_tier", ""),
                    "tax_rate": str(getattr(item, "gst_rate", Decimal("0.00"))),
                    "tax_amount": str(item.tax_amount),
                    "total_amount": str(item.total_amount),
                })

            invoice = B2BInvoice.objects.create(
                invoice_number=cls.generate_invoice_number(),
                dealer_organisation=locked_account.dealer_organisation,
                credit_account=locked_account,
                order=order,
                purchase_order=purchase_order,
                invoice_date=invoice_date,
                due_date=due_date,
                payment_terms=locked_account.payment_terms,
                currency=order.currency,
                subtotal_amount=order.subtotal_taxable_amount,
                discount_amount=order.total_discount_amount,
                tax_amount=order.total_tax_amount,
                total_amount=order.total_amount,
                amount_paid=Decimal("0.00"),
                outstanding_amount=order.total_amount,
                status=InvoiceStatusChoices.ISSUED,
                billing_name=order.shipping_name or locked_account.dealer_organisation.organisation.name,
                billing_email=getattr(order.buyer, "email", ""),
                billing_phone=order.shipping_phone or "",
                billing_address_line1=order.shipping_address_line1 or "",
                billing_city=order.shipping_city or "",
                billing_state=order.shipping_state or "",
                billing_postal_code=order.shipping_postal_code or "",
                billing_country=order.shipping_country or "",
                billing_tax_id=getattr(locked_account.dealer_organisation, "tax_id", ""),
                tax_breakdown=order.tax_breakdown or {},
                item_snapshots=item_snapshots,
                notes=f"Generated from B2B marketplace order {order.order_number}",
            )

            # Record Credit Consumed ledger entry linked to invoice
            CreditLedgerEntry.objects.create(
                credit_account=locked_account,
                entry_type=CreditLedgerEntryTypeChoices.CREDIT_CONSUMED,
                amount=order.total_amount,
                balance_after=locked_account.available_credit,
                outstanding_after=locked_account.outstanding_balance,
                currency=locked_account.currency,
                order=order,
                invoice=invoice,
                actor=actor,
                reference=f"CONSUME-{invoice.invoice_number}",
                notes=f"Credit consumed into B2B invoice {invoice.invoice_number} ({locked_account.payment_terms})",
            )

            record_audit_entry(
                event_type="b2b.trade_credit.consumed",
                action="b2b:trade_credit.consume",
                resource_type="DealerCreditAccount",
                resource_id=str(locked_account.id),
                actor_id=actor.id if actor else None,
                metadata={
                    "account_number": locked_account.account_number,
                    "order_number": order.order_number,
                    "invoice_number": invoice.invoice_number,
                    "amount": str(order.total_amount),
                    "available_credit": str(locked_account.available_credit),
                    "outstanding_balance": str(locked_account.outstanding_balance),
                },
            )

            record_audit_entry(
                event_type="b2b.invoice.issued",
                action="b2b:invoice.issue",
                resource_type="B2BInvoice",
                resource_id=str(invoice.id),
                actor_id=actor.id if actor else None,
                metadata={
                    "invoice_number": invoice.invoice_number,
                    "order_number": order.order_number,
                    "total_amount": str(invoice.total_amount),
                    "due_date": invoice.due_date.isoformat(),
                    "payment_terms": invoice.payment_terms,
                },
            )

            return locked_account, invoice

    @classmethod
    def release_credit_for_cancelled_order(
        cls,
        order: Order,
        actor: Optional[Any] = None,
        reason: str = "",
    ) -> None:
        """Releases credit and cancels invoice when a trade-credit order is cancelled."""
        if order.payment_method != "TRADE_CREDIT":
            return

        with transaction.atomic():
            invoice = B2BInvoice.objects.select_for_update().filter(order=order).first()
            if not invoice or invoice.status == InvoiceStatusChoices.CANCELLED:
                return

            account = invoice.credit_account
            if not account:
                return

            locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)
            refund_amount = invoice.outstanding_amount

            # Cancel invoice
            invoice.status = InvoiceStatusChoices.CANCELLED
            invoice.outstanding_amount = Decimal("0.00")
            invoice.notes = f"{invoice.notes} | Cancelled: {reason}".strip()
            invoice.save(update_fields=["status", "outstanding_amount", "notes", "updated_at"])

            # Adjust credit balances
            locked_account.outstanding_balance = max(Decimal("0.00"), locked_account.outstanding_balance - refund_amount)
            locked_account.available_credit = min(locked_account.credit_limit, locked_account.available_credit + refund_amount)
            locked_account.save(update_fields=["outstanding_balance", "available_credit", "updated_at"])

            CreditLedgerEntry.objects.create(
                credit_account=locked_account,
                entry_type=CreditLedgerEntryTypeChoices.REFUND_ADJUSTMENT,
                amount=refund_amount,
                balance_after=locked_account.available_credit,
                outstanding_after=locked_account.outstanding_balance,
                currency=locked_account.currency,
                order=order,
                invoice=invoice,
                actor=actor,
                reference=f"CANCEL-{order.order_number}",
                notes=f"Credit restored due to cancellation of order {order.order_number}. {reason}".strip(),
            )

            record_audit_entry(
                event_type="b2b.trade_credit.refunded",
                action="b2b:trade_credit.refund",
                resource_type="DealerCreditAccount",
                resource_id=str(locked_account.id),
                actor_id=actor.id if actor else None,
                metadata={
                    "order_number": order.order_number,
                    "invoice_number": invoice.invoice_number,
                    "restored_amount": str(refund_amount),
                },
            )

    # -------------------------------------------------------------------------
    # Invoice Settlement & Payment Recording
    # -------------------------------------------------------------------------
    @classmethod
    def record_invoice_payment(
        cls,
        invoice: B2BInvoice,
        amount: Decimal,
        payment_method: str,
        payment_reference: str,
        actor: Any,
        notes: str = "",
    ) -> Tuple[B2BInvoice, InvoicePayment]:
        """Records a full or partial payment against an invoice and updates available credit."""
        if amount <= Decimal("0.00"):
            raise ValidationError("Payment amount must be greater than zero.")

        if not payment_reference or not payment_reference.strip():
            raise ValidationError("A payment reference or transaction receipt ID is required.")

        with transaction.atomic():
            locked_invoice = B2BInvoice.objects.select_for_update().get(id=invoice.id)

            if locked_invoice.status in [InvoiceStatusChoices.PAID, InvoiceStatusChoices.CANCELLED]:
                raise ValidationError(f"Cannot record payment for invoice with status '{locked_invoice.status}'.")

            if amount > locked_invoice.outstanding_amount:
                raise ValidationError(
                    f"Payment amount ({amount} {locked_invoice.currency}) exceeds outstanding invoice balance ({locked_invoice.outstanding_amount} {locked_invoice.currency})."
                )

            payment = InvoicePayment.objects.create(
                invoice=locked_invoice,
                amount=amount,
                currency=locked_invoice.currency,
                payment_method=payment_method or "BANK_TRANSFER",
                payment_reference=payment_reference.strip(),
                paid_at=timezone.now(),
                recorded_by=actor,
                notes=notes or "",
            )

            locked_invoice.amount_paid += amount
            locked_invoice.outstanding_amount -= amount

            if locked_invoice.outstanding_amount == Decimal("0.00"):
                locked_invoice.status = InvoiceStatusChoices.PAID
                locked_invoice.paid_at = timezone.now()
            else:
                locked_invoice.status = InvoiceStatusChoices.PARTIALLY_PAID

            locked_invoice.save(update_fields=[
                "amount_paid",
                "outstanding_amount",
                "status",
                "paid_at",
                "updated_at",
            ])

            # Update credit account and restore available credit
            account = locked_invoice.credit_account
            if account:
                locked_account = DealerCreditAccount.objects.select_for_update().get(id=account.id)
                locked_account.outstanding_balance = max(Decimal("0.00"), locked_account.outstanding_balance - amount)
                locked_account.available_credit = min(locked_account.credit_limit, locked_account.available_credit + amount)
                locked_account.save(update_fields=["outstanding_balance", "available_credit", "updated_at"])

                CreditLedgerEntry.objects.create(
                    credit_account=locked_account,
                    entry_type=CreditLedgerEntryTypeChoices.PAYMENT_RECEIVED,
                    amount=amount,
                    balance_after=locked_account.available_credit,
                    outstanding_after=locked_account.outstanding_balance,
                    currency=locked_account.currency,
                    invoice=locked_invoice,
                    actor=actor,
                    reference=f"PAY-{payment.payment_reference}",
                    notes=f"Payment received ({payment.payment_method}): {payment.payment_reference}. {notes}".strip(),
                )

            record_audit_entry(
                event_type="b2b.invoice.payment_recorded",
                action="b2b:invoice.payment",
                resource_type="B2BInvoice",
                resource_id=str(locked_invoice.id),
                actor_id=actor.id if actor else None,
                metadata={
                    "invoice_number": locked_invoice.invoice_number,
                    "payment_id": str(payment.id),
                    "amount": str(amount),
                    "remaining_outstanding": str(locked_invoice.outstanding_amount),
                    "invoice_status": locked_invoice.status,
                },
            )
            return locked_invoice, payment

    # -------------------------------------------------------------------------
    # Accounts Receivable & Aging Calculations
    # -------------------------------------------------------------------------
    @classmethod
    def get_accounts_receivable_metrics(
        cls,
        dealer_org_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Calculates accounts receivable totals, credit utilisation, and aging buckets."""
        now = timezone.now()
        base_qs = B2BInvoice.objects.exclude(status=InvoiceStatusChoices.CANCELLED)
        if dealer_org_id:
            base_qs = base_qs.filter(dealer_organisation_id=dealer_org_id)

        # Update overdue status for invoices that passed due date and have outstanding balance
        overdue_invoices = base_qs.filter(
            status__in=[InvoiceStatusChoices.ISSUED, InvoiceStatusChoices.PARTIALLY_PAID],
            due_date__lt=now,
        )
        if overdue_invoices.exists():
            overdue_invoices.update(status=InvoiceStatusChoices.OVERDUE)

        total_invoices = base_qs.count()
        total_receivables = base_qs.exclude(status=InvoiceStatusChoices.PAID).aggregate(
            total=Sum("outstanding_amount")
        )["total"] or Decimal("0.00")

        total_paid = base_qs.aggregate(total=Sum("amount_paid"))["total"] or Decimal("0.00")

        total_overdue = base_qs.filter(status=InvoiceStatusChoices.OVERDUE).aggregate(
            total=Sum("outstanding_amount")
        )["total"] or Decimal("0.00")

        partially_paid_count = base_qs.filter(status=InvoiceStatusChoices.PARTIALLY_PAID).count()
        paid_count = base_qs.filter(status=InvoiceStatusChoices.PAID).count()
        overdue_count = base_qs.filter(status=InvoiceStatusChoices.OVERDUE).count()

        # Aging breakdown of outstanding receivables
        aging = {
            "current": Decimal("0.00"),    # Not yet due
            "days_1_30": Decimal("0.00"),  # 1-30 days past due
            "days_31_60": Decimal("0.00"), # 31-60 days past due
            "days_61_90": Decimal("0.00"), # 61-90 days past due
            "days_over_90": Decimal("0.00"), # >90 days past due
        }

        unpaid_invoices = base_qs.exclude(status=InvoiceStatusChoices.PAID).only(
            "due_date", "outstanding_amount"
        )
        for inv in unpaid_invoices:
            if inv.due_date >= now:
                aging["current"] += inv.outstanding_amount
            else:
                days_over = (now - inv.due_date).days
                if days_over <= 30:
                    aging["days_1_30"] += inv.outstanding_amount
                elif days_over <= 60:
                    aging["days_31_60"] += inv.outstanding_amount
                elif days_over <= 90:
                    aging["days_61_90"] += inv.outstanding_amount
                else:
                    aging["days_over_90"] += inv.outstanding_amount

        # Credit Accounts Aggregation
        acct_qs = DealerCreditAccount.objects.all()
        if dealer_org_id:
            acct_qs = acct_qs.filter(dealer_organisation_id=dealer_org_id)

        active_accounts_count = acct_qs.filter(status=CreditAccountStatusChoices.ACTIVE).count()
        total_credit_limit = acct_qs.aggregate(total=Sum("credit_limit"))["total"] or Decimal("0.00")
        total_available_credit = acct_qs.aggregate(total=Sum("available_credit"))["total"] or Decimal("0.00")
        total_credit_outstanding = acct_qs.aggregate(total=Sum("outstanding_balance"))["total"] or Decimal("0.00")

        utilisation_pct = (
            round((total_credit_outstanding / total_credit_limit) * Decimal("100.00"), 2)
            if total_credit_limit > Decimal("0.00")
            else Decimal("0.00")
        )

        return {
            "total_receivables": str(total_receivables),
            "total_paid": str(total_paid),
            "total_overdue": str(total_overdue),
            "total_invoices_count": total_invoices,
            "paid_invoices_count": paid_count,
            "partially_paid_invoices_count": partially_paid_count,
            "overdue_invoices_count": overdue_count,
            "active_credit_accounts_count": active_accounts_count,
            "total_credit_limit": str(total_credit_limit),
            "total_available_credit": str(total_available_credit),
            "total_credit_outstanding": str(total_credit_outstanding),
            "credit_utilisation_percentage": str(utilisation_pct),
            "aging": {k: str(v) for k, v in aging.items()},
        }

    # -------------------------------------------------------------------------
    # Professional Invoice PDF Generation (ReportLab)
    # -------------------------------------------------------------------------
    @classmethod
    def generate_invoice_pdf(cls, invoice: B2BInvoice) -> bytes:
        """Generates a professional, high-resolution B2B Tax Invoice PDF document."""
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.platypus import (
            HRFlowable,
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=36,
            rightMargin=36,
            topMargin=36,
            bottomMargin=36,
        )

        styles = getSampleStyleSheet()

        title_style = ParagraphStyle(
            "InvoiceTitle",
            parent=styles["Heading1"],
            fontName="Helvetica-Bold",
            fontSize=18,
            leading=22,
            textColor=colors.HexColor("#0F172A"),
        )
        badge_style = ParagraphStyle(
            "InvoiceBadge",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=10,
            leading=14,
            textColor=colors.HexColor("#1E3A8A"),
        )
        meta_label = ParagraphStyle(
            "MetaLabel",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=9,
            leading=12,
            textColor=colors.HexColor("#475569"),
        )
        meta_val = ParagraphStyle(
            "MetaVal",
            parent=styles["Normal"],
            fontName="Helvetica",
            fontSize=9,
            leading=12,
            textColor=colors.HexColor("#0F172A"),
        )
        col_hdr = ParagraphStyle(
            "ColHdr",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=8,
            leading=10,
            textColor=colors.HexColor("#FFFFFF"),
        )
        cell_text = ParagraphStyle(
            "CellText",
            parent=styles["Normal"],
            fontName="Helvetica",
            fontSize=8,
            leading=10,
            textColor=colors.HexColor("#1E293B"),
        )
        cell_bold = ParagraphStyle(
            "CellBold",
            parent=styles["Normal"],
            fontName="Helvetica-Bold",
            fontSize=8,
            leading=10,
            textColor=colors.HexColor("#0F172A"),
        )

        elements = []

        # 1. Header with DriverXtra Branding & Document Title
        header_data = [
            [
                Paragraph("<b>DRIVERXTRA B2B PLATFORM</b><br/><font size=8 color='#64748B'>Commercial Trade & Dealer Financing</font>", title_style),
                Paragraph(f"<b>TAX INVOICE</b><br/><font size=10 color='#2563EB'>{invoice.invoice_number}</font>", badge_style),
            ]
        ]
        header_table = Table(header_data, colWidths=[340, 180])
        header_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ]))
        elements.append(header_table)
        elements.append(Spacer(1, 10))
        elements.append(HRFlowable(width="100%", thickness=1.5, color=colors.HexColor("#2563EB"), spaceBefore=2, spaceAfter=12))

        # 2. Metadata: Invoice Details & Dealer Billing Details
        po_ref = invoice.purchase_order.po_number if invoice.purchase_order else "N/A"
        ord_ref = invoice.order.order_number if invoice.order else "N/A"
        due_str = invoice.due_date.strftime("%d %b %Y") if invoice.due_date else "Immediate"
        inv_date_str = invoice.invoice_date.strftime("%d %b %Y") if invoice.invoice_date else "N/A"

        meta_grid = [
            [
                Paragraph("<b>Billed To:</b>", meta_label),
                Paragraph("<b>Invoice Details:</b>", meta_label),
            ],
            [
                Paragraph(f"<b>{invoice.dealer_organisation.organisation.name}</b><br/>"
                          f"{invoice.billing_address_line1 or ''}<br/>"
                          f"{invoice.billing_city or ''} {invoice.billing_postal_code or ''}<br/>"
                          f"Tax / VAT ID: {invoice.billing_tax_id or 'N/A'}<br/>"
                          f"Contact: {invoice.billing_phone or invoice.billing_email or 'N/A'}", meta_val),
                Paragraph(f"Invoice Date: <b>{inv_date_str}</b><br/>"
                          f"Payment Due: <b>{due_str}</b><br/>"
                          f"Payment Terms: <b>{invoice.payment_terms}</b><br/>"
                          f"Order Reference: <b>{ord_ref}</b><br/>"
                          f"PO Reference: <b>{po_ref}</b><br/>"
                          f"Status: <b>{invoice.status}</b>", meta_val),
            ],
        ]
        meta_table = Table(meta_grid, colWidths=[280, 240])
        meta_table.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        elements.append(meta_table)
        elements.append(Spacer(1, 15))

        # 3. Line Items Table
        items_data = [
            [
                Paragraph("<b>#</b>", col_hdr),
                Paragraph("<b>Description</b>", col_hdr),
                Paragraph("<b>Qty</b>", col_hdr),
                Paragraph("<b>Unit Price</b>", col_hdr),
                Paragraph("<b>Discount</b>", col_hdr),
                Paragraph("<b>Tax</b>", col_hdr),
                Paragraph("<b>Total Amount</b>", col_hdr),
            ]
        ]

        items_list = invoice.item_snapshots if isinstance(invoice.item_snapshots, list) else []
        for idx, itm in enumerate(items_list, 1):
            title = itm.get("title", "Product Item")
            mpn = itm.get("mpn", "")
            desc = f"<b>{title}</b>" + (f"<br/><font size=7 color='#64748B'>MPN: {mpn}</font>" if mpn else "")
            items_data.append([
                Paragraph(str(idx), cell_text),
                Paragraph(desc, cell_text),
                Paragraph(str(itm.get("quantity", 1)), cell_text),
                Paragraph(f"{itm.get('unit_price', '0.00')} {invoice.currency}", cell_text),
                Paragraph(f"{itm.get('discount_amount', '0.00')} {invoice.currency}", cell_text),
                Paragraph(f"{itm.get('tax_amount', '0.00')} {invoice.currency}", cell_text),
                Paragraph(f"<b>{itm.get('total_amount', '0.00')} {invoice.currency}</b>", cell_bold),
            ])

        if len(items_data) == 1:
            items_data.append([
                Paragraph("1", cell_text),
                Paragraph(f"Commercial Order Items ({ord_ref})", cell_text),
                Paragraph("1", cell_text),
                Paragraph(f"{invoice.subtotal_amount} {invoice.currency}", cell_text),
                Paragraph(f"{invoice.discount_amount} {invoice.currency}", cell_text),
                Paragraph(f"{invoice.tax_amount} {invoice.currency}", cell_text),
                Paragraph(f"<b>{invoice.total_amount} {invoice.currency}</b>", cell_bold),
            ])

        items_table = Table(items_data, colWidths=[25, 185, 35, 75, 60, 65, 75])
        items_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1E3A8A")),
            ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("INNERGRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E2E8F0")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        elements.append(items_table)
        elements.append(Spacer(1, 12))

        # 4. Totals & Settlement Summary
        totals_data = [
            [Paragraph("Subtotal (Taxable):", meta_label), Paragraph(f"{invoice.subtotal_amount} {invoice.currency}", cell_bold)],
            [Paragraph("Dealer Discounts:", meta_label), Paragraph(f"-{invoice.discount_amount} {invoice.currency}", cell_text)],
            [Paragraph("Statutory Tax (VAT/GST):", meta_label), Paragraph(f"+{invoice.tax_amount} {invoice.currency}", cell_text)],
            [Paragraph("<b>Grand Total:</b>", meta_label), Paragraph(f"<b>{invoice.total_amount} {invoice.currency}</b>", cell_bold)],
            [Paragraph("<b>Amount Paid:</b>", meta_label), Paragraph(f"<b>-{invoice.amount_paid} {invoice.currency}</b>", cell_text)],
            [Paragraph("<b>Outstanding Balance:</b>", meta_label), Paragraph(f"<b>{invoice.outstanding_amount} {invoice.currency}</b>", badge_style)],
        ]
        totals_table = Table(totals_data, colWidths=[380, 140])
        totals_table.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LINEBELOW", (0, 3), (1, 3), 1, colors.HexColor("#1E3A8A")),
            ("BACKGROUND", (0, 5), (1, 5), colors.HexColor("#EFF6FF")),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        elements.append(totals_table)
        elements.append(Spacer(1, 15))

        # 5. Payment Remittance Instructions & Footer
        remit_data = [
            [
                Paragraph("<b>Payment Instructions:</b><br/>"
                          f"Payment Terms: <b>{invoice.payment_terms}</b> | Due: <b>{due_str}</b><br/>"
                          "Please remit bank transfers quoting invoice number <b>" + invoice.invoice_number + "</b>.<br/>"
                          "Account Name: <b>DriverXtra Trade Services Ltd</b> | Sort Code: <b>40-02-50</b> | Account No: <b>81927364</b>", meta_val),
            ]
        ]
        remit_table = Table(remit_data, colWidths=[520])
        remit_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F1F5F9")),
            ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ("TOPPADDING", (0, 0), (-1, -1), 8),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ]))
        elements.append(remit_table)
        elements.append(Spacer(1, 10))
        elements.append(Paragraph("<font size=7 color='#94A3B8'>DriverXtra Automotive Marketplace Ltd. Registered in England & Wales. This document is a computer-generated tax invoice.</font>", styles["Normal"]))

        doc.build(elements)
        buffer.seek(0)
        return buffer.getvalue()

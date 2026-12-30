import io
import uuid
import logging
from decimal import Decimal
from typing import Optional, Dict, Any, List, Tuple, Union

from django.db import transaction, models
from django.utils import timezone
from django.core.exceptions import ValidationError, PermissionDenied
from django.conf import settings

from apps.identity.models import User, RoleChoices
from apps.identity.approval_service import ApprovalService
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
)
from apps.marketplace.models import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderStatusChoices,
    PurchaseOrderItemTypeChoices,
    SparePartListing,
    VehicleListing,
    VehicleListingAvailabilityChoices,
    ListingStatusChoices,
    Order,
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    StockMovementReasonChoices,
)
from apps.marketplace.b2b_pricing_service import (
    DealerPricingService,
    DealerEligibilityError,
    MinimumOrderQuantityError,
)
from apps.marketplace.pricing import (
    calculate_item_tax_breakdown,
    get_required_currency_for_country,
    PriceCalculationError,
)
from apps.marketplace.tax import quantize_currency
from apps.marketplace.views import adjust_stock
from apps.marketplace.services import record_audit_entry

logger = logging.getLogger(__name__)


class PurchaseOrderServiceError(Exception):
    """Base exception for Purchase Order service operations."""
    pass


class PurchaseOrderService:
    """
    Authoritative service governing the B2B Purchase Order (PO) lifecycle:
    creation, draft editing, dynamic dealer pricing, MOQ enforcement,
    dual-authorisation (Maker-Checker) approval, marketplace order conversion,
    and PDF generation.
    """

    # -------------------------------------------------------------------------
    # 1. Authorisation & Dealer Eligibility
    # -------------------------------------------------------------------------

    @classmethod
    def get_user_organisation_role(cls, user: User, organisation: Organisation) -> Optional[str]:
        if not user or not user.is_authenticated:
            return None
        membership = organisation.memberships.filter(user=user, is_active=True).first()
        return membership.role if membership else None

    @classmethod
    def is_organisation_manager(cls, user: User, organisation: Organisation) -> bool:
        if not user or not user.is_authenticated:
            return False
        if user.is_superuser or getattr(user, 'role', '') in ('ADMIN', 'MARKETPLACE_ADMIN'):
            return True
        role = cls.get_user_organisation_role(user, organisation)
        return role in (OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN)

    @classmethod
    def validate_dealer_access(
        cls,
        user: User,
        organisation: Organisation,
    ) -> Tuple[bool, Optional[str]]:
        """
        Validates that:
        1. The user is an active member of the dealer organisation.
        2. The organisation has verified, active dealer standing.
        """
        is_eligible, reason, target_org, profile, tier = DealerPricingService.evaluate_dealer_eligibility(
            user=user,
            organisation_id=organisation,
        )
        if not is_eligible:
            return False, reason or "Organisation is not eligible for dealer operations."
        return True, None

    # -------------------------------------------------------------------------
    # 2. Purchase Order Creation & Draft Operations
    # -------------------------------------------------------------------------

    @classmethod
    def create_purchase_order(
        cls,
        user: User,
        organisation: Organisation,
        notes: str = '',
        currency: Optional[str] = None,
    ) -> PurchaseOrder:
        """Creates a new Purchase Order in DRAFT status."""
        can_proceed, reason = cls.validate_dealer_access(user, organisation)
        if not can_proceed:
            raise ValidationError(reason)

        target_currency = (
            currency
            or getattr(organisation, 'default_currency', None)
            or ('INR' if organisation.country == 'IN' else 'GBP')
        ).upper()

        po_number = f"DX-PO-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

        with transaction.atomic():
            po = PurchaseOrder.objects.create(
                po_number=po_number,
                organisation=organisation,
                created_by=user,
                status=PurchaseOrderStatusChoices.DRAFT,
                currency=target_currency,
                notes=notes or '',
                subtotal_amount=Decimal('0.00'),
                tax_amount=Decimal('0.00'),
                total_amount=Decimal('0.00'),
                total_discount_amount=Decimal('0.00'),
            )

            record_audit_entry(
                event_type="b2b.purchase_order.created",
                action="b2b:purchase_order.create",
                resource_type="PurchaseOrder",
                resource_id=str(po.id),
                actor_id=user.id,
                metadata={
                    "po_number": po.po_number,
                    "organisation_id": str(organisation.id),
                    "organisation_name": organisation.name,
                    "currency": target_currency,
                },
            )

        return po

    @classmethod
    def recalculate_po_totals(cls, po: PurchaseOrder) -> PurchaseOrder:
        """
        Recalculates aggregate subtotal, taxes, discounts, and total amount
        across all items in the Purchase Order.
        """
        items = po.items.all()
        subtotal = sum((item.subtotal_amount for item in items), Decimal('0.00'))
        tax = sum((item.tax_amount for item in items), Decimal('0.00'))
        total = sum((item.total_amount for item in items), Decimal('0.00'))
        total_discount = sum((item.discount_amount * item.quantity for item in items), Decimal('0.00'))

        po.subtotal_amount = quantize_currency(subtotal)
        po.tax_amount = quantize_currency(tax)
        po.total_amount = quantize_currency(total)
        po.total_discount_amount = quantize_currency(total_discount)
        po.save(update_fields=['subtotal_amount', 'tax_amount', 'total_amount', 'total_discount_amount', 'updated_at'])
        return po

    @classmethod
    def add_or_update_item(
        cls,
        po: PurchaseOrder,
        user: User,
        quantity: int,
        part_listing: Optional[SparePartListing] = None,
        vehicle_listing: Optional[VehicleListing] = None,
    ) -> PurchaseOrderItem:
        """
        Adds or updates a line item in a DRAFT Purchase Order.
        Enforces dealer pricing, MOQ, positive quantity, and live availability.
        """
        if po.status != PurchaseOrderStatusChoices.DRAFT:
            raise ValidationError(f"Cannot modify Purchase Order in status '{po.status}'. Only DRAFT POs can be edited.")

        if not cls.is_organisation_manager(user, po.organisation) and po.created_by_id != user.id:
            raise PermissionDenied("You do not have permission to modify this purchase order.")

        if quantity <= 0:
            raise ValidationError("Quantity must be a positive integer.")

        if not part_listing and not vehicle_listing:
            raise ValidationError("Either a spare-part listing or a vehicle listing must be specified.")
        if part_listing and vehicle_listing:
            raise ValidationError("A line item cannot link to both a vehicle and a spare part.")

        listing = part_listing or vehicle_listing
        item_type = PurchaseOrderItemTypeChoices.PART if part_listing else PurchaseOrderItemTypeChoices.VEHICLE

        # Availability check
        if getattr(listing, 'status', None) not in (ListingStatusChoices.APPROVED, 'AVAILABLE') or not getattr(listing, 'is_active', True):
            raise ValidationError(f"Listing '{getattr(listing, 'title', getattr(listing, 'name', 'Item'))}' is not currently available for purchase.")

        available_stock = getattr(listing, 'stock_quantity', None)
        if available_stock is None and isinstance(listing, VehicleListing):
            is_vehicle_available = (
                listing.status == ListingStatusChoices.APPROVED
                and listing.availability_status == VehicleListingAvailabilityChoices.AVAILABLE
            )
            available_stock = 1 if is_vehicle_available else 0

        if available_stock is not None and available_stock < quantity:
            raise ValidationError(
                f"Requested quantity ({quantity}) exceeds available inventory stock ({available_stock})."
            )

        # Authoritative dealer pricing & volume discounts
        pricing = DealerPricingService.calculate_item_price(
            listing=listing,
            quantity=quantity,
            user=po.created_by,
            organisation_id=po.organisation,
            destination_currency=po.currency,
            destination_country=po.organisation.country,
        )

        # MOQ validation
        if not pricing.get("moq_satisfied", True) or quantity < pricing.get("minimum_order_quantity", 1):
            min_q = pricing.get("minimum_order_quantity", 1)
            raise ValidationError(
                f"Minimum Order Quantity (MOQ) requirement not met for '{getattr(listing, 'title', getattr(listing, 'name', 'Item'))}'. "
                f"Required MOQ is {min_q}, requested: {quantity}."
            )

        dealer_unit_price = pricing["dealer_unit_price"]
        retail_unit_price = pricing["retail_unit_price"]
        discount_amount = pricing["discount_amount_per_unit"]

        # Tax calculation
        tax_calc = calculate_item_tax_breakdown(
            unit_price=dealer_unit_price,
            quantity=quantity,
            listing=listing,
            country_code=po.organisation.country,
        )

        title = getattr(listing, 'title', getattr(listing, 'name', 'Product'))
        sku_or_mpn = getattr(listing, 'mpn', getattr(listing, 'sku', getattr(listing, 'vin', '')))

        with transaction.atomic():
            item, created = PurchaseOrderItem.objects.get_or_create(
                purchase_order=po,
                part_listing=part_listing,
                vehicle_listing=vehicle_listing,
                defaults={
                    'item_type': item_type,
                    'title': title,
                    'sku_or_mpn': sku_or_mpn or '',
                    'quantity': quantity,
                    'retail_unit_price': retail_unit_price,
                    'unit_price': dealer_unit_price,
                    'discount_amount': discount_amount,
                    'subtotal_amount': tax_calc["taxable_amount"],
                    'tax_rate': tax_calc.get("gst_rate", Decimal('0.00')),
                    'tax_amount': tax_calc["tax_amount"],
                    'total_amount': tax_calc["total_amount"],
                    'pricing_tier': pricing.get("applied_tier_name") or '',
                    'pricing_rule_snapshot': {
                        "rule_id": pricing.get("applied_rule_id"),
                        "rule_name": pricing.get("applied_rule_name"),
                        "precedence_level": pricing.get("precedence_level"),
                        "discount_percentage": str(pricing.get("discount_percentage", "0.00")),
                    },
                },
            )

            if not created:
                item.quantity = quantity
                item.title = title
                item.sku_or_mpn = sku_or_mpn or ''
                item.retail_unit_price = retail_unit_price
                item.unit_price = dealer_unit_price
                item.discount_amount = discount_amount
                item.subtotal_amount = tax_calc["taxable_amount"]
                item.tax_rate = tax_calc.get("gst_rate", Decimal('0.00'))
                item.tax_amount = tax_calc["tax_amount"]
                item.total_amount = tax_calc["total_amount"]
                item.pricing_tier = pricing.get("applied_tier_name") or ''
                item.pricing_rule_snapshot = {
                    "rule_id": pricing.get("applied_rule_id"),
                    "rule_name": pricing.get("applied_rule_name"),
                    "precedence_level": pricing.get("precedence_level"),
                    "discount_percentage": str(pricing.get("discount_percentage", "0.00")),
                }
                item.save()

            cls.recalculate_po_totals(po)

        return item

    @classmethod
    def remove_item(cls, po: PurchaseOrder, item_id: Any, user: User) -> None:
        """Removes a line item from a DRAFT Purchase Order."""
        if po.status != PurchaseOrderStatusChoices.DRAFT:
            raise ValidationError(f"Cannot remove items from Purchase Order in status '{po.status}'.")

        if not cls.is_organisation_manager(user, po.organisation) and po.created_by_id != user.id:
            raise PermissionDenied("You do not have permission to modify this purchase order.")

        with transaction.atomic():
            item = po.items.filter(id=item_id).first()
            if not item:
                raise ValidationError("Line item not found in this purchase order.")
            item.delete()
            cls.recalculate_po_totals(po)

    # -------------------------------------------------------------------------
    # 3. Lifecycle Transitions & Maker-Checker Approvals
    # -------------------------------------------------------------------------

    @classmethod
    def submit_purchase_order(cls, po: PurchaseOrder, user: User) -> PurchaseOrder:
        """
        Submits a DRAFT Purchase Order for managerial review.
        Validates non-empty items, live stock availability, and MOQ.
        Provisions a Maker-Checker approval request if required by policy.
        """
        if po.status != PurchaseOrderStatusChoices.DRAFT:
            raise ValidationError(f"Cannot submit Purchase Order in status '{po.status}'. Must be DRAFT.")

        if not cls.is_organisation_manager(user, po.organisation) and po.created_by_id != user.id:
            raise PermissionDenied("You do not have permission to submit this purchase order.")

        if not po.items.exists():
            raise ValidationError("Cannot submit an empty Purchase Order. Please add at least one item.")

        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(id=po.id)

            # Re-validate all items and live stock
            for item in po.items.select_related('part_listing', 'vehicle_listing'):
                listing = item.part_listing or item.vehicle_listing
                if not listing or getattr(listing, 'status', None) not in (ListingStatusChoices.APPROVED, 'AVAILABLE', 'ACTIVE') or not getattr(listing, 'is_active', True):
                    raise ValidationError(f"Item '{item.title}' is no longer available.")
                stock = getattr(listing, 'stock_quantity', 1)
                if stock < item.quantity:
                    raise ValidationError(
                        f"Item '{item.title}' has insufficient stock (Requested: {item.quantity}, Available: {stock})."
                    )

            cls.recalculate_po_totals(po)

            po.status = PurchaseOrderStatusChoices.SUBMITTED
            po.submitted_at = timezone.now()

            # Provision Maker-Checker Approval Request if high-value or required
            if ApprovalService.is_approval_required(
                action_type="B2B_PURCHASE_ORDER_APPROVAL",
                amount=po.total_amount,
                currency=po.currency,
            ):
                req = ApprovalService.create_request(
                    requester=po.created_by or user,
                    action_type="B2B_PURCHASE_ORDER_APPROVAL",
                    target_type="PurchaseOrder",
                    target_id=str(po.id),
                    amount=po.total_amount,
                    currency=po.currency,
                    reason=f"High-value B2B Purchase Order {po.po_number}",
                    payload={
                        "po_number": po.po_number,
                        "organisation_id": str(po.organisation_id),
                        "total_amount": str(po.total_amount),
                    },
                )
                po.approval_request = req

            po.save(update_fields=['status', 'submitted_at', 'approval_request', 'updated_at'])

            record_audit_entry(
                event_type="b2b.purchase_order.submitted",
                action="b2b:purchase_order.submit",
                resource_type="PurchaseOrder",
                resource_id=str(po.id),
                actor_id=user.id,
                metadata={
                    "po_number": po.po_number,
                    "organisation_id": str(po.organisation_id),
                    "total_amount": str(po.total_amount),
                    "currency": po.currency,
                },
            )

        return po

    @classmethod
    def approve_purchase_order(
        cls,
        po: PurchaseOrder,
        approver: User,
        notes: str = '',
    ) -> PurchaseOrder:
        """
        Approves a SUBMITTED Purchase Order.
        Strictly enforces Maker-Checker: the user who created the PO cannot approve it.
        Approver must be an organisation OWNER or ADMIN, or platform staff.
        """
        if po.status != PurchaseOrderStatusChoices.SUBMITTED:
            raise ValidationError(f"Cannot approve Purchase Order with status '{po.status}'. Must be SUBMITTED.")

        # Maker-Checker Rule: Creator cannot approve their own PO
        if po.created_by_id and str(approver.id) == str(po.created_by_id):
            raise ValidationError(
                "Maker-checker violation: You cannot approve a Purchase Order that you created."
            )

        # Authorisation: Organisation OWNER/ADMIN or platform staff
        if not cls.is_organisation_manager(approver, po.organisation):
            raise PermissionDenied(
                "Only authorised organisation managers (Owner/Admin) or platform administrators can approve purchase orders."
            )

        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(id=po.id)
            if po.status != PurchaseOrderStatusChoices.SUBMITTED:
                raise ValidationError(f"Purchase order status changed concurrently to '{po.status}'.")

            po.status = PurchaseOrderStatusChoices.APPROVED
            po.approved_by = approver
            po.approved_at = timezone.now()
            po.approval_notes = notes or ''

            # If an ApprovalRequest exists, sync approval
            if po.approval_request and po.approval_request.status == 'PENDING':
                try:
                    ApprovalService.approve_request(
                        approval_request_id=po.approval_request_id,
                        approver=approver,
                        notes=notes,
                        required_perm="finance.payout",
                    )
                except Exception as exc:
                    logger.warning(f"Could not sync ApprovalRequest {po.approval_request_id}: {exc}")

            po.save(update_fields=['status', 'approved_by', 'approved_at', 'approval_notes', 'updated_at'])

            record_audit_entry(
                event_type="b2b.purchase_order.approved",
                action="b2b:purchase_order.approve",
                resource_type="PurchaseOrder",
                resource_id=str(po.id),
                actor_id=approver.id,
                metadata={
                    "po_number": po.po_number,
                    "organisation_id": str(po.organisation_id),
                    "approver_email": approver.email,
                    "total_amount": str(po.total_amount),
                    "notes": notes,
                },
            )

        return po

    @classmethod
    def reject_purchase_order(
        cls,
        po: PurchaseOrder,
        approver: User,
        reason: str,
    ) -> PurchaseOrder:
        """
        Rejects a SUBMITTED Purchase Order.
        A non-empty rejection reason is strictly required.
        """
        if po.status != PurchaseOrderStatusChoices.SUBMITTED:
            raise ValidationError(f"Cannot reject Purchase Order with status '{po.status}'. Must be SUBMITTED.")

        if not reason or not reason.strip():
            raise ValidationError("A rejection reason is required when rejecting a purchase order.")

        if not cls.is_organisation_manager(approver, po.organisation):
            raise PermissionDenied(
                "Only authorised organisation managers (Owner/Admin) or platform administrators can reject purchase orders."
            )

        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(id=po.id)
            if po.status != PurchaseOrderStatusChoices.SUBMITTED:
                raise ValidationError(f"Purchase order status changed concurrently to '{po.status}'.")

            po.status = PurchaseOrderStatusChoices.REJECTED
            po.rejected_by = approver
            po.rejected_at = timezone.now()
            po.rejection_reason = reason.strip()

            if po.approval_request and po.approval_request.status == 'PENDING':
                try:
                    ApprovalService.reject_request(
                        approval_request_id=po.approval_request_id,
                        approver=approver,
                        reason=reason.strip(),
                        required_perm="finance.payout",
                    )
                except Exception as exc:
                    logger.warning(f"Could not sync ApprovalRequest {po.approval_request_id}: {exc}")

            po.save(update_fields=['status', 'rejected_by', 'rejected_at', 'rejection_reason', 'updated_at'])

            record_audit_entry(
                event_type="b2b.purchase_order.rejected",
                action="b2b:purchase_order.reject",
                resource_type="PurchaseOrder",
                resource_id=str(po.id),
                actor_id=approver.id,
                metadata={
                    "po_number": po.po_number,
                    "organisation_id": str(po.organisation_id),
                    "rejected_by_email": approver.email,
                    "rejection_reason": reason.strip(),
                },
            )

        return po

    @classmethod
    def cancel_purchase_order(
        cls,
        po: PurchaseOrder,
        user: User,
        reason: str = '',
    ) -> PurchaseOrder:
        """
        Cancels a Purchase Order.
        Allowed only from DRAFT or SUBMITTED status.
        """
        if po.status not in (PurchaseOrderStatusChoices.DRAFT, PurchaseOrderStatusChoices.SUBMITTED):
            raise ValidationError(f"Cannot cancel Purchase Order with status '{po.status}'.")

        is_manager = cls.is_organisation_manager(user, po.organisation)
        is_creator = po.created_by_id == user.id

        if not is_manager and not is_creator:
            raise PermissionDenied("You do not have permission to cancel this purchase order.")

        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(id=po.id)
            po.status = PurchaseOrderStatusChoices.CANCELLED
            po.cancelled_at = timezone.now()
            po.cancellation_reason = reason or ''
            po.save(update_fields=['status', 'cancelled_at', 'cancellation_reason', 'updated_at'])

            record_audit_entry(
                event_type="b2b.purchase_order.cancelled",
                action="b2b:purchase_order.cancel",
                resource_type="PurchaseOrder",
                resource_id=str(po.id),
                actor_id=user.id,
                metadata={
                    "po_number": po.po_number,
                    "organisation_id": str(po.organisation_id),
                    "reason": reason,
                },
            )

        return po

    # -------------------------------------------------------------------------
    # 4. Conversion to Marketplace Order & Stock Reservation
    # -------------------------------------------------------------------------

    @classmethod
    def convert_po_to_marketplace_order(
        cls,
        po: PurchaseOrder,
        user: User,
        shipping_details: Optional[Dict[str, Any]] = None,
    ) -> Order:
        """
        Converts an APPROVED Purchase Order into a confirmed marketplace Order.
        Prevents duplicate conversion, reserves stock atomically, links po.order,
        and transitions the PO to FULFILLED.
        """
        if po.status != PurchaseOrderStatusChoices.APPROVED:
            raise ValidationError(
                f"Cannot convert Purchase Order with status '{po.status}'. Only APPROVED purchase orders can be converted."
            )

        if po.order_id:
            raise ValidationError(
                f"Purchase Order {po.po_number} has already been converted to Order {po.order.order_number}."
            )

        if not cls.is_organisation_manager(user, po.organisation) and po.created_by_id != user.id:
            raise PermissionDenied("You do not have permission to execute this purchase order conversion.")

        shipping = shipping_details or {}

        with transaction.atomic():
            po = PurchaseOrder.objects.select_for_update().get(id=po.id)
            if po.order_id or po.status != PurchaseOrderStatusChoices.APPROVED:
                raise ValidationError("Purchase order was already converted or modified concurrently.")

            # Atomically lock and verify inventory for all line items
            for item in po.items.select_related('part_listing', 'vehicle_listing'):
                if item.part_listing:
                    listing = SparePartListing.objects.select_for_update().get(id=item.part_listing_id)
                    if listing.status not in (ListingStatusChoices.APPROVED, 'AVAILABLE', 'ACTIVE') or not listing.is_active or listing.stock_quantity < item.quantity:
                        raise ValidationError(
                            f"Insufficient inventory stock for spare part '{listing.name}'. Available: {listing.stock_quantity}, Required: {item.quantity}."
                        )
                elif item.vehicle_listing:
                    listing = VehicleListing.objects.select_for_update().get(id=item.vehicle_listing_id)
                    if listing.status not in (ListingStatusChoices.APPROVED, 'AVAILABLE', 'ACTIVE') or not listing.is_active:
                        raise ValidationError(
                            f"Vehicle '{listing.title}' is no longer active and available for sale."
                        )

            order_number = f"DX-ORD-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"

            buyer = po.created_by or user
            chosen_payment_method = shipping.get("payment_method") or (
                PaymentMethodChoices.TRADE_CREDIT if shipping.get("use_trade_credit") else PaymentMethodChoices.ONLINE
            )
            is_trade_credit = chosen_payment_method == PaymentMethodChoices.TRADE_CREDIT

            order = Order.objects.create(
                buyer=buyer,
                order_number=order_number,
                status=OrderStatusChoices.CONFIRMED,
                payment_method=chosen_payment_method,
                payment_status=PaymentStatusChoices.PAID if is_trade_credit else PaymentStatusChoices.PENDING,
                paid_at=timezone.now() if is_trade_credit else None,
                payment_reference=f"TC-{order_number}" if is_trade_credit else "",
                currency=po.currency,
                shipping_name=shipping.get("name") or po.organisation.name,
                shipping_phone=shipping.get("phone", ""),
                shipping_address_line1=shipping.get("address_line1", ""),
                shipping_address_line2=shipping.get("address_line2", ""),
                shipping_city=shipping.get("city", ""),
                shipping_state=shipping.get("state", ""),
                shipping_postal_code=shipping.get("postal_code", ""),
                shipping_country=po.organisation.country,
                subtotal_taxable_amount=po.subtotal_amount,
                cgst_amount=Decimal('0.00'),
                sgst_amount=Decimal('0.00'),
                igst_amount=Decimal('0.00'),
                total_tax_amount=po.tax_amount,
                total_amount=po.total_amount,
                organisation=po.organisation,
                is_dealer_order=True,
                total_discount_amount=po.total_discount_amount,
                tax_breakdown={
                    "tax_amount": str(po.tax_amount),
                    "subtotal_amount": str(po.subtotal_amount),
                    "total_amount": str(po.total_amount),
                    "b2b_purchase_order": po.po_number,
                },
            )

            # Create OrderItems and adjust stock
            for item in po.items.select_related('part_listing', 'vehicle_listing'):
                listing = item.part_listing or item.vehicle_listing

                OrderItem.objects.create(
                    order=order,
                    listing=item.part_listing,
                    item_type=item.item_type,
                    title=item.title,
                    brand=getattr(listing, 'brand', ''),
                    mpn=item.sku_or_mpn,
                    unit_price=item.unit_price,
                    retail_unit_price=item.retail_unit_price,
                    discount_amount=item.discount_amount,
                    pricing_tier=item.pricing_tier,
                    pricing_rule_snapshot=item.pricing_rule_snapshot,
                    quantity=item.quantity,
                    taxable_amount=item.subtotal_amount,
                    cgst_amount=Decimal('0.00'),
                    sgst_amount=Decimal('0.00'),
                    igst_amount=Decimal('0.00'),
                    tax_amount=item.tax_amount,
                    total_amount=item.total_amount,
                )

                if item.part_listing:
                    adjust_stock(
                        listing=item.part_listing,
                        delta=-item.quantity,
                        reason=StockMovementReasonChoices.SALE,
                        actor=buyer,
                        note=f"Fulfillment for B2B Purchase Order {po.po_number}",
                    )
                elif item.vehicle_listing:
                    item.vehicle_listing.availability_status = VehicleListingAvailabilityChoices.RESERVED
                    item.vehicle_listing.save(update_fields=['availability_status', 'updated_at'])

            po.order = order
            po.status = PurchaseOrderStatusChoices.FULFILLED
            po.fulfilled_at = timezone.now()
            po.save(update_fields=['order', 'status', 'fulfilled_at', 'updated_at'])

            if is_trade_credit:
                from apps.marketplace.trade_credit_service import TradeCreditService
                is_eligible, reason, credit_account = TradeCreditService.check_trade_credit_eligibility(
                    user=buyer,
                    organisation_id=str(po.organisation.id),
                    amount=order.total_amount,
                    currency=order.currency,
                )
                if not is_eligible:
                    raise ValidationError(f"Trade credit unavailable for conversion: {reason}")
                TradeCreditService.reserve_and_consume_credit_for_order(
                    account=credit_account,
                    order=order,
                    purchase_order=po,
                    actor=user,
                )

            record_audit_entry(
                event_type="b2b.purchase_order.converted_to_order",
                action="b2b:purchase_order.convert_to_order",
                resource_type="PurchaseOrder",
                resource_id=str(po.id),
                actor_id=user.id,
                metadata={
                    "po_number": po.po_number,
                    "order_id": str(order.id),
                    "order_number": order.order_number,
                    "total_amount": str(order.total_amount),
                },
            )

        return order

    # -------------------------------------------------------------------------
    # 5. Professional ReportLab PDF Generation
    # -------------------------------------------------------------------------

    @classmethod
    def generate_purchase_order_pdf(cls, po: PurchaseOrder) -> bytes:
        """
        Generates a professional, high-resolution B2B Purchase Order PDF document.
        Includes branding, organisation profile, line items, pricing, tax summary,
        approval state, and linked order numbers.
        """
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.platypus import (
            SimpleDocTemplate,
            Paragraph,
            Spacer,
            Table,
            TableStyle,
            HRFlowable,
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
            'POTitle',
            parent=styles['Heading1'],
            fontName='Helvetica-Bold',
            fontSize=18,
            leading=22,
            textColor=colors.HexColor('#0F172A'),
        )
        badge_style = ParagraphStyle(
            'POBadge',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=9,
            leading=11,
            textColor=colors.HexColor('#FFFFFF'),
            alignment=1,
        )
        meta_label = ParagraphStyle(
            'POMetaLabel',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=8,
            leading=11,
            textColor=colors.HexColor('#64748B'),
        )
        meta_val = ParagraphStyle(
            'POMetaVal',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=9,
            leading=12,
            textColor=colors.HexColor('#0F172A'),
        )
        th_style = ParagraphStyle(
            'POTh',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=8,
            leading=10,
            textColor=colors.HexColor('#FFFFFF'),
        )
        td_style = ParagraphStyle(
            'POTd',
            parent=styles['Normal'],
            fontName='Helvetica',
            fontSize=8,
            leading=11,
            textColor=colors.HexColor('#1E293B'),
        )
        td_bold = ParagraphStyle(
            'POTdBold',
            parent=styles['Normal'],
            fontName='Helvetica-Bold',
            fontSize=8,
            leading=11,
            textColor=colors.HexColor('#0F172A'),
        )

        elements = []

        # Status badge background color
        status_colors = {
            PurchaseOrderStatusChoices.DRAFT: '#64748B',
            PurchaseOrderStatusChoices.SUBMITTED: '#F59E0B',
            PurchaseOrderStatusChoices.APPROVED: '#10B981',
            PurchaseOrderStatusChoices.REJECTED: '#EF4444',
            PurchaseOrderStatusChoices.FULFILLED: '#3B82F6',
            PurchaseOrderStatusChoices.CANCELLED: '#94A3B8',
        }
        badge_bg = status_colors.get(po.status, '#64748B')

        # Header Block
        header_table = Table(
            [
                [
                    Paragraph("<b>DRIVERXTRA</b> &bull; B2B PURCHASE ORDER", title_style),
                    Paragraph(f"<b>STATUS: {po.status}</b>", badge_style),
                ]
            ],
            colWidths=[380, 143],
        )
        header_table.setStyle(
            TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('BACKGROUND', (1, 0), (1, 0), colors.HexColor(badge_bg)),
                ('BOTTOMPADDING', (1, 0), (1, 0), 4),
                ('TOPPADDING', (1, 0), (1, 0), 4),
            ])
        )
        elements.append(header_table)
        elements.append(Spacer(1, 12))
        elements.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor('#E2E8F0'), spaceAfter=14))

        # Metadata Details: Organisation & PO Info
        org = po.organisation
        org_lines = [
            f"<b>{org.name}</b>",
            f"Country: {org.country}",
            f"Registration No: {getattr(org, 'company_number', 'N/A') or 'N/A'}",
            f"Tax ID: {getattr(org, 'tax_number', 'N/A') or 'N/A'}",
        ]
        created_str = po.created_at.strftime('%Y-%m-%d %H:%M') if po.created_at else ''
        po_info_lines = [
            f"<b>PO Number:</b> {po.po_number}",
            f"<b>Date:</b> {created_str}",
            f"<b>Currency:</b> {po.currency}",
            f"<b>Created By:</b> {po.created_by.email if po.created_by else 'System'}",
        ]
        if po.order:
            po_info_lines.append(f"<b>Marketplace Order:</b> {po.order.order_number}")

        meta_table = Table(
            [
                [
                    Paragraph("<b>DEALER ORGANISATION</b>", meta_label),
                    Paragraph("<b>PURCHASE ORDER METADATA</b>", meta_label),
                ],
                [
                    Paragraph("<br/>".join(org_lines), meta_val),
                    Paragraph("<br/>".join(po_info_lines), meta_val),
                ],
            ],
            colWidths=[261, 262],
        )
        meta_table.setStyle(
            TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
                ('PADDING', (0, 0), (-1, -1), 8),
                ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
                ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
            ])
        )
        elements.append(meta_table)
        elements.append(Spacer(1, 16))

        # Items Table
        th_row = [
            Paragraph("Item & Details", th_style),
            Paragraph("Type", th_style),
            Paragraph("Qty", th_style),
            Paragraph(f"Retail ({po.currency})", th_style),
            Paragraph(f"Unit Price ({po.currency})", th_style),
            Paragraph(f"Tax ({po.currency})", th_style),
            Paragraph(f"Total ({po.currency})", th_style),
        ]
        table_rows = [th_row]

        for item in po.items.all():
            sku = f"<br/><font color='#64748B'>MPN/SKU: {item.sku_or_mpn}</font>" if item.sku_or_mpn else ""
            tier_badge = f"<br/><font color='#10B981'>Tier: {item.pricing_tier}</font>" if item.pricing_tier else ""
            table_rows.append([
                Paragraph(f"<b>{item.title}</b>{sku}{tier_badge}", td_style),
                Paragraph(item.item_type, td_style),
                Paragraph(str(item.quantity), td_style),
                Paragraph(f"{item.retail_unit_price:.2f}", td_style),
                Paragraph(f"{item.unit_price:.2f}", td_bold),
                Paragraph(f"{item.tax_amount:.2f}", td_style),
                Paragraph(f"{item.total_amount:.2f}", td_bold),
            ])

        items_table = Table(table_rows, colWidths=[173, 50, 35, 65, 65, 65, 70])
        items_table.setStyle(
            TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0F172A')),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('TOPPADDING', (0, 0), (-1, -1), 5),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ])
        )
        elements.append(items_table)
        elements.append(Spacer(1, 14))

        # Summary Totals Block
        summary_rows = [
            [Paragraph("Taxable Subtotal:", meta_label), Paragraph(f"<b>{po.currency} {po.subtotal_amount:.2f}</b>", td_bold)],
            [Paragraph("Total B2B Discount Savings:", meta_label), Paragraph(f"<font color='#10B981'>-{po.currency} {po.total_discount_amount:.2f}</font>", td_bold)],
            [Paragraph("Applicable Indirect Tax:", meta_label), Paragraph(f"<b>{po.currency} {po.tax_amount:.2f}</b>", td_bold)],
            [Paragraph("Grand Total Amount:", title_style), Paragraph(f"<b>{po.currency} {po.total_amount:.2f}</b>", title_style)],
        ]
        summary_table = Table(summary_rows, colWidths=[373, 150])
        summary_table.setStyle(
            TableStyle([
                ('ALIGN', (0, 0), (-1, -1), 'RIGHT'),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('LINEABOVE', (0, 3), (-1, 3), 1, colors.HexColor('#0F172A')),
                ('TOPPADDING', (0, 0), (-1, -1), 3),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
            ])
        )
        elements.append(summary_table)
        elements.append(Spacer(1, 16))

        # Approval & Audit Block
        audit_lines = []
        if po.approved_by:
            app_date = po.approved_at.strftime('%Y-%m-%d %H:%M') if po.approved_at else ''
            audit_lines.append(f"<b>Approved By:</b> {po.approved_by.email} ({app_date})")
            if po.approval_notes:
                audit_lines.append(f"<b>Approval Notes:</b> {po.approval_notes}")
        if po.rejected_by:
            rej_date = po.rejected_at.strftime('%Y-%m-%d %H:%M') if po.rejected_at else ''
            audit_lines.append(f"<b>Rejected By:</b> {po.rejected_by.email} ({rej_date})")
            audit_lines.append(f"<b>Rejection Reason:</b> {po.rejection_reason}")
        if po.notes:
            audit_lines.append(f"<b>PO Notes:</b> {po.notes}")

        if audit_lines:
            audit_table = Table(
                [[Paragraph("<b>GOVERNANCE & APPROVAL AUDIT RECORD</b>", meta_label)],
                 [Paragraph("<br/>".join(audit_lines), meta_val)]],
                colWidths=[523],
            )
            audit_table.setStyle(
                TableStyle([
                    ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F1F5F9')),
                    ('BOX', (0, 0), (-1, -1), 0.5, colors.HexColor('#CBD5E1')),
                    ('PADDING', (0, 0), (-1, -1), 8),
                ])
            )
            elements.append(audit_table)

        doc.build(elements)
        buffer.seek(0)
        return buffer.getvalue()

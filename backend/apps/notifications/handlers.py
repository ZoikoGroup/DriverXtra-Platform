"""Map successful AuditLog business events to in-app notifications.

Recipients are always resolved from the audited resource row (resource_type + resource_id),
never from free-form audit metadata. Events without a reliable recipient are not mapped.
"""

import logging
from dataclasses import dataclass
from datetime import timedelta

from django.db import transaction

from platform_core.audit.models import AuditLog
from apps.notifications.services import create_notification, get_platform_staff_recipients

logger = logging.getLogger(__name__)

# A seller reply is only notified if the enquiry's replied_at was stamped in the same request
# that produced the audit entry (the view saves the reply, then writes the audit row).
REPLY_FRESHNESS_WINDOW = timedelta(minutes=2)


@dataclass
class NotificationSpec:
    recipient: object
    title: str
    message: str
    link: str


def _tab_link(tab: str) -> str:
    return f"/platform?tab={tab}"


def _with_reason(message: str, reason: str) -> str:
    reason = (reason or '').strip()
    return f"{message} Reason: {reason}" if reason else message


# ---------------------------------------------------------------------------
# Resolvers: (audit_entry) -> list[NotificationSpec]
# ---------------------------------------------------------------------------

def _seller_application_decision(entry):
    from apps.identity.models import RoleChoices
    from apps.onboarding.models import (
        BusinessTypeChoices,
        SellerApplication,
        SellerApplicationStatusChoices,
    )

    application = SellerApplication.objects.select_related('user').filter(pk=entry.resource_id).first()
    if application is None:
        return []

    requested_roles = list(getattr(application, 'requested_roles', None) or [])
    is_workshop_onboarding = (
        application.business_type == BusinessTypeChoices.WORKSHOP
        or (RoleChoices.WORKSHOP in requested_roles and RoleChoices.SELLER not in requested_roles)
    )
    label = "Workshop" if is_workshop_onboarding else "Seller"

    if entry.event_type == 'seller.application.approved':
        if application.status != SellerApplicationStatusChoices.APPROVED:
            return []
        title = f"{label} application approved"
        capability = "Workshop" if is_workshop_onboarding else "Seller"
        message = (
            f"Your application for '{application.business_name}' has been approved. "
            f"{capability} features are now available on your account."
        )
        link = _tab_link('workshop_landing') if is_workshop_onboarding else _tab_link('seller_onboarding')
    else:
        if application.status != SellerApplicationStatusChoices.REJECTED:
            return []
        title = f"{label} application rejected"
        message = _with_reason(
            f"Your application for '{application.business_name}' was not approved.",
            application.rejection_reason,
        )
        link = _tab_link('seller_onboarding')
    return [NotificationSpec(application.user, title, message, link)]


def _seller_application_submitted(entry):
    from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices

    application = SellerApplication.objects.select_related('user').filter(pk=entry.resource_id).first()
    if application is None or application.status != SellerApplicationStatusChoices.PENDING:
        return []

    reviewers = get_platform_staff_recipients('seller.verify', exclude_user_id=application.user_id)
    specs = []
    for reviewer in reviewers:
        specs.append(
            NotificationSpec(
                recipient=reviewer,
                title=f"Onboarding Review Needed: {application.business_name}",
                message=f"Application for '{application.business_name}' ({application.get_business_type_display()}) was submitted for verification.",
                link=f"/platform?tab=seller_reviews&application_id={application.id}",
            )
        )
    return specs


_LISTING_DECISIONS = {
    'listing.approved': ('APPROVED', "Listing approved", "is now live on the marketplace."),
    'listing.rejected': ('REJECTED', "Listing rejected", "was rejected by the review team."),
    'listing.changes_requested': ('CHANGES_REQUESTED', "Changes requested on listing", "needs changes before it can be approved."),
}


def _listing_decision(entry):
    from apps.marketplace.models import VehicleListing, SparePartListing

    if entry.resource_type == 'VehicleListing':
        listing = VehicleListing.objects.select_related('seller').filter(pk=entry.resource_id).first()
        name = listing.title if listing else ''
    elif entry.resource_type == 'SparePartListing':
        listing = SparePartListing.objects.select_related('seller').filter(pk=entry.resource_id).first()
        name = listing.name if listing else ''
    else:
        return []
    if listing is None:
        return []

    expected_status, title, outcome = _LISTING_DECISIONS[entry.event_type]
    if listing.status != expected_status:
        return []
    message = f"Your listing '{name}' {outcome}"
    if expected_status != 'APPROVED':
        message = _with_reason(message, listing.rejection_reason)
    return [NotificationSpec(listing.seller, f"{title}: {name}", message, _tab_link('seller_inventory'))]


_CATALOGUE_APPLICATION_DECISIONS = {
    'catalogue.application.approved': ('APPROVED', "Catalogue application approved", "has been approved and added to the catalogue."),
    'catalogue.application.rejected': ('REJECTED', "Catalogue application rejected", "was rejected."),
    'catalogue.application.changes_requested': ('CHANGES_REQUESTED', "Changes requested on catalogue application", "needs changes."),
}


def _catalogue_application_decision(entry):
    from apps.catalogue.models import VehicleCatalogueApplication

    application = VehicleCatalogueApplication.objects.select_related('seller').filter(pk=entry.resource_id).first()
    if application is None:
        return []
    expected_status, title, outcome = _CATALOGUE_APPLICATION_DECISIONS[entry.event_type]
    if application.status != expected_status:
        return []
    vehicle = f"{application.make_name} {application.model_name}".strip()
    message = f"Your catalogue application for '{vehicle}' {outcome}"
    if expected_status != 'APPROVED':
        message = _with_reason(message, application.rejection_reason)
    return [NotificationSpec(application.seller, title, message, _tab_link('catalogue'))]


_PHOTO_PROPOSAL_DECISIONS = {
    'catalogue.photo_proposal.approved': ('APPROVED', "Catalogue photo approved", "has been approved and is now the catalogue image."),
    'catalogue.photo_proposal.rejected': ('REJECTED', "Catalogue photo rejected", "was rejected."),
}


def _photo_proposal_decision(entry):
    from apps.catalogue.models import CataloguePhotoProposal

    proposal = (
        CataloguePhotoProposal.objects.select_related('seller', 'model', 'model__make')
        .filter(pk=entry.resource_id)
        .first()
    )
    if proposal is None:
        return []
    expected_status, title, outcome = _PHOTO_PROPOSAL_DECISIONS[entry.event_type]
    if proposal.status != expected_status:
        return []
    message = f"Your photo proposal for '{proposal.model}' {outcome}"
    if expected_status != 'APPROVED':
        message = _with_reason(message, proposal.rejection_reason)
    return [NotificationSpec(proposal.seller, title, message, _tab_link('catalogue'))]


def _vehicle_enquiry_created(entry):
    from apps.marketplace.models import VehicleEnquiry

    enquiry = (
        VehicleEnquiry.objects.select_related('seller', 'buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if enquiry is None or enquiry.seller_id == enquiry.buyer_id:
        return []
    message = f"{enquiry.buyer.full_name} sent an enquiry about '{enquiry.listing.title}'."
    return [NotificationSpec(enquiry.seller, "New vehicle enquiry", message, _tab_link('seller_inventory'))]


def _vehicle_enquiry_updated(entry):
    from apps.marketplace.models import VehicleEnquiry
    from apps.notifications.models import Notification

    # The audit metadata only signals that a reply exists; the reply itself is confirmed from the model.
    if not (entry.metadata or {}).get('has_reply'):
        return []
    enquiry = (
        VehicleEnquiry.objects.select_related('seller', 'buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if enquiry is None or not (enquiry.seller_reply or '').strip() or enquiry.replied_at is None:
        return []
    # Status/notes-only updates keep the earlier replied_at; only a reply saved in this request is fresh.
    if entry.created_at and enquiry.replied_at < entry.created_at - REPLY_FRESHNESS_WINDOW:
        return []
    already_notified = Notification.objects.filter(
        recipient=enquiry.buyer,
        event_type=entry.event_type,
        resource_id=str(enquiry.id),
        created_at__gte=enquiry.replied_at,
    ).exists()
    if already_notified:
        return []
    message = f"The seller replied to your enquiry about '{enquiry.listing.title}'."
    return [NotificationSpec(enquiry.buyer, "Seller replied to your enquiry", message, _tab_link('my_enquiries'))]


def _vehicle_offer_submitted(entry):
    from apps.marketplace.models import VehiclePurchaseOffer
    offer = (
        VehiclePurchaseOffer.objects.select_related('seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []
    price = (entry.metadata or {}).get('offered_price') or (offer.latest_proposal.offered_price if offer.latest_proposal else '')
    currency = offer.currency or '£'
    listing_title = offer.listing.title if offer.listing else 'Vehicle'
    title = "New vehicle offer received"
    message = f"A buyer has submitted a purchase offer of {currency} {price} for '{listing_title}'."
    return [NotificationSpec(offer.seller, title, message, _tab_link('seller_orders'))]


def _vehicle_offer_countered(entry):
    from apps.marketplace.models import VehiclePurchaseOffer
    offer = (
        VehiclePurchaseOffer.objects.select_related('seller', 'buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []
    latest_prop = offer.latest_proposal
    proposer_role = latest_prop.proposed_by_role if latest_prop else (entry.metadata or {}).get('proposer_role')
    price = latest_prop.offered_price if latest_prop else (entry.metadata or {}).get('counter_price', '')
    currency = offer.currency or '£'
    listing_title = offer.listing.title if offer.listing else 'Vehicle'

    if proposer_role == 'DEALER':
        recipient = offer.buyer
        title = "Dealer countered your vehicle offer"
        message = f"The dealer has countered with {currency} {price} on '{listing_title}'. Review and respond within 48 hours."
        link = _tab_link('my_orders')
    else:
        recipient = offer.seller
        title = "Buyer countered their vehicle offer"
        message = f"The buyer has countered with {currency} {price} on '{listing_title}'. Review and respond within 72 hours."
        link = _tab_link('seller_orders')

    return [NotificationSpec(recipient, title, message, link)]


def _vehicle_offer_accepted(entry):
    from apps.marketplace.models import VehiclePurchaseOffer
    offer = (
        VehiclePurchaseOffer.objects.select_related('seller', 'buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []
    currency = offer.currency or '£'
    price = offer.agreed_price or ''
    listing_title = offer.listing.title if offer.listing else 'Vehicle'

    buyer_spec = NotificationSpec(
        offer.buyer,
        "Vehicle offer accepted - Reserved",
        f"Your offer of {currency} {price} on '{listing_title}' has been accepted! The vehicle is reserved. Please arrange payment within 5 business days.",
        _tab_link('my_orders'),
    )
    seller_spec = NotificationSpec(
        offer.seller,
        "Vehicle offer accepted - Reserved",
        f"Offer of {currency} {price} on '{listing_title}' was accepted and the vehicle is now reserved under your order.",
        _tab_link('seller_orders'),
    )
    return [buyer_spec, seller_spec]


def _vehicle_offer_rejected(entry):
    from apps.marketplace.models import VehiclePurchaseOffer
    offer = (
        VehiclePurchaseOffer.objects.select_related('seller', 'buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []
    listing_title = offer.listing.title if offer.listing else 'Vehicle'
    reason = (entry.metadata or {}).get('reason', '')

    if entry.actor_id == offer.buyer_id:
        recipient = offer.seller
        title = "Vehicle counteroffer declined"
        message = _with_reason(f"The buyer has declined the counteroffer on '{listing_title}'.", reason)
        link = _tab_link('seller_orders')
    else:
        recipient = offer.buyer
        title = "Vehicle offer declined"
        message = _with_reason(f"The dealer has declined your offer on '{listing_title}'.", reason)
        link = _tab_link('my_orders')

    return [NotificationSpec(recipient, title, message, link)]


def _vehicle_offer_superseded(entry):
    from apps.marketplace.models import VehiclePurchaseOffer
    offer = (
        VehiclePurchaseOffer.objects.select_related('buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []
    listing_title = offer.listing.title if offer.listing else 'Vehicle'
    title = "Vehicle offer superseded"
    message = f"Your offer on '{listing_title}' has been superseded because another buyer's offer was accepted and the vehicle was reserved."
    return [NotificationSpec(offer.buyer, title, message, _tab_link('my_orders'))]


def _vehicle_offer_expired(entry):
    from apps.marketplace.models import VehiclePurchaseOffer
    offer = (
        VehiclePurchaseOffer.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []
    listing_title = offer.listing.title if offer.listing else 'Vehicle'
    return [
        NotificationSpec(
            offer.buyer,
            "Vehicle offer expired",
            f"The vehicle purchase offer on '{listing_title}' has expired without a finalized agreement.",
            _tab_link('my_orders'),
        ),
        NotificationSpec(
            offer.seller,
            "Vehicle offer expired",
            f"A vehicle purchase offer on '{listing_title}' has expired without a finalized agreement.",
            _tab_link('seller_orders'),
        ),
    ]


def _vehicle_order_created(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    deadline_str = order.payment_deadline.strftime("%d %b %Y, %H:%M %Z") if order.payment_deadline else "5 business days"

    buyer_spec = NotificationSpec(
        order.buyer,
        f"Vehicle Order #{order.order_number} Created",
        f"Your vehicle order for '{listing_title}' is confirmed! The statutory 5-business-day offline payment window is open until {deadline_str}.",
        _tab_link('my_orders'),
    )
    seller_spec = NotificationSpec(
        order.seller,
        f"Vehicle Order #{order.order_number} - Reserved",
        f"Order #{order.order_number} created for '{listing_title}'. Listing is reserved pending buyer payment due by {deadline_str}.",
        _tab_link('seller_orders'),
    )
    return [buyer_spec, seller_spec]


def _vehicle_order_expired_cancelled(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'

    buyer_spec = NotificationSpec(
        order.buyer,
        f"Vehicle Order #{order.order_number} Cancelled",
        f"Order #{order.order_number} for '{listing_title}' was cancelled because the statutory payment deadline expired. Vehicle has been relisted.",
        _tab_link('my_orders'),
    )
    seller_spec = NotificationSpec(
        order.seller,
        f"Vehicle Order #{order.order_number} Cancelled - Vehicle Relisted",
        f"Order #{order.order_number} was cancelled due to payment timeout. Vehicle '{listing_title}' is available again.",
        _tab_link('seller_orders'),
    )
    return [buyer_spec, seller_spec]


def _vehicle_order_payment_reminder(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    deadline_str = order.payment_deadline.strftime("%d %b %Y, %H:%M %Z") if order.payment_deadline else "soon"
    return [
        NotificationSpec(
            order.buyer,
            f"Payment Reminder: Order #{order.order_number}",
            f"Reminder: The payment deadline for '{listing_title}' expires on {deadline_str}. Please finalize payment with the dealer to maintain reservation.",
            _tab_link('my_orders'),
        )
    ]


def _vehicle_order_payment_reported(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    return [
        NotificationSpec(
            order.seller,
            f"Payment Reported: Order #{order.order_number}",
            f"Buyer reported offline payment of {order.currency} {order.agreed_price} for '{listing_title}'. Please verify receipt in your account.",
            _tab_link('seller_orders'),
        )
    ]


def _vehicle_order_payment_confirmed(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    return [
        NotificationSpec(
            order.buyer,
            f"Payment Confirmed: Order #{order.order_number}",
            f"Dealer confirmed receipt of your payment for '{listing_title}'. Order #{order.order_number} is now confirmed.",
            _tab_link('my_orders'),
        )
    ]


def _vehicle_order_payment_rejected(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    reason = (entry.metadata or {}).get('reason', 'Payment details could not be matched.')
    return [
        NotificationSpec(
            order.buyer,
            f"Payment Rejected: Order #{order.order_number}",
            f"Dealer could not verify payment for '{listing_title}': {reason}. Your vehicle remains reserved. Please re-submit payment details.",
            _tab_link('my_orders'),
        )
    ]


def _vehicle_order_payment_flagged(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    reason = (entry.metadata or {}).get('reason', 'Payment discrepancy noted.')
    return [
        NotificationSpec(
            order.buyer,
            f"Payment Discrepancy Flagged: Order #{order.order_number}",
            f"Dealer flagged a discrepancy for payment on '{listing_title}': {reason}. Please check your order details or contact support.",
            _tab_link('my_orders'),
        )
    ]


def _vehicle_order_verification_warning_48h(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    return [
        NotificationSpec(
            order.seller,
            f"Verification Warning (48h): Order #{order.order_number}",
            f"Payment verification for Order #{order.order_number} ('{listing_title}') has been pending for 48 hours. Please confirm or dispute the funds.",
            _tab_link('seller_orders'),
        )
    ]


def _vehicle_order_verification_overdue_72h(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'
    return [
        NotificationSpec(
            order.seller,
            f"URGENT: Payment Verification Overdue (72h) - Order #{order.order_number}",
            f"Payment verification for Order #{order.order_number} ('{listing_title}') has passed the 72-hour window. Immediate dealer verification is required.",
            _tab_link('seller_orders'),
        ),
        NotificationSpec(
            order.buyer,
            f"Payment Verification Delayed: Order #{order.order_number}",
            f"Dealer payment verification for '{listing_title}' is taking longer than expected (72h+). Support is monitoring your transaction.",
            _tab_link('my_orders'),
        ),
    ]


def _vehicle_order_verification_escalated_120h(entry):
    from apps.marketplace.models import VehicleOrder

    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    listing_title = order.listing.title if order.listing else 'Vehicle'

    specs = [
        NotificationSpec(
            order.seller,
            f"OPERATIONS ESCALATION: Order #{order.order_number}",
            f"Payment verification for Order #{order.order_number} ('{listing_title}') unfulfilled after 120 hours. Order has been escalated to platform operations.",
            _tab_link('seller_orders'),
        ),
        NotificationSpec(
            order.buyer,
            f"Operations Update: Order #{order.order_number}",
            f"Dealer verification for '{listing_title}' has exceeded 120 hours. Platform operations team is actively reviewing your order.",
            _tab_link('my_orders'),
        ),
    ]

    staff_users = get_platform_staff_recipients(permission_code='order.view')
    for staff in staff_users:
        if staff.id in (order.seller_id, order.buyer_id):
            continue
        specs.append(
            NotificationSpec(
                staff,
                f"Operations Queue: Vehicle Order #{order.order_number} Escalated (120h)",
                f"Dealer verification unfulfilled after 120 hours for Order #{order.order_number} ({order.currency} {order.agreed_price}, '{listing_title}'). Manual operational intervention required.",
                f"/platform?tab=admin_orders_monitoring&order_id={order.id}",
            )
        )

    return specs


def _vehicle_document_submitted(entry):
    from apps.marketplace.models import VehiclePurchaseDocument
    doc = (
        VehiclePurchaseDocument.objects.select_related('order', 'order__buyer', 'order__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if doc is None:
        return []
    order = doc.order
    cat_display = doc.get_category_display()
    is_replacement = (entry.metadata or {}).get('is_replacement', False)
    prefix = "Replacement Document Uploaded" if is_replacement else "Document Submitted"

    if doc.document_owner_role == 'BUYER':
        return [
            NotificationSpec(
                order.seller,
                f"{prefix}: Order #{order.order_number}",
                f"Buyer uploaded {cat_display} (v{doc.version_number}) for Order #{order.order_number}. Please review and verify.",
                _tab_link('seller_orders'),
            )
        ]
    else:
        return [
            NotificationSpec(
                order.buyer,
                f"Dealer Vehicle Document: Order #{order.order_number}",
                f"Dealership uploaded compliance document '{cat_display}' (v{doc.version_number}) for your order.",
                _tab_link('my_orders'),
            )
        ]


def _vehicle_document_approved(entry):
    from apps.marketplace.models import VehiclePurchaseDocument
    doc = (
        VehiclePurchaseDocument.objects.select_related('order', 'order__buyer', 'order__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if doc is None:
        return []
    order = doc.order
    cat_display = doc.get_category_display()
    recipient = order.buyer if doc.document_owner_role == 'BUYER' else order.seller
    link = _tab_link('my_orders') if doc.document_owner_role == 'BUYER' else _tab_link('seller_orders')
    return [
        NotificationSpec(
            recipient,
            f"Document Approved: Order #{order.order_number}",
            f"Your document '{cat_display}' (v{doc.version_number}) for Order #{order.order_number} has been verified and approved.",
            link,
        )
    ]


def _vehicle_document_rejected(entry):
    from apps.marketplace.models import VehiclePurchaseDocument
    doc = (
        VehiclePurchaseDocument.objects.select_related('order', 'order__buyer', 'order__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if doc is None:
        return []
    order = doc.order
    cat_display = doc.get_category_display()
    reason = (entry.metadata or {}).get('reason', doc.rejection_reason) or "Document does not meet verification requirements."
    recipient = order.buyer if doc.document_owner_role == 'BUYER' else order.seller
    link = _tab_link('my_orders') if doc.document_owner_role == 'BUYER' else _tab_link('seller_orders')
    return [
        NotificationSpec(
            recipient,
            f"Document Rejected: Order #{order.order_number}",
            f"Your document '{cat_display}' was rejected: {reason}. Please upload a corrected replacement.",
            link,
        )
    ]


def _vehicle_document_expired(entry):
    from apps.marketplace.models import VehiclePurchaseDocument
    doc = (
        VehiclePurchaseDocument.objects.select_related('order', 'order__buyer', 'order__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if doc is None:
        return []
    order = doc.order
    cat_display = doc.get_category_display()
    recipient = order.seller if doc.document_owner_role == 'DEALER' else order.buyer
    link = _tab_link('seller_orders') if doc.document_owner_role == 'DEALER' else _tab_link('my_orders')
    return [
        NotificationSpec(
            recipient,
            f"Document Expired: Order #{order.order_number}",
            f"The document '{cat_display}' for Order #{order.order_number} has expired. A valid renewal must be uploaded.",
            link,
        )
    ]


def _vehicle_document_all_verified(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    return [
        NotificationSpec(
            order.buyer,
            f"All Documents Verified: Order #{order.order_number}",
            f"All required purchase and compliance documents for Order #{order.order_number} have been successfully verified.",
            _tab_link('my_orders'),
        ),
        NotificationSpec(
            order.seller,
            f"All Documents Verified: Order #{order.order_number}",
            f"All required transaction documents for Order #{order.order_number} are verified.",
            _tab_link('seller_orders'),
        ),
    ]


def _vehicle_order_ready_for_handover(entry):
    from apps.marketplace.models import VehicleOrder
    order = (
        VehicleOrder.objects.select_related('buyer', 'seller', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []
    return [
        NotificationSpec(
            order.buyer,
            f"Vehicle Ready for Handover! Order #{order.order_number}",
            f"Payment and all documentation for '{order.listing.title}' are complete! Your order is now Ready for Handover.",
            _tab_link('my_orders'),
        ),
        NotificationSpec(
            order.seller,
            f"Order Ready for Handover: #{order.order_number}",
            f"Payment and required documents for '{order.listing.title}' are verified. You can now coordinate handover with the buyer.",
            _tab_link('seller_orders'),
        ),
    ]



def _org_member_added(entry):
    from apps.organisations.models import OrganisationMembership

    membership = (
        OrganisationMembership.objects.select_related('user', 'organisation')
        .filter(pk=entry.resource_id, is_active=True)
        .first()
    )
    if membership is None or membership.user_id == entry.actor_id:
        return []
    message = f"You were added to '{membership.organisation.name}' as {membership.get_role_display()}."
    return [NotificationSpec(membership.user, "Added to an organisation", message, _tab_link('organisations'))]


# ---------------------------------------------------------------------------
# Workflow Resolvers: Orders & Payments
# ---------------------------------------------------------------------------

def _order_created(entry):
    from apps.marketplace.models import Order

    order = (
        Order.objects.select_related('buyer')
        .prefetch_related('items__listing__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []

    specs = []
    if order.buyer:
        specs.append(
            NotificationSpec(
                recipient=order.buyer,
                title=f"Order Placed: {order.order_number}",
                message=f"Your order {order.order_number} for {order.currency} {order.total_amount} has been placed successfully.",
                link=_tab_link('my_orders'),
            )
        )

    notified_sellers = set()
    for item in order.items.all():
        seller = getattr(getattr(item, 'listing', None), 'seller', None)
        if seller and seller.id != order.buyer_id and seller.id not in notified_sellers:
            notified_sellers.add(seller.id)
            specs.append(
                NotificationSpec(
                    recipient=seller,
                    title=f"New Order Received: {order.order_number}",
                    message=f"You have received a new customer order {order.order_number}.",
                    link=_tab_link('seller_orders'),
                )
            )

    return specs


def _order_payment_verified(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer:
        return []

    return [
        NotificationSpec(
            recipient=order.buyer,
            title=f"Payment Verified: {order.order_number}",
            message=f"Payment of {order.currency} {order.total_amount} for order {order.order_number} was successfully verified.",
            link=_tab_link('my_orders'),
        )
    ]


def _order_payment_verification_failed(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer:
        return []

    error = (entry.metadata or {}).get('error', '')
    msg = f"Payment verification failed for order {order.order_number}."
    if error:
        msg = f"{msg} Reason: {error}"

    return [
        NotificationSpec(
            recipient=order.buyer,
            title=f"Payment Verification Failed: {order.order_number}",
            message=msg,
            link=_tab_link('my_orders'),
        )
    ]


def _order_status_updated(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer:
        return []

    metadata = entry.metadata or {}
    new_status = metadata.get('new_status') or order.status
    notes = metadata.get('notes', '')

    if new_status == 'CONFIRMED':
        title = f"Order Confirmed: {order.order_number}"
        message = f"Your order {order.order_number} has been confirmed by the seller."
    elif new_status == 'SHIPPED':
        title = f"Order Shipped: {order.order_number}"
        message = f"Your order {order.order_number} has been dispatched."
    elif new_status == 'DELIVERED':
        title = f"Order Delivered: {order.order_number}"
        message = f"Your order {order.order_number} has been marked as delivered."
    elif new_status == 'CANCELLED':
        title = f"Order Cancelled: {order.order_number}"
        message = _with_reason(f"Your order {order.order_number} was cancelled.", notes)
    else:
        title = f"Order Update: {order.order_number}"
        message = f"Your order {order.order_number} status is now {new_status}."

    return [
        NotificationSpec(
            recipient=order.buyer,
            title=title,
            message=message,
            link=_tab_link('my_orders'),
        )
    ]


def _order_buyer_cancelled(entry):
    from apps.marketplace.models import Order

    order = (
        Order.objects.select_related('buyer')
        .prefetch_related('items__listing__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if order is None:
        return []

    specs = []
    notified_sellers = set()
    for item in order.items.all():
        seller = getattr(getattr(item, 'listing', None), 'seller', None)
        if seller and seller.id != order.buyer_id and seller.id not in notified_sellers:
            notified_sellers.add(seller.id)
            specs.append(
                NotificationSpec(
                    recipient=seller,
                    title=f"Order Cancelled: {order.order_number}",
                    message=f"Order {order.order_number} was cancelled by the buyer.",
                    link=_tab_link('seller_orders'),
                )
            )

    return specs


def _order_cod_collection_updated(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer:
        return []

    metadata = entry.metadata or {}
    new_cod_status = metadata.get('new_cod_status')
    if new_cod_status != 'COLLECTED':
        return []

    return [
        NotificationSpec(
            recipient=order.buyer,
            title=f"COD Payment Collected: {order.order_number}",
            message=f"Cash payment for order {order.order_number} has been collected and verified.",
            link=_tab_link('my_orders'),
        )
    ]


# ---------------------------------------------------------------------------
# Workflow Resolvers: Shipments & Logistics
# ---------------------------------------------------------------------------

def _shipment_created(entry):
    from apps.marketplace.models import Shipment

    shipment = Shipment.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if shipment is None or not shipment.order or not shipment.order.buyer:
        return []

    metadata = entry.metadata or {}
    carrier = metadata.get('carrier') or shipment.carrier or 'Courier'
    tracking_number = metadata.get('tracking_number') or shipment.tracking_number
    tracking_info = f" (Tracking: {tracking_number})" if tracking_number else ""

    return [
        NotificationSpec(
            recipient=shipment.order.buyer,
            title=f"Shipment Dispatched: {shipment.shipment_number}",
            message=f"Your order {shipment.order.order_number} has been dispatched via {carrier}{tracking_info}.",
            link=_tab_link('my_orders'),
        )
    ]


def _shipment_status_updated(entry):
    from apps.marketplace.models import Shipment

    shipment = Shipment.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if shipment is None or not shipment.order or not shipment.order.buyer:
        return []

    metadata = entry.metadata or {}
    new_status = metadata.get('new_status') or shipment.status
    location = metadata.get('location')

    if new_status == 'DELIVERED':
        title = f"Shipment Delivered: {shipment.shipment_number}"
        message = f"Shipment {shipment.shipment_number} for order {shipment.order.order_number} has been delivered."
    else:
        title = f"Shipment Update: {shipment.shipment_number}"
        loc_str = f" at {location}" if location else ""
        message = f"Shipment {shipment.shipment_number} is now {new_status}{loc_str}."

    return [
        NotificationSpec(
            recipient=shipment.order.buyer,
            title=title,
            message=message,
            link=_tab_link('my_orders'),
        )
    ]


# ---------------------------------------------------------------------------
# Workflow Resolvers: Returns & Refunds
# ---------------------------------------------------------------------------

def _return_created(entry):
    from apps.marketplace.models import ReturnRequest

    req = ReturnRequest.objects.select_related('seller', 'order', 'buyer').filter(pk=entry.resource_id).first()
    if req is None or not req.seller:
        return []

    req_type = req.get_request_type_display() if hasattr(req, 'get_request_type_display') else req.request_type
    reason_label = req.get_reason_display() if hasattr(req, 'get_reason_display') else req.reason
    buyer_name = req.buyer.full_name if req.buyer else "A buyer"

    return [
        NotificationSpec(
            recipient=req.seller,
            title=f"New {req_type} Request: {req.request_number}",
            message=f"{buyer_name} requested a {req_type.lower()} for order {req.order.order_number}. Reason: {reason_label}.",
            link=_tab_link('seller_orders'),
        )
    ]


def _return_decision(entry):
    from apps.marketplace.models import ReturnRequest

    req = ReturnRequest.objects.select_related('buyer', 'order').filter(pk=entry.resource_id).first()
    if req is None or not req.buyer:
        return []

    req_type = req.get_request_type_display().lower() if hasattr(req, 'get_request_type_display') else req.request_type.lower()

    if entry.event_type == 'marketplace.return.approved':
        title = f"{req.get_request_type_display()} Approved: {req.request_number}"
        message = f"Your {req_type} for order {req.order.order_number} has been approved."
    else:
        title = f"{req.get_request_type_display()} Rejected: {req.request_number}"
        message = _with_reason(
            f"Your {req_type} for order {req.order.order_number} was rejected.",
            req.rejection_reason,
        )

    return [
        NotificationSpec(
            recipient=req.buyer,
            title=title,
            message=message,
            link=_tab_link('my_orders'),
        )
    ]


def _return_completed(entry):
    from apps.marketplace.models import ReturnRequest

    req = ReturnRequest.objects.select_related('buyer', 'order').filter(pk=entry.resource_id).first()
    if req is None or not req.buyer:
        return []

    return [
        NotificationSpec(
            recipient=req.buyer,
            title=f"Return Completed: {req.request_number}",
            message=f"Your return for order {req.order.order_number} has been completed and restocked.",
            link=_tab_link('my_orders'),
        )
    ]


def _refund_processed(entry):
    from apps.marketplace.models import Refund

    refund = (
        Refund.objects.select_related('order__buyer')
        .prefetch_related('order__items__listing__seller')
        .filter(pk=entry.resource_id)
        .first()
    )
    if refund is None or not refund.order or not refund.order.buyer:
        return []

    specs = [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Processed: {refund.refund_number}",
            message=f"A refund of {refund.currency} {refund.amount} for order {refund.order.order_number} has been processed via {refund.refund_method}.",
            link=_tab_link('my_orders'),
        )
    ]

    # Notify sellers associated with items on this order
    notified_sellers = set()
    for item in refund.order.items.all():
        seller = getattr(getattr(item, 'listing', None), 'seller', None)
        if seller and seller.id != refund.order.buyer_id and seller.id not in notified_sellers:
            notified_sellers.add(seller.id)
            specs.append(
                NotificationSpec(
                    recipient=seller,
                    title=f"Refund Processed: {refund.refund_number}",
                    message=f"A refund of {refund.currency} {refund.amount} for order {refund.order.order_number} has been processed ({refund.reason or 'customer refund'}).",
                    link=_tab_link('seller_orders'),
                )
            )

    return specs


def _refund_created(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if refund is None or not refund.order or not refund.order.buyer:
        return []

    return [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Initiated: {refund.refund_number}",
            message=f"A refund request of {refund.currency} {refund.amount} for order {refund.order.order_number} has been initiated and is awaiting processing.",
            link=_tab_link('my_orders'),
        )
    ]


def _refund_rejected(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if refund is None or not refund.order or not refund.order.buyer:
        return []

    reason = refund.failure_reason or 'Refund request declined by operations.'
    return [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Request Rejected: {refund.refund_number}",
            message=_with_reason(f"Your refund request for order {refund.order.order_number} was not approved.", reason),
            link=_tab_link('my_orders'),
        )
    ]


def _refund_failed(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if refund is None or not refund.order or not refund.order.buyer:
        return []

    reason = refund.failure_reason or 'Payment gateway declined refund transaction.'
    return [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Failed: {refund.refund_number}",
            message=f"A refund attempt of {refund.currency} {refund.amount} for order {refund.order.order_number} could not be completed. Reason: {reason}",
            link=_tab_link('my_orders'),
        )
    ]


# ---------------------------------------------------------------------------
# Workflow Resolvers: Disputes
# ---------------------------------------------------------------------------

def _dispute_created(entry):
    from apps.marketplace.models import Dispute

    dispute = Dispute.objects.select_related('seller', 'order', 'buyer').filter(pk=entry.resource_id).first()
    if dispute is None or not dispute.seller:
        return []

    category = dispute.get_category_display() if hasattr(dispute, 'get_category_display') else dispute.category

    return [
        NotificationSpec(
            recipient=dispute.seller,
            title=f"Dispute Opened: {dispute.dispute_number}",
            message=f"A dispute was opened for order {dispute.order.order_number} ({category}).",
            link=_tab_link('seller_orders'),
        )
    ]


def _dispute_status_updated(entry):
    from apps.marketplace.models import Dispute

    dispute = Dispute.objects.select_related('buyer', 'seller', 'order').filter(pk=entry.resource_id).first()
    if dispute is None:
        return []

    metadata = entry.metadata or {}
    new_status = metadata.get('new_status') or dispute.status
    resolution = metadata.get('resolution') or dispute.resolution
    notes = metadata.get('resolution_notes') or dispute.resolution_notes

    msg = f"Dispute {dispute.dispute_number} for order {dispute.order.order_number} status is now {new_status}."
    if resolution:
        msg = f"{msg} Decision: {resolution}."
    if notes:
        msg = f"{msg} Note: {notes}"

    specs = []
    if dispute.buyer and dispute.buyer_id != entry.actor_id:
        specs.append(
            NotificationSpec(
                recipient=dispute.buyer,
                title=f"Dispute Updated: {dispute.dispute_number}",
                message=msg,
                link=_tab_link('my_orders'),
            )
        )

    if dispute.seller and dispute.seller_id != entry.actor_id:
        specs.append(
            NotificationSpec(
                recipient=dispute.seller,
                title=f"Dispute Updated: {dispute.dispute_number}",
                message=msg,
                link=_tab_link('seller_orders'),
            )
        )

    return specs


def _dispute_message_added(entry):
    from apps.marketplace.models import Dispute

    dispute = Dispute.objects.select_related('buyer', 'seller', 'order').filter(pk=entry.resource_id).first()
    if dispute is None:
        return []

    specs = []
    if dispute.seller and entry.actor_id != dispute.seller_id:
        specs.append(
            NotificationSpec(
                recipient=dispute.seller,
                title=f"New Message on Dispute {dispute.dispute_number}",
                message=f"A new message was posted on dispute {dispute.dispute_number} for order {dispute.order.order_number}.",
                link=_tab_link('seller_orders'),
            )
        )

    if dispute.buyer and entry.actor_id != dispute.buyer_id:
        specs.append(
            NotificationSpec(
                recipient=dispute.buyer,
                title=f"New Message on Dispute {dispute.dispute_number}",
                message=f"A new message was posted on dispute {dispute.dispute_number} for order {dispute.order.order_number}.",
                link=_tab_link('my_orders'),
            )
        )

    return specs


# ---------------------------------------------------------------------------
# Workflow Resolvers: Reviews & Moderation
# ---------------------------------------------------------------------------

def _product_review_created(entry):
    from apps.marketplace.models import ProductReview

    review = ProductReview.objects.select_related('seller', 'listing', 'buyer').filter(pk=entry.resource_id).first()
    if review is None or not review.seller:
        return []

    buyer_name = review.buyer.full_name if review.buyer else "A verified buyer"
    part_name = review.listing.name if review.listing else "a product"

    return [
        NotificationSpec(
            recipient=review.seller,
            title=f"New Review: {part_name}",
            message=f"{buyer_name} left a {review.rating}-star review for '{part_name}'.",
            link=_tab_link('seller_orders'),
        )
    ]


def _review_replied(entry):
    from apps.marketplace.models import ProductReview, SellerReview

    if entry.resource_type == 'ProductReview' or entry.event_type == 'marketplace.productreview.replied':
        review = ProductReview.objects.select_related('buyer', 'listing').filter(pk=entry.resource_id).first()
        item_name = f"your review for '{review.listing.name}'" if review and review.listing else "your review"
    else:
        review = SellerReview.objects.select_related('buyer', 'seller').filter(pk=entry.resource_id).first()
        item_name = "your seller review"

    if review is None or not review.buyer:
        return []

    reply_preview = (review.seller_reply or '')[:120]
    return [
        NotificationSpec(
            recipient=review.buyer,
            title="Seller Replied to Your Review",
            message=f"The seller responded to {item_name}: \"{reply_preview}\"",
            link=_tab_link('my_orders'),
        )
    ]


def _review_moderated(entry):
    from apps.marketplace.models import ProductReview, SellerReview

    metadata = entry.metadata or {}
    action = metadata.get('action', '').upper()
    if action not in ('HIDE', 'REJECT'):
        return []

    if entry.resource_type == 'ProductReview':
        review = ProductReview.objects.select_related('buyer', 'listing').filter(pk=entry.resource_id).first()
        item_name = f"'{review.listing.name}'" if review and review.listing else "a product"
    else:
        review = SellerReview.objects.select_related('buyer', 'seller').filter(pk=entry.resource_id).first()
        item_name = "a seller"

    if review is None or not review.buyer:
        return []

    return [
        NotificationSpec(
            recipient=review.buyer,
            title="Review Moderation Notice",
            message=f"Your review for {item_name} was removed from public display by moderators.",
            link=_tab_link('my_orders'),
        )
    ]


# ---------------------------------------------------------------------------
# Phase 4: Customer Support & Ticketing Resolvers
# ---------------------------------------------------------------------------

def _support_ticket_created(entry):
    from apps.support.models import Ticket
    ticket = Ticket.objects.select_related('customer').filter(pk=entry.resource_id).first()
    if not ticket or not ticket.customer:
        return []
    return [
        NotificationSpec(
            recipient=ticket.customer,
            title="Support ticket received",
            message=f"Your support ticket {ticket.ticket_number} ('{ticket.subject}') has been received. Our team will review it shortly.",
            link=f"/platform?tab=my_tickets&ticket_id={ticket.id}",
        )
    ]


def _support_ticket_assigned(entry):
    from apps.support.models import Ticket
    ticket = Ticket.objects.select_related('assigned_to').filter(pk=entry.resource_id).first()
    if not ticket or not ticket.assigned_to:
        return []
    return [
        NotificationSpec(
            recipient=ticket.assigned_to,
            title="Support ticket assigned",
            message=f"You have been assigned ticket {ticket.ticket_number}: '{ticket.subject}'.",
            link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
        )
    ]


def _support_ticket_customer_replied(entry):
    from apps.support.models import Ticket
    ticket = Ticket.objects.select_related('assigned_to').filter(pk=entry.resource_id).first()
    if not ticket or not ticket.assigned_to:
        return []
    return [
        NotificationSpec(
            recipient=ticket.assigned_to,
            title="Customer replied to support ticket",
            message=f"Customer replied on ticket {ticket.ticket_number}: '{ticket.subject}'.",
            link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
        )
    ]


def _support_ticket_agent_replied(entry):
    meta = entry.metadata or {}
    if meta.get('is_internal'):
        # Internal notes are STRICTLY hidden from customers!
        return []
    from apps.support.models import Ticket
    ticket = Ticket.objects.select_related('customer').filter(pk=entry.resource_id).first()
    if not ticket or not ticket.customer:
        return []
    return [
        NotificationSpec(
            recipient=ticket.customer,
            title="New reply from Support Agent",
            message=f"A support agent has replied to your ticket {ticket.ticket_number}: '{ticket.subject}'.",
            link=f"/platform?tab=my_tickets&ticket_id={ticket.id}",
        )
    ]


def _support_ticket_status_updated(entry):
    from apps.support.models import Ticket
    ticket = Ticket.objects.select_related('customer').filter(pk=entry.resource_id).first()
    if not ticket or not ticket.customer:
        return []
    return [
        NotificationSpec(
            recipient=ticket.customer,
            title=f"Support ticket {ticket.status.lower()}",
            message=f"Your support ticket {ticket.ticket_number} is now marked as {ticket.status}.",
            link=f"/platform?tab=my_tickets&ticket_id={ticket.id}",
        )
    ]


def _support_ticket_sla_breached(entry):
    from apps.support.models import Ticket
    from apps.identity.models import User, RoleChoices
    from django.db import models

    ticket = Ticket.objects.select_related('assigned_to').filter(pk=entry.resource_id).first()
    if not ticket:
        return []

    recipients = []
    if ticket.assigned_to and ticket.assigned_to.is_active:
        recipients.append(ticket.assigned_to)
    else:
        leads = User.objects.filter(
            models.Q(user_roles__role__in=['SUPPORT_LEAD', RoleChoices.ADMIN])
            | models.Q(staff_profile__staff_role__code='SUPPORT_LEAD')
            | models.Q(is_superuser=True),
            is_active=True,
        ).distinct()
        recipients.extend(leads)

    unique_recipients = {r.id: r for r in recipients}
    specs = []
    for r in unique_recipients.values():
        specs.append(
            NotificationSpec(
                recipient=r,
                title="SLA breach notification",
                message=f"SLA threshold reached on ticket {ticket.ticket_number}: '{ticket.subject}'.",
                link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
            )
        )
    return specs


def _support_ticket_escalated(entry):
    from apps.support.models import Ticket, EscalationStageChoices
    from apps.identity.models import User, RoleChoices
    from django.db import models

    ticket = Ticket.objects.select_related('assigned_to', 'customer').filter(pk=entry.resource_id).first()
    if not ticket:
        return []

    meta = entry.metadata or {}
    stage = meta.get('escalation_stage') or ticket.escalation_stage
    reason = meta.get('reason') or ticket.escalation_reason or 'Ticket escalated'

    try:
        stage = int(stage)
    except (TypeError, ValueError):
        stage = 1

    stage_labels = {
        EscalationStageChoices.WARNING_75: "75% SLA Warning",
        EscalationStageChoices.BREACH_100: "100% SLA Breach",
        EscalationStageChoices.TIER_3: "Tier 3 Critical Escalation",
    }
    stage_desc = stage_labels.get(stage, f"Stage {stage}")

    def has_confidential_access(u):
        if not u or not u.is_active:
            return False
        if getattr(u, 'is_superuser', False) or (hasattr(u, 'has_role') and u.has_role(RoleChoices.ADMIN)):
            return True
        return bool(hasattr(u, 'has_permission') and u.has_permission('support.ticket.confidential'))

    recipients = []

    # 1. Notify assigned agent if assigned
    if ticket.assigned_to and ticket.assigned_to.is_active:
        if not ticket.is_confidential or has_confidential_access(ticket.assigned_to):
            recipients.append(ticket.assigned_to)

    # 2. Notify eligible Support Leads for unassigned tickets
    if not ticket.assigned_to:
        leads = User.objects.filter(
            models.Q(user_roles__role='SUPPORT_LEAD')
            | models.Q(staff_profile__staff_role__code='SUPPORT_LEAD'),
            is_active=True,
        ).distinct()
        for lead in leads:
            if not ticket.is_confidential or has_confidential_access(lead):
                recipients.append(lead)

    # 3. Notify Platform Admins for Tier 3 escalation
    if stage == EscalationStageChoices.TIER_3:
        admins = User.objects.filter(
            models.Q(user_roles__role=RoleChoices.ADMIN)
            | models.Q(is_superuser=True),
            is_active=True,
        ).distinct()
        for admin in admins:
            recipients.append(admin)

    # Deduplicate recipients by ID
    unique_recipients = {}
    for r in recipients:
        if r.id not in unique_recipients:
            unique_recipients[r.id] = r

    specs = []
    for r in unique_recipients.values():
        title = f"Ticket {ticket.ticket_number} Escalated - {stage_desc}"
        msg = f"Ticket {ticket.ticket_number} has reached {stage_desc}: {reason}"
        specs.append(NotificationSpec(
            recipient=r,
            title=title[:255],
            message=msg,
            link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
        ))

    return specs


def _workshop_refund_failed(entry):
    from apps.workshops.models import WorkshopRefund
    from apps.workshops.notification_helpers import (
        get_workshop_manager_recipients,
        workshop_manager_booking_link,
    )

    refund = (
        WorkshopRefund.objects.select_related('booking', 'booking__workshop', 'booking__workshop__organisation')
        .filter(pk=entry.resource_id)
        .first()
    )
    if not refund or not refund.booking:
        return []

    booking = refund.booking
    specs = []
    seen_ids = set()

    for mgr in get_workshop_manager_recipients(booking.workshop):
        seen_ids.add(mgr.id)
        specs.append(
            NotificationSpec(
                recipient=mgr,
                title=f"Workshop Refund Failed #{refund.refund_number}",
                message=(
                    f"Refund #{refund.refund_number} ({refund.currency} {refund.amount}) "
                    f"for booking #{booking.booking_number} failed: {refund.failure_reason or 'Gateway error'}."
                ),
                link=workshop_manager_booking_link(booking.id),
            )
        )

    for oversight in get_platform_staff_recipients(permission_code='workshop.oversight'):
        if oversight.id in seen_ids:
            continue
        seen_ids.add(oversight.id)
        specs.append(
            NotificationSpec(
                recipient=oversight,
                title=f"Escalation: Workshop Refund Failed #{refund.refund_number}",
                message=(
                    f"Refund #{refund.refund_number} ({refund.currency} {refund.amount}) for "
                    f"{booking.workshop.display_name} booking #{booking.booking_number} requires intervention."
                ),
                link=f"/platform?tab=admin_workshop_oversight&booking_id={booking.id}",
            )
        )

    return specs


def _workshop_refund_reconciled_succeeded(entry):
    from apps.workshops.models import WorkshopRefund
    from apps.workshops.notification_helpers import (
        buyer_workshop_booking_link,
        get_workshop_manager_recipients,
        workshop_manager_booking_link,
    )

    refund = (
        WorkshopRefund.objects.select_related(
            'booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation'
        )
        .filter(pk=entry.resource_id)
        .first()
    )
    if not refund or not refund.booking:
        return []

    booking = refund.booking
    specs = []
    if booking.buyer and booking.buyer.is_active:
        specs.append(
            NotificationSpec(
                recipient=booking.buyer,
                title=f"Refund Completed #{refund.refund_number}",
                message=(
                    f"Your refund of {refund.currency} {refund.amount} for booking "
                    f"#{booking.booking_number} has been confirmed."
                ),
                link=buyer_workshop_booking_link(booking.id),
            )
        )
    for mgr in get_workshop_manager_recipients(booking.workshop, exclude_user_id=booking.buyer_id):
        specs.append(
            NotificationSpec(
                recipient=mgr,
                title=f"Refund Reconciled #{refund.refund_number}",
                message=(
                    f"Refund #{refund.refund_number} ({refund.currency} {refund.amount}) for "
                    f"booking #{booking.booking_number} reconciled as succeeded."
                ),
                link=workshop_manager_booking_link(booking.id),
            )
        )
    return specs


# ---------------------------------------------------------------------------
# Priority 2 Workflow Resolvers: Missing Event Coverage
# ---------------------------------------------------------------------------

def _order_payment_failed(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer or not order.buyer.is_active:
        return []

    meta = entry.metadata or {}
    reason = meta.get('error') or meta.get('reason') or ''
    msg = _with_reason(
        f"Payment failed for order {order.order_number}. Please retry or use another payment method.",
        reason,
    )
    return [
        NotificationSpec(
            recipient=order.buyer,
            title=f"Payment Failed: {order.order_number}",
            message=msg,
            link=f"/platform?tab=my_orders&order_id={order.id}",
        )
    ]


def _order_payment_cancelled(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer or not order.buyer.is_active:
        return []

    return [
        NotificationSpec(
            recipient=order.buyer,
            title=f"Payment Cancelled: {order.order_number}",
            message=f"Payment session for order {order.order_number} was cancelled.",
            link=f"/platform?tab=my_orders&order_id={order.id}",
        )
    ]


def _order_late_payment_refunded(entry):
    from apps.marketplace.models import Order

    order = Order.objects.select_related('buyer').filter(pk=entry.resource_id).first()
    if order is None or not order.buyer:
        return []

    meta = entry.metadata or {}
    refund_ok = meta.get('refund_success', True)
    amount = meta.get('amount') or str(order.total_amount)
    currency = meta.get('currency') or order.currency
    specs = []
    if order.buyer.is_active:
        specs.append(
            NotificationSpec(
                recipient=order.buyer,
                title=f"Late Payment Auto-Refunded: {order.order_number}",
                message=(
                    f"Payment ({currency} {amount}) received after order {order.order_number} cancellation "
                    f"has been queued for automatic refund."
                ),
                link=f"/platform?tab=my_orders&order_id={order.id}",
            )
        )
    if refund_ok is False:
        for staff_user in get_platform_staff_recipients('order.refund', exclude_user_id=order.buyer_id):
            specs.append(
                NotificationSpec(
                    recipient=staff_user,
                    title=f"Escalation: Late Payment Refund Failed ({order.order_number})",
                    message=(
                        f"Automatic refund of {currency} {amount} for cancelled order {order.order_number} "
                        f"requires manual review."
                    ),
                    link="/platform?tab=admin_disputes_refunds",
                )
            )
    return specs


def _refund_approved(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if refund is None or not refund.order or not refund.order.buyer or not refund.order.buyer.is_active:
        return []

    return [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Approved: {refund.refund_number}",
            message=(
                f"Your refund of {refund.currency} {refund.amount} for order "
                f"{refund.order.order_number} has been approved and is being processed."
            ),
            link=f"/platform?tab=my_orders&order_id={refund.order_id}",
        )
    ]


def _refund_reconciled_success(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if refund is None or not refund.order or not refund.order.buyer or not refund.order.buyer.is_active:
        return []

    return [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Confirmed: {refund.refund_number}",
            message=(
                f"Your refund of {refund.currency} {refund.amount} for order "
                f"{refund.order.order_number} has been confirmed by the payment gateway."
            ),
            link=f"/platform?tab=my_orders&order_id={refund.order_id}",
        )
    ]


def _refund_reconciled_failed(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order').filter(pk=entry.resource_id).first()
    if refund is None:
        return []

    order_num = refund.order.order_number if refund.order else ''
    reason = refund.failure_reason or (entry.metadata or {}).get('reason', 'Gateway confirmation failed.')
    specs = []
    for staff_user in get_platform_staff_recipients('order.refund'):
        specs.append(
            NotificationSpec(
                recipient=staff_user,
                title=f"Refund Reconciliation Failed: {refund.refund_number}",
                message=(
                    f"Refund {refund.refund_number} ({refund.currency} {refund.amount}) "
                    f"for order {order_num} failed gateway reconciliation: {reason}"
                ),
                link="/platform?tab=admin_disputes_refunds",
            )
        )
    return specs


def _refund_manual_resolution(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order__buyer').filter(pk=entry.resource_id).first()
    if refund is None or not refund.order or not refund.order.buyer or not refund.order.buyer.is_active:
        return []

    return [
        NotificationSpec(
            recipient=refund.order.buyer,
            title=f"Refund Updated: {refund.refund_number}",
            message=(
                f"Refund {refund.refund_number} ({refund.currency} {refund.amount}) for order "
                f"{refund.order.order_number} was manually resolved by support operations."
            ),
            link=f"/platform?tab=my_orders&order_id={refund.order_id}",
        )
    ]


def _refund_gateway_timeout(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order').filter(pk=entry.resource_id).first()
    if refund is None:
        return []

    order_num = refund.order.order_number if refund.order else ''
    reason = refund.failure_reason or (entry.metadata or {}).get('error', 'Gateway request timed out.')
    return [
        NotificationSpec(
            recipient=staff_user,
            title=f"Refund Gateway Timeout: {refund.refund_number}",
            message=(
                f"Refund {refund.refund_number} ({refund.currency} {refund.amount}) "
                f"for order {order_num} timed out at the gateway and requires reconciliation: {reason}"
            ),
            link="/platform?tab=admin_disputes_refunds",
        )
        for staff_user in get_platform_staff_recipients('order.refund')
    ]


def _refund_webhook_conflict(entry):
    from apps.marketplace.models import Refund

    refund = Refund.objects.select_related('order').filter(pk=entry.resource_id).first()
    if refund is None:
        return []

    order_num = refund.order.order_number if refund.order else ''
    conflict_type = (entry.metadata or {}).get('conflict_type', 'WEBHOOK_CONFLICT')
    return [
        NotificationSpec(
            recipient=staff_user,
            title=f"Refund Reconciliation Conflict: {refund.refund_number}",
            message=(
                f"Refund {refund.refund_number} ({refund.currency} {refund.amount}) for order {order_num} "
                f"flagged a gateway webhook conflict ({conflict_type}). Manual financial reconciliation required."
            ),
            link="/platform?tab=admin_disputes_refunds",
        )
        for staff_user in get_platform_staff_recipients('order.refund')
    ]


def _vehicle_offer_withdrawn(entry):
    from apps.marketplace.models import VehiclePurchaseOffer

    offer = (
        VehiclePurchaseOffer.objects.select_related('seller', 'buyer', 'listing')
        .filter(pk=entry.resource_id)
        .first()
    )
    if offer is None:
        return []

    listing_title = offer.listing.title if offer.listing else 'Vehicle'
    reason = (entry.metadata or {}).get('reason', '')
    specs = []
    if entry.actor_id == offer.buyer_id and offer.seller and offer.seller.is_active:
        specs.append(
            NotificationSpec(
                recipient=offer.seller,
                title="Vehicle offer withdrawn",
                message=_with_reason(f"The buyer withdrew their offer on '{listing_title}'.", reason),
                link=_tab_link('seller_orders'),
            )
        )
    elif entry.actor_id == offer.seller_id and offer.buyer and offer.buyer.is_active:
        specs.append(
            NotificationSpec(
                recipient=offer.buyer,
                title="Dealer counteroffer withdrawn",
                message=_with_reason(f"The dealer withdrew their counteroffer on '{listing_title}'.", reason),
                link=_tab_link('my_orders'),
            )
        )
    return specs


def _seller_review_created(entry):
    from apps.marketplace.models import SellerReview

    review = SellerReview.objects.select_related('seller', 'buyer').filter(pk=entry.resource_id).first()
    if review is None or not review.seller or not review.seller.is_active:
        return []
    if review.seller_id == review.buyer_id or review.seller_id == entry.actor_id:
        return []

    buyer_name = review.buyer.full_name if review.buyer else "A verified buyer"
    return [
        NotificationSpec(
            recipient=review.seller,
            title="New Seller Rating Received",
            message=f"{buyer_name} left you a {review.rating}-star seller rating.",
            link=_tab_link('seller_orders'),
        )
    ]


def _catalogue_submission_pending(entry):
    if entry.event_type == 'catalogue.application.submitted':
        from apps.catalogue.models import VehicleCatalogueApplication, CatalogueApplicationStatusChoices

        app = VehicleCatalogueApplication.objects.select_related('seller').filter(pk=entry.resource_id).first()
        if app is None or app.status != CatalogueApplicationStatusChoices.PENDING:
            return []
        title = "New Catalogue Vehicle Application"
        vehicle = f"{app.make_name} {app.model_name}".strip()
        msg = f"A seller submitted '{vehicle}' for catalogue review."
        exclude_id = app.seller_id
    else:
        from apps.catalogue.models import CataloguePhotoProposal, CatalogueApplicationStatusChoices

        prop = (
            CataloguePhotoProposal.objects.select_related('seller', 'model')
            .filter(pk=entry.resource_id)
            .first()
        )
        if prop is None or prop.status != CatalogueApplicationStatusChoices.PENDING:
            return []
        title = "New Catalogue Photo Proposal"
        msg = f"A seller proposed a new catalogue photo for '{prop.model}'."
        exclude_id = prop.seller_id

    return [
        NotificationSpec(
            recipient=reviewer,
            title=title,
            message=msg,
            link="/platform?tab=admin_marketplace_review",
        )
        for reviewer in get_platform_staff_recipients('catalogue.review', exclude_user_id=exclude_id)
    ]


def _bulk_upload_retry_dispatched(entry):
    from apps.marketplace.models import BulkUploadJob

    job = BulkUploadJob.objects.select_related('seller').filter(pk=entry.resource_id).first()
    if job is None or not job.seller or not job.seller.is_active:
        return []
    if entry.actor_id == job.seller_id:
        return []

    return [
        NotificationSpec(
            recipient=job.seller,
            title="Bulk Upload Retry Queued",
            message=f"A retry for bulk upload '{job.filename}' has been queued for processing.",
            link=f"/platform?tab=seller_inventory&subtab=bulk_upload&job_id={job.id}",
        )
    ]


_WORKSHOP_GOVERNANCE_COPY = {
    'workshop.verified': ("Workshop Profile Verified", "Your workshop profile has been verified and approved."),
    'workshop.unverified': ("Workshop Verification Revoked", "Your workshop verification status was removed by platform operations."),
    'workshop.suspended': ("Workshop Bookings Suspended", "Your workshop booking intake has been suspended by platform operations."),
    'workshop.reactivated': ("Workshop Reactivated", "Your workshop is now active and accepting bookings again."),
}


def _workshop_governance_decision(entry):
    from apps.workshops.models import WorkshopProfile
    from apps.workshops.notification_helpers import get_workshop_manager_recipients

    wp = (
        WorkshopProfile.objects.select_related('organisation')
        .filter(pk=entry.resource_id)
        .first()
    )
    if wp is None or entry.event_type not in _WORKSHOP_GOVERNANCE_COPY:
        return []

    title, base_msg = _WORKSHOP_GOVERNANCE_COPY[entry.event_type]
    reason = (entry.metadata or {}).get('reason', '')
    msg = _with_reason(f"{wp.display_name}: {base_msg}", reason)
    return [
        NotificationSpec(
            recipient=mgr,
            title=title,
            message=msg,
            link=_tab_link('workshop_landing'),
        )
        for mgr in get_workshop_manager_recipients(wp, exclude_user_id=entry.actor_id)
    ]


def _workshop_quotation_deposit_paid(entry):
    from apps.workshops.models import WorkshopQuotation
    from apps.workshops.notification_helpers import (
        buyer_workshop_booking_link,
        get_workshop_manager_recipients,
        workshop_manager_booking_link,
    )

    quotation = (
        WorkshopQuotation.objects.select_related(
            'booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation'
        )
        .filter(pk=entry.resource_id)
        .first()
    )
    if not quotation or not quotation.booking:
        return []

    booking = quotation.booking
    specs = []
    buyer = booking.buyer
    if buyer and buyer.is_active:
        specs.append(
            NotificationSpec(
                recipient=buyer,
                title=f"Deposit Confirmed #{quotation.quotation_number}",
                message=(
                    f"Your deposit payment of {quotation.currency} {quotation.deposit_amount} for "
                    f"#{quotation.quotation_number} was successfully processed. Your booking is confirmed!"
                ),
                link=buyer_workshop_booking_link(booking.id, quotation_id=quotation.id),
            )
        )
    customer_label = (buyer.full_name or buyer.email) if buyer else 'Customer'
    for mgr in get_workshop_manager_recipients(booking.workshop, exclude_user_id=booking.buyer_id):
        specs.append(
            NotificationSpec(
                recipient=mgr,
                title=f"Quotation Deposit Received #{quotation.quotation_number}",
                message=(
                    f"Customer {customer_label} has paid the upfront deposit of "
                    f"{quotation.currency} {quotation.deposit_amount} for #{quotation.quotation_number}."
                ),
                link=workshop_manager_booking_link(booking.id),
            )
        )
    return specs


def _workshop_quotation_deposit_failed(entry):
    from apps.workshops.models import WorkshopQuotation
    from apps.workshops.notification_helpers import buyer_workshop_booking_link

    quotation = (
        WorkshopQuotation.objects.select_related('booking', 'booking__buyer')
        .filter(pk=entry.resource_id)
        .first()
    )
    if not quotation or not quotation.booking or not quotation.booking.buyer or not quotation.booking.buyer.is_active:
        return []

    error = (entry.metadata or {}).get('error', '')
    msg = _with_reason(
        f"Deposit payment for quotation #{quotation.quotation_number} (booking #{quotation.booking.booking_number}) could not be verified.",
        error,
    )
    return [
        NotificationSpec(
            recipient=quotation.booking.buyer,
            title=f"Deposit Payment Failed #{quotation.quotation_number}",
            message=msg,
            link=buyer_workshop_booking_link(quotation.booking_id, quotation_id=quotation.id),
        )
    ]


def _workshop_settlement_failed(entry):
    from apps.workshops.models import WorkOrder
    from apps.workshops.notification_helpers import buyer_workshop_booking_link

    wo = WorkOrder.objects.select_related('booking', 'buyer').filter(pk=entry.resource_id).first()
    if not wo or not wo.buyer or not wo.buyer.is_active:
        return []

    error = (entry.metadata or {}).get('error', '')
    msg = _with_reason(
        f"Final settlement payment for WorkOrder #{wo.work_order_number} could not be verified. Please retry payment.",
        error,
    )
    return [
        NotificationSpec(
            recipient=wo.buyer,
            title=f"Settlement Payment Failed #{wo.work_order_number}",
            message=msg,
            link=buyer_workshop_booking_link(wo.booking_id, work_order_id=wo.id),
        )
    ]


def _workshop_late_settlement_refunded(entry):
    from apps.workshops.models import WorkOrder
    from apps.workshops.notification_helpers import (
        buyer_workshop_booking_link,
        get_workshop_manager_recipients,
        workshop_manager_booking_link,
    )

    wo = (
        WorkOrder.objects.select_related('booking', 'buyer', 'workshop', 'workshop__organisation')
        .filter(pk=entry.resource_id)
        .first()
    )
    if not wo:
        return []

    meta = entry.metadata or {}
    amount = meta.get('amount', '')
    specs = []
    if wo.buyer and wo.buyer.is_active:
        specs.append(
            NotificationSpec(
                recipient=wo.buyer,
                title=f"Late Settlement Auto-Refunded #{wo.work_order_number}",
                message=(
                    f"Settlement payment ({amount}) received after WorkOrder #{wo.work_order_number} "
                    f"was closed/cancelled has been automatically refunded."
                ),
                link=buyer_workshop_booking_link(wo.booking_id, work_order_id=wo.id),
            )
        )
    if meta.get('refund_success') is False and wo.workshop:
        for mgr in get_workshop_manager_recipients(wo.workshop, exclude_user_id=wo.buyer_id):
            specs.append(
                NotificationSpec(
                    recipient=mgr,
                    title=f"Late Settlement Refund Attention #{wo.work_order_number}",
                    message=f"Automatic refund of {amount} on WorkOrder #{wo.work_order_number} requires attention.",
                    link=workshop_manager_booking_link(wo.booking_id),
                )
            )
    return specs


def _workshop_refund_processed(entry):
    from apps.workshops.models import WorkshopRefund
    from apps.workshops.notification_helpers import (
        buyer_workshop_booking_link,
        get_workshop_manager_recipients,
        workshop_manager_booking_link,
    )

    refund = (
        WorkshopRefund.objects.select_related(
            'booking', 'booking__buyer', 'booking__workshop', 'booking__workshop__organisation'
        )
        .filter(pk=entry.resource_id)
        .first()
    )
    if not refund or not refund.booking:
        return []

    booking = refund.booking
    specs = []
    if booking.buyer and booking.buyer.is_active and booking.buyer_id != entry.actor_id:
        specs.append(
            NotificationSpec(
                recipient=booking.buyer,
                title=f"Workshop Refund Processed #{refund.refund_number}",
                message=(
                    f"Your refund of {refund.currency} {refund.amount} for booking "
                    f"#{booking.booking_number} has been processed."
                ),
                link=buyer_workshop_booking_link(booking.id),
            )
        )
    for mgr in get_workshop_manager_recipients(
        booking.workshop,
        exclude_user_id=entry.actor_id,
    ):
        specs.append(
            NotificationSpec(
                recipient=mgr,
                title=f"Workshop Refund Issued #{refund.refund_number}",
                message=(
                    f"Refund #{refund.refund_number} ({refund.currency} {refund.amount}) "
                    f"for booking #{booking.booking_number} succeeded."
                ),
                link=workshop_manager_booking_link(booking.id),
            )
        )
    return specs


def _workshop_refund_gateway_timeout(entry):
    from apps.workshops.models import WorkshopRefund
    from apps.workshops.notification_helpers import (
        get_workshop_manager_recipients,
        workshop_manager_booking_link,
    )

    refund = (
        WorkshopRefund.objects.select_related('booking', 'booking__workshop', 'booking__workshop__organisation')
        .filter(pk=entry.resource_id)
        .first()
    )
    if not refund or not refund.booking:
        return []

    booking = refund.booking
    reason = refund.failure_reason or (entry.metadata or {}).get('error', 'Gateway timeout.')
    specs = []
    seen_ids = set()
    for mgr in get_workshop_manager_recipients(booking.workshop):
        seen_ids.add(mgr.id)
        specs.append(
            NotificationSpec(
                recipient=mgr,
                title=f"Workshop Refund Timeout #{refund.refund_number}",
                message=(
                    f"Refund #{refund.refund_number} ({refund.currency} {refund.amount}) for "
                    f"booking #{booking.booking_number} timed out at gateway and is queued for reconciliation: {reason}"
                ),
                link=workshop_manager_booking_link(booking.id),
            )
        )
    for staff_user in get_platform_staff_recipients(permission_code='order.refund'):
        if staff_user.id in seen_ids:
            continue
        seen_ids.add(staff_user.id)
        specs.append(
            NotificationSpec(
                recipient=staff_user,
                title=f"Workshop Refund Timeout #{refund.refund_number}",
                message=(
                    f"Refund #{refund.refund_number} ({refund.currency} {refund.amount}) for "
                    f"{booking.workshop.display_name} booking #{booking.booking_number} requires gateway reconciliation."
                ),
                link=f"/platform?tab=admin_workshop_oversight&booking_id={booking.id}",
            )
        )
    return specs


def _approval_request_created(entry):
    from apps.identity.models import ApprovalRequest

    req = ApprovalRequest.objects.select_related('requester').filter(pk=entry.resource_id).first()
    if req is None or req.status != 'PENDING':
        return []

    return [
        NotificationSpec(
            recipient=checker,
            title="Approval Request Requires Review",
            message=(
                f"Action '{req.action_type}' ({req.currency} {req.amount or '0.00'}) was submitted "
                f"for maker-checker approval."
            ),
            link="/platform?tab=admin_approvals",
        )
        for checker in get_platform_staff_recipients('finance.payout', exclude_user_id=req.requester_id)
    ]


def _approval_request_decision(entry):
    from apps.identity.models import ApprovalRequest

    req = ApprovalRequest.objects.select_related('requester').filter(pk=entry.resource_id).first()
    if req is None or not req.requester or not req.requester.is_active:
        return []
    if req.requester_id == entry.actor_id:
        return []

    if entry.event_type == 'approval.request.approved':
        if req.status not in ('APPROVED', 'EXECUTED'):
            return []
        title = "Approval Request Approved"
        message = f"Your request '{req.action_type}' ({req.target_type}) has been approved."
    else:
        if req.status != 'REJECTED':
            return []
        reason = req.rejection_reason or (entry.metadata or {}).get('rejection_reason', '')
        title = "Approval Request Rejected"
        message = _with_reason(f"Your request '{req.action_type}' ({req.target_type}) was rejected.", reason)

    return [
        NotificationSpec(
            recipient=req.requester,
            title=title,
            message=message,
            link="/platform?tab=admin_approvals",
        )
    ]


def _support_ticket_reassigned(entry):
    from apps.support.models import Ticket

    ticket = Ticket.objects.select_related('assigned_to').filter(pk=entry.resource_id).first()
    if not ticket:
        return []

    meta = entry.metadata or {}
    if meta.get('reason') == 'AGENT_DEACTIVATED' or not ticket.assigned_to:
        leads = get_platform_staff_recipients('support.ticket.assign', exclude_user_id=entry.actor_id)
        return [
            NotificationSpec(
                recipient=lead,
                title=f"Support Ticket Needs Reassignment: {ticket.ticket_number}",
                message=f"Ticket {ticket.ticket_number} ('{ticket.subject}') became unassigned and needs triage.",
                link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
            )
            for lead in leads
        ]

    if not ticket.assigned_to.is_active or ticket.assigned_to_id == entry.actor_id:
        return []

    return [
        NotificationSpec(
            recipient=ticket.assigned_to,
            title=f"Support Ticket Assigned: {ticket.ticket_number}",
            message=f"Ticket {ticket.ticket_number} ('{ticket.subject}') was reassigned to you.",
            link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
        )
    ]


def _support_ticket_attachment_uploaded(entry):
    from apps.support.models import Ticket

    ticket = Ticket.objects.select_related('customer', 'assigned_to').filter(pk=entry.resource_id).first()
    if not ticket:
        return []

    if entry.actor_id == ticket.customer_id:
        if ticket.assigned_to and ticket.assigned_to.is_active and ticket.assigned_to_id != entry.actor_id:
            return [
                NotificationSpec(
                    recipient=ticket.assigned_to,
                    title=f"New Attachment on {ticket.ticket_number}",
                    message=f"Customer added an attachment on ticket {ticket.ticket_number}: '{ticket.subject}'.",
                    link=f"/platform?tab=support_overview&ticket_id={ticket.id}",
                )
            ]
        return []

    if ticket.customer and ticket.customer.is_active and ticket.customer_id != entry.actor_id:
        return [
            NotificationSpec(
                recipient=ticket.customer,
                title=f"New Attachment on {ticket.ticket_number}",
                message=f"Support added an attachment on your ticket {ticket.ticket_number}: '{ticket.subject}'.",
                link=f"/platform?tab=my_tickets&ticket_id={ticket.id}",
            )
        ]
    return []


def _account_lifecycle_reactivated(entry):
    from apps.identity.models import User

    user = User.objects.filter(pk=entry.resource_id, is_active=True).first()
    if user is None or user.id == entry.actor_id:
        return []

    return [
        NotificationSpec(
            recipient=user,
            title="Account Reactivated",
            message="Your DriverXtra account access has been reactivated by platform administration.",
            link=_tab_link('profile'),
        )
    ]


EVENT_RESOLVERS = {
    # Phase 1 & 2
    'seller.application.submitted': _seller_application_submitted,
    'seller.application.approved': _seller_application_decision,
    'seller.application.rejected': _seller_application_decision,
    'seller.account.reactivated': _account_lifecycle_reactivated,
    'buyer.account.reactivated': _account_lifecycle_reactivated,
    'listing.approved': _listing_decision,
    'listing.rejected': _listing_decision,
    'listing.changes_requested': _listing_decision,
    'catalogue.application.submitted': _catalogue_submission_pending,
    'catalogue.application.approved': _catalogue_application_decision,
    'catalogue.application.rejected': _catalogue_application_decision,
    'catalogue.application.changes_requested': _catalogue_application_decision,
    'catalogue.photo_proposal.submitted': _catalogue_submission_pending,
    'catalogue.photo_proposal.approved': _photo_proposal_decision,
    'catalogue.photo_proposal.rejected': _photo_proposal_decision,
    'bulk_upload.retry_dispatched': _bulk_upload_retry_dispatched,
    'marketplace.vehicle_enquiry.created': _vehicle_enquiry_created,
    'marketplace.vehicle_enquiry.updated': _vehicle_enquiry_updated,
    'marketplace.vehicle_offer.submitted': _vehicle_offer_submitted,
    'marketplace.vehicle_offer.countered': _vehicle_offer_countered,
    'marketplace.vehicle_offer.accepted': _vehicle_offer_accepted,
    'marketplace.vehicle_offer.rejected': _vehicle_offer_rejected,
    'marketplace.vehicle_offer.withdrawn': _vehicle_offer_withdrawn,
    'marketplace.vehicle_offer.superseded': _vehicle_offer_superseded,
    'marketplace.vehicle_offer.expired': _vehicle_offer_expired,
    'marketplace.vehicle_order.created': _vehicle_order_created,
    'marketplace.vehicle_order.expired_cancelled': _vehicle_order_expired_cancelled,
    'marketplace.vehicle_order.payment_reminder': _vehicle_order_payment_reminder,
    'marketplace.vehicle_order.payment_reported': _vehicle_order_payment_reported,
    'marketplace.vehicle_order.payment_confirmed': _vehicle_order_payment_confirmed,
    'marketplace.vehicle_order.payment_rejected': _vehicle_order_payment_rejected,
    'marketplace.vehicle_order.payment_flagged': _vehicle_order_payment_flagged,
    'marketplace.vehicle_order.verification_warning_48h': _vehicle_order_verification_warning_48h,
    'marketplace.vehicle_order.verification_overdue_72h': _vehicle_order_verification_overdue_72h,
    'marketplace.vehicle_order.verification_escalated_120h': _vehicle_order_verification_escalated_120h,
    'marketplace.vehicle_document.submitted': _vehicle_document_submitted,
    'marketplace.vehicle_document.replacement_submitted': _vehicle_document_submitted,
    'marketplace.vehicle_document.approved': _vehicle_document_approved,
    'marketplace.vehicle_document.rejected': _vehicle_document_rejected,
    'marketplace.vehicle_document.expired': _vehicle_document_expired,
    'marketplace.vehicle_document.all_verified': _vehicle_document_all_verified,
    'marketplace.vehicle_order.ready_for_handover': _vehicle_order_ready_for_handover,
    'org.member.added': _org_member_added,

    # Orders & Payments
    'marketplace.order.created': _order_created,
    'marketplace.order.payment_verified': _order_payment_verified,
    'marketplace.order.payment_verification_failed': _order_payment_verification_failed,
    'marketplace.order.payment_failed': _order_payment_failed,
    'marketplace.order.payment_cancelled': _order_payment_cancelled,
    'marketplace.order.late_payment_refunded': _order_late_payment_refunded,
    'marketplace.order.late_webhook_refunded': _order_late_payment_refunded,
    'marketplace.order.status_updated': _order_status_updated,
    'marketplace.order.buyer_cancelled': _order_buyer_cancelled,
    'marketplace.order.cod_collection_updated': _order_cod_collection_updated,

    # Shipments & Logistics
    'marketplace.shipment.created': _shipment_created,
    'marketplace.shipment.status_updated': _shipment_status_updated,

    # Returns & Refunds
    'marketplace.return.created': _return_created,
    'marketplace.return.approved': _return_decision,
    'marketplace.return.rejected': _return_decision,
    'marketplace.return.completed': _return_completed,
    'marketplace.refund.created': _refund_created,
    'marketplace.refund.approved': _refund_approved,
    'marketplace.refund.processed': _refund_processed,
    'marketplace.refund.rejected': _refund_rejected,
    'marketplace.refund.failed': _refund_failed,
    'marketplace.refund.reconciled_success': _refund_reconciled_success,
    'marketplace.refund.reconciled_failed': _refund_reconciled_failed,
    'marketplace.refund.manual_resolution': _refund_manual_resolution,
    'marketplace.refund.gateway_timeout': _refund_gateway_timeout,
    'marketplace.refund.webhook_conflict': _refund_webhook_conflict,

    # Disputes
    'marketplace.dispute.created': _dispute_created,
    'marketplace.dispute.status_updated': _dispute_status_updated,
    'marketplace.dispute.message_added': _dispute_message_added,

    # Reviews & Moderation
    'marketplace.product_review.created': _product_review_created,
    'marketplace.seller_review.created': _seller_review_created,
    'marketplace.productreview.replied': _review_replied,
    'marketplace.sellerreview.replied': _review_replied,
    'marketplace.review.moderated': _review_moderated,

    # Approvals (Maker-Checker)
    'approval.request.created': _approval_request_created,
    'approval.request.approved': _approval_request_decision,
    'approval.request.rejected': _approval_request_decision,

    # Support Tickets
    'support.ticket.created': _support_ticket_created,
    'support.ticket.assigned': _support_ticket_assigned,
    'support.ticket.reassigned': _support_ticket_reassigned,
    'support.ticket.customer_replied': _support_ticket_customer_replied,
    'support.ticket.agent_replied': _support_ticket_agent_replied,
    'support.ticket.attachment_uploaded': _support_ticket_attachment_uploaded,
    'support.ticket.status_updated': _support_ticket_status_updated,
    'support.ticket.sla_breached': _support_ticket_sla_breached,
    'support.ticket.escalated': _support_ticket_escalated,

    # Workshop Governance, Payments & Refund Operations
    'workshop.verified': _workshop_governance_decision,
    'workshop.unverified': _workshop_governance_decision,
    'workshop.suspended': _workshop_governance_decision,
    'workshop.reactivated': _workshop_governance_decision,
    'workshop.quotation.deposit_paid': _workshop_quotation_deposit_paid,
    'workshop.quotation.deposit_failed': _workshop_quotation_deposit_failed,
    'workshop.work_order.settlement_failed': _workshop_settlement_failed,
    'workshop.work_order.late_settlement_refunded': _workshop_late_settlement_refunded,
    'workshop.refund.processed': _workshop_refund_processed,
    'workshop.refund.failed': _workshop_refund_failed,
    'workshop.refund.gateway_timeout': _workshop_refund_gateway_timeout,
    'workshop.refund.reconciled_failed': _workshop_refund_failed,
    'workshop.refund.reconciled_succeeded': _workshop_refund_reconciled_succeeded,
}


def process_audit_entry(entry) -> list:
    """Create notifications for one audit entry. Safe to call repeatedly for the same entry."""
    if entry.status != AuditLog.STATUS_ALLOWED:
        return []
    resolver = EVENT_RESOLVERS.get(entry.event_type)
    if resolver is None:
        return []

    created = []
    for spec in resolver(entry):
        notification = create_notification(
            recipient=spec.recipient,
            audit_entry=entry,
            title=spec.title,
            message=spec.message,
            link=spec.link,
        )
        if notification is not None:
            created.append(notification)
    return created


def handle_audit_log_saved(sender, instance, created, raw=False, **kwargs):
    """post_save receiver for AuditLog. Never raises into the business operation."""
    if not created or raw:
        return
    if instance.event_type not in EVENT_RESOLVERS or instance.status != AuditLog.STATUS_ALLOWED:
        return
    try:
        # Savepoint: a failure here rolls back only the notification work, not the caller's transaction.
        with transaction.atomic():
            process_audit_entry(instance)
    except Exception:
        logger.exception(
            "Failed to create notifications for audit entry %s (%s)",
            instance.id,
            instance.event_type,
        )

"""Notification category taxonomy, user preference resolution, and critical safeguard rules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Tuple


@dataclass(frozen=True)
class NotificationCategoryDefinition:
    key: str
    label: str
    description: str
    critical_note: str


PREFERENCE_CATEGORIES: Tuple[NotificationCategoryDefinition, ...] = (
    NotificationCategoryDefinition(
        key="orders",
        label="Orders & Vehicle Purchases",
        description="Order placement, shipments, delivery updates, vehicle offers, and verification documents.",
        critical_note="Critical vehicle verification overdue alerts (72h/120h) and payment flags always remain active.",
    ),
    NotificationCategoryDefinition(
        key="workshops",
        label="Workshops & Servicing",
        description="Booking confirmations, quotations, change orders, work order status, technician assignments, and QC.",
        critical_note="Workshop suspension and verification alerts always remain active.",
    ),
    NotificationCategoryDefinition(
        key="payments",
        label="Payments & Refunds",
        description="Deposits, settlement balances, return requests, refunds, and financial reconciliations.",
        critical_note="Failed payments, failed refunds, and dispute filings cannot be silenced.",
    ),
    NotificationCategoryDefinition(
        key="messages",
        label="Messages & Enquiries",
        description="Workshop chat messages and buyer vehicle listing enquiries.",
        critical_note="Active workshop chat and enquiry replies respect your channel choices.",
    ),
    NotificationCategoryDefinition(
        key="reviews",
        label="Reviews & Feedback",
        description="Product reviews, seller ratings, workshop reviews, and moderation notices.",
        critical_note="",
    ),
    NotificationCategoryDefinition(
        key="support_account",
        label="Account, Support & Operations",
        description="Support ticket updates, onboarding applications, bulk uploads, ads, team invites, and approvals.",
        critical_note="Security, account status, SLA escalations, onboarding decisions, and team additions always remain active.",
    ),
)

VALID_PREFERENCE_CATEGORY_KEYS = frozenset(cat.key for cat in PREFERENCE_CATEGORIES)

# Critical security, financial failure, escalation, and mandatory action events that
# must NEVER be silently muted by user preferences.
CRITICAL_EVENT_TYPES = frozenset({
    "marketplace.order.payment_failed",
    "marketplace.order.payment_verification_failed",
    "marketplace.order.late_payment_refunded",
    "marketplace.order.late_webhook_refunded",
    "marketplace.refund.failed",
    "marketplace.refund.reconciled_failed",
    "marketplace.refund.gateway_timeout",
    "marketplace.refund.webhook_conflict",
    "marketplace.dispute.created",
    "marketplace.vehicle_order.payment_rejected",
    "marketplace.vehicle_order.payment_flagged",
    "marketplace.vehicle_order.verification_overdue_72h",
    "marketplace.vehicle_order.verification_escalated_120h",
    "workshop.quotation.deposit_failed",
    "workshop.work_order.settlement_failed",
    "workshop.work_order.late_settlement_refunded",
    "workshop.refund.failed",
    "workshop.refund.reconciled_failed",
    "workshop.refund.gateway_timeout",
    "workshop.suspended",
    "workshop.unverified",
    "approval.request.created",
    "seller.application.approved",
    "seller.application.rejected",
    "seller.account.suspended",
    "seller.account.reactivated",
    "buyer.account.suspended",
    "buyer.account.reactivated",
    "support.ticket.sla_breached",
    "support.ticket.escalated",
    "org.member.added",
})


def is_critical_event(event_type: str | None) -> bool:
    return str(event_type or "").strip().lower() in CRITICAL_EVENT_TYPES


def get_preference_category_for_event(event_type: str | None) -> str:
    ev = str(event_type or "").strip().lower()
    if not ev:
        return "support_account"

    if (
        ev == "workshop.message.received"
        or ev.startswith("marketplace.vehicle_enquiry.")
        or ev == "marketplace.dispute.message_added"
    ):
        return "messages"

    if "review" in ev:
        return "reviews"

    if (
        ev.startswith("marketplace.refund.")
        or ev.startswith("marketplace.return.")
        or ev.startswith("marketplace.dispute.")
        or ev.startswith("marketplace.payment.")
        or ev.startswith("advertising.payment.")
        or ev.startswith("advertising.refund.")
        or ev.startswith("workshop.refund.")
        or ev.startswith("workshop.quotation.deposit_")
        or ev.startswith("workshop.work_order.balance_paid")
        or ev.startswith("workshop.work_order.settlement_")
        or ev.startswith("workshop.work_order.late_settlement_")
        or ev in {
            "marketplace.order.payment_verified",
            "marketplace.order.payment_verification_failed",
            "marketplace.order.payment_failed",
            "marketplace.order.payment_cancelled",
            "marketplace.order.cod_collection_updated",
            "marketplace.order.late_payment_refunded",
            "marketplace.order.late_webhook_refunded",
            "marketplace.vehicle_order.payment_reported",
            "marketplace.vehicle_order.payment_confirmed",
            "marketplace.vehicle_order.payment_rejected",
            "marketplace.vehicle_order.payment_flagged",
            "marketplace.vehicle_order.payment_reminder",
        }
    ):
        return "payments"

    if ev.startswith("workshop."):
        return "workshops"

    if (
        ev.startswith("marketplace.order.")
        or ev.startswith("marketplace.shipment.")
        or ev.startswith("marketplace.vehicle_order.")
        or ev.startswith("marketplace.vehicle_offer.")
        or ev.startswith("marketplace.vehicle_document.")
    ):
        return "orders"

    return "support_account"


def default_category_settings() -> Dict[str, Dict[str, bool]]:
    return {
        cat.key: {"in_app": True, "email": True}
        for cat in PREFERENCE_CATEGORIES
    }


def merge_category_settings(raw_settings: dict | None) -> Dict[str, Dict[str, bool]]:
    merged = default_category_settings()
    if not isinstance(raw_settings, dict):
        return merged

    for key in VALID_PREFERENCE_CATEGORY_KEYS:
        entry = raw_settings.get(key)
        if isinstance(entry, dict):
            if isinstance(entry.get("in_app"), bool):
                merged[key]["in_app"] = entry["in_app"]
            if isinstance(entry.get("email"), bool):
                merged[key]["email"] = entry["email"]
    return merged


def should_deliver_channels(recipient, event_type: str | None) -> Tuple[bool, bool, bool]:
    """Return (allow_in_app, allow_email, is_critical) for a recipient and event_type."""
    critical = is_critical_event(event_type)
    if critical:
        return True, True, True

    from apps.notifications.models import NotificationPreference

    pref = (
        NotificationPreference.objects.filter(user_id=recipient.id)
        .only("category_settings")
        .first()
    )
    if pref is None:
        return True, True, False

    category = get_preference_category_for_event(event_type)
    settings_map = merge_category_settings(pref.category_settings)
    channel_cfg = settings_map.get(category, {"in_app": True, "email": True})
    return bool(channel_cfg["in_app"]), bool(channel_cfg["email"]), False

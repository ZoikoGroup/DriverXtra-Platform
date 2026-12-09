import logging
from typing import Iterable, Optional
from urllib.parse import urlencode

from apps.notifications.services import create_notification
from apps.organisations.models import (
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.permissions import is_workshop_assignable_technician

logger = logging.getLogger(__name__)


def technician_work_order_link(
    work_order_id,
    task_id=None,
    booking_id=None,
    open_chat: bool = False,
) -> str:
    """Builds the canonical Technician Dashboard deep-link for a WorkOrder/task."""
    params = {"tab": "technician_dashboard"}
    if work_order_id:
        params["work_order_id"] = str(work_order_id)
    if task_id:
        params["task_id"] = str(task_id)
    if booking_id:
        params["booking_id"] = str(booking_id)
    if open_chat:
        params["open_chat"] = "1"
    return f"/platform?{urlencode(params)}"


def workshop_manager_booking_link(booking_id, open_chat: bool = False) -> str:
    """Builds a Workshop Operations Hub deep-link targeting a specific booking."""
    params = {
        "tab": "workshop_landing",
        "subtab": "bookings",
        "booking_id": str(booking_id),
    }
    if open_chat:
        params["open_chat"] = "1"
    return f"/platform?{urlencode(params)}"


def workshop_manager_work_order_link(work_order_id) -> str:
    """Builds a Workshop Operations Hub deep-link targeting a specific WorkOrder."""
    params = {
        "tab": "workshop_landing",
        "subtab": "work_orders",
        "work_order_id": str(work_order_id),
    }
    return f"/platform?{urlencode(params)}"


def buyer_workshop_booking_link(
    booking_id,
    work_order_id=None,
    quotation_id=None,
    change_order_id=None,
    open_chat: bool = False,
) -> str:
    """Builds a Buyer Workshops deep-link targeting the My Bookings sub-tab & booking."""
    params = {
        "tab": "workshops_browse",
        "subtab": "my_bookings",
        "booking_id": str(booking_id),
    }
    if work_order_id:
        params["work_order_id"] = str(work_order_id)
    if quotation_id:
        params["quotation_id"] = str(quotation_id)
    if change_order_id:
        params["change_order_id"] = str(change_order_id)
    if open_chat:
        params["open_chat"] = "1"
    return f"/platform?{urlencode(params)}"


def get_workshop_manager_recipients(workshop, exclude_user_id=None) -> list:
    """
    Returns deduplicated active OWNER and ADMIN manager Users for a workshop organisation.
    Never crosses organisation boundaries, excludes inactive/deactivated accounts,
    and optionally suppresses self-notifications for exclude_user_id.
    """
    if not workshop:
        return []
    org = getattr(workshop, "organisation", None)
    if not org or not getattr(org, "is_active", False):
        return []
    if getattr(org, "type", None) != OrganisationTypeChoices.WORKSHOP:
        return []

    recipients = {}
    memberships = (
        OrganisationMembership.objects.select_related("user")
        .filter(
            organisation=org,
            is_active=True,
            role__in=(OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN),
            user__is_active=True,
        )
    )
    for membership in memberships:
        user = membership.user
        if user and (exclude_user_id is None or user.id != exclude_user_id):
            recipients[user.id] = user

    # Preserve created_by owner fallback when no explicit inactive membership exists for them
    owner = getattr(org, "created_by", None)
    if (
        owner
        and getattr(owner, "is_active", False)
        and owner.id not in recipients
        and (exclude_user_id is None or owner.id != exclude_user_id)
    ):
        is_deactivated_member = OrganisationMembership.objects.filter(
            organisation=org,
            user_id=owner.id,
            is_active=False,
        ).exists()
        if not is_deactivated_member:
            recipients[owner.id] = owner

    return list(recipients.values())


def get_active_workshop_technician(user, workshop, exclude_user_id=None):
    """
    Returns user iff active on the platform, active operational member in this workshop
    organisation, and not equal to exclude_user_id.
    """
    if not user or not workshop:
        return None
    if exclude_user_id is not None and user.id == exclude_user_id:
        return None
    if not getattr(user, "is_active", False):
        return None
    if not is_workshop_assignable_technician(user, workshop):
        return None
    return user


def get_work_order_assigned_technicians(work_order, exclude_user_id=None) -> list:
    """
    Collects deduplicated active operational technicians assigned as lead_technician
    or assigned to any task on the given WorkOrder.
    """
    if not work_order or not getattr(work_order, "workshop", None):
        return []

    workshop = work_order.workshop
    candidates = []
    if getattr(work_order, "lead_technician", None):
        candidates.append(work_order.lead_technician)

    for task in work_order.tasks.select_related("assigned_technician").all():
        if task.assigned_technician:
            candidates.append(task.assigned_technician)

    unique = {}
    for candidate in candidates:
        valid = get_active_workshop_technician(candidate, workshop, exclude_user_id=exclude_user_id)
        if valid and valid.id not in unique:
            unique[valid.id] = valid
    return list(unique.values())


def dispatch_notifications(
    recipients: Iterable,
    *,
    audit_entry,
    title: str,
    message: str,
    link: str,
    resource_type: str,
    resource_id: str,
    event_type: str,
) -> list:
    """
    Dispatches one notification per unique recipient for an audit entry without raising
    failures into the caller's business flow.
    """
    if not audit_entry:
        return []

    created = []
    seen_ids = set()
    for recipient in recipients:
        if not recipient or recipient.id in seen_ids:
            continue
        seen_ids.add(recipient.id)
        try:
            notif = create_notification(
                recipient=recipient,
                audit_entry=audit_entry,
                title=title,
                message=message,
                link=link,
                resource_type=resource_type,
                resource_id=str(resource_id),
                event_type=event_type,
            )
            if notif is not None:
                created.append(notif)
        except Exception as exc:
            logger.warning("Failed to dispatch %s notification to %s: %s", event_type, getattr(recipient, "id", None), exc)
    return created

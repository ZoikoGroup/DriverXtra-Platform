from functools import partial
import logging
from urllib.parse import urlencode
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.db import transaction, models
from django.utils import timezone

from apps.notifications.models import EmailStatusChoices, Notification
from apps.notifications.services import _deliver_after_commit, email_enabled
from apps.organisations.models import OrganisationRoleChoices
from apps.workshops.models import (
    WorkshopBooking,
    WorkshopConversation,
    WorkshopMessage,
    WorkshopProfile,
    SenderTypeChoices,
)
from apps.workshops.notification_helpers import (
    buyer_workshop_booking_link,
    get_active_workshop_technician,
    get_work_order_assigned_technicians,
    get_workshop_manager_recipients,
    technician_work_order_link,
    workshop_manager_booking_link,
)
from apps.workshops.permissions import (
    WORKSHOP_MANAGER_ROLES,
    get_workshop_org_role,
    is_effective_platform_admin,
    is_platform_admin_or_staff,
    is_workshop_assigned_technician,
    is_workshop_context_active,
    is_workshop_manager,
)

logger = logging.getLogger(__name__)


def can_user_access_booking_conversation(user, booking: WorkshopBooking | None) -> bool:
    """
    Check if the user is permitted to access the conversation for a specific booking:
    - The booking customer (buyer)
    - Platform administrator or staff with 'workshop.oversight'
    - Active workshop OWNER/ADMIN of the workshop organisation in WORKSHOP context
    - Active TECHNICIAN of the workshop organisation ONLY when assigned to the booking
      or assigned as lead/task technician on its WorkOrder.
    """
    if not (user and getattr(user, "is_authenticated", False) and getattr(user, "is_active", False) and booking):
        return False
    if is_effective_platform_admin(user) or is_platform_admin_or_staff(user):
        return True
    if user.id == booking.buyer_id:
        return True
    if is_workshop_manager(user, booking.workshop):
        return True

    role = get_workshop_org_role(user, booking.workshop)
    if role != OrganisationRoleChoices.TECHNICIAN:
        return False
    if booking.assigned_technician_id == user.id:
        return True
    work_order = getattr(booking, "work_order", None)
    if work_order and is_workshop_assigned_technician(user, work_order):
        return True
    return False


def check_user_can_access_conversation(user, conversation: WorkshopConversation) -> bool:
    """
    Check if the user is a permitted participant for an existing conversation.
    """
    if not conversation:
        return False
    return can_user_access_booking_conversation(user, getattr(conversation, "booking", None))


def get_or_create_conversation_for_booking(booking: WorkshopBooking, user) -> WorkshopConversation:
    """
    Retrieves or initializes a persistent conversation thread for a booking.
    Enforces authorization check for the requesting user.
    """
    if not (user and user.is_authenticated):
        raise PermissionDenied("Authentication required to access conversation.")

    if not can_user_access_booking_conversation(user, booking):
        raise PermissionDenied("You are not authorized to access conversations for this booking.")

    conversation, _ = WorkshopConversation.objects.get_or_create(
        booking=booking,
        defaults={
            "workshop": booking.workshop,
            "buyer": booking.buyer,
        },
    )
    return conversation


def get_user_conversations(user):
    """
    Returns a queryset of conversations accessible to the given user,
    annotated with relevant counts and ordered by latest activity.
    """
    if not (user and user.is_authenticated and getattr(user, "is_active", False)):
        return WorkshopConversation.objects.none()

    if is_platform_admin_or_staff(user) or is_effective_platform_admin(user):
        return WorkshopConversation.objects.all().order_by("-last_message_at")

    # Workshops where user is an active manager (OWNER/ADMIN) vs assigned TECHNICIAN in active workshop context
    manager_workshop_ids = []
    tech_workshop_ids = []
    if is_workshop_context_active(user):
        manager_org_ids = user.organisation_memberships.filter(
            is_active=True,
            organisation__is_active=True,
            role__in=WORKSHOP_MANAGER_ROLES,
        ).values_list("organisation_id", flat=True)
        manager_workshop_ids = list(
            WorkshopProfile.objects.filter(organisation_id__in=manager_org_ids).values_list("id", flat=True)
        )

        tech_org_ids = user.organisation_memberships.filter(
            is_active=True,
            organisation__is_active=True,
            role=OrganisationRoleChoices.TECHNICIAN,
        ).values_list("organisation_id", flat=True)
        tech_workshop_ids = list(
            WorkshopProfile.objects.filter(organisation_id__in=tech_org_ids)
            .exclude(id__in=manager_workshop_ids)
            .values_list("id", flat=True)
        )

    tech_assignment_filter = models.Q(workshop_id__in=tech_workshop_ids) & (
        models.Q(booking__assigned_technician=user)
        | models.Q(booking__work_order__lead_technician=user)
        | models.Q(booking__work_order__tasks__assigned_technician=user)
    )

    return (
        WorkshopConversation.objects.filter(
            models.Q(buyer=user)
            | models.Q(workshop_id__in=manager_workshop_ids)
            | tech_assignment_filter
        )
        .select_related("booking", "workshop", "buyer")
        .order_by("-last_message_at")
        .distinct()
    )


def create_message(
    conversation: WorkshopConversation,
    sender,
    content: str,
    attachment_url: str = "",
) -> WorkshopMessage:
    """
    Persists a new message in PostgreSQL, updates conversation timestamps,
    broadcasts the event via Channels WebSocket, and alerts the counterparty.
    """
    if not check_user_can_access_conversation(sender, conversation):
        raise PermissionDenied("You are not authorized to send messages in this conversation.")

    clean_content = (content or "").strip()
    clean_attachment = (attachment_url or "").strip()
    if not clean_content and not clean_attachment:
        raise DjangoValidationError("Message content cannot be empty.")

    is_buyer = (sender.id == conversation.buyer_id)
    sender_type = SenderTypeChoices.BUYER if is_buyer else SenderTypeChoices.WORKSHOP

    with transaction.atomic():
        message = WorkshopMessage.objects.create(
            conversation=conversation,
            sender=sender,
            sender_type=sender_type,
            content=clean_content,
            attachment_url=clean_attachment,
        )
        conversation.last_message_at = message.created_at
        conversation.save(update_fields=["last_message_at", "updated_at"])

    # 1. Broadcast real-time message via Django Channels
    try:
        channel_layer = get_channel_layer()
        if channel_layer:
            sender_name = getattr(sender, "full_name", "") or getattr(sender, "email", "User")
            async_to_sync(channel_layer.group_send)(
                f"workshop_chat_{conversation.id}",
                {
                    "type": "chat_message",
                    "message": {
                        "id": str(message.id),
                        "conversation_id": str(conversation.id),
                        "sender_id": str(sender.id),
                        "sender_name": sender_name,
                        "sender_type": sender_type,
                        "content": message.content,
                        "attachment_url": message.attachment_url,
                        "is_read": message.is_read,
                        "read_at": None,
                        "created_at": message.created_at.isoformat(),
                    },
                },
            )
    except Exception as ws_err:
        logger.warning("Failed to broadcast WebSocket chat message: %s", ws_err)

    # 2. In-app notification to the counterparty (role-scoped links)
    try:
        booking = conversation.booking
        work_order = getattr(booking, "work_order", None) if booking else None
        booking_number = getattr(booking, "booking_number", "Booking")
        sender_name = getattr(sender, "full_name", "") or getattr(sender, "email", "User")
        preview = clean_content[:120] if clean_content else "Sent an attachment"

        recipient_targets = []
        if sender_type == SenderTypeChoices.BUYER:
            managers = get_workshop_manager_recipients(conversation.workshop, exclude_user_id=sender.id)
            seen_ids = set()
            for mgr in managers:
                seen_ids.add(mgr.id)
                recipient_targets.append((mgr, workshop_manager_booking_link(booking.id, open_chat=True)))

            tech_candidates = []
            if work_order:
                tech_candidates.extend(get_work_order_assigned_technicians(work_order, exclude_user_id=sender.id))
            if booking and booking.assigned_technician:
                valid_booking_tech = get_active_workshop_technician(
                    booking.assigned_technician,
                    conversation.workshop,
                    exclude_user_id=sender.id,
                )
                if valid_booking_tech:
                    tech_candidates.append(valid_booking_tech)

            for tech in tech_candidates:
                if tech.id in seen_ids:
                    continue
                seen_ids.add(tech.id)
                tech_link = (
                    technician_work_order_link(work_order.id, booking_id=booking.id, open_chat=True)
                    if work_order
                    else f"/platform?{urlencode({'tab': 'technician_dashboard', 'booking_id': str(booking.id), 'open_chat': '1'})}"
                )
                recipient_targets.append((tech, tech_link))
        else:
            if conversation.buyer and conversation.buyer_id != sender.id:
                buyer_link = buyer_workshop_booking_link(
                    booking.id,
                    work_order_id=(work_order.id if work_order else None),
                    open_chat=True,
                )
                recipient_targets.append((conversation.buyer, buyer_link))

        for recipient, target_link in recipient_targets:
            send_email = email_enabled() and bool(getattr(recipient, "email", ""))
            with transaction.atomic():
                notif, created = Notification.objects.get_or_create(
                    source_audit_id=message.id,
                    recipient=recipient,
                    defaults={
                        "event_type": "workshop.message.received",
                        "title": f"New Message #{booking_number}",
                        "message": f"{sender_name}: {preview}",
                        "link": target_link,
                        "resource_type": "WorkshopConversation",
                        "resource_id": str(conversation.id),
                        "email_status": EmailStatusChoices.PENDING if send_email else EmailStatusChoices.NOT_REQUIRED,
                    },
                )
                if created and send_email:
                    transaction.on_commit(partial(_deliver_after_commit, notif.id), robust=True)
    except Exception as notif_err:
        logger.warning("Failed to dispatch message in-app notification: %s", notif_err)

    return message


def mark_messages_as_read(conversation: WorkshopConversation, user) -> int:
    """
    Marks all unread messages from other participants as read,
    and broadcasts a read receipt to the WebSocket group.
    """
    if not check_user_can_access_conversation(user, conversation):
        raise PermissionDenied("You are not authorized to update messages in this conversation.")

    with transaction.atomic():
        updated = (
            WorkshopMessage.objects.filter(
                conversation=conversation,
                is_read=False,
            )
            .exclude(sender=user)
            .update(is_read=True, read_at=timezone.now())
        )

    if updated > 0:
        try:
            channel_layer = get_channel_layer()
            if channel_layer:
                async_to_sync(channel_layer.group_send)(
                    f"workshop_chat_{conversation.id}",
                    {
                        "type": "read_receipt",
                        "conversation_id": str(conversation.id),
                        "reader_id": str(user.id),
                        "read_at": timezone.now().isoformat(),
                    },
                )
        except Exception as ws_err:
            logger.warning("Failed to broadcast read receipt: %s", ws_err)

    return updated

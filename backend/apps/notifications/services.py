"""Notification creation and email delivery services.

In-app notifications are written in the caller's transaction (inside a savepoint).
Emails are only attempted after that transaction commits, and delivery failures are
recorded on the notification instead of being raised into the business request.
"""

import json
import logging
from functools import partial

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.conf import settings
from django.core.mail import send_mail
from django.db import models, transaction
from django.template.loader import render_to_string
from django.utils import timezone

from apps.notifications.models import Notification, EmailStatusChoices
from apps.notifications.preferences import should_deliver_channels
from common.email_config import ensure_email_delivery_configured

logger = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 500


def email_enabled() -> bool:
    return bool(getattr(settings, 'NOTIFICATIONS_EMAIL_ENABLED', False))


def realtime_enabled() -> bool:
    return bool(getattr(settings, 'NOTIFICATIONS_REALTIME_ENABLED', True))


def max_email_attempts() -> int:
    return int(getattr(settings, 'NOTIFICATIONS_EMAIL_MAX_ATTEMPTS', 5))


def get_platform_staff_recipients(permission_code: str | None = None, exclude_user_id=None) -> list:
    """Return deduplicated active platform ADMIN/superuser accounts and staff holding permission_code."""
    from apps.identity.models import User, RoleChoices

    query = (
        models.Q(is_superuser=True)
        | models.Q(user_roles__role__in=[RoleChoices.ADMIN, 'MARKETPLACE_ADMIN'])
    )
    if permission_code:
        query |= models.Q(
            staff_profile__staff_role__role_permissions__permission__code=permission_code
        )

    users = User.objects.filter(query, is_active=True).distinct()
    if exclude_user_id is not None:
        users = users.exclude(id=exclude_user_id)
    return list(users)


def build_absolute_link(link: str) -> str:
    if not link:
        return ''
    if link.startswith('http://') or link.startswith('https://'):
        return link
    frontend_url = getattr(settings, 'FRONTEND_URL', 'http://localhost:3000').rstrip('/')
    return f"{frontend_url}/{link.lstrip('/')}"


def _recipient_unread_count(recipient_id) -> int:
    return Notification.objects.filter(
        recipient_id=recipient_id,
        is_read=False,
        in_app_suppressed=False,
    ).count()


def _broadcast_notification_created(recipient_id, serialized_notification: dict):
    if not realtime_enabled():
        return
    try:
        channel_layer = get_channel_layer()
        if channel_layer is None:
            return
        from apps.notifications.consumers import user_notification_group_name

        async_to_sync(channel_layer.group_send)(
            user_notification_group_name(recipient_id),
            {
                'type': 'notification_created',
                'notification': serialized_notification,
                'unread_count': _recipient_unread_count(recipient_id),
            },
        )
    except Exception:
        logger.debug("Realtime notification broadcast skipped/failed for user %s", recipient_id, exc_info=True)


def broadcast_unread_count(recipient_id):
    if not realtime_enabled():
        return
    try:
        channel_layer = get_channel_layer()
        if channel_layer is None:
            return
        from apps.notifications.consumers import user_notification_group_name

        async_to_sync(channel_layer.group_send)(
            user_notification_group_name(recipient_id),
            {
                'type': 'unread_count_updated',
                'unread_count': _recipient_unread_count(recipient_id),
            },
        )
    except Exception:
        logger.debug("Realtime unread_count broadcast skipped/failed for user %s", recipient_id, exc_info=True)


def _deliver_notification_after_commit(
    notification_id,
    recipient_id,
    ws_payload: dict | None,
    send_email: bool,
):
    if ws_payload is not None:
        _broadcast_notification_created(recipient_id, ws_payload)
    if send_email:
        _deliver_after_commit(notification_id)


def create_notification(
    *,
    recipient,
    audit_entry,
    title: str,
    message: str = '',
    link: str = '',
    resource_type: str = '',
    resource_id: str = '',
    event_type: str = '',
):
    """Create one notification per (audit entry, recipient) and schedule real-time / email delivery.

    Respects per-user notification preferences while ensuring critical security and
    operational events cannot be silenced. Returns the notification, or None if
    suppressed completely or already created for this audit entry and recipient.
    """
    effective_event_type = event_type or audit_entry.event_type
    allow_in_app, allow_email, _is_critical = should_deliver_channels(recipient, effective_event_type)
    send_email = allow_email and email_enabled() and bool(recipient.email)

    if not allow_in_app and not send_email:
        return None

    with transaction.atomic():
        notification, created = Notification.objects.get_or_create(
            source_audit_id=audit_entry.id,
            recipient=recipient,
            defaults={
                'event_type': effective_event_type,
                'title': title[:255],
                'message': message,
                'link': link,
                'resource_type': resource_type or audit_entry.resource_type,
                'resource_id': str(resource_id or audit_entry.resource_id),
                'in_app_suppressed': not allow_in_app,
                'email_status': EmailStatusChoices.PENDING if send_email else EmailStatusChoices.NOT_REQUIRED,
            },
        )

    if not created:
        return None

    ws_payload = None
    if not notification.in_app_suppressed and realtime_enabled():
        from apps.notifications.serializers import NotificationSerializer
        ws_payload = json.loads(json.dumps(NotificationSerializer(notification).data, default=str))

    if ws_payload is not None or send_email:
        transaction.on_commit(
            partial(
                _deliver_notification_after_commit,
                notification.id,
                recipient.id,
                ws_payload,
                send_email,
            ),
            robust=True,
        )

    return notification


def _deliver_after_commit(notification_id):
    try:
        deliver_notification_email(notification_id)
    except Exception:
        logger.exception("Unexpected error delivering notification email %s", notification_id)


def _safe_error(exc: Exception) -> str:
    # Exception text from the mail backend (e.g. SMTP server response) never contains our
    # configured credentials; truncate to keep the record compact.
    return f"{exc.__class__.__name__}: {str(exc)}"[:MAX_ERROR_LENGTH]


def deliver_notification_email(notification_id) -> bool:
    """Attempt to email a PENDING or FAILED notification. Returns True if the email was sent."""
    with transaction.atomic():
        notification = (
            Notification.objects.select_for_update()
            .select_related('recipient')
            .filter(pk=notification_id)
            .first()
        )
        if notification is None:
            return False
        if notification.email_status not in (EmailStatusChoices.PENDING, EmailStatusChoices.FAILED):
            return False
        if notification.email_attempts >= max_email_attempts():
            return False

        recipient = notification.recipient
        _allow_in_app, allow_email, _is_critical = should_deliver_channels(recipient, notification.event_type)
        if not allow_email or not recipient.email:
            notification.email_status = EmailStatusChoices.NOT_REQUIRED
            notification.save(update_fields=['email_status', 'updated_at'])
            return False

        notification.email_attempts += 1

        context = {
            'recipient_name': recipient.first_name or recipient.full_name,
            'title': notification.title,
            'message': notification.message,
            'link': build_absolute_link(notification.link),
        }
        try:
            ensure_email_delivery_configured()
            send_mail(
                subject=f"DriverXtra: {notification.title}",
                message=render_to_string('notifications/email/notification.txt', context),
                from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'Info@driverxtra.com'),
                recipient_list=[recipient.email],
                fail_silently=False,
            )
        except Exception as exc:
            notification.email_status = EmailStatusChoices.FAILED
            notification.email_error = _safe_error(exc)
            notification.save(update_fields=['email_status', 'email_error', 'email_attempts', 'updated_at'])
            logger.warning(
                "Notification email failed (notification=%s, attempt=%s, error=%s)",
                notification.id,
                notification.email_attempts,
                exc.__class__.__name__,
            )
            return False

        notification.email_status = EmailStatusChoices.SENT
        notification.email_error = ''
        notification.emailed_at = timezone.now()
        notification.save(update_fields=['email_status', 'email_error', 'email_attempts', 'emailed_at', 'updated_at'])
        return True

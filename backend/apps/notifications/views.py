from functools import partial
from django.db import transaction
from django.utils import timezone
from rest_framework import generics, permissions, status, views
from rest_framework.exceptions import ValidationError as DRFValidationError
from rest_framework.response import Response

from apps.notifications.models import Notification, NotificationPreference
from apps.notifications.preferences import PREFERENCE_CATEGORIES, merge_category_settings
from apps.notifications.services import broadcast_unread_count, email_enabled
from apps.notifications.serializers import NotificationSerializer

TRUE_VALUES = {'true', '1', 'yes'}
FALSE_VALUES = {'false', '0', 'no'}


def recipient_notifications(user):
    """All notification queries are scoped to the authenticated recipient's visible inbox."""
    return Notification.objects.filter(recipient=user, in_app_suppressed=False)


class NotificationListView(generics.ListAPIView):
    """List the current user's notifications, newest first.

    GET /api/v1/notifications/
    GET /api/v1/notifications/?unread=true
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = NotificationSerializer

    def get_queryset(self):
        queryset = recipient_notifications(self.request.user).order_by('-created_at', '-id')
        unread_param = self.request.query_params.get('unread')
        if unread_param is not None:
            value = unread_param.strip().lower()
            if value in TRUE_VALUES:
                queryset = queryset.filter(is_read=False)
            elif value not in FALSE_VALUES:
                raise DRFValidationError({'unread': "Must be 'true' or 'false'."})
        event_type = self.request.query_params.get('event_type')
        if event_type:
            queryset = queryset.filter(event_type=event_type.strip())
        return queryset


class NotificationUnreadCountView(views.APIView):
    """Return the current user's unread notification count.

    GET /api/v1/notifications/unread-count/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        count = recipient_notifications(request.user).filter(is_read=False).count()
        return Response({"status": "success", "unread_count": count}, status=status.HTTP_200_OK)


class NotificationMarkReadView(views.APIView):
    """Mark one of the current user's notifications as read.

    POST /api/v1/notifications/<id>/read/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        notification = generics.get_object_or_404(recipient_notifications(request.user), id=id)
        if not notification.is_read:
            notification.is_read = True
            notification.read_at = timezone.now()
            notification.save(update_fields=['is_read', 'read_at', 'updated_at'])
            transaction.on_commit(partial(broadcast_unread_count, request.user.id), robust=True)
        return Response(
            {
                "status": "success",
                "message": "Notification marked as read.",
                "notification": NotificationSerializer(notification).data,
            },
            status=status.HTTP_200_OK,
        )


class NotificationMarkAllReadView(views.APIView):
    """Mark all of the current user's unread notifications as read.

    POST /api/v1/notifications/read-all/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        now = timezone.now()
        updated = recipient_notifications(request.user).filter(is_read=False).update(
            is_read=True,
            read_at=now,
            updated_at=now,
        )
        if updated:
            transaction.on_commit(partial(broadcast_unread_count, request.user.id), robust=True)
        return Response(
            {
                "status": "success",
                "message": "All notifications marked as read.",
                "updated_count": updated,
            },
            status=status.HTTP_200_OK,
        )


class NotificationDeleteView(views.APIView):
    """Delete one of the current user's notifications.

    DELETE /api/v1/notifications/<id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def delete(self, request, id):
        notification = generics.get_object_or_404(recipient_notifications(request.user), id=id)
        was_unread = not notification.is_read
        notification.delete()
        if was_unread:
            transaction.on_commit(partial(broadcast_unread_count, request.user.id), robust=True)
        return Response(
            {"status": "success", "message": "Notification deleted."},
            status=status.HTTP_200_OK,
        )


def _serialize_preferences_payload(pref: NotificationPreference) -> dict:
    merged = merge_category_settings(pref.category_settings)
    categories = [
        {
            "key": cat.key,
            "label": cat.label,
            "description": cat.description,
            "critical_note": cat.critical_note,
            "in_app": merged[cat.key]["in_app"],
            "email": merged[cat.key]["email"],
        }
        for cat in PREFERENCE_CATEGORIES
    ]
    return {
        "status": "success",
        "email_delivery_available": email_enabled(),
        "categories": categories,
    }


class NotificationPreferenceView(views.APIView):
    """Retrieve or update the authenticated user's notification channel preferences.

    GET /api/v1/notifications/preferences/
    PATCH /api/v1/notifications/preferences/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        pref, _ = NotificationPreference.objects.get_or_create(user=request.user)
        return Response(_serialize_preferences_payload(pref), status=status.HTTP_200_OK)

    def patch(self, request):
        updates = request.data.get("categories")
        if not isinstance(updates, dict) or not updates:
            raise DRFValidationError({"categories": "Must be a non-empty object keyed by category."})

        pref, _ = NotificationPreference.objects.get_or_create(user=request.user)
        merged = merge_category_settings(pref.category_settings)
        valid_keys = {cat.key for cat in PREFERENCE_CATEGORIES}

        for key, value in updates.items():
            if key not in valid_keys:
                raise DRFValidationError({"categories": f"Unknown notification category '{key}'."})
            if not isinstance(value, dict):
                raise DRFValidationError({"categories": f"Channel settings for '{key}' must be an object."})
            for channel in ("in_app", "email"):
                if channel in value:
                    if not isinstance(value[channel], bool):
                        raise DRFValidationError(
                            {"categories": f"'{key}.{channel}' must be a boolean."}
                        )
                    merged[key][channel] = value[channel]

        pref.category_settings = merged
        pref.save(update_fields=["category_settings", "updated_at"])
        return Response(_serialize_preferences_payload(pref), status=status.HTTP_200_OK)

import logging
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.contrib.auth import get_user_model

from apps.identity.authentication import is_account_usable
from apps.notifications.models import Notification

logger = logging.getLogger(__name__)

SESSION_INVALID_CLOSE_CODE = 4401


def user_notification_group_name(user_id) -> str:
    return f"user_notifications_{user_id}"


class NotificationConsumer(AsyncJsonWebsocketConsumer):
    """User-scoped WebSocket consumer for real-time notification delivery and unread count sync.

    Authorization & Isolation:
    - Enforces authenticated JWT users checked against active account status,
      ``session_version``, and ``active_role`` (via JWTAuthMiddleware + DB re-checks).
    - Users are bound exclusively to their own ``user_notifications_<user.id>`` group.
    - Client frames cannot subscribe to arbitrary user or organisation channels.
    """

    async def connect(self):
        self.user = self.scope.get("user")
        if not (self.user and self.user.is_authenticated):
            await self.close(code=SESSION_INVALID_CLOSE_CODE)
            return

        if not await self._session_still_valid():
            await self.close(code=SESSION_INVALID_CLOSE_CODE)
            return

        self.group_name = user_notification_group_name(self.user.id)
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        await self.accept()

        unread_count = await self._get_unread_count()
        await self.send_json({
            "type": "notification_sync",
            "unread_count": unread_count,
        })

    async def disconnect(self, close_code):
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)

    async def receive_json(self, content):
        if not await self._session_still_valid():
            await self._close_revoked_session()
            return

        action = content.get("action") if isinstance(content, dict) else None
        if action == "ping":
            await self.send_json({"type": "pong"})
        elif action == "sync":
            unread_count = await self._get_unread_count()
            await self.send_json({
                "type": "notification_sync",
                "unread_count": unread_count,
            })
        else:
            await self.send_json({
                "type": "error",
                "message": "Unsupported notification socket action.",
            })

    async def notification_created(self, event):
        if not await self._session_still_valid():
            await self._close_revoked_session()
            return
        await self.send_json({
            "type": "notification_created",
            "notification": event["notification"],
            "unread_count": event.get("unread_count"),
        })

    async def unread_count_updated(self, event):
        if not await self._session_still_valid():
            await self._close_revoked_session()
            return
        await self.send_json({
            "type": "unread_count_updated",
            "unread_count": event["unread_count"],
        })

    async def _close_revoked_session(self):
        if getattr(self, "_session_revoked", False):
            return
        self._session_revoked = True
        if hasattr(self, "group_name"):
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
        await self.close(code=SESSION_INVALID_CLOSE_CODE)

    @database_sync_to_async
    def _session_still_valid(self) -> bool:
        if getattr(self, "_session_revoked", False):
            return False
        user_id = getattr(self.user, "pk", None)
        if user_id is None:
            return False
        current = (
            get_user_model()
            .objects.filter(pk=user_id)
            .only("is_active", "status", "session_version", "is_superuser")
            .first()
        )
        if current is None or not is_account_usable(current):
            return False
        expected = self.scope.get("jwt_session_version", 0)
        if expected is None or current.session_version != expected:
            return False
        active_role = self.scope.get("jwt_active_role")
        if active_role and not current.has_role(active_role):
            return False
        return True

    @database_sync_to_async
    def _get_unread_count(self) -> int:
        return Notification.objects.filter(
            recipient_id=self.user.id,
            is_read=False,
            in_app_suppressed=False,
        ).count()

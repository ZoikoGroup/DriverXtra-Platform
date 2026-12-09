from decimal import Decimal

from asgiref.sync import async_to_sync
import pytest
from channels.db import database_sync_to_async
from channels.routing import URLRouter
from channels.testing import WebsocketCommunicator
from rest_framework_simplejwt.tokens import AccessToken

from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.marketplace.models import Order
import apps.notifications.routing
from apps.workshops.middleware import JWTAuthMiddlewareStack
import config.asgi  # noqa: F401
from platform_core.audit.writer import record_audit_entry


@database_sync_to_async
def _create_user_and_token(email: str, role: str):
    user = User.objects.create_user(
        email=email,
        password="Password123!",
        is_email_verified=True,
    )
    user.add_role(role)
    token = AccessToken.for_user(user)
    token["sv"] = user.session_version
    token["active_role"] = role
    return user, str(token)


@pytest.mark.django_db(transaction=True)
def test_websocket_notification_consumer_real_channels_auth_delivery_and_isolation(settings):
    settings.NOTIFICATIONS_REALTIME_ENABLED = True

    async def _run_test():
        app = JWTAuthMiddlewareStack(URLRouter(apps.notifications.routing.websocket_urlpatterns))

        # 1. Unauthenticated rejected with 4401
        anon_comm = WebsocketCommunicator(app, "/ws/notifications/")
        connected, code = await anon_comm.connect()
        assert not connected
        assert code == 4401

        user_a, token_a = await _create_user_and_token("wsa@p2.test", RoleChoices.BUYER)
        user_b, token_b = await _create_user_and_token("wsb@p2.test", RoleChoices.BUYER)

        comm_a = WebsocketCommunicator(app, f"/ws/notifications/?token={token_a}")
        comm_b = WebsocketCommunicator(app, f"/ws/notifications/?token={token_b}")

        ok_a, _ = await comm_a.connect()
        ok_b, _ = await comm_b.connect()
        assert ok_a and ok_b

        sync_a = await comm_a.receive_json_from()
        sync_b = await comm_b.receive_json_from()
        assert sync_a == {"type": "notification_sync", "unread_count": 0}
        assert sync_b == {"type": "notification_sync", "unread_count": 0}

        # Ping / Unsupported action check
        await comm_a.send_json_to({"action": "ping"})
        assert await comm_a.receive_json_from() == {"type": "pong"}

        await comm_a.send_json_to({"action": "subscribe", "user_id": str(user_b.id)})
        err_resp = await comm_a.receive_json_from()
        assert err_resp["type"] == "error"

        # Trigger notification ONLY for user_a -> user_a receives push, user_b receives nothing
        @database_sync_to_async
        def _emit_order_notif():
            ord_a = Order.objects.create(
                buyer=user_a,
                order_number="ORD-WS-A1",
                currency="GBP",
                subtotal_taxable_amount=Decimal("10.00"),
                total_tax_amount=Decimal("2.00"),
                total_amount=Decimal("12.00"),
            )
            record_audit_entry(
                event_type="marketplace.order.created",
                action="marketplace:order.create",
                resource_type="Order",
                resource_id=str(ord_a.id),
            )

        await _emit_order_notif()
        pushed = await comm_a.receive_json_from()
        assert pushed["type"] == "notification_created"
        assert pushed["unread_count"] == 1
        assert pushed["notification"]["event_type"] == "marketplace.order.created"
        assert await comm_b.receive_nothing(timeout=0.3)

        # Suspending user_a closes socket on next activity with 4401
        @database_sync_to_async
        def _suspend_a():
            User.objects.filter(pk=user_a.id).update(status=AccountStatusChoices.SUSPENDED)

        await _suspend_a()
        await comm_a.send_json_to({"action": "ping"})
        close_msg = await comm_a.receive_output(timeout=1)
        assert close_msg["type"] == "websocket.close"
        assert close_msg["code"] == 4401

        await comm_a.disconnect()
        await comm_b.disconnect()

    async_to_sync(_run_test)()

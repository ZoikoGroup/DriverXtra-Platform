from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock
from urllib.parse import parse_qs, urlparse
import uuid

import pytest
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.utils import timezone
from rest_framework import status
from rest_framework_simplejwt.tokens import AccessToken

from apps.catalogue.models import (
    CatalogueApplicationStatusChoices,
    CataloguePhotoProposal,
    VehicleMake,
    VehicleModel,
)
from apps.garage.models import GarageVehicle
from apps.identity.approval_service import ApprovalService
from apps.identity.models import (
    AccountStatusChoices,
    ApprovalRequest,
    ApprovalStatusChoices,
    Permission,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRolePermission,
    User,
)
from apps.marketplace.models import (
    BulkUploadJob,
    BulkUploadTypeChoices,
    ListingStatusChoices,
    Order,
    OrderStatusChoices,
    Refund,
    RefundMethodChoices,
    RefundStatusChoices,
    SellerReview,
    VehicleListing,
    VehicleOfferStatusChoices,
    VehicleOrder,
    VehicleOrderStatusChoices,
    VehiclePurchaseOffer,
)
from apps.notifications.consumers import user_notification_group_name
from apps.notifications.handlers import process_audit_entry
from apps.notifications.models import EmailStatusChoices, Notification, NotificationPreference
from apps.notifications.preferences import (
    PREFERENCE_CATEGORIES,
    get_preference_category_for_event,
    is_critical_event,
)
from apps.organisations.models import Organisation, OrganisationRoleChoices, OrganisationTypeChoices
from apps.support.models import Ticket, TicketStatusChoices
from apps.workshops.middleware import _authenticate_token
from apps.workshops.models import (
    BookingStatusChoices,
    LineItemTypeChoices,
    QuotationLineItem,
    WorkOrder,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopRefund,
    WorkshopRefundStatusChoices,
)
from platform_core.audit.models import AuditLog
from platform_core.audit.writer import record_audit_entry
from tests.quotation_states import make_quotation


def _parse_link(link: str):
    parsed = urlparse(link)
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    return parsed.path, params


@pytest.fixture(autouse=True)
def _fast_password_hashers(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def p2_env(db):
    buyer = User.objects.create_user(
        email="buyer@p2notif.test",
        password="Password123!",
        first_name="Bella",
        last_name="Buyer",
        is_email_verified=True,
    )
    buyer.add_role(RoleChoices.BUYER)

    seller = User.objects.create_user(
        email="seller@p2notif.test",
        password="Password123!",
        first_name="Sam",
        last_name="Seller",
        is_email_verified=True,
    )
    seller.add_role(RoleChoices.SELLER)

    owner = User.objects.create_user(
        email="owner@p2notif.test",
        password="Password123!",
        first_name="Olivia",
        last_name="Owner",
        is_email_verified=True,
    )
    owner.add_role(RoleChoices.WORKSHOP)

    ws_admin = User.objects.create_user(
        email="wsadmin@p2notif.test",
        password="Password123!",
        first_name="Adam",
        last_name="WSAdmin",
        is_email_verified=True,
    )
    ws_admin.add_role(RoleChoices.WORKSHOP)

    inactive_ws_admin = User.objects.create_user(
        email="wsinactive@p2notif.test",
        password="Password123!",
        is_email_verified=True,
    )
    inactive_ws_admin.add_role(RoleChoices.WORKSHOP)

    platform_admin = User.objects.create_user(
        email="admin@p2notif.test",
        password="Password123!",
        is_email_verified=True,
        is_staff=True,
        is_superuser=True,
    )
    platform_admin.add_role(RoleChoices.ADMIN)

    support_agent = User.objects.create_user(
        email="agent@p2notif.test",
        password="Password123!",
        is_email_verified=True,
        is_staff=True,
    )
    support_agent.add_role(RoleChoices.STAFF)

    org = Organisation.objects.create(
        name="P2 Precision Workshop",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner,
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    org.add_member(ws_admin, role=OrganisationRoleChoices.ADMIN)
    inactive_m = org.add_member(inactive_ws_admin, role=OrganisationRoleChoices.ADMIN)
    inactive_m.is_active = False
    inactive_m.save(update_fields=["is_active"])

    workshop = WorkshopProfile.objects.create(
        organisation=org,
        business_name="P2 Precision Workshop",
        city="London",
        country="GB",
        currency="GBP",
        is_verified=True,
        is_accepting_bookings=True,
        bay_capacity=2,
    )

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Audi",
        model="S4",
        year=2022,
        registration_plate="P2S4AUD",
        current_odometer=10000,
        odometer_unit="mi",
    )

    return {
        "buyer": buyer,
        "seller": seller,
        "owner": owner,
        "ws_admin": ws_admin,
        "inactive_ws_admin": inactive_ws_admin,
        "platform_admin": platform_admin,
        "support_agent": support_agent,
        "org": org,
        "workshop": workshop,
        "vehicle": vehicle,
    }


@pytest.mark.django_db
def test_p2_missing_event_coverage_orders_refunds_offers_reviews_catalogue_and_approvals(p2_env):
    buyer = p2_env["buyer"]
    seller = p2_env["seller"]
    owner = p2_env["owner"]
    ws_admin = p2_env["ws_admin"]
    inactive_ws_admin = p2_env["inactive_ws_admin"]
    platform_admin = p2_env["platform_admin"]
    support_agent = p2_env["support_agent"]

    # 1. Order payment failed, cancelled, and late-payment auto-refund failure escalation
    order = Order.objects.create(
        buyer=buyer,
        order_number="ORD-P2-1001",
        currency="GBP",
        subtotal_taxable_amount=Decimal("100.00"),
        total_tax_amount=Decimal("20.00"),
        total_amount=Decimal("120.00"),
        status=OrderStatusChoices.PENDING_CONFIRMATION,
    )
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="marketplace.order.payment_failed",
        action="marketplace:order.payment_fail",
        resource_type="Order",
        resource_id=str(order.id),
        metadata={"error": "Card declined"},
    )
    pay_fail_n = Notification.objects.get(
        recipient=buyer, event_type="marketplace.order.payment_failed"
    )
    assert _parse_link(pay_fail_n.link)[1] == {"tab": "my_orders", "order_id": str(order.id)}

    record_audit_entry(
        event_type="marketplace.order.payment_cancelled",
        action="marketplace:order.payment_cancel",
        resource_type="Order",
        resource_id=str(order.id),
    )
    assert Notification.objects.filter(
        recipient=buyer, event_type="marketplace.order.payment_cancelled"
    ).exists()

    Notification.objects.all().delete()
    record_audit_entry(
        event_type="marketplace.order.late_payment_refunded",
        action="marketplace:order.late_refund",
        resource_type="Order",
        resource_id=str(order.id),
        metadata={"refund_success": False, "amount": "120.00", "currency": "GBP"},
    )
    assert Notification.objects.filter(
        recipient=buyer, event_type="marketplace.order.late_payment_refunded"
    ).exists()
    esc_n = Notification.objects.get(
        recipient=platform_admin, event_type="marketplace.order.late_payment_refunded"
    )
    assert esc_n.link == "/platform?tab=admin_disputes_refunds"

    # 2. Marketplace Refund approved / reconciled_success / reconciled_failed / manual_resolution
    refund = Refund.objects.create(
        refund_number="REF-P2-1001",
        order=order,
        amount=Decimal("120.00"),
        currency="GBP",
        status=RefundStatusChoices.PROCESSING,
        refund_method=RefundMethodChoices.ORIGINAL_PAYMENT,
        failure_reason="Gateway timeout",
    )
    Notification.objects.all().delete()
    for ev in (
        "marketplace.refund.approved",
        "marketplace.refund.reconciled_success",
        "marketplace.refund.manual_resolution",
    ):
        record_audit_entry(
            event_type=ev,
            action="marketplace:refund.update",
            resource_type="Refund",
            resource_id=str(refund.id),
        )
        assert Notification.objects.filter(recipient=buyer, event_type=ev).exists()

    record_audit_entry(
        event_type="marketplace.refund.reconciled_failed",
        action="marketplace:refund.reconcile",
        resource_type="Refund",
        resource_id=str(refund.id),
    )
    assert Notification.objects.filter(
        recipient=platform_admin, event_type="marketplace.refund.reconciled_failed"
    ).exists()

    # 3. Vehicle offer withdrawn (buyer withdraws -> seller notified; self-suppressed for actor)
    make = VehicleMake.objects.create(name="BMW", is_active=True)
    model = VehicleModel.objects.create(make=make, name="M5", year_start=2021, is_active=True)
    listing = VehicleListing.objects.create(
        seller=seller,
        title="2022 BMW M5 Competition",
        make=make,
        model=model,
        year=2022,
        vin="WBSP2TEST00000001",
        price=Decimal("80000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )
    offer = VehiclePurchaseOffer.objects.create(
        listing=listing,
        buyer=buyer,
        seller=seller,
        status=VehicleOfferStatusChoices.WITHDRAWN,
        expires_at=timezone.now() + timedelta(days=2),
    )
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="marketplace.vehicle_offer.withdrawn",
        action="marketplace:vehicle_offer.withdraw",
        resource_type="VehiclePurchaseOffer",
        resource_id=str(offer.id),
        actor_id=buyer.id,
        metadata={"reason": "Found another car"},
    )
    assert Notification.objects.filter(
        recipient=seller, event_type="marketplace.vehicle_offer.withdrawn"
    ).exists()
    assert not Notification.objects.filter(
        recipient=buyer, event_type="marketplace.vehicle_offer.withdrawn"
    ).exists()

    # 4. Seller review created & Catalogue photo proposal submitted & Bulk retry dispatched by admin
    s_review = SellerReview.objects.create(
        order=order, buyer=buyer, seller=seller, rating=5, comment="Fast shipping!"
    )
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="marketplace.seller_review.created",
        action="marketplace:seller_review.create",
        resource_type="SellerReview",
        resource_id=str(s_review.id),
        actor_id=buyer.id,
    )
    assert Notification.objects.filter(
        recipient=seller, event_type="marketplace.seller_review.created"
    ).exists()

    proposal = CataloguePhotoProposal.objects.create(
        model=model,
        seller=seller,
        proposed_image_url="https://example.test/m5.jpg",
        status=CatalogueApplicationStatusChoices.PENDING,
    )
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="catalogue.photo_proposal.submitted",
        action="catalogue:photo_proposal.submit",
        resource_type="CataloguePhotoProposal",
        resource_id=str(proposal.id),
        actor_id=seller.id,
    )
    assert Notification.objects.filter(
        recipient=platform_admin, event_type="catalogue.photo_proposal.submitted"
    ).exists()
    assert not Notification.objects.filter(recipient=seller).exists()

    job = BulkUploadJob.objects.create(
        seller=seller,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="p2_retry.csv",
        file=SimpleUploadedFile("p2_retry.csv", b"make,model,year,price\n", content_type="text/csv"),
    )
    Notification.objects.all().delete()
    # Self retry suppressed, admin retry notifies seller
    record_audit_entry(
        event_type="bulk_upload.retry_dispatched",
        action="bulk_upload:retry",
        resource_type="BulkUploadJob",
        resource_id=str(job.id),
        actor_id=seller.id,
    )
    assert not Notification.objects.filter(recipient=seller).exists()
    record_audit_entry(
        event_type="bulk_upload.retry_dispatched",
        action="bulk_upload:retry",
        resource_type="BulkUploadJob",
        resource_id=str(job.id),
        actor_id=platform_admin.id,
    )
    retry_n = Notification.objects.get(recipient=seller, event_type="bulk_upload.retry_dispatched")
    assert _parse_link(retry_n.link)[1] == {
        "tab": "seller_inventory",
        "subtab": "bulk_upload",
        "job_id": str(job.id),
    }

    # 5. Workshop governance, quotation deposit failed, settlement failed, and refund processed
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="workshop.verified",
        action="admin:workshop.verify",
        resource_type="WorkshopProfile",
        resource_id=str(p2_env["workshop"].id),
        actor_id=platform_admin.id,
    )
    assert set(
        Notification.objects.filter(event_type="workshop.verified").values_list("recipient_id", flat=True)
    ) == {owner.id, ws_admin.id}
    assert not Notification.objects.filter(recipient=inactive_ws_admin).exists()

    booking = WorkshopBooking.objects.create(
        workshop=p2_env["workshop"],
        buyer=buyer,
        vehicle=p2_env["vehicle"],
        preferred_date=date.today() + timedelta(days=3),
        status=BookingStatusChoices.CONFIRMED,
    )
    quote = make_quotation(booking=booking, created_by=owner)
    QuotationLineItem.objects.create(
        quotation=quote,
        item_type=LineItemTypeChoices.LABOUR,
        description="Service",
        quantity=Decimal("1.00"),
        unit_price=Decimal("100.00"),
    )
    quote.recalculate_totals(commit=True)
    wo = WorkOrder.objects.create(
        booking=booking,
        quotation=quote,
        workshop=p2_env["workshop"],
        buyer=buyer,
        vehicle=p2_env["vehicle"],
        status=WorkOrderStatusChoices.ASSIGNED,
    )
    ws_refund = WorkshopRefund.objects.create(
        refund_number="RFND-P2-1001",
        booking=booking,
        amount=Decimal("40.00"),
        currency="GBP",
        gateway_provider="STRIPE",
        status=WorkshopRefundStatusChoices.SUCCEEDED,
        idempotency_key="p2-ws-rfnd-1",
    )

    Notification.objects.all().delete()
    record_audit_entry(
        event_type="workshop.quotation.deposit_failed",
        action="workshop:deposit_fail",
        resource_type="WorkshopQuotation",
        resource_id=str(quote.id),
        actor_id=buyer.id,
        metadata={"error": "3DS failed"},
    )
    dep_fail_n = Notification.objects.get(
        recipient=buyer, event_type="workshop.quotation.deposit_failed"
    )
    assert _parse_link(dep_fail_n.link)[1]["quotation_id"] == str(quote.id)

    record_audit_entry(
        event_type="workshop.work_order.settlement_failed",
        action="workshop:settlement_fail",
        resource_type="WorkOrder",
        resource_id=str(wo.id),
        actor_id=buyer.id,
        metadata={"error": "Insufficient funds"},
    )
    settle_fail_n = Notification.objects.get(
        recipient=buyer, event_type="workshop.work_order.settlement_failed"
    )
    assert _parse_link(settle_fail_n.link)[1]["work_order_id"] == str(wo.id)

    record_audit_entry(
        event_type="workshop.refund.processed",
        action="workshop:refund.process",
        resource_type="WorkshopRefund",
        resource_id=str(ws_refund.id),
        actor_id=owner.id,
    )
    assert Notification.objects.filter(
        recipient=buyer, event_type="workshop.refund.processed"
    ).exists()
    # Owner was actor -> self-suppressed; ws_admin gets manager notice
    assert Notification.objects.filter(
        recipient=ws_admin, event_type="workshop.refund.processed"
    ).exists()
    assert not Notification.objects.filter(
        recipient=owner, event_type="workshop.refund.processed"
    ).exists()

    # 6. Maker-Checker approvals + Support ticket reassignment & attachments
    Notification.objects.all().delete()
    app_req = ApprovalService.create_request(
        requester=support_agent,
        action_type="REFUND_PAYOUT",
        target_type="Refund",
        target_id=str(refund.id),
        amount=Decimal("120.00"),
        currency="GBP",
        reason="Manual payout",
    )
    assert Notification.objects.filter(
        recipient=platform_admin, event_type="approval.request.created"
    ).exists()
    assert not Notification.objects.filter(
        recipient=support_agent, event_type="approval.request.created"
    ).exists()

    ApprovalService.approve_request(app_req.id, approver=platform_admin, notes="Verified")
    assert Notification.objects.filter(
        recipient=support_agent, event_type="approval.request.approved"
    ).exists()

    ticket = Ticket.objects.create(
        ticket_number="TICK-20261208-P20001",
        customer=buyer,
        assigned_to=support_agent,
        subject="Support check",
        description="Checking P2 reassignment and attachment events.",
        status=TicketStatusChoices.IN_PROGRESS,
    )
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="support.ticket.reassigned",
        action="support:ticket.reassign",
        resource_type="Ticket",
        resource_id=str(ticket.id),
        actor_id=platform_admin.id,
    )
    reassigned_n = Notification.objects.get(
        recipient=support_agent, event_type="support.ticket.reassigned"
    )
    assert _parse_link(reassigned_n.link)[1] == {"tab": "support_overview", "ticket_id": str(ticket.id)}

    record_audit_entry(
        event_type="support.ticket.attachment_uploaded",
        action="support:attachment",
        resource_type="Ticket",
        resource_id=str(ticket.id),
        actor_id=buyer.id,
    )
    att_n = Notification.objects.get(
        recipient=support_agent, event_type="support.ticket.attachment_uploaded"
    )
    assert _parse_link(att_n.link)[1] == {"tab": "support_overview", "ticket_id": str(ticket.id)}


@pytest.mark.django_db
def test_duplicate_prevention_preserved_when_reprocessing_audit_entry(p2_env):
    order = Order.objects.create(
        buyer=p2_env["buyer"],
        order_number="ORD-P2-DEDUP",
        currency="GBP",
        subtotal_taxable_amount=Decimal("50.00"),
        total_tax_amount=Decimal("10.00"),
        total_amount=Decimal("60.00"),
    )
    entry = record_audit_entry(
        event_type="marketplace.order.payment_failed",
        action="marketplace:order.payment_fail",
        resource_type="Order",
        resource_id=str(order.id),
    )
    assert Notification.objects.filter(source_audit_id=entry.id, recipient=p2_env["buyer"]).count() == 1
    assert process_audit_entry(entry) == []
    assert Notification.objects.filter(source_audit_id=entry.id, recipient=p2_env["buyer"]).count() == 1


@pytest.mark.django_db
def test_notification_preferences_persistence_enforcement_and_critical_safeguard(
    settings, buyer_auth_client, buyer_user, seller_user, admin_auth_client, django_capture_on_commit_callbacks
):
    settings.NOTIFICATIONS_EMAIL_ENABLED = True
    settings.NOTIFICATIONS_REALTIME_ENABLED = True
    settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
    mail.outbox.clear()

    # 1. GET returns all 6 categories defaulted to True
    res = buyer_auth_client.get("/api/v1/notifications/preferences/")
    assert res.status_code == status.HTTP_200_OK
    payload = res.json()
    assert payload["email_delivery_available"] is True
    assert [c["key"] for c in payload["categories"]] == [c.key for c in PREFERENCE_CATEGORIES]
    assert all(c["in_app"] is True and c["email"] is True for c in payload["categories"])

    # 2. Invalid updates rejected cleanly
    assert buyer_auth_client.patch(
        "/api/v1/notifications/preferences/",
        {"categories": {"unknown_cat": {"in_app": False}}},
        format="json",
    ).status_code == status.HTTP_400_BAD_REQUEST
    assert buyer_auth_client.patch(
        "/api/v1/notifications/preferences/",
        {"categories": {"orders": {"in_app": "yes"}}},
        format="json",
    ).status_code == status.HTTP_400_BAD_REQUEST

    # 3. Disable in_app for 'orders' (keep email=True), disable BOTH for 'reviews' & 'payments'
    upd = buyer_auth_client.patch(
        "/api/v1/notifications/preferences/",
        {
            "categories": {
                "orders": {"in_app": False, "email": True},
                "reviews": {"in_app": False, "email": False},
                "payments": {"in_app": False, "email": False},
            }
        },
        format="json",
    )
    assert upd.status_code == status.HTTP_200_OK

    # Other user's preferences are completely unaffected
    admin_res = admin_auth_client.get("/api/v1/notifications/preferences/")
    assert all(c["in_app"] is True and c["email"] is True for c in admin_res.json()["categories"])

    # 4. Non-critical 'orders' with in_app=False, email=True:
    #    - Hidden from /notifications/ and /unread-count/
    #    - No WebSocket broadcast
    #    - Email still delivered!
    order = Order.objects.create(
        buyer=buyer_user,
        order_number="ORD-P2-PREF-1",
        currency="GBP",
        subtotal_taxable_amount=Decimal("80.00"),
        total_tax_amount=Decimal("16.00"),
        total_amount=Decimal("96.00"),
    )
    with mock.patch("apps.notifications.services._broadcast_notification_created") as ws_spy:
        with django_capture_on_commit_callbacks(execute=True):
            record_audit_entry(
                event_type="marketplace.order.status_updated",
                action="marketplace:order.status",
                resource_type="Order",
                resource_id=str(order.id),
                metadata={"new_status": "SHIPPED"},
            )
    assert ws_spy.call_count == 0
    assert buyer_auth_client.get("/api/v1/notifications/unread-count/").json()["unread_count"] == 0
    assert buyer_auth_client.get("/api/v1/notifications/").json()["results"] == []
    assert len(mail.outbox) == 1
    assert "ORD-P2-PREF-1" in mail.outbox[0].subject

    # 5. Non-critical 'reviews' with in_app=False, email=False: suppressed completely
    mail.outbox.clear()
    s_rev = SellerReview.objects.create(
        order=order, buyer=buyer_user, seller=seller_user, rating=5, seller_reply="Thanks!"
    )
    # Mute reviews for buyer too & verify buyer review_replied is suppressed when in_app=False & email=False
    with django_capture_on_commit_callbacks(execute=True):
        record_audit_entry(
            event_type="marketplace.sellerreview.replied",
            action="marketplace:review.reply",
            resource_type="SellerReview",
            resource_id=str(s_rev.id),
            actor_id=seller_user.id,
        )
    assert not Notification.objects.filter(
        recipient=buyer_user, event_type="marketplace.sellerreview.replied"
    ).exists()
    assert len(mail.outbox) == 0

    # 6. Critical event in 'payments' MUST NOT be silenced even when payments is {in_app: False, email: False}!
    assert get_preference_category_for_event("marketplace.order.payment_failed") == "payments"
    assert is_critical_event("marketplace.order.payment_failed") is True
    with mock.patch("apps.notifications.services._broadcast_notification_created") as ws_crit:
        with django_capture_on_commit_callbacks(execute=True):
            record_audit_entry(
                event_type="marketplace.order.payment_failed",
                action="marketplace:order.payment_fail",
                resource_type="Order",
                resource_id=str(order.id),
            )
    assert ws_crit.call_count == 1
    assert buyer_auth_client.get("/api/v1/notifications/unread-count/").json()["unread_count"] == 1
    assert len(mail.outbox) == 1
    assert "Payment Failed" in mail.outbox[0].subject


@pytest.mark.django_db
def test_realtime_broadcast_and_cross_user_isolation(settings, p2_env, buyer_auth_client, django_capture_on_commit_callbacks):
    settings.NOTIFICATIONS_REALTIME_ENABLED = True
    buyer = p2_env["buyer"]
    seller = p2_env["seller"]

    # Map buyer auth client to p2_env['buyer']
    buyer_auth_client.force_authenticate(user=buyer)

    order = Order.objects.create(
        buyer=buyer,
        order_number="ORD-P2-WS-1",
        currency="GBP",
        subtotal_taxable_amount=Decimal("40.00"),
        total_tax_amount=Decimal("8.00"),
        total_amount=Decimal("48.00"),
    )

    mock_layer = mock.MagicMock()
    captured = []

    def fake_async_to_sync(fn):
        def wrapper(*args, **kwargs):
            captured.append((args, kwargs))
        return wrapper

    with mock.patch("apps.notifications.services.get_channel_layer", return_value=mock_layer), mock.patch(
        "apps.notifications.services.async_to_sync", side_effect=fake_async_to_sync
    ):
        with django_capture_on_commit_callbacks(execute=True):
            record_audit_entry(
                event_type="marketplace.order.created",
                action="marketplace:order.create",
                resource_type="Order",
                resource_id=str(order.id),
            )

    assert len(captured) == 1
    (group_name, event_payload), _ = captured[0]
    assert group_name == user_notification_group_name(buyer.id)
    assert group_name != user_notification_group_name(seller.id)
    assert event_payload["type"] == "notification_created"
    assert event_payload["unread_count"] == 1
    assert event_payload["notification"]["event_type"] == "marketplace.order.created"

    # Mark read pushes unread_count_updated == 0 scoped strictly to buyer's channel group
    captured.clear()
    notif_id = event_payload["notification"]["id"]
    with mock.patch("apps.notifications.services.get_channel_layer", return_value=mock_layer), mock.patch(
        "apps.notifications.services.async_to_sync", side_effect=fake_async_to_sync
    ):
        with django_capture_on_commit_callbacks(execute=True):
            res = buyer_auth_client.post(f"/api/v1/notifications/{notif_id}/read/")
    assert res.status_code == status.HTTP_200_OK
    assert len(captured) == 1
    (group2, payload2), _ = captured[0]
    assert group2 == user_notification_group_name(buyer.id)
    assert payload2 == {"type": "unread_count_updated", "unread_count": 0}


@pytest.mark.django_db
def test_websocket_jwt_auth_middleware_enforces_active_user_session_version_and_role(p2_env):
    buyer = p2_env["buyer"]
    token = AccessToken.for_user(buyer)
    token["sv"] = buyer.session_version
    token["active_role"] = RoleChoices.BUYER

    # 1. Valid JWT passes
    auth_user, sv = _authenticate_token(str(token))
    assert auth_user.id == buyer.id
    assert sv == buyer.session_version

    # 2. Tampered / invalid JWT fails cleanly
    anon, _ = _authenticate_token("not.a.valid.jwt")
    assert not anon.is_authenticated

    # 3. Suspended user (trigger increments session_version & sets status=SUSPENDED) rejected
    buyer.status = AccountStatusChoices.SUSPENDED
    buyer.save(update_fields=["status"])
    rejected_user, _ = _authenticate_token(str(token))
    assert not rejected_user.is_authenticated


@pytest.mark.django_db
def test_p1_webhook_timeout_conflict_and_120h_order_view_notifications(p2_env):
    """Covers workshop deposit webhook, order payment_failed webhook, refund timeout/conflict resolvers, and order.view 120h escalation."""
    import json
    from apps.marketplace.payments.service import PaymentService

    buyer = p2_env["buyer"]
    seller = p2_env["seller"]
    owner = p2_env["owner"]
    ws_admin = p2_env["ws_admin"]
    ws = p2_env["workshop"]
    gv = p2_env["vehicle"]
    platform_admin = p2_env["platform_admin"]

    # Staff user with ONLY order.view permission (no order.refund) must receive 120h escalation alerts
    view_perm, _ = Permission.objects.get_or_create(code="order.view", defaults={"name": "View Orders"})
    mon_role = StaffRole.objects.create(name="Order Monitor Role")
    StaffRolePermission.objects.create(staff_role=mon_role, permission=view_perm)
    monitor_staff = User.objects.create_user(
        email="ordermonitor@p2notif.test",
        password="Password123!",
        first_name="Order",
        last_name="Monitor",
        is_staff=True,
        is_email_verified=True,
    )
    monitor_staff.add_role(RoleChoices.STAFF)
    StaffProfile.objects.create(user=monitor_staff, staff_role=mon_role)

    make, _ = VehicleMake.objects.get_or_create(name="Audi")
    model, _ = VehicleModel.objects.get_or_create(
        make=make,
        name="RS6",
        defaults={"year_start": 2020},
    )
    veh = VehicleListing.objects.create(
        seller=seller,
        title="2023 Audi RS6",
        make=make,
        model=model,
        year=2023,
        vin="WUAP1NOTIF0000001",
        price=Decimal("85000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )
    offer = VehiclePurchaseOffer.objects.create(
        listing=veh,
        buyer=buyer,
        seller=seller,
        status=VehicleOfferStatusChoices.ACCEPTED,
        agreed_price=Decimal("83000.00"),
        currency="GBP",
        expires_at=timezone.now() + timedelta(days=2),
    )
    v_order = VehicleOrder.objects.create(
        order_number="VORD-P1-MON120",
        listing=veh,
        accepted_offer=offer,
        buyer=buyer,
        seller=seller,
        status=VehicleOrderStatusChoices.PAYMENT_SUBMITTED,
        agreed_price=Decimal("83000.00"),
        currency="GBP",
        payment_deadline=timezone.now() + timedelta(days=2),
    )

    Notification.objects.all().delete()
    record_audit_entry(
        event_type="marketplace.vehicle_order.verification_escalated_120h",
        action="vehicle_order:escalate",
        resource_type="VehicleOrder",
        resource_id=str(v_order.id),
    )
    assert Notification.objects.filter(
        recipient=monitor_staff,
        event_type="marketplace.vehicle_order.verification_escalated_120h",
    ).exists()

    # Order payment_failed webhook -> emits marketplace.order.payment_failed audit + buyer notification
    order = Order.objects.create(
        buyer=buyer,
        order_number="ORD-P1-WHFAIL",
        currency="GBP",
        payment_reference="pi_whfail_001",
        subtotal_taxable_amount=Decimal("100.00"),
        total_tax_amount=Decimal("20.00"),
        total_amount=Decimal("120.00"),
    )
    Notification.objects.all().delete()
    wh_body = json.dumps({
        "id": f"evt_p1_fail_{uuid.uuid4().hex[:6]}",
        "type": "payment_intent.payment_failed",
        "data": {"object": {"id": "pi_whfail_001", "metadata": {"order_number": order.order_number}}},
    }).encode("utf-8")
    with mock.patch("apps.marketplace.payments.stripe_provider.StripePaymentProvider.verify_webhook") as mock_vw:
        mock_vw.return_value = (True, f"evt_p1_fail_{uuid.uuid4().hex[:6]}", "payment_intent.payment_failed", json.loads(wh_body))
        ok_wh, code_wh, _ = PaymentService.process_webhook("STRIPE", wh_body, {})
    assert ok_wh is True and code_wh == 200
    assert Notification.objects.filter(
        recipient=buyer,
        event_type="marketplace.order.payment_failed",
    ).exists()

    # Marketplace refund gateway_timeout + webhook_conflict + workshop refund gateway_timeout + deposit_paid
    m_refund = Refund.objects.create(
        order=order,
        refund_number="RFND-P1-TMO",
        amount=Decimal("50.00"),
        currency="GBP",
        status=RefundStatusChoices.PROCESSING_UNKNOWN,
        refund_method=RefundMethodChoices.ORIGINAL_PAYMENT,
        gateway_provider="STRIPE",
        idempotency_key="rfnd-p1-tmo",
        created_by=buyer,
    )
    booking = WorkshopBooking.objects.create(
        workshop=ws,
        buyer=buyer,
        vehicle=gv,
        preferred_date=date.today(),
        status=BookingStatusChoices.CONFIRMED,
    )
    quote = make_quotation(
        booking=booking,
        quotation_number="Q-P1-DEPPAID",
        currency="GBP",
        requires_deposit=True,
        deposit_amount=Decimal("30.00"),
        total_amount=Decimal("100.00"),
    )
    ws_refund = WorkshopRefund.objects.create(
        booking=booking,
        refund_number="WRFND-P1-TMO",
        amount=Decimal("30.00"),
        currency="GBP",
        gateway_provider="STRIPE",
        status=WorkshopRefundStatusChoices.PROCESSING_UNKNOWN,
        idempotency_key="wrfnd-p1-tmo",
    )

    Notification.objects.all().delete()
    record_audit_entry(
        event_type="marketplace.refund.gateway_timeout",
        action="refund:timeout",
        resource_type="Refund",
        resource_id=str(m_refund.id),
    )
    record_audit_entry(
        event_type="marketplace.refund.webhook_conflict",
        action="refund:conflict",
        resource_type="Refund",
        resource_id=str(m_refund.id),
    )
    record_audit_entry(
        event_type="workshop.refund.gateway_timeout",
        action="workshop:refund.timeout",
        resource_type="WorkshopRefund",
        resource_id=str(ws_refund.id),
    )
    record_audit_entry(
        event_type="workshop.quotation.deposit_paid",
        action="workshop:quotation.deposit_paid",
        resource_type="WorkshopQuotation",
        resource_id=str(quote.id),
    )

    assert Notification.objects.filter(
        recipient=platform_admin, event_type="marketplace.refund.gateway_timeout"
    ).exists()
    assert Notification.objects.filter(
        recipient=platform_admin, event_type="marketplace.refund.webhook_conflict"
    ).exists()
    assert Notification.objects.filter(
        recipient=ws_admin, event_type="workshop.refund.gateway_timeout"
    ).exists()
    assert Notification.objects.filter(
        recipient=buyer, event_type="workshop.quotation.deposit_paid"
    ).exists()
    assert Notification.objects.filter(
        recipient=owner, event_type="workshop.quotation.deposit_paid"
    ).exists()

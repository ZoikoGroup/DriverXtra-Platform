from datetime import date, timedelta
from decimal import Decimal
import io
import zipfile
from unittest import mock
from urllib.parse import parse_qs, urlparse

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework import status

from apps.catalogue.models import VehicleMake, VehicleModel, VehicleVariant
from apps.garage.models import GarageVehicle
from apps.identity.models import RoleChoices, StaffProfile, StaffRole, User
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.bulk_upload_service import BulkUploadProcessor, ZipArchiveImageProcessor
from apps.marketplace.models import (
    AdvertisingCampaign,
    BulkUploadJob,
    BulkUploadTypeChoices,
    CampaignStatusChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    VehicleListing,
    VehicleOfferStatusChoices,
    VehicleOrder,
    VehicleOrderStatusChoices,
    VehiclePurchaseOffer,
)
from apps.notifications.models import Notification
from apps.onboarding.models import (
    BusinessTypeChoices,
    SellerApplication,
    SellerApplicationStatusChoices,
)
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.support.models import Ticket, TicketStatusChoices
from apps.workshops.messaging_service import create_message, get_or_create_conversation_for_booking
from apps.workshops.models import (
    LineItemTypeChoices,
    QuotationLineItem,
    WorkOrder,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopRefund,
    WorkshopRefundStatusChoices,
)
from apps.workshops.services import (
    BookingService,
    ChangeOrderService,
    QuotationService,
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
def p1_workshop_env(db):
    owner = User.objects.create_user(
        email="owner@p1workshop.test",
        password="Password123!",
        first_name="Olivia",
        last_name="Owner",
        is_email_verified=True,
    )
    owner.add_role(RoleChoices.WORKSHOP)

    active_admin = User.objects.create_user(
        email="admin@p1workshop.test",
        password="Password123!",
        first_name="Adam",
        last_name="Admin",
        is_email_verified=True,
    )
    active_admin.add_role(RoleChoices.WORKSHOP)

    inactive_admin = User.objects.create_user(
        email="inactive@p1workshop.test",
        password="Password123!",
        first_name="Iris",
        last_name="Inactive",
        is_email_verified=True,
    )
    inactive_admin.add_role(RoleChoices.WORKSHOP)

    buyer = User.objects.create_user(
        email="buyer@p1workshop.test",
        password="Password123!",
        first_name="Bella",
        last_name="Buyer",
        is_email_verified=True,
    )
    buyer.add_role(RoleChoices.BUYER)

    platform_admin = User.objects.create_user(
        email="platadmin@p1workshop.test",
        password="Password123!",
        first_name="Paul",
        last_name="Admin",
        is_email_verified=True,
        is_staff=True,
        is_superuser=True,
    )
    platform_admin.add_role(RoleChoices.ADMIN)

    org = Organisation.objects.create(
        name="Apex P1 Workshop",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner,
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    org.add_member(active_admin, role=OrganisationRoleChoices.ADMIN)
    inactive_mem = org.add_member(inactive_admin, role=OrganisationRoleChoices.ADMIN)
    inactive_mem.is_active = False
    inactive_mem.save(update_fields=["is_active"])

    workshop = WorkshopProfile.objects.create(
        organisation=org,
        business_name="Apex P1 Garage",
        city="London",
        country="GB",
        currency="GBP",
        is_verified=True,
        is_accepting_bookings=True,
        bay_capacity=3,
    )

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="BMW",
        model="M3",
        year=2022,
        registration_plate="P1M3BMW",
        current_odometer=15000,
        odometer_unit="mi",
    )

    return {
        "owner": owner,
        "active_admin": active_admin,
        "inactive_admin": inactive_admin,
        "buyer": buyer,
        "platform_admin": platform_admin,
        "org": org,
        "workshop": workshop,
        "vehicle": vehicle,
    }


@pytest.mark.django_db
def test_buyer_workshop_deep_links_for_booking_quotation_changeorder_and_chat(p1_workshop_env):
    env = p1_workshop_env
    owner = env["owner"]
    active_admin = env["active_admin"]
    inactive_admin = env["inactive_admin"]
    buyer = env["buyer"]

    booking = BookingService.create_booking(
        buyer=buyer,
        data={
            "workshop_id": env["workshop"].id,
            "vehicle_id": env["vehicle"].id,
            "preferred_date": date.today() + timedelta(days=3),
            "preferred_time_slot": "10:00 - 12:00",
        },
    )

    Notification.objects.all().delete()
    BookingService.accept_booking(booking=booking, actor=owner)
    quote = make_quotation(booking=booking, created_by=owner)
    QuotationLineItem.objects.create(
        quotation=quote,
        item_type=LineItemTypeChoices.LABOUR,
        description="Inspection & Diagnostics",
        quantity=Decimal("1.00"),
        unit_price=Decimal("200.00"),
    )
    quote.recalculate_totals(commit=True)
    QuotationService.issue_quotation(quote, actor=owner)

    accepted_notif = Notification.objects.get(
        recipient=buyer, event_type="workshop.booking.accepted"
    )
    path, params = _parse_link(accepted_notif.link)
    assert path == "/platform"
    assert params["tab"] == "workshops_browse"
    assert params["booking_id"] == str(booking.id)

    quote_notif = Notification.objects.get(
        recipient=buyer, event_type="workshop.quotation.issued"
    )
    path, params = _parse_link(quote_notif.link)
    assert path == "/platform"
    assert params["tab"] == "workshops_browse"
    assert params["booking_id"] == str(booking.id)
    assert quote_notif.resource_type == "WorkshopQuotation"
    assert quote_notif.resource_id == str(quote.id)

    Notification.objects.all().delete()
    QuotationService.accept_quotation(quote, buyer=buyer)
    work_order = WorkOrder.objects.get(booking=booking)
    co = ChangeOrderService.create_change_order(
        work_order=work_order,
        data={
            "reason": "Additional brake line replacement",
            "submit_for_approval": True,
            "line_items": [
                {
                    "item_type": LineItemTypeChoices.LABOUR,
                    "description": "Replace brake line",
                    "quantity": "1.00",
                    "unit_price": "95.00",
                }
            ],
        },
        actor=owner,
    )

    co_notif = Notification.objects.get(
        recipient=buyer, event_type="workshop.changeorder.submitted"
    )
    path, params = _parse_link(co_notif.link)
    assert path == "/platform"
    assert params["tab"] == "workshops_browse"
    assert params["booking_id"] == str(booking.id)
    assert co_notif.resource_type == "ChangeOrder"
    assert co_notif.resource_id == str(co.id)

    Notification.objects.all().delete()
    convo = get_or_create_conversation_for_booking(booking, owner)
    with mock.patch("apps.workshops.messaging_service.async_to_sync"):
        create_message(convo, buyer, "Can I collect at 5pm?")

    owner_chat = Notification.objects.filter(
        recipient=owner, event_type="workshop.message.received"
    )
    admin_chat = Notification.objects.filter(
        recipient=active_admin, event_type="workshop.message.received"
    )
    assert owner_chat.count() == 1
    assert admin_chat.count() == 1
    assert not Notification.objects.filter(recipient=inactive_admin).exists()
    assert not Notification.objects.filter(recipient=buyer).exists()

    for n in (owner_chat.get(), admin_chat.get()):
        path, params = _parse_link(n.link)
        assert path == "/platform"
        assert params["tab"] == "workshop_landing"
        assert params["booking_id"] == str(booking.id)
        assert params["open_chat"] == "1"


@pytest.mark.django_db
def test_workshop_cancellation_and_refund_failure_notifications(p1_workshop_env):
    env = p1_workshop_env
    booking = BookingService.create_booking(
        buyer=env["buyer"],
        data={
            "workshop_id": env["workshop"].id,
            "vehicle_id": env["vehicle"].id,
            "preferred_date": date.today() + timedelta(days=4),
            "preferred_time_slot": "09:00 - 11:00",
        },
    )

    Notification.objects.all().delete()
    BookingService.cancel_booking(
        booking=booking,
        reason="Schedule conflict",
        actor=env["buyer"],
    )

    owner_cancel = Notification.objects.get(
        recipient=env["owner"], event_type="workshop.booking.cancelled"
    )
    admin_cancel = Notification.objects.get(
        recipient=env["active_admin"], event_type="workshop.booking.cancelled"
    )
    assert _parse_link(owner_cancel.link)[1]["booking_id"] == str(booking.id)
    assert _parse_link(admin_cancel.link)[1]["tab"] == "workshop_landing"
    assert not Notification.objects.filter(recipient=env["inactive_admin"]).exists()

    refund = WorkshopRefund.objects.create(
        refund_number="RFND-P1-0001",
        booking=booking,
        amount=Decimal("50.00"),
        currency="GBP",
        gateway_provider="STRIPE",
        status=WorkshopRefundStatusChoices.FAILED,
        failure_reason="Gateway declined",
        idempotency_key="p1-refund-fail-1",
    )

    Notification.objects.all().delete()
    record_audit_entry(
        event_type="workshop.refund.failed",
        action="workshop:refund.fail",
        resource_type="WorkshopRefund",
        resource_id=str(refund.id),
        metadata={
            "refund_number": refund.refund_number,
            "booking_id": str(booking.id),
            "failure_reason": "Gateway declined",
        },
    )

    owner_n = Notification.objects.get(recipient=env["owner"], event_type="workshop.refund.failed")
    ws_admin_n = Notification.objects.get(
        recipient=env["active_admin"], event_type="workshop.refund.failed"
    )
    assert _parse_link(owner_n.link)[1]["tab"] == "workshop_landing"
    assert _parse_link(ws_admin_n.link)[1]["booking_id"] == str(booking.id)
    assert not Notification.objects.filter(recipient=env["inactive_admin"]).exists()
    assert not Notification.objects.filter(
        recipient=env["buyer"], event_type="workshop.refund.failed"
    ).exists()

    plat_n = Notification.objects.get(
        recipient=env["platform_admin"], event_type="workshop.refund.failed"
    )
    assert _parse_link(plat_n.link)[1]["tab"] == "admin_workshop_oversight"
    assert _parse_link(plat_n.link)[1]["booking_id"] == str(booking.id)

    Notification.objects.all().delete()
    refund.status = WorkshopRefundStatusChoices.SUCCEEDED
    refund.save(update_fields=["status"])
    record_audit_entry(
        event_type="workshop.refund.reconciled_succeeded",
        action="workshop:refund.reconcile",
        resource_type="WorkshopRefund",
        resource_id=str(refund.id),
    )
    buyer_rec = Notification.objects.get(
        recipient=env["buyer"], event_type="workshop.refund.reconciled_succeeded"
    )
    assert _parse_link(buyer_rec.link)[1]["tab"] == "workshops_browse"
    assert _parse_link(buyer_rec.link)[1]["booking_id"] == str(booking.id)
    owner_rec = Notification.objects.get(
        recipient=env["owner"], event_type="workshop.refund.reconciled_succeeded"
    )
    admin_rec = Notification.objects.get(
        recipient=env["active_admin"], event_type="workshop.refund.reconciled_succeeded"
    )
    assert _parse_link(owner_rec.link)[1]["tab"] == "workshop_landing"
    assert _parse_link(admin_rec.link)[1]["booking_id"] == str(booking.id)


@pytest.mark.django_db
def test_advertising_notifications_reach_seller_and_reviewers_with_exact_links(
    seller_user, staff_user, admin_user
):
    make = VehicleMake.objects.create(name="Porsche")
    model = VehicleModel.objects.create(make=make, name="911", year_start=2020)
    vehicle = VehicleListing.objects.create(
        seller=seller_user,
        title="2022 Porsche 911 Carrera",
        make=make,
        model=model,
        year=2022,
        vin="WP0P1TEST00000001",
        price=95000,
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )

    today = timezone.localdate()
    campaign = AdvertisingCampaignService.create_campaign(
        seller=seller_user,
        title="P1 Porsche Showcase",
        campaign_type=CampaignTypeChoices.VEHICLES,
        currency="GBP",
        target_country="GB",
        package_code="7_DAYS",
        start_date=today,
    )
    AdvertisingCampaignService.attach_listings(campaign, [vehicle.id], seller_user)

    Notification.objects.all().delete()
    AdvertisingCampaignService.submit_campaign(campaign, seller_user)

    seller_sub = Notification.objects.get(
        recipient=seller_user, event_type="advertising.campaign.submitted"
    )
    assert _parse_link(seller_sub.link)[1] == {
        "tab": "seller_advertising",
        "campaign_id": str(campaign.id),
    }

    admin_sub = Notification.objects.get(
        recipient=admin_user, event_type="advertising.campaign.submitted"
    )
    assert _parse_link(admin_sub.link)[1] == {
        "tab": "admin_advertising",
        "campaign_id": str(campaign.id),
    }

    Notification.objects.all().delete()
    AdvertisingCampaignService.approve_campaign(campaign, staff_user, approval_notes="Approved")
    approved_n = Notification.objects.get(
        recipient=seller_user, event_type="advertising.campaign.approved"
    )
    assert _parse_link(approved_n.link)[1] == {
        "tab": "seller_advertising",
        "campaign_id": str(campaign.id),
    }

    Notification.objects.all().delete()
    AdvertisingCampaignService.record_successful_payment(
        campaign_id=campaign.id,
        provider="STRIPE",
        gateway_reference="pi_p1_1",
        gateway_payment_id="ch_p1_1",
        amount_minor=campaign.total_budget_minor,
        currency="GBP",
    )
    paid_n = Notification.objects.get(
        recipient=seller_user, event_type="advertising.payment.confirmed"
    )
    assert _parse_link(paid_n.link)[1]["campaign_id"] == str(campaign.id)

    campaign.refresh_from_db()
    # Self-action on pause does not emit duplicate self-notification; staff action does notify seller.
    Notification.objects.all().delete()
    AdvertisingCampaignService.pause_campaign(campaign, seller_user)
    assert Notification.objects.filter(recipient=seller_user).count() == 0

    campaign.refresh_from_db()
    AdvertisingCampaignService.resume_campaign(campaign, staff_user)
    resumed_n = Notification.objects.get(
        recipient=seller_user, event_type="advertising.campaign.resumed"
    )
    assert _parse_link(resumed_n.link)[1]["campaign_id"] == str(campaign.id)


@pytest.mark.django_db
def test_bulk_upload_notifications_and_audit_log_compatibility(
    seller_auth_client, seller_user, test_organisation
):
    make = VehicleMake.objects.create(name="Audi", is_active=True)
    model = VehicleModel.objects.create(make=make, name="RS6", year_start=2020, is_active=True)
    VehicleVariant.objects.create(model=model, name="Performance", year=2022, is_active=True)

    valid_csv = (
        "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
        "Audi,RS6,Performance,2022,110000.00,GBP,PETROL,AUTOMATIC,5000,EXCELLENT,WAUZZZP1000000001,RS22P1A\n"
    ).encode("utf-8")

    with mock.patch("apps.marketplace.tasks.process_bulk_upload_job.delay"):
        res = seller_auth_client.post(
            "/api/v1/marketplace/bulk-upload/",
            {
                "upload_type": BulkUploadTypeChoices.VEHICLES,
                "organisation": str(test_organisation.id),
                "file": SimpleUploadedFile("p1_valid.csv", valid_csv, content_type="text/csv"),
            },
            format="multipart",
        )
    assert res.status_code == status.HTTP_201_CREATED
    created_job_id = res.json()["id"]
    submitted_n = Notification.objects.get(
        recipient=seller_user, event_type="marketplace.bulk_upload.submitted"
    )
    assert _parse_link(submitted_n.link)[1] == {
        "tab": "seller_inventory",
        "subtab": "bulk_upload",
        "job_id": created_job_id,
    }

    job_ok = BulkUploadJob.objects.get(id=created_job_id)
    Notification.objects.all().delete()
    BulkUploadProcessor(job_ok).process()

    completed_n = Notification.objects.get(
        recipient=seller_user, event_type="marketplace.bulk_upload.completed"
    )
    assert _parse_link(completed_n.link)[1]["job_id"] == str(job_ok.id)
    audit_ok = AuditLog.objects.get(
        resource_id=str(job_ok.id), event_type="marketplace.bulk_upload.completed"
    )
    assert audit_ok.status == AuditLog.STATUS_ALLOWED

    partial_csv = (
        "make,model,year,price,vin\n"
        "Audi,RS6,2022,105000.00,WAUZZZP1000000002\n"
        "Audi,RS6,2022,INVALID_PRICE,WAUZZZP1000000003\n"
    ).encode("utf-8")
    job_partial = BulkUploadJob.objects.create(
        seller=seller_user,
        organisation=test_organisation,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="partial.csv",
        file=SimpleUploadedFile("partial.csv", partial_csv, content_type="text/csv"),
    )
    Notification.objects.all().delete()
    BulkUploadProcessor(job_partial).process()
    partial_n = Notification.objects.get(
        recipient=seller_user, event_type="marketplace.bulk_upload.partial"
    )
    assert _parse_link(partial_n.link)[1]["job_id"] == str(job_partial.id)
    audit_partial = AuditLog.objects.get(
        resource_id=str(job_partial.id), event_type="marketplace.bulk_upload.partial"
    )
    assert audit_partial.status == AuditLog.STATUS_ALLOWED
    assert audit_partial.metadata["outcome"] == "PARTIAL"

    bad_csv = "make,model,year,price\nUnknownMake,Ghost,2022,10000.00\n".encode("utf-8")
    job_fail = BulkUploadJob.objects.create(
        seller=seller_user,
        organisation=test_organisation,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="failed.csv",
        file=SimpleUploadedFile("failed.csv", bad_csv, content_type="text/csv"),
    )
    Notification.objects.all().delete()
    BulkUploadProcessor(job_fail).process()
    failed_n = Notification.objects.get(
        recipient=seller_user, event_type="marketplace.bulk_upload.failed"
    )
    assert _parse_link(failed_n.link)[1]["job_id"] == str(job_fail.id)

    # Corrupted image archive emits images_failed notification
    job_img = BulkUploadJob.objects.create(
        seller=seller_user,
        organisation=test_organisation,
        upload_type=BulkUploadTypeChoices.VEHICLES,
        filename="ok.csv",
        file=SimpleUploadedFile("ok.csv", valid_csv, content_type="text/csv"),
        image_archive=SimpleUploadedFile("bad.zip", b"not-a-zip", content_type="application/zip"),
    )
    Notification.objects.all().delete()
    ZipArchiveImageProcessor(job_img).process()
    img_failed_n = Notification.objects.get(
        recipient=seller_user, event_type="marketplace.bulk_upload.images_failed"
    )
    assert _parse_link(img_failed_n.link)[1] == {
        "tab": "seller_inventory",
        "subtab": "bulk_upload",
        "job_id": str(job_img.id),
    }


@pytest.mark.django_db
def test_admin_120h_escalation_and_support_ticket_links(
    buyer_user, seller_user, admin_user
):
    make = VehicleMake.objects.create(name="Mercedes")
    model = VehicleModel.objects.create(make=make, name="C63", year_start=2021)
    listing = VehicleListing.objects.create(
        seller=seller_user,
        title="2022 Mercedes C63",
        make=make,
        model=model,
        year=2022,
        vin="WDDP1TEST00000001",
        price=75000,
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
    )
    offer = VehiclePurchaseOffer.objects.create(
        listing=listing,
        buyer=buyer_user,
        seller=seller_user,
        status=VehicleOfferStatusChoices.ACCEPTED,
        agreed_price=Decimal("74000.00"),
        currency="GBP",
        expires_at=timezone.now() + timedelta(days=2),
    )
    v_order = VehicleOrder.objects.create(
        order_number="VORD-P1-120H",
        listing=listing,
        accepted_offer=offer,
        buyer=buyer_user,
        seller=seller_user,
        status=VehicleOrderStatusChoices.PAYMENT_SUBMITTED,
        agreed_price=Decimal("74000.00"),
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

    admin_esc = Notification.objects.get(
        recipient=admin_user,
        event_type="marketplace.vehicle_order.verification_escalated_120h",
    )
    assert _parse_link(admin_esc.link)[1] == {
        "tab": "admin_orders_monitoring",
        "order_id": str(v_order.id),
    }

    ticket = Ticket.objects.create(
        ticket_number="TICK-20261208-P10001",
        customer=buyer_user,
        assigned_to=admin_user,
        subject="Missing invoice",
        description="Need help locating my invoice.",
        status=TicketStatusChoices.OPEN,
    )
    Notification.objects.all().delete()
    record_audit_entry(
        event_type="support.ticket.agent_replied",
        action="support:reply",
        resource_type="Ticket",
        resource_id=str(ticket.id),
        actor_id=admin_user.id,
        metadata={"is_internal": False},
    )
    buyer_tkt_n = Notification.objects.get(
        recipient=buyer_user, event_type="support.ticket.agent_replied"
    )
    assert _parse_link(buyer_tkt_n.link)[1] == {
        "tab": "my_tickets",
        "ticket_id": str(ticket.id),
    }

    Notification.objects.all().delete()
    record_audit_entry(
        event_type="support.ticket.customer_replied",
        action="support:customer_reply",
        resource_type="Ticket",
        resource_id=str(ticket.id),
        actor_id=buyer_user.id,
    )
    agent_tkt_n = Notification.objects.get(
        recipient=admin_user, event_type="support.ticket.customer_replied"
    )
    assert _parse_link(agent_tkt_n.link)[1] == {
        "tab": "support_overview",
        "ticket_id": str(ticket.id),
    }


@pytest.mark.django_db
def test_onboarding_submission_and_workshop_vs_seller_approval_notifications(
    admin_auth_client, admin_user
):
    applicant_wksh = User.objects.create_user(
        email="wksh.applicant@p1.test",
        password="Password123!",
        is_email_verified=True,
    )
    app_wksh = SellerApplication.objects.create(
        user=applicant_wksh,
        business_name="P1 Precision Workshop",
        business_type=BusinessTypeChoices.WORKSHOP,
        requested_roles=[RoleChoices.WORKSHOP],
        contact_email="wksh.applicant@p1.test",
        contact_phone="+447000111999",
        status=SellerApplicationStatusChoices.DRAFT,
    )

    Notification.objects.all().delete()
    app_wksh.submit_for_review()
    admin_sub_n = Notification.objects.get(
        recipient=admin_user, event_type="seller.application.submitted"
    )
    assert _parse_link(admin_sub_n.link)[1] == {
        "tab": "seller_reviews",
        "application_id": str(app_wksh.id),
    }

    Notification.objects.all().delete()
    res = admin_auth_client.post(
        f"/api/v1/admin/seller-applications/{app_wksh.id}/review/",
        {"action": "APPROVE"},
        format="json",
    )
    assert res.status_code == status.HTTP_200_OK
    wksh_notifs = Notification.objects.filter(
        recipient=applicant_wksh, event_type="seller.application.approved"
    )
    assert wksh_notifs.count() == 1
    wksh_n = wksh_notifs.get()
    assert wksh_n.title == "Workshop application approved"
    assert wksh_n.link == "/platform?tab=workshop_landing"

    applicant_seller = User.objects.create_user(
        email="seller.applicant@p1.test",
        password="Password123!",
        is_email_verified=True,
    )
    app_seller = SellerApplication.objects.create(
        user=applicant_seller,
        business_name="P1 Parts Supply",
        business_type=BusinessTypeChoices.PARTS_MERCHANT,
        requested_roles=[RoleChoices.SELLER],
        contact_email="seller.applicant@p1.test",
        contact_phone="+447000222888",
        status=SellerApplicationStatusChoices.PENDING,
    )
    Notification.objects.all().delete()
    res2 = admin_auth_client.post(
        f"/api/v1/admin/seller-applications/{app_seller.id}/review/",
        {"action": "APPROVE"},
        format="json",
    )
    assert res2.status_code == status.HTTP_200_OK
    seller_n = Notification.objects.get(
        recipient=applicant_seller, event_type="seller.application.approved"
    )
    assert seller_n.title == "Seller application approved"
    assert seller_n.link == "/platform?tab=seller_onboarding"

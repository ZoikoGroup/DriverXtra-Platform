"""
Regression tests for Seller + Technician notification navigation & WORKSHOP role synchronization.

Covers:
1. Technician onboarding via both Workshop Team management and Organisation Members endpoints.
2. Preserving existing SELLER/BUYER roles and denying escalation from Seller role alone or non-operational roles.
3. Deactivation/removal preserving WORKSHOP when another active eligible Workshop membership exists,
   and revoking WORKSHOP safely (preserving SELLER) when none remains.
4. Real JWT role switching (SELLER <-> WORKSHOP) and strict active-role / assignment / cross-org RBAC.
5. Reconciling data migrations for eligible memberships (organisations.0005) and legacy
   technician-targeted notification links (notifications.0003) without touching Owner/Admin links.
"""
import importlib
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import parse_qs, urlparse

import pytest
from django.apps import apps as django_apps
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.garage.models import GarageVehicle
from apps.identity.models import RoleChoices, User, UserRole
from apps.notifications.models import Notification
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import (
    BookingStatusChoices,
    LineItemTypeChoices,
    QuotationLineItem,
    WorkOrder,
    WorkOrderStatusChoices,
    WorkOrderTask,
    WorkshopBooking,
    WorkshopProfile,
)
from apps.workshops.services import WorkOrderService
from platform_core.audit.writer import record_audit_entry
from tests.quotation_states import advance_quotation, make_quotation


PASSWORD = "SellerTechPass123!"


def _parse_link(link: str):
    parsed = urlparse(link)
    params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    return parsed.path, params


@pytest.fixture(autouse=True)
def _fast_password_hashers(settings):
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]


@pytest.fixture
def dual_role_env(db):
    owner_a = User.objects.create_user(
        email="owner.alpha@workshop.test",
        password=PASSWORD,
        first_name="Olivia",
        last_name="Owner",
        is_email_verified=True,
    )
    owner_a.add_role(RoleChoices.WORKSHOP)

    org_a = Organisation.objects.create(
        name="Alpha Service Centre",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_a,
    )
    org_a.add_member(owner_a, role=OrganisationRoleChoices.OWNER)
    ws_a = WorkshopProfile.objects.create(
        organisation=org_a,
        business_name="Alpha Service Centre",
        slug="alpha-service-centre-st",
        city="London",
        bay_capacity=4,
        is_verified=True,
        is_accepting_bookings=True,
    )

    owner_b = User.objects.create_user(
        email="owner.beta@workshop.test",
        password=PASSWORD,
        first_name="Ben",
        last_name="Beta",
        is_email_verified=True,
    )
    owner_b.add_role(RoleChoices.WORKSHOP)
    org_b = Organisation.objects.create(
        name="Beta Service Centre",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=owner_b,
    )
    org_b.add_member(owner_b, role=OrganisationRoleChoices.OWNER)
    ws_b = WorkshopProfile.objects.create(
        organisation=org_b,
        business_name="Beta Service Centre",
        slug="beta-service-centre-st",
        city="Manchester",
        bay_capacity=3,
        is_verified=True,
        is_accepting_bookings=True,
    )

    seller_org = Organisation.objects.create(
        name="Prime Auto Parts Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        created_by=owner_a,
    )

    seller_team = User.objects.create_user(
        email="seller.team@driverxtra.test",
        password=PASSWORD,
        first_name="Sam",
        last_name="SellerTech",
        is_email_verified=True,
    )
    seller_team.add_role(RoleChoices.BUYER)
    seller_team.add_role(RoleChoices.SELLER)
    seller_org.add_member(seller_team, role=OrganisationRoleChoices.OWNER)

    seller_org_api = User.objects.create_user(
        email="seller.orgapi@driverxtra.test",
        password=PASSWORD,
        first_name="Maya",
        last_name="OrgMember",
        is_email_verified=True,
    )
    seller_org_api.add_role(RoleChoices.BUYER)
    seller_org_api.add_role(RoleChoices.SELLER)

    seller_only = User.objects.create_user(
        email="seller.only@driverxtra.test",
        password=PASSWORD,
        first_name="Solo",
        last_name="Seller",
        is_email_verified=True,
    )
    seller_only.add_role(RoleChoices.SELLER)

    buyer = User.objects.create_user(
        email="buyer.st@driverxtra.test",
        password=PASSWORD,
        first_name="Bella",
        last_name="Buyer",
        is_email_verified=True,
    )
    buyer.add_role(RoleChoices.BUYER)

    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Audi",
        model="A4",
        year=2021,
        registration_plate="ST21AUD",
        current_odometer=18000,
        odometer_unit="mi",
    )

    def _create_wo(workshop: WorkshopProfile, plate_suffix: str):
        booking = WorkshopBooking.objects.create(
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            vehicle_make=vehicle.make,
            vehicle_model=vehicle.model,
            vehicle_year=vehicle.year,
            vehicle_registration_plate=f"ST21{plate_suffix}",
            preferred_date=date.today() + timedelta(days=2),
            preferred_time_slot="10:00 - 12:00",
            status=BookingStatusChoices.CONFIRMED,
            scheduled_appointment_start=timezone.now() + timedelta(days=1),
            scheduled_appointment_end=timezone.now() + timedelta(days=1, hours=2),
        )
        quote = make_quotation(
            booking=booking,
            created_by=owner_b if workshop == ws_b else owner_a,
        )
        QuotationLineItem.objects.create(
            quotation=quote,
            item_type=LineItemTypeChoices.LABOUR,
            description="Brake caliper overhaul",
            quantity=Decimal("1.50"),
            unit_price=Decimal("100.00"),
        )
        quote.recalculate_totals(commit=True)
        advance_quotation(quote, "ACCEPTED")
        return WorkOrder.objects.create(
            booking=booking,
            quotation=quote,
            workshop=workshop,
            buyer=buyer,
            vehicle=vehicle,
            vehicle_make=vehicle.make,
            vehicle_model=vehicle.model,
            vehicle_year=vehicle.year,
            vehicle_registration_plate=f"ST21{plate_suffix}",
            status=WorkOrderStatusChoices.ASSIGNED,
        )

    wo_a_assigned = _create_wo(ws_a, "AAA")
    wo_a_unassigned = _create_wo(ws_a, "BBB")
    wo_b_cross_org = _create_wo(ws_b, "CCC")

    return {
        "owner_a": owner_a,
        "org_a": org_a,
        "ws_a": ws_a,
        "owner_b": owner_b,
        "org_b": org_b,
        "ws_b": ws_b,
        "seller_org": seller_org,
        "seller_team": seller_team,
        "seller_org_api": seller_org_api,
        "seller_only": seller_only,
        "buyer": buyer,
        "wo_a_assigned": wo_a_assigned,
        "wo_a_unassigned": wo_a_unassigned,
        "wo_b_cross_org": wo_b_cross_org,
    }


def _jwt_login(email: str) -> dict:
    client = APIClient()
    res = client.post("/api/v1/auth/login/", {"email": email, "password": PASSWORD}, format="json")
    assert res.status_code == status.HTTP_200_OK, res.content
    return res.json()


def _bearer_client(token: str) -> APIClient:
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
    return client


@pytest.mark.django_db
def test_both_onboarding_paths_grant_workshop_role_preserve_seller_and_enforce_rbac(dual_role_env):
    env = dual_role_env
    owner_client = APIClient()
    owner_client.force_authenticate(user=env["owner_a"])

    # Path 1: Workshop Team management (/api/v1/workshops/manage/team/)
    seller_1 = env["seller_team"]
    assert not seller_1.has_role(RoleChoices.WORKSHOP)
    resp1 = owner_client.post(
        "/api/v1/workshops/manage/team/",
        {"email": seller_1.email},
        format="json",
    )
    assert resp1.status_code == status.HTTP_201_CREATED, resp1.content
    seller_1.refresh_from_db()
    assert seller_1.has_role(RoleChoices.WORKSHOP)
    assert seller_1.has_role(RoleChoices.SELLER)
    assert seller_1.has_role(RoleChoices.BUYER)

    # Path 2: Organisation Members (/api/v1/organisations/{id}/members/)
    seller_2 = env["seller_org_api"]
    assert not seller_2.has_role(RoleChoices.WORKSHOP)
    resp2 = owner_client.post(
        f"/api/v1/organisations/{env['org_a'].id}/members/",
        {"email": seller_2.email, "role": OrganisationRoleChoices.TECHNICIAN},
        format="json",
    )
    assert resp2.status_code == status.HTTP_201_CREATED, resp2.content
    seller_2.refresh_from_db()
    assert seller_2.has_role(RoleChoices.WORKSHOP)
    assert seller_2.has_role(RoleChoices.SELLER)
    assert seller_2.has_role(RoleChoices.BUYER)

    # Assign WorkOrder in Workshop A to seller_2 and check notification payload
    Notification.objects.all().delete()
    assign_resp = owner_client.post(
        f"/api/v1/workshops/manage/work-orders/{env['wo_a_assigned'].id}/assign-technician/",
        {"technician_id": str(seller_2.id)},
        format="json",
    )
    assert assign_resp.status_code == status.HTTP_200_OK, assign_resp.content

    notif = Notification.objects.get(recipient=seller_2, event_type="workshop.workorder.assigned")
    path, params = _parse_link(notif.link)
    assert path == "/platform"
    assert params["tab"] == "technician_dashboard"
    assert params["work_order_id"] == str(env["wo_a_assigned"].id)

    # Real JWT session for Seller + Technician starts in SELLER (higher default role priority)
    login_data = _jwt_login(seller_2.email)
    assert login_data["active_role"] == RoleChoices.SELLER
    assert RoleChoices.WORKSHOP in login_data["user"]["roles"]
    assert RoleChoices.SELLER in login_data["user"]["roles"]

    seller_client = _bearer_client(login_data["tokens"]["access"])
    # Under SELLER active_role, technician endpoints must remain 403 Forbidden
    assert seller_client.get("/api/v1/workshops/technician/dashboard/").status_code == status.HTTP_403_FORBIDDEN
    assert (
        seller_client.get(
            f"/api/v1/workshops/technician/work-orders/{env['wo_a_assigned'].id}/"
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Switch to WORKSHOP active role
    switch_resp = seller_client.post(
        "/api/v1/auth/switch-role/",
        {"role": RoleChoices.WORKSHOP, "refresh": login_data["tokens"]["refresh"]},
        format="json",
    )
    assert switch_resp.status_code == status.HTTP_200_OK, switch_resp.content
    assert switch_resp.json()["active_role"] == RoleChoices.WORKSHOP

    workshop_client = _bearer_client(switch_resp.json()["tokens"]["access"])
    # Assigned WorkOrder opens cleanly
    ok_detail = workshop_client.get(
        f"/api/v1/workshops/technician/work-orders/{env['wo_a_assigned'].id}/"
    )
    assert ok_detail.status_code == status.HTTP_200_OK
    assert ok_detail.json()["id"] == str(env["wo_a_assigned"].id)

    # Unassigned WorkOrder in same workshop and cross-organisation WorkOrder remain 403 Forbidden
    assert (
        workshop_client.get(
            f"/api/v1/workshops/technician/work-orders/{env['wo_a_unassigned'].id}/"
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )
    assert (
        workshop_client.get(
            f"/api/v1/workshops/technician/work-orders/{env['wo_b_cross_org'].id}/"
        ).status_code
        == status.HTTP_403_FORBIDDEN
    )

    # Pure Seller without Workshop membership cannot switch to WORKSHOP or access technician endpoints
    solo_login = _jwt_login(env["seller_only"].email)
    solo_client = _bearer_client(solo_login["tokens"]["access"])
    assert (
        solo_client.post(
            "/api/v1/auth/switch-role/",
            {"role": RoleChoices.WORKSHOP},
            format="json",
        ).status_code
        == status.HTTP_400_BAD_REQUEST
    )
    assert solo_client.get("/api/v1/workshops/technician/dashboard/").status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_non_operational_non_workshop_and_unverified_orgs_never_grant_workshop_role(dual_role_env):
    env = dual_role_env
    owner_client = APIClient()
    owner_client.force_authenticate(user=env["owner_a"])

    # MEMBER and ANALYST in a WORKSHOP org must NOT get WORKSHOP role
    analyst_seller = User.objects.create_user(
        email="analyst.seller@driverxtra.test",
        password=PASSWORD,
        is_email_verified=True,
    )
    analyst_seller.add_role(RoleChoices.SELLER)
    resp = owner_client.post(
        f"/api/v1/organisations/{env['org_a'].id}/members/",
        {"email": analyst_seller.email, "role": OrganisationRoleChoices.ANALYST},
        format="json",
    )
    assert resp.status_code == status.HTTP_201_CREATED
    analyst_seller.refresh_from_db()
    assert not analyst_seller.has_role(RoleChoices.WORKSHOP)
    assert analyst_seller.has_role(RoleChoices.SELLER)

    # TECHNICIAN in a DEALER_GROUP org must NOT get WORKSHOP role
    dealer_owner_client = APIClient()
    dealer_owner_client.force_authenticate(user=env["seller_team"])
    dealer_tech = User.objects.create_user(
        email="dealer.tech@driverxtra.test",
        password=PASSWORD,
        is_email_verified=True,
    )
    dealer_tech.add_role(RoleChoices.SELLER)
    resp_dealer = dealer_owner_client.post(
        f"/api/v1/organisations/{env['seller_org'].id}/members/",
        {"email": dealer_tech.email, "role": OrganisationRoleChoices.TECHNICIAN},
        format="json",
    )
    assert resp_dealer.status_code == status.HTTP_201_CREATED
    assert not dealer_tech.has_role(RoleChoices.WORKSHOP)

    # Unverified WORKSHOP org (bare WORKSHOP org without WorkshopProfile, and WorkshopProfile is_verified=False) must NOT grant WORKSHOP role
    bare_org_resp = owner_client.post(
        "/api/v1/organisations/",
        {"name": "Unverified Bare Shop", "type": OrganisationTypeChoices.WORKSHOP, "jurisdiction": "GB-ENG"},
        format="json",
    )
    assert bare_org_resp.status_code == status.HTTP_201_CREATED
    bare_org_id = bare_org_resp.json()["id"]
    resp_unverified = owner_client.post(
        f"/api/v1/organisations/{bare_org_id}/members/",
        {"email": env["seller_only"].email, "role": OrganisationRoleChoices.TECHNICIAN},
        format="json",
    )
    assert resp_unverified.status_code == status.HTTP_201_CREATED
    assert not env["seller_only"].has_role(RoleChoices.WORKSHOP)

    unverified_wp_org = Organisation.objects.create(
        name="Unverified Profile Shop",
        type=OrganisationTypeChoices.WORKSHOP,
        created_by=env["owner_b"],
    )
    unverified_wp_org.add_member(env["owner_b"], role=OrganisationRoleChoices.OWNER)
    WorkshopProfile.objects.create(
        organisation=unverified_wp_org,
        business_name="Unverified Profile Shop",
        slug="unverified-profile-shop-st",
        city="Leeds",
        is_verified=False,
    )
    unverified_wp_org.add_member(env["seller_only"], role=OrganisationRoleChoices.TECHNICIAN)
    assert not env["seller_only"].has_role(RoleChoices.WORKSHOP)


@pytest.mark.django_db
def test_deactivation_and_removal_respect_other_active_workshop_memberships(dual_role_env):
    env = dual_role_env
    tech = env["seller_org_api"]

    owner_a_client = APIClient()
    owner_a_client.force_authenticate(user=env["owner_a"])
    owner_b_client = APIClient()
    owner_b_client.force_authenticate(user=env["owner_b"])

    # Add tech to Workshop A and Workshop B
    resp_a = owner_a_client.post(
        f"/api/v1/organisations/{env['org_a'].id}/members/",
        {"email": tech.email, "role": OrganisationRoleChoices.TECHNICIAN},
        format="json",
    )
    assert resp_a.status_code == status.HTTP_201_CREATED
    m_a_id = resp_a.json()["member"]["id"]

    resp_b = owner_b_client.post(
        f"/api/v1/organisations/{env['org_b'].id}/members/",
        {"email": tech.email, "role": OrganisationRoleChoices.TECHNICIAN},
        format="json",
    )
    assert resp_b.status_code == status.HTTP_201_CREATED
    m_b_id = resp_b.json()["member"]["id"]

    assert tech.has_role(RoleChoices.WORKSHOP)
    assert tech.has_role(RoleChoices.SELLER)

    # Deactivate membership at Workshop A -> Workshop B is still active, so WORKSHOP role MUST stay!
    deact_a = owner_a_client.post(
        f"/api/v1/workshops/manage/team/{m_a_id}/deactivate/",
        {"reason": "Left Workshop A"},
        format="json",
    )
    assert deact_a.status_code == status.HTTP_200_OK
    assert tech.has_role(RoleChoices.WORKSHOP)
    assert tech.has_role(RoleChoices.SELLER)

    # Now delete membership at Workshop B -> no active operational workshop remains, WORKSHOP revoked, SELLER preserved
    OrganisationMembership.objects.get(id=m_b_id).delete()
    assert not tech.has_role(RoleChoices.WORKSHOP)
    assert tech.has_role(RoleChoices.SELLER)
    assert tech.has_role(RoleChoices.BUYER)


@pytest.mark.django_db
def test_reconcile_workshop_role_and_legacy_notification_migrations(dual_role_env):
    env = dual_role_env
    tech = env["seller_org_api"]

    # Simulate pre-fix state: active TECHNICIAN membership created without WORKSHOP role
    OrganisationMembership.objects.create(
        organisation=env["org_a"],
        user=tech,
        role=OrganisationRoleChoices.TECHNICIAN,
        is_active=True,
    )
    UserRole.objects.filter(user=tech, role=RoleChoices.WORKSHOP).delete()
    assert not tech.has_role(RoleChoices.WORKSHOP)

    # Run organisations.0005 forward reconciliation directly
    org_mig = importlib.import_module(
        "apps.organisations.migrations.0005_sync_workshop_role_for_operational_members"
    )
    org_mig.sync_workshop_role_for_eligible_memberships(django_apps, None)

    assert tech.has_role(RoleChoices.WORKSHOP)
    assert tech.has_role(RoleChoices.SELLER)
    assert not env["seller_only"].has_role(RoleChoices.WORKSHOP)

    # Create legacy technician notifications pointing to workshop_landing + owner notifications
    audit_wo = record_audit_entry(
        event_type="workshop.workorder.assigned",
        action="workshop:workorder.assign",
        resource_type="WorkOrder",
        resource_id=str(env["wo_a_assigned"].id),
        actor_id=env["owner_a"].id,
    )
    wo_task = WorkOrderTask.objects.create(
        work_order=env["wo_a_assigned"],
        description="Inspect brake pads",
        assigned_technician=tech,
    )
    audit_task = record_audit_entry(
        event_type="workshop.workorder.task_assigned",
        action="workshop:workorder.task.assign",
        resource_type="WorkOrderTask",
        resource_id=str(wo_task.id),
        actor_id=env["owner_a"].id,
    )
    audit_qc = record_audit_entry(
        event_type="workshop.workorder.quality_check",
        action="workshop:workorder.status",
        resource_type="WorkOrder",
        resource_id=str(env["wo_a_assigned"].id),
        actor_id=tech.id,
    )

    legacy_wo_notif = Notification.objects.create(
        recipient=tech,
        event_type="workshop.workorder.assigned",
        title=f"Work Order Assigned #{env['wo_a_assigned'].work_order_number}",
        message="Legacy link",
        link="/platform?tab=workshop_landing",
        resource_type="WorkOrder",
        resource_id=str(env["wo_a_assigned"].id),
        source_audit_id=audit_wo.id,
    )
    legacy_task_notif = Notification.objects.create(
        recipient=tech,
        event_type="workshop.workorder.task_assigned",
        title="Task Assigned",
        message="Legacy task link",
        link="/platform?tab=workshop_landing",
        resource_type="WorkOrderTask",
        resource_id=str(wo_task.id),
        source_audit_id=audit_task.id,
    )
    owner_wo_notif = Notification.objects.create(
        recipient=env["owner_a"],
        event_type="workshop.workorder.created",
        title="Work Order Created",
        message="Manager link",
        link=f"/platform?tab=workshop_landing&subtab=work_orders&work_order_id={env['wo_a_assigned'].id}",
        resource_type="WorkOrder",
        resource_id=str(env["wo_a_assigned"].id),
        source_audit_id=audit_wo.id,
    )
    owner_qc_notif = Notification.objects.create(
        recipient=env["owner_a"],
        event_type="workshop.workorder.quality_check",
        title="Quality Check Required",
        message="QC link",
        link=f"/platform?tab=workshop_landing&subtab=work_orders&work_order_id={env['wo_a_assigned'].id}",
        resource_type="WorkOrder",
        resource_id=str(env["wo_a_assigned"].id),
        source_audit_id=audit_qc.id,
    )

    notif_mig = importlib.import_module(
        "apps.notifications.migrations.0003_fix_legacy_technician_notification_links"
    )
    notif_mig.fix_legacy_technician_notification_links(django_apps, None)

    legacy_wo_notif.refresh_from_db()
    legacy_task_notif.refresh_from_db()
    owner_wo_notif.refresh_from_db()
    owner_qc_notif.refresh_from_db()

    wo_path, wo_params = _parse_link(legacy_wo_notif.link)
    assert wo_path == "/platform"
    assert wo_params["tab"] == "technician_dashboard"
    assert wo_params["work_order_id"] == str(env["wo_a_assigned"].id)

    task_path, task_params = _parse_link(legacy_task_notif.link)
    assert task_path == "/platform"
    assert task_params["tab"] == "technician_dashboard"
    assert task_params["work_order_id"] == str(env["wo_a_assigned"].id)
    assert task_params["task_id"] == str(wo_task.id)

    # Workshop Owner / Admin notifications remain completely unchanged
    assert _parse_link(owner_wo_notif.link)[1]["tab"] == "workshop_landing"
    assert _parse_link(owner_qc_notif.link)[1]["tab"] == "workshop_landing"

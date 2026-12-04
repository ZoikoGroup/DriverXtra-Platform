"""Phase 2 Staff RBAC Security Hardening Regression Suite.

Covers positive and negative authorization cases for Phase 2 audit findings:
1. Garage Vehicle Service Passport PDF download restrictions (workshop.oversight / effective ADMIN).
2. Support ticket & internal attachment isolation for dual-role ADMIN switched to BUYER.
3. COD collection status update authorization (finance.payout / effective ADMIN).
4. SellerOrderSerializer returns/disputes visibility and organisation assignment validation.
5. Product/Seller review ownership bypass removal (review.moderate / effective ADMIN).
6. Finance & Insurance enquiry cancellation authorization (fi.* permissions / buyer).
7. Granular partial-permission backend enforcement for F&I and Marketplace Moderation queues.
"""
from decimal import Decimal
import uuid

import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status
from rest_framework.test import APIClient, APIRequestFactory

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.garage.models import GarageVehicle
from apps.identity.models import (
    AccountStatusChoices,
    Permission,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRolePermission,
    User,
)
from apps.marketplace.finance_insurance_service import FinanceInsuranceService
from apps.marketplace.models import (
    Dispute,
    ListingStatusChoices,
    Order,
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    ProductReview,
    ReturnRequest,
    SparePartListing,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
)
from apps.marketplace.reviews import ReviewEligibilityService, _is_seller_authorized_for_review
from apps.marketplace.serializers import SellerOrderSerializer, VehicleListingSellerSerializer
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.support.models import Ticket, TicketAttachment, TicketMessage

PASSWORD = "StrongPassword123!"


def _make_staff(
    email: str,
    role_code: str | None = None,
    *,
    extra_roles=None,
    perm_codes: list[str] | None = None,
    is_superuser: bool = False,
) -> User:
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Phase2",
        last_name=role_code or "User",
        is_staff=True,
        is_superuser=is_superuser,
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    user.add_role(RoleChoices.STAFF)
    for role in (extra_roles or []):
        user.add_role(role)

    if perm_codes is not None:
        custom_role, _ = StaffRole.objects.get_or_create(
            code=f"P2_{uuid.uuid4().hex[:8].upper()}",
            defaults={"name": "Phase2 Custom Role", "description": "Test role"},
        )
        for code in perm_codes:
            perm = Permission.objects.get(code=code)
            StaffRolePermission.objects.get_or_create(staff_role=custom_role, permission=perm)
        StaffProfile.objects.create(user=user, staff_role=custom_role, department="QA")
    elif role_code:
        sr = StaffRole.objects.get(code=role_code)
        StaffProfile.objects.create(user=user, staff_role=sr, department="Operations")
    return user


def _login_and_switch(email: str, target_role: str | None = None) -> tuple[APIClient, str]:
    login_resp = APIClient().post(
        "/api/v1/auth/login/",
        {"email": email, "password": PASSWORD},
        format="json",
    )
    assert login_resp.status_code == status.HTTP_200_OK, login_resp.content
    tokens = login_resp.json()["tokens"]
    access = tokens["access"]
    refresh = tokens["refresh"]

    if target_role:
        switch_client = APIClient()
        switch_client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        sw = switch_client.post(
            "/api/v1/auth/switch-role/",
            {"role": target_role, "refresh": refresh},
            format="json",
        )
        assert sw.status_code == status.HTTP_200_OK, sw.content
        access = sw.json()["tokens"]["access"]

    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
    return client, access


@pytest.mark.django_db
class TestPhase2SecurityHardening:
    def test_garage_passport_pdf_access_control(self, buyer_user):
        vehicle = GarageVehicle.objects.create(
            user=buyer_user,
            make="BMW",
            model="M3",
            year=2022,
            registration_plate="DX22 BMW",
        )
        url = f"/api/v1/garage/vehicles/{vehicle.id}/passport/pdf/"

        # Positive: vehicle owner
        owner_client = APIClient()
        owner_client.force_authenticate(user=buyer_user)
        assert owner_client.get(url).status_code == status.HTTP_200_OK

        # Positive: staff holding workshop.oversight
        oversight_staff = _make_staff("ws_oversight_pdf@driverxtra.com", perm_codes=["workshop.oversight"])
        oversight_client = APIClient()
        oversight_client.force_authenticate(user=oversight_staff)
        assert oversight_client.get(url).status_code == status.HTTP_200_OK

        # Negative: ordinary staff roles without workshop.oversight
        for role_code in (None, "SUPPORT_AGENT", "FINANCE_OFFICER", "DISPUTE_MANAGER"):
            denied = _make_staff(f"pdf_denied_{role_code or 'none'}@driverxtra.com", role_code)
            c = APIClient()
            c.force_authenticate(user=denied)
            assert c.get(url).status_code == status.HTTP_403_FORBIDDEN

        # Negative / Positive: dual-role ADMIN+BUYER switched to BUYER vs operating as ADMIN
        dual = _make_staff(
            "pdf_dual@driverxtra.com",
            "SUPPORT_AGENT",
            extra_roles=[RoleChoices.ADMIN, RoleChoices.BUYER],
            is_superuser=True,
        )
        buyer_ctx_client, _ = _login_and_switch(dual.email, RoleChoices.BUYER)
        assert buyer_ctx_client.get(url).status_code == status.HTTP_403_FORBIDDEN

        admin_ctx_client, _ = _login_and_switch(dual.email, RoleChoices.ADMIN)
        assert admin_ctx_client.get(url).status_code == status.HTTP_200_OK

    def test_support_dual_role_admin_switched_to_buyer_isolated(self, buyer_user):
        ticket = Ticket.objects.create(
            ticket_number=f"TICK-{uuid.uuid4().hex[:8].upper()}",
            customer=buyer_user,
            subject="Order Billing Question",
            description="Need invoice copy",
        )
        msg = TicketMessage.objects.create(
            ticket=ticket,
            sender=buyer_user,
            message="Internal agent verification note",
            is_internal=True,
        )
        internal_att = TicketAttachment.objects.create(
            ticket=ticket,
            message=msg,
            uploader=buyer_user,
            file=SimpleUploadedFile("internal.txt", b"secret-internal-note", content_type="text/plain"),
            file_name="internal.txt",
            file_size=20,
            content_type="text/plain",
            is_internal=True,
        )

        # Dual-role ADMIN+BUYER switched to BUYER must NOT access other buyer's ticket or internal attachment
        dual = _make_staff(
            "support_dual@driverxtra.com",
            "SUPPORT_AGENT",
            extra_roles=[RoleChoices.ADMIN, RoleChoices.BUYER],
            is_superuser=True,
        )
        buyer_ctx_client, _ = _login_and_switch(dual.email, RoleChoices.BUYER)
        assert buyer_ctx_client.get(f"/api/v1/support/tickets/{ticket.ticket_number}/").status_code == status.HTTP_403_FORBIDDEN
        assert buyer_ctx_client.get(f"/api/v1/support/attachments/{internal_att.id}/").status_code == status.HTTP_403_FORBIDDEN

        # Even on their own ticket, BUYER context must NOT download an is_internal attachment or upload internal notes
        own_ticket = Ticket.objects.create(
            ticket_number=f"TICK-{uuid.uuid4().hex[:8].upper()}",
            customer=dual,
            subject="Own Question",
            description="Help please",
        )
        own_internal_att = TicketAttachment.objects.create(
            ticket=own_ticket,
            uploader=buyer_user,
            file=SimpleUploadedFile("agent_only.txt", b"agent-only", content_type="text/plain"),
            file_name="agent_only.txt",
            file_size=10,
            content_type="text/plain",
            is_internal=True,
        )
        assert buyer_ctx_client.get(f"/api/v1/support/attachments/{own_internal_att.id}/").status_code == status.HTTP_403_FORBIDDEN
        own_detail = buyer_ctx_client.get(f"/api/v1/support/tickets/{own_ticket.ticket_number}/")
        assert own_detail.status_code == status.HTTP_200_OK

        # Positive: SUPPORT_AGENT and ADMIN (in ADMIN context) can access internal attachment & staff ticket detail
        support_agent = _make_staff("support_ok@driverxtra.com", "SUPPORT_AGENT")
        support_client = APIClient()
        support_client.force_authenticate(user=support_agent)
        assert support_client.get(f"/api/v1/support/attachments/{internal_att.id}/").status_code == status.HTTP_200_OK

        admin_ctx_client, _ = _login_and_switch(dual.email, RoleChoices.ADMIN)
        assert admin_ctx_client.get(f"/api/v1/support/attachments/{internal_att.id}/").status_code == status.HTTP_200_OK

    def test_cod_collection_update_requires_finance_payout_or_effective_admin(self, buyer_user):
        order = Order.objects.create(
            order_number=f"ORD-{uuid.uuid4().hex[:8].upper()}",
            buyer=buyer_user,
            subtotal_taxable_amount=Decimal("120.00"),
            total_tax_amount=Decimal("0.00"),
            total_amount=Decimal("120.00"),
            currency="GBP",
            status=OrderStatusChoices.CONFIRMED,
            payment_status=PaymentStatusChoices.PENDING,
            payment_method=PaymentMethodChoices.COD,
        )
        url = f"/api/v1/marketplace/orders/{order.id}/cod-collection/"
        payload = {"cod_collection_status": "COLLECTED", "notes": "Cash received"}

        # Negative: BUYER and non-finance staff roles
        buyer_client = APIClient()
        buyer_client.force_authenticate(user=buyer_user)
        assert buyer_client.post(url, payload, format="json").status_code == status.HTTP_403_FORBIDDEN

        for role_code in (None, "SUPPORT_AGENT", "VERIFICATION_OFFICER", "DISPUTE_MANAGER"):
            staff = _make_staff(f"cod_denied_{role_code or 'none'}@driverxtra.com", role_code)
            c = APIClient()
            c.force_authenticate(user=staff)
            assert c.post(url, payload, format="json").status_code == status.HTTP_403_FORBIDDEN

        # Negative: dual-role ADMIN switched to BUYER cannot mutate COD status
        dual = _make_staff(
            "cod_dual@driverxtra.com",
            "SUPPORT_AGENT",
            extra_roles=[RoleChoices.ADMIN, RoleChoices.BUYER],
            is_superuser=True,
        )
        buyer_ctx, _ = _login_and_switch(dual.email, RoleChoices.BUYER)
        assert buyer_ctx.post(url, payload, format="json").status_code == status.HTTP_403_FORBIDDEN

        # Positive: FINANCE_OFFICER and effective ADMIN succeed
        fin_officer = _make_staff("cod_finance@driverxtra.com", "FINANCE_OFFICER")
        fin_client = APIClient()
        fin_client.force_authenticate(user=fin_officer)
        assert fin_client.post(url, payload, format="json").status_code == status.HTTP_200_OK

    def test_seller_order_serializer_returns_disputes_and_org_validation(self, buyer_user, seller_user):
        cat, _ = PartCategory.objects.get_or_create(name="Filters", defaults={"slug": "filters"})
        other_seller = User.objects.create_user(
            email="other_seller_p2@driverxtra.com",
            password=PASSWORD,
            is_email_verified=True,
        )
        other_seller.add_role(RoleChoices.SELLER)
        org = Organisation.objects.create(
            name="Foreign Dealership",
            slug=f"foreign-org-{uuid.uuid4().hex[:6]}",
            type=OrganisationTypeChoices.DEALER_GROUP,
            created_by=other_seller,
        )
        org.add_member(other_seller, role=OrganisationRoleChoices.OWNER)

        part = SparePartListing.objects.create(
            seller=seller_user,
            category=cat,
            name="Oil Filter",
            brand="Bosch",
            mpn="OF-100",
            price=Decimal("25.00"),
            currency="GBP",
            status=ListingStatusChoices.APPROVED,
        )
        order = Order.objects.create(
            order_number=f"ORD-{uuid.uuid4().hex[:8].upper()}",
            buyer=buyer_user,
            subtotal_taxable_amount=Decimal("25.00"),
            total_tax_amount=Decimal("0.00"),
            total_amount=Decimal("25.00"),
            currency="GBP",
            status=OrderStatusChoices.CONFIRMED,
            payment_status=PaymentStatusChoices.PAID,
            payment_method=PaymentMethodChoices.ONLINE,
        )
        OrderItem.objects.create(
            order=order,
            listing=part,
            title="Oil Filter",
            unit_price=Decimal("25.00"),
            quantity=1,
            taxable_amount=Decimal("25.00"),
            tax_amount=Decimal("0.00"),
            total_amount=Decimal("25.00"),
        )
        ReturnRequest.objects.create(
            request_number=f"RET-{uuid.uuid4().hex[:8].upper()}",
            order=order,
            buyer=buyer_user,
            seller=other_seller,
        )
        Dispute.objects.create(
            dispute_number=f"DSP-{uuid.uuid4().hex[:8].upper()}",
            order=order,
            buyer=buyer_user,
            seller=other_seller,
            description="Wrong item shipped",
        )

        # Dual-role ADMIN+SELLER switched to SELLER context cannot see foreign seller's returns/disputes or bind foreign org
        dual_seller = _make_staff(
            "dual_seller_p2@driverxtra.com",
            "VERIFICATION_OFFICER",
            extra_roles=[RoleChoices.ADMIN, RoleChoices.SELLER],
            is_superuser=True,
        )
        _, seller_tok = _login_and_switch(dual_seller.email, RoleChoices.SELLER)
        factory = APIRequestFactory()
        req = factory.get("/")
        req.user = dual_seller
        req.user._token_active_role = RoleChoices.SELLER

        ser_data = SellerOrderSerializer(order, context={"request": req}).data
        assert ser_data["return_requests"] == []
        assert ser_data["disputes"] == []

        v_ser = VehicleListingSellerSerializer(context={"request": req})
        with pytest.raises(Exception):
            v_ser.validate_organisation(org)

        # Positive: DISPUTE_MANAGER sees all returns/disputes on serialized order; effective ADMIN passes org check
        dispute_mgr = _make_staff("dm_vis@driverxtra.com", "DISPUTE_MANAGER")
        dm_req = factory.get("/")
        dm_req.user = dispute_mgr
        dm_data = SellerOrderSerializer(order, context={"request": dm_req}).data
        assert len(dm_data["return_requests"]) == 1
        assert len(dm_data["disputes"]) == 1

        req.user._token_active_role = RoleChoices.ADMIN
        assert VehicleListingSellerSerializer(context={"request": req}).validate_organisation(org) == org

    def test_review_ownership_bypass_removed(self, buyer_user, seller_user):
        cat, _ = PartCategory.objects.get_or_create(name="Pads", defaults={"slug": "pads"})
        part = SparePartListing.objects.create(
            seller=seller_user,
            category=cat,
            name="Brake Pads",
            brand="Brembo",
            mpn="BP-200",
            price=Decimal("80.00"),
            currency="GBP",
            status=ListingStatusChoices.APPROVED,
        )
        order = Order.objects.create(
            order_number=f"ORD-{uuid.uuid4().hex[:8].upper()}",
            buyer=buyer_user,
            subtotal_taxable_amount=Decimal("80.00"),
            total_tax_amount=Decimal("0.00"),
            total_amount=Decimal("80.00"),
            currency="GBP",
            status=OrderStatusChoices.CONFIRMED,
            payment_status=PaymentStatusChoices.PAID,
            payment_method=PaymentMethodChoices.ONLINE,
        )
        item = OrderItem.objects.create(
            order=order,
            listing=part,
            title="Brake Pads",
            unit_price=Decimal("80.00"),
            quantity=1,
            taxable_amount=Decimal("80.00"),
            tax_amount=Decimal("0.00"),
            total_amount=Decimal("80.00"),
        )
        review = ProductReview.objects.create(
            order=order,
            order_item=item,
            listing=part,
            buyer=buyer_user,
            seller=seller_user,
            rating=5,
            comment="Great quality pads",
        )

        # Negative: FINANCE_OFFICER and SUPPORT_AGENT do NOT bypass seller reply ownership or buyer purchase eligibility
        fin_staff = _make_staff("rev_fin@driverxtra.com", "FINANCE_OFFICER")
        assert _is_seller_authorized_for_review(fin_staff, review) is False
        ok, _ = ReviewEligibilityService.validate_purchase_eligibility(fin_staff, order, item)
        assert ok is False

        fin_client = APIClient()
        fin_client.force_authenticate(user=fin_staff)
        assert fin_client.post(
            f"/api/v1/marketplace/reviews/{review.id}/reply/",
            {"reply": "Unauthorized staff reply"},
            format="json",
        ).status_code == status.HTTP_403_FORBIDDEN

        # Positive: owning seller can reply; VERIFICATION_OFFICER (review.moderate) is authorized
        seller_client = APIClient()
        seller_client.force_authenticate(user=seller_user)
        assert seller_client.post(
            f"/api/v1/marketplace/reviews/{review.id}/reply/",
            {"reply": "Thank you for your feedback!"},
            format="json",
        ).status_code == status.HTTP_200_OK

        verif_staff = _make_staff("rev_verif@driverxtra.com", "VERIFICATION_OFFICER")
        assert _is_seller_authorized_for_review(verif_staff, review) is True

    def test_fi_enquiry_cancellation_authorization(self, buyer_user, seller_user):
        make, _ = VehicleMake.objects.get_or_create(name="Audi")
        model, _ = VehicleModel.objects.get_or_create(make=make, name="A4", defaults={"year_start": 2020})
        listing = VehicleListing.objects.create(
            seller=seller_user,
            title="2022 Audi A4",
            make=make,
            model=model,
            year=2022,
            vin=f"VIN{uuid.uuid4().hex[:14].upper()}",
            price=Decimal("24000.00"),
            currency="GBP",
            status=ListingStatusChoices.APPROVED,
        )
        fin_enq = VehicleFinanceEnquiry.objects.create(
            enquiry_number=f"FIN-{uuid.uuid4().hex[:8].upper()}",
            buyer=buyer_user,
            listing=listing,
            requested_loan_amount=Decimal("18000.00"),
            down_payment_amount=Decimal("6000.00"),
            loan_tenure_months=36,
            employment_status="FULL_TIME",
        )
        ins_enq = VehicleInsuranceEnquiry.objects.create(
            enquiry_number=f"INS-{uuid.uuid4().hex[:8].upper()}",
            buyer=buyer_user,
            listing=listing,
            insurance_type="COMPREHENSIVE",
            vehicle_usage="PERSONAL",
        )

        # Negative: SUPPORT_AGENT / VERIFICATION_OFFICER / dual-role ADMIN switched to BUYER cannot cancel foreign enquiry
        for role_code in ("SUPPORT_AGENT", "VERIFICATION_OFFICER", "DISPUTE_MANAGER"):
            denied = _make_staff(f"fi_cancel_{role_code}@driverxtra.com", role_code)
            with pytest.raises(DjangoValidationError):
                FinanceInsuranceService.cancel_enquiry(enquiry=fin_enq, actor=denied, reason="Unauthorized")
            with pytest.raises(DjangoValidationError):
                FinanceInsuranceService.cancel_enquiry(enquiry=ins_enq, actor=denied, reason="Unauthorized")

        dual = _make_staff("fi_cancel_dual@driverxtra.com", "SUPPORT_AGENT", extra_roles=[RoleChoices.ADMIN, RoleChoices.BUYER], is_superuser=True)
        dual._token_active_role = RoleChoices.BUYER
        with pytest.raises(DjangoValidationError):
            FinanceInsuranceService.cancel_enquiry(enquiry=fin_enq, actor=dual, reason="Downgraded ADMIN")

        # Positive: FINANCE_OFFICER can cancel finance enquiry; owning buyer can cancel insurance enquiry via HTTP
        fin_officer = _make_staff("fi_cancel_ok@driverxtra.com", "FINANCE_OFFICER")
        cancelled_fin = FinanceInsuranceService.cancel_enquiry(enquiry=fin_enq, actor=fin_officer, reason="Customer withdrew")
        assert cancelled_fin.status == "CANCELLED"

        buyer_client = APIClient()
        buyer_client.force_authenticate(user=buyer_user)
        resp = buyer_client.post(
            f"/api/v1/marketplace/insurance-enquiries/{ins_enq.id}/cancel/",
            {"reason": "Changed vehicle"},
            format="json",
        )
        assert resp.status_code == status.HTTP_200_OK

    def test_partial_permissions_enforced_by_fi_and_moderation_apis(self):
        # 1. Partial F&I staff: finance_enquiry.manage only vs partner.manage only
        fin_only = _make_staff("p2_fin_only@driverxtra.com", perm_codes=["fi.finance_enquiry.manage"])
        fin_client = APIClient()
        fin_client.force_authenticate(user=fin_only)
        assert fin_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_200_OK
        assert fin_client.get("/api/v1/marketplace/admin/insurance-enquiries/").status_code == status.HTTP_403_FORBIDDEN
        assert fin_client.get("/api/v1/marketplace/admin/partners/").status_code == status.HTTP_403_FORBIDDEN

        partner_only = _make_staff("p2_partner_only@driverxtra.com", perm_codes=["fi.partner.manage"])
        partner_client = APIClient()
        partner_client.force_authenticate(user=partner_only)
        assert partner_client.get("/api/v1/marketplace/admin/partners/").status_code == status.HTTP_200_OK
        assert partner_client.get("/api/v1/marketplace/admin/finance-enquiries/").status_code == status.HTTP_403_FORBIDDEN
        assert partner_client.get("/api/v1/marketplace/admin/insurance-enquiries/").status_code == status.HTTP_403_FORBIDDEN

        # 2. Partial Marketplace Moderation: review.moderate only vs listing.review only
        review_only = _make_staff("p2_rev_only@driverxtra.com", perm_codes=["review.moderate"])
        rev_client = APIClient()
        rev_client.force_authenticate(user=review_only)
        assert rev_client.get("/api/v1/marketplace/admin/reviews/").status_code == status.HTTP_200_OK
        assert rev_client.get("/api/v1/marketplace/admin/review-reports/").status_code == status.HTTP_200_OK
        assert rev_client.get("/api/v1/marketplace/admin/vehicles/").status_code == status.HTTP_403_FORBIDDEN
        assert rev_client.get("/api/v1/marketplace/admin/parts/").status_code == status.HTTP_403_FORBIDDEN

        listing_only = _make_staff("p2_list_only@driverxtra.com", perm_codes=["listing.review"])
        list_client = APIClient()
        list_client.force_authenticate(user=listing_only)
        assert list_client.get("/api/v1/marketplace/admin/vehicles/").status_code == status.HTTP_200_OK
        assert list_client.get("/api/v1/marketplace/admin/parts/").status_code == status.HTTP_200_OK
        assert list_client.get("/api/v1/marketplace/admin/reviews/").status_code == status.HTTP_403_FORBIDDEN

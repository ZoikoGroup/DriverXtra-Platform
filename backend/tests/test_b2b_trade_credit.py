"""Tests for B2B Trade Credit, Credit Limits, Invoicing and Accounts Receivable.

Covers:
1. Dealer credit account creation and eligibility.
2. Credit limit requests & Maker-Checker dual authorization enforcement.
3. Credit ledger immutability and balance consistency.
4. Trade credit checkout, atomic reservation, consumption, and invoice generation.
5. Order cancellation and credit restoration.
6. Partial and full invoice payments and credit limit replenishment.
7. Accounts receivable metrics and invoice aging calculations.
8. Professional ReportLab invoice PDF generation.
9. Multi-tenant organisation scoping and permission isolation.
"""

from decimal import Decimal
import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory
from apps.identity.models import (
    AccountStatusChoices,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRoleChoices,
    User,
)
from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
from apps.marketplace.models import (
    B2BInvoice,
    CreditAccountStatusChoices,
    CreditLedgerEntry,
    CreditLedgerEntryTypeChoices,
    DealerCreditAccount,
    DealerOrganisationProfile,
    DealerOrganisationStatusChoices,
    DealerTier,
    DealerTierChoices,
    ImmutableRecordError,
    InvoicePayment,
    InvoiceStatusChoices,
    ListingStatusChoices,
    Order,
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    PaymentTermsChoices,
    SparePartListing,
)
from apps.marketplace.trade_credit_service import TradeCreditService
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def category_suspension(db):
    return PartCategory.objects.create(name="Suspension Parts", slug="suspension-parts-tc")


@pytest.fixture
def dealer_owner(db):
    user = User.objects.create_user(
        email="dealer_owner@zenithmotors.co.uk",
        password="Password123!",
        first_name="Oliver",
        last_name="Owner",
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def dealer_member(db):
    user = User.objects.create_user(
        email="dealer_member@zenithmotors.co.uk",
        password="Password123!",
        first_name="Mark",
        last_name="Member",
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def other_dealer_user(db):
    user = User.objects.create_user(
        email="rival@apexautos.co.uk",
        password="Password123!",
        first_name="Ryan",
        last_name="Rival",
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def finance_officer(db):
    user = User.objects.create_user(
        email="finance_officer@driverxtra.com",
        password="Password123!",
        first_name="Fiona",
        last_name="Finance",
        is_staff=True,
    )
    user.add_role(RoleChoices.STAFF)
    staff_role, _ = StaffRole.objects.get_or_create(
        code=StaffRoleChoices.FINANCE_OFFICER,
        defaults={"name": "Finance Officer", "department": "Finance"},
    )
    StaffProfile.objects.get_or_create(
        user=user,
        defaults={"staff_role": staff_role, "department": "Finance"},
    )
    return user


@pytest.fixture
def platform_admin(db):
    user = User.objects.create_superuser(
        email="super_admin@driverxtra.com",
        password="Password123!",
        first_name="Super",
        last_name="Admin",
    )
    user.add_role(RoleChoices.ADMIN)
    return user


@pytest.fixture
def verified_dealer_org(db, dealer_owner, dealer_member):
    org = Organisation.objects.create(
        name="Zenith Motors Ltd",
        slug="zenith-motors-tc",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
    )
    tier, _ = DealerTier.objects.get_or_create(
        code=DealerTierChoices.GOLD,
        defaults={"name": "Gold Tier", "default_discount_percentage": Decimal("10.00"), "priority": 10},
    )
    profile = DealerOrganisationProfile.objects.create(
        organisation=org,
        status=DealerOrganisationStatusChoices.ACTIVE,
        tier=tier,
    )
    OrganisationMembership.objects.create(
        user=dealer_owner,
        organisation=org,
        role=OrganisationRoleChoices.OWNER,
        is_active=True,
    )
    OrganisationMembership.objects.create(
        user=dealer_member,
        organisation=org,
        role=OrganisationRoleChoices.MEMBER,
        is_active=True,
    )
    return profile


@pytest.fixture
def other_verified_dealer_org(db, other_dealer_user):
    org = Organisation.objects.create(
        name="Apex Autos Ltd",
        slug="apex-autos-tc",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
    )
    tier, _ = DealerTier.objects.get_or_create(
        code=DealerTierChoices.SILVER,
        defaults={"name": "Silver Tier", "default_discount_percentage": Decimal("5.00"), "priority": 20},
    )
    profile = DealerOrganisationProfile.objects.create(
        organisation=org,
        status=DealerOrganisationStatusChoices.ACTIVE,
        tier=tier,
    )
    OrganisationMembership.objects.create(
        user=other_dealer_user,
        organisation=org,
        role=OrganisationRoleChoices.OWNER,
        is_active=True,
    )
    return profile


@pytest.fixture
def spare_part_item(db, dealer_owner, category_suspension, verified_dealer_org):
    SellerApplication.objects.get_or_create(
        user=dealer_owner,
        defaults={
            "tax_id": "GB112233445",
            "status": SellerApplicationStatusChoices.APPROVED,
            "business_name": "Zenith Motors Ltd",
            "country": "GB",
            "jurisdiction": "GB-ENG",
        },
    )
    return SparePartListing.objects.create(
        seller=dealer_owner,
        organisation=verified_dealer_org.organisation,
        category=category_suspension,
        name="Brembo Front Brake Strut",
        brand="Brembo",
        mpn="BRM-STRUT-990",
        price=Decimal("150.00"),
        currency="GBP",
        stock_quantity=50,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        is_tax_verified=True,
    )


# -----------------------------------------------------------------------------
# 1. Credit Account Creation & Eligibility Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_get_or_create_credit_account_for_verified_dealer(verified_dealer_org):
    account = TradeCreditService.get_or_create_credit_account(verified_dealer_org, currency="GBP")
    assert account.account_number.startswith("DX-CR-")
    assert account.dealer_organisation == verified_dealer_org
    assert account.status == CreditAccountStatusChoices.PENDING_APPROVAL
    assert account.payment_terms == PaymentTermsChoices.PREPAID
    assert account.credit_limit == Decimal("0.00")
    assert account.available_credit == Decimal("0.00")


@pytest.mark.django_db
def test_unverified_dealer_cannot_request_trade_credit(db, dealer_owner):
    org = Organisation.objects.create(name="Unverified Motors", slug="unverified-motors")
    unverified_profile = DealerOrganisationProfile.objects.create(
        organisation=org,
        status=DealerOrganisationStatusChoices.PENDING,
    )
    with pytest.raises(Exception) as excinfo:
        TradeCreditService.get_or_create_credit_account(unverified_profile)
    assert "verified dealer organisations are eligible" in str(excinfo.value)


# -----------------------------------------------------------------------------
# 2. Credit Limit Request & Maker-Checker Dual Authorization
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_request_credit_limit_creates_approval_request(verified_dealer_org, dealer_owner):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Expansion of fleet service parts inventory",
        requester=dealer_owner,
    )
    assert account.status == CreditAccountStatusChoices.PENDING_APPROVAL
    assert account.requested_credit_limit == Decimal("5000.00")
    assert account.requested_payment_terms == PaymentTermsChoices.NET_30
    assert account.approval_request is not None
    assert account.approval_request.action_type == "B2B_TRADE_CREDIT_APPROVAL"
    assert account.approval_request.requester_id == dealer_owner.id


@pytest.mark.django_db
def test_maker_checker_requester_cannot_approve_own_credit(verified_dealer_org, dealer_owner):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Testing self-approval prevention",
        requester=dealer_owner,
    )
    with pytest.raises(Exception) as excinfo:
        TradeCreditService.approve_credit_limit(
            account=account,
            approved_limit=Decimal("5000.00"),
            approved_terms=PaymentTermsChoices.NET_30,
            approver=dealer_owner,
        )
    assert "Maker-checker violation" in str(excinfo.value)


@pytest.mark.django_db
def test_maker_checker_dealer_member_cannot_approve_own_org_credit(verified_dealer_org, dealer_owner, dealer_member):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Testing org member approval prevention",
        requester=dealer_owner,
    )
    with pytest.raises(Exception) as excinfo:
        TradeCreditService.approve_credit_limit(
            account=account,
            approved_limit=Decimal("5000.00"),
            approved_terms=PaymentTermsChoices.NET_30,
            approver=dealer_member,
        )
    assert "Maker-checker violation" in str(excinfo.value) or "Only authorized Finance Officers" in str(excinfo.value)


@pytest.mark.django_db
def test_finance_officer_approves_credit_limit_and_updates_ledger(
    verified_dealer_org, dealer_owner, finance_officer
):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("8000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="High monthly volume order buffer",
        requester=dealer_owner,
    )

    approved_account = TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("8000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
        notes="Verified credit rating and trading history.",
    )

    assert approved_account.status == CreditAccountStatusChoices.ACTIVE
    assert approved_account.credit_limit == Decimal("8000.00")
    assert approved_account.available_credit == Decimal("8000.00")
    assert approved_account.payment_terms == PaymentTermsChoices.NET_30
    assert approved_account.approved_by == finance_officer

    # Verify immutable ledger entry
    entry = CreditLedgerEntry.objects.filter(credit_account=approved_account).first()
    assert entry is not None
    assert entry.entry_type == CreditLedgerEntryTypeChoices.LIMIT_APPROVED
    assert entry.amount == Decimal("8000.00")
    assert entry.balance_after == Decimal("8000.00")
    assert entry.actor == finance_officer


@pytest.mark.django_db
def test_finance_officer_rejects_credit_limit_requires_reason(
    verified_dealer_org, dealer_owner, finance_officer
):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("15000.00"),
        requested_terms=PaymentTermsChoices.NET_60,
        reason="Unbacked credit application",
        requester=dealer_owner,
    )

    with pytest.raises(Exception):
        TradeCreditService.reject_credit_limit(account, rejection_reason="", rejecter=finance_officer)

    rejected_account = TradeCreditService.reject_credit_limit(
        account,
        rejection_reason="Insufficient commercial credit references provided.",
        rejecter=finance_officer,
    )
    assert rejected_account.rejected_by == finance_officer
    assert "Insufficient commercial credit references" in rejected_account.rejection_reason


@pytest.mark.django_db
def test_credit_suspension_and_reactivation(verified_dealer_org, dealer_owner, finance_officer):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Operational credit line",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("5000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )

    # Suspend
    suspended = TradeCreditService.suspend_credit_account(account, actor=finance_officer, reason="Audit review")
    assert suspended.status == CreditAccountStatusChoices.SUSPENDED

    # Reactivate
    reactivated = TradeCreditService.reactivate_credit_account(account, actor=finance_officer, reason="Audit cleared")
    assert reactivated.status == CreditAccountStatusChoices.ACTIVE


# -----------------------------------------------------------------------------
# 3. Credit Ledger Immutability Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_credit_ledger_immutability(verified_dealer_org, dealer_owner, finance_officer):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Standard trade credit",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("5000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )
    entry = CreditLedgerEntry.objects.filter(credit_account=account).first()

    with pytest.raises(ImmutableRecordError):
        entry.amount = Decimal("9999.00")
        entry.save()

    with pytest.raises(ImmutableRecordError):
        entry.delete()


# -----------------------------------------------------------------------------
# 4. Credit-Based Checkout Integration & Invoicing Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_trade_credit_checkout_flow_and_invoice_issuance(
    api_client, verified_dealer_org, dealer_owner, finance_officer, spare_part_item
):
    # Approve trade credit limit
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Stocking purchase orders",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("5000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )

    api_client.force_authenticate(user=dealer_owner)

    checkout_payload = {
        "items": [{"listing_id": str(spare_part_item.id), "quantity": 4}],
        "organisation_id": str(verified_dealer_org.organisation.id),
        "shipping_name": "Zenith Central Workshop",
        "shipping_phone": "+442079460912",
        "shipping_address_line1": "100 Commercial Way",
        "shipping_city": "London",
        "shipping_state": "Greater London",
        "shipping_postal_code": "E14 9GL",
        "shipping_country": "GB",
        "currency": "GBP",
        "payment_method": PaymentMethodChoices.TRADE_CREDIT,
    }

    response = api_client.post(
        "/api/v1/marketplace/orders/checkout/",
        data=checkout_payload,
        format="json",
    )
    assert response.status_code == status.HTTP_201_CREATED, response.data
    order_data = response.data["order"]
    assert order_data["payment_method"] == PaymentMethodChoices.TRADE_CREDIT
    assert order_data["status"] == OrderStatusChoices.CONFIRMED

    # Verify B2B invoice creation
    order = Order.objects.get(id=order_data["id"])
    invoice = B2BInvoice.objects.filter(order=order).first()
    assert invoice is not None
    assert invoice.status == InvoiceStatusChoices.ISSUED
    assert invoice.invoice_number.startswith("DX-INV-")
    assert invoice.credit_account == account
    assert invoice.payment_terms == PaymentTermsChoices.NET_30
    assert invoice.total_amount == order.total_amount
    assert invoice.outstanding_amount == order.total_amount

    # Verify Credit balances & Ledger
    account.refresh_from_db()
    assert account.outstanding_balance == order.total_amount
    assert account.available_credit == Decimal("5000.00") - order.total_amount

    consumed_entry = CreditLedgerEntry.objects.filter(
        credit_account=account,
        entry_type=CreditLedgerEntryTypeChoices.CREDIT_CONSUMED,
    ).first()
    assert consumed_entry is not None
    assert consumed_entry.amount == order.total_amount


@pytest.mark.django_db
def test_insufficient_trade_credit_checkout_rejection(
    api_client, verified_dealer_org, dealer_owner, finance_officer, spare_part_item
):
    # Limit of only 200.00
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("200.00"),
        requested_terms=PaymentTermsChoices.NET_15,
        reason="Small test credit limit",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("200.00"),
        approved_terms=PaymentTermsChoices.NET_15,
        approver=finance_officer,
    )

    api_client.force_authenticate(user=dealer_owner)

    # Order 5 items @ ~150.00 = ~750.00 (exceeds 200.00)
    checkout_payload = {
        "items": [{"listing_id": str(spare_part_item.id), "quantity": 5}],
        "organisation_id": str(verified_dealer_org.organisation.id),
        "shipping_name": "Zenith Workshop",
        "shipping_phone": "+442079460912",
        "shipping_address_line1": "100 Commercial Way",
        "shipping_city": "London",
        "shipping_postal_code": "E14 9GL",
        "shipping_country": "GB",
        "currency": "GBP",
        "payment_method": PaymentMethodChoices.TRADE_CREDIT,
    }

    response = api_client.post(
        "/api/v1/marketplace/orders/checkout/",
        data=checkout_payload,
        format="json",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.data["code"] == "INSUFFICIENT_TRADE_CREDIT"


# -----------------------------------------------------------------------------
# 5. Order Cancellation & Credit Release Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_order_cancellation_releases_credit_and_cancels_invoice(
    verified_dealer_org, dealer_owner, finance_officer, spare_part_item
):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("2000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Credit for test order cancellation",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("2000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )

    order = Order.objects.create(
        buyer=dealer_owner,
        order_number="DX-ORD-CANCEL-TEST",
        status=OrderStatusChoices.CONFIRMED,
        payment_method=PaymentMethodChoices.TRADE_CREDIT,
        payment_status=PaymentStatusChoices.PAID,
        currency="GBP",
        subtotal_taxable_amount=Decimal("300.00"),
        total_tax_amount=Decimal("60.00"),
        total_amount=Decimal("360.00"),
        shipping_country="GB",
    )

    TradeCreditService.reserve_and_consume_credit_for_order(account, order, actor=dealer_owner)
    account.refresh_from_db()
    assert account.available_credit == Decimal("1640.00")
    assert account.outstanding_balance == Decimal("360.00")

    # Cancel order and release credit
    TradeCreditService.release_credit_for_cancelled_order(order, actor=dealer_owner, reason="Buyer return request")

    account.refresh_from_db()
    assert account.available_credit == Decimal("2000.00")
    assert account.outstanding_balance == Decimal("0.00")

    invoice = B2BInvoice.objects.get(order=order)
    assert invoice.status == InvoiceStatusChoices.CANCELLED
    assert invoice.outstanding_amount == Decimal("0.00")


# -----------------------------------------------------------------------------
# 6. Invoice Settlement & Payment Recording Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_partial_and_full_invoice_settlement(
    verified_dealer_org, dealer_owner, finance_officer
):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("3000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Testing settlement",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("3000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )

    order = Order.objects.create(
        buyer=dealer_owner,
        order_number="DX-ORD-PAY-TEST",
        status=OrderStatusChoices.CONFIRMED,
        payment_method=PaymentMethodChoices.TRADE_CREDIT,
        payment_status=PaymentStatusChoices.PAID,
        currency="GBP",
        subtotal_taxable_amount=Decimal("1000.00"),
        total_tax_amount=Decimal("200.00"),
        total_amount=Decimal("1200.00"),
        shipping_country="GB",
    )

    _, invoice = TradeCreditService.reserve_and_consume_credit_for_order(account, order, actor=dealer_owner)
    assert invoice.outstanding_amount == Decimal("1200.00")
    assert invoice.status == InvoiceStatusChoices.ISSUED

    # 1. Partial payment of 400.00
    inv, p1 = TradeCreditService.record_invoice_payment(
        invoice=invoice,
        amount=Decimal("400.00"),
        payment_method="BANK_TRANSFER",
        payment_reference="BACS-REF-4455",
        actor=finance_officer,
        notes="First tranche remittance",
    )
    assert inv.status == InvoiceStatusChoices.PARTIALLY_PAID
    assert inv.amount_paid == Decimal("400.00")
    assert inv.outstanding_amount == Decimal("800.00")

    account.refresh_from_db()
    assert account.outstanding_balance == Decimal("800.00")
    assert account.available_credit == Decimal("2200.00")

    # 2. Final settlement of 800.00
    inv, p2 = TradeCreditService.record_invoice_payment(
        invoice=inv,
        amount=Decimal("800.00"),
        payment_method="BANK_TRANSFER",
        payment_reference="BACS-REF-4456",
        actor=finance_officer,
        notes="Final balance cleared",
    )
    assert inv.status == InvoiceStatusChoices.PAID
    assert inv.amount_paid == Decimal("1200.00")
    assert inv.outstanding_amount == Decimal("0.00")
    assert inv.paid_at is not None

    account.refresh_from_db()
    assert account.outstanding_balance == Decimal("0.00")
    assert account.available_credit == Decimal("3000.00")


# -----------------------------------------------------------------------------
# 7. Invoice PDF Generation Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_invoice_pdf_generation(verified_dealer_org, dealer_owner, finance_officer):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("2000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="PDF test credit",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("2000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )

    order = Order.objects.create(
        buyer=dealer_owner,
        order_number="DX-ORD-PDF-TEST",
        status=OrderStatusChoices.CONFIRMED,
        payment_method=PaymentMethodChoices.TRADE_CREDIT,
        payment_status=PaymentStatusChoices.PAID,
        currency="GBP",
        subtotal_taxable_amount=Decimal("500.00"),
        total_tax_amount=Decimal("100.00"),
        total_amount=Decimal("600.00"),
        shipping_country="GB",
    )

    _, invoice = TradeCreditService.reserve_and_consume_credit_for_order(account, order, actor=dealer_owner)
    pdf_bytes = TradeCreditService.generate_invoice_pdf(invoice)

    assert isinstance(pdf_bytes, bytes)
    assert len(pdf_bytes) > 500
    assert pdf_bytes.startswith(b"%PDF-")


# -----------------------------------------------------------------------------
# 8. Accounts Receivable Metrics & Aging Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_accounts_receivable_metrics_and_aging(
    verified_dealer_org, dealer_owner, finance_officer
):
    account = TradeCreditService.request_credit_limit(
        dealer_org=verified_dealer_org,
        requested_limit=Decimal("5000.00"),
        requested_terms=PaymentTermsChoices.NET_30,
        reason="Metrics test",
        requester=dealer_owner,
    )
    TradeCreditService.approve_credit_limit(
        account=account,
        approved_limit=Decimal("5000.00"),
        approved_terms=PaymentTermsChoices.NET_30,
        approver=finance_officer,
    )

    now = timezone.now()
    # 1. Current invoice due in 10 days
    inv1 = B2BInvoice.objects.create(
        invoice_number="DX-INV-METRIC-1",
        dealer_organisation=verified_dealer_org,
        credit_account=account,
        order=Order.objects.create(
            buyer=dealer_owner,
            order_number="ORD-M1",
            subtotal_taxable_amount=Decimal("500.00"),
            total_tax_amount=Decimal("0.00"),
            total_amount=Decimal("500.00"),
            shipping_country="GB",
        ),
        invoice_date=now - timezone.timedelta(days=5),
        due_date=now + timezone.timedelta(days=10),
        total_amount=Decimal("500.00"),
        outstanding_amount=Decimal("500.00"),
        currency="GBP",
        status=InvoiceStatusChoices.ISSUED,
    )

    # 2. Overdue invoice by 15 days
    inv2 = B2BInvoice.objects.create(
        invoice_number="DX-INV-METRIC-2",
        dealer_organisation=verified_dealer_org,
        credit_account=account,
        order=Order.objects.create(
            buyer=dealer_owner,
            order_number="ORD-M2",
            subtotal_taxable_amount=Decimal("300.00"),
            total_tax_amount=Decimal("0.00"),
            total_amount=Decimal("300.00"),
            shipping_country="GB",
        ),
        invoice_date=now - timezone.timedelta(days=45),
        due_date=now - timezone.timedelta(days=15),
        total_amount=Decimal("300.00"),
        outstanding_amount=Decimal("300.00"),
        currency="GBP",
        status=InvoiceStatusChoices.ISSUED,
    )

    metrics = TradeCreditService.get_accounts_receivable_metrics(dealer_org_id=str(verified_dealer_org.id))
    assert Decimal(metrics["total_receivables"]) == Decimal("800.00")
    assert Decimal(metrics["aging"]["current"]) == Decimal("500.00")
    assert Decimal(metrics["aging"]["days_1_30"]) == Decimal("300.00")


# -----------------------------------------------------------------------------
# 9. Multi-Tenant Scoping & Permission Isolation Tests
# -----------------------------------------------------------------------------
@pytest.mark.django_db
def test_dealer_isolation_cannot_access_other_dealer_credit(
    api_client, verified_dealer_org, other_verified_dealer_org, dealer_owner, other_dealer_user
):
    # Setup credit account for dealer A
    TradeCreditService.get_or_create_credit_account(verified_dealer_org, currency="GBP")

    # Dealer B attempts to query Dealer A's credit ledger or invoices
    api_client.force_authenticate(user=other_dealer_user)
    response = api_client.get(
        f"/api/v1/marketplace/b2b/invoices/?organisation_id={verified_dealer_org.id}"
    )
    # Organization scoping should not expose Dealer A's data to Dealer B
    assert response.status_code == status.HTTP_200_OK
    assert response.data["count"] == 0

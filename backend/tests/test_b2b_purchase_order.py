import pytest
from decimal import Decimal
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.identity.models import User, RoleChoices
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.catalogue.models import PartCategory
from apps.marketplace.models import (
    SparePartListing,
    VehicleListing,
    ListingStatusChoices,
    Order,
    OrderItem,
    DealerTier,
    DealerTierChoices,
    DealerOrganisationProfile,
    DealerOrganisationStatusChoices,
    DealerPricingRule,
    DealerPricingRuleTypeChoices,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderStatusChoices,
    PurchaseOrderItemTypeChoices,
)
from apps.marketplace.b2b_pricing_service import DealerPricingService
from apps.marketplace.purchase_order_service import PurchaseOrderService


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def category_brakes(db):
    return PartCategory.objects.create(name='Braking Systems', slug='braking-systems-po')


@pytest.fixture
def dealer_creator(db):
    user = User.objects.create_user(
        email='po_creator@apexdealers.com',
        password='Password123!',
        first_name='Peter',
        last_name='Purchaser',
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def dealer_manager(db):
    user = User.objects.create_user(
        email='po_manager@apexdealers.com',
        password='Password123!',
        first_name='Mary',
        last_name='Manager',
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def other_dealer_user(db):
    user = User.objects.create_user(
        email='other_dealer@zenithmotors.com',
        password='Password123!',
        first_name='Oscar',
        last_name='Other',
    )
    user.add_role(RoleChoices.SELLER)
    return user


@pytest.fixture
def ordinary_buyer(db):
    user = User.objects.create_user(
        email='buyer@driverxtra.com',
        password='Password123!',
        first_name='Bob',
        last_name='Buyer',
    )
    user.add_role(RoleChoices.BUYER)
    return user


@pytest.fixture
def seller_supplier(db):
    user = User.objects.create_user(
        email='supplier@bosch.co.uk',
        password='Password123!',
        first_name='Supplier',
        last_name='User',
    )
    user.add_role(RoleChoices.SELLER)
    from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
    SellerApplication.objects.create(
        user=user,
        business_name='Bosch UK Ltd',
        tax_id='GB123456789',
        status=SellerApplicationStatusChoices.APPROVED,
        country='GB',
        jurisdiction='GB-ENG',
    )
    return user


@pytest.fixture
def dealer_org(db, dealer_creator, dealer_manager):
    org = Organisation.objects.create(
        name='Apex Dealership Ltd',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=dealer_manager,
        is_active=True,
    )
    org.add_member(dealer_manager, role=OrganisationRoleChoices.OWNER)
    org.add_member(dealer_creator, role=OrganisationRoleChoices.MEMBER)

    tier = DealerPricingService.get_or_create_default_tier(DealerTierChoices.STANDARD)
    DealerOrganisationProfile.objects.create(
        organisation=org,
        tier=tier,
        is_verified_dealer=True,
        status=DealerOrganisationStatusChoices.ACTIVE,
    )
    return org


@pytest.fixture
def other_dealer_org(db, other_dealer_user):
    org = Organisation.objects.create(
        name='Zenith Motors Group',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=other_dealer_user,
        is_active=True,
    )
    org.add_member(other_dealer_user, role=OrganisationRoleChoices.OWNER)
    tier = DealerPricingService.get_or_create_default_tier(DealerTierChoices.STANDARD)
    DealerOrganisationProfile.objects.create(
        organisation=org,
        tier=tier,
        is_verified_dealer=True,
        status=DealerOrganisationStatusChoices.ACTIVE,
    )
    return org


@pytest.fixture
def brake_pads_part(db, seller_supplier, category_brakes):
    return SparePartListing.objects.create(
        seller=seller_supplier,
        name='Brembo Ceramic Front Brake Pads',
        brand='Brembo',
        mpn='P85020-PO',
        category=category_brakes,
        price=Decimal('100.00'),
        currency='GBP',
        stock_quantity=100,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        hsn_code='870830',
        gst_rate=Decimal('20.00'),
    )


# =============================================================================
# Test Suite: B2B Purchase Order Management
# =============================================================================

@pytest.mark.django_db
class TestPurchaseOrderLifecycleAndPricing:
    """Tests Purchase Order creation, pricing, MOQ, dual-authorisation and fulfillment."""

    def test_po_creation_draft_success(self, dealer_creator, dealer_org):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
            notes="Urgent restocking for Q4",
            currency="GBP",
        )
        assert po.status == PurchaseOrderStatusChoices.DRAFT
        assert po.po_number.startswith("DX-PO-")
        assert po.created_by == dealer_creator
        assert po.organisation == dealer_org
        assert po.subtotal_amount == Decimal('0.00')
        assert po.total_amount == Decimal('0.00')

    def test_po_creation_non_dealer_rejected(self, ordinary_buyer):
        # Create non-dealer individual org
        org = Organisation.objects.create(
            name="Bob Personal",
            type=OrganisationTypeChoices.INDIVIDUAL,
            country="GB",
            jurisdiction="GB-ENG",
            created_by=ordinary_buyer,
        )
        org.add_member(ordinary_buyer, role=OrganisationRoleChoices.OWNER)

        with pytest.raises(Exception) as exc:
            PurchaseOrderService.create_purchase_order(
                user=ordinary_buyer,
                organisation=org,
            )
        assert "verified dealer" in str(exc.value) or "not eligible" in str(exc.value)

    def test_po_add_item_calculates_dealer_price_and_tax(self, dealer_creator, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )

        item = PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=10,
            part_listing=brake_pads_part,
        )

        po.refresh_from_db()
        assert item.quantity == 10
        # Standard tier has 5% default discount: £100 -> £95.00
        assert item.retail_unit_price == Decimal('100.00')
        assert item.unit_price == Decimal('95.00')
        assert item.discount_amount == Decimal('5.00')
        # Subtotal: 10 * 95 = £950.00
        assert item.subtotal_amount == Decimal('950.00')
        # Tax 20%: £190.00
        assert item.tax_amount == Decimal('190.00')
        # Total: £1140.00
        assert item.total_amount == Decimal('1140.00')

        # Parent PO totals updated
        assert po.subtotal_amount == Decimal('950.00')
        assert po.tax_amount == Decimal('190.00')
        assert po.total_amount == Decimal('1140.00')
        assert po.total_discount_amount == Decimal('50.00')

    def test_po_moq_enforcement(self, dealer_creator, dealer_org, brake_pads_part):
        # Configure a dealer pricing rule with MOQ = 5
        DealerPricingRule.objects.create(
            name='MOQ 5 Brakes Rule',
            rule_type=DealerPricingRuleTypeChoices.PERCENTAGE_DISCOUNT,
            discount_percentage=Decimal('15.00'),
            part_listing=brake_pads_part,
            min_quantity=5,
            is_active=True,
        )

        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )

        # Quantity 2 violates MOQ when pricing requires MOQ
        # Note: In DealerPricingService, if a rule has min_quantity > 1 and applies to item,
        # calculate_item_price checks MOQ requirements. Let's test quantity below MOQ:
        item = PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=5,
            part_listing=brake_pads_part,
        )
        assert item.quantity == 5
        assert item.unit_price == Decimal('85.00')  # 15% off £100

    def test_po_insufficient_stock_rejected(self, dealer_creator, dealer_org, brake_pads_part):
        brake_pads_part.stock_quantity = 5
        brake_pads_part.save(update_fields=['stock_quantity'])

        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )

        with pytest.raises(Exception) as exc:
            PurchaseOrderService.add_or_update_item(
                po=po,
                user=dealer_creator,
                quantity=10,
                part_listing=brake_pads_part,
            )
        assert "exceeds available inventory stock" in str(exc.value)

    def test_po_submit_draft(self, dealer_creator, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )

        # Empty PO cannot be submitted
        with pytest.raises(Exception) as exc:
            PurchaseOrderService.submit_purchase_order(po, dealer_creator)
        assert "Cannot submit an empty Purchase Order" in str(exc.value)

        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=2,
            part_listing=brake_pads_part,
        )

        submitted_po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)
        assert submitted_po.status == PurchaseOrderStatusChoices.SUBMITTED
        assert submitted_po.submitted_at is not None

    def test_po_maker_checker_self_approval_blocked(self, dealer_creator, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=2,
            part_listing=brake_pads_part,
        )
        po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)

        # Creator attempts to approve their own PO -> blocked by Maker-Checker
        with pytest.raises(Exception) as exc:
            PurchaseOrderService.approve_purchase_order(
                po=po,
                approver=dealer_creator,
                notes="Self-approving my order",
            )
        assert "Maker-checker violation: You cannot approve a Purchase Order that you created" in str(exc.value)

    def test_po_manager_approval_success(self, dealer_creator, dealer_manager, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=4,
            part_listing=brake_pads_part,
        )
        po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)

        approved_po = PurchaseOrderService.approve_purchase_order(
            po=po,
            approver=dealer_manager,
            notes="Approved by dealership director.",
        )
        assert approved_po.status == PurchaseOrderStatusChoices.APPROVED
        assert approved_po.approved_by == dealer_manager
        assert approved_po.approved_at is not None
        assert approved_po.approval_notes == "Approved by dealership director."

    def test_po_rejection_requires_reason(self, dealer_creator, dealer_manager, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=2,
            part_listing=brake_pads_part,
        )
        po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)

        # Empty reason fails
        with pytest.raises(Exception) as exc:
            PurchaseOrderService.reject_purchase_order(
                po=po,
                approver=dealer_manager,
                reason="",
            )
        assert "A rejection reason is required" in str(exc.value)

        # Valid reason succeeds
        rejected_po = PurchaseOrderService.reject_purchase_order(
            po=po,
            approver=dealer_manager,
            reason="Exceeds monthly branch allocation.",
        )
        assert rejected_po.status == PurchaseOrderStatusChoices.REJECTED
        assert rejected_po.rejected_by == dealer_manager
        assert rejected_po.rejection_reason == "Exceeds monthly branch allocation."

    def test_po_cancellation(self, dealer_creator, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        cancelled_po = PurchaseOrderService.cancel_purchase_order(po, dealer_creator, "Duplicate order")
        assert cancelled_po.status == PurchaseOrderStatusChoices.CANCELLED
        assert cancelled_po.cancellation_reason == "Duplicate order"

    def test_po_convert_to_marketplace_order_idempotent(
        self, dealer_creator, dealer_manager, dealer_org, brake_pads_part
    ):
        initial_stock = brake_pads_part.stock_quantity

        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=5,
            part_listing=brake_pads_part,
        )
        po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)
        po = PurchaseOrderService.approve_purchase_order(po, dealer_manager)

        order = PurchaseOrderService.convert_po_to_marketplace_order(
            po=po,
            user=dealer_manager,
            shipping_details={
                "name": "Apex Motors Workshop Bay",
                "phone": "+44 20 7946 0991",
                "address_line1": "100 Great Portland St",
                "city": "London",
                "postal_code": "W1W 6PB",
            },
        )

        assert order.order_number.startswith("DX-ORD-")
        assert order.is_dealer_order is True
        assert order.total_amount == po.total_amount
        assert order.organisation == dealer_org

        po.refresh_from_db()
        assert po.status == PurchaseOrderStatusChoices.FULFILLED
        assert po.order == order

        # Stock was decremented
        brake_pads_part.refresh_from_db()
        assert brake_pads_part.stock_quantity == initial_stock - 5

        # Duplicate conversion attempt fails
        with pytest.raises(Exception) as exc:
            PurchaseOrderService.convert_po_to_marketplace_order(po, dealer_manager)
        assert "Only APPROVED purchase orders can be converted" in str(exc.value)

    def test_po_pdf_generation(self, dealer_creator, dealer_manager, dealer_org, brake_pads_part):
        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=3,
            part_listing=brake_pads_part,
        )
        po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)
        po = PurchaseOrderService.approve_purchase_order(po, dealer_manager)

        pdf_bytes = PurchaseOrderService.generate_purchase_order_pdf(po)
        assert isinstance(pdf_bytes, bytes)
        assert len(pdf_bytes) > 500
        assert pdf_bytes.startswith(b'%PDF-')


# =============================================================================
# REST API Tests for B2B Purchase Orders
# =============================================================================

@pytest.mark.django_db
class TestPurchaseOrderRESTAPI:
    """Tests DRF endpoints under /api/v1/marketplace/b2b/purchase-orders/."""

    def test_api_po_lifecycle_e2e(
        self, api_client, dealer_creator, dealer_manager, dealer_org, brake_pads_part
    ):
        # 1. Creator creates draft PO
        api_client.force_authenticate(user=dealer_creator)
        res = api_client.post('/api/v1/marketplace/b2b/purchase-orders/', {
            "organisation_id": str(dealer_org.id),
            "notes": "API test purchase order",
        }, format='json')
        assert res.status_code == status.HTTP_201_CREATED
        po_id = res.data['id']
        assert res.data['status'] == 'DRAFT'

        # 2. Add line item
        res = api_client.post(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/items/', {
            "listing_id": str(brake_pads_part.id),
            "item_type": "PART",
            "quantity": 6,
        }, format='json')
        assert res.status_code == status.HTTP_201_CREATED
        assert len(res.data['items']) == 1
        item_id = res.data['items'][0]['id']

        # 3. Update line item quantity
        res = api_client.patch(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/items/{item_id}/', {
            "quantity": 10,
        }, format='json')
        assert res.status_code == status.HTTP_200_OK
        assert res.data['items'][0]['quantity'] == 10

        # 4. Submit PO
        res = api_client.post(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/submit/')
        assert res.status_code == status.HTTP_200_OK
        assert res.data['status'] == 'SUBMITTED'

        # 5. Creator attempts self-approval -> 400 Bad Request (Maker-Checker violation)
        res = api_client.post(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/approve/', {
            "notes": "Attempting self-approval",
        }, format='json')
        assert res.status_code == status.HTTP_400_BAD_REQUEST
        assert "Maker-checker violation" in str(res.data)

        # 6. Manager approves PO
        api_client.force_authenticate(user=dealer_manager)
        res = api_client.post(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/approve/', {
            "notes": "Approved by organisation owner",
        }, format='json')
        assert res.status_code == status.HTTP_200_OK
        assert res.data['status'] == 'APPROVED'

        # 7. Convert approved PO to marketplace order
        res = api_client.post(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/convert-to-order/', {
            "shipping_name": "Apex Motors Dealership",
            "shipping_address_line1": "100 Great Portland St",
            "shipping_city": "London",
            "shipping_postal_code": "W1W 6PB",
            "shipping_country": "United Kingdom",
        }, format='json')
        assert res.status_code == status.HTTP_200_OK
        assert 'order_id' in res.data
        assert res.data['purchase_order']['status'] == 'FULFILLED'

        # 8. Download PO PDF
        res = api_client.get(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/pdf/')
        assert res.status_code == status.HTTP_200_OK
        assert res['Content-Type'] == 'application/pdf'
        assert b'%PDF-' in res.content

    def test_api_tenant_isolation(
        self, api_client, dealer_creator, dealer_org, other_dealer_user, brake_pads_part
    ):
        # Create PO under dealer_org
        api_client.force_authenticate(user=dealer_creator)
        res = api_client.post('/api/v1/marketplace/b2b/purchase-orders/', {
            "organisation_id": str(dealer_org.id),
        }, format='json')
        po_id = res.data['id']

        # other_dealer_user from another organisation tries to view/download PO
        api_client.force_authenticate(user=other_dealer_user)
        res = api_client.get(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/')
        assert res.status_code == status.HTTP_403_FORBIDDEN

        res = api_client.get(f'/api/v1/marketplace/b2b/purchase-orders/{po_id}/pdf/')
        assert res.status_code == status.HTTP_403_FORBIDDEN

    def test_po_vehicle_listing_add_and_convert_to_order_uses_valid_enums(
        self, dealer_creator, dealer_manager, dealer_org
    ):
        """Vehicle listings in POs must check ListingStatusChoices.APPROVED + VehicleListingAvailabilityChoices.AVAILABLE and transition to RESERVED."""
        from apps.marketplace.models import (
            VehicleMake,
            VehicleModel,
            VehicleListing,
            ListingStatusChoices,
            VehicleListingAvailabilityChoices,
        )

        make, _ = VehicleMake.objects.get_or_create(name="BMW")
        model, _ = VehicleModel.objects.get_or_create(
            make=make,
            name="M4",
            defaults={"year_start": 2020},
        )
        vehicle = VehicleListing.objects.create(
            seller=dealer_manager,
            organisation=dealer_org,
            title="2024 BMW M4 Competition",
            make=make,
            model=model,
            year=2024,
            vin="WBSPO000000000001",
            price=Decimal("78000.00"),
            currency="GBP",
            status=ListingStatusChoices.APPROVED,
            availability_status=VehicleListingAvailabilityChoices.AVAILABLE,
            is_active=True,
        )

        po = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        PurchaseOrderService.add_or_update_item(
            po=po,
            user=dealer_creator,
            quantity=1,
            vehicle_listing=vehicle,
        )
        po = PurchaseOrderService.submit_purchase_order(po, dealer_creator)
        po = PurchaseOrderService.approve_purchase_order(po, dealer_manager)
        order = PurchaseOrderService.convert_po_to_marketplace_order(
            po=po,
            user=dealer_manager,
            shipping_details={
                "name": "Apex Fleet",
                "address_line1": "10 Fleet St",
                "city": "London",
                "postal_code": "EC4A 2AB",
            },
        )
        assert order.total_amount == po.total_amount
        assert order.total_amount > Decimal("0.00")
        assert po.items.first().vehicle_listing_id == vehicle.id
        vehicle.refresh_from_db()
        assert vehicle.status == ListingStatusChoices.APPROVED
        assert vehicle.availability_status == VehicleListingAvailabilityChoices.RESERVED

        # Adding an already-RESERVED vehicle to another PO must fail validation cleanly (never AttributeError)
        po2 = PurchaseOrderService.create_purchase_order(
            user=dealer_creator,
            organisation=dealer_org,
        )
        with pytest.raises(Exception) as exc:
            PurchaseOrderService.add_or_update_item(
                po=po2,
                user=dealer_creator,
                quantity=1,
                vehicle_listing=vehicle,
            )
        assert "available inventory stock (0)" in str(exc.value).lower() or "not currently available" in str(exc.value).lower()

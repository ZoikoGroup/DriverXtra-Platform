import pytest
from decimal import Decimal
from rest_framework import status
from apps.catalogue.models import PartCategory, Part
from apps.marketplace.models import (
    SparePartListing,
    ListingStatusChoices,
    Order,
    OrderItem,
)
from apps.marketplace.tax import (
    calculate_gst_breakdown,
    validate_gst_classification,
    OFFICIAL_AUTOMOTIVE_HSN_REGISTRY,
)


@pytest.fixture
def brake_category(db):
    return PartCategory.objects.create(
        name="Braking Systems",
        slug="braking-systems",
    )


@pytest.fixture
def filter_category(db):
    return PartCategory.objects.create(
        name="Filters",
        slug="filters",
    )


@pytest.fixture
def catalogue_brake_disc(db, brake_category):
    return Part.objects.create(
        name="Brembo Front Brake Disc (348mm)",
        brand="Brembo",
        mpn="09.C398.13",
        category=brake_category,
    )


# =============================================================================
# 1. TAX ENGINE UNIT TESTS: CALCULATION, DECIMAL PRECISION & ROUNDING
# =============================================================================

class TestGSTTaxEngine:
    def test_calculate_gst_breakdown_precision(self):
        # Base: 1000.00 at 18%
        res = calculate_gst_breakdown(Decimal("1000.00"), Decimal("18.00"))
        assert res["price_before_gst"] == Decimal("1000.00")
        assert res["gst_rate"] == Decimal("18.00")
        assert res["gst_amount"] == Decimal("180.00")
        assert res["total_price"] == Decimal("1180.00")
        assert res["tax_type"] == "INTRA_STATE"
        assert res["cgst_rate"] == Decimal("9.00")
        assert res["cgst_amount"] == Decimal("90.00")
        assert res["sgst_rate"] == Decimal("9.00")
        assert res["sgst_amount"] == Decimal("90.00")
        assert res["cgst_amount"] + res["sgst_amount"] == res["gst_amount"]

    def test_calculate_gst_breakdown_odd_paise_rounding(self):
        # 999.95 at 18% = 179.991 -> rounds to 179.99
        res = calculate_gst_breakdown(Decimal("999.95"), Decimal("18.00"))
        assert res["gst_amount"] == Decimal("179.99")
        assert res["total_price"] == Decimal("1179.94")
        # Split: 179.99 / 2 = 89.995 -> cgst=90.00, sgst=89.99, sum=179.99
        assert res["cgst_amount"] == Decimal("90.00")
        assert res["sgst_amount"] == Decimal("89.99")
        assert res["cgst_amount"] + res["sgst_amount"] == Decimal("179.99")

    def test_place_of_supply_intra_vs_inter_state(self):
        # Intra-state: MH to MH
        intra = calculate_gst_breakdown(
            price=Decimal("500.00"),
            gst_rate=Decimal("28.00"),
            place_of_supply="MH",
            seller_state="MH",
        )
        assert intra["tax_type"] == "INTRA_STATE"
        assert intra["cgst_amount"] == Decimal("70.00")
        assert intra["sgst_amount"] == Decimal("70.00")
        assert intra["igst_amount"] == Decimal("0.00")

        # Inter-state: MH to KA
        inter = calculate_gst_breakdown(
            price=Decimal("500.00"),
            gst_rate=Decimal("28.00"),
            place_of_supply="KA",
            seller_state="MH",
        )
        assert inter["tax_type"] == "INTER_STATE"
        assert inter["cgst_amount"] == Decimal("0.00")
        assert inter["sgst_amount"] == Decimal("0.00")
        assert inter["igst_rate"] == Decimal("28.00")
        assert inter["igst_amount"] == Decimal("140.00")
        assert inter["total_price"] == Decimal("640.00")

    def test_validate_gst_classification_official_slabs(self):
        # HSN 8708 allows 28%, 18%, 12%
        is_val, err, ver = validate_gst_classification("8708", Decimal("28.00"))
        assert is_val is True
        assert err is None
        assert ver is True

        is_val, err, ver = validate_gst_classification("8708", Decimal("12.00"))
        assert is_val is True

        # HSN 8708 disallows arbitrary 15%
        is_val, err, ver = validate_gst_classification("8708", Decimal("15.00"))
        assert is_val is False
        assert "not legally applicable" in err

        # HSN 7007 (safety glass) strictly allows only 28%
        is_val, err, ver = validate_gst_classification("7007", Decimal("18.00"))
        assert is_val is False

        # Unrecognized HSN with standard slab flags verification
        is_val, err, ver = validate_gst_classification("9999", Decimal("18.00"))
        assert is_val is True
        assert ver is False  # Requires tax verification


# =============================================================================
# 2. TAX OPTIONS API ENDPOINT
# =============================================================================

class TestGSTOptionsAPI:
    def test_get_gst_options(self, api_client):
        response = api_client.get('/api/v1/marketplace/tax/gst-options/')
        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["status"] == "success"
        assert data["count"] >= 10
        assert "8708" in [opt["hsn_code"] for opt in data["hsn_options"]]
        assert "8421" in [opt["hsn_code"] for opt in data["hsn_options"]]
        assert data["standard_slabs"] == ["5.00", "12.00", "18.00", "28.00"]


# =============================================================================
# 3. SELLER INVENTORY CREATION & VALIDATION
# =============================================================================

class TestSellerSparePartGST:
    def test_seller_create_part_with_verified_gst(self, seller_auth_client, filter_category):
        payload = {
            "name": "Bosch Fuel Filter",
            "brand": "Bosch",
            "mpn": "F026402005",
            "category": str(filter_category.id),
            "price": "450.00",
            "currency": "INR",
            "stock_quantity": 10,
            "condition": "NEW",
            "hsn_code": "8421",
            "gst_rate": "18.00",
        }
        res = seller_auth_client.post('/api/v1/marketplace/parts/', payload, format='json')
        assert res.status_code == status.HTTP_201_CREATED
        data = res.json()
        assert data["hsn_code"] == "8421"
        assert data["gst_rate"] == "18.00"
        assert data["is_tax_verified"] is True
        assert data["price_before_gst"] == "450.00"
        # 450 * 0.18 = 81.00
        assert data["gst_amount"] == 81.0 or data["gst_amount"] == Decimal("81.00")
        assert data["total_price"] == 531.0 or data["total_price"] == Decimal("531.00")
        assert data["tax_breakdown"]["tax_type"] == "INTRA_STATE"
        assert Decimal(str(data["tax_breakdown"]["cgst_amount"])) == Decimal("40.50")
        assert Decimal(str(data["tax_breakdown"]["sgst_amount"])) == Decimal("40.50")

    def test_seller_create_part_rejects_arbitrary_rate(self, seller_auth_client, filter_category):
        payload = {
            "name": "Generic Fuel Filter",
            "brand": "Generic",
            "mpn": "GEN-FIL-01",
            "category": str(filter_category.id),
            "price": "300.00",
            "stock_quantity": 5,
            "condition": "NEW",
            "hsn_code": "8421",
            "gst_rate": "14.50",  # Arbitrary rate not in schedule
        }
        res = seller_auth_client.post('/api/v1/marketplace/parts/', payload, format='json')
        assert res.status_code == status.HTTP_400_BAD_REQUEST
        json_data = res.json()
        assert "gst_rate" in str(json_data)
        if "details" in json_data and isinstance(json_data["details"], dict):
            assert "gst_rate" in json_data["details"]

    def test_seller_create_part_defaults_hsn_and_gst_from_category(self, seller_auth_client, brake_category):
        # Creation without HSN/rate auto-assigns authoritative category default
        payload = {
            "name": "Brembo Brake Pads Set",
            "brand": "Brembo",
            "mpn": "P85075",
            "category": str(brake_category.id),
            "price": "1200.00",
            "currency": "INR",
            "stock_quantity": 8,
            "condition": "NEW",
        }
        res = seller_auth_client.post('/api/v1/marketplace/parts/', payload, format='json')
        assert res.status_code == status.HTTP_201_CREATED
        data = res.json()
        assert data["hsn_code"] == "8708"
        assert Decimal(str(data["gst_rate"])) == Decimal("28.00")
        assert Decimal(str(data["gst_amount"])) == Decimal("336.00")
        assert Decimal(str(data["total_price"])) == Decimal("1536.00")


# =============================================================================
# 4. BUYER PUBLIC BROWSE & PRICE TRANSPARENCY
# =============================================================================

class TestBuyerBrowseGSTTransparency:
    def test_public_browse_part_returns_gst_breakdown(self, api_client, seller_user, brake_category):
        listing = SparePartListing.objects.create(
            seller=seller_user,
            name="Ferodo Premier Brake Rotor",
            brand="Ferodo",
            mpn="DDF1223",
            category=brake_category,
            price=Decimal("2500.00"),
            currency="INR",
            hsn_code="8708",
            gst_rate=Decimal("28.00"),
            is_tax_verified=True,
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=5,
        )

        res = api_client.get(f'/api/v1/marketplace/browse/parts/{listing.id}/')
        assert res.status_code == status.HTTP_200_OK
        data = res.json()
        assert data["hsn_code"] == "8708"
        assert data["gst_rate"] == "28.00"
        assert data["price_before_gst"] == "2500.00"
        # 2500 * 0.28 = 700.00
        assert Decimal(str(data["gst_amount"])) == Decimal("700.00")
        assert Decimal(str(data["total_price"])) == Decimal("3200.00")
        assert "tax_breakdown" in data
        assert Decimal(str(data["tax_breakdown"]["cgst_amount"])) == Decimal("350.00")
        assert Decimal(str(data["tax_breakdown"]["sgst_amount"])) == Decimal("350.00")


# =============================================================================
# 5. CHECKOUT INTEGRITY & SERVER-SIDE RECALCULATION
# =============================================================================

class TestCheckoutAndOrderIntegrity:
    def test_checkout_recalculates_gst_server_side_and_creates_snapshot(
        self, buyer_auth_client, seller_user, brake_category, filter_category
    ):
        # Listing 1: Brake Rotor (28% GST)
        l1 = SparePartListing.objects.create(
            seller=seller_user,
            name="Rotinger Drilled Brake Rotor Pair",
            brand="Rotinger",
            mpn="RT-2041",
            category=brake_category,
            price=Decimal("4000.00"),
            currency="INR",
            hsn_code="8708",
            gst_rate=Decimal("28.00"),
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=4,
        )

        # Listing 2: Oil Filter (18% GST)
        l2 = SparePartListing.objects.create(
            seller=seller_user,
            name="Mann-Filter Oil Filter",
            brand="Mann",
            mpn="HU-7010-Z",
            category=filter_category,
            price=Decimal("500.00"),
            currency="INR",
            hsn_code="8421",
            gst_rate=Decimal("18.00"),
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=10,
        )

        # Buyer attempts to check out, attempting to pass tampered client amounts
        payload = {
            "items": [
                {"listing_id": str(l1.id), "quantity": 1},
                {"listing_id": str(l2.id), "quantity": 2},
            ],
            "place_of_supply": "KA",
            "currency": "INR",
            "shipping_name": "Test Buyer",
            "shipping_phone": "+91 9876543210",
            "shipping_address_line1": "123 Test Street",
            "shipping_city": "Bengaluru",
            "shipping_state": "KA",
            "shipping_postal_code": "560001",
            "shipping_country": "India",
            # Tampered fields that MUST BE IGNORED by backend:
            "gst_rate": "5.00",
            "total_amount": "100.00",
        }

        res = buyer_auth_client.post('/api/v1/marketplace/orders/checkout/', payload, format='json')
        assert res.status_code == status.HTTP_201_CREATED
        data = res.json()
        assert data["status"] == "success"
        order_data = data["order"]

        # Expected calculations strictly verified on server:
        # l1: 4000.00 * 1 = 4000.00 taxable, 28% GST = 1120.00, line total = 5120.00
        # l2: 500.00 * 2 = 1000.00 taxable, 18% GST = 180.00, line total = 1180.00
        # Subtotal taxable: 4000 + 1000 = 5000.00
        # Total tax: 1120 + 180 = 1300.00
        # Total amount: 5000 + 1300 = 6300.00
        assert Decimal(order_data["subtotal_taxable_amount"]) == Decimal("5000.00")
        assert Decimal(order_data["total_tax_amount"]) == Decimal("1300.00")
        assert Decimal(order_data["total_amount"]) == Decimal("6300.00")

        # Verify database Order and OrderItem records
        order = Order.objects.get(id=order_data["id"])
        assert order.items.count() == 2
        assert order.total_amount == Decimal("6300.00")

        # Verify stock was deducted under row lock
        l1.refresh_from_db()
        l2.refresh_from_db()
        assert l1.stock_quantity == 3
        assert l2.stock_quantity == 8

    def test_order_historical_tax_snapshot_preserved_on_listing_modification(
        self, buyer_auth_client, seller_auth_client, seller_user, brake_category
    ):
        listing = SparePartListing.objects.create(
            seller=seller_user,
            name="Tarox F2000 Brake Disc",
            brand="Tarox",
            mpn="TX-F2000",
            category=brake_category,
            price=Decimal("1000.00"),
            currency="INR",
            hsn_code="8708",
            gst_rate=Decimal("28.00"),
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=5,
        )

        # Place order
        res = buyer_auth_client.post('/api/v1/marketplace/orders/checkout/', {
            "items": [{"listing_id": str(listing.id), "quantity": 1}],
            "currency": "INR",
            "shipping_name": "Test Buyer",
            "shipping_phone": "+91 9876543210",
            "shipping_address_line1": "123 Test Street",
            "shipping_city": "Mumbai",
            "shipping_state": "MH",
            "shipping_postal_code": "400001",
            "shipping_country": "India",
        }, format='json')
        assert res.status_code == status.HTTP_201_CREATED
        order_id = res.json()["order"]["id"]

        order_item = OrderItem.objects.get(order_id=order_id)
        assert order_item.unit_price == Decimal("1000.00")
        assert order_item.gst_rate == Decimal("28.00")
        assert order_item.tax_amount == Decimal("280.00")
        assert order_item.total_amount == Decimal("1280.00")

        # Seller changes listing price and HSN later
        listing.price = Decimal("2000.00")
        listing.hsn_code = "8708"
        listing.gst_rate = Decimal("18.00")  # e.g. concessional update
        listing.save()

        # The historical order snapshot MUST REMAIN UNCHANGED
        order_item.refresh_from_db()
        assert order_item.unit_price == Decimal("1000.00")
        assert order_item.gst_rate == Decimal("28.00")
        assert order_item.tax_amount == Decimal("280.00")
        assert order_item.total_amount == Decimal("1280.00")

    def test_checkout_and_calculate_reject_vehicle_listing_not_in_parts_catalog(
        self, buyer_auth_client, seller_user
    ):
        """Verifies that OrderCheckoutView (/calculate/ and /checkout/) rejects vehicle listings,

        enforcing that motor vehicles are transacted through the VehicleEnquiry workflow.
        """
        from apps.catalogue.models import VehicleMake, VehicleModel
        from apps.marketplace.models import VehicleListing

        make = VehicleMake.objects.create(name="BMW", country_of_origin="Germany")
        model = VehicleModel.objects.create(make=make, name="M3", year_start=2021)
        vehicle = VehicleListing.objects.create(
            seller=seller_user,
            title="2022 BMW M3 Competition",
            make=make,
            model=model,
            year=2022,
            price=Decimal("64950.00"),
            status=ListingStatusChoices.APPROVED,
            is_active=True,
        )

        # 1. Test calculation preview
        calc_res = buyer_auth_client.post(
            "/api/v1/marketplace/orders/calculate/",
            {
                "items": [{"listing_id": str(vehicle.id), "quantity": 1}],
                "currency": "GBP",
            },
            format="json",
        )
        assert calc_res.status_code == status.HTTP_404_NOT_FOUND
        assert f"Spare part listing with ID {vehicle.id} not found or inactive." in calc_res.json()["error"]

        # 2. Test direct checkout
        checkout_res = buyer_auth_client.post(
            "/api/v1/marketplace/orders/checkout/",
            {
                "items": [{"listing_id": str(vehicle.id), "quantity": 1}],
                "currency": "GBP",
            },
            format="json",
        )
        assert checkout_res.status_code == status.HTTP_404_NOT_FOUND
        assert f"Spare part listing with ID {vehicle.id} not found or inactive." in checkout_res.json()["error"]

    def test_spare_part_gst_amount_total_price_properties_and_save_minor_units(
        self, seller_user, brake_category
    ):
        """Verifies SparePartListing.gst_amount/total_price return exact Decimals and save() sets minor units."""
        listing = SparePartListing.objects.create(
            seller=seller_user,
            name="Brembo Ceramic Pad",
            brand="Brembo",
            mpn="BRM-PAD-100",
            category=brake_category,
            price=Decimal("1000.00"),
            currency="INR",
            hsn_code="8708",
            gst_rate=Decimal("28.00"),
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=3,
        )
        assert isinstance(listing.gst_amount, Decimal)
        assert isinstance(listing.total_price, Decimal)
        assert listing.gst_amount == Decimal("280.00")
        assert listing.total_price == Decimal("1280.00")
        assert listing.price_minor == 100000
        assert listing.currency_minor_exponent == 2

        listing.price = Decimal("1500.50")
        listing.save(update_fields=["price"])
        listing.refresh_from_db()
        assert listing.price_minor == 150050
        assert listing.gst_amount == Decimal("420.14")
        assert listing.total_price == Decimal("1920.64")

    def test_indian_listing_preview_matches_checkout_for_registered_vs_unregistered_seller(
        self, api_client, buyer_user, brake_category
    ):
        """Listing tax_breakdown must agree with OrderCheckoutView for IN registered & unregistered sellers."""
        from apps.identity.models import User, RoleChoices
        from apps.onboarding.models import (
            BusinessTypeChoices,
            SellerApplication,
            SellerApplicationStatusChoices,
        )
        from apps.organisations.models import Organisation, OrganisationTypeChoices
        from apps.marketplace.models import Order

        buyer_client = api_client
        buyer_client.force_authenticate(user=buyer_user)

        # 1. Unregistered Indian seller (approved SellerApplication with blank tax_id -> BILL_OF_SUPPLY, 0 tax)
        unreg_seller = User.objects.create_user(
            email="in.unreg.p1@test.com",
            password="Password123!",
            first_name="Unreg",
            last_name="Seller",
        )
        unreg_seller.add_role(RoleChoices.SELLER)
        unreg_org = Organisation.objects.create(
            name="Unreg Auto IN",
            type=OrganisationTypeChoices.DEALER_GROUP,
            country="IN",
            jurisdiction="IN-KA",
            created_by=unreg_seller,
        )
        SellerApplication.objects.create(
            user=unreg_seller,
            organisation=unreg_org,
            business_name="Unreg Auto IN",
            business_type=BusinessTypeChoices.PARTS_MERCHANT,
            contact_email="in.unreg.p1@test.com",
            contact_phone="+919876543211",
            country="India",
            jurisdiction="IN-KA",
            tax_id="",
            status=SellerApplicationStatusChoices.APPROVED,
        )
        unreg_part = SparePartListing.objects.create(
            seller=unreg_seller,
            organisation=unreg_org,
            name="Unreg Brake Line",
            brand="Lucas",
            mpn="LUC-P1-UNREG",
            category=brake_category,
            price=Decimal("1000.00"),
            currency="INR",
            hsn_code="8708",
            gst_rate=Decimal("28.00"),
            is_tax_verified=True,
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=5,
        )
        browse_unreg = buyer_client.get(f"/api/v1/marketplace/browse/parts/{unreg_part.id}/")
        assert browse_unreg.status_code == status.HTTP_200_OK
        unreg_tb = browse_unreg.data["tax_breakdown"]
        assert unreg_tb["document_type"] == "BILL_OF_SUPPLY"
        assert Decimal(str(unreg_tb["gst_amount"])) == Decimal("0.00")
        assert Decimal(str(unreg_tb["total_price"])) == Decimal("1000.00")

        checkout_unreg = buyer_client.post(
            "/api/v1/marketplace/orders/checkout/",
            {
                "items": [{"listing_id": str(unreg_part.id), "quantity": 1}],
                "place_of_supply": "KA",
                "currency": "INR",
                "shipping_name": "Buyer",
                "shipping_phone": "+919876543210",
                "shipping_address_line1": "12 MG Road",
                "shipping_city": "Bengaluru",
                "shipping_state": "KA",
                "shipping_postal_code": "560001",
                "shipping_country": "India",
            },
            format="json",
        )
        assert checkout_unreg.status_code == status.HTTP_201_CREATED
        assert Decimal(checkout_unreg.json()["order"]["total_tax_amount"]) == Decimal(str(unreg_tb["gst_amount"]))
        assert Decimal(checkout_unreg.json()["order"]["total_amount"]) == Decimal(str(unreg_tb["total_price"]))

        # 2. Registered Indian seller / workshop authorized to collect GST (TAX_INVOICE)
        from apps.workshops.models import WorkshopProfile

        reg_seller = User.objects.create_user(
            email="in.reg.p1@test.com",
            password="Password123!",
            first_name="Reg",
            last_name="Seller",
        )
        reg_seller.add_role(RoleChoices.SELLER)
        reg_org = Organisation.objects.create(
            name="Reg Auto IN",
            type=OrganisationTypeChoices.WORKSHOP,
            country="IN",
            jurisdiction="IN-KA",
            created_by=reg_seller,
        )
        WorkshopProfile.objects.create(
            organisation=reg_org,
            business_name="Reg Auto IN",
            city="Bengaluru",
            country="IN",
            currency="INR",
            is_tax_registered=True,
            can_collect_tax=True,
            is_verified=True,
        )
        reg_part = SparePartListing.objects.create(
            seller=reg_seller,
            organisation=reg_org,
            name="Reg Brake Caliper",
            brand="Brembo",
            mpn="BRM-P1-REG",
            category=brake_category,
            price=Decimal("1000.00"),
            currency="INR",
            hsn_code="8708",
            gst_rate=Decimal("18.00"),
            is_tax_verified=True,
            status=ListingStatusChoices.APPROVED,
            is_active=True,
            stock_quantity=5,
        )
        browse_reg = buyer_client.get(f"/api/v1/marketplace/browse/parts/{reg_part.id}/")
        assert browse_reg.status_code == status.HTTP_200_OK
        reg_tb = browse_reg.data["tax_breakdown"]
        assert reg_tb["document_type"] == "TAX_INVOICE"
        assert Decimal(str(reg_tb["gst_amount"])) == Decimal("180.00")
        assert Decimal(str(reg_tb["total_price"])) == Decimal("1180.00")

        checkout_reg = buyer_client.post(
            "/api/v1/marketplace/orders/checkout/",
            {
                "items": [{"listing_id": str(reg_part.id), "quantity": 1}],
                "place_of_supply": "KA",
                "currency": "INR",
                "shipping_name": "Buyer",
                "shipping_phone": "+919876543210",
                "shipping_address_line1": "12 MG Road",
                "shipping_city": "Bengaluru",
                "shipping_state": "KA",
                "shipping_postal_code": "560001",
                "shipping_country": "India",
            },
            format="json",
        )
        assert checkout_reg.status_code == status.HTTP_201_CREATED
        assert Decimal(checkout_reg.json()["order"]["total_tax_amount"]) == Decimal(str(reg_tb["gst_amount"]))
        assert Decimal(checkout_reg.json()["order"]["total_amount"]) == Decimal(str(reg_tb["total_price"]))
        assert Order.objects.filter(id=checkout_reg.json()["order"]["id"]).exists()

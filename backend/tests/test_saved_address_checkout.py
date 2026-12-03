import uuid
from decimal import Decimal
import pytest
from rest_framework import status

from apps.catalogue.models import PartCategory
from apps.identity.models import DeliveryAddress
from apps.marketplace.models import ListingStatusChoices, Order, SparePartListing


CALCULATE_URL = "/api/v1/marketplace/orders/calculate/"
CHECKOUT_URL = "/api/v1/marketplace/orders/checkout/"
ADDRESSES_URL = "/api/v1/users/addresses/"


@pytest.fixture
def checkout_cat(db):
    return PartCategory.objects.create(name="Filters & Brakes", slug="filters-brakes-addr")


@pytest.fixture
def in_part(db, seller_user, checkout_cat):
    return SparePartListing.objects.create(
        seller=seller_user,
        name="Bosch Oil Filter",
        brand="Bosch",
        mpn="BS-OF-100",
        category=checkout_cat,
        price=Decimal("1000.00"),
        currency="INR",
        hsn_code="8421",
        gst_rate=Decimal("18.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=20,
    )


@pytest.fixture
def uk_part(db, seller_user, checkout_cat):
    return SparePartListing.objects.create(
        seller=seller_user,
        name="Bosch UK Air Filter",
        brand="Bosch",
        mpn="BS-AF-UK-200",
        category=checkout_cat,
        price=Decimal("80.00"),
        currency="GBP",
        hsn_code="8421",
        gst_rate=Decimal("0.00"),
        status=ListingStatusChoices.APPROVED,
        is_active=True,
        stock_quantity=20,
    )


@pytest.mark.django_db
class TestSavedAddressCheckoutIntegration:
    def test_saved_address_preview_and_checkout_india_and_snapshot_immutability(
        self, buyer_auth_client, buyer_user, in_part
    ):
        addr = buyer_auth_client.post(
            ADDRESSES_URL,
            {
                "label": "HOME",
                "recipient_name": "Rithika Rao",
                "phone_number": "+91 98765 43210",
                "address_line1": "Plot 12, Banjara Hills",
                "address_line2": "Near KBR Park",
                "city": "Hyderabad",
                "state": "TS",
                "postal_code": "500034",
                "country": "India",
            },
            format="json",
        ).json()

        # Preview calculation with shipping_address_id
        calc_res = buyer_auth_client.post(
            CALCULATE_URL,
            {
                "items": [{"listing_id": str(in_part.id), "quantity": 2}],
                "shipping_address_id": addr["id"],
            },
            format="json",
        )
        assert calc_res.status_code == status.HTTP_200_OK
        calc_data = calc_res.json()
        assert calc_data["currency"] == "INR"
        assert calc_data["country"] == "IN"
        assert "TS" in calc_data["place_of_supply"]

        # Final checkout using exact same shipping_address_id
        checkout_res = buyer_auth_client.post(
            CHECKOUT_URL,
            {
                "items": [{"listing_id": str(in_part.id), "quantity": 2}],
                "shipping_address_id": addr["id"],
                "payment_method": "COD",
                "expected_total_amount": calc_data["total_amount"],
            },
            format="json",
        )
        assert checkout_res.status_code == status.HTTP_201_CREATED
        order_data = checkout_res.json()["order"]
        assert order_data["shipping_name"] == "Rithika Rao"
        assert order_data["shipping_phone"] == "+91 98765 43210"
        assert order_data["shipping_address_line1"] == "Plot 12, Banjara Hills"
        assert order_data["shipping_address_line2"] == "Near KBR Park"
        assert order_data["shipping_city"] == "Hyderabad"
        assert order_data["shipping_state"] == "TS"
        assert order_data["shipping_postal_code"] == "500034"
        assert order_data["shipping_country"] == "India"
        assert order_data["total_amount"] == calc_data["total_amount"]
        assert checkout_res.json().get("saved_address_id") is None

        # Edit saved address -> historical order snapshot MUST remain unchanged
        patch_res = buyer_auth_client.patch(
            f"{ADDRESSES_URL}{addr['id']}/",
            {"address_line1": "999 New Corporate Tower", "city": "Mumbai", "state": "MH", "postal_code": "400001"},
            format="json",
        )
        assert patch_res.status_code == status.HTTP_200_OK

        order_obj = Order.objects.get(id=order_data["id"])
        assert order_obj.shipping_address_line1 == "Plot 12, Banjara Hills"
        assert order_obj.shipping_city == "Hyderabad"
        assert order_obj.shipping_state == "TS"
        assert order_obj.shipping_postal_code == "500034"

        # Delete saved address -> historical order snapshot MUST remain intact
        del_res = buyer_auth_client.delete(f"{ADDRESSES_URL}{addr['id']}/")
        assert del_res.status_code == status.HTTP_204_NO_CONTENT
        order_obj.refresh_from_db()
        assert order_obj.shipping_address_line1 == "Plot 12, Banjara Hills"
        assert order_obj.shipping_city == "Hyderabad"

    def test_saved_address_checkout_uk_stripe(self, buyer_auth_client, uk_part):
        uk_addr = buyer_auth_client.post(
            ADDRESSES_URL,
            {
                "label": "OFFICE",
                "recipient_name": "John UK",
                "phone_number": "+44 7911 123456",
                "address_line1": "221B Baker Street",
                "city": "London",
                "state": "London",
                "postal_code": "NW1 6XE",
                "country": "United Kingdom",
            },
            format="json",
        ).json()

        res = buyer_auth_client.post(
            CHECKOUT_URL,
            {
                "items": [{"listing_id": str(uk_part.id), "quantity": 1}],
                "shipping_address_id": uk_addr["id"],
                "payment_method": "ONLINE",
            },
            format="json",
        )
        assert res.status_code == status.HTTP_201_CREATED
        body = res.json()
        assert body["order"]["currency"] == "GBP"
        assert body["order"]["shipping_country"] == "United Kingdom"
        assert body["order"]["shipping_address_line1"] == "221B Baker Street"
        assert body["payment_session"]["provider"] == "STRIPE"

    def test_reject_other_users_or_missing_address_id(
        self, buyer_auth_client, seller_auth_client, in_part
    ):
        seller_addr = seller_auth_client.post(
            ADDRESSES_URL,
            {
                "label": "HOME",
                "recipient_name": "Seller Personal",
                "phone_number": "+91 98111 22233",
                "address_line1": "1 Seller Lane",
                "city": "Pune",
                "state": "MH",
                "postal_code": "411001",
                "country": "India",
            },
            format="json",
        ).json()

        initial_stock = in_part.stock_quantity

        # Buyer cannot preview or checkout with seller's saved address ID
        calc_res = buyer_auth_client.post(
            CALCULATE_URL,
            {
                "items": [{"listing_id": str(in_part.id), "quantity": 1}],
                "shipping_address_id": seller_addr["id"],
            },
            format="json",
        )
        assert calc_res.status_code == status.HTTP_404_NOT_FOUND

        checkout_res = buyer_auth_client.post(
            CHECKOUT_URL,
            {
                "items": [{"listing_id": str(in_part.id), "quantity": 1}],
                "shipping_address_id": seller_addr["id"],
                "payment_method": "COD",
            },
            format="json",
        )
        assert checkout_res.status_code == status.HTTP_404_NOT_FOUND

        # Non-existent UUID is also rejected with 404
        missing_res = buyer_auth_client.post(
            CHECKOUT_URL,
            {
                "items": [{"listing_id": str(in_part.id), "quantity": 1}],
                "shipping_address_id": str(uuid.uuid4()),
                "payment_method": "COD",
            },
            format="json",
        )
        assert missing_res.status_code == status.HTTP_404_NOT_FOUND

        in_part.refresh_from_db()
        assert in_part.stock_quantity == initial_stock
        assert Order.objects.count() == 0

    def test_unsupported_checkout_country_rejected_for_saved_address(
        self, buyer_auth_client, uk_part
    ):
        de_addr = buyer_auth_client.post(
            ADDRESSES_URL,
            {
                "label": "OTHER",
                "custom_label": "Berlin Office",
                "recipient_name": "Hans Mueller",
                "phone_number": "+49 30 1234567",
                "address_line1": "Friedrichstrasse 100",
                "city": "Berlin",
                "state": "Berlin",
                "postal_code": "10117",
                "country": "DE",
            },
            format="json",
        )
        assert de_addr.status_code == status.HTTP_201_CREATED
        de_id = de_addr.json()["id"]
        assert de_addr.json()["is_checkout_eligible"] is False

        calc_res = buyer_auth_client.post(
            CALCULATE_URL,
            {
                "items": [{"listing_id": str(uk_part.id), "quantity": 1}],
                "shipping_address_id": de_id,
            },
            format="json",
        )
        assert calc_res.status_code == status.HTTP_400_BAD_REQUEST
        assert calc_res.json()["code"] == "UNSUPPORTED_CHECKOUT_COUNTRY"

        checkout_res = buyer_auth_client.post(
            CHECKOUT_URL,
            {
                "items": [{"listing_id": str(uk_part.id), "quantity": 1}],
                "shipping_address_id": de_id,
                "payment_method": "ONLINE",
            },
            format="json",
        )
        assert checkout_res.status_code == status.HTTP_400_BAD_REQUEST
        assert checkout_res.json()["code"] == "UNSUPPORTED_CHECKOUT_COUNTRY"
        assert Order.objects.count() == 0

    def test_manual_checkout_does_not_save_address_by_default_or_on_preview_or_failure(
        self, buyer_auth_client, buyer_user, in_part
    ):
        manual_payload = {
            "items": [{"listing_id": str(in_part.id), "quantity": 1}],
            "shipping_name": "One Time Buyer",
            "shipping_phone": "+91 90000 11111",
            "shipping_address_line1": "Flat 7, Indiranagar",
            "shipping_city": "Bengaluru",
            "shipping_state": "KA",
            "shipping_postal_code": "560038",
            "shipping_country": "India",
            "currency": "INR",
            "payment_method": "COD",
        }

        # 1. Preview with save_address=True MUST NOT persist an address
        preview_res = buyer_auth_client.post(
            CALCULATE_URL,
            {**manual_payload, "save_address": True},
            format="json",
        )
        assert preview_res.status_code == status.HTTP_200_OK
        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 0

        # 2. Failed checkout (price mismatch 409) with save_address=True MUST NOT save address
        failed_price_res = buyer_auth_client.post(
            CHECKOUT_URL,
            {**manual_payload, "save_address": True, "expected_total_amount": "1.00"},
            format="json",
        )
        assert failed_price_res.status_code == status.HTTP_409_CONFLICT
        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 0

        # 3. Failed checkout (insufficient stock 400) with save_address=True MUST NOT save address
        failed_stock_res = buyer_auth_client.post(
            CHECKOUT_URL,
            {**manual_payload, "items": [{"listing_id": str(in_part.id), "quantity": 999}], "save_address": True},
            format="json",
        )
        assert failed_stock_res.status_code == status.HTTP_400_BAD_REQUEST
        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 0

        # 4. Successful manual checkout WITHOUT save_address (defaults to False) MUST NOT save address
        default_checkout_res = buyer_auth_client.post(CHECKOUT_URL, manual_payload, format="json")
        assert default_checkout_res.status_code == status.HTTP_201_CREATED
        assert default_checkout_res.json()["order"]["shipping_city"] == "Bengaluru"
        assert default_checkout_res.json().get("saved_address_id") is None
        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 0

    def test_manual_checkout_save_address_true_saves_once_without_duplicates(
        self, buyer_auth_client, buyer_user, in_part
    ):
        payload = {
            "items": [{"listing_id": str(in_part.id), "quantity": 1}],
            "shipping_name": "Rithika Verma",
            "shipping_phone": "+91 98765 00001",
            "shipping_address_line1": "Sector 62, Noida Hub",
            "shipping_city": "Noida",
            "shipping_state": "UP",
            "shipping_postal_code": "201301",
            "shipping_country": "India",
            "currency": "INR",
            "payment_method": "COD",
            "save_address": True,
            "address_label": "OFFICE",
        }

        res1 = buyer_auth_client.post(CHECKOUT_URL, payload, format="json")
        assert res1.status_code == status.HTTP_201_CREATED
        saved_id_1 = res1.json().get("saved_address_id")
        assert saved_id_1 is not None
        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 1
        saved = DeliveryAddress.objects.get(id=saved_id_1)
        assert saved.label == "OFFICE"
        assert saved.is_default is True
        assert saved.city == "Noida"

        # Second order with formatting variations + save_address=True must NOT duplicate saved address
        res2 = buyer_auth_client.post(
            CHECKOUT_URL,
            {
                **payload,
                "shipping_name": "  rithika  verma ",
                "shipping_phone": "+91-9876500001",
                "shipping_address_line1": "sector 62,  noida hub",
                "shipping_city": "NOIDA",
            },
            format="json",
        )
        assert res2.status_code == status.HTTP_201_CREATED
        assert res2.json().get("saved_address_id") == saved_id_1
        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 1

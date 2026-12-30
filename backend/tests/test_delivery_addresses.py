import uuid
import pytest
from rest_framework import status

from apps.identity.models import AddressLabelChoices, DeliveryAddress
from apps.marketplace.payments.currency_registry import COUNTRY_CURRENCY_REGISTRY


ADDRESSES_URL = "/api/v1/users/addresses/"


def _detail_url(address_id):
    return f"/api/v1/users/addresses/{address_id}/"


def _set_default_url(address_id):
    return f"/api/v1/users/addresses/{address_id}/set-default/"


def _sample_payload(**overrides):
    data = {
        "label": "HOME",
        "recipient_name": "John Buyer",
        "phone_number": "+91 98765 43210",
        "address_line1": "Plot 42, Jubilee Hills",
        "address_line2": "Road No 10",
        "city": "Hyderabad",
        "state": "TS",
        "postal_code": "500033",
        "country": "India",
    }
    data.update(overrides)
    return data


@pytest.mark.django_db
class TestDeliveryAddressCRUDAndIsolation:
    def test_16_unauthenticated_requests_rejected(self, api_client):
        fake_id = uuid.uuid4()
        assert api_client.get(ADDRESSES_URL).status_code == status.HTTP_401_UNAUTHORIZED
        assert api_client.post(ADDRESSES_URL, _sample_payload(), format="json").status_code == status.HTTP_401_UNAUTHORIZED
        assert api_client.get(_detail_url(fake_id)).status_code == status.HTTP_401_UNAUTHORIZED
        assert api_client.patch(_detail_url(fake_id), {"city": "Pune"}, format="json").status_code == status.HTTP_401_UNAUTHORIZED
        assert api_client.delete(_detail_url(fake_id)).status_code == status.HTTP_401_UNAUTHORIZED
        assert api_client.post(_set_default_url(fake_id), {}, format="json").status_code == status.HTTP_401_UNAUTHORIZED

    def test_1_create_address(self, buyer_auth_client, buyer_user):
        payload = _sample_payload(label="OTHER", custom_label="Parents House")
        res = buyer_auth_client.post(ADDRESSES_URL, payload, format="json")
        assert res.status_code == status.HTTP_201_CREATED
        body = res.json()
        assert body["label"] == "OTHER"
        assert body["custom_label"] == "Parents House"
        assert body["recipient_name"] == "John Buyer"
        assert body["country"] == "India"
        assert body["country_code"] == "IN"
        assert body["is_checkout_eligible"] is True
        assert body["is_default"] is True
        assert DeliveryAddress.objects.filter(id=body["id"], user=buyer_user).exists()

    def test_2_list_only_authenticated_users_addresses(self, buyer_auth_client, seller_auth_client):
        r1 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json")
        assert r1.status_code == status.HTTP_201_CREATED

        r2 = seller_auth_client.post(
            ADDRESSES_URL,
            _sample_payload(recipient_name="Sarah Seller", address_line1="10 Downing St", city="London", state="London", postal_code="SW1A 2AA", country="GB"),
            format="json",
        )
        assert r2.status_code == status.HTTP_201_CREATED

        buyer_list = buyer_auth_client.get(ADDRESSES_URL)
        assert buyer_list.status_code == status.HTTP_200_OK
        buyer_items = buyer_list.json()
        assert isinstance(buyer_items, list)
        assert len(buyer_items) == 1
        assert buyer_items[0]["id"] == r1.json()["id"]

        seller_list = seller_auth_client.get(ADDRESSES_URL)
        assert seller_list.status_code == status.HTTP_200_OK
        seller_items = seller_list.json()
        assert len(seller_items) == 1
        assert seller_items[0]["id"] == r2.json()["id"]

    def test_3_retrieve_owned_address(self, buyer_auth_client):
        created = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json").json()
        res = buyer_auth_client.get(_detail_url(created["id"]))
        assert res.status_code == status.HTTP_200_OK
        assert res.json()["id"] == created["id"]
        assert res.json()["city"] == "Hyderabad"

    def test_4_update_owned_address(self, buyer_auth_client):
        created = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json").json()
        res = buyer_auth_client.patch(
            _detail_url(created["id"]),
            {
                "label": "OFFICE",
                "custom_label": "Should clear",
                "city": "Secunderabad",
                "postal_code": "500003",
            },
            format="json",
        )
        assert res.status_code == status.HTTP_200_OK
        body = res.json()
        assert body["label"] == "OFFICE"
        assert body["custom_label"] == ""
        assert body["city"] == "Secunderabad"
        assert body["postal_code"] == "500003"

    def test_5_delete_owned_address(self, buyer_auth_client, buyer_user):
        created = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json").json()
        res = buyer_auth_client.delete(_detail_url(created["id"]))
        assert res.status_code == status.HTTP_204_NO_CONTENT
        assert not DeliveryAddress.objects.filter(id=created["id"], user=buyer_user).exists()

    def test_6_reject_access_to_another_users_address(self, buyer_auth_client, seller_auth_client, seller_user):
        buyer_addr = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json").json()
        addr_id = buyer_addr["id"]

        assert seller_auth_client.get(_detail_url(addr_id)).status_code == status.HTTP_404_NOT_FOUND
        assert seller_auth_client.patch(_detail_url(addr_id), {"city": "Hacked"}, format="json").status_code == status.HTTP_404_NOT_FOUND
        assert seller_auth_client.delete(_detail_url(addr_id)).status_code == status.HTTP_404_NOT_FOUND
        assert seller_auth_client.post(_set_default_url(addr_id), {}, format="json").status_code == status.HTTP_404_NOT_FOUND

        # Spoofed user field in create payload must never assign ownership to another user
        spoof_res = seller_auth_client.post(
            ADDRESSES_URL,
            _sample_payload(recipient_name="Seller Own", user=str(buyer_addr["id"])),
            format="json",
        )
        assert spoof_res.status_code == status.HTTP_201_CREATED
        assert DeliveryAddress.objects.get(id=spoof_res.json()["id"]).user_id == seller_user.id


@pytest.mark.django_db
class TestDefaultAddressManagement:
    def test_7_first_address_becomes_default_automatically(self, buyer_auth_client):
        res = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(is_default=False), format="json")
        assert res.status_code == status.HTTP_201_CREATED
        assert res.json()["is_default"] is True

    def test_8_changing_default_clears_previous_default(self, buyer_auth_client, buyer_user):
        a1 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(address_line1="Address 1"), format="json").json()
        a2 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(address_line1="Address 2", is_default=False), format="json").json()
        assert a1["is_default"] is True
        assert a2["is_default"] is False

        set_res = buyer_auth_client.post(_set_default_url(a2["id"]), {}, format="json")
        assert set_res.status_code == status.HTTP_200_OK
        assert set_res.json()["is_default"] is True

        assert DeliveryAddress.objects.get(id=a1["id"]).is_default is False
        assert DeliveryAddress.objects.get(id=a2["id"]).is_default is True
        assert DeliveryAddress.objects.filter(user=buyer_user, is_default=True).count() == 1

        # Creating a third with is_default=True also clears a2
        a3 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(address_line1="Address 3", is_default=True), format="json").json()
        assert a3["is_default"] is True
        assert DeliveryAddress.objects.get(id=a2["id"]).is_default is False
        assert DeliveryAddress.objects.filter(user=buyer_user, is_default=True).count() == 1

    def test_9_deleting_default_promotes_another_address(self, buyer_auth_client, buyer_user):
        a1 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(address_line1="First Home"), format="json").json()
        a2 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(address_line1="Second Office"), format="json").json()
        assert DeliveryAddress.objects.get(id=a1["id"]).is_default is True

        del_res = buyer_auth_client.delete(_detail_url(a1["id"]))
        assert del_res.status_code == status.HTTP_204_NO_CONTENT

        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 1
        assert DeliveryAddress.objects.get(id=a2["id"]).is_default is True

    def test_10_multiple_default_updates_remain_consistent(self, buyer_auth_client, buyer_user):
        ids = []
        for idx in range(4):
            item = buyer_auth_client.post(
                ADDRESSES_URL,
                _sample_payload(address_line1=f"Street {idx}", is_default=(idx == 2)),
                format="json",
            ).json()
            ids.append(item["id"])

        for target_id in [ids[0], ids[3], ids[1], ids[2], ids[0]]:
            res = buyer_auth_client.post(_set_default_url(target_id), {}, format="json")
            assert res.status_code == status.HTTP_200_OK
            defaults = list(DeliveryAddress.objects.filter(user=buyer_user, is_default=True).values_list("id", flat=True))
            assert len(defaults) == 1
            assert str(defaults[0]) == target_id

        # PATCH is_default=True also preserves single-default invariant
        patch_res = buyer_auth_client.patch(_detail_url(ids[3]), {"is_default": True}, format="json")
        assert patch_res.status_code == status.HTTP_200_OK
        defaults = list(DeliveryAddress.objects.filter(user=buyer_user, is_default=True).values_list("id", flat=True))
        assert [str(x) for x in defaults] == [ids[3]]


@pytest.mark.django_db
class TestCountryValidationDuplicatesAndLimits:
    def test_11_country_normalization_for_all_13_countries(self, buyer_auth_client):
        assert len(COUNTRY_CURRENCY_REGISTRY) >= 13
        for code in ("IN", "GB", "US", "DE", "FR", "ES", "IT", "NL", "IE", "CA", "AU", "AE", "SG"):
            assert code in COUNTRY_CURRENCY_REGISTRY
        alias_samples = [
            ("IN", "India", "IN", True),
            ("uk", "United Kingdom", "GB", True),
            ("USA", "United States", "US", False),
            ("Deutschland", "Germany", "DE", False),
            ("FR", "France", "FR", False),
            ("Espana", "Spain", "ES", False),
            ("ITALIA", "Italy", "IT", False),
            ("Holland", "Netherlands", "NL", False),
            ("ie", "Ireland", "IE", False),
            ("Canada", "Canada", "CA", False),
            ("aus", "Australia", "AU", False),
            ("UAE", "United Arab Emirates", "AE", False),
            ("sgp", "Singapore", "SG", False),
        ]
        for idx, (input_country, expected_name, expected_code, expected_eligible) in enumerate(alias_samples):
            res = buyer_auth_client.post(
                ADDRESSES_URL,
                _sample_payload(
                    address_line1=f"Intl Block {idx}",
                    country=input_country,
                    state="TestRegion",
                    postal_code=f"1000{idx}",
                ),
                format="json",
            )
            assert res.status_code == status.HTTP_201_CREATED, f"Failed for {input_country}: {res.json()}"
            body = res.json()
            assert body["country"] == expected_name
            assert body["country_code"] == expected_code
            assert body["is_checkout_eligible"] is expected_eligible

    def test_12_reject_unsupported_country_codes(self, buyer_auth_client):
        for bad in ("ZZ", "XX", "Atlantis", ""):
            res = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(country=bad), format="json")
            assert res.status_code == status.HTTP_400_BAD_REQUEST

    def test_13_reject_invalid_phone_numbers_and_required_fields(self, buyer_auth_client):
        for bad_phone in ("12345", "abcdefg", "+91-abc-1234", ""):
            res = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(phone_number=bad_phone), format="json")
            assert res.status_code == status.HTTP_400_BAD_REQUEST

        for req_field in ("recipient_name", "address_line1", "city", "state", "postal_code"):
            res = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(**{req_field: "   "}), format="json")
            assert res.status_code == status.HTTP_400_BAD_REQUEST

    def test_14_duplicate_address_handling(self, buyer_auth_client, seller_auth_client):
        res1 = buyer_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json")
        assert res1.status_code == status.HTTP_201_CREATED

        # Exact duplicate with whitespace/case/phone-formatting variations for same user is rejected
        dup_payload = _sample_payload(
            recipient_name="  john   BUYER ",
            phone_number="+91-9876543210",
            address_line1="plot 42,   JUBILEE hills",
            address_line2="road no 10 ",
            city="hyderabad",
            state="ts",
            postal_code=" 500033 ",
            country="IN",
            label="OFFICE",
        )
        dup_res = buyer_auth_client.post(ADDRESSES_URL, dup_payload, format="json")
        assert dup_res.status_code == status.HTTP_400_BAD_REQUEST
        assert "already saved" in str(dup_res.json()).lower()

        # Legitimate shared physical address for a different recipient is allowed
        shared_recipient_res = buyer_auth_client.post(
            ADDRESSES_URL,
            _sample_payload(recipient_name="Rithika Sharma", phone_number="+91 91234 56789"),
            format="json",
        )
        assert shared_recipient_res.status_code == status.HTTP_201_CREATED

        # Same physical address for a completely different user is allowed
        other_user_res = seller_auth_client.post(ADDRESSES_URL, _sample_payload(), format="json")
        assert other_user_res.status_code == status.HTTP_201_CREATED

        # Updating existing address's own label without hitting self-duplicate works
        self_patch = buyer_auth_client.patch(
            _detail_url(res1.json()["id"]),
            {"label": "OFFICE"},
            format="json",
        )
        assert self_patch.status_code == status.HTTP_200_OK

    def test_15_maximum_address_limit(self, buyer_auth_client, buyer_user):
        for idx in range(25):
            res = buyer_auth_client.post(
                ADDRESSES_URL,
                _sample_payload(address_line1=f"Building {idx}"),
                format="json",
            )
            assert res.status_code == status.HTTP_201_CREATED

        assert DeliveryAddress.objects.filter(user=buyer_user).count() == 25

        over_limit = buyer_auth_client.post(
            ADDRESSES_URL,
            _sample_payload(address_line1="Building 26"),
            format="json",
        )
        assert over_limit.status_code == status.HTTP_400_BAD_REQUEST
        assert "25" in str(over_limit.json())

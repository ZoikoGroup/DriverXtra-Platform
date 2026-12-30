"""End-to-end verification tests for Amazon-Style International Buyer Presentment & Checkout."""

import uuid
from decimal import Decimal

import pytest
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import Part, PartCategory, VehicleMake, VehicleModel
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.marketplace.models import (
    BuyerFavouritePart,
    BuyerFavouriteVehicle,
    ListingStatusChoices,
    SparePartListing,
    VehicleListing,
)
from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import WorkshopProfile, WorkshopService


def _make_user(prefix: str, *roles: str) -> User:
    user = User.objects.create_user(
        email=f'{prefix}_{uuid.uuid4().hex[:6]}@driverxtra.test',
        password='StrongTestPassword123!',
        first_name='Test',
        last_name='User',
        phone_number='+919876543210',
        is_email_verified=True,
        is_active=True,
        status=AccountStatusChoices.ACTIVE,
    )
    for role in roles:
        user.add_role(role)
    return user


@pytest.fixture
def international_marketplace(db):
    cat = PartCategory.objects.create(name='Brakes Intl', slug=f'brakes-intl-{uuid.uuid4().hex[:6]}')
    make = VehicleMake.objects.create(name=f'Audi-{uuid.uuid4().hex[:4]}')
    model = VehicleModel.objects.create(make=make, name='A4', year_start=2020)

    seller_uk = _make_user('seller_uk', RoleChoices.SELLER)
    org_uk = Organisation.objects.create(
        name='London Spares & Cars Ltd',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=seller_uk,
    )
    org_uk.add_member(seller_uk, role=OrganisationRoleChoices.OWNER)
    SellerApplication.objects.create(
        user=seller_uk,
        organisation=org_uk,
        business_name='London Spares & Cars Ltd',
        company_registration_number='UKREG9988',
        jurisdiction='GB-ENG',
        city='London',
        status=SellerApplicationStatusChoices.APPROVED,
    )

    seller_in = _make_user('seller_in', RoleChoices.SELLER)
    org_in = Organisation.objects.create(
        name='Delhi Auto Motors',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='IN',
        jurisdiction='IN-DL',
        created_by=seller_in,
    )
    org_in.add_member(seller_in, role=OrganisationRoleChoices.OWNER)
    SellerApplication.objects.create(
        user=seller_in,
        organisation=org_in,
        business_name='Delhi Auto Motors',
        company_registration_number='INREG7766',
        jurisdiction='IN-DL',
        city='New Delhi',
        status=SellerApplicationStatusChoices.APPROVED,
    )

    canonical_part = Part.objects.create(
        name='Ceramic Front Brake Pad',
        brand='ATE',
        mpn=f'ATE-CER-{uuid.uuid4().hex[:6]}',
        category=cat,
    )

    uk_vehicle = VehicleListing.objects.create(
        seller=seller_uk,
        organisation=org_uk,
        title='2022 Audi A4 S-Line London',
        make=make,
        model=model,
        year=2022,
        vin='WAUZZZF41NA123456',
        registration_number='YK22ABC',
        price=Decimal('30000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    in_vehicle = VehicleListing.objects.create(
        seller=seller_in,
        organisation=org_in,
        title='2022 Audi A4 Premium India',
        make=make,
        model=model,
        year=2022,
        vin='MAUZZZF41NA654321',
        registration_number='DL01AB1234',
        price=Decimal('3500000.00'),
        currency='INR',
        status=ListingStatusChoices.APPROVED,
    )

    uk_part = SparePartListing.objects.create(
        seller=seller_uk,
        organisation=org_uk,
        category=cat,
        catalogue_part=canonical_part,
        name='UK Ceramic Front Brake Pad',
        brand='ATE',
        mpn=f'ATE-UK-{uuid.uuid4().hex[:5]}',
        price=Decimal('100.00'),
        currency='GBP',
        stock_quantity=8,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    in_part = SparePartListing.objects.create(
        seller=seller_in,
        organisation=org_in,
        category=cat,
        catalogue_part=canonical_part,
        name='India Ceramic Front Brake Pad',
        brand='ATE',
        mpn=f'ATE-IN-{uuid.uuid4().hex[:5]}',
        price=Decimal('2000.00'),
        currency='INR',
        hsn_code='8708',
        gst_rate=Decimal('18.00'),
        stock_quantity=8,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    ws_uk_owner = _make_user('ws_uk', RoleChoices.WORKSHOP)
    ws_uk_org = Organisation.objects.create(
        name='Mayfair Motors Workshop',
        type=OrganisationTypeChoices.WORKSHOP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=ws_uk_owner,
    )
    ws_uk = WorkshopProfile.objects.create(
        organisation=ws_uk_org,
        business_name='Mayfair Motors Workshop',
        city='London',
        country='GB',
        currency='GBP',
        bay_capacity=3,
        is_verified=True,
        is_accepting_bookings=True,
    )
    ws_uk_srv = WorkshopService.objects.create(
        workshop=ws_uk,
        name='Brake Caliper Overhaul',
        base_price=Decimal('150.00'),
        currency='GBP',
        is_active=True,
    )

    ws_in_owner = _make_user('ws_in', RoleChoices.WORKSHOP)
    ws_in_org = Organisation.objects.create(
        name='Pune Precision Garage',
        type=OrganisationTypeChoices.WORKSHOP,
        country='IN',
        jurisdiction='IN-MH',
        created_by=ws_in_owner,
    )
    ws_in = WorkshopProfile.objects.create(
        organisation=ws_in_org,
        business_name='Pune Precision Garage',
        city='Pune',
        country='IN',
        currency='INR',
        bay_capacity=4,
        is_verified=True,
        is_accepting_bookings=True,
    )
    ws_in_srv = WorkshopService.objects.create(
        workshop=ws_in,
        name='Full Suspension Alignment',
        base_price=Decimal('3000.00'),
        currency='INR',
        is_active=True,
    )

    buyer = _make_user('intl_buyer', RoleChoices.BUYER)
    return {
        'canonical_part': canonical_part,
        'uk_vehicle': uk_vehicle,
        'in_vehicle': in_vehicle,
        'uk_part': uk_part,
        'in_part': in_part,
        'ws_uk': ws_uk,
        'ws_uk_srv': ws_uk_srv,
        'ws_in': ws_in,
        'ws_in_srv': ws_in_srv,
        'buyer': buyer,
    }


@pytest.mark.django_db
def test_indian_buyer_sees_uk_listings_in_inr_while_preserving_seller_gbp(international_marketplace):
    client = APIClient()
    env = international_marketplace
    client.force_authenticate(user=env['buyer'])

    # 1. /regions/ exposes FX rates consistent with settings
    reg_res = client.get('/api/v1/regions/')
    assert reg_res.status_code == status.HTTP_200_OK
    assert 'exchange_rates' in reg_res.data
    assert 'GBP' in reg_res.data['exchange_rates']

    # 2. Vehicle list + detail presentment in INR
    veh_res = client.get('/api/v1/marketplace/browse/vehicles/?presentment_country=IN')
    assert veh_res.status_code == status.HTTP_200_OK
    items = veh_res.data.get('results', veh_res.data)
    uk_v_data = next(v for v in items if v['id'] == str(env['uk_vehicle'].id))
    assert uk_v_data['currency'] == 'GBP'
    assert uk_v_data['presentment']['presentment_currency'] == 'INR'
    assert uk_v_data['presentment']['presentment_is_converted'] is True
    assert Decimal(uk_v_data['presentment']['presentment_price']) == Decimal('3150000.00')
    assert uk_v_data['presentment']['cross_border_purchasable'] is False
    # DB unchanged
    env['uk_vehicle'].refresh_from_db()
    assert env['uk_vehicle'].price == Decimal('30000.00')
    assert env['uk_vehicle'].currency == 'GBP'

    veh_detail = client.get(f"/api/v1/marketplace/browse/vehicles/{env['uk_vehicle'].id}/?presentment_country=IN")
    assert veh_detail.status_code == status.HTTP_200_OK
    assert veh_detail.data['presentment']['presentment_currency'] == 'INR'

    # 3. Catalogue offers presentment in INR
    offers_res = client.get(
        f"/api/v1/marketplace/browse/parts/catalogue/{env['canonical_part'].id}/offers/?presentment_country=IN"
    )
    assert offers_res.status_code == status.HTTP_200_OK
    offers = offers_res.data.get('results', offers_res.data)
    uk_offer = next(o for o in offers if o['id'] == str(env['uk_part'].id))
    assert uk_offer['currency'] == 'GBP'
    assert uk_offer['presentment']['presentment_currency'] == 'INR'
    assert uk_offer['presentment']['cross_border_purchasable'] is True
    assert Decimal(uk_offer['presentment']['presentment_price']) == Decimal('10500.00')

    # 4. Saved Favourites presentment in INR
    BuyerFavouriteVehicle.objects.create(user=env['buyer'], vehicle=env['uk_vehicle'])
    BuyerFavouritePart.objects.create(user=env['buyer'], part=env['uk_part'])

    fav_v_res = client.get('/api/v1/marketplace/favourites/?presentment_country=IN')
    assert fav_v_res.status_code == status.HTTP_200_OK
    fav_v_items = fav_v_res.data.get('results', fav_v_res.data)
    assert fav_v_items[0]['vehicle']['presentment']['presentment_currency'] == 'INR'

    fav_p_res = client.get('/api/v1/marketplace/favourites/parts/?presentment_country=IN')
    assert fav_p_res.status_code == status.HTTP_200_OK
    fav_p_items = fav_p_res.data.get('results', fav_p_res.data)
    assert fav_p_items[0]['part']['presentment']['presentment_currency'] == 'INR'

    # 5. Workshops + services presentment in INR
    ws_res = client.get('/api/v1/workshops/?presentment_country=IN')
    assert ws_res.status_code == status.HTTP_200_OK
    ws_items = ws_res.data.get('results', ws_res.data)
    uk_ws_data = next(w for w in ws_items if w['id'] == str(env['ws_uk'].id))
    assert uk_ws_data['currency'] == 'GBP'
    assert uk_ws_data['presentment']['presentment_currency'] == 'INR'
    assert uk_ws_data['services'][0]['presentment']['presentment_currency'] == 'INR'
    env['ws_uk_srv'].refresh_from_db()
    assert env['ws_uk_srv'].currency == 'GBP'
    assert env['ws_uk_srv'].base_price == Decimal('150.00')


@pytest.mark.django_db
def test_uk_buyer_sees_indian_listings_in_gbp_while_preserving_seller_inr(international_marketplace):
    client = APIClient()
    env = international_marketplace
    client.force_authenticate(user=env['buyer'])

    veh_res = client.get('/api/v1/marketplace/browse/vehicles/?presentment_country=GB')
    assert veh_res.status_code == status.HTTP_200_OK
    items = veh_res.data.get('results', veh_res.data)
    in_v_data = next(v for v in items if v['id'] == str(env['in_vehicle'].id))
    assert in_v_data['currency'] == 'INR'
    assert in_v_data['presentment']['presentment_currency'] == 'GBP'
    assert Decimal(in_v_data['presentment']['presentment_price']) == Decimal('33250.00')

    ws_res = client.get(f"/api/v1/workshops/{env['ws_in'].id}/?presentment_country=GB")
    assert ws_res.status_code == status.HTTP_200_OK
    assert ws_res.data['currency'] == 'INR'
    assert ws_res.data['presentment']['presentment_currency'] == 'GBP'
    assert ws_res.data['services'][0]['presentment']['presentment_currency'] == 'GBP'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_search_v1_emits_presentment_for_vehicles_parts_and_workshops(international_marketplace):
    client = APIClient()
    env = international_marketplace

    res = client.post(
        '/api/search/v1/query',
        {'query': 'Audi A4', 'market_id': 'GB', 'presentment_country': 'IN'},
        format='json',
    )
    assert res.status_code == status.HTTP_200_OK
    uk_veh_hits = [r for r in res.data['results'] if r['id'] == str(env['uk_vehicle'].id)]
    assert uk_veh_hits
    assert uk_veh_hits[0]['currency'] == 'GBP'
    assert uk_veh_hits[0]['presentment']['presentment_currency'] == 'INR'

    part_search = client.post(
        '/api/search/v1/query',
        {'query': 'Ceramic Front Brake Pad', 'market_id': 'GB', 'presentment_country': 'IN'},
        format='json',
    )
    assert part_search.status_code == status.HTTP_200_OK
    uk_part_hits = [r for r in part_search.data['results'] if r['id'] == str(env['uk_part'].id)]
    assert uk_part_hits
    assert uk_part_hits[0]['currency'] == 'GBP'
    assert uk_part_hits[0]['presentment']['presentment_currency'] == 'INR'

    ws_search = client.post(
        '/api/search/v1/query',
        {'query': 'Mayfair Motors', 'market_id': 'GB', 'presentment_country': 'IN'},
        format='json',
    )
    assert ws_search.status_code == status.HTTP_200_OK
    uk_ws_hits = [r for r in ws_search.data['results'] if r['id'] == str(env['ws_uk'].id)]
    assert uk_ws_hits
    assert uk_ws_hits[0]['currency'] == 'GBP'
    assert uk_ws_hits[0]['presentment']['presentment_currency'] == 'INR'


@pytest.mark.django_db
def test_multi_currency_cart_preview_converts_both_items_for_delivery_destination(international_marketplace):
    client = APIClient()
    env = international_marketplace
    client.force_authenticate(user=env['buyer'])

    payload = {
        'items': [
            {'listing_id': str(env['in_part'].id), 'quantity': 1},
            {'listing_id': str(env['uk_part'].id), 'quantity': 1},
        ],
        'shipping_country': 'IN',
        'place_of_supply': 'MH',
        'currency': 'INR',
        'preview_only': True,
    }
    in_preview = client.post('/api/v1/marketplace/orders/calculate/', payload, format='json')
    assert in_preview.status_code == status.HTTP_200_OK
    assert in_preview.data['currency'] == 'INR'
    assert in_preview.data['has_fx_conversion'] is True
    converted_item = next(i for i in in_preview.data['items'] if i['listing_id'] == str(env['uk_part'].id))
    assert converted_item['is_converted'] is True
    assert converted_item['source_currency'] == 'GBP'
    assert Decimal(converted_item['source_price']) == Decimal('100.00')
    assert Decimal(converted_item['unit_price']) == Decimal('10500.00')

    # Switch delivery destination to UK -> verifies GBP + UK VAT
    gb_preview = client.post(
        '/api/v1/marketplace/orders/calculate/',
        {
            'items': payload['items'],
            'shipping_country': 'GB',
            'place_of_supply': 'London',
            'currency': 'GBP',
            'preview_only': True,
        },
        format='json',
    )
    assert gb_preview.status_code == status.HTTP_200_OK
    assert gb_preview.data['currency'] == 'GBP'
    assert gb_preview.data['has_fx_conversion'] is True
    converted_in_item = next(i for i in gb_preview.data['items'] if i['listing_id'] == str(env['in_part'].id))
    assert converted_in_item['is_converted'] is True
    assert converted_in_item['source_currency'] == 'INR'
    assert Decimal(converted_in_item['source_price']) == Decimal('2000.00')


@pytest.mark.django_db
def test_invalid_presentment_country_rejected_fail_closed(international_marketplace):
    client = APIClient()
    env = international_marketplace
    client.force_authenticate(user=env['buyer'])

    assert client.get('/api/v1/marketplace/browse/vehicles/?presentment_country=ZZ').status_code == 400
    assert (
        client.get(
            f"/api/v1/marketplace/browse/parts/catalogue/{env['canonical_part'].id}/offers/?presentment_country=ZZ"
        ).status_code
        == 400
    )
    assert client.get('/api/v1/marketplace/favourites/?presentment_country=ZZ').status_code == 400
    assert client.get('/api/v1/workshops/?presentment_country=ZZ').status_code == 400

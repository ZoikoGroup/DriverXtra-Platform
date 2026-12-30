"""DX-SRCH-001 Phase P0-A Test Suite: Internal-First Search (`POST /api/search/v1/query`).

Covers:
- Feature flag default-off (`SEARCH_V1_ENABLED=False` -> 503 SEARCH_V1_DISABLED)
- Private seller PII protection (no seller full_name, phone, email, raw VIN)
- Search-specific anonymous & authenticated rate throttling
- Zero outbound network calls guarantee
- Cross-user `fits_vehicle` isolation
- Mandatory engineering test matrix: INT-01..INT-08 and internal COV-01..COV-06 + COV-08
  (COV-07 requires P0-B licensed partner feeds and is excluded from P0-A scope)
- Constant O(1) DB query counts across result scaling + test latency measurement
"""

import datetime
import json
import time
import uuid
from decimal import Decimal
from unittest import mock

import pytest
from django.conf import settings
from django.core.cache import cache
from django.db import connection, reset_queries
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import (
    FitmentTypeChoices,
    FuelTypeChoices,
    Part,
    PartCategory,
    PartCompatibility,
    VehicleMake,
    VehicleModel,
    VehicleVariant,
)
from apps.garage.models import GarageVehicle
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.marketplace.models import (
    AdvertisingCampaign,
    CampaignPaymentStatusChoices,
    CampaignStatusChoices,
    CampaignTypeChoices,
    ListingStatusChoices,
    PartConditionChoices,
    SparePartListing,
    SponsoredListing,
    VehicleListing,
    VehicleListingAvailabilityChoices,
)
from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.search.policy import (
    SOURCE_LABEL_REGISTERED_UNVERIFIED,
    SOURCE_LABEL_SPONSORED,
    SOURCE_LABEL_VERIFIED_SELLER,
)
from apps.workshops.models import (
    DayOfWeekChoices,
    WorkshopOperatingHours,
    WorkshopProfile,
    WorkshopService,
)

ENDPOINT = '/api/search/v1/query'


def _make_user(prefix: str, *roles: str, **extra) -> User:
    u = User.objects.create_user(
        email=f'{prefix}_{uuid.uuid4().hex[:6]}@driverxtra.test',
        password='StrongTestPassword123!',
        first_name=extra.pop('first_name', 'Private'),
        last_name=extra.pop('last_name', 'Person'),
        phone_number=extra.pop('phone_number', '+447700900123'),
        is_email_verified=True,
        is_active=extra.pop('is_active', True),
        status=extra.pop('status', AccountStatusChoices.ACTIVE),
        **extra,
    )
    for r in roles:
        u.add_role(r)
    return u


def _approve_seller_app(user: User, organisation=None, *, business_name='Verified Auto Ltd', country='GB'):
    return SellerApplication.objects.create(
        user=user,
        organisation=organisation,
        business_name=business_name,
        company_registration_number='REG12345',
        jurisdiction='GB-ENG' if country == 'GB' else 'IN-MH',
        city='London' if country == 'GB' else 'Mumbai',
        status=SellerApplicationStatusChoices.APPROVED,
    )


@pytest.fixture
def search_env(db):
    cat = PartCategory.objects.create(name='Braking', slug='braking')
    tyres_cat = PartCategory.objects.create(name='Tyres & Wheels', slug='tyres-wheels')
    make = VehicleMake.objects.create(name='BMW')
    model = VehicleModel.objects.create(make=make, name='3 Series', year_start=2019)
    variant = VehicleVariant.objects.create(
        model=model,
        name='330i M Sport',
        year=2021,
        engine_code='B48B20',
        fuel_type=FuelTypeChoices.PETROL,
    )

    seller_ver = _make_user(
        'ver_seller',
        RoleChoices.SELLER,
        first_name='Alice',
        last_name='SecretSurname',
        phone_number='+447911123456',
    )
    org_gb = Organisation.objects.create(
        name='Apex UK Spares Ltd',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=seller_ver,
    )
    org_gb.add_member(seller_ver, role=OrganisationRoleChoices.OWNER)
    _approve_seller_app(seller_ver, org_gb, business_name='Apex UK Spares Ltd', country='GB')

    seller_unver = _make_user(
        'unver_seller',
        RoleChoices.SELLER,
        first_name='Bob',
        last_name='PrivateName',
        phone_number='+447922233344',
    )

    seller_in = _make_user('in_seller', RoleChoices.SELLER)
    org_in = Organisation.objects.create(
        name='Mumbai Motor Works',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='IN',
        jurisdiction='IN-MH',
        created_by=seller_in,
    )
    org_in.add_member(seller_in, role=OrganisationRoleChoices.OWNER)
    _approve_seller_app(seller_in, org_in, business_name='Mumbai Motor Works', country='IN')

    canonical_part = Part.objects.create(
        name='Brembo Sport Front Pad Set',
        brand='Brembo',
        mpn='BP-BMW-330',
        category=cat,
    )
    canonical_tyre = Part.objects.create(
        name='Michelin Pilot Sport Tyre 225/45R17',
        brand='Michelin',
        mpn='MICH-225-45-17',
        category=tyres_cat,
    )
    PartCompatibility.objects.create(
        part=canonical_part,
        vehicle_variant=variant,
        fitment_type=FitmentTypeChoices.CONFIRMED_FIT,
        qualifications='Fits 330i M Sport front brake assembly.',
    )

    return {
        'cat': cat,
        'tyres_cat': tyres_cat,
        'make': make,
        'model': model,
        'variant': variant,
        'seller_ver': seller_ver,
        'org_gb': org_gb,
        'seller_unver': seller_unver,
        'seller_in': seller_in,
        'org_in': org_in,
        'canonical_part': canonical_part,
        'canonical_tyre': canonical_tyre,
    }


@pytest.mark.django_db
def test_search_v1_feature_flag_off_by_default(api_client):
    assert settings.SEARCH_V1_ENABLED is False
    resp = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB'}, format='json')
    assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert resp.data['code'] == 'SEARCH_V1_DISABLED'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_no_outbound_network_calls_made(api_client, search_env):
    SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        catalogue_part=search_env['canonical_part'],
        name='Brembo Pad Set',
        brand='Brembo',
        mpn='BP-BMW-330',
        price=Decimal('120.00'),
        currency='GBP',
        stock_quantity=4,
        status=ListingStatusChoices.APPROVED,
    )
    with mock.patch('urllib.request.urlopen', side_effect=AssertionError('Outbound HTTP disallowed in P0-A')), \
         mock.patch('socket.create_connection', side_effect=AssertionError('Outbound socket disallowed in P0-A')):
        resp = api_client.post(ENDPOINT, {'query': 'BP-BMW-330', 'market_id': 'GB'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    assert resp.data['external_discovery']['invoked'] is False


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_private_seller_pii_never_exposed_in_search_results(api_client, search_env):
    priv_seller = search_env['seller_unver']
    priv_seller.first_name = 'HiddenFirst'
    priv_seller.last_name = 'HiddenLast'
    priv_seller.phone_number = '+447999888777'
    priv_seller.email = 'secret.private.seller@example.com'
    priv_seller.save()

    SparePartListing.objects.create(
        seller=priv_seller,
        category=search_env['cat'],
        name='Private Brembo Rotor',
        brand='Brembo',
        mpn='PRIV-ROT-1',
        price=Decimal('75.00'),
        currency='GBP',
        stock_quantity=2,
        status=ListingStatusChoices.APPROVED,
    )
    VehicleListing.objects.create(
        seller=priv_seller,
        title='Private BMW 330i',
        make=search_env['make'],
        model=search_env['model'],
        year=2021,
        vin='WBA3A5C51CF999999',
        registration_number='LD21XYZ',
        price=Decimal('22500.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    ws_owner = _make_user('ws_pii', RoleChoices.WORKSHOP)
    ws_org = Organisation.objects.create(
        name='Clean Garage Ltd',
        type=OrganisationTypeChoices.WORKSHOP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=ws_owner,
    )
    WorkshopProfile.objects.create(
        organisation=ws_org,
        business_name='Clean Garage Ltd',
        city='London',
        country='GB',
        currency='GBP',
        contact_email='private-owner-email@garage.test',
        contact_phone='+447888777666',
        bay_capacity=2,
        is_verified=True,
    )

    resp = api_client.post(ENDPOINT, {'query': 'Clean', 'market_id': 'GB', 'category': 'WORKSHOPS'}, format='json')
    raw_ws = json.dumps({'results': resp.data['results'], 'sponsored': resp.data['sponsored']})
    assert 'private-owner-email@garage.test' not in raw_ws
    assert '+447888777666' not in raw_ws

    resp2 = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'ALL'}, format='json')
    resp3 = api_client.post(ENDPOINT, {'query': 'WBA3A5C51CF999999', 'market_id': 'GB', 'category': 'VEHICLES'}, format='json')
    combined_raw = json.dumps({
        'r2': resp2.data['results'],
        's2': resp2.data['sponsored'],
        'r3': resp3.data['results'],
        's3': resp3.data['sponsored'],
    })
    for forbidden in (
        'HiddenFirst',
        'HiddenLast',
        '+447999888777',
        'secret.private.seller@example.com',
        'WBA3A5C51CF999999',
        'LD21XYZ',
    ):
        assert forbidden not in combined_raw


@override_settings(
    SEARCH_V1_ENABLED=True,
    REST_FRAMEWORK={
        'DEFAULT_AUTHENTICATION_CLASSES': ('apps.identity.authentication.VersionedJWTAuthentication',),
        'DEFAULT_PERMISSION_CLASSES': ('rest_framework.permissions.IsAuthenticated',),
        'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
        'PAGE_SIZE': 20,
        'EXCEPTION_HANDLER': 'common.exceptions.custom_exception_handler',
        'DEFAULT_THROTTLE_CLASSES': (
            'rest_framework.throttling.AnonRateThrottle',
            'rest_framework.throttling.UserRateThrottle',
        ),
        'DEFAULT_THROTTLE_RATES': {
            'anon': '1000/minute',
            'user': '1000/minute',
            'search_anon': '2/minute',
            'search_user': '2/minute',
        },
    },
)
@pytest.mark.django_db
def test_search_rate_limits_enforced_for_anon_and_user(api_client, search_env):
    cache.clear()
    payload = {'query': 'Brembo', 'market_id': 'GB'}

    # Anonymous limit: 2/minute -> 3rd triggers 429, even when spoofing X-Forwarded-For!
    assert api_client.post(ENDPOINT, payload, format='json', HTTP_X_FORWARDED_FOR='203.0.113.10').status_code == status.HTTP_200_OK
    assert api_client.post(ENDPOINT, payload, format='json', HTTP_X_FORWARDED_FOR='203.0.113.11').status_code == status.HTTP_200_OK
    anon_3 = api_client.post(ENDPOINT, payload, format='json', HTTP_X_FORWARDED_FOR='203.0.113.12')
    assert anon_3.status_code == status.HTTP_429_TOO_MANY_REQUESTS

    # Signed-in user limit: 2/minute -> 3rd triggers 429
    user_client = APIClient()
    user_client.force_authenticate(user=search_env['seller_ver'])
    assert user_client.post(ENDPOINT, payload, format='json').status_code == status.HTTP_200_OK
    assert user_client.post(ENDPOINT, payload, format='json').status_code == status.HTTP_200_OK
    user_3 = user_client.post(ENDPOINT, payload, format='json')
    assert user_3.status_code == status.HTTP_429_TOO_MANY_REQUESTS
    cache.clear()


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_other_users_garage_vehicle_rejected_in_fits_vehicle(api_client, search_env, buyer_user):
    other_user = _make_user('other_buyer', RoleChoices.BUYER)
    other_gv = GarageVehicle.objects.create(
        user=other_user,
        make='BMW',
        model='3 Series',
        year=2021,
        vin='WBAOTHERUSER12345',
        vehicle_variant=search_env['variant'],
    )

    # Unauthenticated fits_vehicle blocked
    anon_resp = api_client.post(
        ENDPOINT,
        {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS', 'filters': {'fits_vehicle': str(other_gv.id)}},
        format='json',
    )
    assert anon_resp.status_code == status.HTTP_401_UNAUTHORIZED

    # Authenticated buyer cannot reference another user's garage vehicle
    buyer_client = APIClient()
    buyer_client.force_authenticate(user=buyer_user)
    cross_resp = buyer_client.post(
        ENDPOINT,
        {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS', 'filters': {'fits_vehicle': str(other_gv.id)}},
        format='json',
    )
    assert cross_resp.status_code == status.HTTP_404_NOT_FOUND


# -------------------------------------------------------------------------
# Mandatory DX-SRCH-001 Section 15: INT-01 .. INT-08
# -------------------------------------------------------------------------

@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_01_registered_exact_eligible_item_returns_and_no_external(api_client, search_env):
    part = SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        catalogue_part=search_env['canonical_part'],
        name='Brembo Sport Pad',
        brand='Brembo',
        mpn='BP-BMW-330',
        price=Decimal('99.00'),
        currency='GBP',
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
    )
    resp = api_client.post(ENDPOINT, {'query': 'BP-BMW-330', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    assert resp.data['external_discovery']['invoked'] is False
    assert len(resp.data['results']) == 1
    row = resp.data['results'][0]
    assert row['id'] == str(part.id)
    assert row['source_label'] == SOURCE_LABEL_VERIFIED_SELLER
    assert row['seller_verified'] is True


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_02_private_user_record_not_disclosed_when_published_absent(api_client, buyer_user, search_env):
    GarageVehicle.objects.create(
        user=buyer_user,
        make='Porsche',
        model='911 GT3',
        year=2023,
        vin='WP0ZZZ99ZPS999888',
        registration_plate='GT3PRIVATE',
    )
    resp = api_client.post(ENDPOINT, {'query': 'WP0ZZZ99ZPS999888', 'market_id': 'GB'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    assert resp.data['results'] == []
    assert resp.data['pagination']['total_results'] == 0


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_03_relevance_and_fitment_beat_commission_and_sponsored_isolated(api_client, buyer_user, search_env):
    gv = GarageVehicle.objects.create(
        user=buyer_user,
        make='BMW',
        model='3 Series',
        year=2021,
        vehicle_variant=search_env['variant'],
    )
    # Verified fitment part from ordinary seller
    fitted_part = SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        catalogue_part=search_env['canonical_part'],
        name='Brembo Front Brake Kit',
        brand='Brembo',
        mpn='BP-BMW-330',
        price=Decimal('140.00'),
        currency='GBP',
        stock_quantity=6,
        status=ListingStatusChoices.APPROVED,
    )
    # Non-fitted / generic part with high-budget active paid advertising campaign
    advertiser = _make_user('adv_seller', RoleChoices.SELLER)
    adv_org = Organisation.objects.create(
        name='Big Budget Motors Ltd',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=advertiser,
    )
    adv_part = SparePartListing.objects.create(
        seller=advertiser,
        organisation=adv_org,
        category=search_env['cat'],
        name='Generic Brake Accessory',
        brand='Generic',
        mpn='GEN-999',
        description='Compatible generic brake accessory',
        price=Decimal('80.00'),
        currency='GBP',
        stock_quantity=10,
        status=ListingStatusChoices.APPROVED,
    )
    today = timezone.localdate()
    camp = AdvertisingCampaign.objects.create(
        title='High Spend Parts Promo',
        seller=advertiser,
        organisation=adv_org,
        campaign_type=CampaignTypeChoices.SPARE_PARTS,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=7),
        currency='GBP',
        total_budget_minor=500000,
        daily_rate_minor=50000,
        package_code='7_DAYS',
    )
    SponsoredListing.objects.create(
        campaign=camp,
        part_listing=adv_part,
        is_active=True,
    )

    client = APIClient()
    client.force_authenticate(user=buyer_user)
    resp = client.post(
        ENDPOINT,
        {
            'query': 'Brake',
            'market_id': 'GB',
            'category': 'PARTS',
            'filters': {'fits_vehicle': str(gv.id)},
        },
        format='json',
    )
    assert resp.status_code == status.HTTP_200_OK
    # Organic #1 must be the verified fitment Brembo part, commission weight 0
    assert resp.data['results'][0]['id'] == str(fitted_part.id)
    assert resp.data['results'][0]['fitment']['status'] == 'VERIFIED'
    assert resp.data['results'][0]['ranking_explanation']['commission_weight'] == 0
    # Sponsored placement sits strictly in separate block with Sponsored label & zero impression side effects
    assert len(resp.data['sponsored']) == 1
    assert resp.data['sponsored'][0]['source_label'] == SOURCE_LABEL_SPONSORED
    assert resp.data['sponsored'][0]['id'] == str(adv_part.id)
    camp.refresh_from_db()
    assert camp.impressions_count == 0
    # Sponsored must NOT count toward coverage (only 1 viable organic part < threshold 3 -> INSUFFICIENT)
    assert resp.data['coverage']['viable_count'] == 1
    assert resp.data['coverage']['status'] == 'INSUFFICIENT'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_04_stale_withdrawn_sold_or_inactive_excluded(api_client, search_env):
    # Eligible active vehicle
    good_v = VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='Eligible BMW 330i',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        price=Decimal('25000.00'),
        currency='GBP',
        availability_status=VehicleListingAvailabilityChoices.AVAILABLE,
        status=ListingStatusChoices.APPROVED,
    )
    # Excluded states
    VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='Sold BMW 330i',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        price=Decimal('24000.00'),
        currency='GBP',
        availability_status=VehicleListingAvailabilityChoices.SOLD,
        status=ListingStatusChoices.APPROVED,
    )
    VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='Withdrawn BMW 330i',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        price=Decimal('24000.00'),
        currency='GBP',
        is_active=False,
        status=ListingStatusChoices.APPROVED,
    )
    VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='Draft BMW 330i',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        price=Decimal('24000.00'),
        currency='GBP',
        status=ListingStatusChoices.DRAFT,
    )
    inactive_org = Organisation.objects.create(
        name='Closed Dealer',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        is_active=False,
    )
    VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=inactive_org,
        title='Closed Org BMW 330i',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        price=Decimal('24000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )

    resp = api_client.post(ENDPOINT, {'query': 'BMW 330i', 'market_id': 'GB', 'category': 'VEHICLES'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    returned_ids = [r['id'] for r in resp.data['results']]
    assert returned_ids == [str(good_v.id)]


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_05_market_category_and_age_gates_enforce_exclusions(api_client, search_env):
    SparePartListing.objects.create(
        seller=search_env['seller_in'],
        organisation=search_env['org_in'],
        category=search_env['cat'],
        name='Brembo India Caliper',
        brand='Brembo',
        mpn='BRM-IN-1',
        price=Decimal('9000.00'),
        currency='INR',
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
    )

    # Wrong market (GB excludes IN listing)
    gb_resp = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert gb_resp.status_code == status.HTTP_200_OK
    assert gb_resp.data['results'] == []

    # Disabled market rejected
    us_resp = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'US'}, format='json')
    assert us_resp.status_code == status.HTTP_400_BAD_REQUEST

    # Prohibited category rejected
    bad_cat = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PROHIBITED'}, format='json')
    assert bad_cat.status_code == status.HTTP_400_BAD_REQUEST

    # Age gate on Vehicles
    underage = api_client.post(
        ENDPOINT,
        {'query': 'BMW', 'market_id': 'GB', 'category': 'VEHICLES', 'filters': {'buyer_age': 16}},
        format='json',
    )
    assert underage.status_code == status.HTTP_403_FORBIDDEN


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_06_suspended_or_unverified_seller_never_labeled_verified(api_client, search_env):
    # Active account, REJECTED verification application
    rejected_user = search_env['seller_unver']
    SellerApplication.objects.create(
        user=rejected_user,
        business_name='Suspended Verify Co',
        company_registration_number='REG999',
        jurisdiction='GB-ENG',
        city='Manchester',
        status=SellerApplicationStatusChoices.REJECTED,
    )
    unver_part = SparePartListing.objects.create(
        seller=rejected_user,
        category=search_env['cat'],
        name='Brembo Pad Unverified',
        brand='Brembo',
        mpn='BP-UNV-1',
        price=Decimal('65.00'),
        currency='GBP',
        stock_quantity=3,
        status=ListingStatusChoices.APPROVED,
    )

    # Suspended user account (excluded entirely from organic AND sponsored!)
    suspended_user = _make_user('susp_seller', RoleChoices.SELLER, status=AccountStatusChoices.SUSPENDED)
    susp_org = Organisation.objects.create(
        name='Suspended Org',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=suspended_user,
    )
    susp_part = SparePartListing.objects.create(
        seller=suspended_user,
        organisation=susp_org,
        category=search_env['cat'],
        name='Brembo Pad Suspended',
        brand='Brembo',
        mpn='BP-SUSP-1',
        price=Decimal('50.00'),
        currency='GBP',
        stock_quantity=3,
        status=ListingStatusChoices.APPROVED,
    )
    today = timezone.localdate()
    camp = AdvertisingCampaign.objects.create(
        title='Suspended Seller Campaign',
        seller=suspended_user,
        organisation=susp_org,
        campaign_type=CampaignTypeChoices.SPARE_PARTS,
        status=CampaignStatusChoices.ACTIVE,
        payment_status=CampaignPaymentStatusChoices.PAID,
        start_date=today,
        end_date=today + datetime.timedelta(days=5),
        currency='GBP',
        total_budget_minor=10000,
        daily_rate_minor=2000,
        package_code='7_DAYS',
    )
    SponsoredListing.objects.create(
        campaign=camp,
        part_listing=susp_part,
        is_active=True,
    )

    resp = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    ids = [r['id'] for r in resp.data['results']]
    assert str(susp_part.id) not in ids
    assert str(unver_part.id) in ids
    row = next(r for r in resp.data['results'] if r['id'] == str(unver_part.id))
    assert row['seller_verified'] is False
    assert row['source_label'] == 'Registered seller, not verified'
    assert row['source_label'] == SOURCE_LABEL_REGISTERED_UNVERIFIED
    assert row['source_label'] != SOURCE_LABEL_VERIFIED_SELLER
    # Suspended seller's sponsored listing must also be suppressed by safety filter
    assert all(s['id'] != str(susp_part.id) for s in resp.data['sponsored'])


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_07_exact_vin_equivalent_vehicle_matched_and_not_duplicated(api_client, search_env):
    VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='2021 BMW 330i M Sport A',
        make=search_env['make'],
        model=search_env['model'],
        year=2021,
        vin='WBA3A5C51CF123456',
        price=Decimal('27000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    VehicleListing.objects.create(
        seller=search_env['seller_unver'],
        title='2021 BMW 330i M Sport B',
        make=search_env['make'],
        model=search_env['model'],
        year=2021,
        vin='wba3a5c51cf123456',
        price=Decimal('27500.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )

    resp = api_client.post(
        ENDPOINT,
        {'query': 'WBA3A5C51CF123456', 'market_id': 'GB', 'category': 'VEHICLES'},
        format='json',
    )
    assert resp.status_code == status.HTTP_200_OK
    assert len(resp.data['results']) == 1
    assert resp.data['results'][0]['masked_vin'].endswith('123456')
    assert resp.data['coverage']['status'] == 'SUFFICIENT'
    assert resp.data['coverage']['required_count'] == 1


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_int_08_synonym_recovers_oem_part_without_claiming_fitment(api_client, buyer_user, search_env):
    gv = GarageVehicle.objects.create(
        user=buyer_user,
        make='BMW',
        model='3 Series',
        year=2021,
        vehicle_variant=search_env['variant'],
    )
    # Note: no PartCompatibility exists for canonical_tyre + variant
    tyre_listing = SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['tyres_cat'],
        catalogue_part=search_env['canonical_tyre'],
        name='Michelin Pilot Sport Tyre 225/45R17',
        brand='Michelin',
        mpn='MICH-225-45-17',
        price=Decimal('135.00'),
        currency='GBP',
        stock_quantity=8,
        status=ListingStatusChoices.APPROVED,
    )

    client = APIClient()
    client.force_authenticate(user=buyer_user)
    resp = client.post(
        ENDPOINT,
        {
            'query': 'tire',  # US spelling -> must recover UK "Tyre" via synonym map
            'market_id': 'GB',
            'category': 'PARTS',
            'filters': {'fits_vehicle': str(gv.id)},
        },
        format='json',
    )
    assert resp.status_code == status.HTTP_200_OK
    assert 'tyre' in resp.data['query_normalized']['synonym_matches_used']
    assert len(resp.data['results']) == 1
    assert resp.data['results'][0]['id'] == str(tyre_listing.id)
    assert resp.data['results'][0]['fitment']['status'] == 'UNKNOWN'
    assert 'warning' in resp.data['results'][0]['fitment']


# -------------------------------------------------------------------------
# Mandatory DX-SRCH-001 Section 15: COV-01..COV-06 + COV-08 (Internal)
# -------------------------------------------------------------------------

@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_01_low_quality_and_oos_items_do_not_satisfy_coverage(api_client, search_env):
    # 3 weak description-only matches + 1 out-of-stock direct match -> still INSUFFICIENT
    for i in range(3):
        SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=search_env['cat'],
            name=f'Generic Bracket {i}',
            brand='Acme',
            mpn=f'ACME-{i}',
            description='Fits near caliper housing',  # only incidental description mention
            price=Decimal('15.00'),
            currency='GBP',
            stock_quantity=5,
            status=ListingStatusChoices.APPROVED,
        )
    SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        name='Brembo Caliper Assembly',
        brand='Brembo',
        mpn='CAL-OOS-1',
        price=Decimal('150.00'),
        currency='GBP',
        stock_quantity=0,  # out of stock must never count toward coverage!
        status=ListingStatusChoices.APPROVED,
    )

    resp = api_client.post(ENDPOINT, {'query': 'caliper', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    assert resp.data['coverage']['status'] == 'INSUFFICIENT'
    assert resp.data['coverage']['viable_count'] == 0
    assert 'LOW_QUALITY_OR_WEAK_MATCH' in resp.data['coverage']['reason_codes']
    assert 'UNAVAILABLE_OR_OUT_OF_STOCK_EXCLUDED' in resp.data['coverage']['reason_codes']


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_02_thresholds_3_for_retail_1_for_exact_vehicle_and_configurable(api_client, search_env):
    # 2 broad retail parts -> INSUFFICIENT (<3)
    for i in range(2):
        SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=search_env['cat'],
            name=f'Brembo Pad Set {i}',
            brand='Brembo',
            mpn=f'BRM-0{i}',
            price=Decimal('90.00'),
            currency='GBP',
            stock_quantity=4,
            status=ListingStatusChoices.APPROVED,
        )
    resp_2 = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert resp_2.data['coverage']['required_count'] == 3
    assert resp_2.data['coverage']['viable_count'] == 2
    assert resp_2.data['coverage']['status'] == 'INSUFFICIENT'

    # Configurable override works cleanly
    with override_settings(
        SEARCH_V1_COVERAGE_THRESHOLDS={
            'version': 'DX-SRCH-COV-2-TEST',
            'broad_retail_min_offers': 2,
            'exact_vehicle_min_matches': 1,
            'specialized_service_min_matches': 1,
            'min_viable_organic_score': 20,
        }
    ):
        resp_cfg = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
        assert resp_cfg.data['coverage']['threshold_version'] == 'DX-SRCH-COV-2-TEST'
        assert resp_cfg.data['coverage']['status'] == 'SUFFICIENT'

    # 3rd offer brings default threshold to SUFFICIENT
    SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        name='Brembo Pad Set 2',
        brand='Brembo',
        mpn='BRM-02',
        price=Decimal('95.00'),
        currency='GBP',
        stock_quantity=4,
        status=ListingStatusChoices.APPROVED,
    )
    resp_3 = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert resp_3.data['coverage']['status'] == 'SUFFICIENT'
    assert resp_3.data['coverage']['viable_count'] == 3


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_03_workshop_radius_and_unknown_hours_or_capacity(api_client):
    o1 = _make_user('ws1', RoleChoices.WORKSHOP)
    org1 = Organisation.objects.create(
        name='London Hours Unknown Garage',
        type=OrganisationTypeChoices.WORKSHOP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=o1,
    )
    ws_no_hours = WorkshopProfile.objects.create(
        organisation=org1,
        business_name='London Hours Unknown Garage',
        city='London',
        country='GB',
        currency='GBP',
        bay_capacity=3,
        is_accepting_bookings=True,
        is_verified=True,
    )

    # Without operating hours, availability_confirmed is False and does NOT count toward coverage!
    resp_unk = api_client.post(
        ENDPOINT,
        {'query': 'London', 'market_id': 'GB', 'category': 'WORKSHOPS', 'location': {'city': 'London', 'radius_km': 20}},
        format='json',
    )
    assert resp_unk.status_code == status.HTTP_200_OK
    assert len(resp_unk.data['results']) == 1
    assert resp_unk.data['results'][0]['availability_status'] == 'AVAILABILITY_UNKNOWN'
    assert resp_unk.data['results'][0]['availability_confirmed'] is False
    assert resp_unk.data['coverage']['status'] == 'INSUFFICIENT'
    assert 'WORKSHOP_AVAILABILITY_UNKNOWN' in resp_unk.data['coverage']['reason_codes']

    # Excessive silent radius blocked
    bad_rad = api_client.post(
        ENDPOINT,
        {'query': 'London', 'market_id': 'GB', 'category': 'WORKSHOPS', 'location': {'city': 'London', 'radius_km': 500}},
        format='json',
    )
    assert bad_rad.status_code == status.HTTP_400_BAD_REQUEST

    # Add confirmed operating hours -> confirmed available and SUFFICIENT
    WorkshopOperatingHours.objects.create(
        workshop=ws_no_hours,
        day_of_week=DayOfWeekChoices.MONDAY,
        is_closed=False,
        open_time=datetime.time(9, 0),
        close_time=datetime.time(17, 0),
    )
    WorkshopService.objects.create(
        workshop=ws_no_hours,
        name='MOT & Brake Check',
        base_price=Decimal('55.00'),
        currency='GBP',
    )
    resp_ok = api_client.post(
        ENDPOINT,
        {'query': 'London', 'market_id': 'GB', 'category': 'WORKSHOPS', 'location': {'city': 'London', 'radius_km': 20}},
        format='json',
    )
    assert resp_ok.data['results'][0]['availability_status'] == 'AVAILABLE_CONFIRMED'
    assert resp_ok.data['results'][0]['availability_confirmed'] is True
    assert resp_ok.data['coverage']['status'] == 'SUFFICIENT'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_04_cross_border_shipping_not_inferred(api_client, search_env):
    SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        name='Brembo Domestic UK Part',
        brand='Brembo',
        mpn='UK-DOM-1',
        price=Decimal('85.00'),
        currency='GBP',
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
    )
    resp = api_client.post(
        ENDPOINT,
        {
            'query': 'UK-DOM-1',
            'market_id': 'GB',
            'category': 'PARTS',
            'filters': {'destination_country': 'IN'},
        },
        format='json',
    )
    assert resp.status_code == status.HTTP_200_OK
    assert resp.data['results'] == []
    assert resp.data['coverage']['status'] == 'INSUFFICIENT'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_05_currency_mismatch_disclosed_without_silent_conversion(api_client, search_env):
    resp_mismatch = api_client.post(
        ENDPOINT,
        {'query': 'Brembo', 'market_id': 'GB', 'currency': 'INR'},
        format='json',
    )
    assert resp_mismatch.status_code == status.HTTP_400_BAD_REQUEST
    assert 'INR' in str(resp_mismatch.data) and 'GBP' in str(resp_mismatch.data)

    resp_unsup = api_client.post(
        ENDPOINT,
        {'query': 'Brembo', 'market_id': 'GB', 'currency': 'USD'},
        format='json',
    )
    assert resp_unsup.status_code == status.HTTP_400_BAD_REQUEST
    assert 'USD' in str(resp_unsup.data)


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_06_country_switch_re_evaluates_eligibility_and_coverage(api_client, search_env):
    for i in range(3):
        SparePartListing.objects.create(
            seller=search_env['seller_in'],
            organisation=search_env['org_in'],
            category=search_env['cat'],
            name=f'Brembo India Part {i}',
            brand='Brembo',
            mpn=f'IN-BRM-{i}',
            price=Decimal('4500.00'),
            currency='INR',
            stock_quantity=4,
            status=ListingStatusChoices.APPROVED,
        )
    SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        name='Brembo UK Only',
        brand='Brembo',
        mpn='GB-BRM-0',
        price=Decimal('70.00'),
        currency='GBP',
        stock_quantity=4,
        status=ListingStatusChoices.APPROVED,
    )

    gb_resp = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    in_resp = api_client.post(ENDPOINT, {'query': 'Brembo', 'market_id': 'IN', 'category': 'PARTS'}, format='json')
    assert gb_resp.data['coverage']['status'] == 'INSUFFICIENT'
    assert gb_resp.data['coverage']['viable_count'] == 1
    assert in_resp.data['coverage']['status'] == 'SUFFICIENT'
    assert in_resp.data['coverage']['viable_count'] == 3


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_cov_08_no_eligible_source_returns_honest_shortfall(api_client, search_env):
    resp = api_client.post(ENDPOINT, {'query': 'NonexistentFluxCapacitor999', 'market_id': 'GB'}, format='json')
    assert resp.status_code == status.HTTP_200_OK
    assert resp.data['results'] == []
    assert resp.data['coverage']['status'] == 'INSUFFICIENT'
    assert 'NO_ELIGIBLE_SUPPLY' in resp.data['coverage']['reason_codes']
    assert resp.data['external_discovery']['invoked'] is False
    assert resp.data['external_discovery']['permitted'] is False
    assert resp.data['coverage']['customer_message']


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_constant_query_count_pagination_and_latency(api_client, search_env):
    cat = search_env['cat']
    # Warm up connection & caches
    api_client.post(ENDPOINT, {'query': 'ScalePart', 'market_id': 'GB', 'category': 'PARTS'}, format='json')

    for i in range(3):
        SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=cat,
            name=f'ScalePart {i}',
            brand='Brembo',
            mpn=f'SP-{i}',
            price=Decimal('45.00'),
            currency='GBP',
            stock_quantity=5,
            status=ListingStatusChoices.APPROVED,
        )

    reset_queries()
    t0 = time.perf_counter()
    with CaptureQueriesContext(connection) as ctx_3:
        res_3 = api_client.post(
            ENDPOINT,
            {'query': 'ScalePart', 'market_id': 'GB', 'category': 'PARTS', 'page': 1, 'page_size': 30, 'include_sponsored': False},
            format='json',
        )
    elapsed_3_ms = (time.perf_counter() - t0) * 1000.0
    assert res_3.status_code == status.HTTP_200_OK
    assert len(res_3.data['results']) == 3

    for i in range(3, 30):
        SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=cat,
            name=f'ScalePart {i}',
            brand='Brembo',
            mpn=f'SP-{i}',
            price=Decimal('45.00'),
            currency='GBP',
            stock_quantity=5,
            status=ListingStatusChoices.APPROVED,
        )

    reset_queries()
    t1 = time.perf_counter()
    with CaptureQueriesContext(connection) as ctx_30:
        res_30 = api_client.post(
            ENDPOINT,
            {'query': 'ScalePart', 'market_id': 'GB', 'category': 'PARTS', 'page': 1, 'page_size': 30, 'include_sponsored': False},
            format='json',
        )
    elapsed_30_ms = (time.perf_counter() - t1) * 1000.0
    assert res_30.status_code == status.HTTP_200_OK
    assert len(res_30.data['results']) == 30
    assert len(ctx_3.captured_queries) == len(ctx_30.captured_queries), (
        f"Query count grew from {len(ctx_3.captured_queries)} (3 items) to {len(ctx_30.captured_queries)} (30 items)"
    )

    # Verify DB pagination page 2
    res_p2 = api_client.post(
        ENDPOINT,
        {'query': 'ScalePart', 'market_id': 'GB', 'category': 'PARTS', 'page': 2, 'page_size': 10, 'include_sponsored': False},
        format='json',
    )
    assert res_p2.status_code == status.HTTP_200_OK
    assert len(res_p2.data['results']) == 10
    assert res_p2.data['pagination']['total_results'] == 30
    assert res_p2.data['pagination']['total_pages'] == 3
    assert res_p2.data['pagination']['has_next'] is True
    assert res_p2.data['pagination']['has_previous'] is True
    assert elapsed_3_ms < 900.0 and elapsed_30_ms < 900.0

    # Also verify Workshop DB filtering + hours/capacity checks stay O(1) queries from 3 -> 30
    ws_users = [_make_user(f'wsq_{i}', RoleChoices.WORKSHOP) for i in range(30)]
    ws_orgs = [
        Organisation.objects.create(
            name=f'ScaleWorkshopOrg {i}',
            type=OrganisationTypeChoices.WORKSHOP,
            country='GB',
            jurisdiction='GB-ENG',
            created_by=ws_users[i],
        )
        for i in range(30)
    ]
    for i in range(3):
        wp = WorkshopProfile.objects.create(
            organisation=ws_orgs[i],
            business_name=f'ScaleGarage {i}',
            city='Bristol',
            country='GB',
            currency='GBP',
            bay_capacity=2,
            is_accepting_bookings=True,
            is_verified=True,
        )
        WorkshopOperatingHours.objects.create(
            workshop=wp,
            day_of_week=DayOfWeekChoices.MONDAY,
            is_closed=False,
            open_time=datetime.time(9, 0),
            close_time=datetime.time(17, 0),
        )
    api_client.post(ENDPOINT, {'query': 'ScaleGarage', 'market_id': 'GB', 'category': 'WORKSHOPS', 'page_size': 30}, format='json')
    reset_queries()
    t2 = time.perf_counter()
    with CaptureQueriesContext(connection) as wctx_3:
        wres_3 = api_client.post(
            ENDPOINT,
            {'query': 'ScaleGarage', 'market_id': 'GB', 'category': 'WORKSHOPS', 'page': 1, 'page_size': 30},
            format='json',
        )
    ws_3_ms = (time.perf_counter() - t2) * 1000.0
    assert len(wres_3.data['results']) == 3

    for i in range(3, 30):
        wp = WorkshopProfile.objects.create(
            organisation=ws_orgs[i],
            business_name=f'ScaleGarage {i}',
            city='Bristol',
            country='GB',
            currency='GBP',
            bay_capacity=2,
            is_accepting_bookings=True,
            is_verified=True,
        )
        WorkshopOperatingHours.objects.create(
            workshop=wp,
            day_of_week=DayOfWeekChoices.MONDAY,
            is_closed=False,
            open_time=datetime.time(9, 0),
            close_time=datetime.time(17, 0),
        )
    reset_queries()
    t3 = time.perf_counter()
    with CaptureQueriesContext(connection) as wctx_30:
        wres_30 = api_client.post(
            ENDPOINT,
            {'query': 'ScaleGarage', 'market_id': 'GB', 'category': 'WORKSHOPS', 'page': 1, 'page_size': 30},
            format='json',
        )
    ws_30_ms = (time.perf_counter() - t3) * 1000.0
    assert len(wres_30.data['results']) == 30
    assert len(wctx_3.captured_queries) == len(wctx_30.captured_queries), (
        f"Workshop query count grew from {len(wctx_3.captured_queries)} to {len(wctx_30.captured_queries)}"
    )
    print(
        f"\n[TIMING & QUERIES] parts_3={elapsed_3_ms:.1f}ms ({len(ctx_3.captured_queries)}q) "
        f"parts_30={elapsed_30_ms:.1f}ms ({len(ctx_30.captured_queries)}q) "
        f"ws_3={ws_3_ms:.1f}ms ({len(wctx_3.captured_queries)}q) "
        f"ws_30={ws_30_ms:.1f}ms ({len(wctx_30.captured_queries)}q)"
    )


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_coverage_evaluates_whole_filtered_set_across_pages(api_client, search_env):
    created_ids = []
    for i in range(5):
        p = SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=search_env['cat'],
            name=f'WholeSet Brembo Rotor {i}',
            brand='Brembo',
            mpn=f'WSR-{i}',
            price=Decimal('60.00'),
            currency='GBP',
            stock_quantity=4,
            status=ListingStatusChoices.APPROVED,
        )
        created_ids.append(str(p.id))

    for page_num in (1, 2, 3):
        resp = api_client.post(
            ENDPOINT,
            {'query': 'WholeSet', 'market_id': 'GB', 'category': 'PARTS', 'page': page_num, 'page_size': 2},
            format='json',
        )
        assert resp.status_code == status.HTTP_200_OK
        assert resp.data['pagination']['total_results'] == 5
        assert resp.data['coverage']['total_eligible_count'] == 5
        assert resp.data['coverage']['viable_count'] == 5
        assert resp.data['coverage']['status'] == 'SUFFICIENT'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_pagination_equal_scores_and_mixed_all_no_repeats_or_drops(api_client, buyer_user, search_env):
    gv = GarageVehicle.objects.create(
        user=buyer_user,
        make='BMW',
        model='3 Series',
        year=2021,
        vehicle_variant=search_env['variant'],
    )
    # 5 equal-score parts (same brand, identical name prefix, same stock, same price)
    # plus 1 verified-fitment part that must consistently lead Page 1 and never repeat/drop
    fixed_ts = timezone.now()
    part_ids = set()
    for i in range(5):
        p = SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=search_env['cat'],
            name='EqualScore Brake Pad',
            brand='Brembo',
            mpn=f'EQ-{i}',
            price=Decimal('50.00'),
            currency='GBP',
            stock_quantity=5,
            status=ListingStatusChoices.APPROVED,
        )
        SparePartListing.objects.filter(pk=p.pk).update(created_at=fixed_ts)
        part_ids.add(str(p.id))

    fitted = SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        catalogue_part=search_env['canonical_part'],
        name='EqualScore Fitted Brake Pad',
        brand='Brembo',
        mpn='EQ-FIT',
        price=Decimal('55.00'),
        currency='GBP',
        stock_quantity=5,
        status=ListingStatusChoices.APPROVED,
    )
    SparePartListing.objects.filter(pk=fitted.pk).update(created_at=fixed_ts)
    part_ids.add(str(fitted.id))

    # Add 2 equal-score vehicles + 1 workshop to test category='ALL' paging
    v1 = VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='EqualScore Brake Promo Car 1',
        make=search_env['make'],
        model=search_env['model'],
        year=2021,
        price=Decimal('20000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    v2 = VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='EqualScore Brake Promo Car 2',
        make=search_env['make'],
        model=search_env['model'],
        year=2021,
        price=Decimal('20000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )

    client = APIClient()
    client.force_authenticate(user=buyer_user)

    # Collect all pages for PARTS with fits_vehicle
    seen_parts = []
    for p_num in (1, 2, 3):
        r = client.post(
            ENDPOINT,
            {
                'query': 'EqualScore',
                'market_id': 'GB',
                'category': 'PARTS',
                'filters': {'fits_vehicle': str(gv.id)},
                'page': p_num,
                'page_size': 2,
                'include_sponsored': False,
            },
            format='json',
        )
        assert r.status_code == status.HTTP_200_OK
        assert len(r.data['results']) == 2
        seen_parts.extend([item['id'] for item in r.data['results']])

    assert len(seen_parts) == 6
    assert len(set(seen_parts)) == 6
    assert set(seen_parts) == part_ids
    assert seen_parts[0] == str(fitted.id)

    # Collect all pages for mixed category='ALL'
    all_expected = part_ids | {str(v1.id), str(v2.id)}
    seen_all = []
    for p_num in (1, 2, 3, 4):
        r = client.post(
            ENDPOINT,
            {
                'query': 'EqualScore',
                'market_id': 'GB',
                'category': 'ALL',
                'page': p_num,
                'page_size': 2,
                'include_sponsored': False,
            },
            format='json',
        )
        assert r.status_code == status.HTTP_200_OK
        assert r.data['pagination']['total_results'] == 8
        assert len(r.data['results']) == 2
        seen_all.extend([item['id'] for item in r.data['results']])

    assert len(seen_all) == 8
    assert len(set(seen_all)) == 8
    assert set(seen_all) == all_expected


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_vin_dedup_across_whole_filtered_set_and_pages(api_client, search_env):
    # Create 4 vehicles where 2 share the same normalized VIN across page boundaries
    dup_high = VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='2022 BMW 330i Fleet Alpha',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        vin='WBA3A5C51CF000111',
        price=Decimal('25000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    dup_low = VehicleListing.objects.create(
        seller=search_env['seller_unver'],
        title='2022 BMW 330i Fleet Duplicate',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        vin='wba-3a5c51-cf000111',
        price=Decimal('24900.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    distinct_a = VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='2022 BMW 330i Fleet Beta',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        vin='WBA3A5C51CF000222',
        price=Decimal('26000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    distinct_b = VehicleListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        title='2022 BMW 330i Fleet Gamma',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        vin='WBA3A5C51CF000333',
        price=Decimal('27000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )

    p1 = api_client.post(
        ENDPOINT,
        {'query': 'Fleet', 'market_id': 'GB', 'category': 'VEHICLES', 'page': 1, 'page_size': 2},
        format='json',
    )
    p2 = api_client.post(
        ENDPOINT,
        {'query': 'Fleet', 'market_id': 'GB', 'category': 'VEHICLES', 'page': 2, 'page_size': 2},
        format='json',
    )
    assert p1.status_code == status.HTTP_200_OK and p2.status_code == status.HTTP_200_OK
    assert p1.data['pagination']['total_results'] == 3
    assert p2.data['pagination']['total_results'] == 3
    assert p1.data['coverage']['viable_count'] == 3
    assert p2.data['coverage']['viable_count'] == 3
    assert len(p1.data['results']) == 2
    assert len(p2.data['results']) == 1

    returned_ids = [r['id'] for r in p1.data['results']] + [r['id'] for r in p2.data['results']]
    assert len(returned_ids) == 3
    assert len(set(returned_ids)) == 3
    assert str(dup_high.id) in returned_ids
    assert str(dup_low.id) not in returned_ids
    assert {str(distinct_a.id), str(distinct_b.id)}.issubset(set(returned_ids))


# -------------------------------------------------------------------------
# Phase 3: Seller Verification & Coverage Exclusion Rules
# -------------------------------------------------------------------------

@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_phase3_verified_sellers_included_and_unverified_visible_but_excluded_from_coverage(api_client, search_env):
    # Create 3 eligible parts from an UNVERIFIED seller (active user, approved listing, in stock)
    unver_ids = []
    for i in range(3):
        p = SparePartListing.objects.create(
            seller=search_env['seller_unver'],
            category=search_env['cat'],
            name=f'Phase3 Unverified Caliper {i}',
            brand='Brembo',
            mpn=f'P3U-{i}',
            price=Decimal('75.00'),
            currency='GBP',
            stock_quantity=5,
            status=ListingStatusChoices.APPROVED,
        )
        unver_ids.append(str(p.id))

    resp_unver = api_client.post(ENDPOINT, {'query': 'Phase3 Unverified', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert resp_unver.status_code == status.HTTP_200_OK
    # Unverified sellers remain visible in results and labeled clearly
    assert len(resp_unver.data['results']) == 3
    for row in resp_unver.data['results']:
        assert row['seller_verified'] is False
        assert row['source_label'] == 'Registered seller, not verified'
    # Excluded from coverage -> even with 3 offers, coverage is INSUFFICIENT (viable_count == 0)
    assert resp_unver.data['coverage']['viable_count'] == 0
    assert resp_unver.data['coverage']['status'] == 'INSUFFICIENT'
    assert 'UNVERIFIED_SELLER_EXCLUDED' in resp_unver.data['coverage']['reason_codes']

    # Unverified vehicle on exact VIN lookup stays visible but cannot satisfy exact_vehicle_min_matches=1
    unver_car = VehicleListing.objects.create(
        seller=search_env['seller_unver'],
        title='2022 BMW M3 Unverified',
        make=search_env['make'],
        model=search_env['model'],
        year=2022,
        vin='WBAUNVERIFIED0001',
        price=Decimal('45000.00'),
        currency='GBP',
        status=ListingStatusChoices.APPROVED,
    )
    resp_car = api_client.post(
        ENDPOINT,
        {'query': 'WBAUNVERIFIED0001', 'market_id': 'GB', 'category': 'VEHICLES'},
        format='json',
    )
    assert resp_car.status_code == status.HTTP_200_OK
    assert len(resp_car.data['results']) == 1
    assert resp_car.data['results'][0]['id'] == str(unver_car.id)
    assert resp_car.data['results'][0]['source_label'] == 'Registered seller, not verified'
    assert resp_car.data['coverage']['viable_count'] == 0
    assert resp_car.data['coverage']['status'] == 'INSUFFICIENT'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_phase3_mixed_verified_and_unverified_sellers_threshold_boundaries(api_client, search_env):
    # Empty set -> INSUFFICIENT, NO_ELIGIBLE_SUPPLY
    empty_resp = api_client.post(ENDPOINT, {'query': 'Phase3MixedZero', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert empty_resp.status_code == status.HTTP_200_OK
    assert empty_resp.data['results'] == []
    assert empty_resp.data['coverage']['viable_count'] == 0
    assert empty_resp.data['coverage']['status'] == 'INSUFFICIENT'
    assert 'NO_ELIGIBLE_SUPPLY' in empty_resp.data['coverage']['reason_codes']

    # 2 verified + 3 unverified -> all 5 visible, but viable_count == 2 (< threshold 3) -> INSUFFICIENT
    for i in range(2):
        SparePartListing.objects.create(
            seller=search_env['seller_ver'],
            organisation=search_env['org_gb'],
            category=search_env['cat'],
            name=f'Phase3Mixed Rotor Ver {i}',
            brand='Brembo',
            mpn=f'P3MV-{i}',
            price=Decimal('90.00'),
            currency='GBP',
            stock_quantity=4,
            status=ListingStatusChoices.APPROVED,
        )
    for i in range(3):
        SparePartListing.objects.create(
            seller=search_env['seller_unver'],
            category=search_env['cat'],
            name=f'Phase3Mixed Rotor Unv {i}',
            brand='Brembo',
            mpn=f'P3MU-{i}',
            price=Decimal('85.00'),
            currency='GBP',
            stock_quantity=4,
            status=ListingStatusChoices.APPROVED,
        )

    incomplete_resp = api_client.post(ENDPOINT, {'query': 'Phase3Mixed', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert incomplete_resp.status_code == status.HTTP_200_OK
    assert incomplete_resp.data['pagination']['total_results'] == 5
    assert len(incomplete_resp.data['results']) == 5
    assert incomplete_resp.data['coverage']['viable_count'] == 2
    assert incomplete_resp.data['coverage']['required_count'] == 3
    assert incomplete_resp.data['coverage']['status'] == 'INSUFFICIENT'
    assert 'UNVERIFIED_SELLER_EXCLUDED' in incomplete_resp.data['coverage']['reason_codes']
    # Verified results rank ahead of unverified results on equal text match
    assert incomplete_resp.data['results'][0]['seller_verified'] is True
    assert incomplete_resp.data['results'][1]['seller_verified'] is True
    assert any(r['seller_verified'] is False and r['source_label'] == 'Registered seller, not verified' for r in incomplete_resp.data['results'])

    # Adding 3rd verified seller meets exact retail boundary (3 == 3 -> SUFFICIENT)
    SparePartListing.objects.create(
        seller=search_env['seller_ver'],
        organisation=search_env['org_gb'],
        category=search_env['cat'],
        name='Phase3Mixed Rotor Ver 2',
        brand='Brembo',
        mpn='P3MV-2',
        price=Decimal('92.00'),
        currency='GBP',
        stock_quantity=4,
        status=ListingStatusChoices.APPROVED,
    )
    sufficient_resp = api_client.post(ENDPOINT, {'query': 'Phase3Mixed', 'market_id': 'GB', 'category': 'PARTS'}, format='json')
    assert sufficient_resp.status_code == status.HTTP_200_OK
    assert sufficient_resp.data['pagination']['total_results'] == 6
    assert sufficient_resp.data['coverage']['viable_count'] == 3
    assert sufficient_resp.data['coverage']['required_count'] == 3
    assert sufficient_resp.data['coverage']['status'] == 'SUFFICIENT'


@override_settings(SEARCH_V1_ENABLED=True)
@pytest.mark.django_db
def test_corrective_workshop_radius_pagination_fi_country_sql_and_degraded_intent_log(api_client, search_env, monkeypatch):
    from django.db import DatabaseError
    from apps.marketplace.models import FinanceInsurancePartner, FinanceInsurancePartnerTypeChoices, PartnerApprovalStatusChoices
    from apps.search.models import SearchIntentLog
    from apps.search.policy import SearchPolicyDecision, eligible_fi_partners_queryset
    from platform_core.events.models import ConsumedEvent
    from platform_core.events.outbox import publish_pending_events

    # 1. Workshop radius_km excludes far workshop BEFORE total_results & pagination slicing
    owner = _make_user('rad_ws', RoleChoices.WORKSHOP)
    org_near = Organisation.objects.create(name='Near Workshop', type=OrganisationTypeChoices.WORKSHOP, country='GB', jurisdiction='GB-ENG', created_by=owner)
    org_far = Organisation.objects.create(name='Far Workshop', type=OrganisationTypeChoices.WORKSHOP, country='GB', jurisdiction='GB-ENG', created_by=owner)
    ws_near = WorkshopProfile.objects.create(
        organisation=org_near, business_name='Radius Garage Near', city='London', country='GB', currency='GBP',
        latitude=Decimal('51.5074'), longitude=Decimal('-0.1278'), bay_capacity=3, is_verified=True, is_accepting_bookings=True,
    )
    WorkshopProfile.objects.create(
        organisation=org_far, business_name='Radius Garage Far', city='Edinburgh', country='GB', currency='GBP',
        latitude=Decimal('55.9533'), longitude=Decimal('-3.1883'), bay_capacity=3, is_verified=True, is_accepting_bookings=True,
    )
    WorkshopOperatingHours.objects.create(workshop=ws_near, day_of_week=DayOfWeekChoices.MONDAY, is_closed=False)

    rad_resp = api_client.post(
        ENDPOINT,
        {
            'query': 'Radius Garage',
            'market_id': 'GB',
            'category': 'WORKSHOPS',
            'location': {'lat': 51.5074, 'lng': -0.1278, 'radius_km': 25},
        },
        format='json',
    )
    assert rad_resp.status_code == status.HTTP_200_OK
    assert rad_resp.data['pagination']['total_results'] == 1
    assert len(rad_resp.data['results']) == 1
    assert rad_resp.data['results'][0]['id'] == str(ws_near.id)

    # 2. eligible_fi_partners_queryset filters market in SQL
    from apps.search.policy import evaluate_search_policy

    fi_gb = FinanceInsurancePartner.objects.create(
        name='UK Auto Finance Ltd',
        partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
        contact_email='uk@finance.example',
        supported_countries=['GB'],
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
    )
    fi_in = FinanceInsurancePartner.objects.create(
        name='India Auto Finance Pvt',
        partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
        contact_email='in@finance.example',
        supported_countries=['IN'],
        is_active=True,
        approval_status=PartnerApprovalStatusChoices.APPROVED,
    )
    fi_policy = evaluate_search_policy(
        validated_data={'query': 'Finance', 'market_id': 'GB', 'category': 'FINANCE_INSURANCE'},
        user=None,
    )
    fi_ids = set(eligible_fi_partners_queryset(fi_policy).values_list('id', flat=True))
    assert fi_gb.id in fi_ids and fi_in.id not in fi_ids

    # Outbox consumer executes idempotently on previously emitted search event
    publish_pending_events(limit=50)
    assert ConsumedEvent.objects.filter(consumer='search_audit_metric_consumer').exists()

    # 3. DatabaseError during SearchIntentLog.objects.create degrades gracefully instead of 500
    monkeypatch.setattr(SearchIntentLog.objects, 'create', lambda **_kw: (_ for _ in ()).throw(DatabaseError('Intent log DB failure')))
    deg_resp = api_client.post(ENDPOINT, {'query': 'Radius Garage', 'market_id': 'GB', 'category': 'WORKSHOPS'}, format='json')
    assert deg_resp.status_code == status.HTTP_200_OK
    assert deg_resp.data['stage'] == 'DEGRADED'
    assert deg_resp.data['degraded'] is True

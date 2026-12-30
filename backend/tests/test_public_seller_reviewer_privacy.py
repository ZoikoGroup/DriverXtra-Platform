"""Regression tests ensuring public seller and reviewer APIs never leak email addresses."""

from decimal import Decimal
import json
import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import PartCategory, VehicleMake, VehicleModel
from apps.garage.models import GarageVehicle
from apps.identity.models import RoleChoices, User
from apps.marketplace.models import (
    ListingStatusChoices,
    Order,
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    ProductReview,
    ReviewStatusChoices,
    SellerReview,
    SparePartListing,
    VehicleListing,
)
from apps.organisations.models import Organisation, OrganisationTypeChoices
from apps.workshops.models import QuotationStatusChoices, WorkOrder, WorkshopBooking, WorkshopProfile, WorkshopQuotation, WorkshopReview
from tests.quotation_states import advance_quotation

pytestmark = pytest.mark.django_db


def test_public_marketplace_and_reviewer_APIs_never_leak_emails():
    # Create users with BLANK names (where user.full_name falls back to user.email)
    # and another user whose first_name itself looks like an email address.
    seller_blank = User.objects.create_user(
        email='secret.seller@private-domain.example',
        password='StrongPassword123!',
        first_name='',
        last_name='',
        is_email_verified=True,
    )
    seller_blank.add_role(RoleChoices.SELLER)

    buyer_blank = User.objects.create_user(
        email='secret.buyer@private-domain.example',
        password='StrongPassword123!',
        first_name='',
        last_name='',
        is_email_verified=True,
    )
    buyer_blank.add_role(RoleChoices.BUYER)

    buyer_email_name = User.objects.create_user(
        email='other.buyer@private-domain.example',
        password='StrongPassword123!',
        first_name='leak.attempt@evil.example',
        last_name='',
        is_email_verified=True,
    )
    buyer_email_name.add_role(RoleChoices.BUYER)

    make = VehicleMake.objects.create(name='PrivacyMake', is_active=True)
    model = VehicleModel.objects.create(make=make, name='PrivacyModel', year_start=2020, is_active=True)
    cat = PartCategory.objects.create(name='PrivacyParts', slug='privacyparts', is_active=True)

    vehicle = VehicleListing.objects.create(
        seller=seller_blank,
        make=make,
        model=model,
        year=2022,
        title='2022 PrivacyMake PrivacyModel',
        vin='PRIVACYVIN0000001',
        price=Decimal('15000.00'),
        currency='GBP',
        location_city='London',
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )
    part = SparePartListing.objects.create(
        seller=seller_blank,
        category=cat,
        name='Privacy Brake Pad',
        brand='Brembo',
        mpn='PRIV-001',
        price=Decimal('55.00'),
        currency='GBP',
        stock_quantity=4,
        status=ListingStatusChoices.APPROVED,
        is_active=True,
    )

    order = Order.objects.create(
        order_number='ORD-PRIV-001',
        buyer=buyer_blank,
        status=OrderStatusChoices.COMPLETED,
        payment_method=PaymentMethodChoices.ONLINE,
        payment_status=PaymentStatusChoices.PAID,
        currency='GBP',
        country_code='GB',
        subtotal_taxable_amount=Decimal('55.00'),
        total_tax_amount=Decimal('11.00'),
        total_amount=Decimal('66.00'),
    )
    order_item = OrderItem.objects.create(
        order=order,
        listing=part,
        title=part.name,
        brand=part.brand,
        mpn=part.mpn,
        unit_price=Decimal('55.00'),
        quantity=1,
        taxable_amount=Decimal('55.00'),
        tax_amount=Decimal('11.00'),
        total_amount=Decimal('66.00'),
    )
    ProductReview.objects.create(
        order=order,
        order_item=order_item,
        listing=part,
        buyer=buyer_blank,
        seller=seller_blank,
        rating=5,
        title='Great pad',
        comment='Works reliably and quietly.',
        status=ReviewStatusChoices.APPROVED,
        is_verified_purchase=True,
        seller_reply='Thank you for your feedback!',
        seller_reply_at=timezone.now(),
        seller_replied_by=seller_blank,
    )
    SellerReview.objects.create(
        order=order,
        buyer=buyer_email_name,
        seller=seller_blank,
        rating=5,
        comment='Fast dispatch from seller.',
        status=ReviewStatusChoices.APPROVED,
        is_verified_purchase=True,
        seller_reply='Appreciate your business!',
        seller_reply_at=timezone.now(),
        seller_replied_by=seller_blank,
    )

    ws_owner = User.objects.create_user(
        email='ws.owner@private-domain.example',
        password='StrongPassword123!',
        first_name='',
        last_name='',
        is_email_verified=True,
    )
    ws_org = Organisation.objects.create(
        name='Safe Auto Care Ltd',
        type=OrganisationTypeChoices.WORKSHOP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=ws_owner,
    )
    workshop = WorkshopProfile.objects.create(
        organisation=ws_org,
        business_name='Safe Auto Care Ltd',
        city='Manchester',
        country='GB',
        currency='GBP',
        is_verified=True,
    )
    garage_vehicle = GarageVehicle.objects.create(
        user=buyer_blank,
        make='Ford',
        model='Focus',
        year=2020,
    )
    booking = WorkshopBooking.objects.create(
        booking_number='WB-PRIV-001',
        workshop=workshop,
        buyer=buyer_blank,
        vehicle=garage_vehicle,
        preferred_date=timezone.now().date(),
        status='CONFIRMED',
        vehicle_make='Ford',
        vehicle_model='Focus',
        vehicle_year=2020,
    )
    quotation = WorkshopQuotation.objects.create(
        booking=booking,
        subtotal_labour=Decimal('100.00'),
        tax_amount=Decimal('20.00'),
        total_amount=Decimal('120.00'),
    )
    advance_quotation(quotation, QuotationStatusChoices.ACCEPTED)
    wo = WorkOrder.objects.create(
        booking=booking,
        quotation=quotation,
        workshop=workshop,
        buyer=buyer_blank,
        vehicle=garage_vehicle,
        status='COMPLETED',
    )
    WorkshopReview.objects.create(
        workshop=workshop,
        booking=booking,
        work_order=wo,
        buyer=buyer_blank,
        rating=5,
        comment='Clean garage and timely handover.',
        status='APPROVED',
        is_verified_service=True,
        workshop_reply='Thanks!',
        workshop_reply_at=timezone.now(),
        workshop_replied_by=ws_owner,
    )

    anon_client = APIClient()
    sensitive_fragments = [
        'secret.seller@private-domain.example',
        'secret.buyer@private-domain.example',
        'leak.attempt@evil.example',
        'ws.owner@private-domain.example',
        'secret.seller',
        'secret.buyer',
        'ws.owner',
    ]

    public_urls = [
        '/api/v1/marketplace/browse/vehicles/',
        f'/api/v1/marketplace/browse/vehicles/{vehicle.id}/',
        '/api/v1/marketplace/browse/parts/',
        f'/api/v1/marketplace/browse/parts/{part.id}/',
        f'/api/v1/marketplace/browse/parts/{part.id}/reviews/',
        f'/api/v1/marketplace/sellers/{seller_blank.id}/reputation/',
        f'/api/v1/marketplace/seller-ratings/?seller_id={seller_blank.id}',
        f'/api/v1/workshops/{workshop.id}/reviews/',
    ]
    for url in public_urls:
        res = anon_client.get(url)
        assert res.status_code == status.HTTP_200_OK, f"GET {url} failed with {res.status_code}"
        serialized = res.content.decode('utf-8')
        for leak in sensitive_fragments:
            assert leak not in serialized, f"Email fragment '{leak}' leaked on public endpoint {url}: {serialized}"

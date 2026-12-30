import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from rest_framework import status
from rest_framework.test import APIClient

from apps.garage.models import GarageVehicle
from apps.garage.services import VehicleServiceHistoryService
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.workshops.models import (
    BookingStatusChoices,
    DepositStatusChoices,
    QuotationStatusChoices,
    WorkOrder,
    WorkOrderInvoice,
    WorkOrderPayment,
    WorkOrderPaymentStatusChoices,
    WorkOrderPaymentTypeChoices,
    WorkOrderSettlementStatusChoices,
    WorkOrderStatusChoices,
    WorkshopBooking,
    WorkshopProfile,
    WorkshopQuotation,
    WorkshopServiceCategory,
)
from apps.workshops.services import WorkOrderService
from apps.workshops.settlement_service import WorkOrderSettlementService
from tests.quotation_states import make_quotation


def _create_user(email: str, first_name: str, last_name: str, roles=None) -> User:
    user = User.objects.create_user(
        email=email,
        password="Password123!",
        first_name=first_name,
        last_name=last_name,
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    for role in roles or [RoleChoices.BUYER]:
        user.add_role(role)
    return user


def _setup_workshop(country: str, currency: str, city: str, jurisdiction: str):
    suffix = uuid.uuid4().hex[:6]
    owner = _create_user(
        f"owner_{country.lower()}_{suffix}@ws.test",
        "Workshop",
        "Owner",
        [RoleChoices.WORKSHOP],
    )
    tech = _create_user(
        f"tech_{country.lower()}_{suffix}@ws.test",
        "Senior",
        "Technician",
        [RoleChoices.WORKSHOP],
    )
    buyer = _create_user(
        f"buyer_{country.lower()}_{suffix}@buyer.test",
        "Customer",
        "Buyer",
        [RoleChoices.BUYER],
    )
    org = Organisation.objects.create(
        name=f"{city} Auto Works {suffix}",
        type=OrganisationTypeChoices.WORKSHOP,
        country=country,
        jurisdiction=jurisdiction,
        created_by=owner,
    )
    org.add_member(owner, role=OrganisationRoleChoices.OWNER)
    org.add_member(tech, role=OrganisationRoleChoices.TECHNICIAN)
    profile = WorkshopProfile.objects.create(
        organisation=org,
        business_name=org.name,
        slug=f"{country.lower()}-ws-{suffix}",
        city=city,
        country=country,
        currency=currency,
        bay_capacity=4,
        is_tax_registered=True,
        can_collect_tax=True,
        default_tax_rate_percent=Decimal("18.00") if country == "IN" else Decimal("20.00"),
        is_verified=True,
        is_accepting_bookings=True,
    )
    category = WorkshopServiceCategory.objects.create(
        name=f"General Service {suffix}",
        slug=f"general-service-{suffix}",
    )
    vehicle = GarageVehicle.objects.create(
        user=buyer,
        make="Tata" if country == "IN" else "Jaguar",
        model="Harrier" if country == "IN" else "XE",
        year=2023,
        registration_plate="KA01AB1234" if country == "IN" else "GB23JAG",
        vin=f"VIN{suffix.upper()}00000000",
        odometer_unit="km" if country == "IN" else "mi",
    )
    return {
        "owner": owner,
        "tech": tech,
        "buyer": buyer,
        "org": org,
        "profile": profile,
        "category": category,
        "vehicle": vehicle,
    }


@pytest.mark.django_db
def test_indian_and_uk_workshop_services_reject_unsupported_and_mismatched_currency():
    in_env = _setup_workshop("IN", "INR", "Bengaluru", "IN-KA")
    gb_env = _setup_workshop("GB", "GBP", "Bristol", "GB-ENG")

    in_client = APIClient()
    in_client.force_authenticate(user=in_env["owner"])

    # Omitting currency derives INR from Indian workshop organisation
    ok_in = in_client.post(
        "/api/v1/workshops/manage/services/",
        {
            "category_id": str(in_env["category"].id),
            "name": "Periodic GST Inspection",
            "estimated_duration_minutes": 60,
            "base_price": "2500.00",
        },
        format="json",
    )
    assert ok_in.status_code == status.HTTP_201_CREATED
    assert ok_in.data["currency"] == "INR"

    # Unsupported currency is rejected
    bad_unsupported = in_client.post(
        "/api/v1/workshops/manage/services/",
        {
            "category_id": str(in_env["category"].id),
            "name": "Unsupported USD Service",
            "estimated_duration_minutes": 60,
            "base_price": "100.00",
            "currency": "USD",
        },
        format="json",
    )
    assert bad_unsupported.status_code == status.HTTP_400_BAD_REQUEST

    # Mismatched UK currency rejected on Indian workshop
    bad_mismatch = in_client.post(
        "/api/v1/workshops/manage/services/",
        {
            "category_id": str(in_env["category"].id),
            "name": "Mismatched GBP Service",
            "estimated_duration_minutes": 60,
            "base_price": "100.00",
            "currency": "GBP",
        },
        format="json",
    )
    assert bad_mismatch.status_code == status.HTTP_400_BAD_REQUEST

    # UK workshop creates GBP service cleanly
    gb_client = APIClient()
    gb_client.force_authenticate(user=gb_env["owner"])
    ok_gb = gb_client.post(
        "/api/v1/workshops/manage/services/",
        {
            "category_id": str(gb_env["category"].id),
            "name": "MOT & Brake Check",
            "estimated_duration_minutes": 60,
            "base_price": "180.00",
        },
        format="json",
    )
    assert ok_gb.status_code == status.HTTP_201_CREATED
    assert ok_gb.data["currency"] == "GBP"


@pytest.mark.django_db
def test_workshop_profile_exposes_organisation_region_and_rejects_country_currency_mismatch():
    in_env = _setup_workshop("IN", "INR", "Hyderabad", "IN-TG")
    client = APIClient()
    client.force_authenticate(user=in_env["owner"])

    res = client.get("/api/v1/workshops/manage/profile/")
    assert res.status_code == status.HTTP_200_OK
    data = res.data
    assert data["organisation_country"] == "IN"
    assert data["organisation_currency"] == "INR"
    assert data["default_odometer_unit"] == "km"
    assert data["country"] == "IN"
    assert data["currency"] == "INR"

    # Attempt to switch currency to GBP without matching organisation
    patch_curr = client.patch(
        "/api/v1/workshops/manage/profile/",
        {"currency": "GBP"},
        format="json",
    )
    assert patch_curr.status_code == status.HTTP_400_BAD_REQUEST

    # Attempt to switch profile country to GB on IN organisation
    patch_country = client.patch(
        "/api/v1/workshops/manage/profile/",
        {"country": "GB", "currency": "GBP"},
        format="json",
    )
    assert patch_country.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_settlement_overview_separates_historical_inr_and_gbp_totals_without_merging():
    env = _setup_workshop("IN", "INR", "Pune", "IN-MH")

    # Booking 1: Indian INR work order (20000 INR total, 5000 deposit, 15000 final)
    b_in = WorkshopBooking.objects.create(
        booking_number=f"WB-IN-{uuid.uuid4().hex[:5].upper()}",
        workshop=env["profile"],
        buyer=env["buyer"],
        vehicle=env["vehicle"],
        preferred_date=date.today(),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_in = make_quotation(
        quotation_number=f"QTN-IN-{uuid.uuid4().hex[:5].upper()}",
        booking=b_in,
        subtotal_labour=Decimal("16949.15"),
        tax_amount=Decimal("3050.85"),
        total_amount=Decimal("20000.00"),
        currency="INR",
        requires_deposit=True,
        deposit_amount=Decimal("5000.00"),
        deposit_status=DepositStatusChoices.PAID,
        deposit_transaction_id="pay_in_dep_1",
        status=QuotationStatusChoices.ACCEPTED,
    )
    wo_in = WorkOrder.objects.create(
        work_order_number=f"WO-IN-{uuid.uuid4().hex[:5].upper()}",
        booking=b_in,
        quotation=q_in,
        workshop=env["profile"],
        buyer=env["buyer"],
        vehicle=env["vehicle"],
        vehicle_make="Tata",
        vehicle_model="Harrier",
        vehicle_year=2023,
        vehicle_registration_plate="KA01AB1234",
        vehicle_vin="MAT12345678901234",
        status=WorkOrderStatusChoices.COMPLETED,
        settlement_status=WorkOrderSettlementStatusChoices.FULLY_PAID,
        odometer_unit="km",
    )
    WorkOrderPayment.objects.create(
        work_order=wo_in,
        payment_number=f"WOP-IN-{uuid.uuid4().hex[:5].upper()}",
        payment_type=WorkOrderPaymentTypeChoices.FINAL,
        amount=Decimal("15000.00"),
        currency="INR",
        provider="RAZORPAY",
        status=WorkOrderPaymentStatusChoices.SUCCESS,
        provider_payment_id="pay_in_fin_1",
        created_by=env["buyer"],
    )
    inv_in = WorkOrderSettlementService.generate_or_update_invoice(wo_in)
    assert inv_in.currency == "INR"

    # Booking 2: Legacy/historical GBP work order preserved on the same workshop
    # (created when the workshop was temporarily operating in GB/GBP)
    WorkshopProfile.objects.filter(id=env["profile"].id).update(country="GB", currency="GBP")
    env["profile"].refresh_from_db()
    b_gb = WorkshopBooking.objects.create(
        booking_number=f"WB-GB-{uuid.uuid4().hex[:5].upper()}",
        workshop=env["profile"],
        buyer=env["buyer"],
        vehicle=env["vehicle"],
        preferred_date=date.today() + timedelta(days=1),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_gb = make_quotation(
        quotation_number=f"QTN-GB-{uuid.uuid4().hex[:5].upper()}",
        booking=b_gb,
        subtotal_labour=Decimal("400.00"),
        tax_amount=Decimal("80.00"),
        total_amount=Decimal("480.00"),
        currency="GBP",
        requires_deposit=True,
        deposit_amount=Decimal("100.00"),
        deposit_status=DepositStatusChoices.PAID,
        deposit_transaction_id="pi_gb_dep_1",
        status=QuotationStatusChoices.ACCEPTED,
    )
    WorkshopProfile.objects.filter(id=env["profile"].id).update(country="IN", currency="INR")
    env["profile"].refresh_from_db()
    wo_gb = WorkOrder.objects.create(
        work_order_number=f"WO-GB-{uuid.uuid4().hex[:5].upper()}",
        booking=b_gb,
        quotation=q_gb,
        workshop=env["profile"],
        buyer=env["buyer"],
        vehicle=env["vehicle"],
        vehicle_make="Jaguar",
        vehicle_model="XE",
        vehicle_year=2023,
        vehicle_registration_plate="GB23JAG",
        vehicle_vin="SAJ12345678901234",
        status=WorkOrderStatusChoices.IN_PROGRESS,
        settlement_status=WorkOrderSettlementStatusChoices.PARTIALLY_PAID,
        odometer_unit="mi",
    )
    inv_gb = WorkOrderSettlementService.generate_or_update_invoice(wo_gb)
    assert inv_gb.currency == "GBP"

    client = APIClient()
    client.force_authenticate(user=env["owner"])
    res = client.get("/api/v1/workshops/manage/settlements/")
    assert res.status_code == status.HTTP_200_OK

    summary = res.data["summary"]
    assert summary["has_mixed_currencies"] is True
    assert summary["currency"] == "MIXED"
    assert summary["total_work_order_value"] is None
    assert summary["total_amount_collected"] is None
    assert summary["total_work_orders"] == 2

    by_currency = {item["currency"]: item for item in summary["totals_by_currency"]}
    assert set(by_currency.keys()) == {"INR", "GBP"}
    assert by_currency["INR"]["total_work_order_value"] == "20000.00"
    assert by_currency["INR"]["advance_deposits_received"] == "5000.00"
    assert by_currency["INR"]["final_payments_received"] == "15000.00"
    assert by_currency["INR"]["total_amount_collected"] == "20000.00"
    assert by_currency["GBP"]["total_work_order_value"] == "480.00"
    assert by_currency["GBP"]["advance_deposits_received"] == "100.00"
    assert by_currency["GBP"]["outstanding_customer_balance"] == "380.00"

    # Invoices preserve original currency independently
    inv_res = client.get("/api/v1/workshops/manage/invoices/")
    assert inv_res.status_code == status.HTTP_200_OK
    invoice_currencies = {row["work_order_number"]: row["currency"] for row in inv_res.data["results"]}
    assert invoice_currencies[wo_in.work_order_number] == "INR"
    assert invoice_currencies[wo_gb.work_order_number] == "GBP"


@pytest.mark.django_db
def test_work_order_and_service_history_derive_km_vs_mi_and_preserve_technician_flow():
    in_env = _setup_workshop("IN", "INR", "Chennai", "IN-TN")
    gb_env = _setup_workshop("GB", "GBP", "Leeds", "GB-ENG")

    # Booking with blank odometer_unit (legacy/missing unit) falls back to km in India
    blank_vehicle = GarageVehicle.objects.create(
        user=in_env["buyer"],
        make="Mahindra",
        model="XUV700",
        year=2024,
        registration_plate="TN09CD4321",
        vin="MA170000000000001",
        odometer_unit="km",
    )
    GarageVehicle.objects.filter(id=blank_vehicle.id).update(odometer_unit="")
    blank_vehicle.refresh_from_db()
    b_walkin = WorkshopBooking.objects.create(
        booking_number=f"WB-WLK-{uuid.uuid4().hex[:5].upper()}",
        workshop=in_env["profile"],
        buyer=in_env["buyer"],
        vehicle=blank_vehicle,
        vehicle_make="Mahindra",
        vehicle_model="XUV700",
        vehicle_year=2024,
        vehicle_registration_plate="TN09CD4321",
        vehicle_vin="MA170000000000001",
        current_odometer=12500,
        preferred_date=date.today(),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_walkin = make_quotation(
        quotation_number=f"QTN-WLK-{uuid.uuid4().hex[:5].upper()}",
        booking=b_walkin,
        subtotal_labour=Decimal("3000.00"),
        tax_amount=Decimal("540.00"),
        total_amount=Decimal("3540.00"),
        currency="INR",
        requires_deposit=False,
        status=QuotationStatusChoices.ACCEPTED,
    )
    wo_walkin = WorkOrderService.create_work_order_for_booking(b_walkin, q_walkin, in_env["owner"])
    assert wo_walkin.odometer_unit == "km"

    # Indian booking with vehicle -> km & INR
    b_in = WorkshopBooking.objects.create(
        booking_number=f"WB-KM-{uuid.uuid4().hex[:5].upper()}",
        workshop=in_env["profile"],
        buyer=in_env["buyer"],
        vehicle=in_env["vehicle"],
        vehicle_make="Tata",
        vehicle_model="Harrier",
        vehicle_year=2023,
        vehicle_registration_plate="TN01AB9999",
        vehicle_vin="MAT99999999999999",
        current_odometer=42000,
        preferred_date=date.today(),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_in = make_quotation(
        quotation_number=f"QTN-KM-{uuid.uuid4().hex[:5].upper()}",
        booking=b_in,
        subtotal_labour=Decimal("5000.00"),
        tax_amount=Decimal("900.00"),
        total_amount=Decimal("5900.00"),
        currency="INR",
        requires_deposit=False,
        status=QuotationStatusChoices.ACCEPTED,
    )
    wo_in = WorkOrderService.create_work_order_for_booking(b_in, q_in, in_env["owner"])
    assert wo_in.odometer_unit == "km"

    # Assign active Indian technician and check technician API regional fields
    wo_in = WorkOrderService.assign_technician(wo_in, in_env["tech"], in_env["owner"])
    assert wo_in.lead_technician_id == in_env["tech"].id

    tech_client = APIClient()
    tech_client.force_authenticate(user=in_env["tech"])
    tech_res = tech_client.get("/api/v1/workshops/technician/work-orders/")
    assert tech_res.status_code == status.HTTP_200_OK
    items = tech_res.data["results"] if "results" in tech_res.data else tech_res.data["data"]
    matched = [item for item in items if item["id"] == str(wo_in.id)][0]
    assert matched["workshop_country"] == "IN"
    assert matched["odometer_unit"] == "km"

    # Management work-order list exposes quotation_currency, currency, and workshop_country
    owner_client = APIClient()
    owner_client.force_authenticate(user=in_env["owner"])
    wo_list_res = owner_client.get("/api/v1/workshops/manage/work-orders/")
    assert wo_list_res.status_code == status.HTTP_200_OK
    wo_rows = wo_list_res.data["results"] if "results" in wo_list_res.data else wo_list_res.data
    wo_row = [row for row in wo_rows if row["id"] == str(wo_in.id)][0]
    assert wo_row["workshop_country"] == "IN"
    assert wo_row["quotation_currency"] == "INR"
    assert wo_row["currency"] == "INR"

    wo_detail_res = owner_client.get(f"/api/v1/workshops/manage/work-orders/{wo_in.id}/")
    assert wo_detail_res.status_code == status.HTTP_200_OK
    assert wo_detail_res.data["odometer_unit"] == "km"
    assert wo_detail_res.data["workshop_country"] == "IN"

    # Complete Indian WorkOrder and generate service history record
    wo_in.status = WorkOrderStatusChoices.COMPLETED
    wo_in.save(update_fields=["status"])
    record_in = VehicleServiceHistoryService.create_verified_record_for_work_order(wo_in, in_env["owner"])
    assert record_in.odometer_unit == "km"
    assert record_in.currency == "INR"

    # UK booking without explicit odometer_unit -> mi & GBP
    b_gb = WorkshopBooking.objects.create(
        booking_number=f"WB-MI-{uuid.uuid4().hex[:5].upper()}",
        workshop=gb_env["profile"],
        buyer=gb_env["buyer"],
        vehicle=gb_env["vehicle"],
        vehicle_make="Jaguar",
        vehicle_model="XE",
        vehicle_year=2023,
        vehicle_registration_plate="GB23MI",
        vehicle_vin="SAJ99999999999999",
        current_odometer=31500,
        preferred_date=date.today(),
        status=BookingStatusChoices.ACCEPTED,
    )
    q_gb = make_quotation(
        quotation_number=f"QTN-MI-{uuid.uuid4().hex[:5].upper()}",
        booking=b_gb,
        subtotal_labour=Decimal("300.00"),
        tax_amount=Decimal("60.00"),
        total_amount=Decimal("360.00"),
        currency="GBP",
        requires_deposit=False,
        status=QuotationStatusChoices.ACCEPTED,
    )
    wo_gb = WorkOrderService.create_work_order_for_booking(b_gb, q_gb, gb_env["owner"])
    assert wo_gb.odometer_unit == "mi"

    wo_gb.status = WorkOrderStatusChoices.COMPLETED
    wo_gb.save(update_fields=["status"])
    record_gb = VehicleServiceHistoryService.create_verified_record_for_work_order(wo_gb, gb_env["owner"])
    assert record_gb.odometer_unit == "mi"
    assert record_gb.currency == "GBP"

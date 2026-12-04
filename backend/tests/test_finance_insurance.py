"""Test suite for Phase 7: Finance & Insurance Enquiry Management & Partner Referral Workflow.

Covers:
1. Buyer submits vehicle finance enquiry (validation, numbering, activity logging, audit trail).
2. Prevention of duplicate active finance enquiries for the same vehicle.
3. Buyer submits vehicle insurance quote enquiry.
4. Prevention of duplicate active insurance enquiries for the same vehicle.
5. Buyer cancellation permissions and status lifecycle constraints.
6. Multi-tenant ownership isolation (buyers cannot view or cancel other buyers' enquiries).
7. Partner directory management (creation, update, active/disabled toggling).
8. Prevention of assigning disabled partners to referrals.
9. Partner capability type mismatch validation (insurance-only partner cannot receive finance enquiry).
10. Staff enquiry assignment and reassignment workflow.
11. Referral dispatch to assigned partner.
12. Recording partner quote decisions and responses.
13. Security: buyer views strictly hide internal staff notes and staff assigner identities.
14. Staff view displays full internal notes and activity audit timeline.
15. Staff F&I metrics overview aggregation.
"""

from decimal import Decimal
import pytest
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import VehicleMake, VehicleModel
from apps.identity.models import (
    AccountStatusChoices,
    RoleChoices,
    StaffProfile,
    StaffRole,
    StaffRoleChoices,
    User,
)
from apps.marketplace.models import (
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    EmploymentStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    InsuranceTypeChoices,
    ListingStatusChoices,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
    VehicleUsageChoices,
)
from apps.marketplace.finance_insurance_service import FinanceInsuranceService
from apps.organisations.models import (
    Organisation,
    OrganisationTypeChoices,
)


@pytest.fixture
def test_setup(db):
    """Setup base users, organization, and vehicle listing."""
    buyer = User.objects.create_user(
        email="buyer_fi@driverxtra.local",
        password="TestPassword123!",
        first_name="Alice",
        last_name="Buyer",
        status=AccountStatusChoices.ACTIVE,
    )
    buyer.add_role(RoleChoices.BUYER)

    other_buyer = User.objects.create_user(
        email="other_buyer_fi@driverxtra.local",
        password="TestPassword123!",
        first_name="Bob",
        last_name="Other",
        status=AccountStatusChoices.ACTIVE,
    )
    other_buyer.add_role(RoleChoices.BUYER)

    seller = User.objects.create_user(
        email="seller_fi@driverxtra.local",
        password="TestPassword123!",
        first_name="Sam",
        last_name="Seller",
        status=AccountStatusChoices.ACTIVE,
    )
    seller.add_role(RoleChoices.SELLER)

    staff_user = User.objects.create_user(
        email="staff_fi@driverxtra.local",
        password="TestPassword123!",
        first_name="Fiona",
        last_name="Finance",
        status=AccountStatusChoices.ACTIVE,
        is_staff=True,
    )
    staff_user.add_role(RoleChoices.STAFF)
    staff_role, _ = StaffRole.objects.get_or_create(
        code=StaffRoleChoices.FINANCE_OFFICER,
        defaults={'name': 'Finance Officer'},
    )
    StaffProfile.objects.get_or_create(
        user=staff_user,
        defaults={'staff_role': staff_role},
    )

    org = Organisation.objects.create(
        name="Premier Prestige Cars Ltd",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="GB",
        jurisdiction="GB-ENG",
        created_by=seller,
        is_active=True,
    )

    make = VehicleMake.objects.create(name="BMW")
    model = VehicleModel.objects.create(make=make, name="M3 Competition", year_start=2021)
    listing = VehicleListing.objects.create(
        seller=seller,
        organisation=org,
        title="2023 BMW M3 Competition xDrive",
        make=make,
        model=model,
        year=2023,
        price=Decimal("68500.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        mileage=8500,
        vin="WBA00000000TEST01",
    )

    # Pre-create test partners
    finance_partner = FinanceInsurancePartner.objects.create(
        name="Apex Auto Capital Finance Ltd",
        partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
        contact_name="James Miller",
        contact_email="james@apexcapital.co.uk",
        contact_phone="+442079460111",
        website="https://apexcapital.co.uk",
        supported_countries=["GB"],
        supported_products=["HP", "PCP", "PERSONAL_LOAN"],
        is_active=True,
        created_by=staff_user,
    )
    insurance_partner = FinanceInsurancePartner.objects.create(
        name="Guardian Motor Shield Insurance",
        partner_type=FinanceInsurancePartnerTypeChoices.INSURANCE,
        contact_name="Sarah Jenkins",
        contact_email="sarah@guardianshield.co.uk",
        contact_phone="+442079460222",
        website="https://guardianshield.co.uk",
        supported_countries=["GB"],
        supported_products=["COMPREHENSIVE", "THIRD_PARTY", "GAP"],
        is_active=True,
        created_by=staff_user,
    )
    disabled_partner = FinanceInsurancePartner.objects.create(
        name="Defunct Finance Corp",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        contact_name="Defunct Admin",
        contact_email="admin@defunct.co.uk",
        is_active=False,
        created_by=staff_user,
    )

    buyer_client = APIClient()
    buyer_client.force_authenticate(user=buyer)

    other_buyer_client = APIClient()
    other_buyer_client.force_authenticate(user=other_buyer)

    staff_client = APIClient()
    staff_client.force_authenticate(user=staff_user)

    return {
        'buyer': buyer,
        'other_buyer': other_buyer,
        'seller': seller,
        'staff_user': staff_user,
        'listing': listing,
        'finance_partner': finance_partner,
        'insurance_partner': insurance_partner,
        'disabled_partner': disabled_partner,
        'buyer_client': buyer_client,
        'other_buyer_client': other_buyer_client,
        'staff_client': staff_client,
    }


# =============================================================================
# Buyer Finance Enquiry Tests
# =============================================================================

def test_buyer_submits_finance_enquiry_success(test_setup):
    """Buyer submits a valid vehicle finance enquiry."""
    client = test_setup['buyer_client']
    listing = test_setup['listing']

    payload = {
        'listing_id': str(listing.id),
        'requested_loan_amount': '50000.00',
        'loan_tenure_months': 48,
        'down_payment_amount': '18500.00',
        'employment_status': EmploymentStatusChoices.FULL_TIME,
        'annual_income_range': '£75,000 - £100,000',
        'buyer_notes': 'Looking for PCP option with 10k annual miles.',
        'buyer_phone': '+447911123456',
    }

    res = client.post('/api/v1/marketplace/finance-enquiries/', data=payload, format='json')
    assert res.status_code == status.HTTP_201_CREATED
    data = res.json()

    assert data['enquiry_number'].startswith('DX-FIN-')
    assert data['status'] == EnquiryStatusChoices.SUBMITTED
    assert Decimal(data['requested_loan_amount']) == Decimal('50000.00')
    assert data['loan_tenure_months'] == 48
    assert Decimal(data['down_payment_amount']) == Decimal('18500.00')
    assert data['listing']['title'] == listing.title
    assert 'staff_internal_notes' not in data

    # Verify activity record
    enquiry = VehicleFinanceEnquiry.objects.get(id=data['id'])
    assert enquiry.activities.count() == 1
    act = enquiry.activities.first()
    assert act.activity_type == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED
    assert act.to_status == EnquiryStatusChoices.SUBMITTED


def test_duplicate_active_finance_enquiry_prevented(test_setup):
    """Submitting a second finance enquiry for the same vehicle while one is open is rejected."""
    client = test_setup['buyer_client']
    listing = test_setup['listing']

    payload = {
        'listing_id': str(listing.id),
        'requested_loan_amount': '40000.00',
        'loan_tenure_months': 36,
        'down_payment_amount': '10000.00',
    }

    res1 = client.post('/api/v1/marketplace/finance-enquiries/', data=payload, format='json')
    assert res1.status_code == status.HTTP_201_CREATED

    # Attempt duplicate
    res2 = client.post('/api/v1/marketplace/finance-enquiries/', data=payload, format='json')
    assert res2.status_code == status.HTTP_400_BAD_REQUEST
    assert "already have an active finance enquiry" in str(res2.json())


def test_buyer_finance_enquiry_validation_invalid_amounts(test_setup):
    """Validation rejects negative down payment, zero loan, or out-of-range tenure."""
    client = test_setup['buyer_client']
    listing = test_setup['listing']

    # Loan <= 0
    res = client.post('/api/v1/marketplace/finance-enquiries/', data={
        'listing_id': str(listing.id),
        'requested_loan_amount': '0.00',
        'loan_tenure_months': 36,
    }, format='json')
    assert res.status_code == status.HTTP_400_BAD_REQUEST

    # Tenure < 6
    res2 = client.post('/api/v1/marketplace/finance-enquiries/', data={
        'listing_id': str(listing.id),
        'requested_loan_amount': '20000.00',
        'loan_tenure_months': 3,
    }, format='json')
    assert res2.status_code == status.HTTP_400_BAD_REQUEST


# =============================================================================
# Buyer Insurance Enquiry Tests
# =============================================================================

def test_buyer_submits_insurance_enquiry_success(test_setup):
    """Buyer submits an insurance quote enquiry."""
    client = test_setup['buyer_client']
    listing = test_setup['listing']

    payload = {
        'listing_id': str(listing.id),
        'insurance_type': InsuranceTypeChoices.COMPREHENSIVE,
        'vehicle_usage': VehicleUsageChoices.PERSONAL,
        'estimated_annual_mileage': 12000,
        'coverage_start_date': str(timezone.now().date()),
        'driver_license_years': 8,
        'no_claims_bonus_years': 5,
        'buyer_notes': 'Parked on private driveway overnight.',
        'buyer_phone': '+447911123456',
    }

    res = client.post('/api/v1/marketplace/insurance-enquiries/', data=payload, format='json')
    assert res.status_code == status.HTTP_201_CREATED
    data = res.json()

    assert data['enquiry_number'].startswith('DX-INS-')
    assert data['status'] == EnquiryStatusChoices.SUBMITTED
    assert data['insurance_type'] == InsuranceTypeChoices.COMPREHENSIVE
    assert data['estimated_annual_mileage'] == 12000
    assert 'staff_internal_notes' not in data

    enquiry = VehicleInsuranceEnquiry.objects.get(id=data['id'])
    assert enquiry.activities.count() == 1


def test_duplicate_active_insurance_enquiry_prevented(test_setup):
    """Submitting duplicate active insurance enquiry for the same vehicle is rejected."""
    client = test_setup['buyer_client']
    listing = test_setup['listing']

    payload = {
        'listing_id': str(listing.id),
        'insurance_type': InsuranceTypeChoices.COMPREHENSIVE,
    }

    res1 = client.post('/api/v1/marketplace/insurance-enquiries/', data=payload, format='json')
    assert res1.status_code == status.HTTP_201_CREATED

    res2 = client.post('/api/v1/marketplace/insurance-enquiries/', data=payload, format='json')
    assert res2.status_code == status.HTTP_400_BAD_REQUEST
    assert "already have an active insurance enquiry" in str(res2.json())


# =============================================================================
# Cancellation & Multi-Tenant Isolation Tests
# =============================================================================

def test_buyer_can_cancel_open_enquiry(test_setup):
    """Buyer can cancel their open enquiry with a stated reason."""
    client = test_setup['buyer_client']
    listing = test_setup['listing']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('45000.00'),
    )

    res = client.post(
        f'/api/v1/marketplace/finance-enquiries/{enquiry.id}/cancel/',
        data={'reason': 'Purchasing with cash instead.'},
        format='json',
    )
    assert res.status_code == status.HTTP_200_OK

    enquiry.refresh_from_db()
    assert enquiry.status == EnquiryStatusChoices.CANCELLED
    assert enquiry.cancellation_reason == 'Purchasing with cash instead.'
    assert enquiry.cancelled_at is not None


def test_cannot_cancel_already_completed_or_cancelled_enquiry(test_setup):
    """Completed or already cancelled enquiry cannot be cancelled again."""
    listing = test_setup['listing']
    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('45000.00'),
    )
    enquiry.status = EnquiryStatusChoices.COMPLETED
    enquiry.save()

    client = test_setup['buyer_client']
    res = client.post(
        f'/api/v1/marketplace/finance-enquiries/{enquiry.id}/cancel/',
        data={'reason': 'No longer needed.'},
        format='json',
    )
    assert res.status_code == status.HTTP_400_BAD_REQUEST
    assert "cannot be cancelled in status" in str(res.json())


def test_buyer_cannot_access_or_cancel_other_buyer_enquiry(test_setup):
    """Multi-tenant isolation: Buyer B cannot read or cancel Buyer A's enquiry."""
    listing = test_setup['listing']
    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('45000.00'),
    )

    other_client = test_setup['other_buyer_client']

    # Detail view attempt
    res_get = other_client.get(f'/api/v1/marketplace/finance-enquiries/{enquiry.id}/')
    assert res_get.status_code == status.HTTP_404_NOT_FOUND

    # Cancel attempt
    res_post = other_client.post(
        f'/api/v1/marketplace/finance-enquiries/{enquiry.id}/cancel/',
        data={'reason': 'Unauthorized cancel attempt.'},
        format='json',
    )
    assert res_post.status_code == status.HTTP_404_NOT_FOUND


# =============================================================================
# Partner Management Tests (Staff / Admin)
# =============================================================================

def test_partner_management_permissions_restricted(test_setup):
    """Regular buyers cannot create or modify partners."""
    buyer_client = test_setup['buyer_client']
    res = buyer_client.post('/api/v1/marketplace/admin/partners/', data={
        'name': 'Unauthorized Partner',
        'partner_type': 'FINANCE',
        'contact_email': 'hacker@partner.com',
    }, format='json')
    assert res.status_code == status.HTTP_403_FORBIDDEN


def test_staff_creates_and_updates_partner(test_setup):
    """Staff member successfully registers and configures a new partner."""
    staff_client = test_setup['staff_client']

    payload = {
        'name': 'Sterling Horizon Insurance Underwriters',
        'partner_type': FinanceInsurancePartnerTypeChoices.INSURANCE,
        'contact_name': 'David Ross',
        'contact_email': 'david@sterlinghorizon.co.uk',
        'contact_phone': '+442079460333',
        'website': 'https://sterlinghorizon.co.uk',
        'supported_countries': ['GB', 'IN'],
        'supported_products': ['COMPREHENSIVE', 'GAP'],
        'notes': 'Regulated provider authorized for Tier-1 underwriters.',
    }

    res = staff_client.post('/api/v1/marketplace/admin/partners/', data=payload, format='json')
    assert res.status_code == status.HTTP_201_CREATED
    partner_id = res.json()['id']

    # Update partner
    res_update = staff_client.patch(
        f'/api/v1/marketplace/admin/partners/{partner_id}/',
        data={'contact_name': 'David Ross (Senior Director)'},
        format='json',
    )
    assert res_update.status_code == status.HTTP_200_OK
    assert res_update.json()['contact_name'] == 'David Ross (Senior Director)'


def test_staff_toggles_partner_active_status(test_setup):
    """Staff can enable or disable a partner with an audit log reason."""
    staff_client = test_setup['staff_client']
    partner = test_setup['finance_partner']
    assert partner.is_active is True

    # Disable
    res = staff_client.post(
        f'/api/v1/marketplace/admin/partners/{partner.id}/toggle-status/',
        data={'is_active': False, 'reason': 'Annual regulatory audit in progress.'},
        format='json',
    )
    assert res.status_code == status.HTTP_200_OK
    assert res.json()['partner']['is_active'] is False

    partner.refresh_from_db()
    assert partner.is_active is False
    assert 'Annual regulatory audit in progress' in partner.notes


# =============================================================================
# Enquiry Assignment & Referral Lifecycle Tests
# =============================================================================

def test_staff_assigns_enquiry_to_partner(test_setup):
    """Staff assigns a submitted finance enquiry to an active finance partner."""
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    partner = test_setup['finance_partner']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('55000.00'),
    )

    res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/assign/',
        data={'partner_id': str(partner.id), 'notes': 'Matched for competitive 48-month PCP rate.'},
        format='json',
    )
    assert res.status_code == status.HTTP_200_OK
    data = res.json()
    assert data['enquiry']['status'] == EnquiryStatusChoices.ASSIGNED
    assert data['enquiry']['assigned_partner']['name'] == partner.name

    enquiry.refresh_from_db()
    assert enquiry.assigned_partner == partner
    assert enquiry.assigned_by == test_setup['staff_user']
    assert enquiry.assigned_at is not None


def test_cannot_assign_to_disabled_partner(test_setup):
    """Assigning to an inactive/disabled partner raises validation error."""
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    disabled = test_setup['disabled_partner']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('55000.00'),
    )

    res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/assign/',
        data={'partner_id': str(disabled.id)},
        format='json',
    )
    assert res.status_code == status.HTTP_400_BAD_REQUEST
    assert "Cannot assign referral to a disabled partner" in str(res.json())


def test_partner_capability_mismatch_rejected(test_setup):
    """Assigning an insurance-only partner to a finance enquiry is rejected."""
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    insurance_partner = test_setup['insurance_partner']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('55000.00'),
    )

    res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/assign/',
        data={'partner_id': str(insurance_partner.id)},
        format='json',
    )
    assert res.status_code == status.HTTP_400_BAD_REQUEST
    assert "insurance-only provider and cannot receive finance enquiries" in str(res.json())


def test_staff_refers_enquiry_to_partner(test_setup):
    """Staff refers enquiry after assignment, transitioning status to REFERRED."""
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    partner = test_setup['finance_partner']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('55000.00'),
    )
    FinanceInsuranceService.assign_partner(
        enquiry=enquiry,
        partner=partner,
        staff_user=test_setup['staff_user'],
    )

    res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/refer/',
        data={'notes': 'Application packet transmitted via partner secure portal.'},
        format='json',
    )
    assert res.status_code == status.HTTP_200_OK
    assert res.json()['enquiry']['status'] == EnquiryStatusChoices.REFERRED

    enquiry.refresh_from_db()
    assert enquiry.status == EnquiryStatusChoices.REFERRED
    assert enquiry.referred_at is not None
    assert "referred to our licensed partner" in enquiry.buyer_visible_remarks


def test_staff_records_partner_response_and_quote_decision(test_setup):
    """Staff records partner's quote offer or formal decision."""
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    partner = test_setup['finance_partner']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('50000.00'),
    )
    FinanceInsuranceService.assign_partner(
        enquiry=enquiry,
        partner=partner,
        staff_user=test_setup['staff_user'],
    )
    FinanceInsuranceService.refer_to_partner(
        enquiry=enquiry,
        staff_user=test_setup['staff_user'],
    )

    quote_details = {
        'approved_amount': '50000.00',
        'apr_percentage': '6.9',
        'monthly_repayment': '1192.45',
        'balloon_payment': '0.00',
        'term_months': 48,
        'partner_reference': 'APX-982734',
    }

    res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/update-status/',
        data={
            'new_status': EnquiryStatusChoices.APPROVED,
            'partner_quote_details': quote_details,
            'staff_internal_notes': 'Applicant credit file confirmed Tier-A rating.',
            'buyer_visible_remarks': 'Congratulations! Partner Apex Auto Capital has approved your financing proposal at 6.9% APR.',
        },
        format='json',
    )
    assert res.status_code == status.HTTP_200_OK

    enquiry.refresh_from_db()
    assert enquiry.status == EnquiryStatusChoices.APPROVED
    assert enquiry.partner_quote_details['apr_percentage'] == '6.9'
    assert 'Tier-A rating' in enquiry.staff_internal_notes
    assert 'approved your financing proposal' in enquiry.buyer_visible_remarks


def test_buyer_view_strictly_hides_staff_internal_notes(test_setup):
    """Confirm segregation: buyer API response strictly excludes internal staff notes."""
    listing = test_setup['listing']
    partner = test_setup['finance_partner']

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('40000.00'),
    )
    FinanceInsuranceService.assign_partner(
        enquiry=enquiry,
        partner=partner,
        staff_user=test_setup['staff_user'],
        notes='CONFIDENTIAL: Check adverse credit history on Experian file.',
    )

    buyer_client = test_setup['buyer_client']
    res = buyer_client.get(f'/api/v1/marketplace/finance-enquiries/{enquiry.id}/')
    assert res.status_code == status.HTTP_200_OK
    data = res.json()

    # Verify absence of confidential fields
    assert 'staff_internal_notes' not in data
    assert 'assigned_by_email' not in data
    assert 'CONFIDENTIAL' not in str(data)

    # But staff client CAN see it
    staff_client = test_setup['staff_client']
    res_staff = staff_client.get(f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/')
    assert res_staff.status_code == status.HTTP_200_OK
    assert 'CONFIDENTIAL' in res_staff.json()['staff_internal_notes']


def test_staff_fi_overview_metrics(test_setup):
    """Staff metrics endpoint reports correct counts and breakdown."""
    listing = test_setup['listing']

    # Create 1 finance and 1 insurance enquiry
    FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal('35000.00'),
    )
    FinanceInsuranceService.create_insurance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
    )

    staff_client = test_setup['staff_client']
    res = staff_client.get('/api/v1/marketplace/admin/fi/metrics/')
    assert res.status_code == status.HTTP_200_OK
    data = res.json()

    assert data['total_finance_enquiries'] >= 1
    assert data['total_insurance_enquiries'] >= 1
    assert data['total_active_partners'] >= 2
    assert data['total_pending_assignment'] >= 2


# =============================================================================
# Regression Tests: Employment Status, Currency & Amount Validation
# =============================================================================

@pytest.mark.parametrize(
    "employment_value,expected_label",
    [
        (EmploymentStatusChoices.FULL_TIME, "Employed (Full-Time)"),
        (EmploymentStatusChoices.PART_TIME, "Employed (Part-Time)"),
        (EmploymentStatusChoices.SELF_EMPLOYED, "Self-Employed / Business Owner"),
        (EmploymentStatusChoices.RETIRED, "Retired"),
        (EmploymentStatusChoices.OTHER, "Other"),
    ],
)
def test_finance_enquiry_all_supported_employment_statuses_and_visibility(
    test_setup, employment_value, expected_label
):
    """Every supported EmploymentStatusChoices value creates an enquiry visible to both buyer and admin."""
    buyer_client = test_setup['buyer_client']
    staff_client = test_setup['staff_client']
    seller = test_setup['seller']
    base_listing = test_setup['listing']

    vehicle = VehicleListing.objects.create(
        seller=seller,
        organisation=base_listing.organisation,
        title=f"2024 BMW Test ({employment_value})",
        make=base_listing.make,
        model=base_listing.model,
        year=2024,
        price=Decimal("45000.00"),
        currency="GBP",
        status=ListingStatusChoices.APPROVED,
        mileage=1200,
    )

    payload = {
        'listing_id': str(vehicle.id),
        'requested_loan_amount': '35000.00',
        'loan_tenure_months': 48,
        'down_payment_amount': '10000.00',
        'currency': 'GBP',
        'employment_status': employment_value,
        'annual_income_range': '£35,000 - £50,000',
        'buyer_phone': '+44 7700 900123',
        'buyer_notes': f'Finance test for {employment_value}',
    }

    res = buyer_client.post('/api/v1/marketplace/finance-enquiries/', data=payload, format='json')
    assert res.status_code == status.HTTP_201_CREATED
    created = res.json()
    assert created['employment_status'] == employment_value
    assert created['employment_status_display'] == expected_label
    assert created['currency'] == 'GBP'
    assert Decimal(created['listing']['price']) == Decimal('45000.00')
    assert Decimal(created['requested_loan_amount']) == Decimal('35000.00')
    assert Decimal(created['down_payment_amount']) == Decimal('10000.00')

    # Buyer can view the submitted enquiry
    buyer_list = buyer_client.get('/api/v1/marketplace/finance-enquiries/')
    assert buyer_list.status_code == status.HTTP_200_OK
    buyer_ids = [item['id'] for item in buyer_list.json()['results']]
    assert created['id'] in buyer_ids

    # Admin / staff sees the exact same enquiry in Finance Applications
    admin_list = staff_client.get('/api/v1/marketplace/admin/finance-enquiries/')
    assert admin_list.status_code == status.HTTP_200_OK
    admin_match = next((item for item in admin_list.json()['results'] if item['id'] == created['id']), None)
    assert admin_match is not None
    assert admin_match['employment_status'] == employment_value
    assert admin_match['employment_status_display'] == expected_label
    assert admin_match['annual_income_range'] == '£35,000 - £50,000'


@pytest.mark.parametrize("bad_status", ["EMPLOYED", "BUSINESS_OWNER", "CONTRACTOR", "INVALID"])
def test_finance_enquiry_rejects_invalid_employment_status(test_setup, bad_status):
    """Invalid employment_status values (including legacy 'EMPLOYED') fail cleanly with 400."""
    buyer_client = test_setup['buyer_client']
    listing = test_setup['listing']

    res = buyer_client.post(
        '/api/v1/marketplace/finance-enquiries/',
        data={
            'listing_id': str(listing.id),
            'requested_loan_amount': '30000.00',
            'loan_tenure_months': 36,
            'down_payment_amount': '5000.00',
            'employment_status': bad_status,
        },
        format='json',
    )
    assert res.status_code == status.HTTP_400_BAD_REQUEST
    body = res.json()
    fields = body.get('details', body)
    assert 'employment_status' in fields
    assert 'Please select a valid employment status' in str(fields['employment_status'])


def test_finance_enquiry_inr_currency_and_price_consistency_checks(test_setup):
    """Finance submission respects INR currency and rejects mismatched currencies or inconsistent amounts."""
    buyer_client = test_setup['buyer_client']
    seller = test_setup['seller']
    base_listing = test_setup['listing']

    inr_org = Organisation.objects.create(
        name="Mumbai Prestige Motors",
        type=OrganisationTypeChoices.DEALER_GROUP,
        country="IN",
        jurisdiction="IN-MH",
        created_by=seller,
        is_active=True,
    )
    inr_vehicle = VehicleListing.objects.create(
        seller=seller,
        organisation=inr_org,
        title="2024 BMW M340i xDrive India",
        make=base_listing.make,
        model=base_listing.model,
        year=2024,
        price=Decimal("7200000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        mileage=500,
    )

    # Mixed currency (GBP supplied for an INR listing) is rejected
    res_mixed = buyer_client.post(
        '/api/v1/marketplace/finance-enquiries/',
        data={
            'listing_id': str(inr_vehicle.id),
            'requested_loan_amount': '5000000.00',
            'down_payment_amount': '1000000.00',
            'currency': 'GBP',
            'employment_status': EmploymentStatusChoices.FULL_TIME,
        },
        format='json',
    )
    assert res_mixed.status_code == status.HTTP_400_BAD_REQUEST
    assert 'Currency mismatch' in str(res_mixed.json())

    # Loan + down payment exceeding listing price is rejected
    res_over = buyer_client.post(
        '/api/v1/marketplace/finance-enquiries/',
        data={
            'listing_id': str(inr_vehicle.id),
            'requested_loan_amount': '6500000.00',
            'down_payment_amount': '1500000.00',
            'currency': 'INR',
            'employment_status': EmploymentStatusChoices.SELF_EMPLOYED,
        },
        format='json',
    )
    assert res_over.status_code == status.HTTP_400_BAD_REQUEST
    assert 'cannot exceed the vehicle price' in str(res_over.json())

    # Invalid phone rejected
    res_phone = buyer_client.post(
        '/api/v1/marketplace/finance-enquiries/',
        data={
            'listing_id': str(inr_vehicle.id),
            'requested_loan_amount': '5000000.00',
            'down_payment_amount': '2200000.00',
            'currency': 'INR',
            'employment_status': EmploymentStatusChoices.PART_TIME,
            'buyer_phone': '123',
        },
        format='json',
    )
    assert res_phone.status_code == status.HTTP_400_BAD_REQUEST
    phone_body = res_phone.json()
    assert 'buyer_phone' in phone_body.get('details', phone_body)

    # Valid INR submission succeeds and records INR currency
    res_ok = buyer_client.post(
        '/api/v1/marketplace/finance-enquiries/',
        data={
            'listing_id': str(inr_vehicle.id),
            'requested_loan_amount': '5500000.00',
            'down_payment_amount': '1700000.00',
            'loan_tenure_months': 60,
            'currency': 'INR',
            'employment_status': EmploymentStatusChoices.SELF_EMPLOYED,
            'annual_income_range': '₹12,00,000 - ₹20,00,000',
            'buyer_phone': '+91 98765 43210',
        },
        format='json',
    )
    assert res_ok.status_code == status.HTTP_201_CREATED
    assert res_ok.json()['currency'] == 'INR'
    assert Decimal(res_ok.json()['requested_loan_amount']) == Decimal('5500000.00')


# =============================================================================
# Regression Tests: Admin Finance & Insurance Details & Activity History
# =============================================================================

def test_admin_finance_detail_activity_history_lifecycle_and_buyer_isolation(test_setup):
    """Admin Details payload normalizes activities across submit, assign, refer, status update, and blank optional fields."""
    buyer_client = test_setup['buyer_client']
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    partner = test_setup['finance_partner']

    # 1. Newly submitted finance enquiry
    create_res = buyer_client.post(
        '/api/v1/marketplace/finance-enquiries/',
        data={
            'listing_id': str(listing.id),
            'requested_loan_amount': '50000.00',
            'down_payment_amount': '18500.00',
            'loan_tenure_months': 48,
            'currency': 'GBP',
            'employment_status': EmploymentStatusChoices.FULL_TIME,
            'annual_income_range': '£50,000 - £80,000',
            'buyer_phone': '+44 7911 123456',
            'buyer_notes': 'Looking for flexible PCP terms.',
        },
        format='json',
    )
    assert create_res.status_code == status.HTTP_201_CREATED
    enquiry_id = create_res.json()['id']

    initial_detail = staff_client.get(f'/api/v1/marketplace/admin/finance-enquiries/{enquiry_id}/')
    assert initial_detail.status_code == status.HTTP_200_OK
    detail_data = initial_detail.json()
    assert len(detail_data['activities']) == 1
    first_act = detail_data['activities'][0]
    assert first_act['activity_type'] == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED
    assert first_act['action_type'] == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED
    assert first_act['to_status'] == EnquiryStatusChoices.SUBMITTED
    assert first_act['actor_email'] == test_setup['buyer'].email
    assert first_act['created_at']

    # 2. Assign + Refer + Update Status (multiple activity records)
    assign_res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry_id}/assign/',
        data={'partner_id': str(partner.id), 'notes': 'Assigned to specialist desk.'},
        format='json',
    )
    assert assign_res.status_code == status.HTTP_200_OK
    assert assign_res.json()['enquiry']['assigned_partner_name'] == partner.name

    refer_res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry_id}/refer/',
        data={'notes': 'Sent dossier to partner.'},
        format='json',
    )
    assert refer_res.status_code == status.HTTP_200_OK

    update_res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry_id}/update-status/',
        data={
            'new_status': EnquiryStatusChoices.PARTNER_RESPONDED,
            'partner_quote_details': {'apr_percent': '6.5', 'monthly_payment': '1050.00'},
            'staff_internal_notes': 'CONFIDENTIAL ADMIN NOTE: Verified payslips.',
            'buyer_visible_remarks': 'Partner responded with an indicative 6.5% APR quote.',
        },
        format='json',
    )
    assert update_res.status_code == status.HTTP_200_OK
    updated_payload = update_res.json()['enquiry']
    assert len(updated_payload['activities']) == 4
    assert updated_payload['activities'][0]['to_status'] == EnquiryStatusChoices.PARTNER_RESPONDED
    assert updated_payload['activities'][0]['activity_type'] == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED
    assert updated_payload['activities'][0]['action_type'] == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED

    # 3. Historical/incomplete activity record with missing optional fields
    enquiry_obj = VehicleFinanceEnquiry.objects.get(id=enquiry_id)
    EnquiryReferralActivity.objects.create(
        finance_enquiry=enquiry_obj,
        activity_type='',
        actor=None,
        from_status='',
        to_status='',
        partner=None,
        notes='',
        is_internal=True,
    )

    detail_with_partial = staff_client.get(f'/api/v1/marketplace/admin/finance-enquiries/{enquiry_id}/')
    assert detail_with_partial.status_code == status.HTTP_200_OK
    full_data = detail_with_partial.json()
    assert len(full_data['activities']) == 5
    partial_entry = next((a for a in full_data['activities'] if a['activity_type'] == ''), None)
    assert partial_entry is not None
    assert partial_entry['action_type'] == ''
    assert partial_entry['actor_email'] == ''
    assert partial_entry['actor_name'] == ''
    assert partial_entry['partner_name'] == ''

    # 4. Buyer endpoint continues to exclude staff_internal_notes and activities
    buyer_detail = buyer_client.get(f'/api/v1/marketplace/finance-enquiries/{enquiry_id}/')
    assert buyer_detail.status_code == status.HTTP_200_OK
    buyer_json = buyer_detail.json()
    assert 'staff_internal_notes' not in buyer_json
    assert 'CONFIDENTIAL ADMIN NOTE' not in str(buyer_json)
    assert 'activities' not in buyer_json


def test_admin_finance_detail_empty_activities_and_insurance_detail(test_setup):
    """Admin Details serializes empty activity arrays cleanly and Insurance Details remains functional."""
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    buyer = test_setup['buyer']

    # Enquiry with zero activity records
    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=buyer,
        listing=listing,
        requested_loan_amount=Decimal('40000.00'),
        down_payment_amount=Decimal('10000.00'),
    )
    enquiry.activities.all().delete()

    res_empty = staff_client.get(f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/')
    assert res_empty.status_code == status.HTTP_200_OK
    assert res_empty.json()['activities'] == []

    # Insurance enquiry full staff detail & status update
    ins_enquiry = FinanceInsuranceService.create_insurance_enquiry(
        buyer=buyer,
        listing=listing,
        insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
        vehicle_usage=VehicleUsageChoices.PERSONAL,
        estimated_annual_mileage=9000,
    )
    ins_detail = staff_client.get(f'/api/v1/marketplace/admin/insurance-enquiries/{ins_enquiry.id}/')
    assert ins_detail.status_code == status.HTTP_200_OK
    ins_data = ins_detail.json()
    assert ins_data['currency'] == 'GBP'
    assert ins_data['insurance_type_display'] == 'Comprehensive'
    assert ins_data['vehicle_usage_display'] == 'Social, Domestic & Pleasure'
    assert len(ins_data['activities']) == 1
    assert ins_data['activities'][0]['activity_type'] == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED
    assert ins_data['activities'][0]['action_type'] == EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED


# =============================================================================
# Regression Tests: Partner Directory, Eligibility Filtering & Governance
# =============================================================================

def test_partner_eligibility_matrix_for_finance_and_insurance(test_setup):
    """Eligible-partners API and assign endpoint enforce active, category, country, and product rules."""
    staff_client = test_setup['staff_client']
    seller = test_setup['seller']
    buyer = test_setup['buyer']
    gb_listing = test_setup['listing']
    uk_fin = test_setup['finance_partner']
    uk_ins = test_setup['insurance_partner']
    disabled_both = test_setup['disabled_partner']

    # Active India finance partner
    in_fin = FinanceInsurancePartner.objects.create(
        name="Bharat Auto Credit Ltd",
        partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
        contact_name="Arjun Verma",
        contact_email="arjun@bharatautocredit.in",
        supported_countries=["IN"],
        supported_products=["HP", "AUTO_LOAN"],
        is_active=True,
        created_by=test_setup['staff_user'],
    )
    # Active BOTH UK & India partner supporting normalized alias names
    both_partner = FinanceInsurancePartner.objects.create(
        name="Global Mobility Finance & Shield",
        partner_type=FinanceInsurancePartnerTypeChoices.BOTH,
        contact_name="Claire Hunt",
        contact_email="claire@globalmobility.co",
        supported_countries=["GB", "IN"],
        supported_products=["Hire Purchase", "PCP", "Comprehensive", "GAP"],
        is_active=True,
        created_by=test_setup['staff_user'],
    )
    # UK Finance partner with incompatible product list (no automotive finance products)
    incompat_fin = FinanceInsurancePartner.objects.create(
        name="Marine & Aviation Capital",
        partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
        contact_name="Peter Grant",
        contact_email="peter@marinecap.co.uk",
        supported_countries=["GB"],
        supported_products=["MARINE_FINANCE", "AVIATION_LEASE"],
        is_active=True,
        created_by=test_setup['staff_user'],
    )
    # UK Insurance partner supporting only GAP (incompatible with COMPREHENSIVE enquiry)
    gap_only_ins = FinanceInsurancePartner.objects.create(
        name="GapShield UK Ltd",
        partner_type=FinanceInsurancePartnerTypeChoices.INSURANCE,
        contact_name="Nina Cole",
        contact_email="nina@gapshield.co.uk",
        supported_countries=["GB"],
        supported_products=["GAP"],
        is_active=True,
        created_by=test_setup['staff_user'],
    )

    # 1. UK Finance enquiry (GB)
    gb_fin_enq = FinanceInsuranceService.create_finance_enquiry(
        buyer=buyer,
        listing=gb_listing,
        requested_loan_amount=Decimal("40000.00"),
    )
    res_gb_elig = staff_client.get(
        f'/api/v1/marketplace/admin/finance-enquiries/{gb_fin_enq.id}/eligible-partners/'
    )
    assert res_gb_elig.status_code == status.HTTP_200_OK
    elig_gb_ids = {p['id'] for p in res_gb_elig.json()['results']}
    assert res_gb_elig.json()['country'] == 'GB'
    assert str(uk_fin.id) in elig_gb_ids
    assert str(both_partner.id) in elig_gb_ids
    assert str(in_fin.id) not in elig_gb_ids
    assert str(uk_ins.id) not in elig_gb_ids
    assert str(disabled_both.id) not in elig_gb_ids
    assert str(incompat_fin.id) not in elig_gb_ids

    # Direct assignment of incompatible product or India-only partner fails with 400
    res_bad_prod = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{gb_fin_enq.id}/assign/',
        data={'partner_id': str(incompat_fin.id)},
        format='json',
    )
    assert res_bad_prod.status_code == status.HTTP_400_BAD_REQUEST
    assert 'compatible automotive finance products' in str(res_bad_prod.json())

    res_bad_country = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{gb_fin_enq.id}/assign/',
        data={'partner_id': str(in_fin.id)},
        format='json',
    )
    assert res_bad_country.status_code == status.HTTP_400_BAD_REQUEST
    assert "region 'GB'" in str(res_bad_country.json())

    # 2. India Finance enquiry (individual seller listing with organisation=None and INR currency)
    in_listing = VehicleListing.objects.create(
        seller=seller,
        organisation=None,
        title="2024 BMW X5 M Sport India Individual",
        make=gb_listing.make,
        model=gb_listing.model,
        year=2024,
        price=Decimal("8500000.00"),
        currency="INR",
        status=ListingStatusChoices.APPROVED,
        mileage=400,
    )
    in_fin_enq = FinanceInsuranceService.create_finance_enquiry(
        buyer=buyer,
        listing=in_listing,
        requested_loan_amount=Decimal("6000000.00"),
    )
    res_in_elig = staff_client.get(
        f'/api/v1/marketplace/admin/finance-enquiries/{in_fin_enq.id}/eligible-partners/'
    )
    assert res_in_elig.status_code == status.HTTP_200_OK
    elig_in_ids = {p['id'] for p in res_in_elig.json()['results']}
    assert res_in_elig.json()['country'] == 'IN'
    assert str(in_fin.id) in elig_in_ids
    assert str(both_partner.id) in elig_in_ids
    assert str(uk_fin.id) not in elig_in_ids
    assert str(incompat_fin.id) not in elig_in_ids

    # 3. UK Comprehensive Insurance enquiry checks category, country, active, and COMPREHENSIVE product
    uk_ins_enq = FinanceInsuranceService.create_insurance_enquiry(
        buyer=buyer,
        listing=gb_listing,
        insurance_type=InsuranceTypeChoices.COMPREHENSIVE,
    )
    res_ins_elig = staff_client.get(
        f'/api/v1/marketplace/admin/insurance-enquiries/{uk_ins_enq.id}/eligible-partners/'
    )
    assert res_ins_elig.status_code == status.HTTP_200_OK
    elig_ins_ids = {p['id'] for p in res_ins_elig.json()['results']}
    assert str(uk_ins.id) in elig_ins_ids
    assert str(both_partner.id) in elig_ins_ids
    assert str(gap_only_ins.id) not in elig_ins_ids
    assert str(uk_fin.id) not in elig_ins_ids
    assert str(in_fin.id) not in elig_ins_ids
    assert str(disabled_both.id) not in elig_ins_ids


def test_partner_governance_disabled_before_dispatch_requires_reassignment_and_preserves_history(test_setup):
    """Disabling an assigned partner blocks dispatch until reassigned while preserving audit/activity history."""
    buyer_client = test_setup['buyer_client']
    staff_client = test_setup['staff_client']
    listing = test_setup['listing']
    partner_a = test_setup['finance_partner']

    partner_b = FinanceInsurancePartner.objects.create(
        name="Sterling Prime Finance",
        partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
        contact_name="Oliver White",
        contact_email="oliver@sterlingprime.co.uk",
        supported_countries=["GB"],
        supported_products=["HP", "PCP"],
        is_active=True,
        created_by=test_setup['staff_user'],
    )

    enquiry = FinanceInsuranceService.create_finance_enquiry(
        buyer=test_setup['buyer'],
        listing=listing,
        requested_loan_amount=Decimal("52000.00"),
    )

    # Step 1: Assign Partner A (does not auto-dispatch)
    assign_res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/assign/',
        data={'partner_id': str(partner_a.id), 'notes': 'Initial partner match A.'},
        format='json',
    )
    assert assign_res.status_code == status.HTTP_200_OK
    enquiry.refresh_from_db()
    assert enquiry.status == EnquiryStatusChoices.ASSIGNED
    assert enquiry.referred_at is None
    assert enquiry.assigned_partner == partner_a

    # Buyer sees assigned partner_name, never internal staff notes
    buyer_view = buyer_client.get(f'/api/v1/marketplace/finance-enquiries/{enquiry.id}/').json()
    assert buyer_view['partner_name'] == partner_a.name
    assert 'Initial partner match A.' not in str(buyer_view)

    # Step 2: Disable Partner A before dispatch
    toggle_res = staff_client.post(
        f'/api/v1/marketplace/admin/partners/{partner_a.id}/toggle-status/',
        data={'is_active': False, 'reason': 'FCA license renewal pending.'},
        format='json',
    )
    assert toggle_res.status_code == status.HTTP_200_OK

    # Dispatch must be blocked while Partner A is disabled
    blocked_refer = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/refer/',
        data={'notes': 'Attempting dispatch with disabled partner.'},
        format='json',
    )
    assert blocked_refer.status_code == status.HTTP_400_BAD_REQUEST
    assert 'disabled' in str(blocked_refer.json()).lower()

    enquiry.refresh_from_db()
    assert enquiry.status == EnquiryStatusChoices.ASSIGNED
    assert enquiry.referred_at is None

    # Partner A no longer appears in eligible partners
    elig_after_disable = staff_client.get(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/eligible-partners/'
    ).json()['results']
    elig_ids = {p['id'] for p in elig_after_disable}
    assert str(partner_a.id) not in elig_ids
    assert str(partner_b.id) in elig_ids

    # Step 3: Reassign to Partner B and Dispatch
    reassign_res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/assign/',
        data={'partner_id': str(partner_b.id), 'notes': 'Reassigned to Sterling Prime.'},
        format='json',
    )
    assert reassign_res.status_code == status.HTTP_200_OK

    refer_res = staff_client.post(
        f'/api/v1/marketplace/admin/finance-enquiries/{enquiry.id}/refer/',
        data={'notes': 'Dispatched to Sterling Prime.'},
        format='json',
    )
    assert refer_res.status_code == status.HTTP_200_OK
    dispatched = refer_res.json()['enquiry']
    assert dispatched['status'] == EnquiryStatusChoices.REFERRED
    assert dispatched['referred_at'] is not None
    assert dispatched['assigned_partner_name'] == partner_b.name

    # Verify historical activities preserved (SUBMITTED, ASSIGNED A, REASSIGNED B, REFERRED B)
    act_types = [a['activity_type'] for a in dispatched['activities']]
    assert EnquiryReferralActivity.ActivityTypeChoices.PARTNER_ASSIGNED in act_types
    assert EnquiryReferralActivity.ActivityTypeChoices.PARTNER_REASSIGNED in act_types
    assert EnquiryReferralActivity.ActivityTypeChoices.REFERRED in act_types

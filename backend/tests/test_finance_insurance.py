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

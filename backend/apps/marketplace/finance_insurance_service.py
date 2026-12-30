"""Service layer for Phase 7 Finance & Insurance Partner Referral and Enquiry System.

Handles buyer finance & insurance enquiry submissions, validation, cancellation,
partner directory management, referral assignment, status transition enforcement,
staff internal notes, audit logging, and buyer notifications.
"""

import logging
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple, Union

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.marketplace.models import (
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    EmploymentStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    InsuranceTypeChoices,
    ListingStatusChoices,
    PartnerApplication,
    PartnerApplicationStatusChoices,
    PartnerApprovalStatusChoices,
    PartnerQuoteReviewStatusChoices,
    PartnerQuoteSubmission,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
    VehicleUsageChoices,
)
from platform_core.audit.writer import record_audit_entry

logger = logging.getLogger(__name__)


class FinanceInsuranceService:
    """Enterprise service orchestrating finance and insurance enquiries and partner referrals."""

    # -------------------------------------------------------------------------
    # Buyer Finance Enquiries
    # -------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def create_finance_enquiry(
        cls,
        *,
        buyer,
        listing: VehicleListing,
        requested_loan_amount: Union[Decimal, float, str],
        loan_tenure_months: int = 36,
        down_payment_amount: Union[Decimal, float, str] = Decimal('0.00'),
        currency: str = '',
        employment_status: str = EmploymentStatusChoices.FULL_TIME,
        annual_income_range: str = '',
        buyer_notes: str = '',
        buyer_phone: str = '',
        share_contact_with_partner: bool = False,
    ) -> VehicleFinanceEnquiry:
        """Create and submit a vehicle finance enquiry for a buyer."""
        if not buyer or not buyer.is_authenticated:
            raise ValidationError("Authenticated buyer is required to submit a finance enquiry.")

        if listing.status != ListingStatusChoices.APPROVED:
            raise ValidationError({'listing_id': 'Finance enquiries can only be submitted for approved vehicle listings.'})

        listing_currency = cls.resolve_listing_authoritative_currency(listing)
        if listing_currency not in ('GBP', 'INR'):
            raise ValidationError({
                'currency': (
                    f"Vehicle currency '{listing_currency or 'UNSET'}' is not supported for financing. "
                    "Supported currencies are GBP and INR."
                )
            })

        org = getattr(listing, 'organisation', None)
        if org is not None:
            from platform_core.regional import resolve_organisation_currency
            org_currency = (resolve_organisation_currency(org) or '').strip().upper()
            if org_currency in ('GBP', 'INR') and listing_currency != org_currency:
                raise ValidationError({
                    'currency': f"Currency mismatch: the seller organisation uses {org_currency}, not {listing_currency}."
                })

        supplied_currency = (currency or '').strip().upper()
        if supplied_currency and supplied_currency != listing_currency:
            raise ValidationError({
                'currency': f"Currency mismatch: the selected vehicle is priced in {listing_currency}, not {supplied_currency}."
            })

        listing_price = Decimal(str(listing.price or '0.00'))
        if listing_price <= Decimal('0.00'):
            raise ValidationError({'listing_id': 'Selected vehicle listing does not have a valid price.'})

        if not employment_status or employment_status not in EmploymentStatusChoices.values:
            raise ValidationError({
                'employment_status': (
                    'Please select a valid employment status: '
                    'Employed (Full-Time), Employed (Part-Time), '
                    'Self-Employed / Business Owner, Retired, or Other.'
                )
            })

        loan_amt = Decimal(str(requested_loan_amount))
        down_pmt = Decimal(str(down_payment_amount or '0.00'))

        if loan_amt <= 0:
            raise ValidationError({'requested_loan_amount': 'Requested loan amount must be greater than zero.'})

        if down_pmt < 0:
            raise ValidationError({'down_payment_amount': 'Down payment cannot be negative.'})

        if loan_amt > listing_price:
            raise ValidationError({
                'requested_loan_amount': (
                    f"Requested loan amount ({listing_currency} {loan_amt:,.2f}) cannot exceed "
                    f"the vehicle price ({listing_currency} {listing_price:,.2f})."
                )
            })

        if down_pmt >= listing_price:
            raise ValidationError({
                'down_payment_amount': (
                    f"Down payment ({listing_currency} {down_pmt:,.2f}) must be less than "
                    f"the vehicle price ({listing_currency} {listing_price:,.2f}) when applying for financing."
                )
            })

        if loan_amt + down_pmt > listing_price:
            raise ValidationError({
                'requested_loan_amount': (
                    f"Combined loan amount and down payment ({listing_currency} {(loan_amt + down_pmt):,.2f}) "
                    f"cannot exceed the vehicle price ({listing_currency} {listing_price:,.2f})."
                )
            })

        if loan_tenure_months < 6 or loan_tenure_months > 84:
            raise ValidationError({'loan_tenure_months': 'Loan tenure must be between 6 and 84 months.'})

        # Prevent duplicate open enquiries for the same buyer and listing
        active_statuses = [
            EnquiryStatusChoices.SUBMITTED,
            EnquiryStatusChoices.UNDER_REVIEW,
            EnquiryStatusChoices.ASSIGNED,
            EnquiryStatusChoices.REFERRED,
            EnquiryStatusChoices.IN_PROGRESS,
            EnquiryStatusChoices.PARTNER_RESPONDED,
        ]
        if VehicleFinanceEnquiry.objects.filter(
            buyer=buyer,
            listing=listing,
            status__in=active_statuses,
        ).exists():
            raise ValidationError(
                "You already have an active finance enquiry for this vehicle. "
                "Please review your existing enquiry before submitting another."
            )

        enquiry_number = VehicleFinanceEnquiry.generate_enquiry_number()

        enquiry = VehicleFinanceEnquiry.objects.create(
            enquiry_number=enquiry_number,
            buyer=buyer,
            listing=listing,
            requested_loan_amount=loan_amt,
            loan_tenure_months=loan_tenure_months,
            down_payment_amount=down_pmt,
            currency=listing_currency,
            employment_status=employment_status,
            annual_income_range=annual_income_range,
            buyer_notes=buyer_notes,
            buyer_phone=buyer_phone or getattr(buyer, 'phone_number', ''),
            share_contact_with_partner=bool(share_contact_with_partner),
            status=EnquiryStatusChoices.SUBMITTED,
        )

        # Record activity
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED,
            actor=buyer,
            from_status='',
            to_status=EnquiryStatusChoices.SUBMITTED,
            notes='Buyer submitted vehicle finance enquiry.',
            is_internal=False,
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
        )

        # Audit logging
        record_audit_entry(
            event_type='FINANCE_ENQUIRY_SUBMITTED',
            action='FINANCE_ENQUIRY_CREATE',
            resource_type='VehicleFinanceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=buyer.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'listing_id': str(listing.id),
                'requested_loan_amount': str(loan_amt),
                'loan_tenure_months': loan_tenure_months,
            },
        )

        return enquiry

    # -------------------------------------------------------------------------
    # Buyer Insurance Enquiries
    # -------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def create_insurance_enquiry(
        cls,
        *,
        buyer,
        listing: VehicleListing,
        insurance_type: str = InsuranceTypeChoices.COMPREHENSIVE,
        vehicle_usage: str = VehicleUsageChoices.PERSONAL,
        estimated_annual_mileage: int = 10000,
        coverage_start_date=None,
        driver_license_years: int = 5,
        no_claims_bonus_years: int = 3,
        buyer_notes: str = '',
        buyer_phone: str = '',
        share_contact_with_partner: bool = False,
    ) -> VehicleInsuranceEnquiry:
        """Create and submit a vehicle insurance quote enquiry for a buyer."""
        if not buyer or not buyer.is_authenticated:
            raise ValidationError("Authenticated buyer is required to submit an insurance enquiry.")

        if listing.status != ListingStatusChoices.APPROVED:
            raise ValidationError({'listing_id': 'Insurance enquiries can only be submitted for approved vehicle listings.'})

        listing_currency = cls.resolve_listing_authoritative_currency(listing)
        if listing_currency not in ('GBP', 'INR'):
            raise ValidationError({
                'currency': (
                    f"Vehicle currency '{listing_currency or 'UNSET'}' is not supported for insurance. "
                    "Supported currencies are GBP and INR."
                )
            })

        org = getattr(listing, 'organisation', None)
        if org is not None:
            from platform_core.regional import resolve_organisation_currency
            org_currency = (resolve_organisation_currency(org) or '').strip().upper()
            if org_currency in ('GBP', 'INR') and listing_currency != org_currency:
                raise ValidationError({
                    'currency': f"Currency mismatch: the seller organisation uses {org_currency}, not {listing_currency}."
                })

        distance_unit = 'km' if listing_currency == 'INR' else 'miles'
        if estimated_annual_mileage < 500 or estimated_annual_mileage > 200000:
            raise ValidationError({
                'estimated_annual_mileage': f"Estimated annual distance must be between 500 and 200,000 {distance_unit}."
            })

        # Prevent duplicate active enquiries for the same buyer and listing
        active_statuses = [
            EnquiryStatusChoices.SUBMITTED,
            EnquiryStatusChoices.UNDER_REVIEW,
            EnquiryStatusChoices.ASSIGNED,
            EnquiryStatusChoices.REFERRED,
            EnquiryStatusChoices.IN_PROGRESS,
            EnquiryStatusChoices.PARTNER_RESPONDED,
        ]
        if VehicleInsuranceEnquiry.objects.filter(
            buyer=buyer,
            listing=listing,
            status__in=active_statuses,
        ).exists():
            raise ValidationError(
                "You already have an active insurance enquiry for this vehicle. "
                "Please review your existing enquiry before submitting another."
            )

        enquiry_number = VehicleInsuranceEnquiry.generate_enquiry_number()

        enquiry = VehicleInsuranceEnquiry.objects.create(
            enquiry_number=enquiry_number,
            buyer=buyer,
            listing=listing,
            insurance_type=insurance_type,
            vehicle_usage=vehicle_usage,
            estimated_annual_mileage=estimated_annual_mileage,
            coverage_start_date=coverage_start_date,
            driver_license_years=driver_license_years,
            no_claims_bonus_years=no_claims_bonus_years,
            buyer_notes=buyer_notes,
            buyer_phone=buyer_phone or getattr(buyer, 'phone_number', ''),
            share_contact_with_partner=bool(share_contact_with_partner),
            status=EnquiryStatusChoices.SUBMITTED,
        )

        # Record activity
        EnquiryReferralActivity.objects.create(
            insurance_enquiry=enquiry,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED,
            actor=buyer,
            from_status='',
            to_status=EnquiryStatusChoices.SUBMITTED,
            notes='Buyer submitted vehicle insurance quote enquiry.',
            is_internal=False,
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
        )

        # Audit logging
        record_audit_entry(
            event_type='INSURANCE_ENQUIRY_SUBMITTED',
            action='INSURANCE_ENQUIRY_CREATE',
            resource_type='VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=buyer.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'listing_id': str(listing.id),
                'insurance_type': insurance_type,
                'vehicle_usage': vehicle_usage,
            },
        )

        return enquiry

    # -------------------------------------------------------------------------
    # Enquiry Cancellation (Buyer or Staff)
    # -------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def cancel_enquiry(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        actor,
        reason: str = '',
    ) -> Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry]:
        """Cancel an open finance or insurance enquiry."""
        if not enquiry.can_be_cancelled():
            raise ValidationError(
                f"Enquiry {enquiry.enquiry_number} cannot be cancelled in status '{enquiry.get_status_display()}'."
            )

        # If not authorized F&I staff/effective admin, must be the buyer
        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        required_perm = 'fi.finance_enquiry.manage' if is_finance else 'fi.insurance_enquiry.manage'
        is_authorized_staff = bool(
            actor
            and getattr(actor, 'is_authenticated', False)
            and (
                getattr(actor, 'is_effective_admin', False)
                or (
                    getattr(actor, 'is_platform_staff', False)
                    and hasattr(actor, 'has_permission')
                    and actor.has_permission(required_perm)
                )
            )
        )
        if not is_authorized_staff and enquiry.buyer != actor:
            raise ValidationError("You do not have permission to cancel this enquiry.")

        old_status = enquiry.status
        enquiry.status = EnquiryStatusChoices.CANCELLED
        enquiry.cancellation_reason = reason or "Cancelled by user."
        enquiry.cancelled_at = timezone.now()
        enquiry.save(update_fields=['status', 'cancellation_reason', 'cancelled_at', 'updated_at'])

        # Activity log
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.CANCELLED,
            actor=actor,
            from_status=old_status,
            to_status=EnquiryStatusChoices.CANCELLED,
            notes=f"Enquiry cancelled. Reason: {reason or 'No reason provided'}",
            is_internal=False,
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
        )

        record_audit_entry(
            event_type='ENQUIRY_CANCELLED',
            action='ENQUIRY_CANCEL',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=actor.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'from_status': old_status,
                'cancellation_reason': reason,
            },
        )

        return enquiry

    # -------------------------------------------------------------------------
    # Partner Directory Management (Staff / Admin)
    # -------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def create_partner(
        cls,
        *,
        name: str,
        partner_type: str,
        contact_email: str,
        company_registration_number: str = '',
        contact_name: str = '',
        contact_phone: str = '',
        website: str = '',
        supported_countries: Optional[List[str]] = None,
        supported_products: Optional[List[str]] = None,
        notes: str = '',
        is_active: bool = True,
        regulator_license_number: str = '',
        sla_response_hours: int = 48,
        organisation=None,
        actor=None,
    ) -> FinanceInsurancePartner:
        """Create a new finance or insurance referral partner."""
        if not name or not name.strip():
            raise ValidationError({'name': 'Partner name is required.'})

        if not contact_email or not contact_email.strip():
            raise ValidationError({'contact_email': 'Contact email is required.'})

        if FinanceInsurancePartner.objects.filter(name__iexact=name.strip()).exists():
            raise ValidationError({'name': f"Partner with name '{name}' already exists."})

        partner = FinanceInsurancePartner.objects.create(
            name=name.strip(),
            partner_type=partner_type,
            contact_email=contact_email.strip().lower(),
            company_registration_number=company_registration_number.strip(),
            contact_name=contact_name.strip(),
            contact_phone=contact_phone.strip(),
            website=website.strip(),
            supported_countries=supported_countries or [],
            supported_products=supported_products or [],
            notes=notes.strip(),
            is_active=is_active,
            approval_status=(
                PartnerApprovalStatusChoices.APPROVED
                if is_active
                else PartnerApprovalStatusChoices.SUSPENDED
            ),
            portal_enabled=False,
            regulator_license_number=(regulator_license_number or '').strip(),
            sla_response_hours=sla_response_hours or 48,
            approved_by=actor if is_active else None,
            approved_at=timezone.now() if is_active else None,
            organisation=organisation,
            created_by=actor,
        )

        record_audit_entry(
            event_type='FI_PARTNER_CREATED',
            action='PARTNER_CREATE',
            resource_type='FinanceInsurancePartner',
            resource_id=str(partner.id),
            actor_id=actor.id if actor else None,
            metadata={
                'name': partner.name,
                'partner_type': partner.partner_type,
                'is_active': partner.is_active,
            },
        )

        return partner

    @classmethod
    @transaction.atomic
    def toggle_partner_status(
        cls,
        *,
        partner: FinanceInsurancePartner,
        is_active: bool,
        actor,
        reason: str = '',
    ) -> FinanceInsurancePartner:
        """Activate or deactivate a partner. Disabled partners cannot receive new referrals."""
        old_active = partner.is_active
        partner.is_active = is_active
        if reason:
            partner.notes = f"{partner.notes}\n[{timezone.now().strftime('%Y-%m-%d %H:%M')}] Status changed to {'Active' if is_active else 'Disabled'}: {reason}".strip()
        partner.save(update_fields=['is_active', 'notes', 'updated_at'])

        record_audit_entry(
            event_type='FI_PARTNER_STATUS_TOGGLED',
            action='PARTNER_TOGGLE_STATUS',
            resource_type='FinanceInsurancePartner',
            resource_id=str(partner.id),
            actor_id=actor.id if actor else None,
            metadata={
                'name': partner.name,
                'from_active': old_active,
                'to_active': is_active,
                'reason': reason,
            },
        )

        return partner

    # -------------------------------------------------------------------------
    # Partner Eligibility Helpers & Referral Lifecycle
    # -------------------------------------------------------------------------

    _CURRENCY_COUNTRY_MAP = {
        'INR': 'IN',
        'GBP': 'GB',
    }

    @classmethod
    def resolve_listing_authoritative_currency(cls, listing) -> str:
        """Resolve currency from listing or seller organisation without fabricating GBP/INR."""
        if not listing:
            return ''
        curr = (getattr(listing, 'currency', '') or '').strip().upper()
        if curr:
            return curr
        org = getattr(listing, 'organisation', None)
        if org is not None:
            from platform_core.regional import resolve_organisation_currency
            resolved = (resolve_organisation_currency(org) or '').strip().upper()
            if resolved:
                return resolved
        return ''

    @classmethod
    def resolve_enquiry_country(cls, enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry]) -> str:
        """Resolve ISO-2 country code from the listing organisation or enquiry/listing currency."""
        listing = getattr(enquiry, 'listing', None)
        org = getattr(listing, 'organisation', None) if listing else None
        org_country = (getattr(org, 'country', '') or '').strip().upper()
        if org_country:
            return org_country
        currency = (
            getattr(enquiry, 'currency', '')
            or getattr(listing, 'currency', '')
            or ''
        ).strip().upper()
        return cls._CURRENCY_COUNTRY_MAP.get(currency, '')

    @classmethod
    def check_partner_eligibility(
        cls,
        partner: FinanceInsurancePartner,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
    ) -> Tuple[bool, str]:
        """Validate active status, partner category, country, and product compatibility."""
        if not partner.is_active:
            return False, f"Partner '{partner.name}' is disabled and cannot receive referrals."
        if partner.approval_status != PartnerApprovalStatusChoices.APPROVED:
            return False, f"Partner '{partner.name}' is not approved ({partner.approval_status}) and cannot receive referrals."

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)

        if is_finance:
            if partner.partner_type not in (
                FinanceInsurancePartnerTypeChoices.FINANCE,
                FinanceInsurancePartnerTypeChoices.BOTH,
            ):
                return (
                    False,
                    f"Partner '{partner.name}' is an insurance-only provider and cannot receive finance enquiries.",
                )
        else:
            if partner.partner_type not in (
                FinanceInsurancePartnerTypeChoices.INSURANCE,
                FinanceInsurancePartnerTypeChoices.BOTH,
            ):
                return (
                    False,
                    f"Partner '{partner.name}' is a finance-only provider and cannot receive insurance enquiries.",
                )

        country = cls.resolve_enquiry_country(enquiry)
        if not partner.supports_country(country):
            return False, f"Partner '{partner.name}' does not support referrals in region '{country}'."

        product_code = '' if is_finance else (getattr(enquiry, 'insurance_type', '') or '')
        if not partner.supports_product(product_code, is_finance=is_finance):
            if is_finance:
                return (
                    False,
                    f"Partner '{partner.name}' does not support compatible automotive finance products for this enquiry.",
                )
            return (
                False,
                f"Partner '{partner.name}' does not support insurance product '{product_code}'.",
            )

        return True, ''

    @classmethod
    def get_eligible_partners_for_enquiry(
        cls,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
    ) -> List[FinanceInsurancePartner]:
        """Return active partners eligible for the given finance or insurance enquiry."""
        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        allowed_types = (
            [FinanceInsurancePartnerTypeChoices.FINANCE, FinanceInsurancePartnerTypeChoices.BOTH]
            if is_finance
            else [FinanceInsurancePartnerTypeChoices.INSURANCE, FinanceInsurancePartnerTypeChoices.BOTH]
        )
        candidates = FinanceInsurancePartner.objects.filter(
            is_active=True,
            approval_status=PartnerApprovalStatusChoices.APPROVED,
            partner_type__in=allowed_types,
        ).order_by('name')

        eligible: List[FinanceInsurancePartner] = []
        for partner in candidates:
            ok, _ = cls.check_partner_eligibility(partner, enquiry)
            if ok:
                eligible.append(partner)
        return eligible

    @classmethod
    @transaction.atomic
    def assign_partner(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        partner: FinanceInsurancePartner,
        staff_user,
        notes: str = '',
    ) -> Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry]:
        """Assign or reassign an enquiry to a certified finance or insurance partner."""
        if not partner.is_active:
            raise ValidationError("Cannot assign referral to a disabled partner. Please select an active partner.")

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        eligible, reason = cls.check_partner_eligibility(partner, enquiry)
        if not eligible:
            raise ValidationError(reason)

        old_partner = enquiry.assigned_partner
        is_reassignment = old_partner is not None and old_partner != partner

        enquiry.assigned_partner = partner
        enquiry.assigned_by = staff_user
        enquiry.assigned_at = timezone.now()

        # Update status if in initial stages
        old_status = enquiry.status
        if enquiry.status in (EnquiryStatusChoices.SUBMITTED, EnquiryStatusChoices.UNDER_REVIEW):
            enquiry.status = EnquiryStatusChoices.ASSIGNED

        if notes:
            enquiry.staff_internal_notes = f"{enquiry.staff_internal_notes}\n[{timezone.now().strftime('%Y-%m-%d %H:%M')}] Assigned to {partner.name}: {notes}".strip()

        enquiry.save(update_fields=[
            'assigned_partner',
            'assigned_by',
            'assigned_at',
            'status',
            'staff_internal_notes',
            'updated_at',
        ])

        # Record activity
        act_type = (
            EnquiryReferralActivity.ActivityTypeChoices.PARTNER_REASSIGNED
            if is_reassignment
            else EnquiryReferralActivity.ActivityTypeChoices.PARTNER_ASSIGNED
        )
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=act_type,
            actor=staff_user,
            from_status=old_status,
            to_status=enquiry.status,
            partner=partner,
            notes=notes or f"Enquiry assigned to {partner.name}.",
            is_internal=True,
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.STAFF_ONLY,
        )

        record_audit_entry(
            event_type='ENQUIRY_PARTNER_ASSIGNED',
            action='ENQUIRY_ASSIGN',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=staff_user.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'partner_id': str(partner.id),
                'partner_name': partner.name,
                'is_reassignment': is_reassignment,
            },
        )

        return enquiry

    @classmethod
    @transaction.atomic
    def refer_to_partner(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        staff_user,
        notes: str = '',
    ) -> Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry]:
        """Dispatch/refer the enquiry packet to the assigned partner."""
        if enquiry.status in (
            EnquiryStatusChoices.CANCELLED,
            EnquiryStatusChoices.REJECTED,
            EnquiryStatusChoices.COMPLETED,
        ):
            raise ValidationError(
                f"Enquiry {enquiry.enquiry_number} cannot be dispatched in status '{enquiry.get_status_display()}'."
            )

        if not enquiry.assigned_partner:
            raise ValidationError("Enquiry must have an assigned partner before it can be referred.")

        if not enquiry.assigned_partner.is_active:
            raise ValidationError("Assigned partner is disabled. Please reassign to an active partner before referring.")

        eligible, reason = cls.check_partner_eligibility(enquiry.assigned_partner, enquiry)
        if not eligible:
            raise ValidationError(f"{reason} Please reassign to an eligible partner before dispatching.")

        old_status = enquiry.status
        enquiry.status = EnquiryStatusChoices.REFERRED
        enquiry.referred_at = timezone.now()

        if notes:
            enquiry.staff_internal_notes = f"{enquiry.staff_internal_notes}\n[{timezone.now().strftime('%Y-%m-%d %H:%M')}] Referred to {enquiry.assigned_partner.name}: {notes}".strip()

        enquiry.buyer_visible_remarks = f"Your enquiry has been securely referred to our licensed partner {enquiry.assigned_partner.name}. A representative will review your application shortly."
        enquiry.save(update_fields=[
            'status',
            'referred_at',
            'staff_internal_notes',
            'buyer_visible_remarks',
            'updated_at',
        ])

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.REFERRED,
            actor=staff_user,
            from_status=old_status,
            to_status=EnquiryStatusChoices.REFERRED,
            partner=enquiry.assigned_partner,
            notes=notes or f"Application packet referred to {enquiry.assigned_partner.name}.",
            is_internal=False,
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
        )

        record_audit_entry(
            event_type='ENQUIRY_REFERRED_TO_PARTNER',
            action='ENQUIRY_REFER',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=staff_user.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'partner_id': str(enquiry.assigned_partner.id),
                'partner_name': enquiry.assigned_partner.name,
            },
        )

        return enquiry

    @classmethod
    @transaction.atomic
    def update_enquiry_status(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        new_status: str,
        staff_user,
        partner_quote_details: Optional[Dict[str, Any]] = None,
        staff_internal_notes: str = '',
        buyer_visible_remarks: str = '',
    ) -> Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry]:
        """Update enquiry lifecycle status, record offline manual partner decision, or append follow-up notes."""
        if new_status not in EnquiryStatusChoices.values:
            raise ValidationError(f"Invalid enquiry status '{new_status}'.")

        old_status = enquiry.status

        # Transition validation
        if old_status == EnquiryStatusChoices.CANCELLED:
            raise ValidationError("Cannot update a cancelled enquiry.")

        # Prevent silent bypass of versioned portal quote governance when portal quotes exist
        has_portal_quotes = enquiry.quote_submissions.exists()
        has_approved_portal_quote = has_portal_quotes and enquiry.quote_submissions.filter(
            review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER
        ).exists()
        if has_portal_quotes:
            if partner_quote_details:
                raise ValidationError(
                    "This enquiry uses portal-submitted partner quotes. Review or request a revised quote "
                    "through the F&I Quote Review workflow instead of overwriting quote details manually."
                )
            if new_status == EnquiryStatusChoices.APPROVED and not has_approved_portal_quote:
                raise ValidationError(
                    "Cannot mark an enquiry APPROVED while portal-submitted quotes are unapproved. "
                    "Approve a quote submission in the Quote Review queue."
                )

        enquiry.status = new_status
        quote_source = ''

        if partner_quote_details:
            quote_source = 'STAFF_MANUAL'
            enquiry.partner_quote_details = {
                **partner_quote_details,
                'quote_source': quote_source,
            }
            enquiry.partner_responded_at = timezone.now()

        if staff_internal_notes:
            enquiry.staff_internal_notes = f"{enquiry.staff_internal_notes}\n[{timezone.now().strftime('%Y-%m-%d %H:%M')}] {staff_internal_notes}".strip()

        if buyer_visible_remarks:
            enquiry.buyer_visible_remarks = buyer_visible_remarks

        enquiry.save(update_fields=[
            'status',
            'partner_quote_details',
            'partner_responded_at',
            'staff_internal_notes',
            'buyer_visible_remarks',
            'updated_at',
        ])

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        is_internal_entry = not bool(buyer_visible_remarks)
        activity_type = (
            EnquiryReferralActivity.ActivityTypeChoices.PARTNER_RESPONSE_RECORDED
            if partner_quote_details
            else EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED
        )
        # Preserve activity_type == STATUS_CHANGED compatibility if no manual quote payload, else record status change semantics
        if partner_quote_details and old_status != new_status:
            activity_type = EnquiryReferralActivity.ActivityTypeChoices.STATUS_CHANGED

        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=activity_type,
            actor=staff_user,
            from_status=old_status,
            to_status=new_status,
            partner=enquiry.assigned_partner,
            notes=buyer_visible_remarks or staff_internal_notes or f"Status updated from {old_status} to {new_status}.",
            is_internal=is_internal_entry,
            visibility_scope=(
                EnquiryReferralActivity.VisibilityScopeChoices.STAFF_ONLY
                if is_internal_entry
                else EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES
            ),
        )

        audit_meta: Dict[str, Any] = {
            'enquiry_number': enquiry.enquiry_number,
            'from_status': old_status,
            'to_status': new_status,
        }
        if quote_source:
            audit_meta['quote_source'] = quote_source

        record_audit_entry(
            event_type='ENQUIRY_STATUS_UPDATED',
            action='ENQUIRY_STATUS_UPDATE',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=staff_user.id,
            metadata=audit_meta,
        )

        return enquiry

    # -------------------------------------------------------------------------
    # Staff / Admin Metrics Overview
    # -------------------------------------------------------------------------

    @classmethod
    def get_overview_metrics(cls) -> Dict[str, Any]:
        """Aggregate high-level metrics for the Finance & Insurance Control Plane."""
        finance_qs = VehicleFinanceEnquiry.objects.all()
        insurance_qs = VehicleInsuranceEnquiry.objects.all()
        partners_qs = FinanceInsurancePartner.objects.all()

        total_finance = finance_qs.count()
        total_insurance = insurance_qs.count()
        active_partners = partners_qs.filter(is_active=True).count()

        pending_finance = finance_qs.filter(status__in=[EnquiryStatusChoices.SUBMITTED, EnquiryStatusChoices.UNDER_REVIEW]).count()
        pending_insurance = insurance_qs.filter(status__in=[EnquiryStatusChoices.SUBMITTED, EnquiryStatusChoices.UNDER_REVIEW]).count()

        referred_finance = finance_qs.filter(status=EnquiryStatusChoices.REFERRED).count()
        referred_insurance = insurance_qs.filter(status=EnquiryStatusChoices.REFERRED).count()

        approved_finance = finance_qs.filter(status=EnquiryStatusChoices.APPROVED).count()
        approved_insurance = insurance_qs.filter(status=EnquiryStatusChoices.APPROVED).count()
        pending_partner_applications = PartnerApplication.objects.filter(
            status=PartnerApplicationStatusChoices.PENDING_REVIEW
        ).count()
        pending_quote_reviews = PartnerQuoteSubmission.objects.filter(
            review_status=PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW
        ).count()

        from django.db.models import Count, Sum, Q

        fin_buckets = (
            finance_qs.values('currency')
            .annotate(
                enquiry_count=Count('id'),
                total_requested_loan_amount=Sum('requested_loan_amount'),
            )
            .order_by('currency')
        )
        requested_finance_by_currency = [
            {
                'currency': (row['currency'] or '').strip().upper() or 'UNKNOWN',
                'enquiry_count': row['enquiry_count'],
                'indicative_requested_loan_total': str(row['total_requested_loan_amount'] or Decimal('0.00')),
            }
            for row in fin_buckets
        ]

        quote_buckets = (
            PartnerQuoteSubmission.objects.values('currency')
            .annotate(
                quote_count=Count('id'),
                approved_quote_count=Count('id', filter=Q(review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER)),
                finance_quote_count=Count('id', filter=Q(finance_enquiry__isnull=False)),
                insurance_quote_count=Count('id', filter=Q(insurance_enquiry__isnull=False)),
                indicative_offered_loan_total=Sum('offered_loan_amount'),
                indicative_annual_premium_total=Sum('annual_premium'),
            )
            .order_by('currency')
        )
        indicative_quotes_by_currency = [
            {
                'currency': (row['currency'] or '').strip().upper() or 'UNKNOWN',
                'quote_count': row['quote_count'],
                'approved_quote_count': row['approved_quote_count'],
                'finance_quote_count': row['finance_quote_count'],
                'insurance_quote_count': row['insurance_quote_count'],
                'indicative_offered_loan_total': str(row['indicative_offered_loan_total'] or Decimal('0.00')),
                'indicative_annual_premium_total': str(row['indicative_annual_premium_total'] or Decimal('0.00')),
            }
            for row in quote_buckets
        ]

        return {
            'total_finance_enquiries': total_finance,
            'total_insurance_enquiries': total_insurance,
            'total_active_partners': active_partners,
            'total_pending_assignment': pending_finance + pending_insurance,
            'total_referred': referred_finance + referred_insurance,
            'total_approved': approved_finance + approved_insurance,
            'pending_partner_applications': pending_partner_applications,
            'pending_quote_reviews': pending_quote_reviews,
            'has_payment_or_commission_workflow': False,
            'requested_finance_by_currency': requested_finance_by_currency,
            'indicative_quotes_by_currency': indicative_quotes_by_currency,
            'finance_by_status': {
                'submitted': finance_qs.filter(status=EnquiryStatusChoices.SUBMITTED).count(),
                'under_review': finance_qs.filter(status=EnquiryStatusChoices.UNDER_REVIEW).count(),
                'assigned': finance_qs.filter(status=EnquiryStatusChoices.ASSIGNED).count(),
                'referred': finance_qs.filter(status=EnquiryStatusChoices.REFERRED).count(),
                'partner_responded': finance_qs.filter(status=EnquiryStatusChoices.PARTNER_RESPONDED).count(),
                'approved': approved_finance,
                'rejected': finance_qs.filter(status=EnquiryStatusChoices.REJECTED).count(),
                'completed': finance_qs.filter(status=EnquiryStatusChoices.COMPLETED).count(),
                'cancelled': finance_qs.filter(status=EnquiryStatusChoices.CANCELLED).count(),
            },
            'insurance_by_status': {
                'submitted': insurance_qs.filter(status=EnquiryStatusChoices.SUBMITTED).count(),
                'under_review': insurance_qs.filter(status=EnquiryStatusChoices.UNDER_REVIEW).count(),
                'assigned': insurance_qs.filter(status=EnquiryStatusChoices.ASSIGNED).count(),
                'referred': insurance_qs.filter(status=EnquiryStatusChoices.REFERRED).count(),
                'partner_responded': insurance_qs.filter(status=EnquiryStatusChoices.PARTNER_RESPONDED).count(),
                'approved': approved_insurance,
                'rejected': insurance_qs.filter(status=EnquiryStatusChoices.REJECTED).count(),
                'completed': insurance_qs.filter(status=EnquiryStatusChoices.COMPLETED).count(),
                'cancelled': insurance_qs.filter(status=EnquiryStatusChoices.CANCELLED).count(),
            },
        }

"""Serializers for Phase 7 Finance & Insurance Referral and Enquiry System."""

import re
from decimal import Decimal
from rest_framework import serializers

from apps.marketplace.models import (
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    EmploymentStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    InsuranceTypeChoices,
    PartnerQuoteReviewStatusChoices,
    PartnerQuoteSubmission,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
    VehicleUsageChoices,
)


class FinanceInsurancePartnerSerializer(serializers.ModelSerializer):
    """Full detail view of a Finance / Insurance Referral Partner."""
    partner_type_display = serializers.CharField(source='get_partner_type_display', read_only=True)
    referral_count = serializers.SerializerMethodField()
    is_portal_accessible = serializers.BooleanField(read_only=True)
    organisation_name = serializers.CharField(source='organisation.name', read_only=True, default='')
    organisation_country = serializers.CharField(source='organisation.country', read_only=True, allow_null=True)
    organisation_currency = serializers.SerializerMethodField()

    def get_organisation_currency(self, obj):
        from platform_core.regional import resolve_organisation_currency
        return resolve_organisation_currency(getattr(obj, 'organisation', None))

    class Meta:
        model = FinanceInsurancePartner
        fields = [
            'id',
            'name',
            'partner_type',
            'partner_type_display',
            'company_registration_number',
            'regulator_license_number',
            'sla_response_hours',
            'contact_name',
            'contact_email',
            'contact_phone',
            'website',
            'supported_countries',
            'supported_products',
            'is_active',
            'approval_status',
            'portal_enabled',
            'is_portal_accessible',
            'approved_at',
            'rejection_reason',
            'organisation',
            'organisation_name',
            'organisation_country',
            'organisation_currency',
            'notes',
            'referral_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'approved_at',
            'is_portal_accessible',
            'organisation_name',
            'organisation_country',
            'organisation_currency',
            'created_at',
            'updated_at',
        ]

    def validate_supported_countries(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError('Supported countries must be a list of ISO country codes.')
        normalized = []
        seen = set()
        for item in value:
            code = str(item or '').strip().upper()
            if code and code not in seen:
                seen.add(code)
                normalized.append(code)
        return normalized

    def validate_supported_products(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError('Supported products must be a list of product codes.')
        normalized = []
        seen = set()
        for item in value:
            prod = str(item or '').strip()
            if prod and prod.upper() not in seen:
                seen.add(prod.upper())
                normalized.append(prod)
        return normalized

    def get_referral_count(self, obj) -> int:
        return obj.assigned_finance_enquiries.count() + obj.assigned_insurance_enquiries.count()


class VehicleListingCompactSerializer(serializers.ModelSerializer):
    """Compact snapshot of a vehicle listing for enquiry displays."""
    make_name = serializers.CharField(source='make.name', read_only=True)
    country = serializers.SerializerMethodField()
    primary_image_url = serializers.SerializerMethodField()

    def get_country(self, obj) -> str:
        org = getattr(obj, 'organisation', None)
        org_country = (getattr(org, 'country', '') or '').strip().upper()
        if org_country:
            return org_country
        curr = (getattr(obj, 'currency', '') or '').strip().upper()
        if curr == 'INR':
            return 'IN'
        if curr == 'GBP':
            return 'GB'
        return ''

    class Meta:
        model = VehicleListing
        fields = [
            'id',
            'title',
            'price',
            'currency',
            'year',
            'make_name',
            'model',
            'vin',
            'mileage',
            'fuel_type',
            'transmission',
            'country',
            'primary_image_url',
        ]

    def get_primary_image_url(self, obj) -> str:
        if getattr(obj, 'primary_image_url', ''):
            return obj.primary_image_url
        images = getattr(obj, 'images', [])
        if isinstance(images, list) and images:
            first = images[0]
            if isinstance(first, str):
                return first
            if isinstance(first, dict):
                return first.get('url', '') or first.get('image', '')
        return ''


class EnquiryReferralActivitySerializer(serializers.ModelSerializer):
    """Serializer for finance/insurance enquiry activity log entries.

    Normalizes nullable actor, partner, and activity_type values and exposes
    both the canonical `activity_type` field and the `action_type` alias.
    """
    activity_type = serializers.SerializerMethodField()
    activity_type_display = serializers.SerializerMethodField()
    action_type = serializers.SerializerMethodField()
    actor_email = serializers.SerializerMethodField()
    actor_name = serializers.SerializerMethodField()
    partner_name = serializers.SerializerMethodField()

    class Meta:
        model = EnquiryReferralActivity
        fields = [
            'id',
            'activity_type',
            'activity_type_display',
            'action_type',
            'actor_email',
            'actor_name',
            'from_status',
            'to_status',
            'partner_name',
            'notes',
            'is_internal',
            'visibility_scope',
            'created_at',
        ]
        read_only_fields = fields

    def get_activity_type(self, obj) -> str:
        return (obj.activity_type or '').strip()

    def get_activity_type_display(self, obj) -> str:
        if not obj.activity_type:
            return ''
        return obj.get_activity_type_display() or obj.activity_type.replace('_', ' ').title()

    def get_action_type(self, obj) -> str:
        return (obj.activity_type or '').strip()

    def get_actor_email(self, obj) -> str:
        return obj.actor.email if obj.actor else ''

    def get_actor_name(self, obj) -> str:
        if not obj.actor:
            return ''
        full_name = obj.actor.get_full_name() if hasattr(obj.actor, 'get_full_name') else ''
        return (full_name or '').strip()

    def get_partner_name(self, obj) -> str:
        return obj.partner.name if obj.partner else ''


# -----------------------------------------------------------------------------
# Finance Enquiry Serializers
# -----------------------------------------------------------------------------

class VehicleFinanceEnquiryBuyerSerializer(serializers.ModelSerializer):
    """Buyer-facing view of a vehicle finance enquiry.

    Strictly excludes internal staff notes, staff assigner identity, private partner data,
    and unapproved/rejected partner quote drafts.
    """
    listing = VehicleListingCompactSerializer(read_only=True)
    country = serializers.SerializerMethodField()
    partner_name = serializers.CharField(source='assigned_partner.name', read_only=True, default='')
    employment_status_display = serializers.CharField(source='get_employment_status_display', read_only=True)
    approved_quote = serializers.SerializerMethodField()
    partner_quote_details = serializers.SerializerMethodField()

    def get_country(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        return FinanceInsuranceService.resolve_enquiry_country(obj)

    class Meta:
        model = VehicleFinanceEnquiry
        fields = [
            'id',
            'enquiry_number',
            'listing',
            'requested_loan_amount',
            'loan_tenure_months',
            'down_payment_amount',
            'currency',
            'country',
            'employment_status',
            'employment_status_display',
            'annual_income_range',
            'buyer_notes',
            'buyer_phone',
            'share_contact_with_partner',
            'status',
            'partner_name',
            'partner_quote_details',
            'approved_quote',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_approved_quote(self, obj):
        quote = (
            obj.quote_submissions.filter(
                review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER
            )
            .select_related('partner')
            .order_by('-version')
            .first()
        )
        if not quote:
            return None
        return {
            'id': str(quote.id),
            'version': quote.version,
            'partner_name': quote.partner.name,
            'external_reference': quote.external_reference,
            'currency': quote.currency,
            'offered_loan_amount': str(quote.offered_loan_amount) if quote.offered_loan_amount is not None else None,
            'deposit_required': str(quote.deposit_required) if quote.deposit_required is not None else None,
            'interest_rate_percent': str(quote.interest_rate_percent) if quote.interest_rate_percent is not None else None,
            'apr_percent': str(quote.apr_percent) if quote.apr_percent is not None else None,
            'loan_term_months': quote.loan_term_months,
            'monthly_instalment': str(quote.monthly_instalment) if quote.monthly_instalment is not None else None,
            'arrangement_fee': str(quote.arrangement_fee) if quote.arrangement_fee is not None else None,
            'total_payable': str(quote.total_payable) if quote.total_payable is not None else None,
            'conditions': quote.conditions,
            'valid_until': quote.valid_until.isoformat(),
            'published_at': quote.published_at.isoformat() if quote.published_at else None,
        }

    def get_partner_quote_details(self, obj):
        if obj.quote_submissions.exists():
            if not obj.quote_submissions.filter(review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER).exists():
                return {}
        return obj.partner_quote_details or {}


class VehicleFinanceEnquiryStaffSerializer(serializers.ModelSerializer):
    """Staff & Admin complete view of a finance enquiry with full activity logs and internal notes."""
    listing = VehicleListingCompactSerializer(read_only=True)
    country = serializers.SerializerMethodField()
    buyer_email = serializers.CharField(source='buyer.email', read_only=True)
    buyer_name = serializers.CharField(source='buyer.get_full_name', read_only=True)
    assigned_partner = FinanceInsurancePartnerSerializer(read_only=True)
    assigned_partner_name = serializers.SerializerMethodField()
    assigned_by_email = serializers.CharField(source='assigned_by.email', read_only=True, default='')
    employment_status_display = serializers.CharField(source='get_employment_status_display', read_only=True)
    activities = EnquiryReferralActivitySerializer(many=True, read_only=True)
    quote_submissions = serializers.SerializerMethodField()

    def get_country(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        return FinanceInsuranceService.resolve_enquiry_country(obj)

    class Meta:
        model = VehicleFinanceEnquiry
        fields = [
            'id',
            'enquiry_number',
            'buyer',
            'buyer_email',
            'buyer_name',
            'listing',
            'requested_loan_amount',
            'loan_tenure_months',
            'down_payment_amount',
            'currency',
            'country',
            'employment_status',
            'employment_status_display',
            'annual_income_range',
            'buyer_notes',
            'buyer_phone',
            'share_contact_with_partner',
            'status',
            'assigned_partner',
            'assigned_partner_name',
            'assigned_by_email',
            'assigned_at',
            'referred_at',
            'partner_responded_at',
            'partner_quote_details',
            'quote_submissions',
            'staff_internal_notes',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'activities',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_assigned_partner_name(self, obj) -> str:
        return obj.assigned_partner.name if obj.assigned_partner else ''

    def get_quote_submissions(self, obj):
        from apps.marketplace.partner_portal_serializers import PartnerQuoteSubmissionSerializer
        qs = obj.quote_submissions.select_related('partner', 'submitted_by', 'reviewed_by').order_by('-version')
        return PartnerQuoteSubmissionSerializer(qs, many=True).data


class VehicleFinanceEnquiryCreateSerializer(serializers.Serializer):
    """Buyer payload to submit a new finance enquiry."""
    listing_id = serializers.UUIDField(required=True)
    requested_loan_amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        min_value=Decimal('1.00'),
        error_messages={
            'min_value': 'Requested loan amount must be at least 1.00.',
            'invalid': 'Please enter a valid requested loan amount.',
        },
    )
    loan_tenure_months = serializers.IntegerField(
        default=36,
        min_value=6,
        max_value=84,
        error_messages={
            'min_value': 'Loan tenure must be at least 6 months.',
            'max_value': 'Loan tenure cannot exceed 84 months.',
            'invalid': 'Please choose a valid loan tenure in months.',
        },
    )
    down_payment_amount = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        min_value=Decimal('0.00'),
        error_messages={
            'min_value': 'Down payment amount cannot be negative.',
            'invalid': 'Please enter a valid down payment amount.',
        },
    )
    currency = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    employment_status = serializers.ChoiceField(
        choices=EmploymentStatusChoices.choices,
        default=EmploymentStatusChoices.FULL_TIME,
        error_messages={
            'invalid_choice': (
                'Please select a valid employment status: '
                'Employed (Full-Time), Employed (Part-Time), '
                'Self-Employed / Business Owner, Retired, or Other.'
            ),
        },
    )
    annual_income_range = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    buyer_notes = serializers.CharField(max_length=2000, required=False, allow_blank=True, default='')
    buyer_phone = serializers.CharField(max_length=30, required=False, allow_blank=True, default='')
    share_contact_with_partner = serializers.BooleanField(required=False, default=False)

    def validate_currency(self, value: str) -> str:
        cleaned = (value or '').strip().upper()
        if cleaned and cleaned not in ('GBP', 'INR'):
            raise serializers.ValidationError(
                'Unsupported currency. Financing is only available in GBP or INR.'
            )
        return cleaned

    def validate_buyer_phone(self, value: str) -> str:
        cleaned = (value or '').strip()
        if not cleaned:
            return ''
        if not re.match(r'^[0-9+\-\s().]+$', cleaned):
            raise serializers.ValidationError(
                'Please enter a valid contact phone number.'
            )
        digits = re.sub(r'\D', '', cleaned)
        if len(digits) < 7 or len(digits) > 20:
            raise serializers.ValidationError(
                'Contact phone number must contain between 7 and 20 digits.'
            )
        return cleaned

    def validate_annual_income_range(self, value: str) -> str:
        return (value or '').strip()

    def validate_buyer_notes(self, value: str) -> str:
        return (value or '').strip()


# -----------------------------------------------------------------------------
# Insurance Enquiry Serializers
# -----------------------------------------------------------------------------

class VehicleInsuranceEnquiryBuyerSerializer(serializers.ModelSerializer):
    """Buyer-facing view of a vehicle insurance quote enquiry.

    Strictly excludes internal staff notes, staff assigner identity,
    and unapproved/rejected partner quote drafts.
    """
    listing = VehicleListingCompactSerializer(read_only=True)
    currency = serializers.SerializerMethodField()
    country = serializers.SerializerMethodField()
    partner_name = serializers.CharField(source='assigned_partner.name', read_only=True, default='')
    approved_quote = serializers.SerializerMethodField()
    partner_quote_details = serializers.SerializerMethodField()

    def get_currency(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        return FinanceInsuranceService.resolve_listing_authoritative_currency(getattr(obj, 'listing', None))

    def get_country(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        return FinanceInsuranceService.resolve_enquiry_country(obj)

    class Meta:
        model = VehicleInsuranceEnquiry
        fields = [
            'id',
            'enquiry_number',
            'listing',
            'currency',
            'country',
            'insurance_type',
            'vehicle_usage',
            'estimated_annual_mileage',
            'coverage_start_date',
            'driver_license_years',
            'no_claims_bonus_years',
            'buyer_notes',
            'buyer_phone',
            'share_contact_with_partner',
            'status',
            'partner_name',
            'partner_quote_details',
            'approved_quote',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_approved_quote(self, obj):
        quote = (
            obj.quote_submissions.filter(
                review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER
            )
            .select_related('partner')
            .order_by('-version')
            .first()
        )
        if not quote:
            return None
        return {
            'id': str(quote.id),
            'version': quote.version,
            'partner_name': quote.partner.name,
            'external_reference': quote.external_reference,
            'currency': quote.currency,
            'annual_premium': str(quote.annual_premium) if quote.annual_premium is not None else None,
            'monthly_premium': str(quote.monthly_premium) if quote.monthly_premium is not None else None,
            'excess_amount': str(quote.excess_amount) if quote.excess_amount is not None else None,
            'policy_term_months': quote.policy_term_months,
            'insurer_name': quote.insurer_name,
            'coverage_summary': quote.coverage_summary,
            'conditions': quote.conditions,
            'valid_until': quote.valid_until.isoformat(),
            'published_at': quote.published_at.isoformat() if quote.published_at else None,
        }

    def get_partner_quote_details(self, obj):
        if obj.quote_submissions.exists():
            if not obj.quote_submissions.filter(review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER).exists():
                return {}
        return obj.partner_quote_details or {}


class VehicleInsuranceEnquiryStaffSerializer(serializers.ModelSerializer):
    """Staff & Admin complete view of an insurance enquiry with full activity logs and internal notes."""
    listing = VehicleListingCompactSerializer(read_only=True)
    currency = serializers.SerializerMethodField()
    country = serializers.SerializerMethodField()
    buyer_email = serializers.CharField(source='buyer.email', read_only=True)
    buyer_name = serializers.CharField(source='buyer.get_full_name', read_only=True)
    assigned_partner = FinanceInsurancePartnerSerializer(read_only=True)
    assigned_partner_name = serializers.SerializerMethodField()
    assigned_by_email = serializers.CharField(source='assigned_by.email', read_only=True, default='')
    insurance_type_display = serializers.CharField(source='get_insurance_type_display', read_only=True)
    vehicle_usage_display = serializers.CharField(source='get_vehicle_usage_display', read_only=True)
    activities = EnquiryReferralActivitySerializer(many=True, read_only=True)
    quote_submissions = serializers.SerializerMethodField()

    def get_currency(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        return FinanceInsuranceService.resolve_listing_authoritative_currency(getattr(obj, 'listing', None))

    def get_country(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        return FinanceInsuranceService.resolve_enquiry_country(obj)

    class Meta:
        model = VehicleInsuranceEnquiry
        fields = [
            'id',
            'enquiry_number',
            'buyer',
            'buyer_email',
            'buyer_name',
            'listing',
            'currency',
            'country',
            'insurance_type',
            'insurance_type_display',
            'vehicle_usage',
            'vehicle_usage_display',
            'estimated_annual_mileage',
            'coverage_start_date',
            'driver_license_years',
            'no_claims_bonus_years',
            'buyer_notes',
            'buyer_phone',
            'share_contact_with_partner',
            'status',
            'assigned_partner',
            'assigned_partner_name',
            'assigned_by_email',
            'assigned_at',
            'referred_at',
            'partner_responded_at',
            'partner_quote_details',
            'quote_submissions',
            'staff_internal_notes',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'activities',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_assigned_partner_name(self, obj) -> str:
        return obj.assigned_partner.name if obj.assigned_partner else ''

    def get_quote_submissions(self, obj):
        from apps.marketplace.partner_portal_serializers import PartnerQuoteSubmissionSerializer
        qs = obj.quote_submissions.select_related('partner', 'submitted_by', 'reviewed_by').order_by('-version')
        return PartnerQuoteSubmissionSerializer(qs, many=True).data


class VehicleInsuranceEnquiryCreateSerializer(serializers.Serializer):
    """Buyer payload to submit a new insurance quote enquiry."""
    listing_id = serializers.UUIDField(required=True)
    insurance_type = serializers.ChoiceField(choices=InsuranceTypeChoices.choices, default=InsuranceTypeChoices.COMPREHENSIVE)
    vehicle_usage = serializers.ChoiceField(choices=VehicleUsageChoices.choices, default=VehicleUsageChoices.PERSONAL)
    estimated_annual_mileage = serializers.IntegerField(default=10000, min_value=500, max_value=200000)
    coverage_start_date = serializers.DateField(required=False, allow_null=True)
    driver_license_years = serializers.IntegerField(default=5, min_value=0, max_value=70)
    no_claims_bonus_years = serializers.IntegerField(default=3, min_value=0, max_value=40)
    buyer_notes = serializers.CharField(required=False, allow_blank=True, default='')
    buyer_phone = serializers.CharField(max_length=30, required=False, allow_blank=True, default='')
    share_contact_with_partner = serializers.BooleanField(required=False, default=False)


# -----------------------------------------------------------------------------
# Action Payloads
# -----------------------------------------------------------------------------

class EnquiryCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default='')


class EnquiryAssignPartnerSerializer(serializers.Serializer):
    partner_id = serializers.UUIDField(required=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')


class EnquiryStatusUpdateSerializer(serializers.Serializer):
    new_status = serializers.ChoiceField(choices=EnquiryStatusChoices.choices, required=True)
    partner_quote_details = serializers.DictField(required=False, default=dict)
    staff_internal_notes = serializers.CharField(required=False, allow_blank=True, default='')
    buyer_visible_remarks = serializers.CharField(required=False, allow_blank=True, default='')

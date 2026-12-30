"""Serializers for External Finance & Insurance Partner Portal, Onboarding, and Quote Review."""

from decimal import Decimal
from django.utils import timezone
from rest_framework import serializers

from apps.marketplace.finance_insurance_serializers import (
    EnquiryReferralActivitySerializer,
    VehicleListingCompactSerializer,
)
from apps.marketplace.models import (
    EnquiryReferralActivity,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    PartnerApplication,
    PartnerInviteToken,
    PartnerQuoteReviewStatusChoices,
    PartnerQuoteSubmission,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
)
from apps.organisations.models import OrganisationMembership


def _mask_email(email: str) -> str:
    if not email or '@' not in email:
        return ''
    local, domain = email.split('@', 1)
    if len(local) <= 1:
        return f"*@{domain}"
    return f"{local[0]}***@{domain}"


def _mask_phone(phone: str) -> str:
    cleaned = (phone or '').strip()
    if not cleaned:
        return ''
    if len(cleaned) <= 4:
        return '****'
    return f"***{cleaned[-4:]}"


class PartnerApplicationCreateSerializer(serializers.Serializer):
    company_name = serializers.CharField(max_length=255, required=True)
    company_registration_number = serializers.CharField(max_length=50, required=True)
    partner_type = serializers.ChoiceField(
        choices=FinanceInsurancePartnerTypeChoices.choices,
        default=FinanceInsurancePartnerTypeChoices.FINANCE,
    )
    contact_name = serializers.CharField(max_length=150, required=True)
    contact_email = serializers.EmailField(required=True)
    contact_phone = serializers.CharField(max_length=30, required=False, allow_blank=True, default='')
    website = serializers.URLField(required=False, allow_blank=True, default='')
    supported_countries = serializers.ListField(
        child=serializers.CharField(max_length=5),
        required=False,
        default=list,
    )
    supported_products = serializers.ListField(
        child=serializers.CharField(max_length=64),
        required=False,
        default=list,
    )
    regulator_license_number = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    compliance_documents = serializers.ListField(
        child=serializers.DictField(),
        required=False,
        default=list,
    )

    def validate_supported_countries(self, value):
        cleaned = []
        seen = set()
        for item in value or []:
            code = str(item or '').strip().upper()
            if code and code not in seen:
                seen.add(code)
                cleaned.append(code)
        return cleaned

    def validate_supported_products(self, value):
        cleaned = []
        seen = set()
        for item in value or []:
            prod = str(item or '').strip().upper()
            if prod and prod not in seen:
                seen.add(prod)
                cleaned.append(prod)
        return cleaned


class PartnerApplicationSerializer(serializers.ModelSerializer):
    applicant_email = serializers.EmailField(source='applicant_user.email', read_only=True)
    reviewed_by_email = serializers.EmailField(source='reviewed_by.email', read_only=True, default='')
    created_partner_id = serializers.UUIDField(source='created_partner.id', read_only=True, default=None)

    class Meta:
        model = PartnerApplication
        fields = [
            'id',
            'applicant_user',
            'applicant_email',
            'company_name',
            'company_registration_number',
            'partner_type',
            'contact_name',
            'contact_email',
            'contact_phone',
            'website',
            'supported_countries',
            'supported_products',
            'regulator_license_number',
            'compliance_documents',
            'status',
            'reviewed_by_email',
            'reviewed_at',
            'review_notes',
            'created_partner_id',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


class PartnerInviteCreateSerializer(serializers.Serializer):
    invited_email = serializers.EmailField(required=True)
    intended_org_role = serializers.ChoiceField(
        choices=PartnerInviteToken.IntendedOrgRoleChoices.choices,
        default=PartnerInviteToken.IntendedOrgRoleChoices.MEMBER,
    )
    enable_portal = serializers.BooleanField(required=False, default=False)


class PartnerInviteRecordSerializer(serializers.ModelSerializer):
    """Public/admin safe view of partner invitations; NEVER exposes token_hash."""
    partner_name = serializers.CharField(source='partner.name', read_only=True)
    invited_by_email = serializers.EmailField(source='invited_by.email', read_only=True, default='')
    status = serializers.SerializerMethodField()

    class Meta:
        model = PartnerInviteToken
        fields = [
            'id',
            'partner',
            'partner_name',
            'invited_email',
            'intended_org_role',
            'status',
            'expires_at',
            'consumed_at',
            'revoked_at',
            'invited_by_email',
            'created_at',
        ]
        read_only_fields = fields

    def get_status(self, obj) -> str:
        if obj.revoked_at is not None:
            return 'REVOKED'
        if obj.consumed_at is not None:
            return 'ACCEPTED'
        if obj.expires_at < timezone.now():
            return 'EXPIRED'
        return 'PENDING'


class PartnerAcceptInviteSerializer(serializers.Serializer):
    token = serializers.CharField(required=True, trim_whitespace=True)
    new_password = serializers.CharField(required=False, allow_blank=True, default='', write_only=True)
    current_password = serializers.CharField(required=False, allow_blank=True, default='', write_only=True)
    first_name = serializers.CharField(required=False, allow_blank=True, default='', max_length=150)
    last_name = serializers.CharField(required=False, allow_blank=True, default='', max_length=150)


class PartnerPortalProfileSerializer(serializers.ModelSerializer):
    """Partner-facing profile view permitting edits ONLY to non-governance contact fields."""
    partner_type_display = serializers.CharField(source='get_partner_type_display', read_only=True)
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
            'supported_countries',
            'supported_products',
            'is_active',
            'approval_status',
            'portal_enabled',
            'organisation_name',
            'organisation_country',
            'organisation_currency',
            'contact_name',
            'contact_email',
            'contact_phone',
            'website',
            'notes',
            'approved_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'name',
            'partner_type',
            'partner_type_display',
            'company_registration_number',
            'regulator_license_number',
            'sla_response_hours',
            'supported_countries',
            'supported_products',
            'is_active',
            'approval_status',
            'portal_enabled',
            'organisation_name',
            'organisation_country',
            'organisation_currency',
            'approved_at',
            'created_at',
            'updated_at',
        ]


class PartnerTeamMemberSerializer(serializers.ModelSerializer):
    user_id = serializers.UUIDField(source='user.id', read_only=True)
    email = serializers.EmailField(source='user.email', read_only=True)
    full_name = serializers.CharField(source='user.full_name', read_only=True)

    class Meta:
        model = OrganisationMembership
        fields = ['id', 'user_id', 'email', 'full_name', 'role', 'is_active', 'joined_at']
        read_only_fields = fields


class PartnerQuoteSubmissionSerializer(serializers.ModelSerializer):
    """Quote submission representation for Partner Portal and Staff Review queues."""
    partner_name = serializers.CharField(source='partner.name', read_only=True)
    enquiry_type = serializers.SerializerMethodField()
    enquiry_id = serializers.SerializerMethodField()
    enquiry_number = serializers.SerializerMethodField()
    country = serializers.SerializerMethodField()
    submitted_by_email = serializers.EmailField(source='submitted_by.email', read_only=True, default='')
    reviewed_by_email = serializers.EmailField(source='reviewed_by.email', read_only=True, default='')

    class Meta:
        model = PartnerQuoteSubmission
        fields = [
            'id',
            'enquiry_type',
            'enquiry_id',
            'enquiry_number',
            'country',
            'finance_enquiry',
            'insurance_enquiry',
            'partner',
            'partner_name',
            'submitted_by_email',
            'version',
            'external_reference',
            'currency',
            'offered_loan_amount',
            'deposit_required',
            'interest_rate_percent',
            'apr_percent',
            'loan_term_months',
            'monthly_instalment',
            'arrangement_fee',
            'total_payable',
            'annual_premium',
            'monthly_premium',
            'excess_amount',
            'policy_term_months',
            'coverage_summary',
            'insurer_name',
            'conditions',
            'partner_remarks',
            'valid_until',
            'raw_terms',
            'review_status',
            'reviewed_by_email',
            'reviewed_at',
            'review_notes',
            'published_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

    def get_enquiry_type(self, obj) -> str:
        return 'FINANCE' if obj.finance_enquiry_id else 'INSURANCE'

    def get_enquiry_id(self, obj) -> str:
        return str(obj.finance_enquiry_id or obj.insurance_enquiry_id or '')

    def get_enquiry_number(self, obj) -> str:
        if obj.finance_enquiry_id and obj.finance_enquiry:
            return obj.finance_enquiry.enquiry_number
        if obj.insurance_enquiry_id and obj.insurance_enquiry:
            return obj.insurance_enquiry.enquiry_number
        return ''

    def get_country(self, obj) -> str:
        from apps.marketplace.finance_insurance_service import FinanceInsuranceService
        enquiry = obj.finance_enquiry if obj.finance_enquiry_id else obj.insurance_enquiry
        return FinanceInsuranceService.resolve_enquiry_country(enquiry) if enquiry else ''


class PartnerQuoteCreateSerializer(serializers.Serializer):
    """Strict input validation for finance or insurance quote submissions by external partners."""
    external_reference = serializers.CharField(max_length=120, required=False, allow_blank=True, default='')
    currency = serializers.ChoiceField(choices=[('GBP', 'GBP'), ('INR', 'INR')], required=False)
    valid_until = serializers.DateField(required=True)
    conditions = serializers.CharField(required=False, allow_blank=True, default='', max_length=2000)
    partner_remarks = serializers.CharField(required=False, allow_blank=True, default='', max_length=2000)
    raw_terms = serializers.DictField(required=False, default=dict)

    # Finance terms
    offered_loan_amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1.00'), required=False, allow_null=True)
    deposit_required = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.00'), required=False, allow_null=True)
    interest_rate_percent = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=Decimal('0.00'), max_value=Decimal('99.99'), required=False, allow_null=True)
    apr_percent = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=Decimal('0.00'), max_value=Decimal('99.99'), required=False, allow_null=True)
    loan_term_months = serializers.IntegerField(min_value=6, max_value=120, required=False, allow_null=True)
    monthly_instalment = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1.00'), required=False, allow_null=True)
    arrangement_fee = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.00'), required=False, allow_null=True)
    total_payable = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal('1.00'), required=False, allow_null=True)

    # Insurance terms
    annual_premium = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1.00'), required=False, allow_null=True)
    monthly_premium = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1.00'), required=False, allow_null=True)
    excess_amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.00'), required=False, allow_null=True)
    policy_term_months = serializers.IntegerField(min_value=1, max_value=60, required=False, allow_null=True)
    insurer_name = serializers.CharField(max_length=150, required=False, allow_blank=True, default='')
    coverage_summary = serializers.DictField(required=False, default=dict)

    def validate(self, attrs):
        enquiry_kind = (self.context.get('enquiry_type') or '').upper()
        if attrs['valid_until'] < timezone.localdate():
            raise serializers.ValidationError({'valid_until': 'Quote validity date cannot be in the past.'})

        if enquiry_kind == 'FINANCE':
            required = ['offered_loan_amount', 'apr_percent', 'loan_term_months', 'monthly_instalment']
            missing = [f for f in required if attrs.get(f) is None]
            if missing:
                raise serializers.ValidationError({f: 'This finance quote field is required.' for f in missing})
            if any(attrs.get(f) is not None for f in ('annual_premium', 'monthly_premium', 'excess_amount', 'policy_term_months')):
                raise serializers.ValidationError('Insurance-specific quote fields are not valid on a finance enquiry.')
        elif enquiry_kind == 'INSURANCE':
            required = ['annual_premium', 'excess_amount', 'policy_term_months']
            missing = [f for f in required if attrs.get(f) is None]
            if missing:
                raise serializers.ValidationError({f: 'This insurance quote field is required.' for f in missing})
            if any(attrs.get(f) is not None for f in ('offered_loan_amount', 'apr_percent', 'loan_term_months', 'monthly_instalment')):
                raise serializers.ValidationError('Finance-specific quote fields are not valid on an insurance enquiry.')
        return attrs


def serialize_partner_enquiry(
    enquiry,
    *,
    partner: FinanceInsurancePartner,
    include_detail: bool = False,
) -> dict:
    """Builds PII-protected, tenant-scoped representation for Partner Portal views."""
    is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
    listing_data = VehicleListingCompactSerializer(enquiry.listing).data if enquiry.listing_id else None
    sla_deadline = (
        enquiry.referred_at + timezone.timedelta(hours=partner.sla_response_hours)
        if enquiry.referred_at
        else None
    )
    is_overdue = bool(
        sla_deadline and enquiry.status == 'REFERRED' and timezone.now() > sla_deadline
    )

    consented = bool(getattr(enquiry, 'share_contact_with_partner', False))
    buyer_email = enquiry.buyer.email if (consented and enquiry.buyer_id) else _mask_email(getattr(enquiry.buyer, 'email', ''))
    buyer_phone = enquiry.buyer_phone if consented else _mask_phone(enquiry.buyer_phone)
    first_name = (getattr(enquiry.buyer, 'first_name', '') or '').strip()
    last_name = (getattr(enquiry.buyer, 'last_name', '') or '').strip()
    buyer_display = (
        f"{first_name} {last_name}".strip()
        if consented and (first_name or last_name)
        else (f"{first_name} {last_name[:1]}." if first_name and last_name else first_name or f"Buyer ({enquiry.enquiry_number})")
    )

    from apps.marketplace.finance_insurance_service import FinanceInsuranceService

    enquiry_currency = (
        (getattr(enquiry, 'currency', '') or '').strip().upper()
        or FinanceInsuranceService.resolve_listing_authoritative_currency(getattr(enquiry, 'listing', None))
    )
    enquiry_country = FinanceInsuranceService.resolve_enquiry_country(enquiry)

    payload: dict = {
        'id': str(enquiry.id),
        'enquiry_type': 'FINANCE' if is_finance else 'INSURANCE',
        'enquiry_number': enquiry.enquiry_number,
        'status': enquiry.status,
        'listing': listing_data,
        'currency': enquiry_currency,
        'country': enquiry_country,
        'referred_at': enquiry.referred_at.isoformat() if enquiry.referred_at else None,
        'response_deadline_at': sla_deadline.isoformat() if sla_deadline else None,
        'is_sla_overdue': is_overdue,
        'partner_responded_at': enquiry.partner_responded_at.isoformat() if enquiry.partner_responded_at else None,
        'share_contact_with_partner': consented,
        'buyer_display_name': buyer_display,
        'buyer_email': buyer_email,
        'buyer_phone': buyer_phone,
        'created_at': enquiry.created_at.isoformat(),
        'updated_at': enquiry.updated_at.isoformat(),
    }

    if is_finance:
        payload['underwriting'] = {
            'requested_loan_amount': str(enquiry.requested_loan_amount),
            'loan_tenure_months': enquiry.loan_tenure_months,
            'down_payment_amount': str(enquiry.down_payment_amount),
            'employment_status': enquiry.employment_status,
            'employment_status_display': enquiry.get_employment_status_display(),
            'annual_income_range': enquiry.annual_income_range,
            'buyer_notes': enquiry.buyer_notes,
        }
    else:
        payload['underwriting'] = {
            'insurance_type': enquiry.insurance_type,
            'insurance_type_display': enquiry.get_insurance_type_display(),
            'vehicle_usage': enquiry.vehicle_usage,
            'vehicle_usage_display': enquiry.get_vehicle_usage_display(),
            'estimated_annual_mileage': enquiry.estimated_annual_mileage,
            'coverage_start_date': enquiry.coverage_start_date.isoformat() if enquiry.coverage_start_date else None,
            'driver_license_years': enquiry.driver_license_years,
            'no_claims_bonus_years': enquiry.no_claims_bonus_years,
            'buyer_notes': enquiry.buyer_notes,
        }

    quotes_qs = enquiry.quote_submissions.filter(partner=partner).select_related('partner', 'submitted_by', 'reviewed_by').order_by('-version')
    payload['latest_quote_status'] = quotes_qs.first().review_status if quotes_qs.exists() else None
    payload['quote_count'] = quotes_qs.count()

    if include_detail:
        visible_activities = enquiry.activities.filter(
            visibility_scope__in=[
                EnquiryReferralActivity.VisibilityScopeChoices.PARTNER_AND_STAFF,
                EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
            ]
        ).select_related('partner', 'actor').order_by('-created_at')
        payload['activities'] = [
            {
                'id': str(act.id),
                'activity_type': act.activity_type,
                'activity_type_display': act.get_activity_type_display(),
                'from_status': act.from_status,
                'to_status': act.to_status,
                'partner_name': act.partner.name if act.partner else '',
                'visibility_scope': act.visibility_scope,
                'notes': act.notes,
                'created_at': act.created_at.isoformat(),
            }
            for act in visible_activities
        ]
        payload['quotes'] = PartnerQuoteSubmissionSerializer(quotes_qs, many=True).data

    return payload

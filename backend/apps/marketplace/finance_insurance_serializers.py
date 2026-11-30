"""Serializers for Phase 7 Finance & Insurance Referral and Enquiry System."""

from decimal import Decimal
from rest_framework import serializers

from apps.marketplace.models import (
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    EmploymentStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    InsuranceTypeChoices,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
    VehicleUsageChoices,
)


class FinanceInsurancePartnerSerializer(serializers.ModelSerializer):
    """Full detail view of a Finance / Insurance Referral Partner."""
    referral_count = serializers.SerializerMethodField()

    class Meta:
        model = FinanceInsurancePartner
        fields = [
            'id',
            'name',
            'partner_type',
            'company_registration_number',
            'contact_name',
            'contact_email',
            'contact_phone',
            'website',
            'supported_countries',
            'supported_products',
            'is_active',
            'organisation',
            'notes',
            'referral_count',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def get_referral_count(self, obj) -> int:
        return obj.assigned_finance_enquiries.count() + obj.assigned_insurance_enquiries.count()


class VehicleListingCompactSerializer(serializers.ModelSerializer):
    """Compact snapshot of a vehicle listing for enquiry displays."""
    make_name = serializers.CharField(source='make.name', read_only=True)
    country = serializers.CharField(source='organisation.country', read_only=True, default='GB')
    primary_image_url = serializers.SerializerMethodField()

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
    actor_email = serializers.CharField(source='actor.email', read_only=True)
    partner_name = serializers.CharField(source='partner.name', read_only=True)

    class Meta:
        model = EnquiryReferralActivity
        fields = [
            'id',
            'activity_type',
            'actor_email',
            'from_status',
            'to_status',
            'partner_name',
            'notes',
            'is_internal',
            'created_at',
        ]


# -----------------------------------------------------------------------------
# Finance Enquiry Serializers
# -----------------------------------------------------------------------------

class VehicleFinanceEnquiryBuyerSerializer(serializers.ModelSerializer):
    """Buyer-facing view of a vehicle finance enquiry.

    Strictly excludes internal staff notes, staff assigner identity, and private partner data.
    """
    listing = VehicleListingCompactSerializer(read_only=True)
    partner_name = serializers.CharField(source='assigned_partner.name', read_only=True, default='')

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
            'employment_status',
            'annual_income_range',
            'buyer_notes',
            'buyer_phone',
            'status',
            'partner_name',
            'partner_quote_details',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


class VehicleFinanceEnquiryStaffSerializer(serializers.ModelSerializer):
    """Staff & Admin complete view of a finance enquiry with full activity logs and internal notes."""
    listing = VehicleListingCompactSerializer(read_only=True)
    buyer_email = serializers.CharField(source='buyer.email', read_only=True)
    buyer_name = serializers.CharField(source='buyer.get_full_name', read_only=True)
    assigned_partner = FinanceInsurancePartnerSerializer(read_only=True)
    assigned_by_email = serializers.CharField(source='assigned_by.email', read_only=True, default='')
    activities = EnquiryReferralActivitySerializer(many=True, read_only=True)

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
            'employment_status',
            'annual_income_range',
            'buyer_notes',
            'buyer_phone',
            'status',
            'assigned_partner',
            'assigned_by_email',
            'assigned_at',
            'referred_at',
            'partner_responded_at',
            'partner_quote_details',
            'staff_internal_notes',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'activities',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


class VehicleFinanceEnquiryCreateSerializer(serializers.Serializer):
    """Buyer payload to submit a new finance enquiry."""
    listing_id = serializers.UUIDField(required=True)
    requested_loan_amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('1.00'))
    loan_tenure_months = serializers.IntegerField(default=36, min_value=6, max_value=84)
    down_payment_amount = serializers.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), min_value=Decimal('0.00'))
    employment_status = serializers.ChoiceField(choices=EmploymentStatusChoices.choices, default=EmploymentStatusChoices.FULL_TIME)
    annual_income_range = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    buyer_notes = serializers.CharField(required=False, allow_blank=True, default='')
    buyer_phone = serializers.CharField(max_length=30, required=False, allow_blank=True, default='')


# -----------------------------------------------------------------------------
# Insurance Enquiry Serializers
# -----------------------------------------------------------------------------

class VehicleInsuranceEnquiryBuyerSerializer(serializers.ModelSerializer):
    """Buyer-facing view of a vehicle insurance quote enquiry.

    Strictly excludes internal staff notes and staff assigner identity.
    """
    listing = VehicleListingCompactSerializer(read_only=True)
    partner_name = serializers.CharField(source='assigned_partner.name', read_only=True, default='')

    class Meta:
        model = VehicleInsuranceEnquiry
        fields = [
            'id',
            'enquiry_number',
            'listing',
            'insurance_type',
            'vehicle_usage',
            'estimated_annual_mileage',
            'coverage_start_date',
            'driver_license_years',
            'no_claims_bonus_years',
            'buyer_notes',
            'buyer_phone',
            'status',
            'partner_name',
            'partner_quote_details',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


class VehicleInsuranceEnquiryStaffSerializer(serializers.ModelSerializer):
    """Staff & Admin complete view of an insurance enquiry with full activity logs and internal notes."""
    listing = VehicleListingCompactSerializer(read_only=True)
    buyer_email = serializers.CharField(source='buyer.email', read_only=True)
    buyer_name = serializers.CharField(source='buyer.get_full_name', read_only=True)
    assigned_partner = FinanceInsurancePartnerSerializer(read_only=True)
    assigned_by_email = serializers.CharField(source='assigned_by.email', read_only=True, default='')
    activities = EnquiryReferralActivitySerializer(many=True, read_only=True)

    class Meta:
        model = VehicleInsuranceEnquiry
        fields = [
            'id',
            'enquiry_number',
            'buyer',
            'buyer_email',
            'buyer_name',
            'listing',
            'insurance_type',
            'vehicle_usage',
            'estimated_annual_mileage',
            'coverage_start_date',
            'driver_license_years',
            'no_claims_bonus_years',
            'buyer_notes',
            'buyer_phone',
            'status',
            'assigned_partner',
            'assigned_by_email',
            'assigned_at',
            'referred_at',
            'partner_responded_at',
            'partner_quote_details',
            'staff_internal_notes',
            'buyer_visible_remarks',
            'cancellation_reason',
            'cancelled_at',
            'activities',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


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

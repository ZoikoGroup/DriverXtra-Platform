"""DRF serializers for H2-H6 API endpoints (policies, sourcing, recruitment, agreements, consent, callbacks, commissions)."""

from rest_framework import serializers

from .models import (
    CommissionLedger,
    ConsentReceipt,
    DiscoveryCandidate,
    PartnerAgreement,
    PartnerCallbackEventTypeChoices,
    PartnerOfferRef,
    ReferralAttribution,
    SourceAccessMethodChoices,
    SourceAccessPolicy,
    SourceClassChoices,
    SourcingRequest,
    TransactionModeChoices,
)


class SourceAccessPolicySerializer(serializers.ModelSerializer):
    class Meta:
        model = SourceAccessPolicy
        fields = [
            'id',
            'name',
            'host',
            'source_class',
            'access_method',
            'allowed_path_patterns',
            'disallowed_path_patterns',
            'allowable_purposes',
            'fields_allowed',
            'reuse_rights',
            'user_agent',
            'legal_owner',
            'source_terms_version',
            'is_active',
            'kill_switch_engaged',
            'crawl_budget_per_hour',
            'min_delay_seconds',
            'retention_days',
            'expiry_at',
            'audit_hash',
            'created_at',
        ]
        read_only_fields = ['id', 'audit_hash', 'created_at']


class SourcingRequestCreateSerializer(serializers.Serializer):
    query = serializers.CharField(max_length=255, allow_blank=False)
    category = serializers.CharField(max_length=40, required=False, default='ALL')
    market_id = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    search_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default='')
    location_scope = serializers.DictField(required=False, default=dict)
    filters = serializers.DictField(required=False, default=dict)
    customer_consent_external_sourcing = serializers.BooleanField(required=False, default=False)
    idempotency_key = serializers.CharField(max_length=128, required=False, allow_blank=True, default='')


class DiscoveryRunRequestSerializer(serializers.Serializer):
    sourcing_request_id = serializers.CharField(max_length=64)
    targets = serializers.ListField(
        child=serializers.DictField(),
        allow_empty=False,
        max_length=20,
    )


class DiscoveryCandidateSerializer(serializers.ModelSerializer):
    """Internal B2B recruitment view serializer — strictly excludes customer PII."""

    source_host = serializers.CharField(source='source_policy.host', read_only=True)

    class Meta:
        model = DiscoveryCandidate
        fields = [
            'id',
            'candidate_id',
            'source_host',
            'canonical_domain',
            'external_url',
            'normalized_name',
            'business_type',
            'category',
            'market_country',
            'city',
            'observed_summary',
            'contact_type',
            'recipient_type',
            'provenance_hash',
            'content_sanitized',
            'sanitization_flags',
            'outreach_eligibility',
            'status',
            'last_contacted_at',
            'expires_at',
            'created_at',
        ]
        read_only_fields = fields


class DiscoveryCandidateContactSerializer(serializers.Serializer):
    channel = serializers.ChoiceField(choices=('EMAIL', 'FORM', 'PHONE', 'SMS'), default='EMAIL')
    template_version = serializers.CharField(max_length=50, required=False, default='DX-B2B-INVITE-v1')
    locale = serializers.CharField(max_length=20, required=False, default='en-GB')
    legal_basis = serializers.CharField(max_length=120, allow_blank=False)
    sender_identity = serializers.CharField(max_length=255, allow_blank=False)
    includes_opt_out_mechanism = serializers.BooleanField(default=True)
    customer_data_disclosed = serializers.BooleanField(default=False)
    specific_sole_trader_assessed = serializers.BooleanField(default=False)
    nonbinding_proposal_summary = serializers.CharField(max_length=1000, required=False, allow_blank=True, default='')


class PartnerAgreementSerializer(serializers.ModelSerializer):
    organisation_name = serializers.CharField(source='organisation.name', read_only=True)

    class Meta:
        model = PartnerAgreement
        fields = [
            'id',
            'agreement_code',
            'agreement_version',
            'organisation',
            'organisation_name',
            'seller_application',
            'fi_partner',
            'source_policy',
            'status',
            'transaction_model',
            'legal_entity_name',
            'merchant_of_record',
            'refund_owner',
            'jurisdiction',
            'permitted_markets',
            'permitted_categories',
            'permitted_fields',
            'allow_images',
            'economic_trigger',
            'agreed_rate_bps',
            'approved_fixed_fee_minor',
            'currency',
            'eligible_base_rules',
            'attribution_window_days',
            'signed_reference',
            'kyb_verified',
            'callback_hmac_secret',
            'effective_from',
            'effective_to',
            'rights_version',
            'created_at',
        ]
        extra_kwargs = {
            'callback_hmac_secret': {'write_only': True},
        }
        read_only_fields = ['id', 'status', 'rights_version', 'created_at']


class PartnerOfferIngestSerializer(serializers.Serializer):
    partner_agreement_id = serializers.UUIDField()
    external_offer_id = serializers.CharField(max_length=128)
    category = serializers.CharField(max_length=40, default='PARTS')
    title = serializers.CharField(max_length=255)
    brand = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    mpn = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    oem_numbers = serializers.ListField(child=serializers.CharField(), required=False, default=list)
    market_country = serializers.CharField(max_length=10)
    currency = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    price_minor = serializers.IntegerField(required=False, allow_null=True)
    stock_quantity = serializers.IntegerField(min_value=0, default=0)
    availability_status = serializers.CharField(max_length=30, required=False, default='IN_STOCK')
    external_checkout_url = serializers.URLField(max_length=500, required=False, allow_blank=True, default='')
    city = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    display_fields = serializers.DictField(required=False, default=dict)
    valid_until = serializers.DateTimeField(required=False, allow_null=True, default=None)


class ConsentReceiptCreateSerializer(serializers.Serializer):
    sourcing_request_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default='')
    named_recipient_type = serializers.CharField(max_length=40)
    named_recipient_id = serializers.CharField(max_length=128)
    named_recipient_name = serializers.CharField(max_length=255)
    information_categories = serializers.ListField(child=serializers.CharField(), allow_empty=False)
    purpose = serializers.CharField(max_length=255)
    commercial_relationship = serializers.CharField(max_length=255)
    policy_version = serializers.CharField(max_length=50, required=False, default='DX-SRCH-POL-1')
    granted = serializers.BooleanField(default=True)


class ReferralIntentCreateSerializer(serializers.Serializer):
    partner_agreement_id = serializers.UUIDField()
    transaction_mode = serializers.ChoiceField(choices=TransactionModeChoices.choices)
    market_country = serializers.CharField(max_length=10)
    search_id = serializers.CharField(max_length=64, required=False, allow_blank=True, default='')
    partner_offer_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    consent_receipt_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    lead_payload_summary = serializers.DictField(required=False, default=dict)
    click_fingerprint = serializers.CharField(max_length=128, required=False, allow_blank=True, default='')


class PartnerTransactionEventPayloadSerializer(serializers.Serializer):
    partner_agreement_id = serializers.UUIDField()
    attribution_id = serializers.CharField(max_length=64)
    partner_order_id = serializers.CharField(max_length=128)
    idempotency_key = serializers.CharField(max_length=128)
    event_type = serializers.ChoiceField(choices=PartnerCallbackEventTypeChoices.choices)
    evidence_type = serializers.CharField(max_length=30, required=False, default='SIGNED_WEBHOOK')
    gross_amount_minor = serializers.IntegerField(min_value=0, default=0)
    tax_amount_minor = serializers.IntegerField(min_value=0, default=0)
    delivery_amount_minor = serializers.IntegerField(min_value=0, default=0)
    discount_amount_minor = serializers.IntegerField(min_value=0, default=0)
    refund_amount_minor = serializers.IntegerField(min_value=0, default=0)
    chargeback_amount_minor = serializers.IntegerField(min_value=0, default=0)
    currency = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    fx_applied_rate = serializers.DecimalField(max_digits=18, decimal_places=8, required=False, allow_null=True, default=None)
    occurred_at = serializers.DateTimeField(required=False, allow_null=True, default=None)


class CommissionLedgerSerializer(serializers.ModelSerializer):
    attribution_id_str = serializers.CharField(source='attribution.attribution_id', read_only=True)
    agreement_code = serializers.CharField(source='partner_agreement.agreement_code', read_only=True)

    class Meta:
        model = CommissionLedger
        fields = [
            'id',
            'ledger_entry_id',
            'attribution_id_str',
            'agreement_code',
            'partner_order_id',
            'status',
            'currency',
            'gross_amount_minor',
            'eligible_base_minor',
            'agreed_rate_bps',
            'approved_fixed_fee_minor',
            'adjustments_minor',
            'commission_due_minor',
            'fx_source_currency',
            'fx_target_currency',
            'fx_applied_rate',
            'rate_plan_version',
            'psp_settlement_ref',
            'reversal_reason',
            'event_hash',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields

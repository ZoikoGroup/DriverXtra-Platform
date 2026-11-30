from decimal import Decimal
from rest_framework import serializers

from apps.organisations.models import Organisation
from apps.catalogue.models import PartCategory
from apps.marketplace.models import (
    SparePartListing,
    VehicleListing,
    DealerTier,
    DealerOrganisationProfile,
    DealerPricingRule,
    DealerPricingRuleTypeChoices,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderItemTypeChoices,
    DealerCreditAccount,
    CreditLedgerEntry,
    B2BInvoice,
    InvoicePayment,
    PaymentTermsChoices,
    CreditAccountStatusChoices,
    InvoiceStatusChoices,
)


class DealerTierSerializer(serializers.ModelSerializer):
    class Meta:
        model = DealerTier
        fields = [
            'id',
            'code',
            'name',
            'description',
            'default_discount_percentage',
            'priority',
            'is_active',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']


class DealerOrganisationProfileSerializer(serializers.ModelSerializer):
    organisation_name = serializers.CharField(source='organisation.name', read_only=True)
    organisation_slug = serializers.CharField(source='organisation.slug', read_only=True)
    organisation_country = serializers.CharField(source='organisation.country', read_only=True)
    organisation_jurisdiction = serializers.CharField(source='organisation.jurisdiction', read_only=True)
    organisation_type = serializers.CharField(source='organisation.type', read_only=True)
    tier_details = DealerTierSerializer(source='tier', read_only=True)
    rejection_reason = serializers.CharField(read_only=True)
    application_data = serializers.SerializerMethodField()
    verified_by_name = serializers.SerializerMethodField()

    class Meta:
        model = DealerOrganisationProfile
        fields = [
            'id',
            'organisation',
            'organisation_name',
            'organisation_slug',
            'organisation_country',
            'organisation_jurisdiction',
            'organisation_type',
            'tier',
            'tier_details',
            'is_verified_dealer',
            'status',
            'custom_discount_cap',
            'notes',
            'rejection_reason',
            'application_data',
            'verified_at',
            'verified_by',
            'verified_by_name',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at', 'verified_at', 'verified_by']

    def get_application_data(self, obj) -> dict:
        return obj.get_application_data()

    def get_verified_by_name(self, obj) -> str:
        if obj.verified_by:
            return getattr(obj.verified_by, 'full_name', '') or obj.verified_by.email
        return ''


class DealerPricingRuleSerializer(serializers.ModelSerializer):
    organisation_name = serializers.CharField(source='organisation.name', read_only=True)
    dealer_tier_code = serializers.CharField(source='dealer_tier.code', read_only=True)
    dealer_tier_name = serializers.CharField(source='dealer_tier.name', read_only=True)
    part_name = serializers.CharField(source='part_listing.name', read_only=True)
    vehicle_title = serializers.CharField(source='vehicle_listing.title', read_only=True)
    category_name = serializers.CharField(source='category.name', read_only=True)

    class Meta:
        model = DealerPricingRule
        fields = [
            'id',
            'name',
            'rule_type',
            'organisation',
            'organisation_name',
            'dealer_tier',
            'dealer_tier_code',
            'dealer_tier_name',
            'part_listing',
            'part_name',
            'vehicle_listing',
            'vehicle_title',
            'category',
            'category_name',
            'min_quantity',
            'max_quantity',
            'discount_percentage',
            'fixed_price',
            'currency',
            'priority',
            'start_date',
            'end_date',
            'is_active',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_at', 'updated_at']

    def validate(self, attrs):
        rule_type = attrs.get('rule_type', getattr(self.instance, 'rule_type', DealerPricingRuleTypeChoices.PERCENTAGE_DISCOUNT))
        discount_percentage = attrs.get('discount_percentage', getattr(self.instance, 'discount_percentage', Decimal('0.00')))
        fixed_price = attrs.get('fixed_price', getattr(self.instance, 'fixed_price', None))
        min_qty = attrs.get('min_quantity', getattr(self.instance, 'min_quantity', 1))
        max_qty = attrs.get('max_quantity', getattr(self.instance, 'max_quantity', None))

        if rule_type == DealerPricingRuleTypeChoices.PERCENTAGE_DISCOUNT:
            if discount_percentage is None or discount_percentage < Decimal('0.00') or discount_percentage > Decimal('100.00'):
                raise serializers.ValidationError({
                    'discount_percentage': 'Discount percentage must be between 0.00 and 100.00.'
                })
        elif rule_type == DealerPricingRuleTypeChoices.FIXED_PRICE:
            if fixed_price is None or fixed_price <= Decimal('0.00'):
                raise serializers.ValidationError({
                    'fixed_price': 'Fixed dealer price must be a positive decimal amount.'
                })

        if min_qty < 1:
            raise serializers.ValidationError({'min_quantity': 'Minimum quantity must be at least 1.'})

        if max_qty is not None and max_qty < min_qty:
            raise serializers.ValidationError({
                'max_quantity': f'Maximum quantity ({max_qty}) cannot be less than minimum quantity ({min_qty}).'
            })

        start_date = attrs.get('start_date', getattr(self.instance, 'start_date', None))
        end_date = attrs.get('end_date', getattr(self.instance, 'end_date', None))
        if start_date and end_date and end_date < start_date:
            raise serializers.ValidationError({
                'end_date': 'End date must be greater than or equal to start date.'
            })

        return attrs


class AssignDealerTierSerializer(serializers.Serializer):
    tier_code = serializers.CharField(max_length=50, required=True)
    status = serializers.ChoiceField(
        choices=['PENDING', 'ACTIVE', 'SUSPENDED', 'REJECTED'],
        default='ACTIVE',
    )
    is_verified = serializers.BooleanField(default=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')
    custom_discount_cap = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        required=False,
        allow_null=True,
    )


class DealerApplicationSubmitSerializer(serializers.Serializer):
    organisation_id = serializers.UUIDField(required=False, allow_null=True)
    company_registration_number = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    tax_id = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    website_url = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    contact_email = serializers.EmailField(required=False, allow_blank=True, default='')
    contact_phone = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    notes = serializers.CharField(required=False, allow_blank=True, default='')
    requested_tier = serializers.CharField(max_length=50, required=False, default='STANDARD')


class DealerApplicationReviewSerializer(serializers.Serializer):
    action = serializers.ChoiceField(choices=['APPROVE', 'REJECT'], required=True)
    tier_code = serializers.CharField(max_length=50, required=False, default='STANDARD')
    rejection_reason = serializers.CharField(required=False, allow_blank=True, default='')
    admin_notes = serializers.CharField(required=False, allow_blank=True, default='')
    custom_discount_cap = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        required=False,
        allow_null=True,
    )

    def validate(self, attrs):
        action = attrs.get('action')
        rejection_reason = (attrs.get('rejection_reason') or '').strip()
        if action == 'REJECT' and not rejection_reason:
            raise serializers.ValidationError({
                'rejection_reason': 'A rejection reason is required when rejecting an application.'
            })
        return attrs


class B2BQuoteItemInputSerializer(serializers.Serializer):
    listing_id = serializers.UUIDField(required=True)
    quantity = serializers.IntegerField(min_value=1, default=1)


class B2BQuoteRequestSerializer(serializers.Serializer):
    items = B2BQuoteItemInputSerializer(many=True, required=True)
    organisation_id = serializers.UUIDField(required=False, allow_null=True)
    currency = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')
    shipping_country = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')


class PurchaseOrderItemSerializer(serializers.ModelSerializer):
    part_name = serializers.CharField(source='part_listing.name', read_only=True)
    vehicle_title = serializers.CharField(source='vehicle_listing.title', read_only=True)
    image_url = serializers.SerializerMethodField()

    class Meta:
        model = PurchaseOrderItem
        fields = [
            'id',
            'item_type',
            'part_listing',
            'part_name',
            'vehicle_listing',
            'vehicle_title',
            'title',
            'sku_or_mpn',
            'quantity',
            'retail_unit_price',
            'unit_price',
            'discount_amount',
            'subtotal_amount',
            'tax_rate',
            'tax_amount',
            'total_amount',
            'pricing_tier',
            'pricing_rule_snapshot',
            'image_url',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id',
            'title',
            'sku_or_mpn',
            'retail_unit_price',
            'unit_price',
            'discount_amount',
            'subtotal_amount',
            'tax_rate',
            'tax_amount',
            'total_amount',
            'pricing_tier',
            'pricing_rule_snapshot',
            'created_at',
            'updated_at',
        ]

    def get_image_url(self, obj) -> str:
        listing = obj.part_listing or obj.vehicle_listing
        if listing:
            return getattr(listing, 'primary_image_url', '') or ''
        return ''


class PurchaseOrderListSerializer(serializers.ModelSerializer):
    organisation_name = serializers.CharField(source='organisation.name', read_only=True)
    created_by_email = serializers.CharField(source='created_by.email', read_only=True)
    item_count = serializers.IntegerField(source='items.count', read_only=True)
    order_number = serializers.CharField(source='order.order_number', read_only=True)

    class Meta:
        model = PurchaseOrder
        fields = [
            'id',
            'po_number',
            'organisation',
            'organisation_name',
            'created_by',
            'created_by_email',
            'status',
            'currency',
            'subtotal_amount',
            'tax_amount',
            'total_amount',
            'total_discount_amount',
            'item_count',
            'submitted_at',
            'approved_at',
            'fulfilled_at',
            'order',
            'order_number',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


class PurchaseOrderDetailSerializer(serializers.ModelSerializer):
    organisation_name = serializers.CharField(source='organisation.name', read_only=True)
    organisation_country = serializers.CharField(source='organisation.country', read_only=True)
    created_by_email = serializers.CharField(source='created_by.email', read_only=True)
    approved_by_email = serializers.CharField(source='approved_by.email', read_only=True)
    rejected_by_email = serializers.CharField(source='rejected_by.email', read_only=True)
    order_number = serializers.CharField(source='order.order_number', read_only=True)
    items = PurchaseOrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = PurchaseOrder
        fields = [
            'id',
            'po_number',
            'organisation',
            'organisation_name',
            'organisation_country',
            'created_by',
            'created_by_email',
            'status',
            'currency',
            'subtotal_amount',
            'tax_amount',
            'total_amount',
            'total_discount_amount',
            'notes',
            'submitted_at',
            'approved_by',
            'approved_by_email',
            'approved_at',
            'approval_notes',
            'rejected_by',
            'rejected_by_email',
            'rejected_at',
            'rejection_reason',
            'cancelled_at',
            'cancellation_reason',
            'fulfilled_at',
            'order',
            'order_number',
            'items',
            'created_at',
            'updated_at',
        ]
        read_only_fields = fields


class PurchaseOrderCreateSerializer(serializers.Serializer):
    organisation_id = serializers.UUIDField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')
    currency = serializers.CharField(max_length=10, required=False, allow_blank=True, default='')


class PurchaseOrderItemAddSerializer(serializers.Serializer):
    listing_id = serializers.UUIDField(required=True)
    item_type = serializers.ChoiceField(
        choices=[PurchaseOrderItemTypeChoices.PART, PurchaseOrderItemTypeChoices.VEHICLE],
        default=PurchaseOrderItemTypeChoices.PART,
    )
    quantity = serializers.IntegerField(min_value=1, default=1)


class PurchaseOrderItemUpdateSerializer(serializers.Serializer):
    quantity = serializers.IntegerField(min_value=1, required=True)


class PurchaseOrderApproveSerializer(serializers.Serializer):
    notes = serializers.CharField(required=False, allow_blank=True, default='')


class PurchaseOrderRejectSerializer(serializers.Serializer):
    reason = serializers.CharField(required=True, allow_blank=False)

    def validate_reason(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("A rejection reason is required.")
        return value.strip()


class PurchaseOrderCancelSerializer(serializers.Serializer):
    reason = serializers.CharField(required=False, allow_blank=True, default='')


class PurchaseOrderConvertSerializer(serializers.Serializer):
    shipping_name = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    shipping_phone = serializers.CharField(max_length=50, required=False, allow_blank=True, default='')
    shipping_address_line1 = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    shipping_address_line2 = serializers.CharField(max_length=255, required=False, allow_blank=True, default='')
    shipping_city = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    shipping_state = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')
    shipping_postal_code = serializers.CharField(max_length=20, required=False, allow_blank=True, default='')
    shipping_country = serializers.CharField(max_length=100, required=False, allow_blank=True, default='')


class DealerCreditAccountSerializer(serializers.ModelSerializer):
    dealer_organisation_name = serializers.CharField(source='dealer_organisation.organisation.name', read_only=True)
    approved_by_name = serializers.SerializerMethodField()
    rejected_by_name = serializers.SerializerMethodField()

    class Meta:
        model = DealerCreditAccount
        fields = [
            'id',
            'account_number',
            'dealer_organisation',
            'dealer_organisation_name',
            'credit_limit',
            'available_credit',
            'reserved_credit',
            'outstanding_balance',
            'currency',
            'status',
            'payment_terms',
            'requested_credit_limit',
            'requested_payment_terms',
            'request_reason',
            'approved_by',
            'approved_by_name',
            'approved_at',
            'approval_notes',
            'rejected_by',
            'rejected_by_name',
            'rejected_at',
            'rejection_reason',
            'created_at',
            'updated_at',
        ]
        read_only_fields = [
            'id', 'account_number', 'dealer_organisation', 'credit_limit', 'available_credit',
            'reserved_credit', 'outstanding_balance', 'currency', 'status', 'payment_terms',
            'approved_by', 'approved_at', 'rejected_by', 'rejected_at', 'created_at', 'updated_at',
        ]

    def get_approved_by_name(self, obj):
        if obj.approved_by:
            return obj.approved_by.get_full_name() or obj.approved_by.email
        return None

    def get_rejected_by_name(self, obj):
        if obj.rejected_by:
            return obj.rejected_by.get_full_name() or obj.rejected_by.email
        return None


class CreditLimitRequestSerializer(serializers.Serializer):
    requested_credit_limit = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'), required=True)
    requested_payment_terms = serializers.ChoiceField(
        choices=[
            (PaymentTermsChoices.NET_15, 'Net 15 Days'),
            (PaymentTermsChoices.NET_30, 'Net 30 Days'),
            (PaymentTermsChoices.NET_60, 'Net 60 Days'),
        ],
        required=True,
    )
    request_reason = serializers.CharField(required=True, allow_blank=False)


class CreditLimitApprovalSerializer(serializers.Serializer):
    approved_credit_limit = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'), required=True)
    approved_payment_terms = serializers.ChoiceField(
        choices=[
            (PaymentTermsChoices.NET_15, 'Net 15 Days'),
            (PaymentTermsChoices.NET_30, 'Net 30 Days'),
            (PaymentTermsChoices.NET_60, 'Net 60 Days'),
        ],
        required=True,
    )
    notes = serializers.CharField(required=False, allow_blank=True, default='')


class CreditLimitRejectionSerializer(serializers.Serializer):
    rejection_reason = serializers.CharField(required=True, allow_blank=False)

    def validate_rejection_reason(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("Rejection reason is mandatory.")
        return value.strip()


class CreditLedgerEntrySerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source='order.order_number', read_only=True)
    invoice_number = serializers.CharField(source='invoice.invoice_number', read_only=True)
    actor_name = serializers.SerializerMethodField()

    class Meta:
        model = CreditLedgerEntry
        fields = [
            'id',
            'credit_account',
            'entry_type',
            'amount',
            'balance_after',
            'outstanding_after',
            'currency',
            'order',
            'order_number',
            'invoice',
            'invoice_number',
            'actor',
            'actor_name',
            'reference',
            'notes',
            'created_at',
        ]
        read_only_fields = fields

    def get_actor_name(self, obj):
        if obj.actor:
            return obj.actor.get_full_name() or obj.actor.email
        return 'System'


class InvoicePaymentSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.SerializerMethodField()

    class Meta:
        model = InvoicePayment
        fields = [
            'id',
            'invoice',
            'amount',
            'currency',
            'payment_method',
            'payment_reference',
            'paid_at',
            'recorded_by',
            'recorded_by_name',
            'notes',
            'created_at',
        ]
        read_only_fields = fields

    def get_recorded_by_name(self, obj):
        if obj.recorded_by:
            return obj.recorded_by.get_full_name() or obj.recorded_by.email
        return None


class RecordInvoicePaymentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal('0.01'), required=True)
    payment_method = serializers.CharField(max_length=50, default='BANK_TRANSFER')
    payment_reference = serializers.CharField(max_length=100, required=True)
    notes = serializers.CharField(required=False, allow_blank=True, default='')

    def validate_payment_reference(self, value):
        if not value or not value.strip():
            raise serializers.ValidationError("Payment reference is required.")
        return value.strip()


class B2BInvoiceListSerializer(serializers.ModelSerializer):
    dealer_organisation_name = serializers.CharField(source='dealer_organisation.organisation.name', read_only=True)
    order_number = serializers.CharField(source='order.order_number', read_only=True)
    po_number = serializers.CharField(source='purchase_order.po_number', read_only=True)

    class Meta:
        model = B2BInvoice
        fields = [
            'id',
            'invoice_number',
            'dealer_organisation',
            'dealer_organisation_name',
            'credit_account',
            'order',
            'order_number',
            'purchase_order',
            'po_number',
            'invoice_date',
            'due_date',
            'payment_terms',
            'currency',
            'subtotal_amount',
            'discount_amount',
            'tax_amount',
            'total_amount',
            'amount_paid',
            'outstanding_amount',
            'status',
            'billing_name',
            'created_at',
        ]
        read_only_fields = fields


class B2BInvoiceDetailSerializer(B2BInvoiceListSerializer):
    payments = InvoicePaymentSerializer(many=True, read_only=True)

    class Meta(B2BInvoiceListSerializer.Meta):
        fields = B2BInvoiceListSerializer.Meta.fields + [
            'billing_email',
            'billing_phone',
            'billing_address_line1',
            'billing_city',
            'billing_state',
            'billing_postal_code',
            'billing_country',
            'billing_tax_id',
            'tax_breakdown',
            'item_snapshots',
            'payments',
            'notes',
            'paid_at',
            'updated_at',
        ]
        read_only_fields = fields

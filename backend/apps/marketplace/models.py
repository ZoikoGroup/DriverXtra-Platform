import os
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Optional
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.validators import MinValueValidator, MaxValueValidator
from django.db import models
from django.utils import timezone
from common.models import BaseUUIDModel
from apps.identity.models import User
from apps.organisations.models import Organisation
from apps.catalogue.models import (
    VehicleMake,
    VehicleModel,
    VehicleVariant,
    PartCategory,
    Part,
    FuelTypeChoices,
    TransmissionChoices,
)
from apps.marketplace.tax import calculate_gst_breakdown
from platform_core.regional.money import (
    CurrencyDecimalNormalizationMixin,
    get_currency_exponent,
    is_valid_iso_currency_code,
    quantize_for_currency,
    to_minor_units,
)


class ListingStatusChoices(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    PENDING_APPROVAL = 'PENDING_APPROVAL', 'Pending Approval'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    CHANGES_REQUESTED = 'CHANGES_REQUESTED', 'Changes Requested'


class VehicleListingAvailabilityChoices(models.TextChoices):
    AVAILABLE = 'AVAILABLE', 'Available'
    RESERVED = 'RESERVED', 'Reserved'
    SOLD = 'SOLD', 'Sold'


class VehicleConditionChoices(models.TextChoices):
    NEW = 'NEW', 'Brand New'
    EXCELLENT = 'EXCELLENT', 'Excellent'
    VERY_GOOD = 'VERY_GOOD', 'Very Good'
    GOOD = 'GOOD', 'Good'
    FAIR = 'FAIR', 'Fair'


from django.core.validators import MinValueValidator, MaxValueValidator


class StockMovementReasonChoices(models.TextChoices):
    INITIAL = 'INITIAL', 'Initial Stock'
    ADJUSTMENT = 'ADJUSTMENT', 'Manual Adjustment'
    SALE = 'SALE', 'Customer Order / Sale'
    RETURN = 'RETURN', 'Customer Return / Restock'
    CORRECTION = 'CORRECTION', 'Inventory Audit / Correction'
    WORK_ORDER = 'WORK_ORDER', 'Work Order Part Consumption'
    WORK_ORDER_RESTOCK = 'WORK_ORDER_RESTOCK', 'Work Order Cancellation / Restock'


class PartConditionChoices(models.TextChoices):
    NEW = 'NEW', 'Brand New (OEM/Aftermarket)'
    REFURBISHED = 'REFURBISHED', 'Remanufactured / Refurbished'
    USED = 'USED', 'Used / Dismantled'


class VehicleListing(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    currency_amount_fields = ('price',)
    """Seller inventory submission for vehicles for sale on the marketplace."""

    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='vehicle_listings',
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='vehicle_listings',
    )
    title = models.CharField(max_length=255)
    make = models.ForeignKey(
        VehicleMake,
        on_delete=models.PROTECT,
        related_name='vehicle_listings',
    )
    model = models.ForeignKey(
        VehicleModel,
        on_delete=models.PROTECT,
        related_name='vehicle_listings',
    )
    variant = models.ForeignKey(
        VehicleVariant,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='vehicle_listings',
    )
    year = models.PositiveIntegerField()
    registration_number = models.CharField(max_length=20, blank=True)
    vin = models.CharField(max_length=50, blank=True)
    mileage = models.PositiveIntegerField(default=0)
    fuel_type = models.CharField(
        max_length=20,
        choices=FuelTypeChoices.choices,
        default=FuelTypeChoices.PETROL,
    )
    transmission = models.CharField(
        max_length=20,
        choices=TransmissionChoices.choices,
        default=TransmissionChoices.AUTOMATIC,
    )
    body_type = models.CharField(max_length=50, blank=True)
    price = models.DecimalField(max_digits=18, decimal_places=3)
    currency = models.CharField(max_length=10, default='GBP')
    price_minor = models.BigIntegerField(null=True, blank=True, help_text="Listing price in integer minor units.")
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    condition = models.CharField(
        max_length=20,
        choices=VehicleConditionChoices.choices,
        default=VehicleConditionChoices.VERY_GOOD,
    )
    description = models.TextField(blank=True)
    primary_image_url = models.URLField(blank=True)
    images = models.JSONField(default=list, blank=True)
    location_city = models.CharField(max_length=100, blank=True)
    location_postcode = models.CharField(max_length=20, blank=True)

    # Workflow & Moderation
    status = models.CharField(
        max_length=30,
        choices=ListingStatusChoices.choices,
        default=ListingStatusChoices.PENDING_APPROVAL,
        db_index=True,
    )
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_vehicle_listings',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    admin_notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    availability_status = models.CharField(
        max_length=20,
        choices=VehicleListingAvailabilityChoices.choices,
        default=VehicleListingAvailabilityChoices.AVAILABLE,
        db_index=True,
    )

    class Meta:
        verbose_name = 'Vehicle Listing'
        verbose_name_plural = 'Vehicle Listings'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'is_active']),
            models.Index(fields=['availability_status', 'is_active']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['make', 'model', 'year']),
        ]

    def __str__(self):
        return f"{self.title} ({self.currency} {self.price}) - {self.status}"

    @property
    def masked_vin(self) -> str:
        if not self.vin:
            return ""
        clean = self.vin.strip()
        if len(clean) <= 6:
            return clean
        return f"{'*' * (len(clean) - 6)}{clean[-6:]}"

    @property
    def masked_registration(self) -> str:
        if not self.registration_number:
            return ""
        clean = self.registration_number.strip().upper()
        if len(clean) <= 3:
            return clean
        return f"{clean[:2]}** ***"

    def save(self, *args, **kwargs):
        curr = (self.currency or '').strip().upper()
        if curr and is_valid_iso_currency_code(curr):
            self.currency_minor_exponent = get_currency_exponent(curr)
            if self.price is not None:
                self.price_minor = to_minor_units(self.price, curr)
                self.price = quantize_for_currency(self.price, curr)
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and any(f in update_fields for f in ('price', 'currency')):
                kwargs['update_fields'] = list(set(update_fields) | {'price_minor', 'currency_minor_exponent'})
        super().save(*args, **kwargs)


class SparePartListing(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    currency_amount_fields = ('price', 'compare_at_price')
    """Seller inventory submission for spare parts for sale on the marketplace."""

    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='part_listings',
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='part_listings',
    )
    name = models.CharField(max_length=255)
    brand = models.CharField(max_length=100)
    mpn = models.CharField(max_length=100, db_index=True)
    oem_numbers = models.JSONField(default=list, blank=True)
    category = models.ForeignKey(
        PartCategory,
        on_delete=models.PROTECT,
        related_name='part_listings',
    )
    catalogue_part = models.ForeignKey(
        Part,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='marketplace_offers',
    )
    description = models.TextField(blank=True)
    price = models.DecimalField(max_digits=18, decimal_places=3)
    compare_at_price = models.DecimalField(
        max_digits=18,
        decimal_places=3,
        null=True,
        blank=True,
    )
    currency = models.CharField(max_length=10, default='GBP')
    price_minor = models.BigIntegerField(null=True, blank=True, help_text="Listing price in integer minor units.")
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    country_prices = models.JSONField(
        default=dict,
        blank=True,
        help_text="Optional country/currency-specific pricing overrides, e.g. {'INR': '4000.00', 'GBP': '38.00'}.",
    )
    stock_quantity = models.PositiveIntegerField(default=1)
    low_stock_threshold = models.PositiveIntegerField(
        default=3,
        validators=[MinValueValidator(0)],
        help_text="Stock count threshold below which an alert or low-stock badge is triggered.",
    )
    condition = models.CharField(
        max_length=20,
        choices=PartConditionChoices.choices,
        default=PartConditionChoices.NEW,
    )
    # Tax & HSN classification (Indian GST compliance)
    hsn_code = models.CharField(max_length=20, blank=True, default='')
    gst_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Applicable GST percentage (e.g. 5.00, 12.00, 18.00, 28.00).",
    )
    is_tax_verified = models.BooleanField(
        default=True,
        help_text="Indicates whether the HSN and GST rate combination is verified against official CBIC schedules.",
    )

    primary_image_url = models.URLField(blank=True)
    images = models.JSONField(default=list, blank=True)

    # Compatibility declaration
    compatible_variants = models.ManyToManyField(
        VehicleVariant,
        blank=True,
        related_name='compatible_marketplace_parts',
    )
    compatibility_notes = models.TextField(blank=True)

    # Workflow & Moderation
    status = models.CharField(
        max_length=30,
        choices=ListingStatusChoices.choices,
        default=ListingStatusChoices.PENDING_APPROVAL,
        db_index=True,
    )
    submitted_at = models.DateTimeField(default=timezone.now)
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_part_listings',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True)
    admin_notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True, db_index=True)

    class Meta:
        verbose_name = 'Spare Part Listing'
        verbose_name_plural = 'Spare Part Listings'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'is_active']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['brand', 'mpn']),
            models.Index(fields=['category', 'status']),
            models.Index(fields=['catalogue_part', 'status']),
        ]

    def __str__(self):
        return f"{self.brand} {self.mpn} - {self.name} ({self.currency} {self.price}) - {self.status}"

    @property
    def title(self) -> str:
        return self.name

    @property
    def price_before_gst(self) -> Decimal:
        return self.price

    @property
    def tax_breakdown(self) -> dict:
        from platform_core.regional import (
            get_global_country_config,
            normalize_country_code,
            resolve_currency_to_default_country,
            quantize_for_currency,
            is_valid_iso_currency_code,
        )

        curr = (self.currency or '').strip().upper()
        org_country = (
            normalize_country_code(getattr(self.organisation, 'country', '') or '')
            if getattr(self, 'organisation_id', None) and getattr(self, 'organisation', None)
            else None
        )
        market_country = org_country or resolve_currency_to_default_country(curr)

        if market_country == 'GB' or curr == 'GBP':
            from apps.marketplace.pricing import calculate_item_tax_breakdown
            from apps.marketplace.tax import quantize_currency
            from platform_core.tax.choices import DocumentType

            raw_price = Decimal(str(self.price))
            price_before_tax = (
                quantize_for_currency(raw_price, curr)
                if curr and is_valid_iso_currency_code(curr)
                else quantize_currency(raw_price)
            )
            seller_jur = (
                getattr(self.organisation, 'jurisdiction', '') or ''
                if getattr(self, 'organisation_id', None) and getattr(self, 'organisation', None)
                else ''
            )
            calc = calculate_item_tax_breakdown(
                unit_price=price_before_tax,
                quantity=1,
                listing=self,
                country_code='GB',
                place_of_supply=seller_jur or None,
                seller_state=seller_jur or None,
            )
            result = calc["result"]
            line_res = result.lines[0] if result.lines else None
            rate = calc["gst_rate"]
            vat_amount = calc["tax_amount"]
            total_price = calc["total_amount"]
            statutory_category = line_res.statutory_category.value if line_res else "STANDARD"
            doc_type = result.document_type.value
            if doc_type == DocumentType.COMMERCIAL_INVOICE.value:
                tax_type = "UNREGISTERED"
            elif doc_type == DocumentType.BLOCKED.value:
                tax_type = "BLOCKED"
            elif vat_amount > Decimal("0.00"):
                tax_type = "UK_VAT"
            else:
                tax_type = statutory_category

            return {
                "tax_scheme": "VAT",
                "tax_type": tax_type,
                "document_type": doc_type,
                "statutory_category": statutory_category,
                "can_collect_tax": result.can_collect_tax,
                "requires_tax_review": result.requires_tax_review,
                "price_before_gst": price_before_tax,
                "price_before_tax": price_before_tax,
                "gst_rate": rate,
                "vat_rate": rate,
                "gst_amount": vat_amount,
                "vat_amount": vat_amount,
                "total_price": total_price,
                "cgst_rate": Decimal("0.00"),
                "cgst_amount": Decimal("0.00"),
                "sgst_rate": Decimal("0.00"),
                "sgst_amount": Decimal("0.00"),
                "igst_rate": Decimal("0.00"),
                "igst_amount": Decimal("0.00"),
            }

        if market_country == 'IN' or curr == 'INR':
            from apps.marketplace.pricing import calculate_item_tax_breakdown
            from apps.marketplace.tax import quantize_currency
            from platform_core.tax.choices import DocumentType

            raw_price = Decimal(str(self.price))
            price_before_tax = (
                quantize_for_currency(raw_price, curr)
                if curr and is_valid_iso_currency_code(curr)
                else quantize_currency(raw_price)
            )
            seller_jur = (
                getattr(self.organisation, 'jurisdiction', '') or ''
                if getattr(self, 'organisation_id', None) and getattr(self, 'organisation', None)
                else ''
            )
            calc = calculate_item_tax_breakdown(
                unit_price=price_before_tax,
                quantity=1,
                listing=self,
                country_code='IN',
                place_of_supply=seller_jur or None,
                seller_state=seller_jur or None,
            )
            result = calc["result"]
            comp = result.components
            line_res = result.lines[0] if result.lines else None
            doc_type = result.document_type.value
            statutory_category = line_res.statutory_category.value if line_res else "STANDARD"
            if doc_type == DocumentType.BILL_OF_SUPPLY.value:
                tax_type = "BILL_OF_SUPPLY"
            else:
                tax_type = result.tax_type.value

            return {
                "tax_scheme": "GST",
                "tax_type": tax_type,
                "document_type": doc_type,
                "statutory_category": statutory_category,
                "can_collect_tax": result.can_collect_tax,
                "requires_tax_review": result.requires_tax_review,
                "price_before_gst": price_before_tax,
                "price_before_tax": price_before_tax,
                "gst_rate": calc["gst_rate"],
                "vat_rate": Decimal("0.00"),
                "gst_amount": calc["tax_amount"],
                "vat_amount": Decimal("0.00"),
                "total_price": calc["total_amount"],
                "cgst_rate": comp.cgst_rate,
                "cgst_amount": comp.cgst_amount,
                "sgst_rate": comp.sgst_rate,
                "sgst_amount": comp.sgst_amount,
                "igst_rate": comp.igst_rate,
                "igst_amount": comp.igst_amount,
            }

        # Non-IN / Non-GB listing: use ConfiguredCountryTaxRegime when market is CountryGate-enabled,
        # otherwise keep neutral unconfigured summary without falling back to Indian GST or UK VAT
        from platform_core.regional.specs import is_supported_country

        price_before_tax = (
            quantize_for_currency(Decimal(str(self.price)), curr)
            if is_valid_iso_currency_code(curr)
            else Decimal(str(self.price))
        )
        conf = get_global_country_config(market_country) if market_country else None
        scheme = conf.tax_config.tax_scheme.value if conf else "NONE"
        if market_country and is_supported_country(market_country):
            from apps.marketplace.pricing import calculate_item_tax_breakdown
            from platform_core.tax.choices import DocumentType

            seller_jur = (
                getattr(self.organisation, 'jurisdiction', '') or ''
                if getattr(self, 'organisation_id', None) and getattr(self, 'organisation', None)
                else ''
            )
            calc = calculate_item_tax_breakdown(
                unit_price=price_before_tax,
                quantity=1,
                listing=self,
                country_code=market_country,
                place_of_supply=seller_jur or None,
                seller_state=seller_jur or None,
            )
            result = calc["result"]
            line_res = result.lines[0] if result.lines else None
            rate = calc["gst_rate"]
            tax_amt = calc["tax_amount"]
            total_price = calc["total_amount"]
            statutory_category = line_res.statutory_category.value if line_res else "OUTSIDE_SCOPE"
            doc_type = result.document_type.value
            if doc_type == DocumentType.COMMERCIAL_INVOICE.value:
                tax_type = "UNREGISTERED"
            elif doc_type == DocumentType.BLOCKED.value:
                tax_type = "BLOCKED"
            elif tax_amt > Decimal("0.00"):
                tax_type = f"{market_country}_{scheme}"
            else:
                tax_type = statutory_category
            return {
                "tax_scheme": scheme,
                "tax_type": tax_type,
                "document_type": doc_type,
                "statutory_category": statutory_category,
                "can_collect_tax": result.can_collect_tax,
                "requires_tax_review": result.requires_tax_review,
                "price_before_gst": price_before_tax,
                "price_before_tax": price_before_tax,
                "gst_rate": rate,
                "vat_rate": rate if scheme == "VAT" else Decimal("0.00"),
                "gst_amount": tax_amt,
                "vat_amount": tax_amt if scheme == "VAT" else Decimal("0.00"),
                "total_price": total_price,
                "cgst_rate": Decimal("0.00"),
                "cgst_amount": Decimal("0.00"),
                "sgst_rate": Decimal("0.00"),
                "sgst_amount": Decimal("0.00"),
                "igst_rate": Decimal("0.00"),
                "igst_amount": Decimal("0.00"),
            }

        return {
            "tax_scheme": scheme,
            "tax_type": "OUTSIDE_SCOPE",
            "document_type": "COMMERCIAL_INVOICE",
            "statutory_category": "OUTSIDE_SCOPE",
            "can_collect_tax": False,
            "requires_tax_review": False,
            "price_before_gst": price_before_tax,
            "price_before_tax": price_before_tax,
            "gst_rate": Decimal("0.00"),
            "vat_rate": Decimal("0.00"),
            "gst_amount": Decimal("0.00"),
            "vat_amount": Decimal("0.00"),
            "total_price": price_before_tax,
            "cgst_rate": Decimal("0.00"),
            "cgst_amount": Decimal("0.00"),
            "sgst_rate": Decimal("0.00"),
            "sgst_amount": Decimal("0.00"),
            "igst_rate": Decimal("0.00"),
            "igst_amount": Decimal("0.00"),
        }

    @property
    def gst_amount(self) -> Decimal:
        return self.tax_breakdown['gst_amount']

    @property
    def total_price(self) -> Decimal:
        return self.tax_breakdown['total_price']

    def get_tax_breakdown(self, place_of_supply=None, seller_state=None) -> dict:
        curr = (self.currency or '').strip().upper()
        org_country = (getattr(self.organisation, 'country', '') or '').strip().upper() if getattr(self, 'organisation_id', None) else ''
        if curr == 'INR' or org_country == 'IN':
            return calculate_gst_breakdown(
                price=self.price,
                gst_rate=self.gst_rate,
                place_of_supply=place_of_supply,
                seller_state=seller_state,
            )
        return self.tax_breakdown

    def save(self, *args, **kwargs):
        curr = (self.currency or '').strip().upper()
        if curr and is_valid_iso_currency_code(curr):
            self.currency_minor_exponent = get_currency_exponent(curr)
            if self.price is not None:
                self.price_minor = to_minor_units(self.price, curr)
                self.price = quantize_for_currency(self.price, curr)
            if self.compare_at_price is not None:
                self.compare_at_price = quantize_for_currency(self.compare_at_price, curr)
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and any(f in update_fields for f in ('price', 'currency')):
                kwargs['update_fields'] = list(set(update_fields) | {'price_minor', 'currency_minor_exponent'})
        super().save(*args, **kwargs)


class StockMovement(BaseUUIDModel):
    """Immutable ledger of inventory stock movements for SparePartListing."""

    listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.CASCADE,
        related_name='stock_movements',
    )
    delta = models.IntegerField(help_text="Stock quantity change (+/-)")
    resulting_quantity = models.PositiveIntegerField(help_text="Stock quantity following movement")
    reason = models.CharField(
        max_length=20,
        choices=StockMovementReasonChoices.choices,
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stock_movements',
    )
    note = models.TextField(blank=True, default='')

    class Meta:
        verbose_name = 'Stock Movement'
        verbose_name_plural = 'Stock Movements'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['listing', '-created_at']),
            models.Index(fields=['reason']),
        ]

    def __str__(self):
        sign = '+' if self.delta > 0 else ''
        return f"{self.listing.mpn}: {sign}{self.delta} -> {self.resulting_quantity} ({self.reason})"

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk and not getattr(self, '_allow_update', False):
            raise ValueError("StockMovement records are append-only and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if not getattr(self, '_allow_delete', False):
            raise ValueError("StockMovement records are immutable and cannot be deleted.")
        super().delete(*args, **kwargs)


class ImmutableRecordError(NotImplementedError, ValueError):
    """Exception raised when an attempt is made to mutate or delete append-only ledger entries."""
    pass


class PriceChangeQuerySet(models.QuerySet):
    """QuerySet that enforces append-only semantics for PriceChange records."""

    def update(self, **kwargs):
        raise ImmutableRecordError("PriceChange records are append-only and cannot be updated.")

    def delete(self):
        raise ImmutableRecordError("PriceChange records are append-only and cannot be deleted.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ImmutableRecordError("PriceChange records are append-only and cannot be updated.")


class PriceChange(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    """Immutable ledger of price and compare_at_price modifications for SparePartListing."""

    currency_amount_fields = ('old_price', 'new_price', 'old_compare_at_price', 'new_compare_at_price')

    listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.CASCADE,
        related_name='price_changes',
    )
    old_price = models.DecimalField(max_digits=18, decimal_places=3)
    new_price = models.DecimalField(max_digits=18, decimal_places=3)
    old_compare_at_price = models.DecimalField(
        max_digits=18, decimal_places=3, null=True, blank=True
    )
    new_compare_at_price = models.DecimalField(
        max_digits=18, decimal_places=3, null=True, blank=True
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='price_changes',
    )
    note = models.CharField(max_length=255, blank=True, default='')

    objects = PriceChangeQuerySet.as_manager()

    class Meta:
        verbose_name = 'Price Change'
        verbose_name_plural = 'Price Changes'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['listing', '-created_at']),
        ]

    def __str__(self):
        return f"{self.listing.mpn}: £{self.old_price} -> £{self.new_price}"

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk and not getattr(self, '_allow_update', False):
            raise ImmutableRecordError("PriceChange records are append-only and cannot be updated.")
        curr = ''
        if self.listing_id:
            fields_cache = getattr(self._state, 'fields_cache', {}) or {}
            listing_obj = fields_cache.get('listing') or getattr(self, 'listing', None)
            if listing_obj is not None:
                curr = (getattr(listing_obj, 'currency', '') or '').strip().upper()
        if curr and is_valid_iso_currency_code(curr):
            for fname in self.currency_amount_fields:
                val = getattr(self, fname)
                if val is not None:
                    setattr(self, fname, quantize_for_currency(val, curr))
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if not getattr(self, '_allow_delete', False):
            raise ImmutableRecordError("PriceChange records are immutable and cannot be deleted.")
        super().delete(*args, **kwargs)


class BuyerFavouriteVehicle(BaseUUIDModel):
    """Saves an approved vehicle listing to an authenticated buyer's favourites list."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='favourite_vehicles',
        help_text="The buyer account who saved this vehicle.",
    )
    vehicle = models.ForeignKey(
        VehicleListing,
        on_delete=models.CASCADE,
        related_name='favourited_by',
        help_text="The vehicle listing saved as favourite.",
    )

    class Meta:
        verbose_name = 'Buyer Favourite Vehicle'
        verbose_name_plural = 'Buyer Favourite Vehicles'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'vehicle'],
                name='unique_buyer_vehicle_favourite',
            )
        ]
        indexes = [
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['vehicle']),
        ]

    def __str__(self):
        return f"{self.user.email} -> {self.vehicle.title} ({self.vehicle_id})"

    @property
    def buyer(self):
        return self.user

    @property
    def listing(self):
        return self.vehicle


class BuyerFavouritePart(BaseUUIDModel):
    """Saves an approved spare part listing to an authenticated buyer's favourites list."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='favourite_parts',
        help_text="The buyer account who saved this spare part.",
    )
    part = models.ForeignKey(
        SparePartListing,
        on_delete=models.CASCADE,
        related_name='favourited_by',
        help_text="The spare part listing saved as favourite.",
    )

    class Meta:
        verbose_name = 'Buyer Favourite Spare Part'
        verbose_name_plural = 'Buyer Favourite Spare Parts'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'part'],
                name='unique_buyer_part_favourite',
            )
        ]
        indexes = [
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['part']),
        ]

    def __str__(self):
        return f"{self.user.email} -> {self.part.name} ({self.part_id})"

    @property
    def buyer(self):
        return self.user

    @property
    def listing(self):
        return self.part


class OrderStatusChoices(models.TextChoices):
    PENDING_CONFIRMATION = 'PENDING_CONFIRMATION', 'Pending Confirmation'
    CONFIRMED = 'CONFIRMED', 'Confirmed'
    PROCESSING = 'PROCESSING', 'Processing'
    COMPLETED = 'COMPLETED', 'Completed'
    CANCELLED = 'CANCELLED', 'Cancelled'


class PaymentMethodChoices(models.TextChoices):
    ONLINE = 'ONLINE', 'Online Payment'
    COD = 'COD', 'Cash on Delivery'
    TRADE_CREDIT = 'TRADE_CREDIT', 'Pay by Approved Trade Credit'


class PaymentStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    AUTHORIZED = 'AUTHORIZED', 'Authorized'
    PAID = 'PAID', 'Paid'
    FAILED = 'FAILED', 'Failed'
    CANCELLED = 'CANCELLED', 'Cancelled'
    EXPIRED = 'EXPIRED', 'Expired'
    REFUNDED = 'REFUNDED', 'Refunded'


class CODCollectionStatusChoices(models.TextChoices):
    NOT_APPLICABLE = 'NOT_APPLICABLE', 'Not Applicable'
    PENDING = 'PENDING', 'Pending Collection'
    AWAITING_COLLECTION = 'AWAITING_COLLECTION', 'Awaiting Collection'
    COLLECTED = 'COLLECTED', 'Collected'
    FAILED_COLLECTION = 'FAILED_COLLECTION', 'Failed Collection'
    CANCELLED = 'CANCELLED', 'Cancelled'


class Order(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    currency_amount_fields = (
        'subtotal_taxable_amount',
        'cgst_amount',
        'sgst_amount',
        'igst_amount',
        'total_tax_amount',
        'total_amount',
        'total_discount_amount',
    )
    """Customer purchase order recording immutable financial and tax snapshots."""

    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='buyer_orders',
    )
    order_number = models.CharField(max_length=50, unique=True, db_index=True)
    idempotency_key = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        unique=True,
        db_index=True,
        help_text="Unique client-supplied idempotency key preventing duplicate order submissions.",
    )
    status = models.CharField(
        max_length=30,
        choices=OrderStatusChoices.choices,
        default=OrderStatusChoices.PENDING_CONFIRMATION,
        db_index=True,
    )
    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethodChoices.choices,
        default=PaymentMethodChoices.ONLINE,
        db_index=True,
    )
    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatusChoices.choices,
        default=PaymentStatusChoices.PENDING,
        db_index=True,
    )
    payment_reference = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Primary external payment identifier from provider (e.g. pay_xxx, pi_xxx).",
    )
    paid_at = models.DateTimeField(null=True, blank=True)

    # Cash on Delivery collection tracking
    cod_collection_status = models.CharField(
        max_length=30,
        choices=CODCollectionStatusChoices.choices,
        default=CODCollectionStatusChoices.NOT_APPLICABLE,
        db_index=True,
    )
    cod_collected_at = models.DateTimeField(null=True, blank=True)
    cod_collected_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='collected_cod_orders',
        help_text="Authorized staff member or courier agent who recorded the COD collection.",
    )
    cod_collection_notes = models.TextField(blank=True, default='')

    currency = models.CharField(max_length=10, default='INR')
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    country_code = models.CharField(max_length=2, blank=True, default='', db_index=True)
    place_of_supply = models.CharField(max_length=50, blank=True, default='')
    seller_state = models.CharField(max_length=50, blank=True, default='')
    payment_provider = models.CharField(max_length=30, blank=True, default='')

    # Shipping & delivery contact details
    shipping_name = models.CharField(max_length=255, blank=True, default='')
    shipping_phone = models.CharField(max_length=30, blank=True, default='')
    shipping_address_line1 = models.CharField(max_length=255, blank=True, default='')
    shipping_address_line2 = models.CharField(max_length=255, blank=True, default='')
    shipping_city = models.CharField(max_length=100, blank=True, default='')
    shipping_state = models.CharField(max_length=100, blank=True, default='')
    shipping_postal_code = models.CharField(max_length=20, blank=True, default='')
    shipping_country = models.CharField(max_length=100, blank=True, default='')

    # Financial snapshots
    subtotal_taxable_amount = models.DecimalField(max_digits=18, decimal_places=3)
    cgst_amount = models.DecimalField(max_digits=18, decimal_places=3, default=Decimal('0.00'))
    sgst_amount = models.DecimalField(max_digits=18, decimal_places=3, default=Decimal('0.00'))
    igst_amount = models.DecimalField(max_digits=18, decimal_places=3, default=Decimal('0.00'))
    total_tax_amount = models.DecimalField(max_digits=18, decimal_places=3)
    total_amount = models.DecimalField(max_digits=18, decimal_places=3)
    subtotal_taxable_minor = models.BigIntegerField(null=True, blank=True)
    total_tax_minor = models.BigIntegerField(null=True, blank=True)
    total_amount_minor = models.BigIntegerField(null=True, blank=True)
    tax_scheme = models.CharField(max_length=20, blank=True, default='')
    tax_lines_snapshot = models.JSONField(
        default=list,
        blank=True,
        help_text="Generalized country-agnostic tax breakdown lines.",
    )
    fx_rate_snapshot = models.JSONField(
        default=dict,
        blank=True,
        help_text="Optional immutable FX conversion rate metadata when cross-currency conversion was applied.",
    )
    tax_breakdown = models.JSONField(
        default=dict,
        blank=True,
        help_text="Immutable statutory tax calculation snapshot.",
    )

    # B2B Dealer Order Fields
    organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='b2b_orders',
        help_text="Dealer organisation under which this order was transacted.",
    )
    is_dealer_order = models.BooleanField(
        default=False,
        db_index=True,
        help_text="True if this order received verified B2B dealer pricing.",
    )
    total_discount_amount = models.DecimalField(
        max_digits=18,
        decimal_places=3,
        default=Decimal('0.00'),
        help_text="Total B2B dealer and volume discount savings across all items.",
    )
    total_discount_minor = models.BigIntegerField(null=True, blank=True)

    class Meta:
        verbose_name = 'Order'
        verbose_name_plural = 'Orders'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.order_number} ({self.buyer.email}) - {self.currency} {self.total_amount}"

    def clean(self):
        super().clean()
        if not self._state.adding and self.pk:
            try:
                db_instance = Order.objects.get(pk=self.pk)
                financial_fields = [
                    'subtotal_taxable_amount',
                    'cgst_amount',
                    'sgst_amount',
                    'igst_amount',
                    'total_tax_amount',
                    'total_amount',
                    'total_discount_amount',
                    'subtotal_taxable_minor',
                    'total_tax_minor',
                    'total_amount_minor',
                    'total_discount_minor',
                    'currency_minor_exponent',
                    'country_code',
                    'currency',
                ]
                for f in financial_fields:
                    old_val = getattr(db_instance, f)
                    new_val = getattr(self, f)
                    if old_val is not None and old_val != '' and old_val != new_val:
                        raise ValidationError(
                            f"Order {self.order_number} financial snapshot field '{f}' is immutable once created."
                        )
                # Verify tax_breakdown immutability: once saved with a snapshot, it cannot be tampered with
                if db_instance.tax_breakdown and self.tax_breakdown != db_instance.tax_breakdown:
                    raise ValidationError(
                        f"Order {self.order_number} tax snapshot is immutable once recorded."
                    )
            except Order.DoesNotExist:
                pass

    def save(self, *args, **kwargs):
        if self._state.adding:
            from platform_core.regional.money import (
                get_currency_exponent,
                is_valid_iso_currency_code,
                to_minor_units,
            )

            curr = (self.currency or '').strip().upper()
            if is_valid_iso_currency_code(curr):
                self._normalize_currency_amount_fields()
                self.currency_minor_exponent = get_currency_exponent(curr)
                if self.subtotal_taxable_minor is None and self.subtotal_taxable_amount is not None:
                    self.subtotal_taxable_minor = to_minor_units(self.subtotal_taxable_amount, curr)
                if self.total_tax_minor is None and self.total_tax_amount is not None:
                    self.total_tax_minor = to_minor_units(self.total_tax_amount, curr)
                if self.total_amount_minor is None and self.total_amount is not None:
                    self.total_amount_minor = to_minor_units(self.total_amount, curr)
                if self.total_discount_minor is None and self.total_discount_amount is not None:
                    self.total_discount_minor = to_minor_units(self.total_discount_amount, curr)
        if not self._state.adding and self.pk:
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                financial_fields = {
                    'subtotal_taxable_amount',
                    'cgst_amount',
                    'sgst_amount',
                    'igst_amount',
                    'total_tax_amount',
                    'total_amount',
                    'total_discount_amount',
                    'subtotal_taxable_minor',
                    'total_tax_minor',
                    'total_amount_minor',
                    'total_discount_minor',
                    'currency_minor_exponent',
                    'country_code',
                    'currency',
                    'tax_breakdown',
                }
                intersected = set(update_fields).intersection(financial_fields)
                if intersected:
                    try:
                        db_instance = Order.objects.get(pk=self.pk)
                        for f in intersected:
                            if getattr(self, f) != getattr(db_instance, f):
                                raise ValidationError(
                                    f"Order {self.order_number} financial snapshot field '{f}' is immutable once created."
                                )
                    except Order.DoesNotExist:
                        pass
            else:
                self.full_clean()
        else:
            self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.status != OrderStatusChoices.CANCELLED and self.payment_status == PaymentStatusChoices.PAID:
            raise ValidationError(
                f"Order {self.order_number} has completed payment records and cannot be deleted."
            )
        super().delete(*args, **kwargs)


class OrderItem(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    currency_amount_fields = (
        'unit_price',
        'taxable_amount',
        'cgst_amount',
        'sgst_amount',
        'igst_amount',
        'tax_amount',
        'total_amount',
        'retail_unit_price',
        'discount_amount',
    )
    """Line item in an order recording line-level tax snapshot at purchase time."""

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='items',
    )
    listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='order_items',
    )
    item_type = models.CharField(max_length=20, default='PART')
    title = models.CharField(max_length=255)
    brand = models.CharField(max_length=100, blank=True, default='')
    mpn = models.CharField(max_length=100, blank=True, default='')
    hsn_code = models.CharField(max_length=20, blank=True, default='')
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'))
    is_tax_verified = models.BooleanField(default=True)

    # Line item financial snapshot
    unit_price = models.DecimalField(max_digits=18, decimal_places=3)  # Effective unit price before GST
    quantity = models.PositiveIntegerField(default=1)
    taxable_amount = models.DecimalField(max_digits=18, decimal_places=3)  # unit_price * quantity
    cgst_amount = models.DecimalField(max_digits=18, decimal_places=3, default=Decimal('0.00'))
    sgst_amount = models.DecimalField(max_digits=18, decimal_places=3, default=Decimal('0.00'))
    igst_amount = models.DecimalField(max_digits=18, decimal_places=3, default=Decimal('0.00'))
    tax_amount = models.DecimalField(max_digits=18, decimal_places=3)
    total_amount = models.DecimalField(max_digits=18, decimal_places=3)
    unit_price_minor = models.BigIntegerField(null=True, blank=True)
    taxable_minor = models.BigIntegerField(null=True, blank=True)
    tax_minor = models.BigIntegerField(null=True, blank=True)
    total_minor = models.BigIntegerField(null=True, blank=True)

    # B2B Dealer Pricing Snapshot Fields
    retail_unit_price = models.DecimalField(
        max_digits=18,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Standard retail unit price at purchase time before any dealer discount.",
    )
    discount_amount = models.DecimalField(
        max_digits=18,
        decimal_places=3,
        default=Decimal('0.00'),
        help_text="Per-unit discount deducted from retail unit price for B2B dealer orders.",
    )
    pricing_tier = models.CharField(
        max_length=50,
        blank=True,
        default='',
        help_text="Applied dealer tier code (e.g. STANDARD, SILVER, GOLD, PLATINUM).",
    )
    pricing_rule_snapshot = models.JSONField(
        default=dict,
        blank=True,
        help_text="Immutable snapshot of the applied B2B dealer pricing rule at order placement.",
    )

    class Meta:
        verbose_name = 'Order Item'
        verbose_name_plural = 'Order Items'
        ordering = ['created_at']

    def __str__(self):
        return f"{self.title} x {self.quantity} (Order {self.order.order_number})"

    def clean(self):
        super().clean()
        if not self._state.adding and self.pk:
            try:
                db_instance = OrderItem.objects.get(pk=self.pk)
                financial_fields = [
                    'unit_price', 'quantity', 'taxable_amount',
                    'cgst_amount', 'sgst_amount', 'igst_amount',
                    'tax_amount', 'total_amount', 'gst_rate', 'hsn_code',
                    'retail_unit_price', 'discount_amount',
                ]
                for f in financial_fields:
                    if getattr(self, f) != getattr(db_instance, f):
                        raise ValidationError(
                            f"OrderItem {self.id} financial snapshot field '{f}' is immutable once created."
                        )
            except OrderItem.DoesNotExist:
                pass

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk:
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                financial_fields = {
                    'unit_price', 'quantity', 'taxable_amount',
                    'cgst_amount', 'sgst_amount', 'igst_amount',
                    'tax_amount', 'total_amount', 'gst_rate', 'hsn_code',
                    'retail_unit_price', 'discount_amount',
                }
                intersected = set(update_fields).intersection(financial_fields)
                if intersected:
                    try:
                        db_instance = OrderItem.objects.get(pk=self.pk)
                        for f in intersected:
                            if getattr(self, f) != getattr(db_instance, f):
                                raise ValidationError(
                                    f"OrderItem {self.id} financial snapshot field '{f}' is immutable once created."
                                )
                    except OrderItem.DoesNotExist:
                        pass
            else:
                self.full_clean()
        else:
            if self.order_id and getattr(self, 'order', None):
                curr = (self.order.currency or '').strip().upper()
                if curr and is_valid_iso_currency_code(curr):
                    if self.unit_price_minor is None and self.unit_price is not None:
                        self.unit_price_minor = to_minor_units(self.unit_price, curr)
                    if self.taxable_minor is None and self.taxable_amount is not None:
                        self.taxable_minor = to_minor_units(self.taxable_amount, curr)
                    if self.tax_minor is None and self.tax_amount is not None:
                        self.tax_minor = to_minor_units(self.tax_amount, curr)
                    if self.total_minor is None and self.total_amount is not None:
                        self.total_minor = to_minor_units(self.total_amount, curr)
            self.full_clean()
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.order_id and self.order.status != OrderStatusChoices.CANCELLED:
            raise ValidationError(
                f"OrderItem {self.id} is part of active order {self.order.order_number} and cannot be deleted."
            )
        super().delete(*args, **kwargs)


class VehicleEnquiryStatusChoices(models.TextChoices):
    NEW = 'NEW', 'New'
    RESPONDED = 'RESPONDED', 'Responded'
    CLOSED = 'CLOSED', 'Closed'


class VehicleEnquiry(BaseUUIDModel):
    """
    Direct buyer enquiry for a specific vehicle listing.
    Connects authenticated buyers directly with vehicle sellers.
    Tracks listing reference, buyer, seller, organisation, prefilled/edited message,
    and enquiry lifecycle status.
    """
    listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.CASCADE,
        related_name='enquiries',
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='sent_vehicle_enquiries',
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='received_vehicle_enquiries',
    )
    organisation = models.ForeignKey(
        Organisation,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='vehicle_enquiries',
    )
    message = models.TextField()
    buyer_phone = models.CharField(max_length=30, blank=True, default='')
    status = models.CharField(
        max_length=20,
        choices=VehicleEnquiryStatusChoices.choices,
        default=VehicleEnquiryStatusChoices.NEW,
        db_index=True,
    )
    seller_notes = models.TextField(blank=True, default='')
    seller_reply = models.TextField(blank=True, default='')
    replied_at = models.DateTimeField(null=True, blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Vehicle Enquiry'
        verbose_name_plural = 'Vehicle Enquiries'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['listing', '-created_at']),
        ]

    def __str__(self):
        return f"Enquiry on {self.listing.title} by {self.buyer.email} ({self.status})"


class PaymentTransaction(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    currency_amount_fields = ('amount',)
    """
    Immutable ledger record of payment attempts, authorizations, captures, and COD collections.
    """
    class TransactionTypeChoices(models.TextChoices):
        PAYMENT = 'PAYMENT', 'Payment'
        REFUND = 'REFUND', 'Refund'
        COD_COLLECTION = 'COD_COLLECTION', 'COD Collection'

    class StatusChoices(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        SUCCESS = 'SUCCESS', 'Success'
        FAILED = 'FAILED', 'Failed'
        CANCELLED = 'CANCELLED', 'Cancelled'
        EXPIRED = 'EXPIRED', 'Expired'

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='payment_transactions',
    )
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionTypeChoices.choices,
        default=TransactionTypeChoices.PAYMENT,
    )
    provider = models.CharField(
        max_length=30,
        help_text="Payment provider (e.g. RAZORPAY, STRIPE, COD)",
    )
    amount = models.DecimalField(max_digits=18, decimal_places=3)
    amount_minor = models.BigIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=10)
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    status = models.CharField(
        max_length=20,
        choices=StatusChoices.choices,
        default=StatusChoices.PENDING,
        db_index=True,
    )
    provider_transaction_id = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text="Provider's payment transaction ID (e.g. pay_xxx, pi_xxx)",
    )
    provider_order_id = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text="Provider's session or order ID (e.g. order_xxx, cs_xxx)",
    )
    provider_signature = models.CharField(max_length=255, blank=True, default='')
    idempotency_key = models.CharField(max_length=100, blank=True, null=True, db_index=True)
    error_code = models.CharField(max_length=100, blank=True, default='')
    error_message = models.TextField(blank=True, default='')
    raw_response = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Payment Transaction'
        verbose_name_plural = 'Payment Transactions'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', '-created_at']),
            models.Index(fields=['provider', 'status']),
            models.Index(fields=['provider_transaction_id']),
            models.Index(fields=['provider_order_id']),
        ]

    def __str__(self):
        return f"{self.provider} {self.transaction_type} ({self.currency} {self.amount}) - {self.status} (Order {self.order.order_number})"

    def save(self, *args, **kwargs):
        curr = (self.currency or '').strip().upper()
        if curr and is_valid_iso_currency_code(curr):
            self.currency_minor_exponent = get_currency_exponent(curr)
            if self.amount is not None:
                self.amount_minor = to_minor_units(self.amount, curr)
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and any(f in update_fields for f in ('amount', 'currency')):
                kwargs['update_fields'] = list(set(update_fields) | {'amount_minor', 'currency_minor_exponent'})
        super().save(*args, **kwargs)


class PaymentWebhookEvent(BaseUUIDModel):
    """
    Audit log of verified provider webhook events ensuring idempotent processing and replay defense.
    """
    provider = models.CharField(max_length=50, db_index=True)
    event_id = models.CharField(max_length=255, unique=True, db_index=True)
    event_type = models.CharField(max_length=100, db_index=True)
    processed = models.BooleanField(default=False, db_index=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    order = models.ForeignKey(
        Order,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='webhook_events',
    )
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Payment Webhook Event'
        verbose_name_plural = 'Payment Webhook Events'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.provider}:{self.event_type} ({self.event_id}) - Processed={self.processed}"


# =============================================================================
# Phase 5 Task 2: Shipping, Logistics and Order Tracking Models
# =============================================================================

class CarrierChoices(models.TextChoices):
    # India Domestic Carriers
    BLUE_DART = 'BLUE_DART', 'Blue Dart'
    DELHIVERY = 'DELHIVERY', 'Delhivery'
    DTDC = 'DTDC', 'DTDC Express'
    ECOM_EXPRESS = 'ECOM_EXPRESS', 'Ecom Express'
    INDIA_POST = 'INDIA_POST', 'India Post'
    # UK Domestic Carriers
    ROYAL_MAIL = 'ROYAL_MAIL', 'Royal Mail'
    DPD_UK = 'DPD_UK', 'DPD UK'
    EVRI = 'EVRI', 'Evri'
    YODEL = 'YODEL', 'Yodel'
    PARCELFORCE = 'PARCELFORCE', 'Parcelforce Worldwide'
    # Global / Cross-Border Carriers
    DHL = 'DHL', 'DHL Express'
    FEDEX = 'FEDEX', 'FedEx'
    UPS = 'UPS', 'UPS'
    # Custom / Local Couriers
    OTHER = 'OTHER', 'Other / Local Courier'


class ShipmentStatusChoices(models.TextChoices):
    CREATED = 'CREATED', 'Created'
    DISPATCHED = 'DISPATCHED', 'Dispatched'
    IN_TRANSIT = 'IN_TRANSIT', 'In Transit'
    OUT_FOR_DELIVERY = 'OUT_FOR_DELIVERY', 'Out for Delivery'
    DELIVERED = 'DELIVERED', 'Delivered'
    FAILED_DELIVERY = 'FAILED_DELIVERY', 'Failed Delivery'
    RETURNED = 'RETURNED', 'Returned'
    CANCELLED = 'CANCELLED', 'Cancelled'


class Shipment(BaseUUIDModel):
    """
    Logistics fulfillment package for items in an order by a specific seller.
    Preserves multi-seller isolation, partial fulfillment, and carrier dispatch history.
    """
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='shipments',
        help_text="Parent order being fulfilled.",
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='seller_shipments',
        help_text="Seller fulfilling this shipment package.",
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='organisation_shipments',
        help_text="Seller dealership organisation if applicable.",
    )
    shipment_number = models.CharField(
        max_length=60,
        unique=True,
        db_index=True,
        help_text="System-generated unique shipment package reference.",
    )
    carrier = models.CharField(
        max_length=50,
        choices=CarrierChoices.choices,
        default=CarrierChoices.OTHER,
        db_index=True,
    )
    carrier_name = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Carrier display name or custom courier name if carrier is OTHER.",
    )
    tracking_number = models.CharField(
        max_length=100,
        blank=True,
        default='',
        db_index=True,
        help_text="Carrier tracking reference / AWB / consignment number.",
    )
    tracking_url = models.URLField(
        max_length=500,
        blank=True,
        default='',
        help_text="Direct public tracking URL provided by carrier or generated by system.",
    )
    status = models.CharField(
        max_length=30,
        choices=ShipmentStatusChoices.choices,
        default=ShipmentStatusChoices.CREATED,
        db_index=True,
    )
    dispatched_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    estimated_delivery_at = models.DateTimeField(null=True, blank=True)
    delivery_notes = models.TextField(
        blank=True,
        default='',
        help_text="Handling instructions or seller dispatch notes.",
    )
    shipping_label_url = models.CharField(max_length=500, blank=True, default='')

    class Meta:
        verbose_name = 'Shipment'
        verbose_name_plural = 'Shipments'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', 'seller']),
            models.Index(fields=['tracking_number']),
            models.Index(fields=['status', '-created_at']),
        ]

    def __str__(self):
        return f"{self.shipment_number} ({self.carrier}: {self.tracking_number or 'No Tracking'}) - {self.status}"


class ShipmentItem(BaseUUIDModel):
    """
    Associates specific order items and quantities to a shipment package.
    """
    shipment = models.ForeignKey(
        Shipment,
        on_delete=models.CASCADE,
        related_name='items',
    )
    order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.CASCADE,
        related_name='shipment_items',
    )
    quantity = models.PositiveIntegerField(
        default=1,
        help_text="Number of units of the order item allocated to this package.",
    )

    class Meta:
        verbose_name = 'Shipment Item'
        verbose_name_plural = 'Shipment Items'
        ordering = ['created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['shipment', 'order_item'],
                name='unique_shipment_order_item',
            )
        ]

    def __str__(self):
        return f"{self.order_item.title} x {self.quantity} (Shipment {self.shipment.shipment_number})"


class TrackingEvent(BaseUUIDModel):
    """
    Chronological tracking history event for a shipment.
    Records status checkpoints, locations, and timestamps.
    """
    shipment = models.ForeignKey(
        Shipment,
        on_delete=models.CASCADE,
        related_name='tracking_events',
    )
    status = models.CharField(
        max_length=30,
        choices=ShipmentStatusChoices.choices,
        db_index=True,
    )
    location = models.CharField(max_length=255, blank=True, default='')
    description = models.TextField()
    event_timestamp = models.DateTimeField(default=timezone.now, db_index=True)
    external_checkpoint_id = models.CharField(
        max_length=150,
        blank=True,
        default='',
        db_index=True,
        help_text="Unique checkpoint identifier from carrier webhook/polling to prevent duplicates.",
    )

    class Meta:
        verbose_name = 'Tracking Event'
        verbose_name_plural = 'Tracking Events'
        ordering = ['event_timestamp', 'created_at']
        indexes = [
            models.Index(fields=['shipment', '-event_timestamp']),
            models.Index(fields=['shipment', 'external_checkpoint_id']),
        ]

    def __str__(self):
        return f"{self.shipment.shipment_number} @ {self.event_timestamp}: {self.status} - {self.description[:40]}"


# =============================================================================
# Phase 5 Task 3: Returns, Refunds and Dispute Management Models
# =============================================================================

class ReturnRequestTypeChoices(models.TextChoices):
    CANCELLATION = 'CANCELLATION', 'Order Cancellation'
    RETURN = 'RETURN', 'Item Return'


class ReturnRequestStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending Review'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    COMPLETED = 'COMPLETED', 'Completed'
    CANCELLED = 'CANCELLED', 'Cancelled by Buyer'


class ReturnReasonChoices(models.TextChoices):
    DEFECTIVE_ITEM = 'DEFECTIVE_ITEM', 'Defective or Damaged Item'
    INCORRECT_ITEM = 'INCORRECT_ITEM', 'Incorrect Item Delivered'
    NOT_AS_DESCRIBED = 'NOT_AS_DESCRIBED', 'Item Not as Described'
    ORDERED_BY_MISTAKE = 'ORDERED_BY_MISTAKE', 'Ordered by Mistake'
    DELIVERY_DELAY = 'DELIVERY_DELAY', 'Severe Delivery Delay'
    BUYER_CANCEL = 'BUYER_CANCEL', 'Buyer Changed Mind'
    OTHER = 'OTHER', 'Other Reason'


class ReturnRequest(BaseUUIDModel):
    """
    Formal buyer request for order cancellation or physical item return.
    Connects buyer, seller, order, optional order item, reason, evidence, and review workflow.
    """
    request_number = models.CharField(
        max_length=60,
        unique=True,
        db_index=True,
        help_text="System-generated unique reference (e.g. RET-YYYYMMDD-XXXXXXXX).",
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='return_requests',
        help_text="Parent order for this cancellation or return request.",
    )
    order_item = models.ForeignKey(
        OrderItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='return_requests',
        help_text="Specific line item being returned. Null if whole order cancellation.",
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='buyer_return_requests',
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='seller_return_requests',
        help_text="Seller responsible for fulfilling this order or item.",
    )
    request_type = models.CharField(
        max_length=20,
        choices=ReturnRequestTypeChoices.choices,
        default=ReturnRequestTypeChoices.RETURN,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=ReturnRequestStatusChoices.choices,
        default=ReturnRequestStatusChoices.PENDING,
        db_index=True,
    )
    reason = models.CharField(
        max_length=40,
        choices=ReturnReasonChoices.choices,
        default=ReturnReasonChoices.OTHER,
        db_index=True,
    )
    description = models.TextField(blank=True, default='')
    evidence_urls = models.JSONField(
        default=list,
        blank=True,
        help_text="List of supporting photo/document URLs uploaded via upload-image.",
    )
    requested_quantity = models.PositiveIntegerField(
        default=1,
        help_text="Number of units requested for return/cancellation.",
    )
    refund_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Calculated or requested refund value.",
    )
    seller_notes = models.TextField(blank=True, default='')
    rejection_reason = models.TextField(blank=True, default='')
    reviewed_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_return_requests',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Return Request'
        verbose_name_plural = 'Return Requests'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', 'status']),
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['request_type', 'status']),
        ]

    def __str__(self):
        return f"{self.request_number} ({self.request_type}) - {self.status} (Order {self.order.order_number})"


class RefundStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending Approval'
    PROCESSING = 'PROCESSING', 'Processing Gateway / Payout'
    PROCESSING_UNKNOWN = 'PROCESSING_UNKNOWN', 'Processing Unknown (Gateway Timeout)'
    SUCCEEDED = 'SUCCEEDED', 'Succeeded'
    FAILED = 'FAILED', 'Failed'
    CANCELLED = 'CANCELLED', 'Cancelled'


class RefundMethodChoices(models.TextChoices):
    ORIGINAL_PAYMENT = 'ORIGINAL_PAYMENT', 'Original Payment Gateway'
    BANK_TRANSFER = 'BANK_TRANSFER', 'Direct Bank Transfer / NEFT'
    MANUAL_PAYOUT = 'MANUAL_PAYOUT', 'Manual Ops Payout / Cash Voucher'


class Refund(CurrencyDecimalNormalizationMixin, BaseUUIDModel):
    currency_amount_fields = ('amount',)
    """
    Authoritative record of a customer refund.
    Tied to an order, an optional return request or dispute, and the underlying payment transaction.
    """
    refund_number = models.CharField(
        max_length=60,
        unique=True,
        db_index=True,
        help_text="System-generated unique refund reference (e.g. REF-YYYYMMDD-XXXXXXXX).",
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='refunds',
    )
    return_request = models.ForeignKey(
        ReturnRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='refunds',
    )
    dispute = models.ForeignKey(
        'Dispute',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='refunds',
    )
    amount = models.DecimalField(max_digits=18, decimal_places=3)
    amount_minor = models.BigIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=10, default='INR')
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    status = models.CharField(
        max_length=30,
        choices=RefundStatusChoices.choices,
        default=RefundStatusChoices.PENDING,
        db_index=True,
    )
    refund_method = models.CharField(
        max_length=30,
        choices=RefundMethodChoices.choices,
        default=RefundMethodChoices.ORIGINAL_PAYMENT,
    )
    gateway_provider = models.CharField(max_length=30, blank=True, default='')
    gateway_refund_id = models.CharField(max_length=255, blank=True, default='', db_index=True)
    idempotency_key = models.CharField(
        max_length=100,
        blank=True,
        default='',
        db_index=True,
        help_text="Gateway refund idempotency key preserved across safe retries."
    )
    reason = models.CharField(max_length=255, blank=True, default='')
    failure_reason = models.TextField(blank=True, default='')
    notes = models.TextField(blank=True, default='')
    processed_at = models.DateTimeField(null=True, blank=True)
    reconciliation_attempts = models.PositiveIntegerField(
        default=0,
        help_text="Number of background or manual reconciliation attempts executed."
    )
    last_reconciliation_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp of the most recent gateway inquiry reconciliation attempt."
    )
    next_reconciliation_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Timestamp after which the next background reconciliation attempt is scheduled."
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_refunds',
    )
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_refunds',
    )

    class Meta:
        verbose_name = 'Refund'
        verbose_name_plural = 'Refunds'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', 'status']),
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['gateway_refund_id']),
        ]

    def __str__(self):
        return f"{self.refund_number}: {self.currency} {self.amount} ({self.status}) - Order {self.order.order_number}"

    def save(self, *args, **kwargs):
        curr = (self.currency or '').strip().upper()
        if curr and is_valid_iso_currency_code(curr):
            self.currency_minor_exponent = get_currency_exponent(curr)
            if self.amount is not None:
                self.amount_minor = to_minor_units(self.amount, curr)
            update_fields = kwargs.get('update_fields')
            if update_fields is not None and any(f in update_fields for f in ('amount', 'currency')):
                kwargs['update_fields'] = list(set(update_fields) | {'amount_minor', 'currency_minor_exponent'})
        super().save(*args, **kwargs)


class DisputeCategoryChoices(models.TextChoices):
    ITEM_NOT_RECEIVED = 'ITEM_NOT_RECEIVED', 'Item Not Received'
    SIGNIFICANTLY_NOT_AS_DESCRIBED = 'SIGNIFICANTLY_NOT_AS_DESCRIBED', 'Significantly Not as Described'
    DAMAGED_OR_DEFECTIVE = 'DAMAGED_OR_DEFECTIVE', 'Damaged or Defective Item'
    UNAUTHORIZED_TRANSACTION = 'UNAUTHORIZED_TRANSACTION', 'Unauthorized Transaction / Fraud'
    REFUND_NOT_PROCESSED = 'REFUND_NOT_PROCESSED', 'Refund Not Processed'
    OTHER = 'OTHER', 'Other Commercial Dispute'


class DisputeStatusChoices(models.TextChoices):
    OPEN = 'OPEN', 'Open'
    UNDER_REVIEW = 'UNDER_REVIEW', 'Under Review'
    RESOLVED = 'RESOLVED', 'Resolved'
    REJECTED = 'REJECTED', 'Rejected'
    ESCALATED = 'ESCALATED', 'Escalated to Senior Ops'


class DisputeResolutionChoices(models.TextChoices):
    REFUND_ISSUED = 'REFUND_ISSUED', 'Full / Partial Refund Issued'
    REPLACEMENT_ISSUED = 'REPLACEMENT_ISSUED', 'Replacement Part Issued'
    BUYER_REJECTED = 'BUYER_REJECTED', 'Claim Rejected in Favor of Seller'
    MUTUAL_AGREEMENT = 'MUTUAL_AGREEMENT', 'Settled via Mutual Agreement'
    DISMISSED = 'DISMISSED', 'Dismissed / Inactive'


class DisputePriorityChoices(models.TextChoices):
    LOW = 'LOW', 'Low'
    MEDIUM = 'MEDIUM', 'Medium'
    HIGH = 'HIGH', 'High'
    CRITICAL = 'CRITICAL', 'Critical'


class Dispute(BaseUUIDModel):
    """
    Marketplace dispute mediation record connecting buyer, seller, and platform operations staff.
    """
    dispute_number = models.CharField(
        max_length=60,
        unique=True,
        db_index=True,
        help_text="System-generated unique dispute reference (e.g. DISP-YYYYMMDD-XXXXXXXX).",
    )
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='disputes',
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='buyer_disputes',
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='seller_disputes',
    )
    category = models.CharField(
        max_length=40,
        choices=DisputeCategoryChoices.choices,
        default=DisputeCategoryChoices.OTHER,
        db_index=True,
    )
    status = models.CharField(
        max_length=20,
        choices=DisputeStatusChoices.choices,
        default=DisputeStatusChoices.OPEN,
        db_index=True,
    )
    priority = models.CharField(
        max_length=20,
        choices=DisputePriorityChoices.choices,
        default=DisputePriorityChoices.MEDIUM,
    )
    description = models.TextField()
    evidence_urls = models.JSONField(default=list, blank=True)
    resolution = models.CharField(
        max_length=30,
        choices=DisputeResolutionChoices.choices,
        blank=True,
        default='',
    )
    resolution_notes = models.TextField(blank=True, default='')
    resolved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='resolved_disputes',
    )
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Dispute'
        verbose_name_plural = 'Disputes'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', 'status']),
            models.Index(fields=['buyer', 'status']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['status', 'priority']),
        ]

    def __str__(self):
        return f"{self.dispute_number}: {self.category} ({self.status}) - Order {self.order.order_number}"


class DisputeEventTypeChoices(models.TextChoices):
    STATUS_CHANGE = 'STATUS_CHANGE', 'Status Changed'
    COMMENT = 'COMMENT', 'User Comment'
    EVIDENCE_ADDED = 'EVIDENCE_ADDED', 'Evidence Added'
    DECISION_RECORDED = 'DECISION_RECORDED', 'Decision Recorded'


class DisputeEvent(BaseUUIDModel):
    """
    Chronological activity log and mediation messages for a dispute.
    """
    dispute = models.ForeignKey(
        Dispute,
        on_delete=models.CASCADE,
        related_name='events',
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dispute_events',
    )
    event_type = models.CharField(
        max_length=30,
        choices=DisputeEventTypeChoices.choices,
        default=DisputeEventTypeChoices.COMMENT,
    )
    message = models.TextField()
    attachments = models.JSONField(default=list, blank=True)

    class Meta:
        verbose_name = 'Dispute Event'
        verbose_name_plural = 'Dispute Events'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['dispute', 'created_at']),
        ]

    def __str__(self):
        actor_name = self.actor.email if self.actor else 'System'
        return f"{self.dispute.dispute_number} @ {self.created_at}: {actor_name} - {self.event_type}"


# =============================================================================
# Phase 5 Task 4: Reviews, Ratings & Seller Reputation Models
# =============================================================================

class ReviewStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending Moderation'
    APPROVED = 'APPROVED', 'Approved / Published'
    FLAGGED = 'FLAGGED', 'Flagged for Review'
    REJECTED = 'REJECTED', 'Rejected / Hidden'


class ProductReview(BaseUUIDModel):
    """
    Verified purchaser review and rating for a purchased spare part listing.
    Ensures 1:1 linkage to OrderItem preventing duplicate submissions.
    """
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='product_reviews',
        help_text="Order containing the purchased item.",
    )
    order_item = models.OneToOneField(
        OrderItem,
        on_delete=models.CASCADE,
        related_name='product_review',
        help_text="Line item representing the specific eligible purchase.",
    )
    listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.CASCADE,
        related_name='reviews',
        help_text="The reviewed spare part listing.",
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='product_reviews',
        help_text="The verified buyer who submitted the review.",
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='received_product_reviews',
        help_text="The seller whose item was purchased.",
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='received_product_reviews',
    )
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text="Product rating score between 1 and 5 stars.",
    )
    title = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Short headline summary of the review.",
    )
    comment = models.TextField(
        help_text="Detailed written feedback about the item.",
    )
    status = models.CharField(
        max_length=20,
        choices=ReviewStatusChoices.choices,
        default=ReviewStatusChoices.APPROVED,
        db_index=True,
    )
    is_verified_purchase = models.BooleanField(
        default=True,
        help_text="Affirms review was submitted by a verified customer.",
    )
    seller_reply = models.TextField(
        blank=True,
        default='',
        help_text="Public merchant response to the buyer's review.",
    )
    seller_reply_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when the seller posted their response.",
    )
    seller_replied_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='replied_product_reviews',
    )
    helpful_votes = models.PositiveIntegerField(
        default=0,
        help_text="Count of community members who found this review helpful.",
    )

    class Meta:
        verbose_name = 'Product Review'
        verbose_name_plural = 'Product Reviews'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['listing', 'status', '-created_at']),
            models.Index(fields=['seller', 'status', '-created_at']),
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['order', 'buyer']),
        ]

    def __str__(self):
        return f"Review ({self.rating}★) on {self.listing.name} by {self.buyer.email}"


class SellerReview(BaseUUIDModel):
    """
    Seller rating and reputation review submitted by a verified customer for an order.
    Constrained to one seller review per order per seller.
    """
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='seller_reviews',
        help_text="Order during which the buyer interacted with this seller.",
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='given_seller_reviews',
        help_text="Buyer submitting the rating.",
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='received_seller_reviews',
        help_text="Seller receiving the rating.",
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='received_seller_reviews',
    )
    rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        help_text="Overall seller performance rating (1 to 5 stars).",
    )
    communication_rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        null=True,
        blank=True,
        help_text="Optional rating for seller communication (1 to 5).",
    )
    delivery_rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        null=True,
        blank=True,
        help_text="Optional rating for dispatch speed and packaging (1 to 5).",
    )
    item_description_rating = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(5)],
        null=True,
        blank=True,
        help_text="Optional rating for item matching description accurately (1 to 5).",
    )
    comment = models.TextField(
        blank=True,
        default='',
        help_text="Written feedback regarding the seller's service and reliability.",
    )
    status = models.CharField(
        max_length=20,
        choices=ReviewStatusChoices.choices,
        default=ReviewStatusChoices.APPROVED,
        db_index=True,
    )
    is_verified_purchase = models.BooleanField(
        default=True,
        help_text="Indicates rating originates from a validated customer order.",
    )
    seller_reply = models.TextField(
        blank=True,
        default='',
        help_text="Seller's public response to customer feedback.",
    )
    seller_reply_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    seller_replied_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='replied_seller_reviews',
    )

    class Meta:
        verbose_name = 'Seller Review'
        verbose_name_plural = 'Seller Reviews'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['order', 'seller'],
                name='unique_order_seller_review',
            )
        ]
        indexes = [
            models.Index(fields=['seller', 'status', '-created_at']),
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['order', 'seller']),
        ]

    def __str__(self):
        return f"Seller Rating ({self.rating}★) for {self.seller.email} by {self.buyer.email}"


class ReviewReportReasonChoices(models.TextChoices):
    SPAM = 'SPAM', 'Spam, promotional, or advertising content'
    OFFENSIVE = 'OFFENSIVE', 'Profanity, harassment, or hate speech'
    INAPPROPRIATE = 'INAPPROPRIATE', 'Inappropriate or sexually explicit content'
    MISLEADING = 'MISLEADING', 'Fake, misleading, or deceptive review'
    DEFAMATORY = 'DEFAMATORY', 'Defamatory or personal attack'
    OTHER = 'OTHER', 'Other policy violation'


class ReviewReportStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending Moderation'
    RESOLVED = 'RESOLVED', 'Resolved'
    DISMISSED = 'DISMISSED', 'Dismissed'


class ReviewReportActionChoices(models.TextChoices):
    NO_ACTION = 'NO_ACTION', 'No Action Taken'
    REVIEW_HIDDEN = 'REVIEW_HIDDEN', 'Review Hidden / Rejected'
    REVIEW_DELETED = 'REVIEW_DELETED', 'Review Deleted'
    DISMISSED = 'DISMISSED', 'Report Dismissed'


class ReviewReport(BaseUUIDModel):
    """
    Community flag or seller report on a product or seller review requiring administrator moderation.
    """
    product_review = models.ForeignKey(
        ProductReview,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='reports',
    )
    seller_review = models.ForeignKey(
        SellerReview,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name='reports',
    )
    reporter = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='submitted_review_reports',
    )
    reason = models.CharField(
        max_length=30,
        choices=ReviewReportReasonChoices.choices,
        default=ReviewReportReasonChoices.OTHER,
        db_index=True,
    )
    details = models.TextField(
        blank=True,
        default='',
        help_text="Detailed explanation of the policy violation.",
    )
    status = models.CharField(
        max_length=20,
        choices=ReviewReportStatusChoices.choices,
        default=ReviewReportStatusChoices.PENDING,
        db_index=True,
    )
    action_taken = models.CharField(
        max_length=30,
        choices=ReviewReportActionChoices.choices,
        default=ReviewReportActionChoices.NO_ACTION,
    )
    admin_notes = models.TextField(
        blank=True,
        default='',
    )
    resolved_by = models.ForeignKey(
        User,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='resolved_review_reports',
    )
    resolved_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = 'Review Report'
        verbose_name_plural = 'Review Reports'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['reporter', '-created_at']),
        ]

    def __str__(self):
        target = f"ProductReview {self.product_review_id}" if self.product_review_id else f"SellerReview {self.seller_review_id}"
        return f"Report on {target} by {self.reporter.email} ({self.status})"


class ProductReviewHelpfulVote(BaseUUIDModel):
    """
    Tracks community votes marking a product review as helpful.
    """
    review = models.ForeignKey(
        ProductReview,
        on_delete=models.CASCADE,
        related_name='votes',
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='review_helpful_votes',
    )

    class Meta:
        verbose_name = 'Product Review Helpful Vote'
        verbose_name_plural = 'Product Review Helpful Votes'
        constraints = [
            models.UniqueConstraint(
                fields=['review', 'user'],
                name='unique_review_helpful_vote',
            )
        ]


# =============================================================================
# Motor Vehicle Purchase Lifecycle: Offers, Proposals, Actions, and VehicleOrder
# =============================================================================

class VehicleOfferStatusChoices(models.TextChoices):
    PENDING_DEALER = 'PENDING_DEALER', 'Pending Dealer Review'
    PENDING_BUYER = 'PENDING_BUYER', 'Pending Buyer Review (Counteroffer)'
    ACCEPTED = 'ACCEPTED', 'Offer Accepted'
    REJECTED = 'REJECTED', 'Offer Rejected'
    WITHDRAWN = 'WITHDRAWN', 'Offer Withdrawn'
    EXPIRED = 'EXPIRED', 'Offer Expired'
    SUPERSEDED = 'SUPERSEDED', 'Superseded by Another Accepted Offer'


class VehicleHandoverTypeChoices(models.TextChoices):
    COLLECTION = 'COLLECTION', 'Dealership Collection'
    DELIVERY = 'DELIVERY', 'Dealer Delivery'


class VehicleOfferActionTypeChoices(models.TextChoices):
    SUBMITTED = 'SUBMITTED', 'Initial Offer Submitted'
    COUNTERED = 'COUNTERED', 'Counteroffer Submitted'
    ACCEPTED = 'ACCEPTED', 'Offer Accepted'
    REJECTED = 'REJECTED', 'Offer Rejected'
    WITHDRAWN = 'WITHDRAWN', 'Offer Withdrawn'
    EXPIRED = 'EXPIRED', 'Offer Expired'
    SUPERSEDED = 'SUPERSEDED', 'Offer Superseded'


class VehicleOrderStatusChoices(models.TextChoices):
    PAYMENT_PENDING = 'PAYMENT_PENDING', 'Payment Pending'
    PAYMENT_SUBMITTED = 'PAYMENT_SUBMITTED', 'Payment Submitted by Buyer'
    PAYMENT_CONFIRMED = 'PAYMENT_CONFIRMED', 'Payment Confirmed by Dealer'
    DOCUMENTS_PENDING = 'DOCUMENTS_PENDING', 'Documents Pending Verification'
    READY_FOR_HANDOVER = 'READY_FOR_HANDOVER', 'Ready for Handover'
    COMPLETED = 'COMPLETED', 'Completed'
    CANCELLED = 'CANCELLED', 'Cancelled'
    DISPUTED = 'DISPUTED', 'Disputed'


class VehiclePurchaseOffer(BaseUUIDModel):
    """
    Persistent negotiation container for a buyer's vehicle purchase offer on a VehicleListing.
    Tracks negotiation status, current revision round, and expiration.
    Actual terms and counteroffers are append-only in VehicleOfferProposal.
    Actions are append-only in VehicleOfferAction.
    """
    listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.PROTECT,
        related_name='purchase_offers',
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='buyer_vehicle_offers',
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='seller_vehicle_offers',
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='organisation_vehicle_offers',
    )
    status = models.CharField(
        max_length=30,
        choices=VehicleOfferStatusChoices.choices,
        default=VehicleOfferStatusChoices.PENDING_DEALER,
        db_index=True,
    )
    current_round = models.PositiveIntegerField(default=1)
    agreed_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
    )
    currency = models.CharField(max_length=10, default='GBP')
    expires_at = models.DateTimeField(db_index=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Vehicle Purchase Offer'
        verbose_name_plural = 'Vehicle Purchase Offers'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['listing', 'status']),
            models.Index(fields=['buyer', 'status']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['expires_at', 'status']),
        ]

    def __str__(self):
        return f"Offer {self.id} on {self.listing.title} ({self.status}) - Round {self.current_round}"

    @property
    def latest_proposal(self):
        return self.proposals.order_by('-revision_number').first()

    @property
    def is_active(self) -> bool:
        return self.status in (
            VehicleOfferStatusChoices.PENDING_DEALER,
            VehicleOfferStatusChoices.PENDING_BUYER,
        )


class VehicleOfferProposal(BaseUUIDModel):
    """
    Immutable commercial proposal terms within a VehiclePurchaseOffer round.
    Captures offered price, handover preference, notes, and the proposing author.
    Once written, proposals cannot be edited or deleted.
    """
    offer = models.ForeignKey(
        VehiclePurchaseOffer,
        on_delete=models.CASCADE,
        related_name='proposals',
    )
    revision_number = models.PositiveIntegerField()
    proposed_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='proposed_vehicle_offer_terms',
    )
    proposed_by_role = models.CharField(
        max_length=20,
        choices=[('BUYER', 'Buyer'), ('DEALER', 'Dealer')],
    )
    offered_price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=10, default='GBP')
    handover_preference = models.CharField(
        max_length=20,
        choices=VehicleHandoverTypeChoices.choices,
        default=VehicleHandoverTypeChoices.COLLECTION,
    )
    notes = models.TextField(blank=True, default='')

    class Meta:
        verbose_name = 'Vehicle Offer Proposal'
        verbose_name_plural = 'Vehicle Offer Proposals'
        ordering = ['revision_number']
        constraints = [
            models.UniqueConstraint(
                fields=['offer', 'revision_number'],
                name='unique_offer_proposal_revision',
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk:
            raise ImmutableRecordError("VehicleOfferProposal records are immutable and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("VehicleOfferProposal records are immutable and cannot be deleted.")

    def __str__(self):
        return f"Proposal R{self.revision_number} for Offer {self.offer_id}: {self.currency} {self.offered_price}"


class VehicleOfferAction(BaseUUIDModel):
    """
    Immutable audit history log of negotiation actions:
    SUBMITTED, COUNTERED, ACCEPTED, REJECTED, WITHDRAWN, EXPIRED, SUPERSEDED.
    """
    offer = models.ForeignKey(
        VehiclePurchaseOffer,
        on_delete=models.CASCADE,
        related_name='actions',
    )
    proposal = models.ForeignKey(
        VehicleOfferProposal,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='actions',
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='vehicle_offer_actions',
    )
    action_type = models.CharField(
        max_length=30,
        choices=VehicleOfferActionTypeChoices.choices,
    )
    notes = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Vehicle Offer Action'
        verbose_name_plural = 'Vehicle Offer Actions'
        ordering = ['created_at']

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk:
            raise ImmutableRecordError("VehicleOfferAction records are immutable and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("VehicleOfferAction records are immutable and cannot be deleted.")

    def __str__(self):
        return f"Action {self.action_type} by {self.actor.email} on Offer {self.offer_id}"


class VehicleOrder(BaseUUIDModel):
    """
    Dedicated Motor Vehicle Purchase Order.
    Created when an offer is formally accepted.
    Enforces atomic vehicle reservation and strict separation from spare-part orders.
    Initial status: PAYMENT_PENDING.
    """
    order_number = models.CharField(
        max_length=50,
        unique=True,
        db_index=True,
    )
    listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.PROTECT,
        related_name='vehicle_orders',
    )
    accepted_offer = models.OneToOneField(
        VehiclePurchaseOffer,
        on_delete=models.PROTECT,
        related_name='vehicle_order',
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='purchased_vehicle_orders',
    )
    seller = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='sold_vehicle_orders',
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='organisation_vehicle_orders',
    )
    status = models.CharField(
        max_length=30,
        choices=VehicleOrderStatusChoices.choices,
        default=VehicleOrderStatusChoices.PAYMENT_PENDING,
        db_index=True,
    )
    agreed_price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=10, default='GBP')
    handover_type = models.CharField(
        max_length=20,
        choices=VehicleHandoverTypeChoices.choices,
        default=VehicleHandoverTypeChoices.COLLECTION,
    )
    handover_address = models.JSONField(default=dict, blank=True)
    payment_deadline = models.DateTimeField(db_index=True)
    market_timezone = models.CharField(max_length=50, default='Europe/London')
    payment_submitted_at = models.DateTimeField(null=True, blank=True, db_index=True)
    payment_confirmed_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='confirmed_vehicle_orders',
    )
    listing_snapshot = models.JSONField(default=dict, blank=True)
    cancellation_reason = models.TextField(blank=True, default='')
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Vehicle Order'
        verbose_name_plural = 'Vehicle Orders'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['listing', 'status']),
            models.Index(fields=['buyer', 'status']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['payment_deadline', 'status']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['listing'],
                condition=models.Q(status__in=[
                    VehicleOrderStatusChoices.PAYMENT_PENDING,
                    VehicleOrderStatusChoices.PAYMENT_SUBMITTED,
                    VehicleOrderStatusChoices.PAYMENT_CONFIRMED,
                    VehicleOrderStatusChoices.DOCUMENTS_PENDING,
                    VehicleOrderStatusChoices.READY_FOR_HANDOVER,
                ]),
                name='unique_active_vehicle_order_per_listing',
            ),
        ]

    def __str__(self):
        return f"VehicleOrder {self.order_number} ({self.status}) - {self.currency} {self.agreed_price}"


class VehiclePaymentReportStatusChoices(models.TextChoices):
    PENDING_VERIFICATION = 'PENDING_VERIFICATION', 'Pending Dealer Verification'
    CONFIRMED = 'CONFIRMED', 'Confirmed by Dealer'
    REJECTED = 'REJECTED', 'Rejected'
    FLAGGED = 'FLAGGED', 'Flagged with Discrepancy'


class VehiclePaymentEscalationLevelChoices(models.TextChoices):
    NONE = 'NONE', 'None'
    WARNING_48H = 'WARNING_48H', '48h Warning Sent'
    OVERDUE_72H = 'OVERDUE_72H', '72h Overdue'
    ESCALATED_120H = 'ESCALATED_120H', 'Operations Escalated'


class VehiclePaymentReport(BaseUUIDModel):
    """
    Auditable offline payment report submitted by the buyer.
    Captures bank transfer reference, date/time paid, amount, and currency.
    Original submission details are append-only/immutable to preserve evidence.
    """
    order = models.ForeignKey(
        VehicleOrder,
        on_delete=models.PROTECT,
        related_name='payment_reports',
    )
    submitted_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='submitted_vehicle_payment_reports',
    )
    amount_paid = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=10)
    payment_reference = models.CharField(max_length=100, db_index=True)
    paid_at = models.DateTimeField()
    payment_notes = models.TextField(blank=True, default='')
    status = models.CharField(
        max_length=30,
        choices=VehiclePaymentReportStatusChoices.choices,
        default=VehiclePaymentReportStatusChoices.PENDING_VERIFICATION,
        db_index=True,
    )
    verified_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='verified_vehicle_payment_reports',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    verification_notes = models.TextField(blank=True, default='')
    escalation_level = models.CharField(
        max_length=30,
        choices=VehiclePaymentEscalationLevelChoices.choices,
        default=VehiclePaymentEscalationLevelChoices.NONE,
        db_index=True,
    )
    escalated_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Vehicle Payment Report'
        verbose_name_plural = 'Vehicle Payment Reports'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['order', 'status']),
            models.Index(fields=['submitted_by', 'status']),
            models.Index(fields=['status', 'created_at']),
        ]

    def __str__(self):
        return f"PaymentReport {self.payment_reference} for {self.order.order_number} ({self.status})"


class VehiclePaymentVerificationEventTypeChoices(models.TextChoices):
    PAYMENT_REPORTED = 'PAYMENT_REPORTED', 'Buyer Reported Payment'
    VERIFICATION_CONFIRMED = 'VERIFICATION_CONFIRMED', 'Dealer Confirmed Receipt'
    VERIFICATION_REJECTED = 'VERIFICATION_REJECTED', 'Dealer Rejected Payment'
    VERIFICATION_FLAGGED = 'VERIFICATION_FLAGGED', 'Dealer Flagged Discrepancy'
    WARNING_48H_TRIGGERED = 'WARNING_48H_TRIGGERED', '48h Verification Warning'
    OVERDUE_72H_TRIGGERED = 'OVERDUE_72H_TRIGGERED', '72h Verification Overdue'
    OPERATIONS_ESCALATED = 'OPERATIONS_ESCALATED', 'Operations Escalation'


class VehiclePaymentVerificationEvent(BaseUUIDModel):
    """
    Immutable event log of all dealer verification actions and escalation triggers
    associated with a VehiclePaymentReport and VehicleOrder.
    """
    report = models.ForeignKey(
        VehiclePaymentReport,
        on_delete=models.CASCADE,
        related_name='verification_events',
    )
    order = models.ForeignKey(
        VehicleOrder,
        on_delete=models.CASCADE,
        related_name='verification_events',
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='vehicle_payment_verification_events',
    )
    event_type = models.CharField(
        max_length=50,
        choices=VehiclePaymentVerificationEventTypeChoices.choices,
        db_index=True,
    )
    notes = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Vehicle Payment Verification Event'
        verbose_name_plural = 'Vehicle Payment Verification Events'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['order', 'event_type']),
            models.Index(fields=['report', 'created_at']),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableRecordError("VehiclePaymentVerificationEvent records are strictly immutable and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("VehiclePaymentVerificationEvent records are strictly immutable and cannot be deleted.")

    def __str__(self):
        return f"{self.event_type} on Order {self.order.order_number} at {self.created_at}"


class PrivateVehicleDocumentStorage(FileSystemStorage):
    """
    Secure isolated storage for sensitive vehicle transaction documents.
    Does not provide public URLs. Access is strictly controlled via authenticated streaming endpoints.
    """
    def __init__(self, *args, **kwargs):
        root = getattr(settings, 'PRIVATE_STORAGE_ROOT', settings.BASE_DIR / 'private_media')
        kwargs.setdefault('location', str(Path(root) / 'vehicle_documents'))
        kwargs.setdefault('base_url', None)
        super().__init__(*args, **kwargs)

    def url(self, name):
        raise ValueError("Private vehicle document storage does not provide public URLs. Use the verified streaming download endpoint.")

    def deconstruct(self):
        return ('apps.marketplace.models.PrivateVehicleDocumentStorage', (), {})


private_vehicle_document_storage = PrivateVehicleDocumentStorage()


def vehicle_document_upload_path(instance, filename: str) -> str:
    """Unguessable storage path isolated per vehicle order and document category."""
    ext = os.path.splitext(filename)[1].lower()
    order_id = str(instance.order_id or 'unassigned')
    cat = str(instance.category).lower()
    return f"{order_id}/{cat}/{uuid.uuid4().hex}{ext}"


class VehicleDocumentCategoryChoices(models.TextChoices):
    # Dealer-provided documents
    REGISTRATION_CERTIFICATE = 'REGISTRATION_CERTIFICATE', 'Vehicle Registration Certificate (RC / V5C)'
    PROOF_OF_OWNERSHIP = 'PROOF_OF_OWNERSHIP', 'Ownership / Seller Authority Evidence'
    INSURANCE_CERTIFICATE = 'INSURANCE_CERTIFICATE', 'Insurance Certificate'
    ROADWORTHINESS_CERTIFICATE = 'ROADWORTHINESS_CERTIFICATE', 'Roadworthiness / MOT / Inspection Certificate'
    PURCHASE_INVOICE = 'PURCHASE_INVOICE', 'Purchase Invoice / Bill of Sale'
    OTHER_DEALER_DOCUMENT = 'OTHER_DEALER_DOCUMENT', 'Other Vehicle Document'

    # Buyer-provided documents
    BUYER_ID_PROOF = 'BUYER_ID_PROOF', 'Buyer Identity Verification Document'
    BUYER_ADDRESS_PROOF = 'BUYER_ADDRESS_PROOF', 'Buyer Address Verification Document'
    BUYER_FINANCE_AUTHORISATION = 'BUYER_FINANCE_AUTHORISATION', 'Finance / Commercial Authorisation Evidence'
    OTHER_BUYER_DOCUMENT = 'OTHER_BUYER_DOCUMENT', 'Other Transaction Document'


class VehicleDocumentOwnerRoleChoices(models.TextChoices):
    DEALER = 'DEALER', 'Dealer / Seller'
    BUYER = 'BUYER', 'Buyer'


class VehicleDocumentStatusChoices(models.TextChoices):
    REQUIRED = 'REQUIRED', 'Required'
    PENDING_REVIEW = 'PENDING_REVIEW', 'Pending Review'
    VERIFIED = 'VERIFIED', 'Verified'
    REJECTED = 'REJECTED', 'Rejected'
    EXPIRED = 'EXPIRED', 'Expired'
    SUPERSEDED = 'SUPERSEDED', 'Superseded'


class VehicleDocumentReviewEventTypeChoices(models.TextChoices):
    SUBMITTED = 'SUBMITTED', 'Document Submitted'
    REPLACED = 'REPLACED', 'Replacement Version Submitted'
    VERIFIED = 'VERIFIED', 'Document Verified'
    REJECTED = 'REJECTED', 'Document Rejected'
    EXPIRED = 'EXPIRED', 'Document Expired'
    SUPERSEDED = 'SUPERSEDED', 'Document Superseded'


class VehiclePurchaseDocument(BaseUUIDModel):
    """
    Secure transaction document submitted for a VehicleOrder (buyer or dealer side).
    Tracks version history, verification status, reviewer identity, and expiry dates.
    Stored strictly in private storage with no public media URLs.
    """
    order = models.ForeignKey(
        VehicleOrder,
        on_delete=models.CASCADE,
        related_name='documents',
    )
    category = models.CharField(
        max_length=50,
        choices=VehicleDocumentCategoryChoices.choices,
        db_index=True,
    )
    document_owner_role = models.CharField(
        max_length=20,
        choices=VehicleDocumentOwnerRoleChoices.choices,
    )
    version_number = models.PositiveIntegerField(default=1)
    submitted_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name='submitted_vehicle_documents',
    )
    file = models.FileField(
        storage=private_vehicle_document_storage,
        upload_to=vehicle_document_upload_path,
        max_length=500,
    )
    original_filename = models.CharField(max_length=255)
    mime_type = models.CharField(max_length=100)
    file_size = models.PositiveIntegerField()  # bytes
    document_expiry_date = models.DateField(null=True, blank=True, db_index=True)
    status = models.CharField(
        max_length=30,
        choices=VehicleDocumentStatusChoices.choices,
        default=VehicleDocumentStatusChoices.PENDING_REVIEW,
        db_index=True,
    )
    verified_by = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='verified_vehicle_documents',
    )
    verified_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='')
    rejection_notes = models.TextField(blank=True, default='')
    is_latest = models.BooleanField(default=True, db_index=True)

    class Meta:
        verbose_name = 'Vehicle Purchase Document'
        verbose_name_plural = 'Vehicle Purchase Documents'
        ordering = ['category', '-version_number']
        constraints = [
            models.UniqueConstraint(
                fields=['order', 'category', 'version_number'],
                name='unique_order_doc_category_version',
            ),
        ]
        indexes = [
            models.Index(fields=['order', 'category', 'is_latest']),
            models.Index(fields=['order', 'status']),
            models.Index(fields=['document_expiry_date', 'status']),
        ]

    def __str__(self):
        return f"{self.category} v{self.version_number} ({self.status}) for Order {self.order.order_number}"

    @property
    def is_expired(self) -> bool:
        if self.document_expiry_date and self.document_expiry_date < timezone.now().date():
            return True
        return False


class VehicleDocumentReviewEvent(BaseUUIDModel):
    """
    Append-only audit trail of document review actions:
    SUBMITTED, REPLACED, VERIFIED, REJECTED, EXPIRED, SUPERSEDED.
    Once written, records are strictly immutable.
    """
    document = models.ForeignKey(
        VehiclePurchaseDocument,
        on_delete=models.CASCADE,
        related_name='review_events',
    )
    order = models.ForeignKey(
        VehicleOrder,
        on_delete=models.CASCADE,
        related_name='document_review_events',
    )
    actor = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='vehicle_doc_review_actions',
    )
    event_type = models.CharField(
        max_length=50,
        choices=VehicleDocumentReviewEventTypeChoices.choices,
        db_index=True,
    )
    previous_status = models.CharField(max_length=30, blank=True, default='')
    new_status = models.CharField(max_length=30)
    notes = models.TextField(blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Vehicle Document Review Event'
        verbose_name_plural = 'Vehicle Document Review Events'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['order', 'event_type']),
            models.Index(fields=['document', 'created_at']),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ImmutableRecordError("VehicleDocumentReviewEvent records are strictly immutable and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ImmutableRecordError("VehicleDocumentReviewEvent records are strictly immutable and cannot be deleted.")

    def __str__(self):
        return f"DocReview {self.event_type} on Doc {self.document_id} by {self.actor_id if self.actor else 'system'}"


# ---------------------------------------------------------------------------
# Phase 7.1: Dealer Bulk Uploads & B2B Inventory Management
# ---------------------------------------------------------------------------


class BulkUploadTypeChoices(models.TextChoices):
    VEHICLES = 'VEHICLES', 'Vehicles'
    SPARE_PARTS = 'SPARE_PARTS', 'Spare Parts'


class BulkUploadStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    PARSING = 'PARSING', 'Parsing File'
    PROCESSING = 'PROCESSING', 'Processing Rows'
    COMPLETED = 'COMPLETED', 'Completed Successfully'
    PARTIALLY_FAILED = 'PARTIALLY_FAILED', 'Completed with Errors'
    FAILED = 'FAILED', 'Failed'


class BulkUploadDuplicatePolicy(models.TextChoices):
    SKIP = 'SKIP', 'Skip Duplicates'
    FAIL_ROW = 'FAIL_ROW', 'Mark Row as Error'
    UPDATE = 'UPDATE', 'Update Existing (Stock/Price for Parts)'


class BulkUploadImageStatusChoices(models.TextChoices):
    NONE = 'NONE', 'No Archive'
    PENDING = 'PENDING', 'Pending Extraction'
    PROCESSING = 'PROCESSING', 'Processing Images'
    COMPLETED = 'COMPLETED', 'Images Processed'
    PARTIALLY_FAILED = 'PARTIALLY_FAILED', 'Completed with Errors'
    FAILED = 'FAILED', 'Failed'


class BulkUploadJob(BaseUUIDModel):
    """Tracks asynchronous dealer bulk inventory import operations."""

    seller = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='bulk_upload_jobs',
        help_text="Seller or dealership user who initiated the bulk upload.",
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='bulk_upload_jobs',
        help_text="Dealership organisation this inventory belongs to.",
    )
    upload_type = models.CharField(
        max_length=20,
        choices=BulkUploadTypeChoices.choices,
        help_text="Type of inventory uploaded (Vehicles vs Spare Parts).",
    )
    status = models.CharField(
        max_length=20,
        choices=BulkUploadStatusChoices.choices,
        default=BulkUploadStatusChoices.PENDING,
        db_index=True,
    )
    duplicate_policy = models.CharField(
        max_length=20,
        choices=BulkUploadDuplicatePolicy.choices,
        default=BulkUploadDuplicatePolicy.SKIP,
        help_text="Handling policy for duplicate records detected during import.",
    )
    filename = models.CharField(
        max_length=255,
        help_text="Original uploaded filename.",
    )
    file = models.FileField(
        upload_to='uploads/bulk_imports/%Y/%m/',
        blank=True,
        null=True,
        help_text="Uploaded CSV or spreadsheet data file.",
    )
    file_size_bytes = models.PositiveIntegerField(
        default=0,
        help_text="Uploaded file size in bytes.",
    )
    image_archive = models.FileField(
        upload_to='uploads/bulk_image_archives/%Y/%m/',
        blank=True,
        null=True,
        help_text="Optional ZIP archive containing product images.",
    )
    image_archive_size_bytes = models.PositiveIntegerField(
        default=0,
        help_text="Uploaded ZIP archive file size in bytes.",
    )
    total_rows = models.PositiveIntegerField(
        default=0,
        help_text="Total number of data rows parsed from the file.",
    )
    processed_rows = models.PositiveIntegerField(
        default=0,
        help_text="Number of data rows processed so far.",
    )
    successful_rows = models.PositiveIntegerField(
        default=0,
        help_text="Number of listings successfully created or updated.",
    )
    failed_rows = models.PositiveIntegerField(
        default=0,
        help_text="Number of data rows that failed validation or creation.",
    )
    duplicate_rows = models.PositiveIntegerField(
        default=0,
        help_text="Number of duplicate rows skipped or updated.",
    )
    total_images = models.PositiveIntegerField(
        default=0,
        help_text="Total number of image entries detected in ZIP archive.",
    )
    processed_images = models.PositiveIntegerField(
        default=0,
        help_text="Number of archive images processed.",
    )
    matched_images = models.PositiveIntegerField(
        default=0,
        help_text="Number of images successfully matched to inventory listings.",
    )
    unmatched_images = models.PositiveIntegerField(
        default=0,
        help_text="Number of archive images with no matching inventory record.",
    )
    failed_images = models.PositiveIntegerField(
        default=0,
        help_text="Number of archive images that failed extraction, validation, or storage.",
    )
    image_status = models.CharField(
        max_length=20,
        choices=BulkUploadImageStatusChoices.choices,
        default=BulkUploadImageStatusChoices.NONE,
        db_index=True,
        help_text="Processing status of the attached image archive.",
    )
    started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when batch parsing/processing began.",
    )
    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when batch processing concluded.",
    )
    error_summary = models.TextField(
        blank=True,
        default='',
        help_text="High-level failure reason or batch error synopsis.",
    )

    class Meta:
        verbose_name = 'Bulk Upload Job'
        verbose_name_plural = 'Bulk Upload Jobs'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['organisation', 'status']),
            models.Index(fields=['status', 'created_at']),
            models.Index(fields=['upload_type', 'status']),
        ]

    def __str__(self):
        return f"BulkUploadJob {self.id} ({self.upload_type}) - {self.status}"

    @property
    def progress_percentage(self) -> int:
        if self.total_rows == 0:
            return 0
        return min(100, int((self.processed_rows / self.total_rows) * 100))

    @property
    def is_finished(self) -> bool:
        return self.status in (
            BulkUploadStatusChoices.COMPLETED,
            BulkUploadStatusChoices.PARTIALLY_FAILED,
            BulkUploadStatusChoices.FAILED,
        )


class BulkUploadRowError(BaseUUIDModel):
    """Stores granular, row-level validation and processing errors for a bulk upload job."""

    job = models.ForeignKey(
        BulkUploadJob,
        on_delete=models.CASCADE,
        related_name='row_errors',
        help_text="Associated bulk upload job.",
    )
    row_number = models.PositiveIntegerField(
        help_text="1-based row number in the uploaded file.",
    )
    field_name = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Specific CSV column or model field that failed validation.",
    )
    error_code = models.CharField(
        max_length=50,
        blank=True,
        default='',
        help_text="Machine-readable error classification code.",
    )
    error_message = models.TextField(
        help_text="Human-readable description of why this row failed.",
    )
    raw_data = models.JSONField(
        default=dict,
        blank=True,
        help_text="Original row content captured for review and selective retry.",
    )
    is_resolved = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Indicates whether this row failure has been resolved via re-import or manual correction.",
    )

    class Meta:
        verbose_name = 'Bulk Upload Row Error'
        verbose_name_plural = 'Bulk Upload Row Errors'
        ordering = ['row_number']
        indexes = [
            models.Index(fields=['job', 'row_number']),
            models.Index(fields=['job', 'is_resolved']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['job', 'row_number'],
                name='unique_bulk_upload_job_row_error',
            ),
        ]

    def __str__(self):
        return f"RowError Job {self.job_id} Row {self.row_number}: {self.field_name or 'General'} - {self.error_code}"


class BulkUploadImageError(BaseUUIDModel):
    """Stores granular image-specific extraction and validation errors from ZIP archive processing."""

    job = models.ForeignKey(
        BulkUploadJob,
        on_delete=models.CASCADE,
        related_name='image_errors',
        help_text="Associated bulk upload job.",
    )
    filename = models.CharField(
        max_length=255,
        help_text="Filename or path of the image entry inside the ZIP archive.",
    )
    matched_identifier = models.CharField(
        max_length=100,
        blank=True,
        default='',
        help_text="Detected inventory identifier (VIN, registration, MPN, SKU) if parsed.",
    )
    error_code = models.CharField(
        max_length=50,
        help_text="Machine-readable image error classification code.",
    )
    error_message = models.TextField(
        help_text="Detailed description of why this image failed.",
    )
    file_size_bytes = models.PositiveIntegerField(
        default=0,
        help_text="Uncompressed size of the image entry in bytes.",
    )

    class Meta:
        verbose_name = 'Bulk Upload Image Error'
        verbose_name_plural = 'Bulk Upload Image Errors'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['job', 'error_code']),
            models.Index(fields=['job', 'created_at']),
        ]

    def __str__(self):
        return f"ImageError Job {self.job_id} [{self.error_code}]: {self.filename}"


# =============================================================================
# PHASE 7.2: SPONSORED LISTINGS & ADVERTISING CAMPAIGNS
# =============================================================================

class CampaignTypeChoices(models.TextChoices):
    VEHICLES = 'VEHICLES', 'Vehicles'
    SPARE_PARTS = 'SPARE_PARTS', 'Spare Parts'


class CampaignStatusChoices(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    PENDING_APPROVAL = 'PENDING_APPROVAL', 'Pending Staff Approval'
    APPROVED = 'APPROVED', 'Approved (Awaiting Payment/Start)'
    PAYMENT_PENDING = 'PAYMENT_PENDING', 'Payment Pending'
    SCHEDULED = 'SCHEDULED', 'Scheduled (Paid, Awaiting Start Date)'
    ACTIVE = 'ACTIVE', 'Active / Running'
    PAUSED = 'PAUSED', 'Paused by Seller'
    COMPLETED = 'COMPLETED', 'Completed'
    REJECTED = 'REJECTED', 'Rejected by Staff'
    CANCELLED = 'CANCELLED', 'Cancelled by Seller'


class CampaignPaymentStatusChoices(models.TextChoices):
    UNPAID = 'UNPAID', 'Unpaid'
    PENDING = 'PENDING', 'Payment Pending'
    PAID = 'PAID', 'Paid in Full'
    FAILED = 'FAILED', 'Payment Failed'
    REFUND_PENDING = 'REFUND_PENDING', 'Refund Pending'
    PARTIALLY_REFUNDED = 'PARTIALLY_REFUNDED', 'Partially Refunded'
    REFUNDED = 'REFUNDED', 'Fully Refunded'


class AdvertisingCampaign(BaseUUIDModel):
    """Represents a sponsored advertising campaign created by a seller or dealership."""

    title = models.CharField(max_length=200, help_text="Campaign title for seller reference.")
    description = models.TextField(blank=True, default='', help_text="Internal notes or campaign objective.")
    seller = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='advertising_campaigns',
        help_text="Seller who created the campaign.",
    )
    organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='advertising_campaigns',
        help_text="Dealership organisation this campaign belongs to.",
    )
    campaign_type = models.CharField(
        max_length=20,
        choices=CampaignTypeChoices.choices,
        default=CampaignTypeChoices.VEHICLES,
        help_text="Inventory category promoted in this campaign.",
    )
    status = models.CharField(
        max_length=25,
        choices=CampaignStatusChoices.choices,
        default=CampaignStatusChoices.DRAFT,
        db_index=True,
        help_text="Lifecycle state of the campaign.",
    )
    start_date = models.DateField(db_index=True, help_text="First active date of promotion.")
    end_date = models.DateField(db_index=True, help_text="Final active date of promotion.")
    currency = models.CharField(max_length=10, default='GBP', help_text="Operating currency (e.g. GBP, INR, USD).")
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    total_budget_minor = models.PositiveIntegerField(
        help_text="Total campaign package budget in integer minor units (e.g. pence or paise).",
    )
    spent_amount_minor = models.PositiveIntegerField(
        default=0,
        help_text="Calculated spend in minor units based on elapsed active days.",
    )
    daily_rate_minor = models.PositiveIntegerField(
        default=0,
        help_text="Calculated daily rate in minor units.",
    )
    package_code = models.CharField(
        max_length=50,
        blank=True,
        default='',
        help_text="Commercial rate package code (e.g. AD_PKG_7D, AD_PKG_14D, AD_PKG_30D).",
    )
    payment_status = models.CharField(
        max_length=25,
        choices=CampaignPaymentStatusChoices.choices,
        default=CampaignPaymentStatusChoices.UNPAID,
        db_index=True,
        help_text="Financial payment state.",
    )
    payment_reference = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="External payment reference from Stripe or Razorpay.",
    )
    rejection_reason = models.TextField(
        blank=True,
        default='',
        help_text="Staff-provided rejection reason if rejected.",
    )
    review_notes = models.TextField(
        blank=True,
        default='',
        help_text="Internal notes recorded during staff review.",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_advertising_campaigns',
        help_text="Staff user who reviewed and approved the campaign.",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    paused_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    impressions_count = models.PositiveIntegerField(default=0, help_text="Aggregate impressions delivered.")
    clicks_count = models.PositiveIntegerField(default=0, help_text="Aggregate clicks delivered.")

    class Meta:
        verbose_name = 'Advertising Campaign'
        verbose_name_plural = 'Advertising Campaigns'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'start_date', 'end_date']),
            models.Index(fields=['seller', 'status']),
            models.Index(fields=['organisation', 'status']),
            models.Index(fields=['campaign_type', 'status']),
            models.Index(fields=['payment_status']),
        ]
        constraints = [
            models.CheckConstraint(
                check=models.Q(end_date__gte=models.F('start_date')),
                name='campaign_valid_date_range',
            ),
            models.CheckConstraint(
                check=models.Q(total_budget_minor__gt=0),
                name='campaign_positive_budget',
            ),
        ]

    def __str__(self):
        from platform_core.regional.money import from_minor_units, is_valid_iso_currency_code

        if is_valid_iso_currency_code(self.currency):
            major = from_minor_units(int(self.total_budget_minor or 0), self.currency)
            return f"Campaign {self.title} ({self.get_status_display()}) - {self.currency} {major}"
        return f"Campaign {self.title} ({self.get_status_display()}) - {self.currency} {self.total_budget_minor}"

    @property
    def duration_days(self) -> int:
        if self.start_date and self.end_date:
            return (self.end_date - self.start_date).days + 1
        return 0

    @property
    def remaining_budget_minor(self) -> int:
        return max(0, self.total_budget_minor - self.spent_amount_minor)

    @property
    def ctr(self) -> float:
        if self.impressions_count > 0:
            return round((self.clicks_count / self.impressions_count) * 100.0, 2)
        return 0.0

    @property
    def click_through_rate(self) -> float:
        return self.ctr

    @property
    def total_impressions(self) -> int:
        return self.impressions_count

    @property
    def total_clicks(self) -> int:
        return self.clicks_count

    @property
    def is_currently_promoted(self) -> bool:
        """Indicates whether this campaign is actively serving sponsored inventory."""
        from django.utils import timezone
        today = timezone.localdate()
        return (
            self.status == CampaignStatusChoices.ACTIVE
            and self.payment_status == CampaignPaymentStatusChoices.PAID
            and self.start_date <= today <= self.end_date
        )

    @property
    def is_eligible_for_serving(self) -> bool:
        return self.is_currently_promoted


class SponsoredListing(BaseUUIDModel):
    """Associates an approved VehicleListing or SparePartListing with an AdvertisingCampaign."""

    campaign = models.ForeignKey(
        AdvertisingCampaign,
        on_delete=models.CASCADE,
        related_name='sponsored_listings',
        help_text="Associated advertising campaign.",
    )
    vehicle_listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='sponsored_entries',
        help_text="Target vehicle listing if campaign promotes vehicles.",
    )
    part_listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='sponsored_entries',
        help_text="Target spare part listing if campaign promotes parts.",
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Controls active placement in sponsored search feeds.",
    )
    impressions_count = models.PositiveIntegerField(default=0)
    clicks_count = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Sponsored Listing'
        verbose_name_plural = 'Sponsored Listings'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['campaign', 'is_active']),
            models.Index(fields=['vehicle_listing', 'is_active']),
            models.Index(fields=['part_listing', 'is_active']),
        ]
        constraints = [
            models.CheckConstraint(
                check=(
                    (models.Q(vehicle_listing__isnull=False) & models.Q(part_listing__isnull=True))
                    | (models.Q(vehicle_listing__isnull=True) & models.Q(part_listing__isnull=False))
                ),
                name='sponsored_listing_single_target',
            ),
            models.UniqueConstraint(
                fields=['campaign', 'vehicle_listing'],
                name='unique_sponsored_vehicle_per_campaign',
            ),
            models.UniqueConstraint(
                fields=['campaign', 'part_listing'],
                name='unique_sponsored_part_per_campaign',
            ),
        ]

    def __str__(self):
        target = self.vehicle_listing.title if self.vehicle_listing else (self.part_listing.name if self.part_listing else 'Empty')
        return f"Sponsored [{target}] in Campaign '{self.campaign.title}'"

    @property
    def target_listing(self):
        return self.vehicle_listing or self.part_listing

    @property
    def target_type(self) -> str:
        if self.vehicle_listing_id:
            return CampaignTypeChoices.VEHICLES
        return CampaignTypeChoices.SPARE_PARTS

    @property
    def is_eligible_for_serving(self) -> bool:
        """Ensures listing is active, approved, and campaign is actively promoted."""
        if not self.is_active or not self.campaign.is_currently_promoted:
            return False
        if self.vehicle_listing:
            return (
                self.vehicle_listing.status == ListingStatusChoices.APPROVED
                and self.vehicle_listing.is_active
            )
        if self.part_listing:
            return (
                self.part_listing.status == ListingStatusChoices.APPROVED
                and self.part_listing.is_active
            )
        return False

    @property
    def impression_count(self) -> int:
        return self.impressions_count

    @property
    def click_count(self) -> int:
        return self.clicks_count

    @property
    def click_through_rate(self) -> float:
        if self.impressions_count > 0:
            return round((self.clicks_count / self.impressions_count) * 100.0, 2)
        return 0.0

    @property
    def ctr(self) -> float:
        return self.click_through_rate


class CampaignPayment(BaseUUIDModel):
    """Tracks gateway payment transactions, webhooks, and refunds for an advertising campaign."""

    campaign = models.ForeignKey(
        AdvertisingCampaign,
        on_delete=models.CASCADE,
        related_name='payments',
        help_text="Advertising campaign being funded.",
    )
    transaction = models.ForeignKey(
        PaymentTransaction,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='campaign_payments',
        help_text="Underlying platform payment transaction record.",
    )
    provider = models.CharField(max_length=30, help_text="Payment provider (e.g. STRIPE, RAZORPAY).")
    gateway_reference = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text="Gateway session, charge, or order ID (e.g. cs_xxx, order_xxx).",
    )
    gateway_payment_id = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text="Captured payment ID (e.g. pi_xxx, pay_xxx).",
    )
    amount_minor = models.PositiveIntegerField(help_text="Payment amount in integer minor units.")
    tax_amount_minor = models.PositiveIntegerField(default=0, help_text="Applicable tax amount in minor units.")
    net_amount_minor = models.PositiveIntegerField(default=0, help_text="Net amount before tax in minor units.")
    currency = models.CharField(max_length=10)
    currency_minor_exponent = models.PositiveSmallIntegerField(default=2)
    payment_status = models.CharField(
        max_length=25,
        choices=CampaignPaymentStatusChoices.choices,
        default=CampaignPaymentStatusChoices.PENDING,
        db_index=True,
    )
    idempotency_key = models.CharField(max_length=100, blank=True, default='', db_index=True)
    paid_at = models.DateTimeField(null=True, blank=True)
    refunded_at = models.DateTimeField(null=True, blank=True)
    refund_amount_minor = models.PositiveIntegerField(default=0)
    refund_reason = models.TextField(blank=True, default='')
    raw_response = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = 'Campaign Payment'
        verbose_name_plural = 'Campaign Payments'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['campaign', 'payment_status']),
            models.Index(fields=['gateway_reference']),
            models.Index(fields=['gateway_payment_id']),
            models.Index(fields=['idempotency_key']),
        ]

    def __str__(self):
        from platform_core.regional.money import from_minor_units, is_valid_iso_currency_code

        if is_valid_iso_currency_code(self.currency):
            major = from_minor_units(int(self.amount_minor or 0), self.currency)
            return f"CampaignPayment {self.campaign.title}: {self.currency} {major} ({self.payment_status})"
        return f"CampaignPayment {self.campaign.title}: {self.currency} {self.amount_minor} ({self.payment_status})"


class CampaignRefundStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    SUCCEEDED = 'SUCCEEDED', 'Succeeded'
    FAILED = 'FAILED', 'Failed'


class CampaignRefundOperation(BaseUUIDModel):
    """Tracks distinct refund operations against a campaign payment with unique operation idempotency."""

    payment = models.ForeignKey(
        CampaignPayment,
        on_delete=models.CASCADE,
        related_name='refund_operations',
        help_text="Target campaign payment record.",
    )
    campaign = models.ForeignKey(
        AdvertisingCampaign,
        on_delete=models.CASCADE,
        related_name='refund_operations',
        help_text="Advertising campaign associated with this refund.",
    )
    operation_id = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Unique client or system-generated idempotency identifier for this refund operation.",
    )
    amount_minor = models.PositiveIntegerField(help_text="Refund amount in integer minor units.")
    status = models.CharField(
        max_length=25,
        choices=CampaignRefundStatusChoices.choices,
        default=CampaignRefundStatusChoices.PENDING,
        db_index=True,
    )
    gateway_refund_id = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text="Gateway refund identifier (e.g. re_xxx, rfr_xxx).",
    )
    reason = models.TextField(blank=True, default='', help_text="Reason for the refund operation.")
    raw_response = models.JSONField(default=dict, blank=True, help_text="Gateway response payload or error.")

    class Meta:
        verbose_name = 'Campaign Refund Operation'
        verbose_name_plural = 'Campaign Refund Operations'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['payment', 'status']),
            models.Index(fields=['campaign', 'status']),
            models.Index(fields=['operation_id']),
            models.Index(fields=['gateway_refund_id']),
        ]

    def __str__(self):
        return f"CampaignRefundOperation {self.operation_id} ({self.amount_minor} minor) - {self.status}"


class CampaignImpression(BaseUUIDModel):
    """Immutable record of an impression event delivered for a sponsored listing."""

    campaign = models.ForeignKey(
        AdvertisingCampaign,
        on_delete=models.CASCADE,
        related_name='impressions',
    )
    sponsored_listing = models.ForeignKey(
        SponsoredListing,
        on_delete=models.CASCADE,
        related_name='impressions',
    )
    session_hash = models.CharField(
        max_length=64,
        db_index=True,
        help_text="Anonymized SHA-256 session/user hash for de-duplication.",
    )
    date = models.DateField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = 'Campaign Impression'
        verbose_name_plural = 'Campaign Impressions'
        indexes = [
            models.Index(fields=['campaign', 'date']),
            models.Index(fields=['sponsored_listing', 'date']),
            models.Index(fields=['session_hash', 'sponsored_listing', 'date']),
        ]

    def __str__(self):
        return f"Impression {self.campaign_id} - {self.date}"


class CampaignClick(BaseUUIDModel):
    """Immutable record of a click event delivered on a sponsored listing."""

    campaign = models.ForeignKey(
        AdvertisingCampaign,
        on_delete=models.CASCADE,
        related_name='clicks',
    )
    sponsored_listing = models.ForeignKey(
        SponsoredListing,
        on_delete=models.CASCADE,
        related_name='clicks',
    )
    session_hash = models.CharField(
        max_length=64,
        db_index=True,
        help_text="Anonymized SHA-256 session/user hash for de-duplication.",
    )
    date = models.DateField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = 'Campaign Click'
        verbose_name_plural = 'Campaign Clicks'
        indexes = [
            models.Index(fields=['campaign', 'date']),
            models.Index(fields=['sponsored_listing', 'date']),
            models.Index(fields=['session_hash', 'sponsored_listing', 'date']),
        ]

    def __str__(self):
        return f"Click {self.campaign_id} - {self.date}"


class CampaignDailyMetric(BaseUUIDModel):
    """Daily aggregated performance and spend metrics for an advertising campaign."""

    campaign = models.ForeignKey(
        AdvertisingCampaign,
        on_delete=models.CASCADE,
        related_name='daily_metrics',
    )
    date = models.DateField(db_index=True)
    impressions = models.PositiveIntegerField(default=0)
    clicks = models.PositiveIntegerField(default=0)
    spend_minor = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = 'Campaign Daily Metric'
        verbose_name_plural = 'Campaign Daily Metrics'
        ordering = ['-date']
        indexes = [
            models.Index(fields=['campaign', '-date']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['campaign', 'date'],
                name='unique_campaign_daily_metric',
            ),
        ]

    def __str__(self):
        return f"DailyMetric {self.campaign.title} on {self.date}: {self.impressions} impr, {self.clicks} clicks"

    @property
    def impressions_count(self) -> int:
        return self.impressions

    @property
    def clicks_count(self) -> int:
        return self.clicks

    @property
    def spend_amount_minor(self) -> int:
        return self.spend_minor

    @property
    def click_through_rate(self) -> float:
        if self.impressions > 0:
            return round((self.clicks / self.impressions) * 100.0, 2)
        return 0.0

    @property
    def ctr(self) -> float:
        return self.click_through_rate


# =============================================================================
# PHASE 7.3: DEALER B2B PRICING AND VOLUME DISCOUNT SYSTEM
# =============================================================================


class DealerTierChoices(models.TextChoices):
    STANDARD = 'STANDARD', 'Standard Dealer'
    SILVER = 'SILVER', 'Silver Dealer'
    GOLD = 'GOLD', 'Gold Dealer'
    PLATINUM = 'PLATINUM', 'Platinum Dealer'
    CUSTOM = 'CUSTOM', 'Custom Dealer Tier'


class DealerOrganisationStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending Verification'
    ACTIVE = 'ACTIVE', 'Active Verified Dealer'
    SUSPENDED = 'SUSPENDED', 'Suspended'
    REJECTED = 'REJECTED', 'Rejected'


class DealerPricingRuleTypeChoices(models.TextChoices):
    PERCENTAGE_DISCOUNT = 'PERCENTAGE_DISCOUNT', 'Percentage Discount'
    FIXED_PRICE = 'FIXED_PRICE', 'Fixed Dealer Price'


class DealerTier(BaseUUIDModel):
    """Configurable dealer pricing tiers with default discount and precedence ranking."""

    code = models.CharField(
        max_length=50,
        unique=True,
        db_index=True,
        help_text="Unique tier code (e.g. STANDARD, SILVER, GOLD, PLATINUM).",
    )
    name = models.CharField(
        max_length=100,
        help_text="Human-readable tier label.",
    )
    description = models.TextField(
        blank=True,
        default='',
        help_text="Tier eligibility criteria or commercial description.",
    )
    default_discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Default baseline discount percentage (0-100) applied if no specific rule matches.",
    )
    priority = models.PositiveIntegerField(
        default=0,
        help_text="Tier ranking priority (higher number denotes higher tier privileges).",
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Controls whether this tier is actively evaluated.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_dealer_tiers',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_dealer_tiers',
    )

    class Meta:
        verbose_name = 'Dealer Tier'
        verbose_name_plural = 'Dealer Tiers'
        ordering = ['-priority', 'code']

    def __str__(self):
        return f"{self.name} ({self.code}) - {self.default_discount_percentage}% baseline"


class DealerOrganisationProfile(BaseUUIDModel):
    """Connects an Organisation to its verified B2B dealer standing, assigned tier, and custom limits."""

    organisation = models.OneToOneField(
        'organisations.Organisation',
        on_delete=models.CASCADE,
        related_name='dealer_profile',
        help_text="Target dealership organisation.",
    )
    tier = models.ForeignKey(
        DealerTier,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dealer_organisations',
        help_text="Assigned dealer pricing tier.",
    )
    is_verified_dealer = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Indicates whether dealer verification has been completed by staff.",
    )
    status = models.CharField(
        max_length=20,
        choices=DealerOrganisationStatusChoices.choices,
        default=DealerOrganisationStatusChoices.ACTIVE,
        db_index=True,
        help_text="Lifecycle state of the dealer B2B trading relationship.",
    )
    custom_discount_cap = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Optional safety cap on maximum aggregate discount percentage allowed for this dealer.",
    )
    notes = models.TextField(
        blank=True,
        default='',
        help_text="Internal staff notes, trade references, or credit agreement summaries.",
    )
    verified_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Timestamp when dealer status was formally verified.",
    )
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='verified_dealer_profiles',
        help_text="Staff user who reviewed and verified this dealer organisation.",
    )

    class Meta:
        verbose_name = 'Dealer Organisation Profile'
        verbose_name_plural = 'Dealer Organisation Profiles'
        ordering = ['-created_at']

    def __str__(self):
        tier_name = self.tier.name if self.tier else 'Unassigned'
        return f"DealerProfile {self.organisation.name} [{tier_name}] - {self.status}"

    @property
    def is_eligible(self) -> bool:
        """True when the organisation is active, verified, not suspended or rejected, with an active tier."""
        return (
            self.is_verified_dealer
            and self.status == DealerOrganisationStatusChoices.ACTIVE
            and self.organisation.is_active
            and bool(self.tier and self.tier.is_active)
        )

    @property
    def rejection_reason(self) -> str:
        """Returns the mandatory rejection reason if the application was rejected."""
        data = self.get_application_data()
        if data.get('rejection_reason'):
            return data['rejection_reason']
        if self.notes and '[REJECTED:' in self.notes:
            return self.notes.split('[REJECTED:', 1)[1].split(']', 1)[0].strip()
        return ''

    def get_application_data(self) -> dict:
        """Parses and returns structured business and review metadata from notes."""
        if not self.notes:
            return {}
        try:
            import json
            parsed = json.loads(self.notes)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
        return {'notes': self.notes}


class DealerPricingRule(BaseUUIDModel):
    """
    Configurable B2B dealer pricing rule supporting:
    - Organisation-specific pricing overrides
    - Category and product-specific rules
    - Tier-level rules
    - Quantity breaks (volume discounts with min/max quantities)
    - Effective date ranges and priorities
    """

    name = models.CharField(
        max_length=200,
        help_text="Descriptive rule label (e.g. 'Bosch Brake Pads Gold Tier 15% off' or 'Wholesale Spark Plugs 20+ units').",
    )
    rule_type = models.CharField(
        max_length=30,
        choices=DealerPricingRuleTypeChoices.choices,
        default=DealerPricingRuleTypeChoices.PERCENTAGE_DISCOUNT,
        help_text="Whether this rule applies a percentage discount off retail or a fixed dealer price.",
    )
    organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='dealer_pricing_rules',
        help_text="Specific dealer organisation (null for tier-wide or global rule).",
    )
    dealer_tier = models.ForeignKey(
        DealerTier,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='pricing_rules',
        help_text="Target dealer tier (null for org-specific or global rule).",
    )
    part_listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='dealer_pricing_rules',
        help_text="Specific spare part listing (null for category-wide or general rule).",
    )
    vehicle_listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='dealer_pricing_rules',
        help_text="Specific vehicle listing (null for general rule).",
    )
    category = models.ForeignKey(
        'catalogue.PartCategory',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='dealer_pricing_rules',
        help_text="Target part category (null for product-specific or general rule).",
    )
    min_quantity = models.PositiveIntegerField(
        default=1,
        help_text="Minimum purchase quantity required for this rule to apply.",
    )
    max_quantity = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Maximum purchase quantity upper bound (null for unlimited).",
    )
    discount_percentage = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Discount percentage off retail (0.00 to 100.00).",
    )
    fixed_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Fixed dealer unit price overriding retail.",
    )
    currency = models.CharField(
        max_length=10,
        blank=True,
        default='',
        help_text="Applicable currency (e.g. GBP, INR). Blank applies to all currencies.",
    )
    priority = models.IntegerField(
        default=0,
        help_text="Evaluation priority override (higher numbers evaluated first).",
    )
    start_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Effective start datetime (null for immediate).",
    )
    end_date = models.DateTimeField(
        null=True,
        blank=True,
        help_text="Effective end datetime (null for perpetual).",
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Controls whether this rule is active.",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_dealer_rules',
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='updated_dealer_rules',
    )

    class Meta:
        verbose_name = 'Dealer Pricing Rule'
        verbose_name_plural = 'Dealer Pricing Rules'
        ordering = ['-priority', '-created_at']
        indexes = [
            models.Index(fields=['is_active', 'min_quantity']),
            models.Index(fields=['organisation', 'is_active']),
            models.Index(fields=['dealer_tier', 'is_active']),
            models.Index(fields=['part_listing', 'is_active']),
            models.Index(fields=['category', 'is_active']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(discount_percentage__gte=0) & models.Q(discount_percentage__lte=100),
                name='dealer_rule_discount_percentage_range',
            ),
            models.CheckConstraint(
                condition=models.Q(fixed_price__isnull=True) | models.Q(fixed_price__gt=0),
                name='dealer_rule_fixed_price_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(min_quantity__gte=1),
                name='dealer_rule_min_quantity_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(max_quantity__isnull=True) | models.Q(max_quantity__gte=models.F('min_quantity')),
                name='dealer_rule_max_gte_min_quantity',
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(start_date__isnull=True)
                    | models.Q(end_date__isnull=True)
                    | models.Q(end_date__gte=models.F('start_date'))
                ),
                name='dealer_rule_valid_date_range',
            ),
        ]

    def __str__(self):
        target = (
            self.part_listing.name if self.part_listing
            else (self.vehicle_listing.title if self.vehicle_listing
                  else (self.category.name if self.category else 'General'))
        )
        benefit = f"{self.discount_percentage}% off" if self.rule_type == DealerPricingRuleTypeChoices.PERCENTAGE_DISCOUNT else f"Fixed {self.currency} {self.fixed_price}"
        qty = f"Qty {self.min_quantity}+" if not self.max_quantity else f"Qty {self.min_quantity}-{self.max_quantity}"
        return f"Rule '{self.name}' [{target} | {qty}]: {benefit}"

    def is_currently_effective(self) -> bool:
        if not self.is_active:
            return False
        now = timezone.now()
        if self.start_date and self.start_date > now:
            return False
        if self.end_date and self.end_date < now:
            return False
        return True


# =============================================================================
# Phase 7: B2B Purchase Order (PO) Management
# =============================================================================

class PurchaseOrderStatusChoices(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    SUBMITTED = 'SUBMITTED', 'Submitted'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'
    FULFILLED = 'FULFILLED', 'Fulfilled'
    CANCELLED = 'CANCELLED', 'Cancelled'


class PurchaseOrderItemTypeChoices(models.TextChoices):
    PART = 'PART', 'Spare Part'
    VEHICLE = 'VEHICLE', 'Vehicle'


class PurchaseOrder(BaseUUIDModel):
    """
    B2B Purchase Order created by verified dealer organisations to acquire
    vehicles and spare parts under negotiated dealer pricing and volume discounts.
    """

    po_number = models.CharField(
        max_length=50,
        unique=True,
        db_index=True,
        help_text="Unique authoritative PO identifier (e.g. DX-PO-YYYYMMDD-XXXX).",
    )
    organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.CASCADE,
        related_name='purchase_orders',
        db_index=True,
        help_text="Dealer organisation on whose behalf the PO is placed.",
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        related_name='created_purchase_orders',
        help_text="Dealer user who drafted/created the PO.",
    )
    status = models.CharField(
        max_length=20,
        choices=PurchaseOrderStatusChoices.choices,
        default=PurchaseOrderStatusChoices.DRAFT,
        db_index=True,
    )
    currency = models.CharField(
        max_length=10,
        default='GBP',
        help_text="Authoritative currency code (e.g. GBP, INR).",
    )

    # Financial breakdown
    subtotal_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Total pre-tax taxable amount across all line items.",
    )
    tax_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Total applicable statutory indirect tax.",
    )
    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Final grand total payable (subtotal + tax).",
    )
    total_discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Aggregate B2B dealer and volume discount savings.",
    )

    notes = models.TextField(blank=True, default='', help_text="Dealer purchase order notes or delivery instructions.")

    # Lifecycle & Approval timestamps
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_purchase_orders',
        help_text="Authorised organisation manager or staff who approved the PO.",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_notes = models.TextField(blank=True, default='')

    rejected_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='rejected_purchase_orders',
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='', help_text="Mandatory explanation if the PO is rejected.")

    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True, default='')

    fulfilled_at = models.DateTimeField(null=True, blank=True)
    order = models.OneToOneField(
        'marketplace.Order',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='purchase_order',
        help_text="Marketplace order generated when the PO is converted to order.",
    )
    approval_request = models.ForeignKey(
        'identity.ApprovalRequest',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='purchase_orders',
        help_text="Linked Maker-Checker approval request where dual-authorisation applies.",
    )

    class Meta:
        verbose_name = 'B2B Purchase Order'
        verbose_name_plural = 'B2B Purchase Orders'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['organisation', 'status']),
            models.Index(fields=['organisation', '-created_at']),
            models.Index(fields=['po_number']),
            models.Index(fields=['status']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(subtotal_amount__gte=0),
                name='po_subtotal_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(tax_amount__gte=0),
                name='po_tax_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(total_amount__gte=0),
                name='po_total_non_negative',
            ),
        ]

    def __str__(self):
        return f"{self.po_number} - {self.organisation.name} ({self.status}) - {self.currency} {self.total_amount}"


class PurchaseOrderItem(BaseUUIDModel):
    """
    Individual vehicle or spare-part line item within a B2B Purchase Order.
    Stores immutable pricing, discount, and tax snapshots.
    """

    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.CASCADE,
        related_name='items',
        help_text="Parent Purchase Order.",
    )
    item_type = models.CharField(
        max_length=20,
        choices=PurchaseOrderItemTypeChoices.choices,
        default=PurchaseOrderItemTypeChoices.PART,
    )
    part_listing = models.ForeignKey(
        SparePartListing,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='po_items',
    )
    vehicle_listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='po_items',
    )
    title = models.CharField(max_length=255)
    sku_or_mpn = models.CharField(max_length=100, blank=True, default='')

    quantity = models.PositiveIntegerField(default=1)

    retail_unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Retail list unit price before dealer discount.",
    )
    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Effective dealer unit price after discount.",
    )
    discount_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Per-unit discount savings.",
    )
    subtotal_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Taxable amount (unit_price * quantity).",
    )
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Applicable indirect tax rate percentage.",
    )
    tax_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Calculated line item tax.",
    )
    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Line item grand total (subtotal + tax).",
    )

    pricing_tier = models.CharField(max_length=50, blank=True, default='')
    pricing_rule_snapshot = models.JSONField(
        default=dict,
        blank=True,
        help_text="Immutable snapshot of the applied B2B pricing rule.",
    )

    class Meta:
        verbose_name = 'Purchase Order Item'
        verbose_name_plural = 'Purchase Order Items'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['purchase_order', 'item_type']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(quantity__gte=1),
                name='po_item_quantity_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(unit_price__gte=0),
                name='po_item_unit_price_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(subtotal_amount__gte=0),
                name='po_item_subtotal_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(total_amount__gte=0),
                name='po_item_total_non_negative',
            ),
        ]

    def __str__(self):
        return f"{self.title} x {self.quantity} ({self.purchase_order.po_number})"


class CreditAccountStatusChoices(models.TextChoices):
    PENDING_APPROVAL = 'PENDING_APPROVAL', 'Pending Approval'
    ACTIVE = 'ACTIVE', 'Active'
    SUSPENDED = 'SUSPENDED', 'Suspended'
    CLOSED = 'CLOSED', 'Closed'


class PaymentTermsChoices(models.TextChoices):
    PREPAID = 'PREPAID', 'Prepaid'
    NET_15 = 'NET_15', 'Net 15 Days'
    NET_30 = 'NET_30', 'Net 30 Days'
    NET_60 = 'NET_60', 'Net 60 Days'


class CreditLedgerEntryTypeChoices(models.TextChoices):
    LIMIT_APPROVED = 'LIMIT_APPROVED', 'Credit Limit Approved'
    LIMIT_ADJUSTED = 'LIMIT_ADJUSTED', 'Credit Limit Adjusted'
    CREDIT_RESERVED = 'CREDIT_RESERVED', 'Credit Reserved for Order'
    CREDIT_CONSUMED = 'CREDIT_CONSUMED', 'Credit Consumed by Order'
    CREDIT_RELEASED = 'CREDIT_RELEASED', 'Credit Released'
    PAYMENT_RECEIVED = 'PAYMENT_RECEIVED', 'Payment Received'
    REFUND_ADJUSTMENT = 'REFUND_ADJUSTMENT', 'Refund or Credit Adjustment'


class InvoiceStatusChoices(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    ISSUED = 'ISSUED', 'Issued'
    PARTIALLY_PAID = 'PARTIALLY_PAID', 'Partially Paid'
    PAID = 'PAID', 'Paid'
    OVERDUE = 'OVERDUE', 'Overdue'
    CANCELLED = 'CANCELLED', 'Cancelled'


class DealerCreditAccount(BaseUUIDModel):
    dealer_organisation = models.OneToOneField(
        'DealerOrganisationProfile',
        on_delete=models.CASCADE,
        related_name='credit_account',
    )
    account_number = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Unique credit account number (e.g. DX-CR-YYYYMMDD-XXXX)",
    )
    credit_limit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Approved maximum trade credit limit.",
    )
    available_credit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Currently available trade credit.",
    )
    reserved_credit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Credit reserved for pending/in-flight checkout orders.",
    )
    outstanding_balance = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Total outstanding unpaid invoice balance.",
    )
    currency = models.CharField(max_length=10, default='GBP')
    status = models.CharField(
        max_length=30,
        choices=CreditAccountStatusChoices.choices,
        default=CreditAccountStatusChoices.PENDING_APPROVAL,
        db_index=True,
    )
    payment_terms = models.CharField(
        max_length=20,
        choices=PaymentTermsChoices.choices,
        default=PaymentTermsChoices.PREPAID,
    )

    # Requested limit (if pending review or requested increase)
    requested_credit_limit = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    requested_payment_terms = models.CharField(
        max_length=20,
        choices=PaymentTermsChoices.choices,
        default=PaymentTermsChoices.PREPAID,
        blank=True,
    )
    request_reason = models.TextField(blank=True, default='')

    # Review / Approval fields
    approval_request = models.ForeignKey(
        'identity.ApprovalRequest',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='credit_accounts',
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_credit_accounts',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_notes = models.TextField(blank=True, default='')
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='rejected_credit_accounts',
    )
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='')

    class Meta:
        verbose_name = 'Dealer Credit Account'
        verbose_name_plural = 'Dealer Credit Accounts'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['dealer_organisation', 'status']),
            models.Index(fields=['account_number']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(credit_limit__gte=0),
                name='credit_limit_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(available_credit__gte=0),
                name='available_credit_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(reserved_credit__gte=0),
                name='reserved_credit_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(outstanding_balance__gte=0),
                name='outstanding_balance_non_negative',
            ),
        ]

    def __str__(self):
        return f"{self.account_number} ({self.dealer_organisation.organisation.name}) - {self.status}"


class CreditLedgerEntry(BaseUUIDModel):
    credit_account = models.ForeignKey(
        DealerCreditAccount,
        on_delete=models.CASCADE,
        related_name='ledger_entries',
    )
    entry_type = models.CharField(
        max_length=30,
        choices=CreditLedgerEntryTypeChoices.choices,
        db_index=True,
    )
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Transaction magnitude.",
    )
    balance_after = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        help_text="Available credit balance after this entry.",
    )
    outstanding_after = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        help_text="Total outstanding unpaid balance after this entry.",
    )
    currency = models.CharField(max_length=10, default='GBP')
    order = models.ForeignKey(
        'Order',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='credit_ledger_entries',
    )
    invoice = models.ForeignKey(
        'B2BInvoice',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='credit_ledger_entries',
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='credit_ledger_actions',
    )
    reference = models.CharField(max_length=100, blank=True, default='')
    notes = models.TextField(blank=True, default='')

    class Meta:
        verbose_name = 'Credit Ledger Entry'
        verbose_name_plural = 'Credit Ledger Entries'
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['credit_account', 'entry_type', 'created_at']),
            models.Index(fields=['order']),
            models.Index(fields=['invoice']),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk:
            from apps.marketplace.models import ImmutableRecordError
            raise ImmutableRecordError("CreditLedgerEntry records are strictly immutable and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from apps.marketplace.models import ImmutableRecordError
        raise ImmutableRecordError("CreditLedgerEntry records are strictly immutable and cannot be deleted.")

    def __str__(self):
        return f"{self.entry_type} {self.amount} {self.currency} ({self.credit_account.account_number})"


class B2BInvoice(BaseUUIDModel):
    invoice_number = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="Unique invoice number (e.g. DX-INV-YYYYMMDD-XXXX)",
    )
    dealer_organisation = models.ForeignKey(
        'DealerOrganisationProfile',
        on_delete=models.CASCADE,
        related_name='invoices',
    )
    credit_account = models.ForeignKey(
        DealerCreditAccount,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoices',
    )
    order = models.OneToOneField(
        'Order',
        on_delete=models.PROTECT,
        related_name='b2b_invoice',
    )
    purchase_order = models.ForeignKey(
        'PurchaseOrder',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='invoices',
    )
    invoice_date = models.DateTimeField(default=timezone.now)
    due_date = models.DateTimeField()
    payment_terms = models.CharField(
        max_length=20,
        choices=PaymentTermsChoices.choices,
        default=PaymentTermsChoices.NET_30,
    )
    currency = models.CharField(max_length=10, default='GBP')

    # Financial breakdown
    subtotal_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    discount_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    tax_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    total_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    amount_paid = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )
    outstanding_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
    )

    status = models.CharField(
        max_length=30,
        choices=InvoiceStatusChoices.choices,
        default=InvoiceStatusChoices.ISSUED,
        db_index=True,
    )

    # Billing party snapshot
    billing_name = models.CharField(max_length=255, blank=True, default='')
    billing_email = models.EmailField(blank=True, default='')
    billing_phone = models.CharField(max_length=50, blank=True, default='')
    billing_address_line1 = models.CharField(max_length=255, blank=True, default='')
    billing_city = models.CharField(max_length=100, blank=True, default='')
    billing_state = models.CharField(max_length=100, blank=True, default='')
    billing_postal_code = models.CharField(max_length=30, blank=True, default='')
    billing_country = models.CharField(max_length=100, blank=True, default='')
    billing_tax_id = models.CharField(max_length=100, blank=True, default='')

    tax_breakdown = models.JSONField(default=dict, blank=True)
    item_snapshots = models.JSONField(default=list, blank=True)
    notes = models.TextField(blank=True, default='')
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'B2B Invoice'
        verbose_name_plural = 'B2B Invoices'
        ordering = ['-invoice_date']
        indexes = [
            models.Index(fields=['dealer_organisation', 'status']),
            models.Index(fields=['invoice_number']),
            models.Index(fields=['due_date']),
            models.Index(fields=['status', 'due_date']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(total_amount__gte=0),
                name='invoice_total_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(amount_paid__gte=0),
                name='invoice_amount_paid_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(outstanding_amount__gte=0),
                name='invoice_outstanding_non_negative',
            ),
        ]

    def __str__(self):
        return f"{self.invoice_number} ({self.total_amount} {self.currency}) - {self.status}"


class InvoicePayment(BaseUUIDModel):
    invoice = models.ForeignKey(
        B2BInvoice,
        on_delete=models.CASCADE,
        related_name='payments',
    )
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
    )
    currency = models.CharField(max_length=10, default='GBP')
    payment_method = models.CharField(
        max_length=50,
        default='BANK_TRANSFER',
        help_text="e.g. BANK_TRANSFER, STRIPE, RAZORPAY, MANUAL, CREDIT_ADJUSTMENT",
    )
    payment_reference = models.CharField(
        max_length=100,
        help_text="Bank reference, gateway payment ID, or receipt number.",
    )
    paid_at = models.DateTimeField(default=timezone.now)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='recorded_invoice_payments',
    )
    notes = models.TextField(blank=True, default='')

    class Meta:
        verbose_name = 'Invoice Payment'
        verbose_name_plural = 'Invoice Payments'
        ordering = ['-paid_at']
        indexes = [
            models.Index(fields=['invoice', 'paid_at']),
            models.Index(fields=['payment_reference']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0),
                name='invoice_payment_amount_positive',
            ),
        ]

    def __str__(self):
        return f"{self.amount} {self.currency} for {self.invoice.invoice_number} ({self.payment_reference})"


# =============================================================================
# Phase 7: Finance & Insurance Partner Referral and Enquiry System
# =============================================================================

class FinanceInsurancePartnerTypeChoices(models.TextChoices):
    FINANCE = 'FINANCE', 'Finance Provider'
    INSURANCE = 'INSURANCE', 'Insurance Provider'
    BOTH = 'BOTH', 'Finance & Insurance Provider'


class PartnerApprovalStatusChoices(models.TextChoices):
    PENDING_REVIEW = 'PENDING_REVIEW', 'Pending Review'
    APPROVED = 'APPROVED', 'Approved'
    SUSPENDED = 'SUSPENDED', 'Suspended'
    REJECTED = 'REJECTED', 'Rejected'


class EnquiryStatusChoices(models.TextChoices):
    SUBMITTED = 'SUBMITTED', 'Submitted'
    UNDER_REVIEW = 'UNDER_REVIEW', 'Under Review'
    ASSIGNED = 'ASSIGNED', 'Assigned to Partner'
    REFERRED = 'REFERRED', 'Referred to Partner'
    PARTNER_RESPONDED = 'PARTNER_RESPONDED', 'Partner Responded'
    IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
    APPROVED = 'APPROVED', 'Approved by Partner'
    REJECTED = 'REJECTED', 'Rejected by Partner'
    COMPLETED = 'COMPLETED', 'Completed'
    CANCELLED = 'CANCELLED', 'Cancelled'


class EmploymentStatusChoices(models.TextChoices):
    FULL_TIME = 'FULL_TIME', 'Employed (Full-Time)'
    PART_TIME = 'PART_TIME', 'Employed (Part-Time)'
    SELF_EMPLOYED = 'SELF_EMPLOYED', 'Self-Employed / Business Owner'
    RETIRED = 'RETIRED', 'Retired'
    OTHER = 'OTHER', 'Other'


class InsuranceTypeChoices(models.TextChoices):
    COMPREHENSIVE = 'COMPREHENSIVE', 'Comprehensive'
    THIRD_PARTY = 'THIRD_PARTY', 'Third Party Only'
    THIRD_PARTY_FIRE_THEFT = 'THIRD_PARTY_FIRE_THEFT', 'Third Party, Fire & Theft'
    GAP_INSURANCE = 'GAP_INSURANCE', 'GAP Insurance'


class VehicleUsageChoices(models.TextChoices):
    PERSONAL = 'PERSONAL', 'Social, Domestic & Pleasure'
    COMMUTE = 'COMMUTE', 'Commuting to Work'
    BUSINESS = 'BUSINESS', 'Business Use'
    COMMERCIAL = 'COMMERCIAL', 'Commercial / Delivery'


class FinanceInsurancePartner(BaseUUIDModel):
    name = models.CharField(max_length=255, unique=True)
    partner_type = models.CharField(
        max_length=20,
        choices=FinanceInsurancePartnerTypeChoices.choices,
        default=FinanceInsurancePartnerTypeChoices.FINANCE,
        db_index=True,
    )
    company_registration_number = models.CharField(max_length=50, blank=True, default='')
    contact_name = models.CharField(max_length=150, blank=True, default='')
    contact_email = models.EmailField(db_index=True)
    contact_phone = models.CharField(max_length=30, blank=True, default='')
    website = models.URLField(blank=True, default='')
    supported_countries = models.JSONField(
        default=list,
        blank=True,
        help_text="Supported ISO country codes, e.g. ['GB', 'IN']. Empty means all countries.",
    )
    supported_products = models.JSONField(
        default=list,
        blank=True,
        help_text="List of supported financial or insurance product codes.",
    )
    is_active = models.BooleanField(
        default=True,
        db_index=True,
        help_text="Disabled partners cannot receive new referrals.",
    )
    approval_status = models.CharField(
        max_length=20,
        choices=PartnerApprovalStatusChoices.choices,
        default=PartnerApprovalStatusChoices.APPROVED,
        db_index=True,
    )
    portal_enabled = models.BooleanField(
        default=False,
        db_index=True,
        help_text="Controls whether users in the linked FI_PARTNER organisation may access the partner portal.",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_fi_partners',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='')
    regulator_license_number = models.CharField(max_length=100, blank=True, default='')
    sla_response_hours = models.PositiveIntegerField(
        default=48,
        validators=[MinValueValidator(1), MaxValueValidator(720)],
    )
    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='fi_partner_profiles',
        help_text="Linked FI_PARTNER platform organisation.",
    )
    notes = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_fi_partners',
    )

    class Meta:
        verbose_name = 'Finance & Insurance Partner'
        verbose_name_plural = 'Finance & Insurance Partners'
        ordering = ['name']
        indexes = [
            models.Index(fields=['partner_type', 'is_active']),
            models.Index(fields=['approval_status', 'portal_enabled']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['organisation'],
                condition=models.Q(organisation__isnull=False),
                name='unique_fi_partner_per_organisation',
            ),
            models.CheckConstraint(
                condition=models.Q(sla_response_hours__gte=1),
                name='fi_partner_sla_response_hours_positive',
            ),
        ]

    @property
    def is_portal_accessible(self) -> bool:
        return bool(
            self.is_active
            and self.approval_status == PartnerApprovalStatusChoices.APPROVED
            and self.portal_enabled
            and self.organisation_id
            and self.organisation.is_active
            and self.organisation.type == 'FI_PARTNER'
        )

    def __str__(self):
        status_str = "Active" if self.is_active else "Disabled"
        return f"{self.name} ({self.get_partner_type_display()}) [{status_str}]"

    FINANCE_PRODUCT_ALIASES = {
        'HP': 'HP',
        'HIRE_PURCHASE': 'HP',
        'PCP': 'PCP',
        'PERSONAL_LOAN': 'PERSONAL_LOAN',
        'AUTO_LOAN': 'AUTO_LOAN',
        'CAR_LOAN': 'AUTO_LOAN',
        'FINANCE': 'FINANCE',
        'AUTO_FINANCE': 'AUTO_FINANCE',
        'LEASE': 'LEASE',
    }
    INSURANCE_PRODUCT_ALIASES = {
        'COMPREHENSIVE': 'COMPREHENSIVE',
        'THIRD_PARTY': 'THIRD_PARTY',
        'THIRD_PARTY_ONLY': 'THIRD_PARTY',
        'THIRD_PARTY_FIRE_THEFT': 'THIRD_PARTY_FIRE_THEFT',
        'THIRD_PARTY_FIRE_AND_THEFT': 'THIRD_PARTY_FIRE_THEFT',
        'GAP': 'GAP_INSURANCE',
        'GAP_INSURANCE': 'GAP_INSURANCE',
    }
    CANONICAL_FINANCE_PRODUCTS = frozenset(FINANCE_PRODUCT_ALIASES.values())

    @classmethod
    def normalize_product_code(cls, product: str) -> str:
        token = (product or '').strip().upper().replace('&', 'AND').replace('-', '_').replace(',', '')
        token = '_'.join(token.split())
        if token in cls.FINANCE_PRODUCT_ALIASES:
            return cls.FINANCE_PRODUCT_ALIASES[token]
        if token in cls.INSURANCE_PRODUCT_ALIASES:
            return cls.INSURANCE_PRODUCT_ALIASES[token]
        return token

    def normalized_supported_products(self) -> set[str]:
        return {
            self.normalize_product_code(p)
            for p in (self.supported_products or [])
            if str(p).strip()
        }

    def supports_country(self, country_code: str = '') -> bool:
        if not country_code or not self.supported_countries:
            return True
        target = country_code.strip().upper()
        return target in [str(c).strip().upper() for c in self.supported_countries if str(c).strip()]

    def supports_product(self, product_code: str = '', *, is_finance: Optional[bool] = None) -> bool:
        supported = self.normalized_supported_products()
        if not supported:
            return True
        if product_code:
            return self.normalize_product_code(product_code) in supported
        if is_finance is True:
            return bool(supported & self.CANONICAL_FINANCE_PRODUCTS)
        return True

    def can_receive_referrals(
        self,
        product_code: str = '',
        country_code: str = '',
        *,
        is_finance: Optional[bool] = None,
    ) -> bool:
        if not self.is_active or self.approval_status != PartnerApprovalStatusChoices.APPROVED:
            return False
        if not self.supports_country(country_code):
            return False
        if not self.supports_product(product_code, is_finance=is_finance):
            return False
        return True


class VehicleFinanceEnquiry(BaseUUIDModel):
    enquiry_number = models.CharField(max_length=32, unique=True, db_index=True)
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='finance_enquiries',
    )
    listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.PROTECT,
        related_name='finance_enquiries',
    )
    requested_loan_amount = models.DecimalField(max_digits=12, decimal_places=2)
    loan_tenure_months = models.IntegerField(
        default=36,
        help_text="Requested loan tenure in months (e.g. 12, 24, 36, 48, 60)",
    )
    down_payment_amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal('0.00'),
        blank=True,
    )
    currency = models.CharField(max_length=10, default='GBP')
    employment_status = models.CharField(
        max_length=30,
        choices=EmploymentStatusChoices.choices,
        default=EmploymentStatusChoices.FULL_TIME,
        blank=True,
    )
    annual_income_range = models.CharField(max_length=50, blank=True, default='')
    buyer_notes = models.TextField(blank=True, default='')
    buyer_phone = models.CharField(max_length=30, blank=True, default='')
    share_contact_with_partner = models.BooleanField(
        default=False,
        help_text="Explicit buyer consent required before revealing buyer email/phone in partner portal.",
    )
    status = models.CharField(
        max_length=30,
        choices=EnquiryStatusChoices.choices,
        default=EnquiryStatusChoices.SUBMITTED,
        db_index=True,
    )
    assigned_partner = models.ForeignKey(
        FinanceInsurancePartner,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_finance_enquiries',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_finance_enquiries_staff',
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    referred_at = models.DateTimeField(null=True, blank=True)
    partner_responded_at = models.DateTimeField(null=True, blank=True)
    partner_quote_details = models.JSONField(default=dict, blank=True)
    staff_internal_notes = models.TextField(
        blank=True,
        default='',
        help_text="Strictly staff-only internal notes. Never exposed to buyer.",
    )
    buyer_visible_remarks = models.TextField(
        blank=True,
        default='',
        help_text="Status remarks and updates visible to the buyer.",
    )
    cancellation_reason = models.TextField(blank=True, default='')
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Vehicle Finance Enquiry'
        verbose_name_plural = 'Vehicle Finance Enquiries'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['listing', '-created_at']),
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['assigned_partner', 'status']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(requested_loan_amount__gt=0),
                name='finance_enquiry_loan_amount_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(down_payment_amount__gte=0),
                name='finance_enquiry_down_payment_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(loan_tenure_months__gte=6),
                name='finance_enquiry_tenure_min_6_months',
            ),
        ]

    def __str__(self):
        return f"{self.enquiry_number} - {self.listing.title} ({self.buyer.email})"

    @classmethod
    def generate_enquiry_number(cls) -> str:
        date_str = timezone.now().strftime("%Y%m%d")
        unique_suffix = uuid.uuid4().hex[:6].upper()
        return f"DX-FIN-{date_str}-{unique_suffix}"

    def can_be_cancelled(self) -> bool:
        return self.status not in (
            EnquiryStatusChoices.APPROVED,
            EnquiryStatusChoices.REJECTED,
            EnquiryStatusChoices.COMPLETED,
            EnquiryStatusChoices.CANCELLED,
        )


class VehicleInsuranceEnquiry(BaseUUIDModel):
    enquiry_number = models.CharField(max_length=32, unique=True, db_index=True)
    buyer = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='insurance_enquiries',
    )
    listing = models.ForeignKey(
        VehicleListing,
        on_delete=models.PROTECT,
        related_name='insurance_enquiries',
    )
    insurance_type = models.CharField(
        max_length=30,
        choices=InsuranceTypeChoices.choices,
        default=InsuranceTypeChoices.COMPREHENSIVE,
    )
    vehicle_usage = models.CharField(
        max_length=30,
        choices=VehicleUsageChoices.choices,
        default=VehicleUsageChoices.PERSONAL,
    )
    estimated_annual_mileage = models.IntegerField(default=10000, blank=True)
    coverage_start_date = models.DateField(null=True, blank=True)
    driver_license_years = models.IntegerField(default=5, blank=True)
    no_claims_bonus_years = models.IntegerField(default=3, blank=True)
    buyer_notes = models.TextField(blank=True, default='')
    buyer_phone = models.CharField(max_length=30, blank=True, default='')
    share_contact_with_partner = models.BooleanField(
        default=False,
        help_text="Explicit buyer consent required before revealing buyer email/phone in partner portal.",
    )
    status = models.CharField(
        max_length=30,
        choices=EnquiryStatusChoices.choices,
        default=EnquiryStatusChoices.SUBMITTED,
        db_index=True,
    )
    assigned_partner = models.ForeignKey(
        FinanceInsurancePartner,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_insurance_enquiries',
    )
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='assigned_insurance_enquiries_staff',
    )
    assigned_at = models.DateTimeField(null=True, blank=True)
    referred_at = models.DateTimeField(null=True, blank=True)
    partner_responded_at = models.DateTimeField(null=True, blank=True)
    partner_quote_details = models.JSONField(default=dict, blank=True)
    staff_internal_notes = models.TextField(
        blank=True,
        default='',
        help_text="Strictly staff-only internal notes. Never exposed to buyer.",
    )
    buyer_visible_remarks = models.TextField(
        blank=True,
        default='',
        help_text="Status remarks and updates visible to the buyer.",
    )
    cancellation_reason = models.TextField(blank=True, default='')
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Vehicle Insurance Enquiry'
        verbose_name_plural = 'Vehicle Insurance Enquiries'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['buyer', '-created_at']),
            models.Index(fields=['listing', '-created_at']),
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['assigned_partner', 'status']),
        ]

    def __str__(self):
        return f"{self.enquiry_number} - {self.listing.title} ({self.buyer.email})"

    @classmethod
    def generate_enquiry_number(cls) -> str:
        date_str = timezone.now().strftime("%Y%m%d")
        unique_suffix = uuid.uuid4().hex[:6].upper()
        return f"DX-INS-{date_str}-{unique_suffix}"

    def can_be_cancelled(self) -> bool:
        return self.status not in (
            EnquiryStatusChoices.APPROVED,
            EnquiryStatusChoices.REJECTED,
            EnquiryStatusChoices.COMPLETED,
            EnquiryStatusChoices.CANCELLED,
        )


class EnquiryReferralActivityManager(models.Manager):
    """Ensures EnquiryReferralActivity always resolves a non-empty visibility_scope, even on bulk_create."""

    def bulk_create(self, objs, *args, **kwargs):
        obj_list = list(objs)
        for obj in obj_list:
            obj._sync_visibility()
        return super().bulk_create(obj_list, *args, **kwargs)


class EnquiryReferralActivity(BaseUUIDModel):
    class ActivityTypeChoices(models.TextChoices):
        STATUS_CHANGED = 'STATUS_CHANGED', 'Status Changed'
        PARTNER_ASSIGNED = 'PARTNER_ASSIGNED', 'Partner Assigned'
        PARTNER_REASSIGNED = 'PARTNER_REASSIGNED', 'Partner Reassigned'
        REFERRED = 'REFERRED', 'Referred to Partner'
        PARTNER_RESPONSE_RECORDED = 'PARTNER_RESPONSE_RECORDED', 'Partner Response Recorded'
        INTERNAL_NOTE_ADDED = 'INTERNAL_NOTE_ADDED', 'Internal Note Added'
        BUYER_REMARK_ADDED = 'BUYER_REMARK_ADDED', 'Buyer Remark Added'
        CANCELLED = 'CANCELLED', 'Enquiry Cancelled'
        PARTNER_INVITED = 'PARTNER_INVITED', 'Partner Invited'
        PARTNER_ACCEPTED_INVITE = 'PARTNER_ACCEPTED_INVITE', 'Partner Accepted Invite'
        REFERRAL_RECEIVED = 'REFERRAL_RECEIVED', 'Referral Received by Partner'
        REFERRAL_ACCEPTED = 'REFERRAL_ACCEPTED', 'Referral Accepted by Partner'
        PARTNER_STARTED_PROCESSING = 'PARTNER_STARTED_PROCESSING', 'Partner Started Processing'
        PARTNER_DECLINED = 'PARTNER_DECLINED', 'Partner Declined Referral'
        QUOTE_SUBMITTED = 'QUOTE_SUBMITTED', 'Partner Quote Submitted'
        QUOTE_APPROVED = 'QUOTE_APPROVED', 'Quote Approved for Buyer'
        QUOTE_REJECTED = 'QUOTE_REJECTED', 'Quote Rejected by Staff'
        PARTNER_SUSPENDED = 'PARTNER_SUSPENDED', 'Partner Suspended'
        PARTNER_ACCESS_REVOKED = 'PARTNER_ACCESS_REVOKED', 'Partner Access Revoked'

    class VisibilityScopeChoices(models.TextChoices):
        STAFF_ONLY = 'STAFF_ONLY', 'Staff Only'
        PARTNER_AND_STAFF = 'PARTNER_AND_STAFF', 'Partner and Staff'
        ALL_PARTIES = 'ALL_PARTIES', 'All Parties (Buyer, Partner, Staff)'

    finance_enquiry = models.ForeignKey(
        VehicleFinanceEnquiry,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='activities',
    )
    insurance_enquiry = models.ForeignKey(
        VehicleInsuranceEnquiry,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='activities',
    )
    activity_type = models.CharField(
        max_length=50,
        choices=ActivityTypeChoices.choices,
        default=ActivityTypeChoices.STATUS_CHANGED,
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='enquiry_activities',
    )
    from_status = models.CharField(max_length=30, blank=True, default='')
    to_status = models.CharField(max_length=30, blank=True, default='')
    partner = models.ForeignKey(
        FinanceInsurancePartner,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referral_activities',
    )
    notes = models.TextField(blank=True, default='')
    is_internal = models.BooleanField(
        default=True,
        help_text="If True, activity is internal staff only and hidden from buyer.",
    )
    visibility_scope = models.CharField(
        max_length=25,
        choices=VisibilityScopeChoices.choices,
        blank=True,
        default='',
        db_index=True,
    )

    objects = EnquiryReferralActivityManager()

    class Meta:
        verbose_name = 'Enquiry Referral Activity'
        verbose_name_plural = 'Enquiry Referral Activities'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['finance_enquiry', '-created_at']),
            models.Index(fields=['insurance_enquiry', '-created_at']),
            models.Index(fields=['partner', '-created_at']),
            models.Index(fields=['visibility_scope', '-created_at']),
        ]

    def _sync_visibility(self):
        if not self.visibility_scope or self.visibility_scope not in self.VisibilityScopeChoices.values:
            self.visibility_scope = (
                self.VisibilityScopeChoices.STAFF_ONLY
                if self.is_internal
                else self.VisibilityScopeChoices.ALL_PARTIES
            )
        else:
            self.is_internal = self.visibility_scope != self.VisibilityScopeChoices.ALL_PARTIES

    def clean(self):
        self._sync_visibility()
        super().clean()

    def save(self, *args, **kwargs):
        self._sync_visibility()
        super().save(*args, **kwargs)

    def __str__(self):
        ref = self.finance_enquiry.enquiry_number if self.finance_enquiry else (self.insurance_enquiry.enquiry_number if self.insurance_enquiry else 'N/A')
        return f"{self.activity_type} on {ref} at {self.created_at}"


class PartnerApplicationStatusChoices(models.TextChoices):
    PENDING_REVIEW = 'PENDING_REVIEW', 'Pending Review'
    APPROVED = 'APPROVED', 'Approved'
    REJECTED = 'REJECTED', 'Rejected'


class PartnerApplication(BaseUUIDModel):
    """External company application to join the DriverXtra F&I Partner Network."""

    applicant_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='fi_partner_applications',
    )
    company_name = models.CharField(max_length=255, db_index=True)
    company_registration_number = models.CharField(max_length=50)
    partner_type = models.CharField(
        max_length=20,
        choices=FinanceInsurancePartnerTypeChoices.choices,
        default=FinanceInsurancePartnerTypeChoices.FINANCE,
    )
    contact_name = models.CharField(max_length=150)
    contact_email = models.EmailField(db_index=True)
    contact_phone = models.CharField(max_length=30, blank=True, default='')
    website = models.URLField(blank=True, default='')
    supported_countries = models.JSONField(default=list, blank=True)
    supported_products = models.JSONField(default=list, blank=True)
    regulator_license_number = models.CharField(max_length=100, blank=True, default='')
    compliance_documents = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=20,
        choices=PartnerApplicationStatusChoices.choices,
        default=PartnerApplicationStatusChoices.PENDING_REVIEW,
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_fi_partner_applications',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.TextField(blank=True, default='')
    created_partner = models.OneToOneField(
        FinanceInsurancePartner,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='source_application',
    )

    class Meta:
        verbose_name = 'F&I Partner Application'
        verbose_name_plural = 'F&I Partner Applications'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['applicant_user'],
                condition=models.Q(status='PENDING_REVIEW'),
                name='unique_pending_fi_partner_app_per_user',
            ),
        ]

    def __str__(self):
        return f"PartnerApplication({self.company_name}, {self.status})"


class PartnerInviteToken(BaseUUIDModel):
    """Single-use hashed invitation token onboarding external users into an approved F&I Partner."""

    class IntendedOrgRoleChoices(models.TextChoices):
        OWNER = 'OWNER', 'Owner'
        ADMIN = 'ADMIN', 'Admin'
        MEMBER = 'MEMBER', 'Member'
        ANALYST = 'ANALYST', 'Analyst'

    partner = models.ForeignKey(
        FinanceInsurancePartner,
        on_delete=models.CASCADE,
        related_name='invite_tokens',
    )
    invited_email = models.EmailField(db_index=True)
    token_hash = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="SHA-256 hash of single-use partner invite token.",
    )
    intended_org_role = models.CharField(
        max_length=20,
        choices=IntendedOrgRoleChoices.choices,
        default=IntendedOrgRoleChoices.MEMBER,
    )
    expires_at = models.DateTimeField(db_index=True)
    consumed_at = models.DateTimeField(null=True, blank=True, db_index=True)
    revoked_at = models.DateTimeField(null=True, blank=True, db_index=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='issued_fi_partner_invites',
    )
    accepted_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='accepted_fi_partner_invites',
    )

    class Meta:
        verbose_name = 'F&I Partner Invite Token'
        verbose_name_plural = 'F&I Partner Invite Tokens'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['partner', 'invited_email']),
            models.Index(fields=['expires_at', 'consumed_at', 'revoked_at']),
        ]

    def __str__(self):
        return f"PartnerInviteToken({self.partner_id}, {self.invited_email})"


class PartnerQuoteReviewStatusChoices(models.TextChoices):
    PENDING_STAFF_REVIEW = 'PENDING_STAFF_REVIEW', 'Pending Staff Review'
    APPROVED_FOR_BUYER = 'APPROVED_FOR_BUYER', 'Approved for Buyer'
    REJECTED_BY_STAFF = 'REJECTED_BY_STAFF', 'Rejected by Staff'
    WITHDRAWN = 'WITHDRAWN', 'Withdrawn'
    SUPERSEDED = 'SUPERSEDED', 'Superseded'
    EXPIRED = 'EXPIRED', 'Expired'


class PartnerQuoteSubmission(BaseUUIDModel):
    """Versioned quote submission from an assigned external F&I partner pending staff review."""

    finance_enquiry = models.ForeignKey(
        VehicleFinanceEnquiry,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='quote_submissions',
    )
    insurance_enquiry = models.ForeignKey(
        VehicleInsuranceEnquiry,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='quote_submissions',
    )
    partner = models.ForeignKey(
        FinanceInsurancePartner,
        on_delete=models.CASCADE,
        related_name='quote_submissions',
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='submitted_fi_quotes',
    )
    version = models.PositiveIntegerField(default=1)
    external_reference = models.CharField(max_length=120, blank=True, default='')
    currency = models.CharField(max_length=10, default='GBP')

    # Structured finance offer fields
    offered_loan_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    deposit_required = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    interest_rate_percent = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    apr_percent = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    loan_term_months = models.PositiveIntegerField(null=True, blank=True)
    monthly_instalment = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    arrangement_fee = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    total_payable = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    # Structured insurance offer fields
    annual_premium = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    monthly_premium = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    excess_amount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    policy_term_months = models.PositiveIntegerField(null=True, blank=True)
    coverage_summary = models.JSONField(default=dict, blank=True)
    insurer_name = models.CharField(max_length=150, blank=True, default='')

    conditions = models.TextField(blank=True, default='')
    partner_remarks = models.TextField(blank=True, default='')
    valid_until = models.DateField(db_index=True)
    raw_terms = models.JSONField(default=dict, blank=True)

    review_status = models.CharField(
        max_length=30,
        choices=PartnerQuoteReviewStatusChoices.choices,
        default=PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW,
        db_index=True,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_fi_quotes',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.TextField(blank=True, default='')
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = 'Partner Quote Submission'
        verbose_name_plural = 'Partner Quote Submissions'
        ordering = ['-version', '-created_at']
        indexes = [
            models.Index(fields=['partner', 'review_status', '-created_at']),
            models.Index(fields=['review_status', '-created_at']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    (models.Q(finance_enquiry__isnull=False) & models.Q(insurance_enquiry__isnull=True))
                    | (models.Q(finance_enquiry__isnull=True) & models.Q(insurance_enquiry__isnull=False))
                ),
                name='fi_quote_exactly_one_enquiry',
            ),
            models.CheckConstraint(
                condition=models.Q(version__gte=1),
                name='fi_quote_version_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(offered_loan_amount__isnull=True) | models.Q(offered_loan_amount__gt=0),
                name='fi_quote_loan_amount_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(annual_premium__isnull=True) | models.Q(annual_premium__gt=0),
                name='fi_quote_annual_premium_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(monthly_instalment__isnull=True) | models.Q(monthly_instalment__gt=0),
                name='fi_quote_monthly_instalment_positive',
            ),
            models.CheckConstraint(
                condition=models.Q(apr_percent__isnull=True) | models.Q(apr_percent__gte=0),
                name='fi_quote_apr_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(deposit_required__isnull=True) | models.Q(deposit_required__gte=0),
                name='fi_quote_deposit_non_negative',
            ),
            models.CheckConstraint(
                condition=models.Q(excess_amount__isnull=True) | models.Q(excess_amount__gte=0),
                name='fi_quote_excess_non_negative',
            ),
            models.UniqueConstraint(
                fields=['finance_enquiry', 'partner', 'version'],
                condition=models.Q(finance_enquiry__isnull=False),
                name='unique_fin_quote_partner_version',
            ),
            models.UniqueConstraint(
                fields=['insurance_enquiry', 'partner', 'version'],
                condition=models.Q(insurance_enquiry__isnull=False),
                name='unique_ins_quote_partner_version',
            ),
            models.UniqueConstraint(
                fields=['finance_enquiry'],
                condition=models.Q(
                    finance_enquiry__isnull=False,
                    review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER,
                ),
                name='unique_fin_approved_buyer_quote',
            ),
            models.UniqueConstraint(
                fields=['insurance_enquiry'],
                condition=models.Q(
                    insurance_enquiry__isnull=False,
                    review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER,
                ),
                name='unique_ins_approved_buyer_quote',
            ),
        ]

    def clean(self):
        super().clean()
        enquiry = self.finance_enquiry or self.insurance_enquiry
        if not enquiry or (self.finance_enquiry_id and self.insurance_enquiry_id):
            raise ValidationError("Exactly one finance_enquiry or insurance_enquiry must be specified.")
        if enquiry.assigned_partner_id != self.partner_id:
            raise ValidationError("Quote partner must match the enquiry's currently assigned partner.")
        if self.finance_enquiry_id and self.partner.partner_type not in (
            FinanceInsurancePartnerTypeChoices.FINANCE,
            FinanceInsurancePartnerTypeChoices.BOTH,
        ):
            raise ValidationError("Partner category does not support finance quotes.")
        if self.insurance_enquiry_id and self.partner.partner_type not in (
            FinanceInsurancePartnerTypeChoices.INSURANCE,
            FinanceInsurancePartnerTypeChoices.BOTH,
        ):
            raise ValidationError("Partner category does not support insurance quotes.")

    def __str__(self):
        ref = self.finance_enquiry.enquiry_number if self.finance_enquiry else (self.insurance_enquiry.enquiry_number if self.insurance_enquiry else 'N/A')
        return f"Quote v{self.version} on {ref} by {self.partner.name} [{self.review_status}]"

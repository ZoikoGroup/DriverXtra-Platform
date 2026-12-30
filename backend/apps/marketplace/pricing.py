from decimal import Decimal
from typing import Dict, Any, Tuple, Optional
from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from apps.marketplace.tax import quantize_currency, calculate_gst_breakdown
from platform_core.tax.models_data import TaxTransactionContext, TaxLineInput
from platform_core.tax.engine import TaxEngineService
from platform_core.tax.choices import SupplierRegistrationState
from platform_core.tax.supplier_resolver import resolve_marketplace_supplier_tax_context
from platform_core.regional.specs import (
    get_country_spec,
    get_supported_country_codes,
    is_supported_country,
)
from platform_core.regional.money import quantize_for_currency
from platform_core.regional.validators import normalize_country_code, validate_country_code


class PriceCalculationError(Exception):
    """Exception raised when an item cannot be safely priced or converted for checkout."""
    def __init__(self, message: str, listing_id: Optional[str] = None, listing_name: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.listing_id = listing_id
        self.listing_name = listing_name


# Baseline markets (kept as attribute for compatibility); runtime resolution queries active CountryGates.
_MARKETPLACE_DESTINATION_COUNTRIES = ("IN", "GB")
SUPPORTED_DESTINATION_CURRENCIES: Dict[str, str] = {
    country_code: get_country_spec(country_code).default_currency.value
    for country_code in _MARKETPLACE_DESTINATION_COUNTRIES
}


def get_supported_destination_currencies() -> Dict[str, str]:
    """Returns active destination country -> ISO currency map dynamically (baseline IN/GB + ENABLED CountryGates)."""
    return {
        country_code: get_country_spec(country_code).default_currency.value
        for country_code in get_supported_country_codes()
    }


def normalize_destination_country(country_str: Optional[str]) -> Tuple[str, str]:
    """
    Normalizes a destination country string to (country_code, canonical_name).
    Uses the regional registry + CountryGate status. Missing input is never interpreted as a default market.
    Raises PriceCalculationError if destination country is missing or unsupported.
    """
    if not isinstance(country_str, str) or not country_str.strip():
        raise PriceCalculationError("A delivery country is required.")

    normalized = normalize_country_code(country_str)
    try:
        country_code = validate_country_code(normalized)
    except DjangoValidationError as exc:
        active_labels = ', '.join(
            f"{get_country_spec(code).name} ({curr})"
            for code, curr in get_supported_destination_currencies().items()
        )
        raise PriceCalculationError(
            f"Delivery to '{country_str}' is not supported. Active checkout markets: {active_labels}."
        ) from exc

    active_currencies = get_supported_destination_currencies()
    if country_code not in active_currencies or not is_supported_country(country_code):
        raise PriceCalculationError(
            f"Delivery to '{country_str}' is not supported for checkout in this market."
        )

    spec = get_country_spec(country_code)
    return country_code, spec.name


def get_required_currency_for_country(country_str: Optional[str]) -> str:
    """Returns the required checkout currency strictly determined by active destination country."""
    country_code, _ = normalize_destination_country(country_str)
    return get_supported_destination_currencies()[country_code]


def get_configured_exchange_rate(from_currency: str, to_currency: str) -> Optional[Decimal]:
    """
    Retrieves the explicitly configured server-side exchange rate between two currencies.
    Returns None if conversion is not configured or disabled.
    Never returns a fallback 1:1 rate between different currencies.
    """
    from_c = (from_currency or "").strip().upper()
    to_c = (to_currency or "").strip().upper()

    if not from_c or not to_c:
        return None

    if from_c == to_c:
        return Decimal("1.00")

    rates = getattr(settings, 'CURRENCY_EXCHANGE_RATES', None)
    if not rates or not isinstance(rates, dict):
        return None

    # Check tuple key (from_c, to_c)
    rate = rates.get((from_c, to_c))
    if rate is None:
        # Check string key e.g. "GBP_INR" or "GBP/INR"
        rate = rates.get(f"{from_c}_{to_c}")
    if rate is None:
        rate = rates.get(f"{from_c}/{to_c}")

    if rate is None:
        return None

    try:
        dec_rate = Decimal(str(rate))
        if dec_rate <= Decimal("0.00"):
            return None
        return dec_rate
    except Exception:
        return None


def resolve_authoritative_unit_price(
    listing: Any,
    destination_currency: str,
    destination_country: Optional[str] = None,
) -> Tuple[Decimal, str, bool]:
    """
    Resolves the authoritative unit price in the required destination currency:
    1. If listing is natively priced in destination_currency, use listing.price.
    2. If listing has explicit country-specific price (e.g. listing.country_prices dict), use that stored price.
    3. If listing only has one currency, convert using explicitly configured server-side exchange-rate service.
    4. If conversion is not configured or fails, raises PriceCalculationError with clear explanation.

    Returns:
        (authoritative_price_decimal, source_currency, is_converted)
    """
    target_currency = (destination_currency or "").strip().upper()
    listing_currency = getattr(listing, 'currency', 'INR').strip().upper()
    base_price = Decimal(str(getattr(listing, 'price', '0.00')))

    if base_price <= Decimal('0.00'):
        raise PriceCalculationError(
            f"Item '{getattr(listing, 'name', 'Spare Part')}' does not have a valid positive listing price.",
            listing_id=str(getattr(listing, 'id', '')),
            listing_name=getattr(listing, 'name', ''),
        )

    # 1. Native currency match: use stored listing price
    if listing_currency == target_currency:
        return quantize_for_currency(base_price, target_currency), listing_currency, False

    # 2. Stored country-specific / currency-specific price override
    country_prices = getattr(listing, 'country_prices', None)
    if isinstance(country_prices, dict) and country_prices:
        # Check by target currency code (e.g. "INR" or "GBP")
        if target_currency in country_prices and country_prices[target_currency] is not None:
            try:
                stored_override = quantize_for_currency(Decimal(str(country_prices[target_currency])), target_currency)
                if stored_override > Decimal('0.00'):
                    return stored_override, target_currency, False
            except Exception:
                pass
        # Check by destination country name / code if provided
        if destination_country:
            try:
                code, name = normalize_destination_country(destination_country)
                for k in (code, name, code.lower(), name.lower()):
                    if k in country_prices and country_prices[k] is not None:
                        stored_override = quantize_for_currency(Decimal(str(country_prices[k])), target_currency)
                        if stored_override > Decimal('0.00'):
                            return stored_override, target_currency, False
            except Exception:
                pass

    # 3. Server-side exchange-rate conversion service
    rate = get_configured_exchange_rate(listing_currency, target_currency)
    if rate is None:
        raise PriceCalculationError(
            f"Listing '{getattr(listing, 'name', 'Spare Part')}' currency ({listing_currency}) does not match order currency ({target_currency}). Item lacks a valid price for {target_currency} and currency conversion from {listing_currency} to {target_currency} is not configured.",
            listing_id=str(getattr(listing, 'id', '')),
            listing_name=getattr(listing, 'name', ''),
        )

    # Convert using Decimal arithmetic and quantize to target currency minor units
    converted = quantize_for_currency(base_price * rate, target_currency)
    if converted <= Decimal('0.00'):
        raise PriceCalculationError(
            f"Item '{getattr(listing, 'name', 'Spare Part')}' cannot be safely converted to {target_currency}.",
            listing_id=str(getattr(listing, 'id', '')),
            listing_name=getattr(listing, 'name', ''),
        )

    return converted, listing_currency, True


def calculate_item_tax_breakdown(
    unit_price: Decimal,
    quantity: int,
    listing: Any,
    country_code: str,
    place_of_supply: Optional[str] = None,
    seller_state: Optional[str] = None,
    shipping_state: Optional[str] = None,
    shipping_city: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Computes line-level financial amounts and taxes using the centralized TaxEngineService.
    Derives supplier registration status and indirect tax collection authorization
    from verified platform records rather than hardcoded defaults or settings.
    """
    from platform_core.regional.specs import get_global_country_config

    try:
        spec = get_global_country_config(country_code)
        line_currency = spec.default_currency.value if spec else None
        line_taxable = (
            quantize_for_currency(unit_price * quantity, line_currency)
            if line_currency
            else quantize_currency(unit_price * quantity)
        )
    except Exception:
        line_taxable = quantize_currency(unit_price * quantity)
    effective_pos = place_of_supply or shipping_state or shipping_city

    context = resolve_marketplace_supplier_tax_context(
        listing=listing,
        country_code=country_code,
        delivery_jurisdiction=effective_pos,
        seller_state_hint=seller_state,
    )
    line_input = TaxLineInput(
        line_id=str(getattr(listing, 'id', 'item-1')),
        item_type='PART',
        description=getattr(listing, 'name', 'Spare Part'),
        taxable_amount=line_taxable,
        classification_code=getattr(listing, 'hsn_code', None),
        candidate_rate=getattr(listing, 'gst_rate', None),
    )
    result = TaxEngineService.calculate_transaction_tax(context, [line_input])
    comp = result.components
    line_res = result.lines[0] if result.lines else None

    return {
        "gst_rate": line_res.tax_rate if line_res else result.effective_tax_rate,
        "taxable_amount": result.taxable_amount,
        "cgst_amount": comp.cgst_amount,
        "sgst_amount": comp.sgst_amount,
        "igst_amount": comp.igst_amount,
        "tax_amount": result.tax_amount,
        "total_amount": result.total_amount,
        "effective_place_of_supply": result.place_of_supply,
        "snapshot": result.to_snapshot(),
        "document_type": result.document_type.value,
        "requires_tax_review": result.requires_tax_review,
        "review_reason": result.review_reason,
        "context": context,
        "result": result,
    }


def calculate_listing_presentment_summary(
    price: Any,
    source_currency: Optional[str],
    presentment_country: str,
    *,
    country_prices: Optional[Dict[str, Any]] = None,
    cross_border_purchasable: bool = False,
) -> Dict[str, Any]:
    """Computes non-mutating buyer-local presentment pricing for any listing or service
    (vehicles, spare parts, workshop services) using approved platform exchange rates
    or explicit country_prices overrides. Preserves original seller price & currency.
    Uses in-memory country registry metadata (O(1), zero DB queries per item).
    """
    from platform_core.regional.specs import get_global_country_config

    norm_country = normalize_country_code(presentment_country)
    spec = get_global_country_config(norm_country)
    if spec is None:
        raise PriceCalculationError(f"Unsupported presentment country '{presentment_country}'.")
    target_currency = spec.default_currency.value
    src_curr = (source_currency or '').strip().upper()

    if price is None or not src_curr:
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": None,
            "presentment_is_converted": False,
            "presentment_source_currency": src_curr or None,
            "presentment_source_price": None,
            "exchange_rate": None,
            "cross_border_purchasable": False,
        }

    base_price = Decimal(str(price))
    source_price_q = quantize_for_currency(base_price, src_curr)
    if base_price <= Decimal('0.00'):
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": str(quantize_for_currency(base_price, target_currency)) if src_curr == target_currency else None,
            "presentment_is_converted": False,
            "presentment_source_currency": src_curr,
            "presentment_source_price": str(source_price_q),
            "exchange_rate": "1.00" if src_curr == target_currency else None,
            "cross_border_purchasable": cross_border_purchasable and src_curr == target_currency,
        }

    if src_curr == target_currency:
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": str(quantize_for_currency(base_price, target_currency)),
            "presentment_is_converted": False,
            "presentment_source_currency": src_curr,
            "presentment_source_price": str(source_price_q),
            "exchange_rate": "1.00",
            "cross_border_purchasable": cross_border_purchasable,
        }

    if isinstance(country_prices, dict) and country_prices:
        for key in (target_currency, norm_country, norm_country.lower()):
            if key in country_prices and country_prices[key] is not None:
                try:
                    override_val = quantize_for_currency(Decimal(str(country_prices[key])), target_currency)
                    if override_val > Decimal('0.00'):
                        return {
                            "presentment_country": norm_country,
                            "presentment_currency": target_currency,
                            "presentment_price": str(override_val),
                            "presentment_is_converted": False,
                            "presentment_source_currency": src_curr,
                            "presentment_source_price": str(source_price_q),
                            "exchange_rate": None,
                            "cross_border_purchasable": cross_border_purchasable,
                        }
                except Exception:
                    pass

    rate = get_configured_exchange_rate(src_curr, target_currency)
    if rate is None:
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": None,
            "presentment_is_converted": False,
            "presentment_source_currency": src_curr,
            "presentment_source_price": str(source_price_q),
            "exchange_rate": None,
            "cross_border_purchasable": False,
        }

    converted = quantize_for_currency(base_price * rate, target_currency)
    if converted <= Decimal('0.00'):
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": None,
            "presentment_is_converted": False,
            "presentment_source_currency": src_curr,
            "presentment_source_price": str(source_price_q),
            "exchange_rate": None,
            "cross_border_purchasable": False,
        }

    return {
        "presentment_country": norm_country,
        "presentment_currency": target_currency,
        "presentment_price": str(converted),
        "presentment_is_converted": True,
        "presentment_source_currency": src_curr,
        "presentment_source_price": str(source_price_q),
        "exchange_rate": str(rate),
        "cross_border_purchasable": cross_border_purchasable,
    }


def calculate_part_presentment_summary(
    listing: Any,
    presentment_country: str,
    *,
    base_tax_breakdown: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Computes non-mutating buyer-local presentment pricing for a spare part listing
    using approved cross-border pricing/conversion logic (country_prices + CURRENCY_EXCHANGE_RATES).
    Uses in-memory country registry metadata (O(1), zero DB queries per item) once the caller
    has validated presentment_country against CountryGate.
    """
    from platform_core.regional.specs import get_global_country_config

    norm_country = normalize_country_code(presentment_country)
    spec = get_global_country_config(norm_country)
    if spec is None:
        raise PriceCalculationError(f"Unsupported presentment country '{presentment_country}'.")
    target_currency = spec.default_currency.value
    tax_scheme = spec.tax_config.tax_scheme.value
    listing_currency = (getattr(listing, 'currency', '') or '').strip().upper()
    raw_price = Decimal(str(getattr(listing, 'price', '0.00')))
    source_price_q = (
        quantize_for_currency(raw_price, listing_currency)
        if listing_currency
        else raw_price
    )

    if listing_currency == target_currency:
        tb = base_tax_breakdown if base_tax_breakdown is not None else getattr(listing, 'tax_breakdown', {})
        base_price = quantize_for_currency(raw_price, target_currency)
        tax_amt = Decimal(str(tb.get('gst_amount', '0.00'))) if isinstance(tb, dict) else Decimal('0.00')
        total_amt = Decimal(str(tb.get('total_price', base_price))) if isinstance(tb, dict) else base_price
        rate = Decimal(str(tb.get('gst_rate', '0.00'))) if isinstance(tb, dict) else Decimal('0.00')
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": str(base_price),
            "presentment_total_price": str(quantize_for_currency(total_amt, target_currency)),
            "presentment_tax_amount": str(quantize_for_currency(tax_amt, target_currency)),
            "presentment_tax_scheme": str((tb.get('tax_scheme') if isinstance(tb, dict) else None) or tax_scheme),
            "presentment_tax_rate": str(rate),
            "presentment_is_converted": False,
            "presentment_source_currency": listing_currency,
            "presentment_source_price": str(source_price_q),
            "exchange_rate": "1.00",
            "cross_border_purchasable": True,
        }

    try:
        unit_price, source_currency, is_converted = resolve_authoritative_unit_price(
            listing=listing,
            destination_currency=target_currency,
            destination_country=norm_country,
        )
        fx_rate = get_configured_exchange_rate(source_currency, target_currency) if is_converted else None
        calc = calculate_item_tax_breakdown(
            unit_price=unit_price,
            quantity=1,
            listing=listing,
            country_code=norm_country,
        )
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": str(quantize_for_currency(unit_price, target_currency)),
            "presentment_total_price": str(quantize_for_currency(Decimal(str(calc['total_amount'])), target_currency)),
            "presentment_tax_amount": str(quantize_for_currency(Decimal(str(calc['tax_amount'])), target_currency)),
            "presentment_tax_scheme": tax_scheme,
            "presentment_tax_rate": str(calc['gst_rate']),
            "presentment_is_converted": bool(is_converted),
            "presentment_source_currency": source_currency,
            "presentment_source_price": str(source_price_q),
            "exchange_rate": str(fx_rate) if fx_rate is not None else None,
            "cross_border_purchasable": True,
        }
    except PriceCalculationError:
        return {
            "presentment_country": norm_country,
            "presentment_currency": target_currency,
            "presentment_price": None,
            "presentment_total_price": None,
            "presentment_tax_amount": None,
            "presentment_tax_scheme": tax_scheme,
            "presentment_tax_rate": None,
            "presentment_is_converted": False,
            "presentment_source_currency": listing_currency or None,
            "presentment_source_price": str(source_price_q) if listing_currency else None,
            "exchange_rate": None,
            "cross_border_purchasable": False,
        }

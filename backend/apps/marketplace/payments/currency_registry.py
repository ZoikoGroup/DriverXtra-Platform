"""
Compatibility adapter over platform_core.regional (single source of truth).

Consolidates country-to-currency, minor-unit exponents, and payment provider routing
without maintaining a duplicate divergent registry.
"""

from typing import Any, Dict, List, Optional, Tuple

from platform_core.regional.money import (
    ALL_KNOWN_ISO_CURRENCIES,
    CURRENCY_EXPONENTS,
    get_currency_exponent,
    get_currency_symbol as regional_get_currency_symbol,
)
from platform_core.regional.specs import (
    GLOBAL_COUNTRY_CATALOG,
    get_global_country_config,
    is_supported_country,
    normalize_global_country_code,
)

SUPPORTED_RAZORPAY_CURRENCIES = frozenset({'INR'})
SUPPORTED_STRIPE_CURRENCIES = frozenset({'GBP', 'USD', 'EUR', 'CAD', 'AUD', 'AED', 'SGD'})
ALL_SUPPORTED_CURRENCIES = SUPPORTED_STRIPE_CURRENCIES | SUPPORTED_RAZORPAY_CURRENCIES

# Derived dynamically from GLOBAL_COUNTRY_CATALOG so there is only one country/currency registry.
COUNTRY_CURRENCY_REGISTRY: Dict[str, Dict[str, Any]] = {
    code: {
        "name": spec.name,
        "currency": spec.default_currency.value,
        "symbol": spec.currency_symbol or regional_get_currency_symbol(spec.default_currency.value),
        "provider": spec.payment_config.primary_provider_name,
        "aliases": spec.aliases or (code, spec.name.upper()),
        "minor_units_exponent": get_currency_exponent(spec.default_currency.value),
        "checkout_enabled": is_supported_country(code),
    }
    for code, spec in GLOBAL_COUNTRY_CATALOG.items()
}


def normalize_country(country_input: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """Normalizes free-text country string to (canonical_code, canonical_name) or (None, None)."""
    code = normalize_global_country_code(country_input)
    if not code:
        return None, None
    spec = get_global_country_config(code)
    if not spec:
        return None, None
    return code, spec.name


def is_country_supported(country_input: Optional[str]) -> bool:
    """True if country is actively enabled (baseline IN/GB or CountryGate ENABLED)."""
    code, _ = normalize_country(country_input)
    return bool(code and is_supported_country(code))


def get_required_currency_for_country(country_input: Optional[str]) -> Optional[str]:
    """Returns canonical ISO currency code for any configured global country, or None."""
    code, _ = normalize_country(country_input)
    if not code:
        return None
    spec = get_global_country_config(code)
    return spec.default_currency.value if spec else None


def get_payment_provider_for_country_and_currency(
    country_input: Optional[str],
    currency_input: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    """Resolves provider ('RAZORPAY' or 'STRIPE') and validates country-currency alignment."""
    req_curr = (currency_input or "").strip().upper()
    code, canon_name = normalize_country(country_input)

    if not code:
        if req_curr == "INR":
            return "RAZORPAY", None
        if req_curr in SUPPORTED_STRIPE_CURRENCIES:
            return "STRIPE", None
        return None, "Delivery country is required to determine payment provider."

    spec = get_global_country_config(code)
    if not spec:
        return None, f"Unsupported country '{country_input}'."

    expected_curr = spec.default_currency.value
    provider = spec.payment_config.primary_provider_name

    if req_curr and req_curr != expected_curr:
        return (
            None,
            f"{req_curr} currency cannot be used for delivery to {canon_name}. "
            f"{canon_name} orders must use {expected_curr}.",
        )

    return provider, None


def get_currency_symbol(currency_code: Optional[str]) -> str:
    """Returns canonical currency symbol (e.g. £, $, €, ₹, ¥)."""
    return regional_get_currency_symbol(currency_code)


def get_supported_countries_list() -> List[Dict[str, Any]]:
    """Returns global country list enriched with active checkout readiness."""
    return [
        {
            "code": code,
            "name": spec.name,
            "currency": spec.default_currency.value,
            "symbol": spec.currency_symbol or regional_get_currency_symbol(spec.default_currency.value),
            "minor_units_exponent": CURRENCY_EXPONENTS.get(spec.default_currency.value, 2),
            "provider": spec.payment_config.primary_provider_name,
            "checkout_enabled": is_supported_country(code),
            "is_initial_priority": spec.is_initial_priority,
        }
        for code, spec in GLOBAL_COUNTRY_CATALOG.items()
    ]

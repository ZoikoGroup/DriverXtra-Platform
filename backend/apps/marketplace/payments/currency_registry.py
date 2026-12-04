"""
Centralized sovereign country-to-currency and payment provider registry for DriverXtra.

Single source of truth for:
- Supported marketplace & workshop countries and their canonical operating currencies.
- Gateway routing (India -> Razorpay, International -> Stripe UK).
- Currency symbols, minor unit exponents, and validation rules.
- Strict fail-closed validation: never defaults unknown/unsupported countries to INR or GBP.
"""

from typing import Dict, Any, Optional, Tuple, List
from decimal import Decimal


SUPPORTED_STRIPE_CURRENCIES = frozenset({'GBP', 'USD', 'EUR', 'CAD', 'AUD', 'AED', 'SGD'})
SUPPORTED_RAZORPAY_CURRENCIES = frozenset({'INR'})
ALL_SUPPORTED_CURRENCIES = SUPPORTED_STRIPE_CURRENCIES | SUPPORTED_RAZORPAY_CURRENCIES

# Centralized country configuration dictionary
COUNTRY_CURRENCY_REGISTRY: Dict[str, Dict[str, Any]] = {
    "IN": {
        "name": "India",
        "currency": "INR",
        "symbol": "₹",
        "provider": "RAZORPAY",
        "aliases": ("IN", "IND", "INDIA", "BHARAT"),
        "minor_units_exponent": 2,
    },
    "GB": {
        "name": "United Kingdom",
        "currency": "GBP",
        "symbol": "£",
        "provider": "STRIPE",
        "aliases": ("GB", "UK", "GBR", "UNITED KINGDOM", "GREAT BRITAIN", "ENGLAND", "SCOTLAND", "WALES", "NORTHERN IRELAND"),
        "minor_units_exponent": 2,
    },
    "US": {
        "name": "United States",
        "currency": "USD",
        "symbol": "$",
        "provider": "STRIPE",
        "aliases": ("US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA"),
        "minor_units_exponent": 2,
    },
    "DE": {
        "name": "Germany",
        "currency": "EUR",
        "symbol": "€",
        "provider": "STRIPE",
        "aliases": ("DE", "DEU", "GERMANY", "DEUTSCHLAND"),
        "minor_units_exponent": 2,
    },
    "FR": {
        "name": "France",
        "currency": "EUR",
        "symbol": "€",
        "provider": "STRIPE",
        "aliases": ("FR", "FRA", "FRANCE"),
        "minor_units_exponent": 2,
    },
    "ES": {
        "name": "Spain",
        "currency": "EUR",
        "symbol": "€",
        "provider": "STRIPE",
        "aliases": ("ES", "ESP", "SPAIN", "ESPANA"),
        "minor_units_exponent": 2,
    },
    "IT": {
        "name": "Italy",
        "currency": "EUR",
        "symbol": "€",
        "provider": "STRIPE",
        "aliases": ("IT", "ITA", "ITALY", "ITALIA"),
        "minor_units_exponent": 2,
    },
    "NL": {
        "name": "Netherlands",
        "currency": "EUR",
        "symbol": "€",
        "provider": "STRIPE",
        "aliases": ("NL", "NLD", "NETHERLANDS", "HOLLAND"),
        "minor_units_exponent": 2,
    },
    "IE": {
        "name": "Ireland",
        "currency": "EUR",
        "symbol": "€",
        "provider": "STRIPE",
        "aliases": ("IE", "IRL", "IRELAND"),
        "minor_units_exponent": 2,
    },
    "CA": {
        "name": "Canada",
        "currency": "CAD",
        "symbol": "CA$",
        "provider": "STRIPE",
        "aliases": ("CA", "CAN", "CANADA"),
        "minor_units_exponent": 2,
    },
    "AU": {
        "name": "Australia",
        "currency": "AUD",
        "symbol": "A$",
        "provider": "STRIPE",
        "aliases": ("AU", "AUS", "AUSTRALIA"),
        "minor_units_exponent": 2,
    },
    "AE": {
        "name": "United Arab Emirates",
        "currency": "AED",
        "symbol": "AED",
        "provider": "STRIPE",
        "aliases": ("AE", "ARE", "UAE", "UNITED ARAB EMIRATES"),
        "minor_units_exponent": 2,
    },
    "SG": {
        "name": "Singapore",
        "currency": "SGD",
        "symbol": "S$",
        "provider": "STRIPE",
        "aliases": ("SG", "SGP", "SINGAPORE"),
        "minor_units_exponent": 2,
    },
}

# Reverse lookup alias map
_ALIAS_TO_COUNTRY_CODE: Dict[str, str] = {}
for code, conf in COUNTRY_CURRENCY_REGISTRY.items():
    _ALIAS_TO_COUNTRY_CODE[code.upper()] = code
    for alias in conf["aliases"]:
        _ALIAS_TO_COUNTRY_CODE[alias.strip().upper()] = code


def normalize_country(country_input: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """
    Normalizes a free-text country string to (canonical_code, canonical_name).
    Returns (None, None) if country_input is blank or not recognized.
    """
    if not country_input or not isinstance(country_input, str):
        return None, None
    clean = country_input.strip().upper()
    code = _ALIAS_TO_COUNTRY_CODE.get(clean)
    if not code:
        return None, None
    return code, COUNTRY_CURRENCY_REGISTRY[code]["name"]


def is_country_supported(country_input: Optional[str]) -> bool:
    """Checks whether the country is supported for DriverXtra payments/delivery."""
    code, _ = normalize_country(country_input)
    return code is not None


def get_required_currency_for_country(country_input: Optional[str]) -> Optional[str]:
    """
    Returns the required ISO currency code for a given country.
    Returns None if country is unrecognized or unsupported.
    Never defaults to INR or GBP.
    """
    code, _ = normalize_country(country_input)
    if not code:
        return None
    return COUNTRY_CURRENCY_REGISTRY[code]["currency"]


def get_payment_provider_for_country_and_currency(
    country_input: Optional[str],
    currency_input: Optional[str],
) -> Tuple[Optional[str], Optional[str]]:
    """
    Resolves the payment gateway provider ('RAZORPAY' or 'STRIPE')
    and validates country-currency alignment.

    Returns:
        (provider_name, error_message)
    """
    req_curr = (currency_input or "").strip().upper()
    code, canon_name = normalize_country(country_input)

    if not code:
        if req_curr == "INR":
            return "RAZORPAY", None
        elif req_curr in SUPPORTED_STRIPE_CURRENCIES:
            return "STRIPE", None
        return None, "Delivery country is required to determine payment provider."

    expected_curr = COUNTRY_CURRENCY_REGISTRY[code]["currency"]
    provider = COUNTRY_CURRENCY_REGISTRY[code]["provider"]

    if req_curr and req_curr != expected_curr:
        return None, f"{req_curr} currency cannot be used for delivery to {canon_name}. {canon_name} orders must use {expected_curr}."

    return provider, None


def get_currency_symbol(currency_code: Optional[str]) -> str:
    """Returns canonical currency symbol (e.g. £, $, €, ₹)."""
    curr = (currency_code or "").strip().upper()
    for conf in COUNTRY_CURRENCY_REGISTRY.values():
        if conf["currency"] == curr:
            return conf["symbol"]
    return curr or ""


def get_supported_countries_list() -> List[Dict[str, Any]]:
    """Returns list of supported countries for frontend selection or API discovery."""
    return [
        {
            "code": code,
            "name": conf["name"],
            "currency": conf["currency"],
            "symbol": conf["symbol"],
            "provider": conf["provider"],
        }
        for code, conf in COUNTRY_CURRENCY_REGISTRY.items()
    ]

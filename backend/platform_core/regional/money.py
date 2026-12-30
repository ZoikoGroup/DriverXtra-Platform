"""Authoritative ISO 4217 currency precision, minor-unit math, and formatting metadata.

Supports 0-decimal (e.g. JPY, KRW), 2-decimal (e.g. INR, GBP, USD, EUR), and
3-decimal (e.g. KWD, BHD, OMR) currencies without float arithmetic or hardcoded x100 factors.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Dict, Optional, Tuple, Union


# Explicit ISO 4217 minor-unit exponents for non-2-decimal currencies
ZERO_DECIMAL_CURRENCIES = frozenset({
    'BIF', 'CLP', 'DJF', 'GNF', 'ISK', 'JPY', 'KMF', 'KRW',
    'PYG', 'RWF', 'UGX', 'VND', 'VUV', 'XAF', 'XOF', 'XPF',
})

THREE_DECIMAL_CURRENCIES = frozenset({
    'BHD', 'IQD', 'JOD', 'KWD', 'LYD', 'OMR', 'TND',
})

# Known standard 2-decimal ISO 4217 currencies (plus major global currencies)
TWO_DECIMAL_CURRENCIES = frozenset({
    'AED', 'AFN', 'ALL', 'AMD', 'ANG', 'AOA', 'ARS', 'AUD', 'AWG', 'AZN',
    'BAM', 'BBD', 'BDT', 'BGN', 'BMD', 'BND', 'BOB', 'BRL', 'BSD', 'BTN',
    'BWP', 'BYN', 'BZD', 'CAD', 'CDF', 'CHF', 'CNY', 'COP', 'CRC', 'CUP',
    'CVE', 'CZK', 'DKK', 'DOP', 'DZD', 'EGP', 'ERN', 'ETB', 'EUR', 'FJD',
    'FKP', 'GBP', 'GEL', 'GHS', 'GIP', 'GMD', 'GTQ', 'GYD', 'HKD', 'HNL',
    'HTG', 'HUF', 'IDR', 'ILS', 'INR', 'IRR', 'JMD', 'KES', 'KGS', 'KHR',
    'KYD', 'KZT', 'LAK', 'LBP', 'LKR', 'LRD', 'LSL', 'MAD', 'MDL', 'MGA',
    'MKD', 'MMK', 'MNT', 'MOP', 'MRU', 'MUR', 'MVR', 'MWK', 'MXN', 'MYR',
    'MZN', 'NAD', 'NGN', 'NIO', 'NOK', 'NPR', 'NZD', 'PAB', 'PEN', 'PGK',
    'PHP', 'PKR', 'PLN', 'QAR', 'RON', 'RSD', 'RUB', 'SAR', 'SBD', 'SCR',
    'SDG', 'SEK', 'SGD', 'SHP', 'SLE', 'SOS', 'SRD', 'SSP', 'STN', 'SYP',
    'SZL', 'THB', 'TJS', 'TMT', 'TOP', 'TRY', 'TTD', 'TWD', 'TZS', 'UAH',
    'USD', 'UYU', 'UZS', 'VES', 'WST', 'XCD', 'YER', 'ZAR', 'ZMW', 'ZWL',
})

ALL_KNOWN_ISO_CURRENCIES = ZERO_DECIMAL_CURRENCIES | TWO_DECIMAL_CURRENCIES | THREE_DECIMAL_CURRENCIES

CURRENCY_EXPONENTS: Dict[str, int] = {
    **{code: 0 for code in ZERO_DECIMAL_CURRENCIES},
    **{code: 2 for code in TWO_DECIMAL_CURRENCIES},
    **{code: 3 for code in THREE_DECIMAL_CURRENCIES},
}

CURRENCY_SYMBOLS: Dict[str, str] = {
    'INR': '₹',
    'GBP': '£',
    'USD': '$',
    'EUR': '€',
    'CAD': 'CA$',
    'AUD': 'A$',
    'AED': 'AED',
    'SGD': 'S$',
    'JPY': '¥',
    'KRW': '₩',
    'CHF': 'CHF',
    'CNY': '¥',
    'HKD': 'HK$',
    'NZD': 'NZ$',
    'KWD': 'KD',
    'BHD': 'BD',
    'OMR': 'OMR',
    'QAR': 'QAR',
    'SAR': 'SAR',
    'BRL': 'R$',
    'MXN': 'MX$',
    'ZAR': 'R',
    'TRY': '₺',
    'THB': '฿',
    'MYR': 'RM',
    'IDR': 'Rp',
    'PHP': '₱',
    'VND': '₫',
    'PLN': 'zł',
    'SEK': 'kr',
    'NOK': 'kr',
    'DKK': 'kr',
}

CURRENCY_LOCALES: Dict[str, str] = {
    'INR': 'en-IN',
    'GBP': 'en-GB',
    'USD': 'en-US',
    'EUR': 'de-DE',
    'CAD': 'en-CA',
    'AUD': 'en-AU',
    'AED': 'ar-AE',
    'SGD': 'en-SG',
    'JPY': 'ja-JP',
    'KRW': 'ko-KR',
    'KWD': 'ar-KW',
    'BHD': 'ar-BH',
    'OMR': 'ar-OM',
    'SAR': 'ar-SA',
    'CHF': 'de-CH',
    'BRL': 'pt-BR',
    'MXN': 'es-MX',
}

_ISO_CURRENCY_RE = re.compile(r'^[A-Z]{3}$')


def normalize_currency_code(currency_code: Optional[str]) -> str:
    """Normalizes currency input to an uppercase 3-letter code or returns ''."""
    if not currency_code or not isinstance(currency_code, str):
        return ''
    return currency_code.strip().upper()


def is_valid_iso_currency_code(currency_code: Optional[str]) -> bool:
    """True when currency_code is a recognized ISO 4217 code in the platform registry."""
    clean = normalize_currency_code(currency_code)
    return bool(_ISO_CURRENCY_RE.match(clean) and clean in ALL_KNOWN_ISO_CURRENCIES)


def get_currency_exponent(currency_code: Optional[str]) -> int:
    """Returns ISO 4217 decimal exponent (0, 2, or 3).

    Raises ValueError for missing or unrecognized currency codes (never silently defaults).
    """
    clean = normalize_currency_code(currency_code)
    if clean not in CURRENCY_EXPONENTS:
        raise ValueError(f"Unsupported or unrecognized ISO 4217 currency code: '{currency_code}'.")
    return CURRENCY_EXPONENTS[clean]


def get_currency_quantum(currency_code: Optional[str]) -> Decimal:
    """Returns the smallest Decimal increment for the currency (Decimal('1'), '0.01', or '0.001')."""
    exp = get_currency_exponent(currency_code)
    if exp == 0:
        return Decimal('1')
    return Decimal('1').scaleb(-exp)


def quantize_for_currency(amount: Union[Decimal, int, str], currency_code: Optional[str]) -> Decimal:
    """Quantizes a Decimal/integer/decimal-string amount to the currency's ISO 4217 scale."""
    if isinstance(amount, bool) or isinstance(amount, float):
        raise ValueError(f"Monetary amount {amount!r} must be Decimal, int, or decimal string (never float).")
    try:
        dec = amount if isinstance(amount, Decimal) else Decimal(str(amount).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid monetary amount: {amount!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary amount: {amount!r}")
    quantum = get_currency_quantum(currency_code)
    return dec.quantize(quantum, rounding=ROUND_HALF_UP)


def to_minor_units(
    amount: Union[Decimal, int, str],
    currency_code: Optional[str],
    *,
    strict: bool = False,
) -> int:
    """Converts a major-unit monetary value to exact integer minor units using the currency exponent.

    Examples:
        to_minor_units('100.50', 'GBP') -> 10050 (exponent 2)
        to_minor_units('1000', 'JPY') -> 1000 (exponent 0)
        to_minor_units('1.250', 'KWD') -> 1250 (exponent 3)
    """
    exp = get_currency_exponent(currency_code)
    if isinstance(amount, bool) or isinstance(amount, float):
        raise ValueError(f"Monetary amount {amount!r} must be Decimal, int, or decimal string (never float).")
    try:
        dec = amount if isinstance(amount, Decimal) else Decimal(str(amount).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid monetary amount: {amount!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"Non-finite monetary amount: {amount!r}")
    if strict:
        scaled = dec.scaleb(exp)
        if scaled != scaled.to_integral_value():
            raise ValueError(
                f"Amount '{amount}' exceeds precision ({exp} decimal places) for currency '{currency_code}'."
            )
        return int(scaled)
    quantized = dec.quantize(get_currency_quantum(currency_code), rounding=ROUND_HALF_UP)
    return int(quantized.scaleb(exp))


def from_minor_units(amount_minor: int, currency_code: Optional[str]) -> Decimal:
    """Converts integer minor units back to a properly scaled Decimal in major units."""
    if isinstance(amount_minor, bool) or not isinstance(amount_minor, int):
        raise ValueError(f"Minor unit amount {amount_minor!r} must be an integer.")
    exp = get_currency_exponent(currency_code)
    return Decimal(amount_minor).scaleb(-exp).quantize(get_currency_quantum(currency_code), rounding=ROUND_HALF_UP)


def to_stripe_presentment_amount(
    amount: Union[Decimal, int, str],
    currency_code: Optional[str],
) -> int:
    """Converts a major-unit amount to Stripe's smallest-unit integer per Stripe currency docs.

    - Zero-decimal currencies (JPY, KRW, ...): integer major units (amount * 1).
    - Two-decimal currencies (GBP, USD, EUR, ...): integer minor units (amount * 100).
    - Three-decimal currencies (BHD, JOD, KWD, OMR, TND): Stripe requires thousandths divisible by 10
      (0.010 minimum precision) unless explicitly passed as rounded 0-trailing integer minor units.
    """
    clean = normalize_currency_code(currency_code)
    minor = to_minor_units(amount, clean)
    exp = get_currency_exponent(clean)
    if exp == 3 and (minor % 10) != 0:
        raise ValueError(
            f"Stripe presentment for 3-decimal currency '{clean}' requires amounts rounded to the nearest 0.010."
        )
    return minor


def from_stripe_presentment_amount(amount_int: int, currency_code: Optional[str]) -> Decimal:
    """Converts a Stripe smallest-unit integer to a major-unit Decimal."""
    return from_minor_units(int(amount_int), currency_code)


def get_currency_symbol(currency_code: Optional[str]) -> str:
    """Returns canonical currency symbol or ISO code fallback."""
    clean = normalize_currency_code(currency_code)
    return CURRENCY_SYMBOLS.get(clean, clean)


def get_locale_for_currency(currency_code: Optional[str]) -> str:
    """Returns display locale tag for a currency code."""
    clean = normalize_currency_code(currency_code)
    return CURRENCY_LOCALES.get(clean, 'en-US')


class CurrencyDecimalNormalizationMixin:
    """Normalizes loaded/saved Decimal monetary fields to their row's ISO 4217 currency scale.

    Allows DB columns to safely store NUMERIC(18, 3) for 3-decimal currencies (KWD, BHD, OMR)
    while returning exact 2-decimal Decimal('10.50') or 0-decimal Decimal('15000') values
    for IN/GB/USD/JPY without changing historical Decimal string formatting.
    """

    currency_amount_fields: Tuple[str, ...] = ()

    def _resolve_row_currency_for_precision(self) -> str:
        curr = self.__dict__.get('currency', '')
        if curr:
            return str(curr).strip().upper()
        fields_cache = getattr(getattr(self, '_state', None), 'fields_cache', {}) or {}
        if 'order' in fields_cache and fields_cache['order'] is not None:
            return str(getattr(fields_cache['order'], 'currency', '') or '').strip().upper()
        if 'listing' in fields_cache and fields_cache['listing'] is not None:
            return str(getattr(fields_cache['listing'], 'currency', '') or '').strip().upper()
        if 'work_order' in fields_cache and fields_cache['work_order'] is not None:
            wo = fields_cache['work_order']
            wo_curr = getattr(wo, 'currency', '') or (
                getattr(getattr(wo, 'quotation', None), 'currency', '')
            )
            return str(wo_curr or '').strip().upper()
        return ''

    def _normalize_currency_amount_fields(self) -> None:
        curr = self._resolve_row_currency_for_precision()
        if not curr or not is_valid_iso_currency_code(curr):
            return
        for fname in self.currency_amount_fields:
            if fname in self.__dict__:
                val = self.__dict__.get(fname)
                if val is not None and not isinstance(val, bool):
                    try:
                        self.__dict__[fname] = quantize_for_currency(
                            val if isinstance(val, Decimal) else Decimal(str(val)),
                            curr,
                        )
                    except Exception:
                        pass

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._normalize_currency_amount_fields()
        return instance


class CurrencySerializerDecimalMixin:
    """Formats serializer monetary Decimal fields cleanly to the instance's ISO 4217 exponent."""

    currency_decimal_fields: Tuple[str, ...] = ()

    def to_representation(self, instance):
        data = super().to_representation(instance)
        curr = getattr(instance, 'currency', '') or ''
        if not curr and hasattr(instance, 'order') and getattr(instance, 'order_id', None):
            curr = getattr(instance.order, 'currency', '') or ''
        if not curr and hasattr(instance, 'listing') and getattr(instance, 'listing_id', None):
            curr = getattr(instance.listing, 'currency', '') or ''
        if not curr and hasattr(instance, 'work_order') and getattr(instance, 'work_order_id', None):
            wo = instance.work_order
            curr = getattr(wo, 'currency', '') or getattr(getattr(wo, 'quotation', None), 'currency', '') or ''
        curr_clean = normalize_currency_code(curr)
        if not curr_clean or not is_valid_iso_currency_code(curr_clean):
            return data
        for fname in self.currency_decimal_fields:
            val = data.get(fname)
            if val is not None and val != '':
                try:
                    data[fname] = str(quantize_for_currency(Decimal(str(val)), curr_clean))
                except Exception:
                    pass
        return data

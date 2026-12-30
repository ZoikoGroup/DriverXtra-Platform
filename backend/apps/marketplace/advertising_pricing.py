"""
Commercial pricing, duration calculation, and digital advertising tax engine for DriverXtra.

Phase 7.2:
- Supports standard fixed-duration advertising packages (7d, 14d, 30d) and custom durations (3-90d).
- All financial calculations execute strictly in integer minor units (pence/paise).
- Enforces statutory digital advertising tax regimes:
    * UK: 20% VAT on digital advertising services.
    * India: 18% GST (SAC 998365 - Advertising Services) on digital advertising.
"""

from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Any, Tuple, Optional
import datetime
from platform_core.regional.money import from_minor_units, is_valid_iso_currency_code


# =============================================================================
# APPROVED COMMERCIAL ADVERTISING PACKAGES (INR / GBP ONLY)
# =============================================================================

APPROVED_ADVERTISING_PRICING_COUNTRIES = frozenset({'GB', 'IN'})
PROVISIONAL_ADVERTISING_PRICING_COUNTRIES = frozenset({'IE', 'AU', 'SG'})

ADVERTISING_PACKAGES: Dict[str, Dict[str, Any]] = {
    'AD_PKG_7D': {
        'code': 'AD_PKG_7D',
        'name': '7 Days Starter Promotion',
        'days': 7,
        'currencies': {
            'GBP': {'price_minor': 3500, 'daily_minor': 500, 'currency': 'GBP', 'approved': True},      # £35.00 (£5.00/day)
            'INR': {'price_minor': 350000, 'daily_minor': 50000, 'currency': 'INR', 'approved': True},  # ₹3,500.00 (₹500.00/day)
        },
    },
    'AD_PKG_14D': {
        'code': 'AD_PKG_14D',
        'name': '14 Days Growth Campaign',
        'days': 14,
        'currencies': {
            'GBP': {'price_minor': 6000, 'daily_minor': 428, 'currency': 'GBP', 'approved': True},      # £60.00 (£4.28/day)
            'INR': {'price_minor': 600000, 'daily_minor': 42857, 'currency': 'INR', 'approved': True},  # ₹6,000.00 (₹428.57/day)
        },
    },
    'AD_PKG_30D': {
        'code': 'AD_PKG_30D',
        'name': '30 Days Maximum Impact',
        'days': 30,
        'currencies': {
            'GBP': {'price_minor': 11000, 'daily_minor': 366, 'currency': 'GBP', 'approved': True},     # £110.00 (£3.66/day)
            'INR': {'price_minor': 1100000, 'daily_minor': 36666, 'currency': 'INR', 'approved': True}, # ₹11,000.00 (₹366.66/day)
        },
    },
}

# Base standard daily rates for custom durations (approved baseline markets only)
BASE_DAILY_RATES_MINOR: Dict[str, int] = {
    'GBP': 500,      # £5.00 / day
    'INR': 50000,    # ₹500.00 / day
}

# =============================================================================
# PROVISIONAL PLACEHOLDER ADVERTISING PACKAGES (NOT APPROVED FOR PRODUCTION)
# Engineering placeholders ONLY for Wave 1 country readiness tracking (IE, AU, SG).
# Does NOT mark advertising_pricing_ready=True and NEVER authorizes pricing/payment.
# =============================================================================

PROVISIONAL_ADVERTISING_PACKAGES: Dict[str, Dict[str, Dict[str, Any]]] = {
    'IE': {
        'AD_PKG_7D': {'price_minor': 4000, 'daily_minor': 571, 'currency': 'EUR', 'approved': False},
        'AD_PKG_14D': {'price_minor': 7000, 'daily_minor': 500, 'currency': 'EUR', 'approved': False},
        'AD_PKG_30D': {'price_minor': 13000, 'daily_minor': 433, 'currency': 'EUR', 'approved': False},
    },
    'AU': {
        'AD_PKG_7D': {'price_minor': 6500, 'daily_minor': 928, 'currency': 'AUD', 'approved': False},
        'AD_PKG_14D': {'price_minor': 11500, 'daily_minor': 821, 'currency': 'AUD', 'approved': False},
        'AD_PKG_30D': {'price_minor': 21000, 'daily_minor': 700, 'currency': 'AUD', 'approved': False},
    },
    'SG': {
        'AD_PKG_7D': {'price_minor': 6000, 'daily_minor': 857, 'currency': 'SGD', 'approved': False},
        'AD_PKG_14D': {'price_minor': 10500, 'daily_minor': 750, 'currency': 'SGD', 'approved': False},
        'AD_PKG_30D': {'price_minor': 19000, 'daily_minor': 633, 'currency': 'SGD', 'approved': False},
    },
}

PROVISIONAL_BASE_DAILY_RATES_MINOR: Dict[str, int] = {
    'IE': 575,       # Provisional €5.75 / day (unapproved engineering placeholder)
    'AU': 950,       # Provisional A$9.50 / day (unapproved engineering placeholder)
    'SG': 875,       # Provisional S$8.75 / day (unapproved engineering placeholder)
}

# Statutory tax rates for digital advertising services
STATUTORY_ADVERTISING_TAX_RATES: Dict[str, Dict[str, Any]] = {
    'GB': {
        'tax_name': 'UK VAT',
        'rate_percent': Decimal('20.00'),
        'service_code': 'VAT-UK-DIGITAL-AD',
        'description': 'UK Value Added Tax (20%) on digital advertising placements',
    },
    'IN': {
        'tax_name': 'Indian GST',
        'rate_percent': Decimal('18.00'),
        'service_code': 'SAC-998365',
        'description': 'Goods and Services Tax (18%) under SAC 998365 (Internet Advertising Services)',
    },
}

# =============================================================================
# TAX COMPLIANCE & LEGAL ASSUMPTIONS GATEWAY
# =============================================================================
# Statutory Tax Assumptions and Jurisdictional Dependencies:
# 1. United Kingdom (GB):
#    - Service Code: VAT-UK-DIGITAL-AD (Standard rated UK VAT at 20.0%).
#    - Supply Type: Electronically Supplied Services (B2B digital advertising).
#    - Jurisdiction Dependencies: Applied to UK-established dealerships. If foreign or EU
#      advertisers purchase advertising, cross-border reverse charge rules (0% UK VAT with customer
#      VAT identifier recorded) require formal qualification and validation.
#
# 2. India (IN):
#    - Service Code: SAC-998365 (Internet Advertising Services, standard rate 18.0% GST).
#    - Component breakdown: CGST 9% + SGST 9% for intra-state supplies, or IGST 18% for inter-state supplies.
#    - Jurisdiction Dependencies: Assumes domestic supply to Indian dealerships with valid GSTIN.
#      Cross-border supply or SEZ (Special Economic Zone) zero-rating requires formal documentation.
#
# 3. Regulatory / Commercial Signoff Gate:
#    - LIVE_ADVERTISING_CHARGES_ENABLED: Default False (falls back to LIVE_ADVERTISING_PAYMENTS_ENABLED).
#    - LIVE_ADVERTISING_REFUNDS_ENABLED: Explicit Default False.
#    - In staging and development, mock and test gateway modes operate freely.
#    - Live commercial payment charges and live outbound refunds are independently controlled
#      pending formal tax counsel, accountant, and compliance approval.
def is_live_advertising_charge_authorized() -> bool:
    """
    Returns True only if live advertising charges (payment sessions/captures)
    have received formal tax and compliance approval.
    Defaults to False in standard configuration.
    """
    from django.conf import settings
    return getattr(
        settings,
        'LIVE_ADVERTISING_CHARGES_ENABLED',
        getattr(settings, 'LIVE_ADVERTISING_PAYMENTS_ENABLED', False)
    )


def is_live_advertising_refund_authorized() -> bool:
    """
    Returns True only if live advertising gateway refunds have received formal compliance approval.
    Defaults to False in standard configuration.
    """
    from django.conf import settings
    return getattr(settings, 'LIVE_ADVERTISING_REFUNDS_ENABLED', False)


def is_live_advertising_payment_authorized() -> bool:
    """
    Backwards-compatible alias for charge authorization.
    """
    return is_live_advertising_charge_authorized()



def normalize_advertising_country(country_code: Optional[str], currency: Optional[str] = None) -> str:
    """Resolves authoritative advertising country code without silently defaulting unknown inputs to GB."""
    from platform_core.regional.specs import (
        get_global_country_config,
        normalize_global_country_code,
        resolve_currency_to_default_country,
    )
    from platform_core.regional.validators import derive_country_from_jurisdiction

    if country_code is not None and str(country_code).strip():
        raw = str(country_code).strip().upper()
        # Handle ISO subdivision forms like GB-ENG or IN-MH first, then global alias normalization
        derived = derive_country_from_jurisdiction(raw) if '-' in raw else None
        norm = derived or normalize_global_country_code(raw)
        if norm and get_global_country_config(norm):
            return norm
        raise ValueError(f"Unsupported or unknown advertising country '{country_code}'.")

    if currency is not None and str(currency).strip():
        curr = str(currency).strip().upper()
        resolved = resolve_currency_to_default_country(curr)
        if resolved and get_global_country_config(resolved):
            return resolved
        raise ValueError(
            f"An authoritative advertising country_code is required for currency '{curr}'."
        )

    raise ValueError("An authoritative advertising country_code is required.")


def get_advertising_pricing_schedule(country_code: Optional[str]) -> Dict[str, Any]:
    """Resolves country-specific advertising pricing schedule & commercial approval status.

    Shared currencies (such as EUR) never imply pricing readiness across unrelated countries;
    only explicitly approved countries return `approved=True`. Provisional placeholder pricing
    always returns `approved=False` and `approval_status='PLACEHOLDER'`.
    """
    from platform_core.regional.specs import get_global_country_config, normalize_global_country_code

    code = normalize_global_country_code(country_code) if country_code else None
    spec = get_global_country_config(code) if code else None
    if not code or not spec:
        return {
            'country_code': (str(country_code or '').strip().upper() or None),
            'currency': None,
            'approved': False,
            'approval_status': 'UNCONFIGURED',
            'packages': {},
            'base_daily_rate_minor': None,
        }

    currency = spec.default_currency.value
    if code in APPROVED_ADVERTISING_PRICING_COUNTRIES:
        has_approved_pkgs = (
            currency in BASE_DAILY_RATES_MINOR
            and all(
                currency in pkg.get('currencies', {})
                and bool(pkg['currencies'][currency].get('approved', False))
                for pkg in ADVERTISING_PACKAGES.values()
            )
        )
        if has_approved_pkgs:
            return {
                'country_code': code,
                'currency': currency,
                'approved': True,
                'approval_status': 'APPROVED',
                'packages': {
                    pkg_code: pkg['currencies'][currency]
                    for pkg_code, pkg in ADVERTISING_PACKAGES.items()
                },
                'base_daily_rate_minor': BASE_DAILY_RATES_MINOR[currency],
            }

    if code in PROVISIONAL_ADVERTISING_PRICING_COUNTRIES and code in PROVISIONAL_ADVERTISING_PACKAGES:
        return {
            'country_code': code,
            'currency': currency,
            'approved': False,
            'approval_status': 'PLACEHOLDER',
            'packages': dict(PROVISIONAL_ADVERTISING_PACKAGES[code]),
            'base_daily_rate_minor': PROVISIONAL_BASE_DAILY_RATES_MINOR.get(code),
        }

    return {
        'country_code': code,
        'currency': currency,
        'approved': False,
        'approval_status': 'UNCONFIGURED',
        'packages': {},
        'base_daily_rate_minor': None,
    }


def get_advertising_country_readiness(country_code: Optional[str]) -> Dict[str, Any]:
    """Evaluates non-secret advertising pricing, tax, provider, merchant, and CountryGate readiness."""
    from platform_core.regional.specs import (
        get_country_gate_status,
        get_global_country_config,
        is_country_gate_enabled,
        normalize_global_country_code,
    )
    from platform_core.regional.choices import TaxScheme

    code = normalize_global_country_code(country_code) if country_code else None
    spec = get_global_country_config(code) if code else None
    if not spec or not code:
        return {
            'country_code': (str(country_code or '').strip().upper() or None),
            'currency': None,
            'primary_provider': None,
            'pricing_configured': False,
            'pricing_approval_status': 'UNCONFIGURED',
            'tax_configured': False,
            'provider_ready': False,
            'merchant_eligible': False,
            'tax_ready': False,
            'checkout_enabled': False,
            'live_charges_authorized': is_live_advertising_charge_authorized(),
            'advertising_ready': False,
            'blocking_reasons': [f"Country '{country_code or ''}' is not registered on the platform."],
        }

    currency = spec.default_currency.value
    payment_summary = spec.payment_config.get_payment_summary()
    tax_summary = spec.tax_config.get_tax_summary()
    primary_provider = payment_summary.get('primary_provider')
    provider_ready = bool(spec.provider_ready)
    merchant_eligible = bool(payment_summary.get('merchant_eligible', spec.provider_ready))
    tax_ready = bool(spec.tax_ready)
    pricing_info = get_advertising_pricing_schedule(code)
    pricing_configured = bool(pricing_info['approved'])
    pricing_approval_status = pricing_info['approval_status']

    statutory_tax_exists = code in STATUTORY_ADVERTISING_TAX_RATES
    adv_gate = get_country_gate_status(code, vertical='ADVERTISING', capability='BINDING_QUOTE')
    adv_gate_enabled, adv_gate_reason = is_country_gate_enabled(
        code,
        vertical='ADVERTISING',
        capability='BINDING_QUOTE',
        currency=currency,
    )

    explicit_tax_schedule = bool(
        tax_ready
        and spec.tax_config.tax_scheme != TaxScheme.NONE
        and tax_summary.get('standard_candidate_service_rate') is not None
        and adv_gate is not None
        and adv_gate.get('status') == 'ENABLED'
        and bool(adv_gate.get('tax_schedule_reference'))
    )
    tax_configured = bool(statutory_tax_exists or explicit_tax_schedule)

    blocking_reasons = []
    if not provider_ready:
        blocking_reasons.append(f"Payment provider '{primary_provider}' is not ready for {spec.name}.")
    if not merchant_eligible:
        blocking_reasons.append(f"Merchant settlement is not verified for {spec.name} ({currency}).")
    if not tax_ready or not tax_configured:
        blocking_reasons.append(f"Advertising tax schedule/configuration is missing for {spec.name}.")
    if not pricing_configured:
        if pricing_approval_status == 'PLACEHOLDER':
            blocking_reasons.append(
                f"Advertising package/daily pricing for {spec.name} ({currency}) is an unapproved engineering placeholder and awaits commercial signoff."
            )
        else:
            blocking_reasons.append(f"Advertising package/daily pricing is not configured for {spec.name} ({currency}).")
    if not adv_gate_enabled:
        blocking_reasons.append(adv_gate_reason or f"Advertising market '{code}' is not enabled by CountryGate.")

    advertising_ready = bool(
        pricing_configured
        and tax_configured
        and provider_ready
        and merchant_eligible
        and tax_ready
        and adv_gate_enabled
    )

    return {
        'country_code': code,
        'currency': currency,
        'primary_provider': primary_provider,
        'pricing_configured': pricing_configured,
        'pricing_approval_status': pricing_approval_status,
        'tax_configured': tax_configured,
        'provider_ready': provider_ready,
        'merchant_eligible': merchant_eligible,
        'tax_ready': tax_ready,
        'checkout_enabled': adv_gate_enabled,
        'live_charges_authorized': is_live_advertising_charge_authorized(),
        'advertising_ready': advertising_ready,
        'blocking_reasons': blocking_reasons,
    }


def _resolve_advertising_tax_config(country_code: str, currency: str) -> Dict[str, Any]:
    """Resolves explicit statutory or gate-approved advertising tax config; never borrows IN GST or UK VAT."""
    if country_code in STATUTORY_ADVERTISING_TAX_RATES:
        return STATUTORY_ADVERTISING_TAX_RATES[country_code]

    readiness = get_advertising_country_readiness(country_code)
    if not readiness['tax_configured'] or not readiness['tax_ready']:
        raise ValueError(
            f"Advertising tax configuration is not approved for country '{country_code}' ({currency}). "
            "Configure an approved tax schedule and CountryGate before pricing advertising."
        )

    from platform_core.regional.specs import get_country_gate_status, get_global_country_config

    spec = get_global_country_config(country_code)
    tax_summary = spec.tax_config.get_tax_summary()
    adv_gate = get_country_gate_status(country_code, vertical='ADVERTISING', capability='BINDING_QUOTE') or {}
    rate_percent = Decimal(str(tax_summary['standard_candidate_service_rate']))
    scheme = tax_summary.get('tax_scheme', 'TAX')
    return {
        'tax_name': f"{spec.name} {scheme}",
        'rate_percent': rate_percent,
        'service_code': adv_gate.get('tax_schedule_reference') or f"{scheme}-{country_code}-DIGITAL-AD",
        'description': f"{spec.name} {scheme} ({rate_percent}%) on digital advertising placements",
    }


def calculate_campaign_pricing(
    *args,
    start_date: Optional[datetime.date] = None,
    end_date: Optional[datetime.date] = None,
    currency: Optional[str] = None,
    package_code: Optional[str] = None,
    country_code: Optional[str] = None,
    target_country: Optional[str] = None,
    duration_days: Optional[int] = None,
    custom_duration_days: Optional[int] = None,
    **kwargs,
) -> Dict[str, Any]:
    """
    Calculates campaign pricing, duration, daily rate, and applicable statutory tax breakdown.
    Supports both date-range and package-code/duration parameter invocations.
    All monetary amounts are returned in integer minor units.
    """
    from platform_core.regional.specs import get_global_country_config

    # Extract positional arguments if provided
    for arg in args:
        if isinstance(arg, datetime.date):
            if start_date is None:
                start_date = arg
            elif end_date is None:
                end_date = arg
        elif isinstance(arg, str):
            if currency is None and is_valid_iso_currency_code(arg.strip().upper()):
                currency = arg.strip().upper()

    explicit_country = target_country or country_code
    req_curr = str(currency or kwargs.get('curr') or '').strip().upper()
    cntry = normalize_advertising_country(explicit_country, req_curr or None)
    spec = get_global_country_config(cntry)
    if not spec:
        raise ValueError(f"Unsupported advertising country '{cntry}'.")

    curr = req_curr or spec.default_currency.value
    if curr != spec.default_currency.value:
        raise ValueError(
            f"Advertising currency '{curr}' does not match country '{cntry}' currency '{spec.default_currency.value}'."
        )
    pricing_schedule = get_advertising_pricing_schedule(cntry)
    if not pricing_schedule['approved']:
        if pricing_schedule['approval_status'] == 'PLACEHOLDER':
            raise ValueError(
                f"Advertising pricing for '{cntry}' ({curr}) is an unapproved engineering placeholder and cannot be quoted or billed."
            )
        raise ValueError(
            f"Advertising pricing is not configured for country '{cntry}' ({curr})."
        )
    if curr not in BASE_DAILY_RATES_MINOR:
        raise ValueError(
            f"Advertising pricing is not configured for country '{cntry}' ({curr})."
        )

    # Determine duration
    if start_date is not None and end_date is not None:
        if end_date < start_date:
            raise ValueError("Campaign end_date cannot be earlier than start_date.")
        days = (end_date - start_date).days + 1
    else:
        req_days = custom_duration_days or duration_days
        if req_days is not None:
            days = int(req_days)
        elif package_code in ('7_DAYS', 'AD_PKG_7D'):
            days = 7
        elif package_code in ('14_DAYS', 'AD_PKG_14D'):
            days = 14
        elif package_code in ('30_DAYS', 'AD_PKG_30D'):
            days = 30
        else:
            days = 7

    # Validate custom duration bounds
    code_str = str(package_code or '').strip().upper()
    if code_str == 'CUSTOM' or (package_code and 'CUSTOM' in code_str) or custom_duration_days is not None:
        if days < 3 or days > 90:
            raise ValueError("Custom duration must be between 3 and 90 days.")

    # Resolve explicit country tax configuration (never fallback to GB/UK VAT for non-GB markets)
    tax_config = _resolve_advertising_tax_config(cntry, curr)
    tax_rate = tax_config['rate_percent']

    # Map package code to rate schedule
    pkg_key = None
    if code_str in ('7_DAYS', 'AD_PKG_7D'):
        pkg_key = 'AD_PKG_7D'
    elif code_str in ('14_DAYS', 'AD_PKG_14D'):
        pkg_key = 'AD_PKG_14D'
    elif code_str in ('30_DAYS', 'AD_PKG_30D'):
        pkg_key = 'AD_PKG_30D'

    if pkg_key and pkg_key in ADVERTISING_PACKAGES and ADVERTISING_PACKAGES[pkg_key]['days'] == days:
        net_minor = ADVERTISING_PACKAGES[pkg_key]['currencies'][curr]['price_minor']
    else:
        # Custom duration pricing
        if days >= 30:
            daily_rate_custom = int(BASE_DAILY_RATES_MINOR[curr] * 0.73)
        elif days >= 14:
            daily_rate_custom = int(BASE_DAILY_RATES_MINOR[curr] * 0.85)
        else:
            daily_rate_custom = BASE_DAILY_RATES_MINOR[curr]
        net_minor = daily_rate_custom * days

    # Strict integer half-up tax calculation
    tax_decimal = (Decimal(net_minor) * (tax_rate / Decimal('100.00'))).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    tax_minor = int(tax_decimal)
    total_minor = net_minor + tax_minor
    daily_rate_minor = total_minor // days if days > 0 else 0

    return {
        'package_code': package_code or f"CUSTOM_{days}D",
        'duration_days': days,
        'currency': curr,
        'country': cntry,
        'net_amount_minor': net_minor,
        'tax_amount_minor': tax_minor,
        'total_amount_minor': total_minor,
        'total_budget_minor': total_minor,
        'daily_rate_minor': daily_rate_minor,
        'tax_regime': tax_config['tax_name'],
        'tax_name': tax_config['tax_name'],
        'sac_code': '998365' if cntry == 'IN' else None,
        'service_code': tax_config['service_code'],
        'tax_rate_percent': float(tax_rate),
        'description': tax_config['description'],
        'net_amount_display': str(from_minor_units(net_minor, curr)) if is_valid_iso_currency_code(curr) else f"{net_minor / 100:.2f}",
        'tax_amount_display': str(from_minor_units(tax_minor, curr)) if is_valid_iso_currency_code(curr) else f"{tax_minor / 100:.2f}",
        'total_budget_display': str(from_minor_units(total_minor, curr)) if is_valid_iso_currency_code(curr) else f"{total_minor / 100:.2f}",
    }


def calculate_pro_rata_refund(
    campaign_total_minor: int = 0,
    start_date: Optional[datetime.date] = None,
    end_date: Optional[datetime.date] = None,
    cancellation_date: Optional[datetime.date] = None,
    total_budget_minor: Optional[int] = None,
    duration_days: Optional[int] = None,
    days_served: Optional[int] = None,
    **kwargs,
) -> int:
    """
    Calculates whole-day pro-rata refund in integer minor units when a campaign is cancelled early.
    Supports both date-based and day-count based calculations.
    """
    budget = total_budget_minor if total_budget_minor is not None else campaign_total_minor

    if duration_days is not None and days_served is not None:
        if duration_days <= 0 or days_served >= duration_days:
            return 0
        unserved_days = max(0, duration_days - days_served)
        return (budget * unserved_days) // duration_days

    if cancellation_date and start_date and end_date:
        if cancellation_date <= start_date:
            return budget
        if cancellation_date >= end_date:
            return 0
        tot_days = (end_date - start_date).days + 1
        elapsed = (cancellation_date - start_date).days
        remaining = max(0, tot_days - elapsed)
        return (budget * remaining) // tot_days if tot_days > 0 else 0

    return 0

    # Calculate proportional refund rounded half up
    refund_dec = (Decimal(campaign_total_minor) * (Decimal(remaining_days) / Decimal(total_days))).quantize(
        Decimal('1'), rounding=ROUND_HALF_UP
    )
    return int(refund_dec)

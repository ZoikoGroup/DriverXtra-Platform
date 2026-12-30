"""Authoritative global country specifications, ISO catalog, and CountryGate-aware activation registry.

Single source of truth for:
- All 13 initial priority markets (IN, GB, US, DE, FR, ES, IT, NL, IE, CA, AU, AE, SG)
  plus worldwide ISO 3166-1 alpha-2 / ISO 4217 metadata without code-level country locks.
- Currency precision (0, 2, or 3 decimal minor-unit exponents) via platform_core.regional.money.
- Baseline active markets (IN, GB) and fail-closed CountryGate activation for additional markets.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from django.db.utils import OperationalError, ProgrammingError

from .choices import CountryCode, CurrencyCode, OdometerUnit, TaxScheme
from .money import (
    get_currency_exponent,
    get_currency_symbol,
    get_locale_for_currency,
    is_valid_iso_currency_code,
)
from .payment_interface import (
    BaseRegionalPaymentConfig,
    IndiaPaymentRegionalConfig,
    InternationalStripePaymentRegionalConfig,
    UKPaymentRegionalConfig,
)
from .subdivisions import (
    INDIA_SUBDIVISIONS,
    SubdivisionSpecification,
    UK_SUBDIVISIONS,
)
from .tax_interface import (
    BaseRegionalTaxConfig,
    GenericCountryTaxConfig,
    IndiaGSTRegionalConfig,
    UKVATRegionalConfig,
)


class _DynamicCode(str):
    """String subclass exposing `.value` so dynamic ISO codes match TextChoices ergonomics."""

    @property
    def value(self) -> str:
        return str(self)


@dataclass(frozen=True)
class CountrySpecification:
    """Canonical sovereign country specification and regional defaults."""

    country_code: Any
    name: str
    default_currency: Any
    default_odometer_unit: OdometerUnit
    default_jurisdiction: str
    tax_config: BaseRegionalTaxConfig
    payment_config: BaseRegionalPaymentConfig
    subdivisions: Dict[str, SubdivisionSpecification]
    supported_currencies: Tuple[Any, ...]
    supported_odometer_units: Tuple[OdometerUnit, ...]
    currency_exponent: int = 2
    currency_symbol: str = ''
    locale: str = 'en-US'
    default_timezone: str = 'UTC'
    is_initial_priority: bool = False
    tax_ready: bool = False
    provider_ready: bool = False
    aliases: Tuple[str, ...] = field(default_factory=tuple)

    def is_valid_jurisdiction(self, jurisdiction: str) -> bool:
        """Checks if the given ISO 3166-2 code is a valid subdivision of this country."""
        if not self.subdivisions:
            clean = str(jurisdiction or '').strip().upper()
            prefix = f"{self.country_code.value}-"
            return clean.startswith(prefix) and len(clean) > len(prefix)
        return jurisdiction in self.subdivisions

    def get_subdivision(self, jurisdiction: str) -> Optional[SubdivisionSpecification]:
        """Returns the SubdivisionSpecification for a valid jurisdiction, or None."""
        return self.subdivisions.get(jurisdiction)


# Baseline sovereign markets active out of the box (unless explicitly suspended via CountryGate)
BASELINE_ACTIVE_COUNTRIES = frozenset({'IN', 'GB'})


def _build_global_priority_spec(
    *,
    code: str,
    name: str,
    currency: str,
    odometer: OdometerUnit,
    jurisdiction: str,
    timezone_name: str,
    tax_scheme: TaxScheme,
    tax_id_label: str,
    tax_components: List[str],
    domestic_methods: List[str],
    aliases: Tuple[str, ...],
    tax_inclusive: bool = True,
    candidate_rate: Optional[Decimal] = None,
    tax_ready: bool = False,
    provider_ready: bool = False,
    settlement_currency: str = 'GBP',
) -> CountrySpecification:
    return CountrySpecification(
        country_code=_DynamicCode(code),
        name=name,
        default_currency=_DynamicCode(currency),
        default_odometer_unit=odometer,
        default_jurisdiction=jurisdiction,
        tax_config=GenericCountryTaxConfig(
            tax_scheme=tax_scheme,
            tax_id_label=tax_id_label,
            tax_components=tax_components,
            standard_candidate_rate=candidate_rate,
            tax_inclusive=tax_inclusive,
            tax_ready=tax_ready,
        ),
        payment_config=InternationalStripePaymentRegionalConfig(
            currency_code=currency,
            domestic_methods=domestic_methods,
            settlement_currency=settlement_currency,
            merchant_eligible=provider_ready,
        ),
        subdivisions={},
        supported_currencies=(_DynamicCode(currency),),
        supported_odometer_units=(odometer, OdometerUnit.KM if odometer == OdometerUnit.MI else OdometerUnit.MI),
        currency_exponent=get_currency_exponent(currency),
        currency_symbol=get_currency_symbol(currency),
        locale=get_locale_for_currency(currency),
        default_timezone=timezone_name,
        is_initial_priority=True,
        tax_ready=tax_ready,
        provider_ready=provider_ready,
        aliases=aliases,
    )


# =============================================================================
# GLOBAL COUNTRY CATALOG (13 INITIAL PRIORITIES + WORLDWIDE ISO EXTENSION)
# =============================================================================

_BASELINE_IN_SPEC = CountrySpecification(
    country_code=CountryCode.IN,
    name='India',
    default_currency=CurrencyCode.INR,
    default_odometer_unit=OdometerUnit.KM,
    default_jurisdiction='IN-TG',
    tax_config=IndiaGSTRegionalConfig(),
    payment_config=IndiaPaymentRegionalConfig(),
    subdivisions=INDIA_SUBDIVISIONS,
    supported_currencies=(CurrencyCode.INR,),
    supported_odometer_units=(OdometerUnit.KM, OdometerUnit.MI),
    currency_exponent=2,
    currency_symbol='₹',
    locale='en-IN',
    default_timezone='Asia/Kolkata',
    is_initial_priority=True,
    tax_ready=True,
    provider_ready=True,
    aliases=('IN', 'IND', 'INDIA', 'BHARAT'),
)

_BASELINE_GB_SPEC = CountrySpecification(
    country_code=CountryCode.GB,
    name='United Kingdom',
    default_currency=CurrencyCode.GBP,
    default_odometer_unit=OdometerUnit.MI,
    default_jurisdiction='GB-ENG',
    tax_config=UKVATRegionalConfig(),
    payment_config=UKPaymentRegionalConfig(),
    subdivisions=UK_SUBDIVISIONS,
    supported_currencies=(CurrencyCode.GBP,),
    supported_odometer_units=(OdometerUnit.MI, OdometerUnit.KM),
    currency_exponent=2,
    currency_symbol='£',
    locale='en-GB',
    default_timezone='Europe/London',
    is_initial_priority=True,
    tax_ready=True,
    provider_ready=True,
    aliases=('GB', 'UK', 'GBR', 'UNITED KINGDOM', 'GREAT BRITAIN', 'ENGLAND', 'SCOTLAND', 'WALES', 'NORTHERN IRELAND'),
)

# Baseline active dictionary (backward compatible name)
COUNTRY_SPECIFICATIONS: Dict[str, CountrySpecification] = {
    CountryCode.IN.value: _BASELINE_IN_SPEC,
    CountryCode.GB.value: _BASELINE_GB_SPEC,
}

# Initial 13 priority markets + extensible worldwide ISO catalog
GLOBAL_COUNTRY_CATALOG: Dict[str, CountrySpecification] = {
    'IN': _BASELINE_IN_SPEC,
    'GB': _BASELINE_GB_SPEC,
    'US': _build_global_priority_spec(
        code='US', name='United States', currency='USD', odometer=OdometerUnit.MI,
        jurisdiction='US-DE', timezone_name='America/New_York',
        tax_scheme=TaxScheme.SALES_TAX, tax_id_label='EIN / Sales Tax ID',
        tax_components=['STATE_SALES_TAX'], domestic_methods=['CARDS', 'ACH_DEBIT', 'WALLETS'],
        tax_inclusive=False,
        aliases=('US', 'USA', 'UNITED STATES', 'UNITED STATES OF AMERICA', 'AMERICA'),
    ),
    'DE': _build_global_priority_spec(
        code='DE', name='Germany', currency='EUR', odometer=OdometerUnit.KM,
        jurisdiction='DE-BE', timezone_name='Europe/Berlin',
        tax_scheme=TaxScheme.VAT, tax_id_label='USt-IdNr.',
        tax_components=['VAT'], domestic_methods=['CARDS', 'SEPA_DEBIT', 'SOFORT', 'KLARNA'],
        aliases=('DE', 'DEU', 'GERMANY', 'DEUTSCHLAND'),
    ),
    'FR': _build_global_priority_spec(
        code='FR', name='France', currency='EUR', odometer=OdometerUnit.KM,
        jurisdiction='FR-IDF', timezone_name='Europe/Paris',
        tax_scheme=TaxScheme.VAT, tax_id_label='TVA Number',
        tax_components=['VAT'], domestic_methods=['CARDS', 'SEPA_DEBIT', 'CARTES_BANCAIRES'],
        aliases=('FR', 'FRA', 'FRANCE'),
    ),
    'ES': _build_global_priority_spec(
        code='ES', name='Spain', currency='EUR', odometer=OdometerUnit.KM,
        jurisdiction='ES-MD', timezone_name='Europe/Madrid',
        tax_scheme=TaxScheme.VAT, tax_id_label='NIF / IVA',
        tax_components=['VAT'], domestic_methods=['CARDS', 'SEPA_DEBIT'],
        aliases=('ES', 'ESP', 'SPAIN', 'ESPANA'),
    ),
    'IT': _build_global_priority_spec(
        code='IT', name='Italy', currency='EUR', odometer=OdometerUnit.KM,
        jurisdiction='IT-RM', timezone_name='Europe/Rome',
        tax_scheme=TaxScheme.VAT, tax_id_label='Partita IVA',
        tax_components=['VAT'], domestic_methods=['CARDS', 'SEPA_DEBIT'],
        aliases=('IT', 'ITA', 'ITALY', 'ITALIA'),
    ),
    'NL': _build_global_priority_spec(
        code='NL', name='Netherlands', currency='EUR', odometer=OdometerUnit.KM,
        jurisdiction='NL-NH', timezone_name='Europe/Amsterdam',
        tax_scheme=TaxScheme.VAT, tax_id_label='BTW Number',
        tax_components=['VAT'], domestic_methods=['CARDS', 'IDEAL', 'SEPA_DEBIT'],
        aliases=('NL', 'NLD', 'NETHERLANDS', 'HOLLAND'),
    ),
    'IE': _build_global_priority_spec(
        code='IE', name='Ireland', currency='EUR', odometer=OdometerUnit.KM,
        jurisdiction='IE-D', timezone_name='Europe/Dublin',
        tax_scheme=TaxScheme.VAT, tax_id_label='VAT Number',
        tax_components=['VAT'], domestic_methods=['CARDS', 'SEPA_DEBIT'],
        aliases=('IE', 'IRL', 'IRELAND'),
    ),
    'CA': _build_global_priority_spec(
        code='CA', name='Canada', currency='CAD', odometer=OdometerUnit.KM,
        jurisdiction='CA-ON', timezone_name='America/Toronto',
        tax_scheme=TaxScheme.SALES_TAX, tax_id_label='GST/HST Number',
        tax_components=['GST', 'PST', 'HST'], domestic_methods=['CARDS'],
        tax_inclusive=False,
        aliases=('CA', 'CAN', 'CANADA'),
    ),
    'AU': _build_global_priority_spec(
        code='AU', name='Australia', currency='AUD', odometer=OdometerUnit.KM,
        jurisdiction='AU-NSW', timezone_name='Australia/Sydney',
        tax_scheme=TaxScheme.GST, tax_id_label='ABN / GST',
        tax_components=['GST'], domestic_methods=['CARDS', 'BECS_DEBIT'],
        aliases=('AU', 'AUS', 'AUSTRALIA'),
    ),
    'AE': _build_global_priority_spec(
        code='AE', name='United Arab Emirates', currency='AED', odometer=OdometerUnit.KM,
        jurisdiction='AE-DU', timezone_name='Asia/Dubai',
        tax_scheme=TaxScheme.VAT, tax_id_label='TRN',
        tax_components=['VAT'], domestic_methods=['CARDS'],
        aliases=('AE', 'ARE', 'UAE', 'UNITED ARAB EMIRATES'),
    ),
    'SG': _build_global_priority_spec(
        code='SG', name='Singapore', currency='SGD', odometer=OdometerUnit.KM,
        jurisdiction='SG-01', timezone_name='Asia/Singapore',
        tax_scheme=TaxScheme.GST, tax_id_label='GST Registration No.',
        tax_components=['GST'], domestic_methods=['CARDS', 'PAYNOW'],
        aliases=('SG', 'SGP', 'SINGAPORE'),
    ),
}

# Worldwide ISO 3166-1 alpha-2 country extensions (non-priority configured for discovery/formatting)
_EXTRA_WORLD_COUNTRIES: Tuple[Tuple[str, str, str, OdometerUnit, str, Tuple[str, ...]], ...] = (
    ('AT', 'Austria', 'EUR', OdometerUnit.KM, 'Europe/Vienna', ('AT', 'AUT', 'AUSTRIA')),
    ('BE', 'Belgium', 'EUR', OdometerUnit.KM, 'Europe/Brussels', ('BE', 'BEL', 'BELGIUM')),
    ('BH', 'Bahrain', 'BHD', OdometerUnit.KM, 'Asia/Bahrain', ('BH', 'BHR', 'BAHRAIN')),
    ('BR', 'Brazil', 'BRL', OdometerUnit.KM, 'America/Sao_Paulo', ('BR', 'BRA', 'BRAZIL')),
    ('CH', 'Switzerland', 'CHF', OdometerUnit.KM, 'Europe/Zurich', ('CH', 'CHE', 'SWITZERLAND')),
    ('CL', 'Chile', 'CLP', OdometerUnit.KM, 'America/Santiago', ('CL', 'CHL', 'CHILE')),
    ('CN', 'China', 'CNY', OdometerUnit.KM, 'Asia/Shanghai', ('CN', 'CHN', 'CHINA')),
    ('DK', 'Denmark', 'DKK', OdometerUnit.KM, 'Europe/Copenhagen', ('DK', 'DNK', 'DENMARK')),
    ('FI', 'Finland', 'EUR', OdometerUnit.KM, 'Europe/Helsinki', ('FI', 'FIN', 'FINLAND')),
    ('GR', 'Greece', 'EUR', OdometerUnit.KM, 'Europe/Athens', ('GR', 'GRC', 'GREECE')),
    ('HK', 'Hong Kong', 'HKD', OdometerUnit.KM, 'Asia/Hong_Kong', ('HK', 'HKG', 'HONG KONG')),
    ('ID', 'Indonesia', 'IDR', OdometerUnit.KM, 'Asia/Jakarta', ('ID', 'IDN', 'INDONESIA')),
    ('IS', 'Iceland', 'ISK', OdometerUnit.KM, 'Atlantic/Reykjavik', ('IS', 'ISL', 'ICELAND')),
    ('JO', 'Jordan', 'JOD', OdometerUnit.KM, 'Asia/Amman', ('JO', 'JOR', 'JORDAN')),
    ('JP', 'Japan', 'JPY', OdometerUnit.KM, 'Asia/Tokyo', ('JP', 'JPN', 'JAPAN')),
    ('KE', 'Kenya', 'KES', OdometerUnit.KM, 'Africa/Nairobi', ('KE', 'KEN', 'KENYA')),
    ('KR', 'South Korea', 'KRW', OdometerUnit.KM, 'Asia/Seoul', ('KR', 'KOR', 'SOUTH KOREA', 'KOREA')),
    ('KW', 'Kuwait', 'KWD', OdometerUnit.KM, 'Asia/Kuwait', ('KW', 'KWT', 'KUWAIT')),
    ('MX', 'Mexico', 'MXN', OdometerUnit.KM, 'America/Mexico_City', ('MX', 'MEX', 'MEXICO')),
    ('MY', 'Malaysia', 'MYR', OdometerUnit.KM, 'Asia/Kuala_Lumpur', ('MY', 'MYS', 'MALAYSIA')),
    ('NG', 'Nigeria', 'NGN', OdometerUnit.KM, 'Africa/Lagos', ('NG', 'NGA', 'NIGERIA')),
    ('NO', 'Norway', 'NOK', OdometerUnit.KM, 'Europe/Oslo', ('NO', 'NOR', 'NORWAY')),
    ('NZ', 'New Zealand', 'NZD', OdometerUnit.KM, 'Pacific/Auckland', ('NZ', 'NZL', 'NEW ZEALAND')),
    ('OM', 'Oman', 'OMR', OdometerUnit.KM, 'Asia/Muscat', ('OM', 'OMN', 'OMAN')),
    ('PH', 'Philippines', 'PHP', OdometerUnit.KM, 'Asia/Manila', ('PH', 'PHL', 'PHILIPPINES')),
    ('PL', 'Poland', 'PLN', OdometerUnit.KM, 'Europe/Warsaw', ('PL', 'POL', 'POLAND')),
    ('PT', 'Portugal', 'EUR', OdometerUnit.KM, 'Europe/Lisbon', ('PT', 'PRT', 'PORTUGAL')),
    ('QA', 'Qatar', 'QAR', OdometerUnit.KM, 'Asia/Qatar', ('QA', 'QAT', 'QATAR')),
    ('SA', 'Saudi Arabia', 'SAR', OdometerUnit.KM, 'Asia/Riyadh', ('SA', 'SAU', 'SAUDI ARABIA')),
    ('SE', 'Sweden', 'SEK', OdometerUnit.KM, 'Europe/Stockholm', ('SE', 'SWE', 'SWEDEN')),
    ('TH', 'Thailand', 'THB', OdometerUnit.KM, 'Asia/Bangkok', ('TH', 'THA', 'THAILAND')),
    ('TN', 'Tunisia', 'TND', OdometerUnit.KM, 'Africa/Tunis', ('TN', 'TUN', 'TUNISIA')),
    ('TR', 'Turkey', 'TRY', OdometerUnit.KM, 'Europe/Istanbul', ('TR', 'TUR', 'TURKEY', 'TURKIYE')),
    ('TW', 'Taiwan', 'TWD', OdometerUnit.KM, 'Asia/Taipei', ('TW', 'TWN', 'TAIWAN')),
    ('VN', 'Vietnam', 'VND', OdometerUnit.KM, 'Asia/Ho_Chi_Minh', ('VN', 'VNM', 'VIETNAM')),
    ('ZA', 'South Africa', 'ZAR', OdometerUnit.KM, 'Africa/Johannesburg', ('ZA', 'ZAF', 'SOUTH AFRICA')),
)

for _code, _name, _curr, _odo, _tz, _aliases in _EXTRA_WORLD_COUNTRIES:
    if _code not in GLOBAL_COUNTRY_CATALOG and is_valid_iso_currency_code(_curr):
        GLOBAL_COUNTRY_CATALOG[_code] = CountrySpecification(
            country_code=_DynamicCode(_code),
            name=_name,
            default_currency=_DynamicCode(_curr),
            default_odometer_unit=_odo,
            default_jurisdiction=f"{_code}-01",
            tax_config=GenericCountryTaxConfig(
                tax_scheme=TaxScheme.NONE,
                tax_id_label='Tax ID',
                tax_components=[],
                standard_candidate_rate=None,
                tax_inclusive=True,
                tax_ready=False,
            ),
            payment_config=InternationalStripePaymentRegionalConfig(
                currency_code=_curr,
                domestic_methods=['CARDS'],
                merchant_eligible=False,
            ),
            subdivisions={},
            supported_currencies=(_DynamicCode(_curr),),
            supported_odometer_units=(_odo, OdometerUnit.KM if _odo == OdometerUnit.MI else OdometerUnit.MI),
            currency_exponent=get_currency_exponent(_curr),
            currency_symbol=get_currency_symbol(_curr),
            locale=get_locale_for_currency(_curr),
            default_timezone=_tz,
            is_initial_priority=False,
            tax_ready=False,
            provider_ready=False,
            aliases=_aliases,
        )


_GLOBAL_ALIAS_MAP: Dict[str, str] = {}
for _iso_code, _spec in GLOBAL_COUNTRY_CATALOG.items():
    _GLOBAL_ALIAS_MAP[_iso_code] = _iso_code
    _GLOBAL_ALIAS_MAP[_spec.name.strip().upper()] = _iso_code
    for _alias in _spec.aliases:
        _GLOBAL_ALIAS_MAP[_alias.strip().upper()] = _iso_code


# =============================================================================
# DYNAMIC COUNTRYGATE RESOLUTION & PUBLIC ACCESSORS
# =============================================================================

def normalize_global_country_code(country_code: Optional[str]) -> Optional[str]:
    """Resolves any country code or known alias in GLOBAL_COUNTRY_CATALOG to ISO-3166 alpha-2."""
    if not country_code or not isinstance(country_code, str):
        return None
    clean = country_code.strip().upper()
    if not clean:
        return None
    return _GLOBAL_ALIAS_MAP.get(clean, clean)


def get_global_country_config(country_code: Optional[str]) -> Optional[CountrySpecification]:
    """Returns global regional metadata for any configured country (active or dormant)."""
    clean = normalize_global_country_code(country_code)
    if not clean:
        return None
    return GLOBAL_COUNTRY_CATALOG.get(clean)


def is_known_global_country(country_code: Optional[str]) -> bool:
    """True if country_code is configured in GLOBAL_COUNTRY_CATALOG."""
    return get_global_country_config(country_code) is not None


def resolve_currency_to_default_country(currency_code: Optional[str]) -> Optional[str]:
    """Maps unambiguous single-country currencies (e.g. INR->IN, GBP->GB) without guessing EUR."""
    clean = (currency_code or '').strip().upper()
    if not clean:
        return None
    matches = [
        code for code, spec in GLOBAL_COUNTRY_CATALOG.items()
        if spec.default_currency.value == clean
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def get_country_gate_status(
    country_code: str,
    *,
    vertical: Optional[str] = None,
    capability: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Queries apps.commercial.models.CountryGate if database access is available.

    Returns dict {status, allowed_currencies, tax_schedule_reference} or None if no gate row exists
    (or if called without an active DB session in pure unit tests).
    """
    clean = normalize_global_country_code(country_code)
    if not clean:
        return None
    try:
        from apps.commercial.models import CountryGate

        qs = CountryGate.objects.filter(country_code=clean)
        if vertical:
            qs = qs.filter(vertical=vertical)
        if capability:
            qs = qs.filter(capability=capability)
        gates = list(qs.order_by('-version', '-updated_at'))
        if not gates:
            return None

        enabled_gate = next((g for g in gates if g.status == 'ENABLED'), None)
        chosen = enabled_gate or gates[0]
        return {
            'status': chosen.status,
            'allowed_currencies': list(chosen.allowed_currencies or []),
            'tax_schedule_reference': chosen.tax_schedule_reference or '',
            'vertical': chosen.vertical,
            'capability': chosen.capability,
        }
    except (OperationalError, ProgrammingError, RuntimeError):
        return None
    except Exception:
        return None


def is_country_gate_enabled(
    country_code: Optional[str],
    *,
    vertical: Optional[str] = None,
    capability: Optional[str] = None,
    currency: Optional[str] = None,
) -> Tuple[bool, Optional[str]]:
    """Checks whether a country is enabled for transactions via baseline or CountryGate.

    - If a CountryGate record exists in DB for that scope, its status is authoritative
      (ENABLED opens; SUSPENDED/WITHDRAWN/DESIGNED closes).
    - If no CountryGate record exists: only BASELINE_ACTIVE_COUNTRIES (IN, GB) are enabled.
    """
    clean = normalize_global_country_code(country_code)
    if not clean or clean not in GLOBAL_COUNTRY_CATALOG:
        return False, f"Country '{country_code}' is not configured on the platform."

    gate = get_country_gate_status(clean, vertical=vertical, capability=capability)
    if gate is None and (vertical or capability):
        # Also check any gate for this country if vertical-specific gate wasn't seeded separately
        gate = get_country_gate_status(clean)

    req_curr = (currency or '').strip().upper()
    if gate is not None:
        if gate['status'] != 'ENABLED':
            return False, f"Market '{clean}' is currently closed by CountryGate ({gate['status']})."
        if req_curr and gate['allowed_currencies'] and req_curr not in [c.upper() for c in gate['allowed_currencies']]:
            return False, f"Currency '{req_curr}' is not in CountryGate allowed_currencies for '{clean}'."
        return True, None

    if clean in BASELINE_ACTIVE_COUNTRIES:
        spec = GLOBAL_COUNTRY_CATALOG[clean]
        if req_curr and req_curr != spec.default_currency.value:
            return False, f"Currency '{req_curr}' is not enabled for '{clean}'."
        return True, None

    return False, f"Market '{clean}' is configured in the global registry but not yet enabled for checkout."


def is_supported_country(country_code: Optional[str]) -> bool:
    """True if country_code is currently active (baseline IN/GB or CountryGate ENABLED)."""
    if not country_code:
        return False
    clean = normalize_global_country_code(country_code)
    if not clean or clean not in GLOBAL_COUNTRY_CATALOG:
        return False
    ok, _ = is_country_gate_enabled(clean)
    return ok


def get_supported_country_codes() -> List[str]:
    """Returns active country codes (baseline IN/GB unless suspended, plus any CountryGate ENABLED)."""
    active: List[str] = []
    for code in GLOBAL_COUNTRY_CATALOG.keys():
        if code in BASELINE_ACTIVE_COUNTRIES:
            ok, _ = is_country_gate_enabled(code)
            if ok:
                active.append(code)
        else:
            gate = get_country_gate_status(code)
            if gate is not None and gate['status'] == 'ENABLED':
                active.append(code)
    return active


def get_supported_currencies() -> List[str]:
    """Returns sorted distinct ISO-4217 currencies enabled by active markets / CountryGates."""
    currencies = set()
    for code in get_supported_country_codes():
        spec = GLOBAL_COUNTRY_CATALOG.get(code)
        if spec:
            currencies.add(spec.default_currency.value)
        gate = get_country_gate_status(code)
        if gate and gate.get('status') == 'ENABLED' and gate.get('allowed_currencies'):
            for c in gate['allowed_currencies']:
                clean = str(c or '').strip().upper()
                if clean:
                    currencies.add(clean)
    return sorted(currencies)


def get_country_spec(country_code: str) -> CountrySpecification:
    """Retrieves authoritative CountrySpecification for an active market or raises KeyError."""
    clean = normalize_global_country_code(country_code)
    if not clean or not is_supported_country(clean):
        supported = ', '.join(get_supported_country_codes())
        raise KeyError(
            f"Unsupported country code '{country_code}'. Supported countries are: {supported}."
        )
    return GLOBAL_COUNTRY_CATALOG[clean]


def get_default_currency_for_country(country_code: str) -> str:
    """Authoritative mapping: active country code to default currency (e.g. IN -> INR, GB -> GBP)."""
    spec = get_country_spec(country_code)
    return spec.default_currency.value


def get_default_odometer_unit_for_country(country_code: str) -> str:
    """Authoritative mapping: active country code to default odometer unit (e.g. IN -> km, GB -> mi)."""
    spec = get_country_spec(country_code)
    return spec.default_odometer_unit.value


def get_default_jurisdiction_for_country(country_code: str) -> str:
    """Authoritative mapping: active country code to default jurisdiction."""
    spec = get_country_spec(country_code)
    return spec.default_jurisdiction


def resolve_organisation_currency(
    organisation,
    explicit_currency: Optional[str] = None,
    fallback_currency: Optional[str] = None,
) -> Optional[str]:
    """Resolves transaction currency from explicit input or authoritative organisation country."""
    if explicit_currency and str(explicit_currency).strip():
        return str(explicit_currency).strip().upper()
    if organisation is not None:
        country = getattr(organisation, 'country', None)
        if not country and getattr(organisation, 'jurisdiction', None):
            from .validators import derive_country_from_jurisdiction

            country = derive_country_from_jurisdiction(organisation.jurisdiction)
        if country:
            if is_supported_country(country):
                return get_default_currency_for_country(country)
            meta = get_global_country_config(country)
            if meta:
                return meta.default_currency.value
    if fallback_currency and str(fallback_currency).strip():
        return str(fallback_currency).strip().upper()
    return None

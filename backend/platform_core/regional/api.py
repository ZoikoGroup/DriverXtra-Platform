"""API views and serializers for DriverXtra global regional configuration & IP suggestion."""

from django.conf import settings
from rest_framework import permissions, status, views
from rest_framework.response import Response

from common.permissions import IsPlatformStaff

from .geo import resolve_ip_country_suggestion
from .specs import (
    GLOBAL_COUNTRY_CATALOG,
    get_country_spec,
    get_global_country_config,
    get_supported_country_codes,
    is_supported_country,
)


def _serialize_country_spec(spec, *, active_override: bool = False) -> dict:
    payment_summary = spec.payment_config.get_payment_summary()
    tax_summary = spec.tax_config.get_tax_summary()
    code = spec.country_code.value
    enabled = active_override or is_supported_country(code)
    return {
        'country_code': code,
        'name': spec.name,
        'default_currency': spec.default_currency.value,
        'currency_exponent': spec.currency_exponent,
        'currency_symbol': spec.currency_symbol,
        'locale': spec.locale,
        'default_timezone': spec.default_timezone,
        'default_odometer_unit': spec.default_odometer_unit.value,
        'default_jurisdiction': spec.default_jurisdiction,
        'supported_currencies': [c.value for c in spec.supported_currencies],
        'supported_odometer_units': [u.value for u in spec.supported_odometer_units],
        'tax_config': tax_summary,
        'payment_config': payment_summary,
        'checkout_enabled': enabled,
        'tax_ready': spec.tax_ready,
        'provider_ready': spec.provider_ready,
        'is_initial_priority': spec.is_initial_priority,
        'subdivisions': [
            {
                'code': sub.code,
                'name': sub.name,
                'country_code': sub.country_code,
                'gst_state_code': sub.gst_state_code,
                'gst_state_name': sub.gst_state_name,
            }
            for sub in spec.subdivisions.values()
        ],
    }


class RegionalConfigListView(views.APIView):
    """Authoritative platform regional configuration discovery endpoint.

    GET /api/v1/regions/
    Exposes active checkout-enabled countries (`supported_countries`), initial priority markets
    (`priority_countries`), and the full global ISO catalog (`global_countries`) for manual
    country/currency selection and display formatting.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        supported_data = [
            _serialize_country_spec(get_country_spec(code), active_override=True)
            for code in get_supported_country_codes()
        ]
        priority_data = [
            _serialize_country_spec(spec)
            for spec in GLOBAL_COUNTRY_CATALOG.values()
            if spec.is_initial_priority
        ]
        global_data = [
            _serialize_country_spec(spec)
            for spec in GLOBAL_COUNTRY_CATALOG.values()
        ]
        raw_rates = getattr(settings, 'CURRENCY_EXCHANGE_RATES', None) or {}
        exchange_rates: dict[str, dict[str, str]] = {}
        if isinstance(raw_rates, dict):
            for key, val in raw_rates.items():
                if isinstance(val, dict):
                    src = str(key).strip().upper()
                    bucket = exchange_rates.setdefault(src, {})
                    for dst_k, rate in val.items():
                        bucket[str(dst_k).strip().upper()] = str(rate)
                elif isinstance(key, (tuple, list)) and len(key) == 2:
                    src = str(key[0]).strip().upper()
                    dst = str(key[1]).strip().upper()
                    exchange_rates.setdefault(src, {})[dst] = str(val)
                elif isinstance(key, str) and ('_' in key or '/' in key):
                    sep = '_' if '_' in key else '/'
                    parts = key.split(sep, 1)
                    if len(parts) == 2:
                        src = parts[0].strip().upper()
                        dst = parts[1].strip().upper()
                        exchange_rates.setdefault(src, {})[dst] = str(val)
        return Response(
            {
                'supported_countries': supported_data,
                'priority_countries': priority_data,
                'global_countries': global_data,
                'exchange_rates': exchange_rates,
            },
            status=status.HTTP_200_OK,
        )


class RegionalDetectView(views.APIView):
    """Non-authoritative IP country suggestion and current user preference endpoint.

    GET /api/v1/regions/detect/
    Uses trusted proxy/CDN IP headers (or optional GeoIP provider) strictly to suggest an
    initial country/currency. Never defaults missing IP data to INR or GBP, and never
    overrides checkout delivery-country validation.
    """

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        suggestion = resolve_ip_country_suggestion(request)

        user_pref_country = None
        user_pref_currency = None
        persisted_ip_country = None
        user = getattr(request, 'user', None)
        suggested_c = (suggestion.get('suggested_country') or '').strip().upper()
        if user and getattr(user, 'is_authenticated', False):
            pref_c = (getattr(user, 'preferred_country', '') or '').strip().upper()
            pref_curr = (getattr(user, 'preferred_currency', '') or '').strip().upper()
            if pref_c:
                user_pref_country = pref_c
                spec = get_global_country_config(pref_c)
                user_pref_currency = pref_curr or (spec.default_currency.value if spec else None)
            existing_ip_c = (getattr(user, 'ip_suggested_country', '') or '').strip().upper()
            if suggested_c and suggested_c != existing_ip_c:
                try:
                    user.ip_suggested_country = suggested_c
                    user.save(update_fields=['ip_suggested_country'])
                    persisted_ip_country = suggested_c
                except Exception:
                    persisted_ip_country = suggested_c or existing_ip_c or None
            else:
                persisted_ip_country = existing_ip_c or None

        effective_country = user_pref_country or suggestion.get('suggested_country')
        effective_spec = get_global_country_config(effective_country) if effective_country else None

        return Response(
            {
                'suggested_country': suggestion.get('suggested_country'),
                'suggested_currency': suggestion.get('suggested_currency'),
                'detection_source': suggestion.get('source'),
                'ip_suggested_country': persisted_ip_country if (user and getattr(user, 'is_authenticated', False)) else (suggested_c or None),
                'preferred_country': user_pref_country,
                'preferred_currency': user_pref_currency,
                'resolved_country': effective_country,
                'resolved_currency': (
                    user_pref_currency
                    or (effective_spec.default_currency.value if effective_spec else None)
                ),
                'currency_exponent': effective_spec.currency_exponent if effective_spec else None,
                'checkout_enabled': is_supported_country(effective_country) if effective_country else False,
            },
            status=status.HTTP_200_OK,
        )


class AdminRegionalReadinessView(views.APIView):
    """Non-secret administrative readiness view across all registered countries and payment gateways.

    GET /api/v1/regions/admin/readiness/
    """

    permission_classes = [IsPlatformStaff]

    def get(self, request):
        from apps.commercial.choices import GateStatusChoices
        from apps.commercial.models import CountryGate
        from apps.commercial.services.gates import evaluate_country_gate_readiness
        from apps.marketplace.advertising_pricing import (
            get_advertising_country_readiness,
            is_live_advertising_charge_authorized,
        )
        from apps.marketplace.payments.service import PaymentService

        payment_report = PaymentService.get_payment_readiness_report()
        gates_by_country = {}
        for gate in CountryGate.objects.all().order_by('country_code', 'vertical', 'capability'):
            gates_by_country.setdefault(gate.country_code.upper(), []).append({
                'id': str(gate.id),
                'vertical': gate.vertical,
                'capability': gate.capability,
                'status': gate.status,
                'version': gate.version,
                'allowed_currencies': list(gate.allowed_currencies or []),
                'tax_schedule_reference': gate.tax_schedule_reference,
                'is_open': gate.is_open,
                'is_regulated': gate.is_regulated,
            })

        from apps.marketplace.payments.stripe_provider import StripePaymentProvider

        stripe_provider = StripePaymentProvider()
        countries = []
        for code, spec in GLOBAL_COUNTRY_CATALOG.items():
            country_gates = gates_by_country.get(code, [])
            checkout_enabled = is_supported_country(code)
            has_open_gate = any(g['status'] == GateStatusChoices.ENABLED for g in country_gates)
            if has_open_gate:
                gate_status = GateStatusChoices.ENABLED
            elif country_gates:
                gate_status = country_gates[0]['status']
            elif checkout_enabled:
                gate_status = 'BASELINE_ACTIVE'
            else:
                gate_status = 'NOT_CONFIGURED'

            gate_readiness = evaluate_country_gate_readiness(
                code,
                allowed_currencies=[spec.default_currency.value],
                require_gate_fields=False,
            )
            adv_readiness = get_advertising_country_readiness(code)
            tax_summary = spec.tax_config.get_tax_summary()
            payment_summary = spec.payment_config.get_payment_summary()
            configured_methods = list(payment_summary.get('domestic_methods') or [])

            if gate_readiness['primary_provider'] == 'STRIPE':
                pm_caps = stripe_provider.get_account_capabilities(code, spec.default_currency.value)
                verified_methods = list(pm_caps.get('verified_enabled_methods') or [])
                unverified_methods = list(pm_caps.get('unverified_configured_methods') or [])
            else:
                verified_methods = list(configured_methods) if gate_readiness['merchant_eligible'] else []
                unverified_methods = [] if verified_methods else list(configured_methods)

            blocking = list(gate_readiness.get('blocking_reasons') or [])
            for r in adv_readiness.get('blocking_reasons') or []:
                if r not in blocking:
                    blocking.append(r)

            countries.append({
                'country_code': code,
                'name': spec.name,
                'currency': spec.default_currency.value,
                'currency_symbol': spec.currency_symbol,
                'currency_exponent': spec.currency_exponent,
                'primary_provider': gate_readiness['primary_provider'],
                'supported_methods': configured_methods,
                'verified_payment_methods': verified_methods,
                'unverified_payment_methods': unverified_methods,
                'provider_ready': gate_readiness['provider_ready'],
                'merchant_eligible': gate_readiness['merchant_eligible'],
                'tax_ready': gate_readiness['tax_ready'],
                'tax_configured': gate_readiness['tax_configured'],
                'tax_scheme': tax_summary.get('tax_scheme'),
                'tax_id_label': tax_summary.get('tax_id_label'),
                'tax_inclusive': bool(tax_summary.get('tax_inclusive', True)),
                'payment_methods_configured': gate_readiness['payment_methods_configured'],
                'advertising_pricing_ready': adv_readiness['pricing_configured'],
                'advertising_pricing_status': adv_readiness['pricing_approval_status'],
                'advertising_tax_ready': adv_readiness['tax_configured'],
                'advertising_ready': adv_readiness['advertising_ready'],
                'advertising_blocking_reasons': adv_readiness['blocking_reasons'],
                'country_gate_status': gate_status,
                'gates': country_gates,
                'checkout_enabled': checkout_enabled,
                'live_activation_ready': bool(
                    gate_readiness['can_enable']
                    and checkout_enabled
                    and adv_readiness['advertising_ready']
                ),
                'blocking_reasons': blocking,
            })

        return Response(
            {
                'summary': {
                    'total_countries': len(countries),
                    'enabled_checkout_count': sum(1 for c in countries if c['checkout_enabled']),
                    'advertising_ready_count': sum(1 for c in countries if c['advertising_ready']),
                    'live_activation_ready_count': sum(1 for c in countries if c['live_activation_ready']),
                    'live_advertising_charges_enabled': is_live_advertising_charge_authorized(),
                },
                'providers': payment_report['providers'],
                'countries': countries,
            },
            status=status.HTTP_200_OK,
        )

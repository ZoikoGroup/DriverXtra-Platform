"""Configured international country tax regime (never invents rates or leaks GST/VAT)."""

from decimal import Decimal
from typing import List, Optional, Tuple

from platform_core.regional.specs import get_country_gate_status, get_global_country_config
from platform_core.tax.choices import (
    ClassificationGovernanceStatus,
    DocumentType,
    SupplierRegistrationState,
    TaxCategory,
    TaxScheme,
    TaxType,
)
from platform_core.tax.exceptions import TaxEngineError
from platform_core.tax.models_data import (
    TaxCalculationResult,
    TaxComponentBreakdown,
    TaxLineInput,
    TaxLineResult,
    TaxTransactionContext,
)
from platform_core.tax.regimes.base import BaseTaxRegime, quantize_currency


class ConfiguredCountryTaxRegime(BaseTaxRegime):
    """Data-driven international tax strategy for CountryGate-enabled markets outside IN/GB.

    Strict safeguards:
    - Never applies Indian GST or UK VAT calculations or thresholds.
    - Never invents statutory tax rates when no signed tax schedule is configured.
    - Uses explicit minor-unit currency quantization (0, 2, or 3 decimals) from ISO 4217 rules.
    """

    def __init__(self, country_code: str, gate_info: Optional[dict] = None):
        self.country_code = (country_code or '').strip().upper()
        self.gate_info = gate_info

    def _resolve_tax_scheme(self) -> TaxScheme:
        spec = get_global_country_config(self.country_code)
        if not spec:
            return TaxScheme.NONE
        raw = getattr(spec.tax_config.tax_scheme, 'value', str(spec.tax_config.tax_scheme))
        try:
            return TaxScheme(raw)
        except ValueError:
            return TaxScheme.OTHER

    def calculate_tax(
        self,
        context: TaxTransactionContext,
        lines: List[TaxLineInput],
        discount_amount: Decimal = Decimal('0.00'),
    ) -> TaxCalculationResult:
        if not lines:
            raise TaxEngineError("At least one line item is required for tax calculation.")

        spec = get_global_country_config(self.country_code)
        if not spec:
            raise TaxEngineError(f"Unrecognized country '{self.country_code}' for tax calculation.")

        currency = (context.currency or spec.default_currency.value).strip().upper()
        tax_scheme = self._resolve_tax_scheme()
        gate_info = self.gate_info if self.gate_info is not None else get_country_gate_status(self.country_code)
        tax_schedule_ref = (gate_info or {}).get('tax_schedule_reference', '') if gate_info else ''

        tax_ready = bool(getattr(spec, 'tax_ready', False) and tax_schedule_ref)
        tax_summary = spec.tax_config.get_tax_summary()
        raw_schedule_rate = tax_summary.get('standard_candidate_service_rate')
        schedule_rate = (
            Decimal(str(raw_schedule_rate)).quantize(Decimal('0.01'))
            if raw_schedule_rate is not None
            else None
        )

        def _effective_line_rate(line_item: TaxLineInput) -> Optional[Decimal]:
            if getattr(line_item, 'is_disbursement', False):
                return Decimal('0.00')
            if line_item.candidate_rate is not None:
                return Decimal(str(line_item.candidate_rate)).quantize(Decimal('0.01'))
            return schedule_rate

        def _allocate_line_nets(line_rates: List[Decimal]) -> Tuple[List[Decimal], Decimal]:
            raw_amounts = [quantize_currency(l.taxable_amount, currency) for l in lines]
            pre_nets: List[Decimal] = []
            for l_item, raw_amt, eff_rate in zip(lines, raw_amounts, line_rates):
                if (
                    not getattr(l_item, 'is_disbursement', False)
                    and getattr(l_item, 'is_tax_inclusive', False)
                    and eff_rate > Decimal('0.00')
                ):
                    divisor = Decimal('1.00') + (eff_rate / Decimal('100.00'))
                    pre_nets.append(quantize_currency(raw_amt / divisor, currency))
                else:
                    pre_nets.append(raw_amt)

            gross_net = quantize_currency(sum(pre_nets, Decimal('0.00')), currency)
            clean_discount = max(Decimal('0.00'), quantize_currency(discount_amount, currency))
            target_net = max(Decimal('0.00'), quantize_currency(gross_net - clean_discount, currency))
            if clean_discount <= Decimal('0.00') or gross_net <= Decimal('0.00'):
                return pre_nets, gross_net

            ratio = target_net / gross_net
            allocated = [quantize_currency(pn * ratio, currency) for pn in pre_nets]
            residual = quantize_currency(target_net - sum(allocated, Decimal('0.00')), currency)
            if residual != Decimal('0.00'):
                pos_indices = [idx for idx, pn in enumerate(pre_nets) if pn > Decimal('0.00')]
                if pos_indices:
                    target_idx = max(pos_indices, key=lambda idx: pre_nets[idx])
                    allocated[target_idx] = max(
                        Decimal('0.00'),
                        quantize_currency(allocated[target_idx] + residual, currency),
                    )
            final_net = quantize_currency(sum(allocated, Decimal('0.00')), currency)
            return allocated, final_net

        # Fail closed when tax collection is requested for a country without a verified tax schedule
        if context.can_collect_tax and not tax_ready:
            neutral_rates = [_effective_line_rate(l) or Decimal('0.00') for l in lines]
            adj_nets, total_taxable = _allocate_line_nets(neutral_rates)
            blocked_lines = [
                TaxLineResult(
                    line_id=l.line_id,
                    item_type=l.item_type,
                    description=l.description,
                    classification_code=l.classification_code or '',
                    governance_status=ClassificationGovernanceStatus.UNRESOLVED_LEGAL_QUESTION,
                    statutory_category=TaxCategory.EXEMPT,
                    legal_citation=f"{self.country_code}: tax schedule verification pending",
                    taxable_amount=adj_net,
                    tax_rate=Decimal('0.00'),
                    tax_amount=Decimal('0.00'),
                    total_amount=adj_net,
                    components=TaxComponentBreakdown(),
                )
                for l, adj_net in zip(lines, adj_nets)
            ]
            return TaxCalculationResult(
                document_type=DocumentType.BLOCKED,
                tax_scheme=tax_scheme,
                tax_type=TaxType.BLOCKED,
                place_of_supply=context.delivery_jurisdiction or context.supplier_jurisdiction,
                legal_place_of_supply_basis=f"{self.country_code} market awaits signed tax schedule",
                supplier_jurisdiction=context.supplier_jurisdiction,
                supplier_registration_state=context.supplier_registration_state,
                can_collect_tax=False,
                currency=currency,
                taxable_amount=total_taxable,
                effective_tax_rate=Decimal('0.00'),
                tax_amount=Decimal('0.00'),
                total_amount=total_taxable,
                requires_tax_review=True,
                review_reason=f"Country '{self.country_code}' lacks a verified regional tax schedule for tax collection.",
                components=TaxComponentBreakdown(),
                lines=blocked_lines,
            )

        # Non-collecting / non-tax-registered merchant: Commercial Invoice with 0% tax
        if (
            not context.can_collect_tax
            or context.supplier_registration_state
            in (
                SupplierRegistrationState.NOT_LIABLE_TO_REGISTER,
                SupplierRegistrationState.SUSPENDED_OR_CANCELLED,
                SupplierRegistrationState.UNVERIFIED_REGISTRATION,
            )
        ):
            neutral_rates = [_effective_line_rate(l) or Decimal('0.00') for l in lines]
            adj_nets, total_taxable = _allocate_line_nets(neutral_rates)
            zero_lines = [
                TaxLineResult(
                    line_id=l.line_id,
                    item_type=l.item_type,
                    description=l.description,
                    classification_code=l.classification_code or '',
                    governance_status=ClassificationGovernanceStatus.CONFIRMED,
                    statutory_category=(
                        TaxCategory.OUTSIDE_SCOPE
                        if getattr(l, 'is_disbursement', False)
                        else TaxCategory.UNREGISTERED
                    ),
                    legal_citation=f"{self.country_code}: Non-tax-collecting supply ({tax_scheme.value})",
                    taxable_amount=adj_net,
                    tax_rate=Decimal('0.00'),
                    tax_amount=Decimal('0.00'),
                    total_amount=adj_net,
                    components=TaxComponentBreakdown(),
                )
                for l, adj_net in zip(lines, adj_nets)
            ]
            return TaxCalculationResult(
                document_type=DocumentType.COMMERCIAL_INVOICE,
                tax_scheme=tax_scheme,
                tax_type=TaxType.OUTSIDE_SCOPE,
                place_of_supply=context.delivery_jurisdiction or context.supplier_jurisdiction,
                legal_place_of_supply_basis=f"{self.country_code} supplier non-tax-collecting",
                supplier_jurisdiction=context.supplier_jurisdiction,
                supplier_registration_state=context.supplier_registration_state,
                can_collect_tax=False,
                currency=currency,
                taxable_amount=total_taxable,
                effective_tax_rate=Decimal('0.00'),
                tax_amount=Decimal('0.00'),
                total_amount=total_taxable,
                requires_tax_review=False,
                review_reason='',
                components=TaxComponentBreakdown(),
                lines=zero_lines,
            )

        # Verified schedule + authorized collection: fail closed unless an approved rate is explicitly present
        resolved_rates: List[Optional[Decimal]] = [_effective_line_rate(l) for l in lines]
        missing_rate = any(r is None for r in resolved_rates)
        if missing_rate:
            neutral_rates = [r if r is not None else Decimal('0.00') for r in resolved_rates]
            adj_nets, total_taxable = _allocate_line_nets(neutral_rates)
            blocked_lines = [
                TaxLineResult(
                    line_id=l.line_id,
                    item_type=l.item_type,
                    description=l.description,
                    classification_code=l.classification_code or '',
                    governance_status=ClassificationGovernanceStatus.UNRESOLVED_LEGAL_QUESTION,
                    statutory_category=TaxCategory.EXEMPT,
                    legal_citation=f"{self.country_code}: approved tax schedule rate missing",
                    taxable_amount=adj_net,
                    tax_rate=Decimal('0.00'),
                    tax_amount=Decimal('0.00'),
                    total_amount=adj_net,
                    components=TaxComponentBreakdown(),
                )
                for l, adj_net in zip(lines, adj_nets)
            ]
            return TaxCalculationResult(
                document_type=DocumentType.BLOCKED,
                tax_scheme=tax_scheme,
                tax_type=TaxType.BLOCKED,
                place_of_supply=context.delivery_jurisdiction or context.supplier_jurisdiction,
                legal_place_of_supply_basis=f"{self.country_code} tax rate not configured on approved schedule",
                supplier_jurisdiction=context.supplier_jurisdiction,
                supplier_registration_state=context.supplier_registration_state,
                can_collect_tax=False,
                currency=currency,
                taxable_amount=total_taxable,
                effective_tax_rate=Decimal('0.00'),
                tax_amount=Decimal('0.00'),
                total_amount=total_taxable,
                requires_tax_review=True,
                review_reason=f"Country '{self.country_code}' tax schedule lacks an approved rate.",
                components=TaxComponentBreakdown(),
                lines=blocked_lines,
            )

        clean_rates: List[Decimal] = [r for r in resolved_rates if r is not None]
        adj_nets, total_net_taxable = _allocate_line_nets(clean_rates)
        has_discount = max(Decimal('0.00'), quantize_currency(discount_amount, currency)) > Decimal('0.00')

        computed_lines: List[TaxLineResult] = []
        total_tax = Decimal('0.00')
        for l, base, rate in zip(lines, adj_nets, clean_rates):
            raw_amt = quantize_currency(l.taxable_amount, currency)
            is_disb = getattr(l, 'is_disbursement', False)
            if is_disb:
                category = TaxCategory.OUTSIDE_SCOPE
                line_tax = Decimal('0.00')
                line_total = base
                citation = f"{self.country_code}: Pass-through disbursement (outside {tax_scheme.value} scope)"
            elif rate == Decimal('0.00'):
                category = TaxCategory.ZERO_RATED
                line_tax = Decimal('0.00')
                line_total = base
                citation = tax_schedule_ref or f"{self.country_code} Zero-Rated Supply"
            elif schedule_rate is not None and rate < schedule_rate:
                category = TaxCategory.REDUCED
                if not has_discount and getattr(l, 'is_tax_inclusive', False):
                    line_tax = quantize_currency(raw_amt - base, currency)
                    line_total = raw_amt
                else:
                    line_tax = quantize_currency((base * rate) / Decimal('100.00'), currency)
                    line_total = quantize_currency(base + line_tax, currency)
                citation = tax_schedule_ref or f"{self.country_code} Reduced Tax Schedule"
            else:
                category = TaxCategory.STANDARD
                if not has_discount and getattr(l, 'is_tax_inclusive', False):
                    line_tax = quantize_currency(raw_amt - base, currency)
                    line_total = raw_amt
                else:
                    line_tax = quantize_currency((base * rate) / Decimal('100.00'), currency)
                    line_total = quantize_currency(base + line_tax, currency)
                citation = tax_schedule_ref or f"{self.country_code} Tax Schedule"

            total_tax += line_tax
            generic_entry = {
                'code': category.value if is_disb or rate == Decimal('0.00') else tax_scheme.value,
                'name': spec.tax_config.tax_id_label,
                'rate_percent': str(rate),
                'taxable_amount': str(base),
                'tax_amount': str(line_tax),
            }
            computed_lines.append(
                TaxLineResult(
                    line_id=l.line_id,
                    item_type=l.item_type,
                    description=l.description,
                    classification_code=l.classification_code or '',
                    governance_status=ClassificationGovernanceStatus.CONFIRMED,
                    statutory_category=category,
                    legal_citation=citation,
                    taxable_amount=base,
                    tax_rate=rate,
                    tax_amount=line_tax,
                    total_amount=line_total,
                    components=TaxComponentBreakdown(
                        vat_rate=rate if (tax_scheme == TaxScheme.VAT and not is_disb) else Decimal('0.00'),
                        vat_amount=line_tax if (tax_scheme == TaxScheme.VAT and not is_disb) else Decimal('0.00'),
                        generic_lines=[generic_entry],
                    ),
                )
            )

        total_net_taxable = quantize_currency(total_net_taxable, currency)
        total_tax = quantize_currency(total_tax, currency)
        effective_rate = (
            ((total_tax / total_net_taxable) * Decimal('100.00')).quantize(Decimal('0.01'))
            if total_net_taxable > Decimal('0.00')
            else Decimal('0.00')
        )
        return TaxCalculationResult(
            document_type=DocumentType.TAX_INVOICE,
            tax_scheme=tax_scheme,
            tax_type=TaxType.COUNTRY_TAX,
            place_of_supply=context.delivery_jurisdiction or context.supplier_jurisdiction,
            legal_place_of_supply_basis=f"{self.country_code} Tax Schedule ({tax_schedule_ref})",
            supplier_jurisdiction=context.supplier_jurisdiction,
            supplier_registration_state=context.supplier_registration_state,
            can_collect_tax=True,
            currency=currency,
            taxable_amount=total_net_taxable,
            effective_tax_rate=effective_rate,
            tax_amount=total_tax,
            total_amount=quantize_currency(total_net_taxable + total_tax, currency),
            requires_tax_review=False,
            review_reason='',
            components=TaxComponentBreakdown(
                vat_rate=effective_rate if tax_scheme == TaxScheme.VAT else Decimal('0.00'),
                vat_amount=total_tax if tax_scheme == TaxScheme.VAT else Decimal('0.00'),
                generic_lines=[
                    {
                        'code': tax_scheme.value,
                        'name': spec.tax_config.tax_id_label,
                        'rate_percent': str(effective_rate),
                        'taxable_amount': str(total_net_taxable),
                        'tax_amount': str(total_tax),
                    }
                ],
            ),
            lines=computed_lines,
        )

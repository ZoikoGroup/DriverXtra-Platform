"""Abstract strategy base class for sovereign indirect tax regimes."""

from abc import ABC, abstractmethod
from decimal import Decimal, ROUND_HALF_UP
from typing import List, Optional

from platform_core.regional.money import is_valid_iso_currency_code, quantize_for_currency
from platform_core.tax.models_data import (
    TaxCalculationResult,
    TaxLineInput,
    TaxTransactionContext,
)


PAISE_OR_PENCE = Decimal('0.01')


def quantize_currency(amount: Decimal, currency: Optional[str] = None) -> Decimal:
    """Rounds to currency-appropriate minor unit precision (0, 2, or 3 decimals) using ROUND_HALF_UP."""
    if currency and is_valid_iso_currency_code(currency):
        return quantize_for_currency(amount, currency)
    return amount.quantize(PAISE_OR_PENCE, rounding=ROUND_HALF_UP)


class BaseTaxRegime(ABC):
    """Abstract tax regime strategy defining calculation contracts."""

    @abstractmethod
    def calculate_tax(
        self,
        context: TaxTransactionContext,
        lines: List[TaxLineInput],
        discount_amount: Decimal = Decimal('0.00'),
    ) -> TaxCalculationResult:
        """Calculates statutory tax determination for transaction lines."""
        pass

"""Regional configuration interface for indirect tax regimes (GST, VAT).

Defines architectural contracts without implementing full tax calculation logic.
"""

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Optional, Dict, Any
from .choices import TaxScheme


class BaseRegionalTaxConfig(ABC):
    """Abstract interface defining country-specific tax rules and candidate rates."""

    @property
    @abstractmethod
    def tax_scheme(self) -> TaxScheme:
        """Returns canonical tax scheme (GST or VAT)."""
        pass

    @property
    @abstractmethod
    def default_candidate_rate_motor_repair(self) -> Decimal:
        """Standard candidate rate for applicable motor vehicle maintenance and repair services."""
        pass

    @property
    @abstractmethod
    def tax_id_label(self) -> str:
        """User-facing legal identifier label (e.g. 'GSTIN' or 'VAT Number')."""
        pass

    @abstractmethod
    def get_tax_summary(self) -> Dict[str, Any]:
        """Returns tax metadata payload for regional serialization."""
        pass


class IndiaGSTRegionalConfig(BaseRegionalTaxConfig):
    """Regional tax configuration interface for India (GST).

    Note: 18.00% is configured as candidate standard rate for applicable
    motor vehicle maintenance and repair (SAC 9987), but is NOT applied
    indiscriminately to every product or service.
    """

    @property
    def tax_scheme(self) -> TaxScheme:
        return TaxScheme.GST

    @property
    def default_candidate_rate_motor_repair(self) -> Decimal:
        return Decimal('18.00')

    @property
    def tax_id_label(self) -> str:
        return 'GSTIN'

    def get_tax_summary(self) -> Dict[str, Any]:
        return {
            'tax_scheme': self.tax_scheme.value,
            'tax_id_label': self.tax_id_label,
            'tax_components': ['CGST', 'SGST', 'IGST'],
            'standard_candidate_service_rate': str(self.default_candidate_rate_motor_repair),
            'service_sac_code': '9987',
        }


class UKVATRegionalConfig(BaseRegionalTaxConfig):
    """Regional tax configuration interface for United Kingdom (VAT).

    Standard UK VAT rate is 20.00%.
    """

    @property
    def tax_scheme(self) -> TaxScheme:
        return TaxScheme.VAT

    @property
    def default_candidate_rate_motor_repair(self) -> Decimal:
        return Decimal('20.00')

    @property
    def tax_id_label(self) -> str:
        return 'VAT Number'

    def get_tax_summary(self) -> Dict[str, Any]:
        return {
            'tax_scheme': self.tax_scheme.value,
            'tax_id_label': self.tax_id_label,
            'tax_components': ['VAT'],
            'standard_candidate_service_rate': str(self.default_candidate_rate_motor_repair),
        }


class GenericCountryTaxConfig(BaseRegionalTaxConfig):
    """Data-driven indirect tax metadata for configured international markets.

    Does NOT invent statutory rates when tax_ready=False; requires an approved
    signed tax schedule before checkout or invoicing is enabled.
    """

    def __init__(
        self,
        *,
        tax_scheme: TaxScheme,
        tax_id_label: str,
        tax_components: list[str],
        standard_candidate_rate: Optional[Decimal] = None,
        tax_inclusive: bool = True,
        tax_ready: bool = False,
    ):
        self._tax_scheme = tax_scheme
        self._tax_id_label = tax_id_label
        self._tax_components = list(tax_components)
        self._standard_candidate_rate = standard_candidate_rate
        self._tax_inclusive = tax_inclusive
        self._tax_ready = tax_ready

    @property
    def tax_scheme(self) -> TaxScheme:
        return self._tax_scheme

    @property
    def default_candidate_rate_motor_repair(self) -> Decimal:
        return self._standard_candidate_rate if self._standard_candidate_rate is not None else Decimal('0.00')

    @property
    def tax_id_label(self) -> str:
        return self._tax_id_label

    @property
    def tax_ready(self) -> bool:
        return self._tax_ready

    @property
    def tax_inclusive(self) -> bool:
        return self._tax_inclusive

    def get_tax_summary(self) -> Dict[str, Any]:
        return {
            'tax_scheme': self._tax_scheme.value,
            'tax_id_label': self._tax_id_label,
            'tax_components': list(self._tax_components),
            'standard_candidate_service_rate': (
                str(self._standard_candidate_rate) if self._standard_candidate_rate is not None else None
            ),
            'tax_inclusive': self._tax_inclusive,
            'tax_ready': self._tax_ready,
        }


"""Regional configuration interface for payment providers and currency isolation.

Defines architectural contracts for payment gateway routing in later stages.
"""

from abc import ABC, abstractmethod
from typing import List, Dict, Any, Optional
from .choices import CurrencyCode


class BaseRegionalPaymentConfig(ABC):
    """Abstract interface defining country-specific payment capabilities."""

    @property
    @abstractmethod
    def primary_provider_name(self) -> str:
        """Name of the canonical payment provider for this sovereign jurisdiction."""
        pass

    @property
    @abstractmethod
    def supported_currencies(self) -> List[CurrencyCode]:
        """Currencies validly supported for payment collection in this country."""
        pass

    @abstractmethod
    def get_payment_summary(self) -> Dict[str, Any]:
        """Returns payment routing metadata for serialization."""
        pass


class IndiaPaymentRegionalConfig(BaseRegionalPaymentConfig):
    """Payment routing interface for India (Razorpay domestic INR)."""

    @property
    def primary_provider_name(self) -> str:
        return 'RAZORPAY'

    @property
    def supported_currencies(self) -> List[CurrencyCode]:
        return [CurrencyCode.INR]

    def get_payment_summary(self) -> Dict[str, Any]:
        return {
            'primary_provider': self.primary_provider_name,
            'supported_currencies': [c.value for c in self.supported_currencies],
            'domestic_methods': ['UPI', 'NETBANKING', 'CARDS'],
        }


class UKPaymentRegionalConfig(BaseRegionalPaymentConfig):
    """Payment routing interface for United Kingdom (Stripe domestic GBP)."""

    @property
    def primary_provider_name(self) -> str:
        return 'STRIPE'

    @property
    def supported_currencies(self) -> List[CurrencyCode]:
        return [CurrencyCode.GBP]

    def get_payment_summary(self) -> Dict[str, Any]:
        return {
            'primary_provider': self.primary_provider_name,
            'supported_currencies': [c.value for c in self.supported_currencies],
            'domestic_methods': ['CARDS', 'BACS_DIRECT_DEBIT'],
        }


class InternationalStripePaymentRegionalConfig(BaseRegionalPaymentConfig):
    """Data-driven payment routing capability metadata for Stripe-eligible markets."""

    def __init__(
        self,
        *,
        currency_code: str,
        domestic_methods: Optional[List[str]] = None,
        verified_methods: Optional[List[str]] = None,
        settlement_currency: str = 'GBP',
        merchant_eligible: bool = False,
    ):
        self._currency_code = currency_code.upper()
        self._domestic_methods = list(domestic_methods or ['CARDS'])
        # Only merchant-verified payment methods may be assumed live-enabled; metadata alone is unverified.
        self._verified_methods = (
            list(verified_methods)
            if verified_methods is not None
            else (['CARDS'] if merchant_eligible else [])
        )
        self._settlement_currency = settlement_currency.upper()
        self._merchant_eligible = merchant_eligible

    @property
    def primary_provider_name(self) -> str:
        return 'STRIPE'

    @property
    def supported_currencies(self) -> List[CurrencyCode]:
        return [CurrencyCode.GBP] if self._currency_code == 'GBP' else []

    @property
    def supported_currency_codes(self) -> List[str]:
        return [self._currency_code]

    @property
    def merchant_eligible(self) -> bool:
        return self._merchant_eligible

    def get_payment_summary(self) -> Dict[str, Any]:
        return {
            'primary_provider': self.primary_provider_name,
            'supported_currencies': self.supported_currency_codes,
            'domestic_methods': list(self._domestic_methods),
            'verified_methods': list(self._verified_methods),
            'settlement_currency': self._settlement_currency,
            'merchant_eligible': self._merchant_eligible,
        }


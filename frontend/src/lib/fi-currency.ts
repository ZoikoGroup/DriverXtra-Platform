import {
  formatCountryName as formatFICountryName,
  formatMonetaryAmount as formatFIMonetaryAmount,
  formatOdometer as formatFIOdometer,
  getTaxRegimeDisplay as getFITaxRegimeDisplay,
  normalizeCurrencyCode,
} from "./regional-formatting";
import { getActiveCheckoutCurrencies, getCountryConfig, getCurrencySymbol } from "./currencies";
import type {
  FIAggregateCurrencyBucket,
  FIQuoteCurrencyBucket,
  PartnerPortalEnquiry,
  PartnerQuoteSubmission,
  VehicleFinanceEnquiry,
  VehicleInsuranceEnquiry,
} from "./api/client";

export {
  formatFICountryName,
  formatFIMonetaryAmount,
  formatFIOdometer,
  getFITaxRegimeDisplay,
  normalizeCurrencyCode,
  getCurrencySymbol,
};

export const SUPPORTED_FI_CURRENCIES = ["INR", "GBP"] as const;
export type SupportedFICurrency = (typeof SUPPORTED_FI_CURRENCIES)[number];

export function isSupportedFICurrency(currency?: string | null): boolean {
  const code = normalizeCurrencyCode(currency);
  return Boolean(code && getActiveCheckoutCurrencies().has(code));
}

/**
 * Resolves the authoritative currency from an F&I enquiry or its listing without fabricating GBP/INR.
 */
export function resolveEnquiryCurrency(
  enquiry?:
    | Pick<VehicleFinanceEnquiry, "currency" | "listing">
    | Pick<VehicleInsuranceEnquiry, "currency" | "listing">
    | Pick<PartnerPortalEnquiry, "currency" | "listing">
    | null
): string {
  if (!enquiry) return "";
  const direct = normalizeCurrencyCode(enquiry.currency);
  if (direct) return direct;
  return normalizeCurrencyCode(enquiry.listing?.currency);
}

/**
 * Resolves ISO country code ('IN' | 'GB') from enquiry/listing regional metadata or validated currency.
 * Returns "" when region cannot be determined rather than inventing "GB".
 */
export function resolveEnquiryCountry(
  enquiry?:
    | (Pick<VehicleFinanceEnquiry, "currency" | "listing"> & { country?: string | null })
    | (Pick<VehicleInsuranceEnquiry, "currency" | "listing"> & { country?: string | null })
    | (Pick<PartnerPortalEnquiry, "currency" | "listing"> & { country?: string | null })
    | null
): string {
  if (!enquiry) return "";
  const explicit = (enquiry.country || enquiry.listing?.country || "").trim().toUpperCase();
  const explicitConf = explicit ? getCountryConfig(explicit) : null;
  if (explicitConf?.code) return explicitConf.code;
  if (explicit) return explicit;

  const curr = resolveEnquiryCurrency(enquiry);
  if (curr === "INR") return "IN";
  if (curr === "GBP") return "GB";
  return "";
}

/**
 * Formats estimated annual distance for an insurance enquiry using km (India/INR) or mi (UK/GBP).
 */
export function formatEnquiryAnnualDistance(
  mileage?: number | null,
  currency?: string | null,
  country?: string | null
): string {
  if (mileage === null || mileage === undefined || !Number.isFinite(mileage)) {
    return "—";
  }
  const countryConf = country ? getCountryConfig(country) : null;
  const code = normalizeCurrencyCode(currency);
  const resolvedCountry =
    countryConf?.code || (code === "INR" ? "IN" : code === "GBP" ? "GB" : undefined);
  const unit = resolvedCountry === "IN" ? "km" : resolvedCountry === "GB" ? "mi" : undefined;
  return formatFIOdometer(mileage, unit, resolvedCountry);
}

/**
 * Returns factual indicative quote tax-regime note without inventing fee/tax/commission rates.
 */
export function getFIQuoteTaxNote(currency?: string | null, country?: string | null): string {
  const tax = getFITaxRegimeDisplay(null, { currency, country });
  if (tax.scheme === "GST") {
    return "Indicative partner quote · Subject to final Indian lender/insurer contract and applicable GST";
  }
  if (tax.scheme === "VAT") {
    return "Indicative partner quote · Subject to final UK lender/insurer contract and applicable VAT";
  }
  return "Indicative partner quote · Subject to final lender/insurer contract and applicable taxes";
}

/**
 * Returns region-appropriate non-hardcoded examples/placeholders for partner forms and staff quote modals.
 */
export function getFIRegionalPlaceholders(currencyOrCountry?: string | null): {
  monthlyExample: string;
  aprOrPremiumExample: string;
  phonePlaceholder: string;
  regPlaceholder: string;
  licenseLabel: string;
  licensePlaceholder: string;
} {
  const token = (currencyOrCountry || "").trim().toUpperCase();
  if (token === "INR" || token === "IN") {
    return {
      monthlyExample: "e.g. ₹28,500/mo",
      aprOrPremiumExample: "e.g. 8.9% APR or ₹42,000/yr",
      phonePlaceholder: "e.g. +91 22 4000 0000",
      regPlaceholder: "e.g. U65929MH2020PTC123456 (CIN)",
      licenseLabel: "Regulatory Licence Number (RBI / IRDAI)",
      licensePlaceholder: "e.g. RBI-NBFC-12345 / IRDAI-BRK-678",
    };
  }
  if (token === "GBP" || token === "GB") {
    return {
      monthlyExample: "e.g. £285.50/mo",
      aprOrPremiumExample: "e.g. 7.9% APR or £650/yr",
      phonePlaceholder: "e.g. +44 20 7946 0000",
      regPlaceholder: "e.g. UK-09123456",
      licenseLabel: "Regulatory Licence Number (FCA)",
      licensePlaceholder: "e.g. FCA-778899",
    };
  }
  return {
    monthlyExample: "e.g. £285.50/mo or ₹28,500/mo",
    aprOrPremiumExample: "e.g. 7.9% APR",
    phonePlaceholder: "e.g. +44 20 7946 0000 or +91 22 4000 0000",
    regPlaceholder: "Company registration / CIN number",
    licenseLabel: "Regulatory Licence Number (FCA / IRDAI / RBI)",
    licensePlaceholder: "e.g. FCA-778899 or RBI / IRDAI reg.",
  };
}

/**
 * Normalizes indicative quote summary buckets separated strictly by currency (never merges INR + GBP).
 */
export function formatSeparatedIndicativeQuoteBuckets(
  buckets?: ReadonlyArray<FIQuoteCurrencyBucket> | null
): Array<{
  currency: string;
  quoteCount: number;
  approvedQuoteCount: number;
  loanTotalFormatted: string;
  annualPremiumTotalFormatted: string;
}> {
  if (!Array.isArray(buckets)) return [];
  return buckets
    .filter((b) => Boolean(normalizeCurrencyCode(b.currency)))
    .map((b) => {
      const code = normalizeCurrencyCode(b.currency);
      return {
        currency: code,
        quoteCount: b.quote_count ?? 0,
        approvedQuoteCount: b.approved_quote_count ?? 0,
        loanTotalFormatted: formatFIMonetaryAmount(b.indicative_offered_loan_total, code),
        annualPremiumTotalFormatted: formatFIMonetaryAmount(b.indicative_annual_premium_total, code),
      };
    });
}

/**
 * Normalizes requested-finance volume buckets separated strictly by currency.
 */
export function formatSeparatedRequestedFinanceBuckets(
  buckets?: ReadonlyArray<FIAggregateCurrencyBucket> | null
): Array<{
  currency: string;
  enquiryCount: number;
  requestedLoanTotalFormatted: string;
}> {
  if (!Array.isArray(buckets)) return [];
  return buckets
    .filter((b) => Boolean(normalizeCurrencyCode(b.currency)))
    .map((b) => {
      const code = normalizeCurrencyCode(b.currency);
      return {
        currency: code,
        enquiryCount: b.enquiry_count ?? 0,
        requestedLoanTotalFormatted: formatFIMonetaryAmount(
          b.indicative_requested_loan_total,
          code
        ),
      };
    });
}

/**
 * Formats an indicative quote submission summary cleanly in its exact quote currency.
 */
export function formatPartnerQuoteOneLiner(quote: PartnerQuoteSubmission): string {
  const curr = normalizeCurrencyCode(quote.currency);
  if (quote.enquiry_type === "FINANCE") {
    const loan = formatFIMonetaryAmount(quote.offered_loan_amount, curr);
    const monthly = formatFIMonetaryAmount(quote.monthly_instalment, curr);
    const apr = quote.apr_percent ? `APR ${quote.apr_percent}%` : "APR —";
    const term = quote.loan_term_months ? `${quote.loan_term_months}m` : "—";
    return `${loan} · ${monthly}/mo · ${apr} (${term})`;
  }
  const insurer = quote.insurer_name || "Insurance Quote";
  const annual = formatFIMonetaryAmount(quote.annual_premium, curr);
  return `${insurer} · ${annual}/yr`;
}

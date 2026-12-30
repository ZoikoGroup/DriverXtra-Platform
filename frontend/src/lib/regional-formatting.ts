import { getCountryConfig, getCurrencySymbol } from "./currencies";
import { currencyExponent, formatMinor } from "./money";
import type { TaxBreakdown } from "./api/client";

export function normalizeCurrencyCode(currency?: string | null): string {
  return (currency || "").trim().toUpperCase();
}

const CURRENCY_LOCALE_MAP: Record<string, string> = {
  INR: "en-IN",
  GBP: "en-GB",
  USD: "en-US",
  EUR: "en-IE",
  CAD: "en-CA",
  AUD: "en-AU",
  AED: "ar-AE",
  SGD: "en-SG",
  JPY: "ja-JP",
  KRW: "ko-KR",
  KWD: "ar-KW",
  BHD: "ar-BH",
  OMR: "ar-OM",
  CHF: "de-CH",
  NZD: "en-NZ",
  ZAR: "en-ZA",
  BRL: "pt-BR",
  MXN: "es-MX",
};

export function getLocaleForCurrency(code: string): string {
  const clean = normalizeCurrencyCode(code);
  return CURRENCY_LOCALE_MAP[clean] || "en-US";
}

/**
 * Formats a major-unit monetary amount using the authoritative API currency and ISO 4217 exponent
 * (0 decimals for JPY/KRW, 2 decimals for INR/GBP/USD/EUR, 3 decimals for KWD/BHD).
 * Never fabricates a £ or ₹ symbol when currency is missing or empty.
 */
export function formatMonetaryAmount(
  amount: number | string | null | undefined,
  currency?: string | null,
  options?: {
    minimumFractionDigits?: number;
    maximumFractionDigits?: number;
    fallback?: string;
  }
): string {
  const code = normalizeCurrencyCode(currency);
  const defaultExp = code ? currencyExponent(code, 2) : 2;
  const minDigits = options?.minimumFractionDigits ?? defaultExp;
  const maxDigits = options?.maximumFractionDigits ?? defaultExp;
  const fallback = options?.fallback ?? "—";

  if (amount === null || amount === undefined || amount === "") {
    return fallback;
  }

  const parsed = typeof amount === "number" ? amount : Number(String(amount).trim());
  if (!Number.isFinite(parsed)) {
    return fallback;
  }

  const formattedNumber = new Intl.NumberFormat(getLocaleForCurrency(code), {
    minimumFractionDigits: minDigits,
    maximumFractionDigits: Math.max(minDigits, maxDigits),
  }).format(parsed);

  if (!code) {
    return formattedNumber;
  }

  const symbol = getCurrencySymbol(code);
  const needsSpace = symbol === code || symbol.length > 1;
  return needsSpace ? `${symbol} ${formattedNumber}` : `${symbol}${formattedNumber}`;
}

/**
 * Formats an integer minor-unit amount using the authoritative currency and ISO 4217 exponent.
 * Never fabricates a £ or ₹ symbol when currency is missing.
 */
export function formatMinorAmount(
  amountMinor: number | null | undefined,
  currency?: string | null,
  fallback = "—"
): string {
  if (amountMinor === null || amountMinor === undefined || !Number.isFinite(amountMinor)) {
    return fallback;
  }
  const code = normalizeCurrencyCode(currency);
  if (!code) {
    return (amountMinor / 100).toFixed(2);
  }
  return formatMinor(amountMinor, code, currencyExponent(code, 2), getLocaleForCurrency(code));
}

export interface TaxRegimeDisplay {
  scheme: "GST" | "VAT" | "SALES_TAX" | "NONE" | "TAX";
  label: string;
  summary: string;
  rateLabel: string;
}

/**
 * Resolves display labels for Indian GST, UK VAT, or configured international tax schemes
 * from backend tax breakdown or regional fields.
 */
export function getTaxRegimeDisplay(
  taxBreakdown?: TaxBreakdown | null,
  opts?: {
    currency?: string | null;
    country?: string | null;
    hsnCode?: string | null;
    rate?: string | number | null;
  }
): TaxRegimeDisplay {
  const explicitScheme = (taxBreakdown?.tax_scheme || "").trim().toUpperCase();
  const code = normalizeCurrencyCode(opts?.currency);
  const countryCode = (getCountryConfig(opts?.country || "")?.code || opts?.country || "")
    .trim()
    .toUpperCase();

  let scheme: TaxRegimeDisplay["scheme"] = "TAX";
  if (
    explicitScheme === "GST" ||
    explicitScheme === "VAT" ||
    explicitScheme === "SALES_TAX" ||
    explicitScheme === "NONE"
  ) {
    scheme = explicitScheme;
  } else if (code === "INR" || countryCode === "IN") {
    scheme = "GST";
  } else if (code === "GBP" || countryCode === "GB") {
    scheme = "VAT";
  } else if (countryCode === "US") {
    scheme = "SALES_TAX";
  }

  const rawRate = taxBreakdown?.vat_rate ?? taxBreakdown?.gst_rate ?? opts?.rate;
  const parsedRate =
    rawRate !== null && rawRate !== undefined && rawRate !== "" ? Number(rawRate) : null;
  const rateStr = parsedRate !== null && Number.isFinite(parsedRate) ? `${parsedRate}%` : null;

  if (scheme === "VAT") {
    const docType = (taxBreakdown?.document_type || "").toUpperCase();
    const category = (taxBreakdown?.statutory_category || "").toUpperCase();
    const isUkContext = countryCode === "GB" || code === "GBP" || !countryCode;
    const vatPrefix = isUkContext ? "UK " : `${countryCode} `;
    if (docType === "COMMERCIAL_INVOICE" || taxBreakdown?.tax_type === "UNREGISTERED") {
      return {
        scheme: "VAT",
        label: `${vatPrefix}VAT`,
        rateLabel: "0% (Unregistered)",
        summary: "Commercial Invoice · Supplier not VAT registered (0% VAT)",
      };
    }
    if (docType === "BLOCKED" || taxBreakdown?.tax_type === "BLOCKED") {
      return {
        scheme: "VAT",
        label: `${vatPrefix}VAT`,
        rateLabel: rateStr ? `${rateStr} (Blocked)` : "Blocked",
        summary: "VAT invoicing blocked pending supplier compliance review",
      };
    }
    if (category === "REDUCED") {
      return {
        scheme: "VAT",
        label: `${vatPrefix}VAT`,
        rateLabel: rateStr || "5%",
        summary: `${vatPrefix}Reduced-Rate VAT (${rateStr || "5%"})`,
      };
    }
    if (category === "ZERO_RATED" || taxBreakdown?.tax_type === "ZERO_RATED") {
      return {
        scheme: "VAT",
        label: `${vatPrefix}VAT`,
        rateLabel: "0% (Zero-Rated)",
        summary: `${vatPrefix}Zero-Rated VAT (0%)`,
      };
    }
    return {
      scheme: "VAT",
      label: `${vatPrefix}VAT`,
      rateLabel: rateStr || "VAT",
      summary: rateStr ? `${vatPrefix}Standard VAT (${rateStr})` : `${vatPrefix}VAT`,
    };
  }

  if (scheme === "GST") {
    const hsn = (opts?.hsnCode || "").trim();
    const hsnSuffix = hsn ? ` · HSN ${hsn}` : "";
    const gstLabel = !countryCode || countryCode === "IN" ? "Indian GST" : `${countryCode} GST`;
    return {
      scheme: "GST",
      label: "GST",
      rateLabel: rateStr || "GST",
      summary: rateStr ? `${gstLabel} (${rateStr}${hsnSuffix})` : `${gstLabel}${hsnSuffix}`,
    };
  }

  if (scheme === "SALES_TAX") {
    return {
      scheme: "SALES_TAX",
      label: "Sales Tax",
      rateLabel: rateStr || "Sales Tax",
      summary: rateStr ? `Sales Tax (${rateStr})` : "Sales Tax (Determined at checkout)",
    };
  }

  if (scheme === "NONE") {
    return {
      scheme: "NONE",
      label: "Tax N/A",
      rateLabel: "0%",
      summary: "No indirect tax configured",
    };
  }

  return {
    scheme: "TAX",
    label: "Tax",
    rateLabel: rateStr || "Tax",
    summary: rateStr ? `Tax (${rateStr})` : "Tax",
  };
}

/**
 * Formats vehicle mileage with backend-provided odometer unit (or explicit API country unit).
 */
export function formatOdometer(
  mileage?: number | null,
  odometerUnit?: string | null,
  country?: string | null
): string {
  if (mileage === null || mileage === undefined || !Number.isFinite(mileage)) {
    return "—";
  }
  const cleanUnit = (odometerUnit || "").trim().toLowerCase();
  if (cleanUnit) {
    return `${mileage.toLocaleString()} ${cleanUnit}`;
  }
  const conf = country ? getCountryConfig(country) : null;
  if (conf?.odometerUnit) return `${mileage.toLocaleString()} ${conf.odometerUnit}`;
  if (conf?.code === "IN") return `${mileage.toLocaleString()} km`;
  if (conf?.code === "GB") return `${mileage.toLocaleString()} mi`;
  return mileage.toLocaleString();
}

export function formatCountryName(country?: string | null): string {
  if (!country || !country.trim()) return "—";
  const conf = getCountryConfig(country);
  return conf ? conf.name : country.trim();
}

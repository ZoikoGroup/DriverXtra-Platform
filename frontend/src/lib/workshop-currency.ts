import {
  formatCountryName as formatWorkshopCountryName,
  formatMinorAmount as formatWorkshopMinorAmount,
  formatMonetaryAmount as formatWorkshopMonetaryAmount,
  formatOdometer as formatWorkshopOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
  type TaxRegimeDisplay,
} from "./regional-formatting";
import { getCountryConfig, getCurrencySymbol } from "./currencies";
import type {
  BackendOrganisationSummary,
  WorkshopProfilePublic,
  WorkshopSettlementSummaryMetrics,
} from "./api/client";

export {
  formatWorkshopCountryName,
  formatWorkshopMinorAmount,
  formatWorkshopMonetaryAmount,
  formatWorkshopOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
  getCurrencySymbol,
};

export interface WorkshopRegionContext {
  countryCode: string | null;
  countryName: string | null;
  currency: string | null;
  currencySymbol: string;
  odometerUnit: "km" | "mi" | null;
  taxScheme: "GST" | "VAT" | "SALES_TAX" | "TAX" | null;
  taxRateLabel: string;
  taxIdLabel: string;
  defaultAuthorizedTaxRate: number;
  postcodeLabel: string;
  postcodePlaceholder: string;
  countyLabel: string;
}

export function normalizeWorkshopCountryCode(
  input?: string | null
): string | null {
  if (!input || !input.trim()) return null;
  const conf = getCountryConfig(input);
  if (conf) {
    return conf.code;
  }
  const upper = input.trim().toUpperCase();
  if (upper.startsWith("IN-") || upper === "IND") return "IN";
  if (upper.startsWith("GB-") || upper === "GBR" || upper === "UK") return "GB";
  return null;
}

export function resolveWorkshopRegionContext(opts: {
  profile?: Partial<WorkshopProfilePublic> & {
    organisation_country?: string | null;
    organisation_currency?: string | null;
    default_odometer_unit?: string | null;
  } | null;
  explicitCountry?: string | null;
  explicitCurrency?: string | null;
  organisations?: ReadonlyArray<Partial<BackendOrganisationSummary>> | null;
  userJurisdiction?: string | null;
}): WorkshopRegionContext {
  const fromExplicit = normalizeWorkshopCountryCode(opts.explicitCountry);
  const fromProfile = normalizeWorkshopCountryCode(
    opts.profile?.organisation_country || opts.profile?.country || null
  );
  const fromCurr = (() => {
    const code = normalizeCurrencyCode(
      opts.explicitCurrency ||
        opts.profile?.organisation_currency ||
        opts.profile?.currency
    );
    if (code === "INR") return "IN";
    if (code === "GBP") return "GB";
    if (code === "AUD") return "AU";
    if (code === "SGD") return "SG";
    return null;
  })();

  let fromOrg: string | null = null;
  const orgs = opts.organisations || [];
  const workshopOrgs = orgs.filter(
    (o) => (o.organisation_type || "").toUpperCase() === "WORKSHOP"
  );
  const targetOrg =
    workshopOrgs.length === 1
      ? workshopOrgs[0]
      : orgs.length === 1
      ? orgs[0]
      : undefined;
  if (targetOrg) {
    fromOrg =
      normalizeWorkshopCountryCode(targetOrg.country || targetOrg.jurisdiction) ||
      (normalizeCurrencyCode(targetOrg.default_currency) === "INR"
        ? "IN"
        : normalizeCurrencyCode(targetOrg.default_currency) === "GBP"
        ? "GB"
        : null);
  }

  const fromUser = normalizeWorkshopCountryCode(opts.userJurisdiction);
  const countryCode =
    fromExplicit || fromProfile || fromCurr || fromOrg || fromUser || null;

  if (countryCode === "IN") {
    return {
      countryCode: "IN",
      countryName: "India",
      currency: "INR",
      currencySymbol: getCurrencySymbol("INR"),
      odometerUnit: "km",
      taxScheme: "GST",
      taxRateLabel: "Default GST Rate (%)",
      taxIdLabel: "GSTIN",
      defaultAuthorizedTaxRate: 18,
      postcodeLabel: "PIN Code",
      postcodePlaceholder: "400001",
      countyLabel: "State / UT",
    };
  }
  if (countryCode === "GB") {
    return {
      countryCode: "GB",
      countryName: "United Kingdom",
      currency: "GBP",
      currencySymbol: getCurrencySymbol("GBP"),
      odometerUnit: "mi",
      taxScheme: "VAT",
      taxRateLabel: "Default VAT Rate (%)",
      taxIdLabel: "VAT Registration No.",
      defaultAuthorizedTaxRate: 20,
      postcodeLabel: "Postal Code",
      postcodePlaceholder: "SW1A 1AA",
      countyLabel: "County / Region",
    };
  }
  if (countryCode === "IE") {
    return {
      countryCode: "IE",
      countryName: "Ireland",
      currency: "EUR",
      currencySymbol: getCurrencySymbol("EUR"),
      odometerUnit: "km",
      taxScheme: "VAT",
      taxRateLabel: "Default VAT Rate (%)",
      taxIdLabel: "VAT Number",
      defaultAuthorizedTaxRate: 0,
      postcodeLabel: "Eircode / Postal Code",
      postcodePlaceholder: "D02 X285",
      countyLabel: "County",
    };
  }
  if (countryCode === "AU") {
    return {
      countryCode: "AU",
      countryName: "Australia",
      currency: "AUD",
      currencySymbol: getCurrencySymbol("AUD"),
      odometerUnit: "km",
      taxScheme: "GST",
      taxRateLabel: "Default GST Rate (%)",
      taxIdLabel: "ABN / GST",
      defaultAuthorizedTaxRate: 0,
      postcodeLabel: "Postcode",
      postcodePlaceholder: "2000",
      countyLabel: "State / Territory",
    };
  }
  if (countryCode === "SG") {
    return {
      countryCode: "SG",
      countryName: "Singapore",
      currency: "SGD",
      currencySymbol: getCurrencySymbol("SGD"),
      odometerUnit: "km",
      taxScheme: "GST",
      taxRateLabel: "Default GST Rate (%)",
      taxIdLabel: "GST Registration No.",
      defaultAuthorizedTaxRate: 0,
      postcodeLabel: "Postal Code",
      postcodePlaceholder: "018989",
      countyLabel: "District / Region",
    };
  }
  const conf = countryCode ? getCountryConfig(countryCode) : null;
  if (conf) {
    const scheme: WorkshopRegionContext["taxScheme"] =
      conf.code === "US" || conf.code === "CA" ? "SALES_TAX" : "TAX";
    return {
      countryCode: conf.code,
      countryName: conf.name,
      currency: conf.currency,
      currencySymbol: conf.symbol,
      odometerUnit: conf.odometerUnit || null,
      taxScheme: scheme,
      taxRateLabel: "Default Tax Rate (%)",
      taxIdLabel: "Tax Registration ID",
      defaultAuthorizedTaxRate: 0,
      postcodeLabel: conf.code === "US" ? "ZIP Code" : "Postal Code",
      postcodePlaceholder: conf.code === "US" ? "e.g. 94105" : "Postal code",
      countyLabel: conf.code === "US" || conf.code === "AU" ? "State" : "State / Province",
    };
  }
  return {
    countryCode: null,
    countryName: null,
    currency: null,
    currencySymbol: "",
    odometerUnit: null,
    taxScheme: null,
    taxRateLabel: "Default Tax Rate (%)",
    taxIdLabel: "Tax Registration ID",
    defaultAuthorizedTaxRate: 0,
    postcodeLabel: "Postal / PIN Code",
    postcodePlaceholder: "Postal / PIN code",
    countyLabel: "State / County",
  };
}

export function buildWorkshopProfileFormDefaults(
  profData: Partial<WorkshopProfilePublic>,
  region: WorkshopRegionContext,
  fallbackEmail = ""
) {
  const rawTax = profData.default_tax_rate_percent;
  const parsedTax =
    rawTax !== null && rawTax !== undefined && String(rawTax).trim() !== ""
      ? parseFloat(String(rawTax))
      : NaN;
  const resolvedTaxRate = Number.isFinite(parsedTax)
    ? parsedTax
    : profData.is_tax_registered && region.countryCode
    ? region.defaultAuthorizedTaxRate
    : 0;

  return {
    business_name: profData.business_name || profData.display_name || "",
    description: profData.description || "",
    contact_email: profData.contact_email || fallbackEmail,
    contact_phone: profData.contact_phone || "",
    address_line1: profData.address_line1 || "",
    address_line2: profData.address_line2 || "",
    city: profData.city || "",
    state_province: profData.state_province || "",
    postal_code: profData.postal_code || "",
    country: profData.country || profData.organisation_country || region.countryCode || "",
    bay_capacity: profData.bay_capacity || 2,
    default_tax_rate_percent: resolvedTaxRate,
    is_accepting_bookings: profData.is_accepting_bookings ?? true,
  };
}

export function getWorkshopLocationDisplayLabel(
  city?: string | null,
  region?: Pick<WorkshopRegionContext, "countryName"> | null
): string {
  const cleanCity = (city || "").trim();
  if (cleanCity) return cleanCity;
  if (region?.countryName) return region.countryName;
  return "Location unset";
}

export interface WorkshopCurrencyBucketSummary {
  currency: string;
  total_work_order_value: string;
  advance_deposits_received: string;
  final_payments_received: string;
  total_amount_collected: string;
  outstanding_customer_balance: string;
  total_work_orders: number;
}

/**
 * Formats Workshop settlement summary KPI metrics without merging INR and GBP totals.
 */
export function formatWorkshopSettlementSummary(
  summary: (WorkshopSettlementSummaryMetrics & {
    has_mixed_currencies?: boolean;
    totals_by_currency?: WorkshopCurrencyBucketSummary[];
    total_work_orders?: number;
  }) | null | undefined,
  fallbackCurrency?: string | null
): {
  authorizedValueText: string;
  depositsReceivedText: string;
  finalPaymentsText: string;
  outstandingBalanceText: string;
  totalCollectedText: string;
  hasMixedCurrencies: boolean;
  totalJobsCount: number;
} {
  if (!summary) {
    return {
      authorizedValueText: formatWorkshopMonetaryAmount(0, fallbackCurrency),
      depositsReceivedText: formatWorkshopMonetaryAmount(0, fallbackCurrency),
      finalPaymentsText: formatWorkshopMonetaryAmount(0, fallbackCurrency),
      outstandingBalanceText: formatWorkshopMonetaryAmount(0, fallbackCurrency),
      totalCollectedText: formatWorkshopMonetaryAmount(0, fallbackCurrency),
      hasMixedCurrencies: false,
      totalJobsCount: 0,
    };
  }

  const buckets = Array.isArray(summary.totals_by_currency)
    ? summary.totals_by_currency
    : [];
  const hasMixed = Boolean(summary.has_mixed_currencies && buckets.length > 1);
  const totalJobsCount =
    summary.total_work_orders ?? summary.total_work_orders_count ?? 0;

  if (hasMixed) {
    const joinField = (
      selector: (b: WorkshopCurrencyBucketSummary) => string
    ): string =>
      buckets
        .map((b) => formatWorkshopMonetaryAmount(selector(b), b.currency))
        .join(" + ");

    return {
      authorizedValueText: joinField((b) => b.total_work_order_value),
      depositsReceivedText: joinField((b) => b.advance_deposits_received),
      finalPaymentsText: joinField((b) => b.final_payments_received),
      outstandingBalanceText: joinField((b) => b.outstanding_customer_balance),
      totalCollectedText: joinField((b) => b.total_amount_collected),
      hasMixedCurrencies: true,
      totalJobsCount,
    };
  }

  const singleBucket = buckets.length === 1 ? buckets[0] : null;
  const activeCurrency =
    singleBucket?.currency ||
    (normalizeCurrencyCode(summary.currency) !== "MIXED"
      ? summary.currency
      : undefined) ||
    fallbackCurrency ||
    undefined;

  return {
    authorizedValueText: formatWorkshopMonetaryAmount(
      singleBucket?.total_work_order_value ??
        summary.total_work_order_value ??
        "0.00",
      activeCurrency
    ),
    depositsReceivedText: formatWorkshopMonetaryAmount(
      singleBucket?.advance_deposits_received ??
        summary.advance_deposits_received ??
        "0.00",
      activeCurrency
    ),
    finalPaymentsText: formatWorkshopMonetaryAmount(
      singleBucket?.final_payments_received ??
        summary.final_payments_received ??
        "0.00",
      activeCurrency
    ),
    outstandingBalanceText: formatWorkshopMonetaryAmount(
      singleBucket?.outstanding_customer_balance ??
        summary.outstanding_customer_balance ??
        "0.00",
      activeCurrency
    ),
    totalCollectedText: formatWorkshopMonetaryAmount(
      singleBucket?.total_amount_collected ??
        summary.total_amount_collected ??
        "0.00",
      activeCurrency
    ),
    hasMixedCurrencies: false,
    totalJobsCount,
  };
}

/**
 * Resolves VAT vs GST invoice / quotation tax regime label from transaction currency and workshop country.
 */
export function getWorkshopTaxLabels(opts: {
  currency?: string | null;
  country?: string | null;
  rate?: string | number | null;
}): TaxRegimeDisplay {
  return getTaxRegimeDisplay(null, {
    currency: opts.currency,
    country: opts.country,
    rate: opts.rate,
  });
}

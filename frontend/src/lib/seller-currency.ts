import {
  formatCountryName as formatSellerCountryName,
  formatMinorAmount as formatSellerMinorAmount,
  formatMonetaryAmount as formatSellerMonetaryAmount,
  formatOdometer as formatSellerOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
  type TaxRegimeDisplay,
} from "./regional-formatting";
import {
  SUPPORTED_COUNTRIES,
  getActiveCheckoutCurrencies,
  getCountryConfig,
  getCurrencySymbol,
} from "./currencies";
import type {
  BackendOrganisationSummary,
  TaxBreakdown,
} from "./api/client";

export {
  formatSellerCountryName,
  formatSellerMinorAmount,
  formatSellerMonetaryAmount,
  formatSellerOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
};

export const SUPPORTED_SELLER_CURRENCIES: ReadonlySet<string> = new Set(
  SUPPORTED_COUNTRIES.filter((c) => c.checkoutSupported).map((c) =>
    c.currency.toUpperCase()
  )
);

export function isSupportedSellerCurrency(currency?: string | null): boolean {
  const code = normalizeCurrencyCode(currency);
  return Boolean(code && getActiveCheckoutCurrencies().has(code));
}

export interface SellerRegionContext {
  countryCode: string | null;
  countryName: string | null;
  currency: string | null;
  currencySymbol: string;
  odometerUnit: "km" | "mi" | null;
  taxScheme: "GST" | "VAT" | "SALES_TAX" | "TAX" | null;
  cityPlaceholder: string;
  postcodeLabel: string;
  postcodePlaceholder: string;
  countyLabel: string;
  countyPlaceholder: string;
  regNumberLabel: string;
  regNumberPlaceholder: string;
  taxIdLabel: string;
  taxIdPlaceholder: string;
}

export function buildSellerRegionContext(
  countryCode: string | null
): SellerRegionContext {
  if (countryCode === "IN") {
    return {
      countryCode: "IN",
      countryName: "India",
      currency: "INR",
      currencySymbol: getCurrencySymbol("INR"),
      odometerUnit: "km",
      taxScheme: "GST",
      cityPlaceholder: "Mumbai",
      postcodeLabel: "PIN Code",
      postcodePlaceholder: "400001",
      countyLabel: "State / UT",
      countyPlaceholder: "Maharashtra",
      regNumberLabel: "CIN / Business Reg Number",
      regNumberPlaceholder: "e.g. U50100MH2020PTC123456",
      taxIdLabel: "GSTIN Number",
      taxIdPlaceholder: "e.g. 27AAACD1234F1Z5",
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
      cityPlaceholder: "London",
      postcodeLabel: "Postal Code",
      postcodePlaceholder: "SW1A 1AA",
      countyLabel: "County / Province",
      countyPlaceholder: "Greater London",
      regNumberLabel: "Companies House / Reg Number",
      regNumberPlaceholder: "e.g. 09182391",
      taxIdLabel: "VAT Registration Number",
      taxIdPlaceholder: "e.g. GB 982 1294 00",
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
      cityPlaceholder: "Dublin",
      postcodeLabel: "Eircode / Postal Code",
      postcodePlaceholder: "D02 X285",
      countyLabel: "County",
      countyPlaceholder: "Dublin",
      regNumberLabel: "CRO Registration Number",
      regNumberPlaceholder: "e.g. 612345",
      taxIdLabel: "Irish VAT Number",
      taxIdPlaceholder: "e.g. IE1234567T",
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
      cityPlaceholder: "Sydney",
      postcodeLabel: "Postcode",
      postcodePlaceholder: "2000",
      countyLabel: "State / Territory",
      countyPlaceholder: "NSW",
      regNumberLabel: "ACN / Business Reg Number",
      regNumberPlaceholder: "e.g. 123 456 789",
      taxIdLabel: "ABN / GST Number",
      taxIdPlaceholder: "e.g. 51 824 753 556",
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
      cityPlaceholder: "Singapore",
      postcodeLabel: "Postal Code",
      postcodePlaceholder: "018989",
      countyLabel: "District / Region",
      countyPlaceholder: "Central",
      regNumberLabel: "UEN / ACRA Number",
      regNumberPlaceholder: "e.g. 201912345K",
      taxIdLabel: "GST Registration No.",
      taxIdPlaceholder: "e.g. M90123456X",
    };
  }
  const conf = countryCode ? getCountryConfig(countryCode) : null;
  if (conf) {
    const scheme: SellerRegionContext["taxScheme"] =
      conf.code === "US" || conf.code === "CA" ? "SALES_TAX" : "TAX";
    return {
      countryCode: conf.code,
      countryName: conf.name,
      currency: conf.currency,
      currencySymbol: conf.symbol,
      odometerUnit: conf.odometerUnit || null,
      taxScheme: scheme,
      cityPlaceholder: "City / Town",
      postcodeLabel: conf.code === "US" ? "ZIP Code" : "Postal Code",
      postcodePlaceholder: conf.code === "US" ? "e.g. 94105" : "Enter postal code",
      countyLabel: conf.code === "US" || conf.code === "AU" ? "State" : "State / Province",
      countyPlaceholder: "State / Province",
      regNumberLabel: "Business Registration Number",
      regNumberPlaceholder: "Enter company registration number",
      taxIdLabel: "Tax Registration ID",
      taxIdPlaceholder: "Enter local tax ID (if registered)",
    };
  }
  return {
    countryCode: null,
    countryName: null,
    currency: null,
    currencySymbol: "",
    odometerUnit: null,
    taxScheme: null,
    cityPlaceholder: "City / Town",
    postcodeLabel: "Postal / PIN Code",
    postcodePlaceholder: "Enter postal or PIN code",
    countyLabel: "State / County",
    countyPlaceholder: "State, UT, or county",
    regNumberLabel: "Company / Business Reg Number",
    regNumberPlaceholder: "Registration number",
    taxIdLabel: "Tax Registration ID (VAT / GSTIN)",
    taxIdPlaceholder: "Tax or VAT / GSTIN identifier",
  };
}

export function normalizeSellerCountryCode(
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

/**
 * Resolves authoritative seller regional context from explicit country or organisation summary.
 * Never invents GB/GBP or IN/INR when no authoritative regional source is available.
 */
export function resolveSellerRegionContext(opts: {
  explicitOrgId?: string | null;
  organisations?: ReadonlyArray<
    Partial<BackendOrganisationSummary> & { id?: string; organisation_type?: string }
  > | null;
  explicitCountry?: string | null;
  userCountry?: string | null;
}): SellerRegionContext {
  const explicitCountryCode = normalizeSellerCountryCode(opts.explicitCountry);
  if (explicitCountryCode) {
    return buildSellerRegionContext(explicitCountryCode);
  }

  const orgs = opts.organisations || [];
  let matchedOrg:
    | (Partial<BackendOrganisationSummary> & { id?: string })
    | undefined;

  if (opts.explicitOrgId) {
    matchedOrg = orgs.find(
      (o) =>
        o.organisation_id === opts.explicitOrgId || o.id === opts.explicitOrgId
    );
  } else if (orgs.length === 1) {
    matchedOrg = orgs[0];
  } else if (orgs.length > 1) {
    const sellerEligible = orgs.filter((o) => {
      const orgType = (o.organisation_type || "").toUpperCase();
      return orgType === "DEALER_GROUP" || orgType === "FLEET";
    });
    if (sellerEligible.length === 1) {
      matchedOrg = sellerEligible[0];
    } else {
      const uniqueCountries = new Set(
        orgs
          .map((o) =>
            normalizeSellerCountryCode(o.country || o.jurisdiction || null)
          )
          .filter(Boolean)
      );
      if (uniqueCountries.size === 1) {
        return buildSellerRegionContext(Array.from(uniqueCountries)[0] || null);
      }
    }
  }

  if (matchedOrg) {
    const orgCountry =
      normalizeSellerCountryCode(matchedOrg.country) ||
      normalizeSellerCountryCode(matchedOrg.jurisdiction) ||
      (normalizeCurrencyCode(matchedOrg.default_currency) === "INR"
        ? "IN"
        : normalizeCurrencyCode(matchedOrg.default_currency) === "GBP"
        ? "GB"
        : null);
    if (orgCountry) {
      return buildSellerRegionContext(orgCountry);
    }
  }

  const userCountryCode = normalizeSellerCountryCode(opts.userCountry);
  return buildSellerRegionContext(userCountryCode);
}

export interface SellerPartPricingDisplay {
  basePriceFormatted: string;
  compareAtFormatted: string | null;
  taxInfo: TaxRegimeDisplay;
  taxAmountFormatted: string | null;
  totalPriceFormatted: string;
  hasBackendTax: boolean;
  isUkVat: boolean;
  isIndianGst: boolean;
}

/**
 * Formats seller spare-part inventory pricing strictly from API fields without
 * defaulting missing currencies to INR/GBP or relabeling UK VAT as GST.
 */
export function getSellerPartPricingDisplay(part: {
  price: string | number;
  compare_at_price?: string | number | null;
  currency?: string | null;
  country?: string | null;
  hsn_code?: string | null;
  gst_rate?: string | number | null;
  gst_amount?: string | number | null;
  total_price?: string | number | null;
  tax_breakdown?: TaxBreakdown | null;
}): SellerPartPricingDisplay {
  const tb = part.tax_breakdown;
  const currency = part.currency;
  const basePriceFormatted = formatSellerMonetaryAmount(part.price, currency);
  const compareAtFormatted =
    part.compare_at_price !== null &&
    part.compare_at_price !== undefined &&
    Number(part.compare_at_price) > Number(part.price)
      ? formatSellerMonetaryAmount(part.compare_at_price, currency)
      : null;

  const taxInfo = getTaxRegimeDisplay(tb, {
    currency,
    country: part.country,
    hsnCode: part.hsn_code,
    rate: part.gst_rate,
  });

  const rawTaxAmt = tb?.vat_amount ?? tb?.gst_amount ?? part.gst_amount ?? null;
  const hasTaxAmt =
    rawTaxAmt !== null &&
    rawTaxAmt !== undefined &&
    rawTaxAmt !== "" &&
    Number.isFinite(Number(rawTaxAmt));

  const rawTotal = tb?.total_price ?? part.total_price ?? null;
  const hasTotal =
    rawTotal !== null &&
    rawTotal !== undefined &&
    rawTotal !== "" &&
    Number.isFinite(Number(rawTotal));

  return {
    basePriceFormatted,
    compareAtFormatted,
    taxInfo,
    taxAmountFormatted: hasTaxAmt
      ? formatSellerMonetaryAmount(rawTaxAmt, currency)
      : null,
    totalPriceFormatted: hasTotal
      ? formatSellerMonetaryAmount(rawTotal, currency)
      : basePriceFormatted,
    hasBackendTax: hasTaxAmt || hasTotal,
    isUkVat: taxInfo.scheme === "VAT",
    isIndianGst: taxInfo.scheme === "GST",
  };
}

export interface AdvertisingCurrencyGroup {
  currency: string;
  amountMinor: number;
  formatted: string;
}

/**
 * Aggregates campaign minor-unit monetary totals separately per currency.
 * Never merges GBP and INR into a single misleading figure.
 */
export function groupAdvertisingTotalsByCurrency(
  items: ReadonlyArray<{ amountMinor?: number | null; currency?: string | null }>
): {
  groups: AdvertisingCurrencyGroup[];
  summaryText: string;
} {
  const buckets = new Map<string, number>();
  for (const item of items) {
    const code = normalizeCurrencyCode(item.currency);
    const val = Number(item.amountMinor ?? 0);
    if (!code || !Number.isFinite(val)) continue;
    buckets.set(code, (buckets.get(code) || 0) + val);
  }

  const groups: AdvertisingCurrencyGroup[] = Array.from(buckets.entries())
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([currency, amountMinor]) => ({
      currency,
      amountMinor,
      formatted: formatSellerMinorAmount(amountMinor, currency),
    }));

  return {
    groups,
    summaryText:
      groups.length > 0 ? groups.map((g) => g.formatted).join(" + ") : "—",
  };
}

/**
 * Checks whether listings selected for an advertising campaign match the campaign currency.
 */
export function findCurrencyMismatchedListings<
  T extends { id: string; currency?: string | null; title?: string; name?: string }
>(listings: ReadonlyArray<T>, targetCurrency?: string | null): T[] {
  const target = normalizeCurrencyCode(targetCurrency);
  if (!target) return [];
  return listings.filter((item) => {
    const code = normalizeCurrencyCode(item.currency);
    return Boolean(code && code !== target);
  });
}

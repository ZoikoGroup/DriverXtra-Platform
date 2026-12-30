import {
  formatCountryName as formatBuyerCountryName,
  formatMinorAmount as formatBuyerMinorAmount,
  formatMonetaryAmount as formatBuyerMonetaryAmount,
  formatOdometer as formatBuyerOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
  type TaxRegimeDisplay,
} from "./regional-formatting";
import {
  GLOBAL_COUNTRIES,
  SUPPORTED_COUNTRIES,
  getActiveCheckoutCurrencies,
  getCountryConfig,
  getCurrencyForCountry,
  getCurrencySymbol,
} from "./currencies";
import type {
  BackendOrganisationSummary,
  MarketplacePartListing,
  PartPresentmentSummary,
  TaxBreakdown,
} from "./api/client";

export {
  formatBuyerCountryName,
  formatBuyerMinorAmount,
  formatBuyerMonetaryAmount,
  formatBuyerOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
};

export const SUPPORTED_CHECKOUT_CURRENCIES: ReadonlySet<string> = new Set(
  SUPPORTED_COUNTRIES.filter((c) => c.checkoutSupported).map((c) => c.currency.toUpperCase())
);

export function isSupportedCheckoutCurrency(currency?: string | null): boolean {
  const code = normalizeCurrencyCode(currency);
  return Boolean(code && getActiveCheckoutCurrencies().has(code));
}

export interface PartTaxDisplay {
  basePriceFormatted: string;
  compareAtFormatted: string | null;
  taxInfo: TaxRegimeDisplay;
  taxAmountFormatted: string | null;
  totalPriceFormatted: string;
  badgeSubtext: string;
  hasBackendTax: boolean;
  isUkVat: boolean;
  isIndianGst: boolean;
  cgstFormatted: string;
  sgstFormatted: string;
  igstFormatted: string;
}

/**
 * Formats spare-part pricing and GST/VAT breakdown strictly from backend API fields.
 * Never performs independent frontend tax rate arithmetic when backend totals are absent.
 */
export function getPartTaxDisplay(part: {
  price: string | number;
  compare_at_price?: string | number | null;
  currency?: string | null;
  country?: string | null;
  hsn_code?: string | null;
  gst_rate?: string | number | null;
  gst_amount?: string | number | null;
  total_price?: string | number | null;
  tax_breakdown?: TaxBreakdown | null;
}): PartTaxDisplay {
  const tb = part.tax_breakdown;
  const currency = part.currency;
  const basePriceFormatted = formatBuyerMonetaryAmount(part.price, currency);
  const compareAtFormatted =
    part.compare_at_price !== null &&
    part.compare_at_price !== undefined &&
    Number(part.compare_at_price) > Number(part.price)
      ? formatBuyerMonetaryAmount(part.compare_at_price, currency)
      : null;

  const taxInfo = getTaxRegimeDisplay(tb, {
    currency,
    country: part.country,
    hsnCode: part.hsn_code,
    rate: part.gst_rate,
  });

  const rawTaxAmt = tb?.vat_amount ?? tb?.gst_amount ?? part.gst_amount ?? null;
  const hasTaxAmt =
    rawTaxAmt !== null && rawTaxAmt !== undefined && rawTaxAmt !== "" && Number.isFinite(Number(rawTaxAmt));

  const rawTotal = tb?.total_price ?? part.total_price ?? null;
  const hasTotal =
    rawTotal !== null && rawTotal !== undefined && rawTotal !== "" && Number.isFinite(Number(rawTotal));

  const taxAmountFormatted = hasTaxAmt ? formatBuyerMonetaryAmount(rawTaxAmt, currency) : null;
  const totalPriceFormatted = hasTotal ? formatBuyerMonetaryAmount(rawTotal, currency) : basePriceFormatted;

  let badgeSubtext = "excl. tax";
  if (hasTotal) {
    if (taxInfo.scheme === "VAT") {
      if (tb?.document_type === "COMMERCIAL_INVOICE" || tb?.tax_type === "UNREGISTERED") {
        badgeSubtext = "No VAT (Commercial Invoice)";
      } else if (tb?.statutory_category === "ZERO_RATED" || tb?.tax_type === "ZERO_RATED") {
        badgeSubtext = "0% VAT (Zero-Rated)";
      } else {
        badgeSubtext = "incl. VAT";
      }
    } else if (taxInfo.scheme === "GST") {
      badgeSubtext = "incl. GST";
    } else {
      badgeSubtext = "incl. tax";
    }
  }

  return {
    basePriceFormatted,
    compareAtFormatted,
    taxInfo,
    taxAmountFormatted,
    totalPriceFormatted,
    badgeSubtext,
    hasBackendTax: hasTaxAmt || hasTotal,
    isUkVat: taxInfo.scheme === "VAT",
    isIndianGst: taxInfo.scheme === "GST",
    cgstFormatted: formatBuyerMonetaryAmount(tb?.cgst_amount ?? 0, currency),
    sgstFormatted: formatBuyerMonetaryAmount(tb?.sgst_amount ?? 0, currency),
    igstFormatted: formatBuyerMonetaryAmount(tb?.igst_amount ?? 0, currency),
  };
}

export interface EffectivePartPresentmentDisplay {
  base: PartTaxDisplay;
  headlineTotalFormatted: string;
  headlinePriceFormatted: string;
  headlineTaxAmountFormatted: string | null;
  headlineSubtext: string;
  headlineCurrency: string | null;
  isConvertedPresentment: boolean;
  sourceBaseFormatted: string;
  sourceTotalFormatted: string;
  sourceCurrency: string | null;
  exchangeRate: string | null;
  crossBorderPurchasable: boolean;
  presentmentTaxScheme: string;
  presentmentTaxRate: string | null;
}

export interface EffectiveListingPresentmentDisplay {
  primaryFormatted: string;
  primaryCurrency: string | null;
  isConvertedPresentment: boolean;
  sourceFormatted: string;
  sourceCurrency: string | null;
  exchangeRate: string | null;
  crossBorderPurchasable: boolean;
  secondaryOriginNote: string | null;
  indicativeDisclaimer: string | null;
}

export function convertBuyerCurrencyAmount(
  amount: string | number,
  sourceCurrency?: string | null,
  targetCurrency?: string | null,
  exchangeRates?: Record<string, Record<string, number>>
): { amount: number; currency: string; isConverted: boolean } | null {
  const num = typeof amount === "number" ? amount : Number(amount);
  const src = normalizeCurrencyCode(sourceCurrency);
  const dst = normalizeCurrencyCode(targetCurrency);
  if (!Number.isFinite(num) || !src) return null;
  if (!dst || src === dst) {
    return { amount: num, currency: src, isConverted: false };
  }
  const rate = exchangeRates?.[src]?.[dst];
  if (typeof rate === "number" && Number.isFinite(rate) && rate > 0) {
    const decimals = dst === "JPY" ? 0 : dst === "KWD" || dst === "BHD" ? 3 : 2;
    const factor = 10 ** decimals;
    const converted = Math.round((num * rate + Number.EPSILON) * factor) / factor;
    return { amount: converted, currency: dst, isConverted: true };
  }
  return null;
}

/**
 * Resolves buyer-local presentment display for Vehicles and Workshop Services/Profiles
 * (primary local buyer currency + secondary original seller/workshop price & disclaimer).
 */
export function getEffectiveListingPresentmentDisplay(item: {
  price: string | number | null | undefined;
  currency?: string | null;
  presentment?: PartPresentmentSummary | null;
}): EffectiveListingPresentmentDisplay {
  const nativeCurr = normalizeCurrencyCode(item.currency) || null;
  const sourceFormatted = formatBuyerMonetaryAmount(item.price ?? 0, nativeCurr);
  const pres = item.presentment;
  const presCurr = normalizeCurrencyCode(pres?.presentment_currency) || null;
  const presPrice = pres?.presentment_price ?? pres?.presentment_total_price;

  if (pres && presCurr && presPrice !== null && presPrice !== undefined) {
    const isConverted = Boolean(
      pres.presentment_is_converted || (nativeCurr && presCurr !== nativeCurr)
    );
    const primaryFormatted = formatBuyerMonetaryAmount(presPrice, presCurr);
    return {
      primaryFormatted,
      primaryCurrency: presCurr,
      isConvertedPresentment: isConverted,
      sourceFormatted,
      sourceCurrency: nativeCurr,
      exchangeRate: pres.exchange_rate ?? null,
      crossBorderPurchasable: Boolean(pres.cross_border_purchasable),
      secondaryOriginNote:
        isConverted && nativeCurr
          ? `Seller lists in ${nativeCurr} (${sourceFormatted})`
          : null,
      indicativeDisclaimer: isConverted
        ? "Indicative conversion — final total & statutory tax verified for your delivery/service location"
        : null,
    };
  }

  return {
    primaryFormatted: sourceFormatted,
    primaryCurrency: nativeCurr,
    isConvertedPresentment: false,
    sourceFormatted,
    sourceCurrency: nativeCurr,
    exchangeRate: null,
    crossBorderPurchasable: pres ? Boolean(pres.cross_border_purchasable) : false,
    secondaryOriginNote: null,
    indicativeDisclaimer: null,
  };
}

/**
 * Resolves buyer-local presentment pricing when backend provides approved conversion
 * for a spare part listing, falling back cleanly to the native listing currency breakdown.
 */
export function getEffectivePartPresentmentDisplay(part: {
  price: string | number;
  compare_at_price?: string | number | null;
  currency?: string | null;
  country?: string | null;
  hsn_code?: string | null;
  gst_rate?: string | number | null;
  gst_amount?: string | number | null;
  total_price?: string | number | null;
  tax_breakdown?: TaxBreakdown | null;
  presentment?: PartPresentmentSummary | null;
}): EffectivePartPresentmentDisplay {
  const base = getPartTaxDisplay(part);
  const pres = part.presentment;
  const nativeCurr = normalizeCurrencyCode(part.currency) || null;
  const presCurr = normalizeCurrencyCode(pres?.presentment_currency) || null;

  if (
    pres &&
    pres.cross_border_purchasable &&
    presCurr &&
    pres.presentment_price &&
    pres.presentment_total_price
  ) {
    const isConverted = Boolean(
      pres.presentment_is_converted || (nativeCurr && presCurr !== nativeCurr)
    );
    const headlineTotalFormatted = formatBuyerMonetaryAmount(
      pres.presentment_total_price,
      presCurr
    );
    const headlinePriceFormatted = formatBuyerMonetaryAmount(
      pres.presentment_price,
      presCurr
    );
    const headlineTaxAmountFormatted =
      pres.presentment_tax_amount !== null && pres.presentment_tax_amount !== undefined
        ? formatBuyerMonetaryAmount(pres.presentment_tax_amount, presCurr)
        : null;
    const taxScheme = (pres.presentment_tax_scheme || "").toUpperCase();
    const headlineSubtext =
      taxScheme === "VAT"
        ? "incl. VAT"
        : taxScheme === "GST"
        ? "incl. GST"
        : "incl. tax";
    return {
      base,
      headlineTotalFormatted,
      headlinePriceFormatted,
      headlineTaxAmountFormatted,
      headlineSubtext: isConverted ? `${headlineSubtext} (Est. ${presCurr})` : base.badgeSubtext,
      headlineCurrency: presCurr,
      isConvertedPresentment: isConverted,
      sourceBaseFormatted: base.basePriceFormatted,
      sourceTotalFormatted: base.totalPriceFormatted,
      sourceCurrency: nativeCurr,
      exchangeRate: pres.exchange_rate ?? null,
      crossBorderPurchasable: true,
      presentmentTaxScheme: taxScheme || base.taxInfo.scheme,
      presentmentTaxRate: pres.presentment_tax_rate ?? null,
    };
  }

  return {
    base,
    headlineTotalFormatted: base.totalPriceFormatted,
    headlinePriceFormatted: base.basePriceFormatted,
    headlineTaxAmountFormatted: base.taxAmountFormatted,
    headlineSubtext: base.badgeSubtext,
    headlineCurrency: nativeCurr,
    isConvertedPresentment: false,
    sourceBaseFormatted: base.basePriceFormatted,
    sourceTotalFormatted: base.totalPriceFormatted,
    sourceCurrency: nativeCurr,
    exchangeRate: null,
    crossBorderPurchasable: pres ? Boolean(pres.cross_border_purchasable) : true,
    presentmentTaxScheme: base.taxInfo.scheme,
    presentmentTaxRate: part.gst_rate !== undefined && part.gst_rate !== null ? String(part.gst_rate) : null,
  };
}

export interface CartCurrencySummary {
  currencies: string[];
  unsupportedCurrencies: string[];
  hasMixedCurrencies: boolean;
  hasMissingCurrency: boolean;
  hasUnsupportedCurrency: boolean;
  canConvertMixedCurrencies: boolean;
  singleCurrency: string;
  subtotalsByCurrency: Record<string, number>;
  mixedCurrencyWarning: string | null;
  currencyValidationError: string | null;
  canCheckout: boolean;
}

/**
 * Summarizes item currencies, detects missing/unsupported/mixed currencies,
 * and never collapses distinct currencies into item[0]'s currency.
 * When approved FX rates cover every currency toward `targetCurrency`,
 * `canConvertMixedCurrencies` permits checkout into destination revalidation
 * while keeping per-currency native subtotals strictly separated.
 */
export function summarizeCartCurrencies(
  items: ReadonlyArray<{ price: number; quantity: number; currency?: string | null }>,
  options?: {
    targetCurrency?: string | null;
    exchangeRates?: Record<string, Record<string, number>>;
  }
): CartCurrencySummary {
  const subtotalsByCurrency: Record<string, number> = {};
  const unsupportedSet = new Set<string>();
  let hasMissingCurrency = false;

  for (const item of items) {
    const code = normalizeCurrencyCode(item.currency);
    const lineTotal = Number(item.price || 0) * Number(item.quantity || 0);
    if (!code || !/^[A-Z]{3}$/.test(code)) {
      hasMissingCurrency = true;
      continue;
    }
    if (!isSupportedCheckoutCurrency(code)) {
      unsupportedSet.add(code);
    }
    subtotalsByCurrency[code] = (subtotalsByCurrency[code] || 0) + lineTotal;
  }

  const currencies = Object.keys(subtotalsByCurrency);
  const unsupportedCurrencies = Array.from(unsupportedSet);
  const hasUnsupportedCurrency = unsupportedCurrencies.length > 0;
  const hasMixedCurrencies = currencies.length > 1;
  const singleCurrency =
    currencies.length === 1 && !hasMissingCurrency && !hasUnsupportedCurrency ? currencies[0] : "";

  const dstCurr = normalizeCurrencyCode(options?.targetCurrency);
  const canConvertMixedCurrencies = Boolean(
    hasMixedCurrencies &&
      !hasMissingCurrency &&
      !hasUnsupportedCurrency &&
      dstCurr &&
      isSupportedCheckoutCurrency(dstCurr) &&
      currencies.every(
        (src) =>
          src === dstCurr ||
          Boolean(
            options?.exchangeRates?.[src]?.[dstCurr] &&
              options.exchangeRates[src][dstCurr] > 0
          )
      )
  );

  const mixedCurrencyWarning = hasMixedCurrencies
    ? canConvertMixedCurrencies
      ? `Your cart contains items in ${currencies.join(" & ")}. Estimated totals are shown in ${dstCurr} and final totals and statutory tax will be verified for your delivery destination.`
      : `Your cart contains items in multiple currencies (${currencies.join(", ")}). Currency subtotals are shown separately; checkout requires a single currency per order. Remove items in other currencies to continue.`
    : null;

  let currencyValidationError: string | null = null;
  if (hasMissingCurrency) {
    currencyValidationError =
      "One or more items in your cart are missing a valid listing currency. Remove the affected item(s) before proceeding to checkout.";
  } else if (hasUnsupportedCurrency) {
    const activeCurrList = Array.from(getActiveCheckoutCurrencies());
    const joined =
      activeCurrList.length <= 2
        ? activeCurrList.join(" and ")
        : activeCurrList.join(", ");
    currencyValidationError = `Checkout is not supported for currency ${unsupportedCurrencies.join(", ")}. Supported marketplace checkout currencies are ${joined}.`;
  } else if (hasMixedCurrencies && !canConvertMixedCurrencies) {
    currencyValidationError = mixedCurrencyWarning;
  }

  const canCheckout =
    items.length > 0 &&
    !hasMissingCurrency &&
    !hasUnsupportedCurrency &&
    ((!hasMixedCurrencies && Boolean(singleCurrency)) || canConvertMixedCurrencies);

  return {
    currencies,
    unsupportedCurrencies,
    hasMixedCurrencies,
    hasMissingCurrency,
    hasUnsupportedCurrency,
    canConvertMixedCurrencies,
    singleCurrency,
    subtotalsByCurrency,
    mixedCurrencyWarning,
    currencyValidationError,
    canCheckout,
  };
}

export function formatSubtotalsByCurrency(subtotalsByCurrency: Record<string, number>): string {
  const entries = Object.entries(subtotalsByCurrency);
  if (entries.length === 0) return "—";
  return entries
    .map(([code, subtotal]) => formatBuyerMonetaryAmount(subtotal, code))
    .join(" · ");
}

export function getRegionalPhonePlaceholder(
  currency?: string | null,
  country?: string | null
): string {
  const countryConf = country ? getCountryConfig(country) : null;
  const code = normalizeCurrencyCode(currency);
  if (countryConf?.code === "IN" || code === "INR") {
    return "+91 98765 43210";
  }
  if (countryConf?.code === "GB" || code === "GBP") {
    return "+44 7123 456789";
  }
  return "Phone number with country code";
}

export function formatAnnualDistance(
  distance: number | null | undefined,
  currency?: string | null,
  country?: string | null,
  odometerUnit?: string | null
): string {
  if (distance === null || distance === undefined || !Number.isFinite(distance)) {
    return "—";
  }
  const cleanUnit = (odometerUnit || "").trim().toLowerCase();
  if (cleanUnit === "km" || cleanUnit === "mi") {
    return `${distance.toLocaleString()} ${cleanUnit}/yr`;
  }
  const countryConf = country ? getCountryConfig(country) : null;
  if (countryConf) {
    return `${distance.toLocaleString()} ${countryConf.odometerUnit}/yr`;
  }
  const code = normalizeCurrencyCode(currency);
  if (code === "INR") {
    return `${distance.toLocaleString()} km/yr`;
  }
  if (code === "GBP" || code === "USD") {
    return `${distance.toLocaleString()} mi/yr`;
  }
  return `${distance.toLocaleString()} /yr`;
}

export function resolveBuyerRegionContext(
  user?: {
    jurisdiction?: string | null;
    organisations?: BackendOrganisationSummary[];
  } | null,
  explicitCountry?: string | null
): { countryCode: string | null; currency: string | null; odometerUnit: string | null; isAmbiguous?: boolean } {
  const tryCountry = (raw?: string | null) => {
    if (!raw || !raw.trim()) return null;
    const conf = getCountryConfig(raw);
    if (!conf) return null;
    return {
      countryCode: conf.code,
      currency: conf.currency,
      odometerUnit: conf.code === "IN" ? "km" : conf.code === "GB" ? "mi" : null,
    };
  };

  if (explicitCountry) {
    const res = tryCountry(explicitCountry);
    if (res) return res;
  }

  const orgs = user?.organisations || [];
  if (orgs.length > 0) {
    const resolvedEntries: Array<{
      countryCode: string;
      currency: string;
      odometerUnit: string | null;
    }> = [];

    for (const org of orgs) {
      let code: string | null = null;
      let conf = org.country ? getCountryConfig(org.country) : null;
      if (!conf && org.jurisdiction && org.jurisdiction.includes("-")) {
        conf = getCountryConfig(org.jurisdiction.split("-")[0]);
      }
      if (!conf) {
        const defaultCurr = normalizeCurrencyCode(org.default_currency);
        if (defaultCurr === "INR") conf = getCountryConfig("IN");
        else if (defaultCurr === "GBP") conf = getCountryConfig("GB");
        else if (defaultCurr && defaultCurr !== "EUR") {
          conf = GLOBAL_COUNTRIES.find((c) => c.currency === defaultCurr) || null;
        }
      }
      if (conf) {
        code = conf.code;
        resolvedEntries.push({
          countryCode: code,
          currency: org.default_currency || conf.currency,
          odometerUnit:
            org.default_odometer_unit || (code === "IN" ? "km" : code === "GB" ? "mi" : null),
        });
      }
    }

    const uniqueCountries = new Set(resolvedEntries.map((entry) => entry.countryCode));
    if (uniqueCountries.size > 1) {
      return { countryCode: null, currency: null, odometerUnit: null, isAmbiguous: true };
    }
    if (uniqueCountries.size === 1 && resolvedEntries.length > 0) {
      return resolvedEntries[0];
    }
  }

  if (user?.jurisdiction && user.jurisdiction.includes("-")) {
    const res = tryCountry(user.jurisdiction.split("-")[0]);
    if (res) return res;
  }

  return { countryCode: null, currency: null, odometerUnit: null };
}

/**
 * Resolves initial country name for a new delivery address strictly from an explicit
 * checkout country or unambiguous buyer regional context. Never fabricates "India" or "United Kingdom".
 */
export function resolveAddressInitialCountry(
  user?: {
    jurisdiction?: string | null;
    organisations?: BackendOrganisationSummary[];
  } | null,
  explicitCountry?: string | null
): string {
  if (explicitCountry && explicitCountry.trim()) {
    const conf = getCountryConfig(explicitCountry);
    if (conf) return conf.name;
  }
  const region = resolveBuyerRegionContext(user);
  if (region.isAmbiguous || !region.countryCode) {
    return "";
  }
  const conf = getCountryConfig(region.countryCode);
  return conf ? conf.name : "";
}

export function getCurrencyPrefixSymbol(currency?: string | null): string {
  const code = normalizeCurrencyCode(currency);
  if (!code) return "";
  return getCurrencySymbol(code);
}

export function deriveCurrencyFromCountryOrNull(country?: string | null): string {
  if (!country || !country.trim()) return "";
  return getCurrencyForCountry(country) || "";
}

export type { MarketplacePartListing };

import {
  formatCountryName,
  formatMonetaryAmount,
  formatOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
} from "./regional-formatting";
import {
  isSupportedCheckoutCurrency,
  resolveBuyerRegionContext,
} from "./buyer-currency";
import {
  getCountryConfig,
  getCurrencyDecimalPlaces,
  getCurrencyForCountry,
  isCountryCheckoutSupported,
} from "./currencies";
import type {
  GarageVehicle,
  MarketplacePartListing,
  MarketplaceVehicleListing,
  PartPresentmentSummary,
  TaxBreakdown,
  WorkshopProfilePublic,
} from "./api/client";
import type { PrototypeUser } from "./prototype-auth/types";

export type SupportedSearchCountry = string;
export type SupportedSearchCurrency = string;
export type GlobalSearchMarketScope = "user_market" | "all";

export interface GlobalSearchMarketContext {
  country: SupportedSearchCountry | null;
  countryName: string | null;
  expectedCurrency: SupportedSearchCurrency | null;
  odometerUnit: "km" | "mi" | null;
  taxScheme: "GST" | "VAT" | null;
}

export interface SearchPriceDisplay {
  formatted: string;
  normalizedCurrency: string | null;
  isValid: boolean;
  isMissing: boolean;
  isUnsupported: boolean;
}

export interface SearchRegionSummary {
  country: SupportedSearchCountry | null;
  countryLabel: string | null;
  currency: string | null;
  odometerUnit: "km" | "mi" | null;
  hasCurrencyMismatch: boolean;
  isCrossMarketForUser: boolean;
}

const COUNTRY_ALIASES_TO_MARKET: Record<string, SupportedSearchCountry> = {
  IN: "IN",
  IND: "IN",
  INDIA: "IN",
  BHARAT: "IN",
  GB: "GB",
  UK: "GB",
  GBR: "GB",
  "UNITED KINGDOM": "GB",
  "GREAT BRITAIN": "GB",
  ENGLAND: "GB",
  SCOTLAND: "GB",
  WALES: "GB",
  "NORTHERN IRELAND": "GB",
};

const EXPECTED_CURRENCY_BY_COUNTRY: Record<SupportedSearchCountry, SupportedSearchCurrency> = {
  IN: "INR",
  GB: "GBP",
};

export function normalizeSearchCountry(rawCountry?: string | null): SupportedSearchCountry | null {
  if (!rawCountry) return null;
  const clean = String(rawCountry).trim().toUpperCase();
  if (!clean) return null;
  if (COUNTRY_ALIASES_TO_MARKET[clean]) {
    return COUNTRY_ALIASES_TO_MARKET[clean];
  }
  const cfg = getCountryConfig(clean);
  if (cfg && isCountryCheckoutSupported(cfg.code)) {
    return cfg.code;
  }
  return null;
}

export function getSourceLabelBadgeStyle(sourceLabel?: string | null): {
  badgeText: string;
  color: "amber" | "emerald" | "blue" | "purple" | "slate";
  isExternalHandoff: boolean;
} {
  const clean = String(sourceLabel || "").trim();
  if (clean === "Authorized partner offer") {
    return { badgeText: clean, color: "blue", isExternalHandoff: true };
  }
  if (clean === "External source / discovery only") {
    return { badgeText: clean, color: "slate", isExternalHandoff: true };
  }
  if (clean === "Sourcing request pending") {
    return { badgeText: clean, color: "amber", isExternalHandoff: false };
  }
  if (clean === "Sponsored") {
    return { badgeText: clean, color: "purple", isExternalHandoff: false };
  }
  if (clean === "Registered seller, not verified") {
    return { badgeText: clean, color: "amber", isExternalHandoff: false };
  }
  return { badgeText: clean || "DriverXtra verified seller", color: "emerald", isExternalHandoff: false };
}

/**
 * Resolves the user's authoritative search market from MarketContext override or backend organisation/profile context.
 * Never fabricates IN or GB when regional context is unknown.
 */
export function resolveGlobalSearchMarket(
  user?: PrototypeUser | null,
  preferredCountryOverride?: string | null
): GlobalSearchMarketContext {
  const overrideCountry = normalizeSearchCountry(preferredCountryOverride);
  if (overrideCountry) {
    const conf = getCountryConfig(overrideCountry);
    const currency = conf?.currency || EXPECTED_CURRENCY_BY_COUNTRY[overrideCountry] || null;
    return {
      country: overrideCountry,
      countryName:
        formatCountryName(overrideCountry) ||
        conf?.name ||
        (overrideCountry === "IN" ? "India" : "United Kingdom"),
      expectedCurrency: currency,
      odometerUnit: conf?.odometerUnit || (overrideCountry === "IN" ? "km" : "mi"),
      taxScheme: overrideCountry === "IN" ? "GST" : "VAT",
    };
  }

  const userCountryHint = (user as (PrototypeUser & { country?: string | null }) | null | undefined)?.country;
  const buyerCtx = resolveBuyerRegionContext(user || null, userCountryHint);
  const country = normalizeSearchCountry(buyerCtx.countryCode);
  if (!country) {
    return {
      country: null,
      countryName: null,
      expectedCurrency: null,
      odometerUnit: null,
      taxScheme: null,
    };
  }

  const conf = getCountryConfig(country);
  return {
    country,
    countryName: formatCountryName(country) || conf?.name || (country === "IN" ? "India" : "United Kingdom"),
    expectedCurrency: conf?.currency || EXPECTED_CURRENCY_BY_COUNTRY[country] || null,
    odometerUnit: conf?.odometerUnit || (country === "IN" ? "km" : "mi"),
    taxScheme: country === "IN" ? "GST" : "VAT",
  };
}

/**
 * Formats a search result price strictly from the listing's own currency.
 * Never fabricates ₹ or £ for missing currencies and flags unsupported currencies explicitly.
 */
export function formatSearchPrice(
  price: number | string | null | undefined,
  currency?: string | null
): SearchPriceDisplay {
  const normalizedCurrency = normalizeCurrencyCode(currency) || null;
  if (price === null || price === undefined || String(price).trim() === "") {
    return {
      formatted: "Price unavailable",
      normalizedCurrency,
      isValid: false,
      isMissing: !normalizedCurrency,
      isUnsupported: Boolean(normalizedCurrency && !isSupportedCheckoutCurrency(normalizedCurrency)),
    };
  }

  const parsed = typeof price === "number" ? price : Number(String(price).trim());
  if (!Number.isFinite(parsed)) {
    return {
      formatted: "Price unavailable",
      normalizedCurrency,
      isValid: false,
      isMissing: !normalizedCurrency,
      isUnsupported: Boolean(normalizedCurrency && !isSupportedCheckoutCurrency(normalizedCurrency)),
    };
  }

  if (!normalizedCurrency) {
    return {
      formatted: "Currency missing",
      normalizedCurrency: null,
      isValid: false,
      isMissing: true,
      isUnsupported: false,
    };
  }

  if (!isSupportedCheckoutCurrency(normalizedCurrency)) {
    return {
      formatted: `Unsupported (${normalizedCurrency})`,
      normalizedCurrency,
      isValid: false,
      isMissing: false,
      isUnsupported: true,
    };
  }

  const decimals = getCurrencyDecimalPlaces(normalizedCurrency);
  const hasFraction = decimals > 0 && Math.abs(parsed % 1) > 0.0005;
  return {
    formatted: formatMonetaryAmount(parsed, normalizedCurrency, {
      minimumFractionDigits: hasFraction ? decimals : 0,
      maximumFractionDigits: decimals,
    }),
    normalizedCurrency,
    isValid: true,
    isMissing: false,
    isUnsupported: false,
  };
}

export function resolveSearchRecordRegion(opts: {
  country?: string | null;
  currency?: string | null;
  odometerUnit?: string | null;
  userCountry?: SupportedSearchCountry | null;
}): SearchRegionSummary {
  const explicitCountry = normalizeSearchCountry(opts.country);
  const currency = normalizeCurrencyCode(opts.currency) || null;

  let inferredCountry: SupportedSearchCountry | null = explicitCountry;
  if (!inferredCountry && currency === "INR") inferredCountry = "IN";
  if (!inferredCountry && currency === "GBP") inferredCountry = "GB";

  const expectedForCountry = explicitCountry ? getCurrencyForCountry(explicitCountry) : null;
  const hasCurrencyMismatch = Boolean(
    explicitCountry &&
      currency &&
      expectedForCountry &&
      expectedForCountry !== currency
  );

  const rawUnit = (opts.odometerUnit || "").trim().toLowerCase();
  let odometerUnit: "km" | "mi" | null = null;
  if (rawUnit === "km" || rawUnit === "mi") {
    odometerUnit = rawUnit;
  } else if (inferredCountry === "IN") {
    odometerUnit = "km";
  } else if (inferredCountry === "GB") {
    odometerUnit = "mi";
  }

  const isCrossMarketForUser = Boolean(
    opts.userCountry &&
      inferredCountry &&
      inferredCountry !== opts.userCountry
  );

  const countryLabel = inferredCountry
    ? formatCountryName(inferredCountry) || inferredCountry
    : opts.country
      ? formatCountryName(opts.country) || String(opts.country).trim()
      : null;

  return {
    country: inferredCountry,
    countryLabel,
    currency,
    odometerUnit,
    hasCurrencyMismatch,
    isCrossMarketForUser,
  };
}

export function formatSearchVehicleMileage(
  mileage: number | string | null | undefined,
  region: { odometerUnit?: string | null; country?: string | null; currency?: string | null }
): string | null {
  if (mileage === null || mileage === undefined || String(mileage).trim() === "") {
    return null;
  }
  const parsed = typeof mileage === "number" ? mileage : Number(String(mileage).trim());
  if (!Number.isFinite(parsed)) {
    return null;
  }
  const resolved = resolveSearchRecordRegion(region);
  if (!resolved.odometerUnit) {
    return `${parsed.toLocaleString()} (unit unknown)`;
  }
  const formatted = formatOdometer(parsed, resolved.odometerUnit, resolved.country);
  return formatted === "—" ? null : formatted;
}

export function getSearchTaxLabel(opts: {
  taxBreakdown?: TaxBreakdown | null;
  currency?: string | null;
  country?: string | null;
  hsnCode?: string | null;
  rate?: string | number | null;
}): string | null {
  const display = getTaxRegimeDisplay(opts.taxBreakdown, {
    currency: opts.currency,
    country: opts.country,
    hsnCode: opts.hsnCode,
    rate: opts.rate,
  });
  if (display.scheme === "TAX") return null;
  return display.label;
}

/**
 * Market isolation check for search result lists:
 * When filtering to a specific supported country (IN or GB), excludes listings from the other
 * market and excludes priced/regional listings whose market cannot be confirmed.
 * Global OEM catalogue references and user-owned garage vehicles remain accessible.
 */
export function matchesMarketFilter(
  opts: {
    type: string;
    region: SearchRegionSummary;
  },
  filterCountry: SupportedSearchCountry | null
): boolean {
  if (!filterCountry) return true;
  if (opts.type === "catalogue_part" || opts.type === "garage_vehicle") {
    if (opts.type === "garage_vehicle" && opts.region.country) {
      return opts.region.country === filterCountry;
    }
    return true;
  }
  return opts.region.country === filterCountry && !opts.region.hasCurrencyMismatch;
}

export function extractVehicleRegionMeta(v: MarketplaceVehicleListing): {
  country: string | null;
  currency: string | null;
  odometerUnit: string | null;
} {
  return {
    country: v.country ?? null,
    currency: v.currency ?? null,
    odometerUnit: v.odometer_unit ?? null,
  };
}

export function extractPartRegionMeta(p: MarketplacePartListing): {
  country: string | null;
  currency: string | null;
  taxBreakdown: TaxBreakdown | null;
  presentment: PartPresentmentSummary | null;
  hsnCode: string | null;
  rate: string | number | null;
} {
  return {
    country: p.country ?? null,
    currency: p.currency ?? null,
    taxBreakdown: p.tax_breakdown ?? null,
    presentment: p.presentment ?? null,
    hsnCode: p.hsn_code ?? null,
    rate: p.gst_rate ?? null,
  };
}

export function extractWorkshopRegionMeta(w: WorkshopProfilePublic): {
  country: string | null;
  currency: string | null;
  odometerUnit: string | null;
} {
  return {
    country: w.organisation_country || w.country || null,
    currency: w.organisation_currency || w.currency || null,
    odometerUnit: w.default_odometer_unit ?? null,
  };
}

export function extractGarageVehicleRegionMeta(v: GarageVehicle): {
  country: string | null;
  odometerUnit: string | null;
} {
  return {
    country: v.country ?? null,
    odometerUnit: v.odometer_unit ?? null,
  };
}

export function shouldFallbackToLegacySearch(err: unknown): boolean {
  if (!err || typeof err !== "object") return false;
  const candidate = err as { code?: unknown; status?: unknown; details?: unknown };
  const httpStatus = typeof candidate.code === "number" ? candidate.code : candidate.status;
  if (httpStatus !== 503) return false;
  if (candidate.details && typeof candidate.details === "object") {
    const detailCode = (candidate.details as { code?: unknown }).code;
    if (typeof detailCode === "string" && detailCode !== "SEARCH_V1_DISABLED") {
      return false;
    }
  }
  return true;
}

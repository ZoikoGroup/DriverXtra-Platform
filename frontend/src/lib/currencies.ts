/**
 * Centralized sovereign country-to-currency and payment gateway registry for DriverXtra frontend.
 *
 * Single source of truth for:
 * - Supported destination countries and their canonical operating currencies.
 * - Gateway routing (India -> Razorpay, International -> Stripe UK).
 * - Currency symbols and price formatting.
 * - Strict fail-closed validation: never defaults unknown/unsupported countries to INR or GBP.
 */

export interface CountryCurrencyConfig {
  code: string;
  name: string;
  currency: string;
  symbol: string;
  flag: string;
  provider: "STRIPE" | "RAZORPAY";
  checkoutSupported: boolean;
  aliases: string[];
}

export const SUPPORTED_COUNTRIES: CountryCurrencyConfig[] = [
  {
    code: "IN",
    name: "India",
    currency: "INR",
    symbol: "₹",
    flag: "🇮🇳",
    provider: "RAZORPAY",
    checkoutSupported: true,
    aliases: ["IN", "IND", "INDIA", "BHARAT"],
  },
  {
    code: "GB",
    name: "United Kingdom",
    currency: "GBP",
    symbol: "£",
    flag: "🇬🇧",
    provider: "STRIPE",
    checkoutSupported: true,
    aliases: ["GB", "UK", "GBR", "UNITED KINGDOM", "GREAT BRITAIN", "ENGLAND", "SCOTLAND", "WALES", "NORTHERN IRELAND"],
  },
  {
    code: "US",
    name: "United States",
    currency: "USD",
    symbol: "$",
    flag: "🇺🇸",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA"],
  },
  {
    code: "DE",
    name: "Germany",
    currency: "EUR",
    symbol: "€",
    flag: "🇩🇪",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["DE", "DEU", "GERMANY", "DEUTSCHLAND"],
  },
  {
    code: "FR",
    name: "France",
    currency: "EUR",
    symbol: "€",
    flag: "🇫🇷",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["FR", "FRA", "FRANCE"],
  },
  {
    code: "ES",
    name: "Spain",
    currency: "EUR",
    symbol: "€",
    flag: "🇪🇸",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["ES", "ESP", "SPAIN", "ESPANA"],
  },
  {
    code: "IT",
    name: "Italy",
    currency: "EUR",
    symbol: "€",
    flag: "🇮🇹",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["IT", "ITA", "ITALY", "ITALIA"],
  },
  {
    code: "NL",
    name: "Netherlands",
    currency: "EUR",
    symbol: "€",
    flag: "🇳🇱",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["NL", "NLD", "NETHERLANDS", "HOLLAND"],
  },
  {
    code: "IE",
    name: "Ireland",
    currency: "EUR",
    symbol: "€",
    flag: "🇮🇪",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["IE", "IRL", "IRELAND"],
  },
  {
    code: "CA",
    name: "Canada",
    currency: "CAD",
    symbol: "CA$",
    flag: "🇨🇦",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["CA", "CAN", "CANADA"],
  },
  {
    code: "AU",
    name: "Australia",
    currency: "AUD",
    symbol: "A$",
    flag: "🇦🇺",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["AU", "AUS", "AUSTRALIA"],
  },
  {
    code: "AE",
    name: "United Arab Emirates",
    currency: "AED",
    symbol: "AED",
    flag: "🇦🇪",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["AE", "ARE", "UAE", "UNITED ARAB EMIRATES"],
  },
  {
    code: "SG",
    name: "Singapore",
    currency: "SGD",
    symbol: "S$",
    flag: "🇸🇬",
    provider: "STRIPE",
    checkoutSupported: false,
    aliases: ["SG", "SGP", "SINGAPORE"],
  },
];

export const INDIAN_STATES = [
  { code: "MH", name: "Maharashtra (MH)" },
  { code: "DL", name: "Delhi (DL)" },
  { code: "KA", name: "Karnataka (KA)" },
  { code: "TN", name: "Tamil Nadu (TN)" },
  { code: "TS", name: "Telangana (TS)" },
  { code: "GJ", name: "Gujarat (GJ)" },
  { code: "UP", name: "Uttar Pradesh (UP)" },
  { code: "HR", name: "Haryana (HR)" },
  { code: "WB", name: "West Bengal (WB)" },
  { code: "RJ", name: "Rajasthan (RJ)" },
  { code: "KL", name: "Kerala (KL)" },
  { code: "AP", name: "Andhra Pradesh (AP)" },
  { code: "MP", name: "Madhya Pradesh (MP)" },
  { code: "PB", name: "Punjab (PB)" },
  { code: "BR", name: "Bihar (BR)" },
  { code: "OR", name: "Odisha (OR)" },
  { code: "AS", name: "Assam (AS)" },
  { code: "CH", name: "Chandigarh (CH)" },
  { code: "GA", name: "Goa (GA)" },
  { code: "UK", name: "Uttarakhand (UK)" },
  { code: "JH", name: "Jharkhand (JH)" },
] as const;

export const UK_REGIONS = [
  { code: "London", name: "Greater London" },
  { code: "South East", name: "South East England" },
  { code: "North West", name: "North West England" },
  { code: "West Midlands", name: "West Midlands" },
  { code: "Yorkshire", name: "Yorkshire and the Humber" },
  { code: "Scotland", name: "Scotland" },
  { code: "Wales", name: "Wales" },
  { code: "Northern Ireland", name: "Northern Ireland" },
  { code: "East Midlands", name: "East Midlands" },
  { code: "South West", name: "South West England" },
] as const;

const ALIAS_LOOKUP: Record<string, CountryCurrencyConfig> = {};
for (const country of SUPPORTED_COUNTRIES) {
  ALIAS_LOOKUP[country.code.toUpperCase()] = country;
  for (const alias of country.aliases) {
    ALIAS_LOOKUP[alias.trim().toUpperCase()] = country;
  }
}

/**
 * Returns the matching country config if supported, or null if unsupported.
 * Never silently defaults to India or UK.
 */
export function getCountryConfig(country: string): CountryCurrencyConfig | null {
  if (!country || typeof country !== "string") return null;
  const clean = country.trim().toUpperCase();
  return ALIAS_LOOKUP[clean] || null;
}

/**
 * Returns required currency for country (e.g. "GBP", "USD", "EUR", "INR").
 * Returns null if country is unsupported.
 */
export function getCurrencyForCountry(country: string): string | null {
  const conf = getCountryConfig(country);
  return conf ? conf.currency : null;
}

/**
 * Returns payment gateway provider for a country ("STRIPE" | "RAZORPAY").
 * Returns null if country is unsupported.
 */
export function getProviderForCountry(country: string): "STRIPE" | "RAZORPAY" | null {
  const conf = getCountryConfig(country);
  return conf ? conf.provider : null;
}

/**
 * Returns true only if the destination country has full marketplace pricing,
 * tax regime, and payment checkout support (currently India and the United Kingdom).
 */
export function isCountryCheckoutSupported(country: string): boolean {
  const conf = getCountryConfig(country);
  return Boolean(conf && conf.checkoutSupported);
}

/**
 * Returns a clear message explaining why a country is ineligible for checkout, or null if eligible.
 */
export function getCheckoutEligibilityMessage(country: string): string | null {
  if (!country || !country.trim()) {
    return "Please select a delivery country to continue.";
  }
  const conf = getCountryConfig(country);
  if (!conf) {
    return `Delivery to "${country}" is not supported. Marketplace checkout currently supports India (INR) and the United Kingdom (GBP).`;
  }
  if (!conf.checkoutSupported) {
    return `Marketplace delivery, tax calculation, and checkout for ${conf.name} (${conf.currency}) are not yet enabled. Checkout currently supports India (INR) and the United Kingdom (GBP).`;
  }
  return null;
}

/**
 * Returns the symbol for a given currency code.
 */
export function getCurrencySymbol(currency: string): string {
  const clean = (currency || "").trim().toUpperCase();
  const match = SUPPORTED_COUNTRIES.find((c) => c.currency === clean);
  return match ? match.symbol : clean;
}

/**
 * Formats a monetary amount with the appropriate currency symbol.
 */
export function formatCurrencyAmount(
  amount: number | string | DecimalValue,
  currency: string
): string {
  const num = typeof amount === "number" ? amount : parseFloat(String(amount || 0));
  const validNum = isNaN(num) ? 0 : num;
  const symbol = getCurrencySymbol(currency);
  return `${symbol} ${validNum.toFixed(2)}`;
}

type DecimalValue = { toString(): string };

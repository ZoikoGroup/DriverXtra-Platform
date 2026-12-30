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
  odometerUnit?: "km" | "mi";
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
    odometerUnit: "km",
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
    odometerUnit: "mi",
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
    odometerUnit: "mi",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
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
    odometerUnit: "km",
  },
];

export const GLOBAL_EXTRA_COUNTRIES: CountryCurrencyConfig[] = [
  { code: "JP", name: "Japan", currency: "JPY", symbol: "¥", flag: "🇯🇵", provider: "STRIPE", checkoutSupported: false, aliases: ["JP", "JPN", "JAPAN"], odometerUnit: "km" },
  { code: "KR", name: "South Korea", currency: "KRW", symbol: "₩", flag: "🇰🇷", provider: "STRIPE", checkoutSupported: false, aliases: ["KR", "KOR", "SOUTH KOREA", "KOREA"], odometerUnit: "km" },
  { code: "KW", name: "Kuwait", currency: "KWD", symbol: "KD", flag: "🇰🇼", provider: "STRIPE", checkoutSupported: false, aliases: ["KW", "KWT", "KUWAIT"], odometerUnit: "km" },
  { code: "BH", name: "Bahrain", currency: "BHD", symbol: "BD", flag: "🇧🇭", provider: "STRIPE", checkoutSupported: false, aliases: ["BH", "BHR", "BAHRAIN"], odometerUnit: "km" },
  { code: "OM", name: "Oman", currency: "OMR", symbol: "OMR", flag: "🇴🇲", provider: "STRIPE", checkoutSupported: false, aliases: ["OM", "OMN", "OMAN"], odometerUnit: "km" },
  { code: "QA", name: "Qatar", currency: "QAR", symbol: "QAR", flag: "🇶🇦", provider: "STRIPE", checkoutSupported: false, aliases: ["QA", "QAT", "QATAR"], odometerUnit: "km" },
  { code: "SA", name: "Saudi Arabia", currency: "SAR", symbol: "SAR", flag: "🇸🇦", provider: "STRIPE", checkoutSupported: false, aliases: ["SA", "SAU", "SAUDI ARABIA"], odometerUnit: "km" },
  { code: "CH", name: "Switzerland", currency: "CHF", symbol: "CHF", flag: "🇨🇭", provider: "STRIPE", checkoutSupported: false, aliases: ["CH", "CHE", "SWITZERLAND"], odometerUnit: "km" },
  { code: "NZ", name: "New Zealand", currency: "NZD", symbol: "NZ$", flag: "🇳🇿", provider: "STRIPE", checkoutSupported: false, aliases: ["NZ", "NZL", "NEW ZEALAND"], odometerUnit: "km" },
  { code: "HK", name: "Hong Kong", currency: "HKD", symbol: "HK$", flag: "🇭🇰", provider: "STRIPE", checkoutSupported: false, aliases: ["HK", "HKG", "HONG KONG"], odometerUnit: "km" },
  { code: "MY", name: "Malaysia", currency: "MYR", symbol: "RM", flag: "🇲🇾", provider: "STRIPE", checkoutSupported: false, aliases: ["MY", "MYS", "MALAYSIA"], odometerUnit: "km" },
  { code: "TH", name: "Thailand", currency: "THB", symbol: "฿", flag: "🇹🇭", provider: "STRIPE", checkoutSupported: false, aliases: ["TH", "THA", "THAILAND"], odometerUnit: "km" },
  { code: "ID", name: "Indonesia", currency: "IDR", symbol: "Rp", flag: "🇮🇩", provider: "STRIPE", checkoutSupported: false, aliases: ["ID", "IDN", "INDONESIA"], odometerUnit: "km" },
  { code: "PH", name: "Philippines", currency: "PHP", symbol: "₱", flag: "🇵🇭", provider: "STRIPE", checkoutSupported: false, aliases: ["PH", "PHL", "PHILIPPINES"], odometerUnit: "km" },
  { code: "VN", name: "Vietnam", currency: "VND", symbol: "₫", flag: "🇻🇳", provider: "STRIPE", checkoutSupported: false, aliases: ["VN", "VNM", "VIETNAM"], odometerUnit: "km" },
  { code: "BR", name: "Brazil", currency: "BRL", symbol: "R$", flag: "🇧🇷", provider: "STRIPE", checkoutSupported: false, aliases: ["BR", "BRA", "BRAZIL"], odometerUnit: "km" },
  { code: "MX", name: "Mexico", currency: "MXN", symbol: "MX$", flag: "🇲🇽", provider: "STRIPE", checkoutSupported: false, aliases: ["MX", "MEX", "MEXICO"], odometerUnit: "km" },
  { code: "ZA", name: "South Africa", currency: "ZAR", symbol: "R", flag: "🇿🇦", provider: "STRIPE", checkoutSupported: false, aliases: ["ZA", "ZAF", "SOUTH AFRICA"], odometerUnit: "km" },
  { code: "SE", name: "Sweden", currency: "SEK", symbol: "kr", flag: "🇸🇪", provider: "STRIPE", checkoutSupported: false, aliases: ["SE", "SWE", "SWEDEN"], odometerUnit: "km" },
  { code: "NO", name: "Norway", currency: "NOK", symbol: "kr", flag: "🇳🇴", provider: "STRIPE", checkoutSupported: false, aliases: ["NO", "NOR", "NORWAY"], odometerUnit: "km" },
  { code: "DK", name: "Denmark", currency: "DKK", symbol: "kr", flag: "🇩🇰", provider: "STRIPE", checkoutSupported: false, aliases: ["DK", "DNK", "DENMARK"], odometerUnit: "km" },
  { code: "PL", name: "Poland", currency: "PLN", symbol: "zł", flag: "🇵🇱", provider: "STRIPE", checkoutSupported: false, aliases: ["PL", "POL", "POLAND"], odometerUnit: "km" },
  { code: "AT", name: "Austria", currency: "EUR", symbol: "€", flag: "🇦🇹", provider: "STRIPE", checkoutSupported: false, aliases: ["AT", "AUT", "AUSTRIA"], odometerUnit: "km" },
  { code: "BE", name: "Belgium", currency: "EUR", symbol: "€", flag: "🇧🇪", provider: "STRIPE", checkoutSupported: false, aliases: ["BE", "BEL", "BELGIUM"], odometerUnit: "km" },
  { code: "PT", name: "Portugal", currency: "EUR", symbol: "€", flag: "🇵🇹", provider: "STRIPE", checkoutSupported: false, aliases: ["PT", "PRT", "PORTUGAL"], odometerUnit: "km" },
  { code: "FI", name: "Finland", currency: "EUR", symbol: "€", flag: "🇫🇮", provider: "STRIPE", checkoutSupported: false, aliases: ["FI", "FIN", "FINLAND"], odometerUnit: "km" },
  { code: "GR", name: "Greece", currency: "EUR", symbol: "€", flag: "🇬🇷", provider: "STRIPE", checkoutSupported: false, aliases: ["GR", "GRC", "GREECE"], odometerUnit: "km" },
  { code: "TR", name: "Turkey", currency: "TRY", symbol: "₺", flag: "🇹🇷", provider: "STRIPE", checkoutSupported: false, aliases: ["TR", "TUR", "TURKEY", "TURKIYE"], odometerUnit: "km" },
  { code: "CN", name: "China", currency: "CNY", symbol: "¥", flag: "🇨🇳", provider: "STRIPE", checkoutSupported: false, aliases: ["CN", "CHN", "CHINA"], odometerUnit: "km" },
  { code: "CL", name: "Chile", currency: "CLP", symbol: "$", flag: "🇨🇱", provider: "STRIPE", checkoutSupported: false, aliases: ["CL", "CHL", "CHILE"], odometerUnit: "km" },
  { code: "IS", name: "Iceland", currency: "ISK", symbol: "ISK", flag: "🇮🇸", provider: "STRIPE", checkoutSupported: false, aliases: ["IS", "ISL", "ICELAND"], odometerUnit: "km" },
  { code: "JO", name: "Jordan", currency: "JOD", symbol: "JOD", flag: "🇯🇴", provider: "STRIPE", checkoutSupported: false, aliases: ["JO", "JOR", "JORDAN"], odometerUnit: "km" },
  { code: "KE", name: "Kenya", currency: "KES", symbol: "KES", flag: "🇰🇪", provider: "STRIPE", checkoutSupported: false, aliases: ["KE", "KEN", "KENYA"], odometerUnit: "km" },
  { code: "NG", name: "Nigeria", currency: "NGN", symbol: "₦", flag: "🇳🇬", provider: "STRIPE", checkoutSupported: false, aliases: ["NG", "NGA", "NIGERIA"], odometerUnit: "km" },
  { code: "TN", name: "Tunisia", currency: "TND", symbol: "TND", flag: "🇹🇳", provider: "STRIPE", checkoutSupported: false, aliases: ["TN", "TUN", "TUNISIA"], odometerUnit: "km" },
  { code: "TW", name: "Taiwan", currency: "TWD", symbol: "NT$", flag: "🇹🇼", provider: "STRIPE", checkoutSupported: false, aliases: ["TW", "TWN", "TAIWAN"], odometerUnit: "km" },
];

export const GLOBAL_COUNTRIES: CountryCurrencyConfig[] = [
  ...SUPPORTED_COUNTRIES,
  ...GLOBAL_EXTRA_COUNTRIES,
];

export interface BackendCountryItem {
  country_code: string;
  name?: string;
  country_name?: string;
  default_currency?: string;
  currency_symbol?: string;
  default_odometer_unit?: string;
  checkout_enabled?: boolean;
  checkout_supported?: boolean;
  payment_config?: {
    primary_provider?: string;
  };
}

/**
 * Merges live backend country metadata from GET /api/v1/regions/ (`global_countries`)
 * with local alias/flag definitions while preserving fail-closed checkout flags.
 */
export function mergeCountriesFromBackend(
  backendCountries?: BackendCountryItem[] | null
): CountryCurrencyConfig[] {
  if (!Array.isArray(backendCountries) || backendCountries.length === 0) {
    return GLOBAL_COUNTRIES;
  }
  const merged = new Map<string, CountryCurrencyConfig>();
  for (const existing of GLOBAL_COUNTRIES) {
    merged.set(existing.code.toUpperCase(), { ...existing });
  }
  for (const item of backendCountries) {
    const code = (item.country_code || "").trim().toUpperCase();
    if (!code) continue;
    const prev = merged.get(code);
    const providerRaw = (item.payment_config?.primary_provider || prev?.provider || "STRIPE").toUpperCase();
    const provider: "STRIPE" | "RAZORPAY" = providerRaw === "RAZORPAY" ? "RAZORPAY" : "STRIPE";
    const odoRaw = (item.default_odometer_unit || prev?.odometerUnit || "km").toLowerCase();
    const odometerUnit: "km" | "mi" = odoRaw === "mi" ? "mi" : "km";
    const checkoutFlag =
      typeof item.checkout_enabled === "boolean"
        ? item.checkout_enabled
        : typeof item.checkout_supported === "boolean"
          ? item.checkout_supported
          : Boolean(prev?.checkoutSupported);
    merged.set(code, {
      code,
      name: item.name || item.country_name || prev?.name || code,
      currency: (item.default_currency || prev?.currency || "").toUpperCase(),
      symbol: item.currency_symbol || prev?.symbol || (item.default_currency || "").toUpperCase(),
      flag: prev?.flag || "🌐",
      provider,
      checkoutSupported: checkoutFlag,
      aliases: prev?.aliases || [code, (item.name || item.country_name || code).toUpperCase()],
      odometerUnit,
    });
  }
  return Array.from(merged.values());
}

let runtimeActiveCountries: Set<string> | null = null;
let runtimeActiveCurrencies: Set<string> | null = null;

/**
 * Hydrates live CountryGate-enabled countries & currencies from GET /api/v1/regions/.
 * When not yet hydrated, falls back strictly to baseline active markets (IN/GB -> INR/GBP).
 */
export function syncActiveMarketsFromBackend(
  supportedCountries: Array<{ country_code?: string; default_currency?: string }>
): void {
  const countries = new Set<string>();
  const currencies = new Set<string>();
  for (const item of supportedCountries || []) {
    const code = (item.country_code || "").trim().toUpperCase();
    const curr = (item.default_currency || "").trim().toUpperCase();
    if (code) countries.add(code);
    if (curr) currencies.add(curr);
  }
  if (countries.size > 0) {
    runtimeActiveCountries = countries;
    runtimeActiveCurrencies = currencies;
  }
}

export function getActiveCheckoutCurrencies(): ReadonlySet<string> {
  if (runtimeActiveCurrencies) return runtimeActiveCurrencies;
  return new Set(
    SUPPORTED_COUNTRIES.filter((c) => c.checkoutSupported).map((c) => c.currency.toUpperCase())
  );
}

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
for (const country of GLOBAL_COUNTRIES) {
  ALIAS_LOOKUP[country.code.toUpperCase()] = country;
  for (const alias of country.aliases) {
    ALIAS_LOOKUP[alias.trim().toUpperCase()] = country;
  }
}

const ZERO_DECIMAL_SET = new Set([
  "BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW",
  "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF",
]);
const THREE_DECIMAL_SET = new Set(["BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"]);

export function getCurrencyDecimalPlaces(currency: string): 0 | 2 | 3 {
  const clean = (currency || "").trim().toUpperCase();
  if (ZERO_DECIMAL_SET.has(clean)) return 0;
  if (THREE_DECIMAL_SET.has(clean)) return 3;
  return 2;
}

/**
 * Returns the matching country config if known globally, or null if unsupported.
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
 * Returns true if the destination country is enabled for live checkout via
 * CountryGate (or baseline IN/GB prior to backend hydration).
 */
export function isCountryCheckoutSupported(country: string): boolean {
  const conf = getCountryConfig(country);
  if (!conf) return false;
  if (runtimeActiveCountries) {
    return runtimeActiveCountries.has(conf.code.toUpperCase());
  }
  return Boolean(conf.checkoutSupported);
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
    return `Delivery to "${country}" is not yet supported for online checkout.`;
  }
  if (!isCountryCheckoutSupported(country)) {
    const activeList = Array.from(
      runtimeActiveCountries || new Set(["IN", "GB"])
    ).join(", ");
    return `Marketplace delivery, tax calculation, and checkout for ${conf.name} (${conf.currency}) are not yet enabled. Active checkout markets: ${activeList}.`;
  }
  return null;
}

/**
 * Returns the symbol for a given currency code.
 */
export function getCurrencySymbol(currency: string): string {
  const clean = (currency || "").trim().toUpperCase();
  const match = GLOBAL_COUNTRIES.find((c) => c.currency === clean);
  return match ? match.symbol : clean;
}

/**
 * Formats a monetary amount with the appropriate currency symbol and precision (0, 2, or 3 decimals).
 */
export function formatCurrencyAmount(
  amount: number | string | DecimalValue,
  currency: string
): string {
  const num = typeof amount === "number" ? amount : parseFloat(String(amount || 0));
  const validNum = isNaN(num) ? 0 : num;
  const symbol = getCurrencySymbol(currency);
  const decimals = getCurrencyDecimalPlaces(currency);
  return `${symbol} ${validNum.toFixed(decimals)}`;
}

type DecimalValue = { toString(): string };

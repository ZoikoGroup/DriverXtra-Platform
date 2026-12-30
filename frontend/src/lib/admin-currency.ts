import {
  formatCountryName as formatAdminCountryName,
  formatMinorAmount as formatAdminMinorAmount,
  formatMonetaryAmount as formatAdminMonetaryAmount,
  formatOdometer as formatAdminOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
  type TaxRegimeDisplay,
} from "./regional-formatting";

export {
  formatAdminCountryName,
  formatAdminMinorAmount,
  formatAdminMonetaryAmount,
  formatAdminOdometer,
  getTaxRegimeDisplay,
  normalizeCurrencyCode,
  type TaxRegimeDisplay,
};

export interface AdvertisingRevenueEntry {
  currency: string;
  amountMinor: number;
  formatted: string;
}

/**
 * Extracts per-currency advertising revenue entries strictly from `overview.revenue_by_currency`.
 * Never treats `total_revenue_minor` as a single combined monetary amount.
 */
export function getAdvertisingRevenueEntries(
  overview?: { revenue_by_currency?: Record<string, number> | null } | null
): AdvertisingRevenueEntry[] {
  const map = overview?.revenue_by_currency;
  if (!map || typeof map !== "object") {
    return [];
  }

  const priority: Record<string, number> = { INR: 0, GBP: 1 };
  return Object.entries(map)
    .map(([rawCode, rawMinor]) => ({
      currency: normalizeCurrencyCode(rawCode),
      amountMinor: typeof rawMinor === "number" && Number.isFinite(rawMinor) ? rawMinor : 0,
    }))
    .filter((entry) => Boolean(entry.currency))
    .sort((a, b) => {
      const pa = priority[a.currency] ?? 99;
      const pb = priority[b.currency] ?? 99;
      if (pa !== pb) return pa - pb;
      return a.currency.localeCompare(b.currency);
    })
    .map((entry) => ({
      currency: entry.currency,
      amountMinor: entry.amountMinor,
      formatted: formatAdminMinorAmount(entry.amountMinor, entry.currency),
    }));
}

export function formatAdvertisingRevenueSummary(
  overview?: { revenue_by_currency?: Record<string, number> | null } | null
): string {
  const entries = getAdvertisingRevenueEntries(overview);
  if (entries.length === 0) {
    return "No paid revenue";
  }
  return entries.map((e) => `${e.currency} ${e.formatted}`).join(" · ");
}

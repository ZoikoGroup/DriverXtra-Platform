import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  formatSearchPrice,
  formatSearchVehicleMileage,
  getSearchTaxLabel,
  matchesMarketFilter,
  resolveGlobalSearchMarket,
  resolveSearchRecordRegion,
} from "../src/lib/global-search";
import type { PrototypeUser } from "../src/lib/prototype-auth/types";

const PLATFORM_DIR = path.resolve(__dirname, "../src/components/platform");

function readPlatformComponent(filename: string): string {
  return fs.readFileSync(path.join(PLATFORM_DIR, filename), "utf-8");
}

function makeUser(overrides: Partial<PrototypeUser> = {}): PrototypeUser {
  return {
    id: "u-1",
    email: "buyer@driverxtra.com",
    fullName: "Test User",
    role: "CONSUMER",
    roleLabel: "Buyer",
    jurisdiction: "",
    tenantType: "INDIVIDUAL",
    activeRole: "BUYER",
    rawRoles: ["BUYER"],
    permissions: [],
    organisations: [],
    ...overrides,
  };
}

// ---------------------------------------------------------------------------
// 1. Authoritative Market Resolution (Never Fabricates IN or GB)
// ---------------------------------------------------------------------------
test("Resolves IN and GB buyer search markets from authoritative organisation context without fabricating defaults", () => {
  const inBuyer = makeUser({
    jurisdiction: "IN-KA",
    organisations: [
      {
        organisation_id: "org-in",
        organisation_name: "India Garage",
        organisation_slug: "in-g",
        organisation_type: "DEALER_GROUP",
        role: "OWNER",
        country: "IN",
        default_currency: "INR",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });
  const inMarket = resolveGlobalSearchMarket(inBuyer);
  assert.equal(inMarket.country, "IN");
  assert.equal(inMarket.countryName, "India");
  assert.equal(inMarket.expectedCurrency, "INR");
  assert.equal(inMarket.odometerUnit, "km");
  assert.equal(inMarket.taxScheme, "GST");

  const gbBuyer = makeUser({
    jurisdiction: "GB-ENG",
    organisations: [
      {
        organisation_id: "org-gb",
        organisation_name: "UK Motors",
        organisation_slug: "uk-m",
        organisation_type: "DEALER_GROUP",
        role: "OWNER",
        country: "GB",
        default_currency: "GBP",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });
  const gbMarket = resolveGlobalSearchMarket(gbBuyer);
  assert.equal(gbMarket.country, "GB");
  assert.equal(gbMarket.countryName, "United Kingdom");
  assert.equal(gbMarket.expectedCurrency, "GBP");
  assert.equal(gbMarket.odometerUnit, "mi");
  assert.equal(gbMarket.taxScheme, "VAT");

  const unknownUser = makeUser({ jurisdiction: "", organisations: [] });
  const unknownMarket = resolveGlobalSearchMarket(unknownUser);
  assert.equal(unknownMarket.country, null);
  assert.equal(unknownMarket.countryName, null);
  assert.equal(unknownMarket.expectedCurrency, null);
  assert.equal(unknownMarket.odometerUnit, null);
  assert.equal(unknownMarket.taxScheme, null);
});

// ---------------------------------------------------------------------------
// 2. Price Formatting, Missing & Unsupported Currency, No Cross-Conversion
// ---------------------------------------------------------------------------
test("Formats INR and GBP using listing currency and rejects missing or unsupported currencies explicitly", () => {
  const inPrice = formatSearchPrice("125000.00", "INR");
  assert.equal(inPrice.isValid, true);
  assert.equal(inPrice.formatted, "₹1,25,000");

  const ukPrice = formatSearchPrice("18500.50", "GBP");
  assert.equal(ukPrice.isValid, true);
  assert.equal(ukPrice.formatted, "£18,500.50");

  const missingPrice = formatSearchPrice("999.00", "");
  assert.equal(missingPrice.isValid, false);
  assert.equal(missingPrice.isMissing, true);
  assert.equal(missingPrice.formatted, "Currency missing");
  assert.equal(missingPrice.formatted.includes("₹"), false);
  assert.equal(missingPrice.formatted.includes("£"), false);

  const unsupportedPrice = formatSearchPrice("500.00", "USD");
  assert.equal(unsupportedPrice.isValid, false);
  assert.equal(unsupportedPrice.isUnsupported, true);
  assert.equal(unsupportedPrice.formatted, "Unsupported (USD)");
  assert.equal(unsupportedPrice.formatted.includes("₹"), false);
  assert.equal(unsupportedPrice.formatted.includes("£"), false);
});

// ---------------------------------------------------------------------------
// 3. Kilometres vs Miles & GST vs UK VAT Search Result Display
// ---------------------------------------------------------------------------
test("Displays km vs mi and GST vs UK VAT accurately from listing metadata without cross-labeling", () => {
  assert.equal(
    formatSearchVehicleMileage(42500, { country: "IN", currency: "INR", odometerUnit: "km" }),
    "42,500 km"
  );
  assert.equal(
    formatSearchVehicleMileage(28000, { country: "GB", currency: "GBP", odometerUnit: "mi" }),
    "28,000 mi"
  );
  assert.equal(
    formatSearchVehicleMileage(15000, { country: null, currency: null, odometerUnit: null }),
    "15,000 (unit unknown)"
  );

  assert.equal(
    getSearchTaxLabel({ currency: "INR", country: "IN", hsnCode: "87083000", rate: "18.00" }),
    "GST"
  );
  assert.equal(
    getSearchTaxLabel({ currency: "GBP", country: "GB", rate: "20.00" }),
    "UK VAT"
  );
  assert.equal(
    getSearchTaxLabel({ currency: null, country: null }),
    null
  );
});

// ---------------------------------------------------------------------------
// 4. Market Isolation & Mixed-Currency Safety
// ---------------------------------------------------------------------------
test("Market filtering isolates IN vs GB listings and detects cross-market and currency mismatches", () => {
  const inPartRegion = resolveSearchRecordRegion({ country: "IN", currency: "INR", userCountry: "IN" });
  const gbPartRegion = resolveSearchRecordRegion({ country: "GB", currency: "GBP", userCountry: "IN" });
  const mismatchRegion = resolveSearchRecordRegion({ country: "IN", currency: "GBP", userCountry: "IN" });
  const unknownRegion = resolveSearchRecordRegion({ country: null, currency: null, userCountry: "IN" });

  assert.equal(inPartRegion.isCrossMarketForUser, false);
  assert.equal(gbPartRegion.isCrossMarketForUser, true);
  assert.equal(mismatchRegion.hasCurrencyMismatch, true);

  assert.equal(matchesMarketFilter({ type: "marketplace_part", region: inPartRegion }, "IN"), true);
  assert.equal(matchesMarketFilter({ type: "marketplace_part", region: gbPartRegion }, "IN"), false);
  assert.equal(matchesMarketFilter({ type: "marketplace_part", region: mismatchRegion }, "IN"), false);
  assert.equal(matchesMarketFilter({ type: "marketplace_part", region: unknownRegion }, "IN"), false);

  // Global OEM reference catalogue remains accessible; user-market garage vehicles match country if known
  assert.equal(matchesMarketFilter({ type: "catalogue_part", region: unknownRegion }, "IN"), true);
  assert.equal(matchesMarketFilter({ type: "catalogue_part", region: unknownRegion }, "GB"), true);
  assert.equal(
    matchesMarketFilter(
      { type: "garage_vehicle", region: resolveSearchRecordRegion({ country: "GB", odometerUnit: "mi" }) },
      "IN"
    ),
    false
  );
});

// ---------------------------------------------------------------------------
// 5. Static Guards Against Hardcoded Currency Regression & Broken Navigation
// ---------------------------------------------------------------------------
test("GlobalSearch component removes hardcoded ₹ formatting, supports workshops, and passes seller subtabs", () => {
  const src = readPlatformComponent("GlobalSearch.tsx");
  assert.equal(src.includes("₹{Number("), false);
  assert.equal(src.includes("formatSearchPrice("), true);
  assert.equal(src.includes("formatSearchVehicleMileage("), true);
  assert.equal(src.includes("getSearchTaxLabel("), true);
  assert.equal(src.includes("api.workshops"), true);
  assert.equal(src.includes("workshops_browse"), true);
  assert.equal(src.includes('subtab: "vehicles"'), true);
  assert.equal(src.includes('subtab: "parts"'), true);
  assert.equal(src.includes("useMarket"), true);
  assert.equal(src.includes("presentment_country"), true);
});

test("MarketContext override dynamically updates resolveGlobalSearchMarket and presentment display", () => {
  const gbUser = makeUser({ jurisdiction: "GB-ENG" });
  const overridden = resolveGlobalSearchMarket(gbUser, "IN");
  assert.equal(overridden.country, "IN");
  assert.equal(overridden.expectedCurrency, "INR");
  assert.equal(overridden.odometerUnit, "km");
  assert.equal(overridden.taxScheme, "GST");
});

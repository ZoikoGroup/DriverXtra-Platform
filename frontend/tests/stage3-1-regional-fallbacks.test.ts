import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { formatAdminOdometer } from "../src/lib/admin-currency";
import {
  resolveAddressInitialCountry,
  resolveBuyerRegionContext,
} from "../src/lib/buyer-currency";
import { resolveGlobalSearchMarket } from "../src/lib/global-search";
import {
  buildWorkshopProfileFormDefaults,
  getWorkshopLocationDisplayLabel,
  resolveWorkshopRegionContext,
} from "../src/lib/workshop-currency";
import type { BackendOrganisationSummary } from "../src/lib/api/client";
import type { PrototypeUser } from "../src/lib/prototype-auth/types";

const PLATFORM_DIR = path.resolve(__dirname, "../src/components/platform");

function readPlatformComponent(filename: string): string {
  return fs.readFileSync(path.join(PLATFORM_DIR, filename), "utf-8");
}

function makeOrg(
  id: string,
  country: string,
  currency: string,
  unit: string
): BackendOrganisationSummary {
  return {
    organisation_id: id,
    organisation_name: `Org ${country}`,
    organisation_slug: `org-${id}`,
    organisation_type: "DEALER_GROUP",
    country,
    jurisdiction: country === "IN" ? "IN-MH" : country === "GB" ? "GB-ENG" : "",
    default_currency: currency,
    default_odometer_unit: unit,
    role: "OWNER",
    joined_at: "2026-01-01T00:00:00Z",
  };
}

function makeUser(orgs: BackendOrganisationSummary[], jurisdiction = ""): PrototypeUser {
  return {
    id: "u-stage31",
    email: "buyer@driverxtra.com",
    fullName: "Stage 3.1 User",
    role: "CONSUMER",
    roleLabel: "Buyer",
    jurisdiction,
    tenantType: "INDIVIDUAL",
    activeRole: "BUYER",
    rawRoles: ["BUYER"],
    permissions: [],
    organisations: orgs,
  };
}

// ---------------------------------------------------------------------------
// 1. Delivery Address Country Resolution & CartDrawer Safety
// ---------------------------------------------------------------------------
test("Delivery address initial country resolves IN/GB cleanly and stays blank when unknown or ambiguous", () => {
  const inBuyer = makeUser([makeOrg("org-in", "IN", "INR", "km")], "IN-MH");
  const gbBuyer = makeUser([makeOrg("org-gb", "GB", "GBP", "mi")], "GB-ENG");
  const unknownBuyer = makeUser([], "");
  const ambiguousBuyer = makeUser(
    [makeOrg("org-in", "IN", "INR", "km"), makeOrg("org-gb", "GB", "GBP", "mi")],
    "IN-MH"
  );

  assert.equal(resolveAddressInitialCountry(inBuyer), "India");
  assert.equal(resolveAddressInitialCountry(gbBuyer), "United Kingdom");
  assert.equal(resolveAddressInitialCountry(unknownBuyer), "");
  assert.equal(resolveAddressInitialCountry(ambiguousBuyer), "");

  // Explicit checkout delivery country overrides ambiguous/unknown context
  assert.equal(resolveAddressInitialCountry(ambiguousBuyer, "GB"), "United Kingdom");
  assert.equal(resolveAddressInitialCountry(unknownBuyer, "IN"), "India");
});

test("AddressBookSection, AddressFormModal, and CartDrawer remove silent India defaults", () => {
  const modalSrc = readPlatformComponent("AddressFormModal.tsx");
  const bookSrc = readPlatformComponent("AddressBookSection.tsx");
  const cartSrc = readPlatformComponent("CartDrawer.tsx");

  assert.equal(modalSrc.includes('initialCountry = "India"'), false);
  assert.equal(modalSrc.includes('|| "India"'), false);
  assert.equal(modalSrc.includes('selectedCountryConfig?.code || "IN"'), false);
  assert.equal(modalSrc.includes('<option value="">Select country...</option>'), true);
  assert.equal(bookSrc.includes('initialCountryForNew = "India"'), false);
  assert.equal(bookSrc.includes("resolveAddressInitialCountry"), true);
  assert.equal(
    cartSrc.includes('hasDeliveryCountry ? shippingForm.shipping_country : ""'),
    true
  );
});

// ---------------------------------------------------------------------------
// 2. Workshop Landing Regional Defaults
// ---------------------------------------------------------------------------
test("Workshop profile form defaults preserve IN/GB values and never invent GB, 20.0%, or UK", () => {
  const inRegion = resolveWorkshopRegionContext({
    explicitCountry: "IN",
  });
  const inDefaults = buildWorkshopProfileFormDefaults(
    {
      business_name: "Bengaluru Motors",
      country: "IN",
      city: "Bengaluru",
      is_tax_registered: true,
      default_tax_rate_percent: "18.00",
    },
    inRegion,
    "in@workshop.test"
  );
  assert.equal(inDefaults.country, "IN");
  assert.equal(inDefaults.default_tax_rate_percent, 18);
  assert.equal(getWorkshopLocationDisplayLabel(inDefaults.city, inRegion), "Bengaluru");

  const gbRegion = resolveWorkshopRegionContext({
    explicitCountry: "GB",
  });
  const gbDefaults = buildWorkshopProfileFormDefaults(
    {
      business_name: "London Garage",
      country: "GB",
      city: "",
      is_tax_registered: true,
      default_tax_rate_percent: "20.00",
    },
    gbRegion,
    "uk@workshop.test"
  );
  assert.equal(gbDefaults.country, "GB");
  assert.equal(gbDefaults.default_tax_rate_percent, 20);
  assert.equal(getWorkshopLocationDisplayLabel(gbDefaults.city, gbRegion), "United Kingdom");

  const unknownRegion = resolveWorkshopRegionContext({});
  const unknownDefaults = buildWorkshopProfileFormDefaults(
    {
      business_name: "Legacy Unset Workshop",
      country: "",
      city: "",
      is_tax_registered: false,
    },
    unknownRegion,
    "legacy@workshop.test"
  );
  assert.equal(unknownDefaults.country, "");
  assert.equal(unknownDefaults.default_tax_rate_percent, 0);
  assert.equal(getWorkshopLocationDisplayLabel(unknownDefaults.city, unknownRegion), "Location unset");

  const wsSrc = readPlatformComponent("WorkshopLandingView.tsx");
  assert.equal(wsSrc.includes('profData.country || "GB"'), false);
  assert.equal(wsSrc.includes(": 20.0"), false);
  assert.equal(wsSrc.includes('{profile?.city || "UK"}'), false);
});

// ---------------------------------------------------------------------------
// 3. Buyer Multi-Organisation Ambiguity
// ---------------------------------------------------------------------------
test("resolveBuyerRegionContext handles single-market, same-market multi-org, and conflicting IN/GB memberships", () => {
  const inOnly = makeUser([makeOrg("1", "IN", "INR", "km")]);
  const inRes = resolveBuyerRegionContext(inOnly);
  assert.equal(inRes.countryCode, "IN");
  assert.equal(inRes.currency, "INR");
  assert.equal(Boolean(inRes.isAmbiguous), false);

  const gbOnly = makeUser([makeOrg("2", "GB", "GBP", "mi")]);
  const gbRes = resolveBuyerRegionContext(gbOnly);
  assert.equal(gbRes.countryCode, "GB");
  assert.equal(gbRes.currency, "GBP");
  assert.equal(Boolean(gbRes.isAmbiguous), false);

  const sameMarketMulti = makeUser([
    makeOrg("3a", "GB", "GBP", "mi"),
    makeOrg("3b", "GB", "GBP", "mi"),
  ]);
  assert.equal(resolveBuyerRegionContext(sameMarketMulti).countryCode, "GB");
  assert.equal(Boolean(resolveBuyerRegionContext(sameMarketMulti).isAmbiguous), false);

  const conflictingMulti = makeUser(
    [makeOrg("4a", "IN", "INR", "km"), makeOrg("4b", "GB", "GBP", "mi")],
    "IN-MH"
  );
  const ambigRes = resolveBuyerRegionContext(conflictingMulti);
  assert.equal(ambigRes.countryCode, null);
  assert.equal(ambigRes.currency, null);
  assert.equal(ambigRes.odometerUnit, null);
  assert.equal(ambigRes.isAmbiguous, true);

  // Explicit override still works
  assert.equal(resolveBuyerRegionContext(conflictingMulti, "GB").countryCode, "GB");

  // Global Search does not pick organisations[0] when memberships conflict
  assert.equal(resolveGlobalSearchMarket(conflictingMulti).country, null);

  const browseSrc = readPlatformComponent("MarketplaceBrowseView.tsx");
  assert.equal(browseSrc.includes("buyerRegion.isAmbiguous"), true);
});

// ---------------------------------------------------------------------------
// 4. Admin Workshop Oversight Odometer
// ---------------------------------------------------------------------------
test("Admin Workshop Oversight uses formatAdminOdometer for km, mi, and unknown units", () => {
  assert.equal(formatAdminOdometer(42500, "km", "IN"), "42,500 km");
  assert.equal(formatAdminOdometer(42500, null, "IN"), "42,500 km");
  assert.equal(formatAdminOdometer(31200, "mi", "GB"), "31,200 mi");
  assert.equal(formatAdminOdometer(31200, null, "GB"), "31,200 mi");
  assert.equal(formatAdminOdometer(18400, null, null), "18,400");

  const adminWsSrc = readPlatformComponent("AdminWorkshopOversightView.tsx");
  assert.equal(adminWsSrc.includes('selectedBooking.odometer_unit || "mi"'), false);
  assert.equal(adminWsSrc.includes("formatAdminOdometer("), true);
});

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  findCurrencyMismatchedListings,
  formatSellerCountryName,
  formatSellerMinorAmount,
  formatSellerMonetaryAmount,
  formatSellerOdometer,
  getSellerPartPricingDisplay,
  groupAdvertisingTotalsByCurrency,
  resolveSellerRegionContext,
} from "../src/lib/seller-currency";
import { resolvePaymentProvider } from "../src/lib/payment-helpers";

const PLATFORM_DIR = path.resolve(__dirname, "../src/components/platform");

function readPlatformComponent(filename: string): string {
  return fs.readFileSync(path.join(PLATFORM_DIR, filename), "utf-8");
}

// ---------------------------------------------------------------------------
// 1. Indian Seller Inventory & Regional Context (INR, km, GST, HSN)
// ---------------------------------------------------------------------------
test("Indian seller resolves INR, km odometer, GST scheme, and GSTIN/PIN metadata", () => {
  const ctx = resolveSellerRegionContext({
    organisations: [
      {
        organisation_id: "org-in-dealer",
        organisation_name: "Mumbai Motors Pvt Ltd",
        organisation_slug: "mumbai-motors",
        organisation_type: "DEALER_GROUP",
        country: "IN",
        jurisdiction: "IN-MH",
        default_currency: "INR",
        default_odometer_unit: "km",
        role: "OWNER",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });

  assert.equal(ctx.countryCode, "IN");
  assert.equal(ctx.currency, "INR");
  assert.equal(ctx.currencySymbol, "₹");
  assert.equal(ctx.odometerUnit, "km");
  assert.equal(ctx.taxScheme, "GST");
  assert.equal(ctx.postcodeLabel, "PIN Code");
  assert.equal(ctx.taxIdLabel, "GSTIN Number");

  assert.equal(
    formatSellerMonetaryAmount("4250000.00", ctx.currency, {
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    }),
    "₹42,50,000"
  );
  assert.equal(formatSellerOdometer(32000, ctx.odometerUnit, ctx.countryCode), "32,000 km");
  assert.equal(formatSellerCountryName("IN"), "India");

  const partDisplay = getSellerPartPricingDisplay({
    price: "3500.00",
    compare_at_price: "4200.00",
    currency: "INR",
    country: "IN",
    hsn_code: "8708",
    gst_rate: "28.00",
    gst_amount: "980.00",
    total_price: "4480.00",
  });
  assert.equal(partDisplay.isIndianGst, true);
  assert.equal(partDisplay.isUkVat, false);
  assert.equal(partDisplay.taxInfo.label, "GST");
  assert.equal(partDisplay.taxAmountFormatted, "₹980.00");
  assert.equal(partDisplay.totalPriceFormatted, "₹4,480.00");
});

// ---------------------------------------------------------------------------
// 2. UK Seller Inventory & Regional Context (GBP, mi, UK VAT)
// ---------------------------------------------------------------------------
test("UK seller resolves GBP, miles odometer, UK VAT scheme, and VAT/Postcode metadata", () => {
  const ctx = resolveSellerRegionContext({
    organisations: [
      {
        organisation_id: "org-gb-dealer",
        organisation_name: "Mayfair Autos Ltd",
        organisation_slug: "mayfair-autos",
        organisation_type: "DEALER_GROUP",
        country: "GB",
        jurisdiction: "GB-ENG",
        default_currency: "GBP",
        default_odometer_unit: "mi",
        role: "OWNER",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });

  assert.equal(ctx.countryCode, "GB");
  assert.equal(ctx.currency, "GBP");
  assert.equal(ctx.currencySymbol, "£");
  assert.equal(ctx.odometerUnit, "mi");
  assert.equal(ctx.taxScheme, "VAT");
  assert.equal(ctx.postcodeLabel, "Postal Code");
  assert.equal(ctx.taxIdLabel, "VAT Registration Number");

  assert.equal(formatSellerMonetaryAmount("23500.00", ctx.currency), "£23,500.00");
  assert.equal(formatSellerOdometer(45000, ctx.odometerUnit, ctx.countryCode), "45,000 mi");
  assert.equal(formatSellerCountryName("GB"), "United Kingdom");

  const ukZeroRated = getSellerPartPricingDisplay({
    price: "150.00",
    currency: "GBP",
    country: "GB",
    gst_rate: "0.00",
    gst_amount: "0.00",
    total_price: "150.00",
    tax_breakdown: {
      price_before_gst: 150,
      gst_rate: 0,
      gst_amount: 0,
      tax_scheme: "VAT",
      tax_type: "ZERO_RATED",
      statutory_category: "ZERO_RATED",
      vat_rate: 0,
      vat_amount: 0,
      total_price: 150,
    },
  });
  assert.equal(ukZeroRated.isUkVat, true);
  assert.equal(ukZeroRated.isIndianGst, false);
  assert.equal(ukZeroRated.taxInfo.label, "UK VAT");
  assert.equal(ukZeroRated.taxInfo.rateLabel, "0% (Zero-Rated)");
});

// ---------------------------------------------------------------------------
// 3. Missing Currency Safety (No Silent GB/GBP or IN/INR Fabrication)
// ---------------------------------------------------------------------------
test("Missing regional context and missing currency never invent GBP or INR symbols", () => {
  const unknownCtx = resolveSellerRegionContext({});
  assert.equal(unknownCtx.countryCode, null);
  assert.equal(unknownCtx.currency, null);
  assert.equal(unknownCtx.odometerUnit, null);
  assert.equal(unknownCtx.taxScheme, null);

  assert.equal(formatSellerMonetaryAmount("1999.00", undefined), "1,999.00");
  assert.equal(formatSellerMinorAmount(5000, null), "50.00");
  assert.equal(formatSellerOdometer(12000, null, null), "12,000");
});

// ---------------------------------------------------------------------------
// 4. Advertising Revenue / Spend Separated by Currency & Gateway Routing
// ---------------------------------------------------------------------------
test("Advertising budgets and spend stay strictly separated between GBP and INR", () => {
  const grouped = groupAdvertisingTotalsByCurrency([
    { currency: "GBP", amountMinor: 3500 },
    { currency: "INR", amountMinor: 350000 },
    { currency: "GBP", amountMinor: 6000 },
  ]);

  assert.equal(grouped.groups.length, 2);
  assert.deepEqual(grouped.groups[0], {
    currency: "GBP",
    amountMinor: 9500,
    formatted: "£95.00",
  });
  assert.deepEqual(grouped.groups[1], {
    currency: "INR",
    amountMinor: 350000,
    formatted: "₹3,500.00",
  });
  assert.equal(grouped.summaryText, "£95.00 + ₹3,500.00");

  assert.equal(groupAdvertisingTotalsByCurrency([]).summaryText, "—");

  const mismatched = findCurrencyMismatchedListings(
    [
      { id: "v1", currency: "INR", title: "INR SUV" },
      { id: "v2", currency: "GBP", title: "UK Saloon" },
    ],
    "INR"
  );
  assert.deepEqual(
    mismatched.map((m) => m.id),
    ["v2"]
  );

  assert.equal(resolvePaymentProvider(null, "INR").provider, "RAZORPAY");
  assert.equal(resolvePaymentProvider(null, "GBP").provider, "STRIPE");
  assert.equal(resolvePaymentProvider(null, "").provider, null);
});

// ---------------------------------------------------------------------------
// 5. Static Component Guards Across Seller Dashboard
// ---------------------------------------------------------------------------
test("SellerInventoryView removes hardcoded currency/mileage defaults and gates HSN/GST away from UK parts", () => {
  const src = readPlatformComponent("SellerInventoryView.tsx");
  assert.ok(!src.includes('v.currency || "GBP"'));
  assert.ok(!src.includes('p.currency || "INR"'));
  assert.ok(!src.includes('priceHistoryPart.currency || "INR"'));
  assert.ok(!src.includes('enq.listing_details?.currency || "GBP"'));
  assert.ok(!src.includes('location_city || "UK"'));
  assert.ok(!src.includes("Mileage (mi)"));
  assert.ok(src.includes("getSellerPartPricingDisplay"));
  assert.ok(src.includes("formatSellerOdometer"));
  assert.ok(src.includes("Calculated by UK Tax Engine"));
});

test("BulkUploadModal passes organisation context to CSV templates and avoids hardcoded UK MOT / Indian HSN assumptions", () => {
  const src = readPlatformComponent("BulkUploadModal.tsx");
  assert.ok(src.includes("organisation_id: selectedOrgId || undefined"));
  assert.ok(!src.includes("VIN, Make, Model, MOT"));
  assert.ok(src.includes("MPN, Brand, UK VAT & Pricing"));
});

test("SellerVehicleOrdersOffersSection and SellerOrdersView preserve historical offer/order currencies and tax regimes", () => {
  const offersSrc = readPlatformComponent("SellerVehicleOrdersOffersSection.tsx");
  assert.ok(!offersSrc.includes("£{"), "Must not hardcode £ symbol before prices");
  assert.ok(!offersSrc.includes("for £$"), "Must not hardcode £ in confirm prompt");
  assert.ok(!offersSrc.includes("Amount (£)"), "Counteroffer label must use dynamic currency symbol");
  assert.ok(offersSrc.includes("formatSellerMonetaryAmount"));

  const ordersSrc = readPlatformComponent("SellerOrdersView.tsx");
  assert.ok(!ordersSrc.includes('|| "INR"'), "Refund modals must not silently fall back to INR");
  assert.ok(!ordersSrc.includes("Total Statutory GST:"), "Order modal must adapt between GST and UK VAT");
  assert.ok(ordersSrc.includes("getTaxRegimeDisplay"));
});

test("SellerAdvertisingView, CreateCampaignModal, and Phase2SellerOnboardingView respect seller market without silent defaults", () => {
  const adsSrc = readPlatformComponent("SellerAdvertisingView.tsx");
  assert.ok(!adsSrc.includes('campaign.currency || "INR"'));
  assert.ok(adsSrc.includes("groupAdvertisingTotalsByCurrency"));
  assert.ok(adsSrc.includes("resolvePaymentProvider"));

  const createCampaignSrc = readPlatformComponent("CreateCampaignModal.tsx");
  assert.ok(!createCampaignSrc.includes('useState<"GB" | "IN">("GB")'));
  assert.ok(createCampaignSrc.includes("findCurrencyMismatchedListings"));

  const onboardingSrc = readPlatformComponent("Phase2SellerOnboardingView.tsx");
  assert.ok(!onboardingSrc.includes('useState("United Kingdom")'));
  assert.ok(!onboardingSrc.includes('app.business_country || "United Kingdom"'));
  assert.ok(onboardingSrc.includes("resolveSellerRegionContext"));
});

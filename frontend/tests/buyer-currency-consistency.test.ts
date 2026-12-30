import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  deriveCurrencyFromCountryOrNull,
  formatAnnualDistance,
  formatBuyerCountryName,
  formatBuyerMonetaryAmount,
  formatBuyerOdometer,
  formatSubtotalsByCurrency,
  getCurrencyPrefixSymbol,
  getPartTaxDisplay,
  getRegionalPhonePlaceholder,
  isSupportedCheckoutCurrency,
  resolveBuyerRegionContext,
  summarizeCartCurrencies,
} from "../src/lib/buyer-currency";
import { resolvePaymentProvider } from "../src/lib/payment-helpers";

const PLATFORM_DIR = path.resolve(__dirname, "../src/components/platform");
const CONTEXT_DIR = path.resolve(__dirname, "../src/context");

function readPlatformComponent(filename: string): string {
  return fs.readFileSync(path.join(PLATFORM_DIR, filename), "utf-8");
}

// ---------------------------------------------------------------------------
// 1. Indian buyer with INR listings (INR, km, Indian GST, +91)
// ---------------------------------------------------------------------------
test("Indian buyer region context, INR vehicle/part listings, km odometer, and GST display work accurately", () => {
  const inRegion = resolveBuyerRegionContext({
    jurisdiction: "IN-MH",
    organisations: [
      {
        organisation_id: "org-in-1",
        organisation_name: "Mumbai Fleet",
        organisation_slug: "mumbai-fleet",
        organisation_type: "BUYER",
        role: "OWNER",
        country: "IN",
        jurisdiction: "IN-MH",
        default_currency: "INR",
        default_odometer_unit: "km",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });
  assert.deepEqual(inRegion, {
    countryCode: "IN",
    currency: "INR",
    odometerUnit: "km",
  });

  assert.equal(
    formatBuyerMonetaryAmount("1450000.00", "INR", { minimumFractionDigits: 0, maximumFractionDigits: 2 }),
    "₹14,50,000"
  );
  assert.equal(formatBuyerOdometer(38500, "km", "IN"), "38,500 km");
  assert.equal(formatBuyerCountryName("IN"), "India");
  assert.equal(getRegionalPhonePlaceholder("INR", "IN"), "+91 98765 43210");
  assert.equal(getCurrencyPrefixSymbol("INR"), "₹");

  const inPart = getPartTaxDisplay({
    price: "1000.00",
    compare_at_price: "1200.00",
    currency: "INR",
    country: "IN",
    hsn_code: "8708",
    gst_rate: "28.00",
    gst_amount: "280.00",
    total_price: "1280.00",
    tax_breakdown: {
      tax_scheme: "GST",
      price_before_gst: "1000.00",
      gst_rate: "28.00",
      gst_amount: "280.00",
      total_price: "1280.00",
      tax_type: "INTRA_STATE",
      cgst_amount: "140.00",
      sgst_amount: "140.00",
      igst_amount: "0.00",
    },
  });

  assert.equal(inPart.basePriceFormatted, "₹1,000.00");
  assert.equal(inPart.compareAtFormatted, "₹1,200.00");
  assert.equal(inPart.taxAmountFormatted, "₹280.00");
  assert.equal(inPart.totalPriceFormatted, "₹1,280.00");
  assert.equal(inPart.badgeSubtext, "incl. GST");
  assert.equal(inPart.isIndianGst, true);
  assert.equal(inPart.isUkVat, false);
  assert.equal(inPart.cgstFormatted, "₹140.00");
  assert.equal(inPart.sgstFormatted, "₹140.00");
  assert.equal(inPart.taxInfo.label, "GST");
});

// ---------------------------------------------------------------------------
// 2 & 3. UK buyer with GBP listings & Indian GST vs UK VAT distinctions
// ---------------------------------------------------------------------------
test("UK buyer context, GBP vehicle/part listings, mi odometer, and all UK VAT regimes never fall back to GST", () => {
  const ukRegion = resolveBuyerRegionContext({
    organisations: [
      {
        organisation_id: "org-gb-1",
        organisation_name: "London Motors",
        organisation_slug: "london-motors",
        organisation_type: "BUYER",
        role: "OWNER",
        country: "GB",
        default_currency: "GBP",
        default_odometer_unit: "mi",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });
  assert.deepEqual(ukRegion, {
    countryCode: "GB",
    currency: "GBP",
    odometerUnit: "mi",
  });

  assert.equal(
    formatBuyerMonetaryAmount("22500.00", "GBP", { minimumFractionDigits: 0, maximumFractionDigits: 2 }),
    "£22,500"
  );
  assert.equal(formatBuyerOdometer(19400, "mi", "GB"), "19,400 mi");
  assert.equal(formatBuyerCountryName("GB"), "United Kingdom");
  assert.equal(getRegionalPhonePlaceholder("GBP", "GB"), "+44 7123 456789");
  assert.equal(getCurrencyPrefixSymbol("GBP"), "£");

  const ukStandardPart = getPartTaxDisplay({
    price: "100.00",
    currency: "GBP",
    country: "GB",
    tax_breakdown: {
      tax_scheme: "VAT",
      price_before_gst: "100.00",
      gst_rate: "20.00",
      vat_rate: "20.00",
      gst_amount: "20.00",
      vat_amount: "20.00",
      total_price: "120.00",
      tax_type: "UK_VAT",
      document_type: "TAX_INVOICE",
      statutory_category: "STANDARD",
    },
  });
  assert.equal(ukStandardPart.isUkVat, true);
  assert.equal(ukStandardPart.isIndianGst, false);
  assert.equal(ukStandardPart.badgeSubtext, "incl. VAT");
  assert.equal(ukStandardPart.taxAmountFormatted, "£20.00");
  assert.equal(ukStandardPart.totalPriceFormatted, "£120.00");
  assert.equal(ukStandardPart.taxInfo.summary, "UK Standard VAT (20%)");

  const ukZeroPart = getPartTaxDisplay({
    price: "85.00",
    currency: "GBP",
    country: "GB",
    tax_breakdown: {
      tax_scheme: "VAT",
      price_before_gst: "85.00",
      gst_rate: "0.00",
      vat_rate: "0.00",
      gst_amount: "0.00",
      vat_amount: "0.00",
      total_price: "85.00",
      tax_type: "ZERO_RATED",
      document_type: "TAX_INVOICE",
      statutory_category: "ZERO_RATED",
    },
  });
  assert.equal(ukZeroPart.isUkVat, true);
  assert.equal(ukZeroPart.badgeSubtext, "0% VAT (Zero-Rated)");
  assert.equal(ukZeroPart.taxAmountFormatted, "£0.00");
  assert.equal(ukZeroPart.totalPriceFormatted, "£85.00");

  const ukUnregPart = getPartTaxDisplay({
    price: "45.00",
    currency: "GBP",
    country: "GB",
    tax_breakdown: {
      tax_scheme: "VAT",
      price_before_gst: "45.00",
      gst_rate: "0.00",
      vat_rate: "0.00",
      gst_amount: "0.00",
      vat_amount: "0.00",
      total_price: "45.00",
      tax_type: "UNREGISTERED",
      document_type: "COMMERCIAL_INVOICE",
      statutory_category: "UNREGISTERED",
    },
  });
  assert.equal(ukUnregPart.isUkVat, true);
  assert.equal(ukUnregPart.badgeSubtext, "No VAT (Commercial Invoice)");
  assert.match(ukUnregPart.taxInfo.summary, /Commercial Invoice/);

  // Marketplace & Favourites never compute 18% GST independently on frontend
  const mpSrc = readPlatformComponent("MarketplaceBrowseView.tsx");
  const favSrc = readPlatformComponent("BuyerFavouritesView.tsx");
  assert.equal(/1\.18/.test(mpSrc), false);
  assert.equal(/0\.18/.test(mpSrc), false);
  assert.equal(/1\.18/.test(favSrc), false);
  assert.equal(/0\.18/.test(favSrc), false);
  assert.match(mpSrc, /getPartTaxDisplay/);
  assert.match(favSrc, /getPartTaxDisplay/);
});

// ---------------------------------------------------------------------------
// 4. Vehicle offers and historical orders preserve transaction currency
// ---------------------------------------------------------------------------
test("Buyer vehicle offers, enquiries, and historical orders preserve transaction currency without £/INR hardcoding", () => {
  const offersSrc = readPlatformComponent("BuyerVehicleOrdersOffersSection.tsx");
  assert.equal(/£\{/.test(offersSrc), false);
  assert.equal(/₹\{/.test(offersSrc), false);
  assert.match(offersSrc, /formatBuyerMonetaryAmount\(latestProp\?\.offered_price \|\| 0,\s*offer\.currency/);
  assert.match(offersSrc, /formatBuyerMonetaryAmount\(order\.agreed_price,\s*order\.currency/);

  const ordersSrc = readPlatformComponent("BuyerOrdersView.tsx");
  assert.equal(/<span>GST:<\/span>/.test(ordersSrc), false);
  assert.match(ordersSrc, /getTaxRegimeDisplay\(null,\s*\{\s*currency:\s*order\.currency\s*\}\)\.label/);
  assert.match(ordersSrc, /session\.currency \|\| order\.currency \|\| ""/);

  const enqSrc = readPlatformComponent("BuyerEnquiriesView.tsx");
  assert.equal(/£\{/.test(enqSrc), false);
  assert.match(enqSrc, /formatBuyerMonetaryAmount\(\s*enq\.listing_details\?\.price,\s*enq\.listing_details\?\.currency/);
});

// ---------------------------------------------------------------------------
// 5. Workshop bookings with different currencies & GST/VAT labels
// ---------------------------------------------------------------------------
test("BuyerWorkshopsView uses booking/quotation/settlement currency and GST/VAT labels consistently", () => {
  const wsSrc = readPlatformComponent("BuyerWorkshopsView.tsx");
  assert.equal(/£\{/.test(wsSrc), false);
  assert.equal(/₹\{/.test(wsSrc), false);
  assert.equal(/\|\| "UK"/.test(wsSrc), false);
  assert.match(wsSrc, /formatBuyerMonetaryAmount\(\s*bk\.active_quotation\.total_amount,\s*bk\.active_quotation\.currency \|\| bk\.currency/);
  assert.match(wsSrc, /getTaxRegimeDisplay\(null,\s*\{\s*currency:\s*currentInvoice\.currency\s*\}\)\.label/);
  assert.match(wsSrc, /getTaxRegimeDisplay\(null,\s*\{\s*currency:\s*bk\.active_quotation\.currency \|\| bk\.currency/);
});

// ---------------------------------------------------------------------------
// 6. Garage km vs mi & region-aware currency defaults
// ---------------------------------------------------------------------------
test("Phase2GarageView supports km and mi odometer units and avoids hardcoded GBP service cost defaults", () => {
  assert.equal(formatBuyerOdometer(52000, "km", "IN"), "52,000 km");
  assert.equal(formatBuyerOdometer(52000, "mi", "GB"), "52,000 mi");
  assert.equal(formatAnnualDistance(12000, "INR", "IN"), "12,000 km/yr");
  assert.equal(formatAnnualDistance(10000, "GBP", "GB"), "10,000 mi/yr");

  const garageSrc = readPlatformComponent("Phase2GarageView.tsx");
  assert.equal(/useState\("GBP"\)/.test(garageSrc), false);
  assert.equal(/Odometer \(mi\)/.test(garageSrc), false);
  assert.match(garageSrc, /resolveBuyerRegionContext\(user\)/);
  assert.match(garageSrc, /formatBuyerOdometer\(veh\.current_odometer,\s*veh\.odometer_unit,\s*veh\.country\)/);
  assert.match(garageSrc, /formatBuyerMonetaryAmount\(record\.total_cost,\s*record\.currency\)/);
});

// ---------------------------------------------------------------------------
// 7. Missing API currency fields & Finance/Insurance safety
// ---------------------------------------------------------------------------
test("Missing API currency or distance unit never invents GBP (£) or INR (₹) or miles", () => {
  assert.equal(formatBuyerMonetaryAmount("1500.00", null), "1,500.00");
  assert.equal(/[£₹]/.test(formatBuyerMonetaryAmount("1500.00", "")), false);
  assert.equal(getCurrencyPrefixSymbol(""), "");
  assert.equal(deriveCurrencyFromCountryOrNull(null), "");
  assert.equal(deriveCurrencyFromCountryOrNull("IN"), "INR");
  assert.equal(deriveCurrencyFromCountryOrNull("GB"), "GBP");
  assert.equal(formatAnnualDistance(8000, null, null), "8,000 /yr");
  assert.equal(/miles/.test(formatAnnualDistance(8000, null, null)), false);
  assert.equal(getRegionalPhonePlaceholder(null, null), "Phone number with country code");

  const missingTaxPart = getPartTaxDisplay({
    price: "500.00",
    currency: null,
    tax_breakdown: null,
  });
  assert.equal(missingTaxPart.basePriceFormatted, "500.00");
  assert.equal(missingTaxPart.totalPriceFormatted, "500.00");
  assert.equal(missingTaxPart.taxAmountFormatted, null);
  assert.equal(missingTaxPart.hasBackendTax, false);
  assert.equal(missingTaxPart.badgeSubtext, "excl. tax");

  const fiSrc = readPlatformComponent("BuyerFinanceInsuranceView.tsx");
  assert.equal(/\|\| "GBP"/.test(fiSrc), false);
  assert.equal(/useState\("GBP"\)/.test(fiSrc), false);
  assert.equal(/miles\b/.test(fiSrc), false);
  assert.match(fiSrc, /formatAnnualDistance\(/);
  assert.match(fiSrc, /getRegionalPhonePlaceholder\(/);
});

// ---------------------------------------------------------------------------
// 8. Mixed-currency cart handling (CartContext & CartDrawer)
// ---------------------------------------------------------------------------
test("summarizeCartCurrencies separates INR and GBP subtotals without defaulting cart currency to item[0]", () => {
  const singleInr = summarizeCartCurrencies([
    { price: 1500, quantity: 2, currency: "INR" },
    { price: 500, quantity: 1, currency: "INR" },
  ]);
  assert.deepEqual(singleInr.currencies, ["INR"]);
  assert.equal(singleInr.hasMixedCurrencies, false);
  assert.equal(singleInr.hasMissingCurrency, false);
  assert.equal(singleInr.singleCurrency, "INR");
  assert.equal(singleInr.mixedCurrencyWarning, null);
  assert.equal(formatSubtotalsByCurrency(singleInr.subtotalsByCurrency), "₹3,500.00");

  const mixed = summarizeCartCurrencies([
    { price: 2000, quantity: 1, currency: "INR" },
    { price: 120, quantity: 2, currency: "GBP" },
  ]);
  assert.deepEqual(mixed.currencies, ["INR", "GBP"]);
  assert.equal(mixed.hasMixedCurrencies, true);
  assert.equal(mixed.singleCurrency, "");
  assert.equal(mixed.subtotalsByCurrency.INR, 2000);
  assert.equal(mixed.subtotalsByCurrency.GBP, 240);
  assert.ok(mixed.mixedCurrencyWarning);
  assert.match(mixed.mixedCurrencyWarning, /INR, GBP/);
  assert.equal(formatSubtotalsByCurrency(mixed.subtotalsByCurrency), "₹2,000.00 · £240.00");

  const missingItemCurr = summarizeCartCurrencies([{ price: 100, quantity: 1, currency: "" }]);
  assert.equal(missingItemCurr.hasMissingCurrency, true);
  assert.equal(missingItemCurr.singleCurrency, "");

  const cartContextSrc = fs.readFileSync(path.join(CONTEXT_DIR, "CartContext.tsx"), "utf-8");
  assert.equal(/items\[0\]\?\.currency \|\| "INR"/.test(cartContextSrc), false);
  assert.match(cartContextSrc, /summarizeCartCurrencies\(items/);
  assert.match(cartContextSrc, /hasMixedCurrencies/);

  const cartDrawerSrc = readPlatformComponent("CartDrawer.tsx");
  assert.match(cartDrawerSrc, /cartCurrencyBlockReason/);
  assert.match(cartDrawerSrc, /formatSubtotalsByCurrency\(subtotalsByCurrency\)/);
  assert.match(cartDrawerSrc, /getTaxRegimeDisplay\(null,\s*\{\s*currency:\s*calculation\.currency\s*\}\)/);
});

// ---------------------------------------------------------------------------
// 9. Part 2.2 safety: mixed, missing, unsupported currency checkout blocking
// ---------------------------------------------------------------------------
test("Mixed INR/GBP, missing currency, and unsupported currency carts are rejected in helpers, CartContext, and every CartDrawer checkout handler", () => {
  assert.equal(isSupportedCheckoutCurrency("INR"), true);
  assert.equal(isSupportedCheckoutCurrency("GBP"), true);
  assert.equal(isSupportedCheckoutCurrency("USD"), false);
  assert.equal(isSupportedCheckoutCurrency(""), false);

  const mixed = summarizeCartCurrencies([
    { price: 2000, quantity: 1, currency: "INR" },
    { price: 120, quantity: 1, currency: "GBP" },
  ]);
  assert.equal(mixed.hasMixedCurrencies, true);
  assert.equal(mixed.canCheckout, false);
  assert.ok(mixed.currencyValidationError);

  const convertibleMixed = summarizeCartCurrencies(
    [
      { price: 2000, quantity: 1, currency: "INR" },
      { price: 120, quantity: 1, currency: "GBP" },
    ],
    {
      targetCurrency: "INR",
      exchangeRates: { GBP: { INR: 105 } },
    }
  );
  assert.equal(convertibleMixed.hasMixedCurrencies, true);
  assert.equal(convertibleMixed.canConvertMixedCurrencies, true);
  assert.equal(convertibleMixed.canCheckout, true);
  assert.equal(formatSubtotalsByCurrency(convertibleMixed.subtotalsByCurrency), "₹2,000.00 · £120.00");

  const missing = summarizeCartCurrencies([
    { price: 500, quantity: 1, currency: "" },
  ]);
  assert.equal(missing.hasMissingCurrency, true);
  assert.equal(missing.canCheckout, false);
  assert.match(missing.currencyValidationError || "", /missing a valid listing currency/i);

  const unsupported = summarizeCartCurrencies([
    { price: 300, quantity: 1, currency: "USD" },
  ]);
  assert.equal(unsupported.hasUnsupportedCurrency, true);
  assert.deepEqual(unsupported.unsupportedCurrencies, ["USD"]);
  assert.equal(unsupported.canCheckout, false);
  assert.match(unsupported.currencyValidationError || "", /USD/);

  const singleValid = summarizeCartCurrencies([
    { price: 900, quantity: 2, currency: "GBP" },
  ]);
  assert.equal(singleValid.canCheckout, true);
  assert.equal(singleValid.singleCurrency, "GBP");
  assert.equal(singleValid.currencyValidationError, null);

  const cartContextSrc = fs.readFileSync(path.join(CONTEXT_DIR, "CartContext.tsx"), "utf-8");
  // addItem rejects missing/unsupported currencies; sanitizeCartItem does not invent INR/GBP from country
  assert.match(cartContextSrc, /isSupportedCheckoutCurrency\(itemCurrency\)/);
  assert.equal(/deriveCurrencyFromCountryOrNull/.test(cartContextSrc), false);
  // validateInventory blocks before calling calculateCheckout and never falls back to isUK ? GBP : INR
  assert.match(
    cartContextSrc,
    /cartCurrencySummary\.hasMissingCurrency \|\|\s*cartCurrencySummary\.hasUnsupportedCurrency \|\|\s*\(cartCurrencySummary\.hasMixedCurrencies && !cartCurrencySummary\.canConvertMixedCurrencies\)/
  );
  assert.equal(/isUK \? "GBP" : "INR"/.test(cartContextSrc), false);

  const cartDrawerSrc = readPlatformComponent("CartDrawer.tsx");
  assert.match(cartDrawerSrc, /disabled=\{isValidating \|\| partItems\.length === 0 \|\| !canCheckoutCurrency\}/);
  assert.match(cartDrawerSrc, /const handleProceedToShipping = async \(\) => \{[\s\S]*?if \(cartCurrencyBlockReason\)/);
  assert.match(cartDrawerSrc, /const handleProceedToReview = async \(\) => \{[\s\S]*?if \(cartCurrencyBlockReason\)/);
  assert.match(cartDrawerSrc, /const handleSubmitOrder = async \(\) => \{[\s\S]*?if \(cartCurrencyBlockReason\)/);
});

// ---------------------------------------------------------------------------
// 10. Part 2.2 safety: payment provider routing without silent fallbacks
// ---------------------------------------------------------------------------
test("resolvePaymentProvider honors explicit backend providers, INR->RAZORPAY, GBP->STRIPE, and rejects missing/unknown currency", () => {
  assert.deepEqual(resolvePaymentProvider("STRIPE", null), { provider: "STRIPE", error: null });
  assert.deepEqual(resolvePaymentProvider("RAZORPAY", ""), { provider: "RAZORPAY", error: null });
  assert.deepEqual(resolvePaymentProvider(null, "INR"), { provider: "RAZORPAY", error: null });
  assert.deepEqual(resolvePaymentProvider(null, "GBP"), { provider: "STRIPE", error: null });

  const missingBoth = resolvePaymentProvider(null, null);
  assert.equal(missingBoth.provider, null);
  assert.match(missingBoth.error || "", /missing/i);

  const unsupportedCurr = resolvePaymentProvider(null, "USD");
  assert.equal(unsupportedCurr.provider, null);
  assert.match(unsupportedCurr.error || "", /USD/);

  const unknownProvider = resolvePaymentProvider("UNKNOWN_GW", "INR");
  assert.equal(unknownProvider.provider, null);
  assert.match(unknownProvider.error || "", /UNKNOWN_GW/);

  const cartDrawerSrc = readPlatformComponent("CartDrawer.tsx");
  const ordersSrc = readPlatformComponent("BuyerOrdersView.tsx");
  const workshopsSrc = readPlatformComponent("BuyerWorkshopsView.tsx");

  assert.match(cartDrawerSrc, /resolvePaymentProvider\(/);
  assert.match(ordersSrc, /resolvePaymentProvider\(/);
  assert.match(workshopsSrc, /resolvePaymentProvider\(/);
  assert.equal(/currency === "GBP" \? "STRIPE" : "RAZORPAY"/.test(workshopsSrc), false);
});

// ---------------------------------------------------------------------------
// 11. Part 2.2 safety: sponsored feed & catalogue never invent GB / INR
// ---------------------------------------------------------------------------
test("MarketplaceBrowseView sponsored feed never invents GB and Phase2CatalogueView never defaults missing listing currency to INR", () => {
  const mpSrc = readPlatformComponent("MarketplaceBrowseView.tsx");
  assert.equal(/getSponsoredFeed\(type,\s*regionCountry \|\| "GB"/.test(mpSrc), false);
  assert.match(mpSrc, /getSponsoredFeed\(type,\s*regionCountry,\s*2\)/);

  const clientSrc = fs.readFileSync(path.resolve(__dirname, "../src/lib/api/client.ts"), "utf-8");
  assert.equal(/getSponsoredFeed\([^)]*country: string = "GB"/.test(clientSrc), false);

  const catalogueSrc = readPlatformComponent("Phase2CatalogueView.tsx");
  assert.equal(/listing\.currency \|\| "INR"/.test(catalogueSrc), false);
  assert.match(catalogueSrc, /currency:\s*listing\.currency \|\| ""/);
});

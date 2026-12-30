import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  GLOBAL_COUNTRIES,
  formatCurrencyAmount,
  getActiveCheckoutCurrencies,
  getCheckoutEligibilityMessage,
  getCountryConfig,
  getCurrencyDecimalPlaces,
  getCurrencyForCountry,
  getProviderForCountry,
  isCountryCheckoutSupported,
  mergeCountriesFromBackend,
  syncActiveMarketsFromBackend,
} from "../src/lib/currencies";
import { currencyExponent, formatMinor, parseMajorToMinor } from "../src/lib/money";
import { formatMinorTotalsSummary, resolvePaymentProvider } from "../src/lib/payment-helpers";
import { isSupportedCheckoutCurrency, summarizeCartCurrencies } from "../src/lib/buyer-currency";
import { buildSellerRegionContext } from "../src/lib/seller-currency";
import { resolveWorkshopRegionContext } from "../src/lib/workshop-currency";
import { formatSearchPrice } from "../src/lib/global-search";

const FRONTEND_SRC = path.resolve(__dirname, "../src");

function resetBaselineMarkets() {
  syncActiveMarketsFromBackend([
    { country_code: "IN", default_currency: "INR" },
    { country_code: "GB", default_currency: "GBP" },
  ]);
}

test("global country registry covers all 13 priority markets + worldwide catalog", () => {
  const priorityCodes = [
    "IN", "GB", "US", "DE", "FR", "ES", "IT", "NL", "IE", "CA", "AU", "AE", "SG",
  ];
  for (const code of priorityCodes) {
    const conf = getCountryConfig(code);
    assert.ok(conf, `Missing priority market ${code}`);
    assert.ok(conf.currency.length === 3, `Invalid currency for ${code}`);
    assert.ok(conf.odometerUnit === "km" || conf.odometerUnit === "mi");
  }

  assert.ok(GLOBAL_COUNTRIES.length >= 30);
  assert.equal(getCurrencyForCountry("US"), "USD");
  assert.equal(getProviderForCountry("US"), "STRIPE");
  assert.equal(getCurrencyForCountry("IN"), "INR");
  assert.equal(getProviderForCountry("IN"), "RAZORPAY");
  assert.equal(getCurrencyForCountry("JP"), "JPY");
  assert.equal(getCurrencyForCountry("KW"), "KWD");
  assert.equal(getCountryConfig("US")?.odometerUnit, "mi");
  assert.equal(getCountryConfig("DE")?.odometerUnit, "km");
});

test("0-, 2-, and 3-decimal currency precision works without blind divide-by-100", () => {
  assert.equal(getCurrencyDecimalPlaces("JPY"), 0);
  assert.equal(getCurrencyDecimalPlaces("KRW"), 0);
  assert.equal(getCurrencyDecimalPlaces("USD"), 2);
  assert.equal(getCurrencyDecimalPlaces("EUR"), 2);
  assert.equal(getCurrencyDecimalPlaces("KWD"), 3);
  assert.equal(getCurrencyDecimalPlaces("BHD"), 3);

  assert.equal(currencyExponent("JPY"), 0);
  assert.equal(currencyExponent("KWD"), 3);
  assert.equal(currencyExponent("USD"), 2);

  assert.equal(formatCurrencyAmount(150000, "JPY"), "¥ 150000");
  assert.equal(formatCurrencyAmount(12.5, "KWD"), "KD 12.500");
  assert.equal(formatCurrencyAmount(99.5, "USD"), "$ 99.50");

  assert.match(formatMinor(150000, "JPY", 0, "ja-JP"), /150,000$/);
  assert.match(formatMinor(12500, "KWD", 3, "en-US"), /KWD.*12\.500$/);
  assert.equal(parseMajorToMinor("12.500", 3), 12500);
  assert.equal(parseMajorToMinor("150000", 0), 150000);

  const summary = formatMinorTotalsSummary([
    { currency: "JPY", amountMinor: 150000 },
    { currency: "KWD", amountMinor: 12500 },
    { currency: "GBP", amountMinor: 2550 },
  ]);
  assert.match(summary, /150000/);
  assert.match(summary, /12\.500/);
  assert.match(summary, /25\.50/);
});

test("CountryGate market activation dynamically unlocks US/USD while preserving baseline fail-closed state", () => {
  resetBaselineMarkets();
  try {
    assert.equal(isCountryCheckoutSupported("IN"), true);
    assert.equal(isCountryCheckoutSupported("GB"), true);
    assert.equal(isCountryCheckoutSupported("US"), false);
    assert.equal(isSupportedCheckoutCurrency("USD"), false);
    assert.ok(getCheckoutEligibilityMessage("US")?.includes("not yet enabled"));
    assert.equal(resolvePaymentProvider(null, "USD").provider, null);

    // Simulate backend CountryGate enabling US (USD) & DE (EUR)
    syncActiveMarketsFromBackend([
      { country_code: "IN", default_currency: "INR" },
      { country_code: "GB", default_currency: "GBP" },
      { country_code: "US", default_currency: "USD" },
      { country_code: "DE", default_currency: "EUR" },
    ]);

    assert.equal(getActiveCheckoutCurrencies().has("USD"), true);
    assert.equal(getActiveCheckoutCurrencies().has("EUR"), true);
    assert.equal(isCountryCheckoutSupported("US"), true);
    assert.equal(isCountryCheckoutSupported("DE"), true);
    assert.equal(isCountryCheckoutSupported("JP"), false);
    assert.equal(isSupportedCheckoutCurrency("USD"), true);
    assert.equal(getCheckoutEligibilityMessage("US"), null);

    const usResolved = resolvePaymentProvider(null, "USD");
    assert.equal(usResolved.provider, "STRIPE");
    assert.equal(usResolved.error, null);

    const usdCart = summarizeCartCurrencies([
      { price: 49.99, quantity: 2, currency: "USD" },
    ]);
    assert.equal(usdCart.canCheckout, true);
    assert.equal(usdCart.singleCurrency, "USD");

    const usdSearchPrice = formatSearchPrice(49.99, "USD");
    assert.equal(usdSearchPrice.isValid, true);
    assert.equal(usdSearchPrice.normalizedCurrency, "USD");
  } finally {
    resetBaselineMarkets();
  }
});

test("MarketContext, TopBar switcher, profile market preference, and currency-safe dashboards are wired", () => {
  const layoutSrc = fs.readFileSync(path.join(FRONTEND_SRC, "app/layout.tsx"), "utf-8");
  const topBarSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/TopBar.tsx"), "utf-8");
  const profileSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/Phase1ProfileView.tsx"), "utf-8");
  const advViewSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/SellerAdvertisingView.tsx"), "utf-8");
  const campaignModalSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/CreateCampaignModal.tsx"), "utf-8");

  assert.match(layoutSrc, /MarketProvider/);
  assert.match(topBarSrc, /useMarket/);
  assert.match(topBarSrc, /Market &amp; Display Currency/);
  assert.match(profileSrc, /profile-preferred-country/);
  assert.match(profileSrc, /setPreferredCountry/);
  assert.equal(advViewSrc.includes("refund_amount_minor / 100"), false);
  assert.match(campaignModalSrc, /useMarket/);

  const usSeller = buildSellerRegionContext("US");
  assert.equal(usSeller.countryCode, "US");
  assert.equal(usSeller.currency, "USD");
  assert.equal(usSeller.odometerUnit, "mi");
  assert.equal(usSeller.taxScheme, "SALES_TAX");

  const usWorkshop = resolveWorkshopRegionContext({ explicitCountry: "US" });
  assert.equal(usWorkshop.countryCode, "US");
  assert.equal(usWorkshop.currency, "USD");
  assert.equal(usWorkshop.odometerUnit, "mi");
});

test("Stage 7 dashboard and payment views avoid hardcoded GBP/INR and divide-by-100", () => {
  const consumerSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/ConsumerDashboardView.tsx"), "utf-8");
  const workshopSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/WorkshopDashboardView.tsx"), "utf-8");
  const buyerOrdersSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/BuyerOrdersView.tsx"), "utf-8");
  const buyerWorkshopsSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/BuyerWorkshopsView.tsx"), "utf-8");
  const cartDrawerSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/CartDrawer.tsx"), "utf-8");

  assert.equal(consumerSrc.includes("totalMinorAmount / 100"), false);
  assert.match(consumerSrc, /formatMinorAmount/);
  assert.equal(workshopSrc.includes('|| "GBP"'), false);
  assert.equal(/total_amount.*\* 100/.test(buyerOrdersSrc), false);
  assert.match(buyerOrdersSrc, /parseMajorToMinor/);
  assert.equal(/(deposit_amount|payAmount)[^;\n]*\* 100/.test(buyerWorkshopsSrc), false);
  assert.match(buyerWorkshopsSrc, /parseMajorToMinor/);
  assert.equal(/total_amount[^;\n]*\* 100/.test(cartDrawerSrc), false);
  assert.match(cartDrawerSrc, /parseMajorToMinor/);
});

test("Frontend has 49-country parity, backend catalog merge, PROVIDER_NOT_ELIGIBLE copy, and aligned detect keys", () => {
  assert.equal(GLOBAL_COUNTRIES.length, 49);
  for (const requiredCode of ["IN", "GB", "CL", "IS", "JO", "KE", "NG", "TN", "TW", "US", "JP", "KW"]) {
    assert.ok(getCountryConfig(requiredCode), `Expected country ${requiredCode} in GLOBAL_COUNTRIES`);
  }

  const merged = mergeCountriesFromBackend([
    {
      country_code: "US",
      name: "United States",
      default_currency: "USD",
      currency_symbol: "$",
      default_odometer_unit: "mi",
      checkout_enabled: false,
      payment_config: { primary_provider: "STRIPE" },
    },
    {
      country_code: "IN",
      name: "India",
      default_currency: "INR",
      currency_symbol: "₹",
      default_odometer_unit: "km",
      checkout_enabled: true,
      payment_config: { primary_provider: "RAZORPAY" },
    },
  ]);
  const us = merged.find((c) => c.code === "US");
  assert.equal(us?.checkoutSupported, false);
  assert.equal(us?.provider, "STRIPE");

  const cartDrawerSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/CartDrawer.tsx"), "utf-8");
  assert.match(cartDrawerSrc, /PROVIDER_NOT_ELIGIBLE/);
  assert.match(cartDrawerSrc, /methods_info/);

  const clientSrc = fs.readFileSync(path.join(FRONTEND_SRC, "lib/api/client.ts"), "utf-8");
  assert.match(clientSrc, /suggested_currency:\s*string \| null/);
  assert.match(clientSrc, /detection_source:\s*string/);
  assert.match(clientSrc, /getAdminReadiness/);
  assert.match(clientSrc, /AdminRegionalReadinessResponse/);
});

test("Phase 3 Admin Commercial & Advertising views surface country readiness and blocking reasons", () => {
  const commercialAdminSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/CommercialAdminView.tsx"), "utf-8");
  const adminAdvSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/AdminAdvertisingView.tsx"), "utf-8");

  assert.match(commercialAdminSrc, /Market Readiness/);
  assert.match(commercialAdminSrc, /ReadinessPanel/);
  assert.match(commercialAdminSrc, /getAdminReadiness/);
  assert.match(commercialAdminSrc, /blocking_reasons/);

  assert.match(adminAdvSrc, /Advertising Market, Tax &amp; Payment Readiness/);
  assert.match(adminAdvSrc, /getAdminReadiness/);
});

test("Phase 5 Wave 1 (IE/EUR, AU/AUD, SG/SGD) UI helpers & disabled market safety", () => {
  resetBaselineMarkets();
  try {
    // Baseline keeps IE, AU, SG disabled for live checkout
    for (const [code, curr] of [["IE", "EUR"], ["AU", "AUD"], ["SG", "SGD"]] as const) {
      assert.equal(getCurrencyForCountry(code), curr);
      assert.equal(getProviderForCountry(code), "STRIPE");
      assert.equal(isCountryCheckoutSupported(code), false);
      assert.ok(getCheckoutEligibilityMessage(code)?.includes("not yet enabled"));
      assert.equal(resolvePaymentProvider(null, curr).provider, null);

      const sellerCtx = buildSellerRegionContext(code);
      assert.equal(sellerCtx.currency, curr);
      assert.equal(sellerCtx.odometerUnit, "km");
      assert.equal(sellerCtx.taxScheme, code === "IE" ? "VAT" : "GST");

      const workshopCtx = resolveWorkshopRegionContext({ explicitCountry: code });
      assert.equal(workshopCtx.currency, curr);
      assert.equal(workshopCtx.taxScheme, code === "IE" ? "VAT" : "GST");
      assert.equal(workshopCtx.defaultAuthorizedTaxRate, 0);
    }

    assert.equal(formatCurrencyAmount(40, "EUR"), "€ 40.00");
    assert.equal(formatCurrencyAmount(65, "AUD"), "A$ 65.00");
    assert.equal(formatCurrencyAmount(60, "SGD"), "S$ 60.00");

    // Admin & Workshop views expose verified vs unverified methods and payment availability
    const commercialAdminSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/CommercialAdminView.tsx"), "utf-8");
    const workshopLandingSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/WorkshopLandingView.tsx"), "utf-8");
    const buyerWorkshopsSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/BuyerWorkshopsView.tsx"), "utf-8");
    const sellerAdvSrc = fs.readFileSync(path.join(FRONTEND_SRC, "components/platform/SellerAdvertisingView.tsx"), "utf-8");

    assert.match(commercialAdminSrc, /verified_payment_methods/);
    assert.match(commercialAdminSrc, /unverified_payment_methods/);
    assert.match(commercialAdminSrc, /Placeholder \(Unapproved\)/);
    assert.match(commercialAdminSrc, /advertising_pricing_status/);
    assert.match(workshopLandingSrc, /Online Payments: Blocked Pending Market Activation/);
    assert.equal(buyerWorkshopsSrc.includes('"STRIPE UK"'), false);
    assert.equal(sellerAdvSrc.includes('"Stripe UK (Online Card)"'), false);
  } finally {
    resetBaselineMarkets();
  }
});

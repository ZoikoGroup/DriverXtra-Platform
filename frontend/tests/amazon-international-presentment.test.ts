import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  convertBuyerCurrencyAmount,
  formatSubtotalsByCurrency,
  getEffectiveListingPresentmentDisplay,
  getEffectivePartPresentmentDisplay,
  summarizeCartCurrencies,
} from "../src/lib/buyer-currency";

const FRONTEND_SRC = path.resolve(__dirname, "../src");

function readSrc(relPath: string): string {
  return fs.readFileSync(path.join(FRONTEND_SRC, relPath), "utf-8");
}

test("MarketContext does not use DEALER_GROUP or WORKSHOP organisations as default buyer currency", () => {
  const marketCtxSrc = readSrc("context/MarketContext.tsx");
  assert.match(marketCtxSrc, /NON_BUYER_ORG_TYPES\s*=\s*new Set\(\["DEALER_GROUP",\s*"WORKSHOP"\]\)/);
  assert.match(marketCtxSrc, /if \(NON_BUYER_ORG_TYPES\.has\(orgType\)\) continue;/);

  // Trusted IP suggestion must resolve before buyer organisation fallback
  const ipIdx = marketCtxSrc.indexOf('const suggestion = profileIp || ipSuggestedCountry;');
  const orgIdx = marketCtxSrc.indexOf('const orgCountry = resolveOrgMarketCountry(user?.organisations);');
  assert.ok(ipIdx > 0 && orgIdx > ipIdx, "IP detection must run before non-commercial org fallback");

  // Timezone fallback exists when loopback IP detection returns null
  assert.match(marketCtxSrc, /resolveBrowserTimezoneCountryHint/);
  assert.match(marketCtxSrc, /Asia\/Kolkata/);
  assert.match(marketCtxSrc, /Europe\/London/);
});

test("Vehicles and Workshop services display buyer local currency primary with secondary seller/workshop note", () => {
  // Indian buyer viewing UK Vehicle (£30,000 GBP -> ₹3,150,000 INR)
  const ukVehicleForInBuyer = getEffectiveListingPresentmentDisplay({
    price: "30000.00",
    currency: "GBP",
    presentment: {
      presentment_country: "IN",
      presentment_currency: "INR",
      presentment_price: "3150000.00",
      presentment_total_price: "3150000.00",
      presentment_tax_amount: null,
      presentment_tax_scheme: "",
      presentment_tax_rate: null,
      presentment_is_converted: true,
      presentment_source_currency: "GBP",
      presentment_source_price: "30000.00",
      exchange_rate: "105.00",
      cross_border_purchasable: false,
    },
  });
  assert.equal(ukVehicleForInBuyer.primaryCurrency, "INR");
  assert.equal(ukVehicleForInBuyer.primaryFormatted, "₹31,50,000.00");
  assert.equal(ukVehicleForInBuyer.sourceCurrency, "GBP");
  assert.equal(ukVehicleForInBuyer.sourceFormatted, "£30,000.00");
  assert.equal(ukVehicleForInBuyer.isConvertedPresentment, true);
  assert.equal(ukVehicleForInBuyer.crossBorderPurchasable, false);
  assert.match(ukVehicleForInBuyer.secondaryOriginNote || "", /Seller lists in GBP/);

  // UK buyer viewing Indian Workshop Service (₹2,000 INR -> £19.00 GBP)
  const inServiceForUkBuyer = getEffectiveListingPresentmentDisplay({
    price: "2000.00",
    currency: "INR",
    presentment: {
      presentment_country: "GB",
      presentment_currency: "GBP",
      presentment_price: "19.00",
      presentment_total_price: "19.00",
      presentment_tax_amount: null,
      presentment_tax_scheme: "",
      presentment_tax_rate: null,
      presentment_is_converted: true,
      presentment_source_currency: "INR",
      presentment_source_price: "2000.00",
      exchange_rate: "0.0095",
      cross_border_purchasable: false,
    },
  });
  assert.equal(inServiceForUkBuyer.primaryCurrency, "GBP");
  assert.equal(inServiceForUkBuyer.primaryFormatted, "£19.00");
  assert.equal(inServiceForUkBuyer.sourceCurrency, "INR");
  assert.equal(inServiceForUkBuyer.sourceFormatted, "₹2,000.00");
  assert.equal(inServiceForUkBuyer.isConvertedPresentment, true);
});

test("Spare parts display buyer local presentment base, tax, and total as primary while keeping original seller currency", () => {
  const ukPartForInBuyer = getEffectivePartPresentmentDisplay({
    price: "100.00",
    currency: "GBP",
    country: "GB",
    tax_breakdown: {
      tax_scheme: "VAT",
      price_before_gst: "100.00",
      gst_rate: "0.00",
      gst_amount: "0.00",
      vat_rate: "20.00",
      vat_amount: "20.00",
      total_price: "120.00",
      tax_type: "STANDARD",
    },
    presentment: {
      presentment_country: "IN",
      presentment_currency: "INR",
      presentment_price: "10500.00",
      presentment_tax_amount: "1890.00",
      presentment_total_price: "12390.00",
      presentment_tax_scheme: "GST",
      presentment_tax_rate: "18.00",
      presentment_is_converted: true,
      presentment_source_currency: "GBP",
      presentment_source_price: "100.00",
      exchange_rate: "105.00",
      cross_border_purchasable: true,
    },
  });
  assert.equal(ukPartForInBuyer.headlineCurrency, "INR");
  assert.equal(ukPartForInBuyer.headlinePriceFormatted, "₹10,500.00");
  assert.equal(ukPartForInBuyer.headlineTaxAmountFormatted, "₹1,890.00");
  assert.equal(ukPartForInBuyer.headlineTotalFormatted, "₹12,390.00");
  assert.equal(ukPartForInBuyer.sourceCurrency, "GBP");
  assert.equal(ukPartForInBuyer.sourceTotalFormatted, "£120.00");
  assert.equal(ukPartForInBuyer.isConvertedPresentment, true);
});

test("Cart currency conversion separates native totals and blocks missing or unconvertible currencies", () => {
  const rates = {
    INR: { GBP: 0.0095 },
    GBP: { INR: 105 },
  };
  const conv = convertBuyerCurrencyAmount(100, "GBP", "INR", rates);
  assert.deepEqual(conv, { amount: 10500, currency: "INR", isConverted: true });

  const mixed = summarizeCartCurrencies(
    [
      { price: 1500, quantity: 1, currency: "INR" },
      { price: 20, quantity: 1, currency: "GBP" },
    ],
    { targetCurrency: "INR", exchangeRates: rates }
  );
  assert.equal(mixed.hasMixedCurrencies, true);
  assert.equal(mixed.canConvertMixedCurrencies, true);
  assert.equal(mixed.canCheckout, true);
  assert.equal(formatSubtotalsByCurrency(mixed.subtotalsByCurrency), "₹1,500.00 · £20.00");

  // Missing currency still fails closed even with exchangeRates
  const missing = summarizeCartCurrencies(
    [{ price: 500, quantity: 1, currency: "" }],
    { targetCurrency: "INR", exchangeRates: rates }
  );
  assert.equal(missing.hasMissingCurrency, true);
  assert.equal(missing.canCheckout, false);

  // Unsupported currency still fails closed even with exchangeRates
  const unsupported = summarizeCartCurrencies(
    [{ price: 500, quantity: 1, currency: "USD" }],
    { targetCurrency: "INR", exchangeRates: rates }
  );
  assert.equal(unsupported.hasUnsupportedCurrency, true);
  assert.equal(unsupported.canCheckout, false);
});

test("All buyer views wire presentment_country and primary local presentment rendering", () => {
  const mpSrc = readSrc("components/platform/MarketplaceBrowseView.tsx");
  const favSrc = readSrc("components/platform/BuyerFavouritesView.tsx");
  const wsSrc = readSrc("components/platform/BuyerWorkshopsView.tsx");
  const searchSrc = readSrc("components/platform/GlobalSearch.tsx");
  const cartDrawerSrc = readSrc("components/platform/CartDrawer.tsx");

  assert.match(mpSrc, /getEffectiveListingPresentmentDisplay/);
  assert.match(mpSrc, /getEffectivePartPresentmentDisplay/);
  assert.match(mpSrc, /presentment_country/);

  assert.match(favSrc, /useMarket/);
  assert.match(favSrc, /presentment_country/);
  assert.match(favSrc, /getEffectiveListingPresentmentDisplay/);
  assert.match(favSrc, /getEffectivePartPresentmentDisplay/);

  assert.match(wsSrc, /useMarket/);
  assert.match(wsSrc, /presentment_country/);
  assert.match(wsSrc, /getEffectiveListingPresentmentDisplay/);

  assert.match(searchSrc, /presentment_country/);
  assert.equal(searchSrc.includes("pres.cross_border_purchasable &&\n                  pres.presentment_price"), false);

  assert.match(cartDrawerSrc, /useMarket/);
  assert.match(cartDrawerSrc, /estimatedLocalSubtotal/);
  assert.match(cartDrawerSrc, /has_fx_conversion/);
});

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  formatWorkshopCountryName,
  formatWorkshopMonetaryAmount,
  formatWorkshopOdometer,
  formatWorkshopSettlementSummary,
  getWorkshopTaxLabels,
  resolveWorkshopRegionContext,
} from "../src/lib/workshop-currency";
import { normalizeWorkshopSettlementsResponse } from "../src/lib/api/client";

const PLATFORM_DIR = path.resolve(__dirname, "../src/components/platform");

function readPlatformComponent(filename: string): string {
  return fs.readFileSync(path.join(PLATFORM_DIR, filename), "utf-8");
}

// ---------------------------------------------------------------------------
// 1. Indian Workshop Region & Currency Context (INR, km, GST, PIN, GSTIN)
// ---------------------------------------------------------------------------
test("Indian workshop resolves INR, km odometer, GST scheme, and GSTIN/PIN labels", () => {
  const ctx = resolveWorkshopRegionContext({
    profile: {
      country: "IN",
      currency: "INR",
      organisation_country: "IN",
      organisation_currency: "INR",
      default_odometer_unit: "km",
    },
  });

  assert.equal(ctx.countryCode, "IN");
  assert.equal(ctx.countryName, "India");
  assert.equal(ctx.currency, "INR");
  assert.equal(ctx.currencySymbol, "₹");
  assert.equal(ctx.odometerUnit, "km");
  assert.equal(ctx.taxScheme, "GST");
  assert.equal(ctx.taxRateLabel, "Default GST Rate (%)");
  assert.equal(ctx.taxIdLabel, "GSTIN");
  assert.equal(ctx.postcodeLabel, "PIN Code");
  assert.equal(ctx.countyLabel, "State / UT");
  assert.equal(formatWorkshopCountryName("IN"), "India");
  assert.equal(formatWorkshopMonetaryAmount("12500.50", ctx.currency), "₹12,500.50");
  assert.equal(formatWorkshopOdometer(48250, null, ctx.countryCode), "48,250 km");

  const taxLabels = getWorkshopTaxLabels({
    currency: "INR",
    country: "IN",
    rate: 18,
  });
  assert.equal(taxLabels.scheme, "GST");
  assert.equal(taxLabels.label, "GST");
  assert.equal(taxLabels.rateLabel, "18%");
  assert.equal(taxLabels.summary, "Indian GST (18%)");
});

// ---------------------------------------------------------------------------
// 2. UK Workshop Region & Currency Context (GBP, mi, VAT, Postal Code)
// ---------------------------------------------------------------------------
test("UK workshop resolves GBP, miles odometer, VAT scheme, and VAT/Postcode labels", () => {
  const ctx = resolveWorkshopRegionContext({
    profile: {
      country: "GB",
      currency: "GBP",
      organisation_country: "GB",
      organisation_currency: "GBP",
      default_odometer_unit: "mi",
    },
  });

  assert.equal(ctx.countryCode, "GB");
  assert.equal(ctx.countryName, "United Kingdom");
  assert.equal(ctx.currency, "GBP");
  assert.equal(ctx.currencySymbol, "£");
  assert.equal(ctx.odometerUnit, "mi");
  assert.equal(ctx.taxScheme, "VAT");
  assert.equal(ctx.taxRateLabel, "Default VAT Rate (%)");
  assert.equal(ctx.taxIdLabel, "VAT Registration No.");
  assert.equal(ctx.postcodeLabel, "Postal Code");
  assert.equal(ctx.countyLabel, "County / Region");
  assert.equal(formatWorkshopCountryName("GB"), "United Kingdom");
  assert.equal(formatWorkshopMonetaryAmount("1250.50", ctx.currency), "£1,250.50");
  assert.equal(formatWorkshopOdometer(48250, null, ctx.countryCode), "48,250 mi");

  const taxLabels = getWorkshopTaxLabels({
    currency: "GBP",
    country: "GB",
    rate: 20,
  });
  assert.equal(taxLabels.scheme, "VAT");
  assert.equal(taxLabels.label, "UK VAT");
  assert.equal(taxLabels.rateLabel, "20%");
  assert.equal(taxLabels.summary, "UK Standard VAT (20%)");
});

// ---------------------------------------------------------------------------
// 3. Organisation Context Fallback & Missing Regional Data Safety
// ---------------------------------------------------------------------------
test("Resolves from WORKSHOP organisation and never fabricates currency/country when missing", () => {
  const fromOrg = resolveWorkshopRegionContext({
    organisations: [
      {
        organisation_id: "org-in-ws",
        organisation_name: "Bengaluru Service Hub",
        organisation_slug: "bengaluru-service-hub",
        organisation_type: "WORKSHOP",
        country: "IN",
        jurisdiction: "IN-KA",
        default_currency: "INR",
        default_odometer_unit: "km",
        role: "OWNER",
        joined_at: "2026-01-01T00:00:00Z",
      },
    ],
  });
  assert.equal(fromOrg.countryCode, "IN");
  assert.equal(fromOrg.currency, "INR");
  assert.equal(fromOrg.odometerUnit, "km");

  const unknown = resolveWorkshopRegionContext({});
  assert.equal(unknown.countryCode, null);
  assert.equal(unknown.currency, null);
  assert.equal(unknown.currencySymbol, "");
  assert.equal(unknown.odometerUnit, null);
  assert.equal(unknown.taxScheme, null);
  assert.equal(unknown.taxRateLabel, "Default Tax Rate (%)");
  assert.equal(unknown.taxIdLabel, "Tax Registration ID");

  // Missing currency must not fabricate £ or ₹
  assert.equal(formatWorkshopMonetaryAmount("500.00", undefined), "500.00");
  assert.equal(formatWorkshopMonetaryAmount("500.00", ""), "500.00");
  const fallbackTax = getWorkshopTaxLabels({ currency: null, country: null, rate: 10 });
  assert.equal(fallbackTax.scheme, "TAX");
});

// ---------------------------------------------------------------------------
// 4. Settlement Revenue Separation (Never Combine INR and GBP Totals)
// ---------------------------------------------------------------------------
test("formatWorkshopSettlementSummary separates mixed INR and GBP totals cleanly", () => {
  const mixed = formatWorkshopSettlementSummary(
    {
      total_work_order_value: null,
      advance_deposits_received: null,
      final_payments_received: null,
      total_amount_collected: null,
      outstanding_customer_balance: null,
      total_work_orders_count: 2,
      total_work_orders: 2,
      fully_paid_count: 1,
      partially_paid_count: 1,
      unpaid_count: 0,
      currency: "MIXED",
      has_mixed_currencies: true,
      totals_by_currency: [
        {
          currency: "INR",
          total_work_order_value: "15000.00",
          advance_deposits_received: "3000.00",
          final_payments_received: "12000.00",
          total_amount_collected: "15000.00",
          outstanding_customer_balance: "0.00",
          total_work_orders: 1,
        },
        {
          currency: "GBP",
          total_work_order_value: "500.00",
          advance_deposits_received: "100.00",
          final_payments_received: "0.00",
          total_amount_collected: "100.00",
          outstanding_customer_balance: "400.00",
          total_work_orders: 1,
        },
      ],
    },
    "INR"
  );

  assert.equal(mixed.hasMixedCurrencies, true);
  assert.equal(mixed.totalJobsCount, 2);
  assert.equal(mixed.authorizedValueText, "₹15,000.00 + £500.00");
  assert.equal(mixed.depositsReceivedText, "₹3,000.00 + £100.00");
  assert.equal(mixed.finalPaymentsText, "₹12,000.00 + £0.00");
  assert.equal(mixed.totalCollectedText, "₹15,000.00 + £100.00");
  assert.equal(mixed.outstandingBalanceText, "₹0.00 + £400.00");
});

test("formatWorkshopSettlementSummary formats single-currency and empty summaries cleanly", () => {
  const singleInr = formatWorkshopSettlementSummary({
    total_work_order_value: "24000.00",
    advance_deposits_received: "6000.00",
    final_payments_received: "0.00",
    total_amount_collected: "6000.00",
    outstanding_customer_balance: "18000.00",
    total_work_orders_count: 1,
    fully_paid_count: 0,
    partially_paid_count: 1,
    unpaid_count: 0,
    currency: "INR",
    has_mixed_currencies: false,
    totals_by_currency: [
      {
        currency: "INR",
        total_work_order_value: "24000.00",
        advance_deposits_received: "6000.00",
        final_payments_received: "0.00",
        total_amount_collected: "6000.00",
        outstanding_customer_balance: "18000.00",
        total_work_orders: 1,
      },
    ],
  });

  assert.equal(singleInr.hasMixedCurrencies, false);
  assert.equal(singleInr.authorizedValueText, "₹24,000.00");
  assert.equal(singleInr.outstandingBalanceText, "₹18,000.00");

  const emptyNoCurr = formatWorkshopSettlementSummary(null, null);
  assert.equal(emptyNoCurr.authorizedValueText, "0.00");
  assert.equal(emptyNoCurr.hasMixedCurrencies, false);
});

// ---------------------------------------------------------------------------
// 5. Workshop & Technician Component Regression Guards
// ---------------------------------------------------------------------------
test("Workshop components remove hardcoded £/GBP/mi/Tax-VAT assumptions", () => {
  const landing = readPlatformComponent("WorkshopLandingView.tsx");
  const overview = readPlatformComponent("WorkshopDashboardView.tsx");
  const technician = readPlatformComponent("TechnicianDashboardView.tsx");

  assert.equal(landing.includes("resolveWorkshopRegionContext"), true);
  assert.equal(landing.includes("formatWorkshopSettlementSummary"), true);
  assert.equal(landing.includes("getWorkshopTaxLabels"), true);
  assert.equal(landing.includes("Tax / VAT"), false);
  assert.equal(/["`]£/.test(landing), false);

  assert.equal(overview.includes("formatMonetaryAmount"), true);
  assert.equal(overview.includes("getCurrencySymbol"), true);
  assert.equal(/["`]£/.test(overview), false);
  assert.equal(overview.includes("(Miles)"), false);

  assert.equal(technician.includes('|| "mi"'), false);
  assert.equal(technician.includes("formatOdometer"), true);
  assert.equal(landing.includes('value="FEE"'), false);
  assert.equal(landing.includes('value="DISCOUNT"'), false);

  // normalizeWorkshopSettlementsResponse preserves mixed-currency fields
  const normalized = normalizeWorkshopSettlementsResponse({
    summary: {
      total_work_order_value: null,
      advance_deposits_received: null,
      final_payments_received: null,
      total_amount_collected: null,
      outstanding_customer_balance: null,
      currency: "MIXED",
      has_mixed_currencies: true,
      totals_by_currency: [
        {
          currency: "INR",
          total_work_order_value: "1000.00",
          advance_deposits_received: "200.00",
          final_payments_received: "800.00",
          total_amount_collected: "1000.00",
          outstanding_customer_balance: "0.00",
          total_work_orders: 1,
        },
        {
          currency: "GBP",
          total_work_order_value: "250.00",
          advance_deposits_received: "50.00",
          final_payments_received: "0.00",
          total_amount_collected: "50.00",
          outstanding_customer_balance: "200.00",
          total_work_orders: 1,
        },
      ],
      total_work_orders_count: 2,
      fully_paid_count: 1,
      partially_paid_count: 1,
      unpaid_count: 0,
    },
    results: [],
    count: 0,
    page: 1,
    page_size: 20,
    total_pages: 1,
  });
  assert.equal(normalized.summary.has_mixed_currencies, true);
  assert.equal(normalized.summary.totals_by_currency?.length, 2);
});

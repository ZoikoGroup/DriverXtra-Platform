import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  formatAdminCountryName,
  formatAdminMinorAmount,
  formatAdminMonetaryAmount,
  formatAdminOdometer,
  formatAdvertisingRevenueSummary,
  getAdvertisingRevenueEntries,
  getTaxRegimeDisplay,
} from "../src/lib/admin-currency";

const ADMIN_COMPONENTS_DIR = path.resolve(__dirname, "../src/components/platform");

function readAdminComponent(filename: string): string {
  return fs.readFileSync(path.join(ADMIN_COMPONENTS_DIR, filename), "utf-8");
}

// ---------------------------------------------------------------------------
// 1. Indian records (INR, km, India GST)
// ---------------------------------------------------------------------------
test("Admin currency helpers format Indian INR amounts, km odometers, and Indian GST cleanly", () => {
  assert.equal(formatAdminMonetaryAmount("1850000.00", "INR", { minimumFractionDigits: 0, maximumFractionDigits: 2 }), "₹18,50,000");
  assert.equal(formatAdminMonetaryAmount("450.5", "INR"), "₹450.50");
  assert.equal(formatAdminMinorAmount(150000, "INR"), "₹1,500.00");
  assert.equal(formatAdminOdometer(42500, "km", "IN"), "42,500 km");
  assert.equal(formatAdminOdometer(42500, undefined, "IN"), "42,500 km");
  assert.equal(formatAdminCountryName("IN"), "India");

  const gst = getTaxRegimeDisplay(
    {
      tax_scheme: "GST",
      price_before_gst: "1000.00",
      gst_rate: "28.00",
      gst_amount: "280.00",
      total_price: "1280.00",
      tax_type: "INTRA_STATE",
    },
    { currency: "INR", country: "IN", hsnCode: "8708" }
  );
  assert.equal(gst.scheme, "GST");
  assert.equal(gst.label, "GST");
  assert.match(gst.summary, /Indian GST \(28% · HSN 8708\)/);
});

// ---------------------------------------------------------------------------
// 2. UK records (GBP, mi, UK VAT standard/reduced/zero/unregistered)
// ---------------------------------------------------------------------------
test("Admin currency helpers format UK GBP amounts, mi odometers, and all UK VAT categories cleanly", () => {
  assert.equal(formatAdminMonetaryAmount("16500.00", "GBP", { minimumFractionDigits: 0, maximumFractionDigits: 2 }), "£16,500");
  assert.equal(formatAdminMonetaryAmount("99.9", "GBP"), "£99.90");
  assert.equal(formatAdminMinorAmount(24900, "GBP"), "£249.00");
  assert.equal(formatAdminOdometer(18200, "mi", "GB"), "18,200 mi");
  assert.equal(formatAdminOdometer(18200, undefined, "GB"), "18,200 mi");
  assert.equal(formatAdminCountryName("GB"), "United Kingdom");

  const stdVat = getTaxRegimeDisplay(
    {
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
    { currency: "GBP", country: "GB" }
  );
  assert.equal(stdVat.scheme, "VAT");
  assert.equal(stdVat.label, "UK VAT");
  assert.equal(stdVat.summary, "UK Standard VAT (20%)");

  const reducedVat = getTaxRegimeDisplay(
    {
      tax_scheme: "VAT",
      price_before_gst: "100.00",
      gst_rate: "5.00",
      vat_rate: "5.00",
      gst_amount: "5.00",
      vat_amount: "5.00",
      total_price: "105.00",
      tax_type: "UK_VAT",
      document_type: "TAX_INVOICE",
      statutory_category: "REDUCED",
    },
    { currency: "GBP", country: "GB" }
  );
  assert.equal(reducedVat.summary, "UK Reduced-Rate VAT (5%)");

  const zeroVat = getTaxRegimeDisplay(
    {
      tax_scheme: "VAT",
      price_before_gst: "200.00",
      gst_rate: "0.00",
      vat_rate: "0.00",
      gst_amount: "0.00",
      vat_amount: "0.00",
      total_price: "200.00",
      tax_type: "ZERO_RATED",
      document_type: "TAX_INVOICE",
      statutory_category: "ZERO_RATED",
    },
    { currency: "GBP", country: "GB" }
  );
  assert.equal(zeroVat.summary, "UK Zero-Rated VAT (0%)");

  const unregVat = getTaxRegimeDisplay(
    {
      tax_scheme: "VAT",
      price_before_gst: "40.00",
      gst_rate: "0.00",
      vat_rate: "0.00",
      gst_amount: "0.00",
      vat_amount: "0.00",
      total_price: "40.00",
      tax_type: "UNREGISTERED",
      document_type: "COMMERCIAL_INVOICE",
      statutory_category: "UNREGISTERED",
    },
    { currency: "GBP", country: "GB" }
  );
  assert.match(unregVat.summary, /Commercial Invoice · Supplier not VAT registered/);
});

// ---------------------------------------------------------------------------
// 3. Mixed INR and GBP advertising campaigns & never showing combined total_revenue_minor
// ---------------------------------------------------------------------------
test("Mixed INR and GBP advertising revenue_by_currency splits totals cleanly without combining currencies", () => {
  const overview = {
    total_revenue_minor: 175000,
    revenue_by_currency: {
      GBP: 25000,
      INR: 150000,
    },
  };

  const entries = getAdvertisingRevenueEntries(overview);
  assert.equal(entries.length, 2);
  assert.equal(entries[0].currency, "INR");
  assert.equal(entries[0].formatted, "₹1,500.00");
  assert.equal(entries[1].currency, "GBP");
  assert.equal(entries[1].formatted, "£250.00");

  assert.equal(formatAdvertisingRevenueSummary(overview), "INR ₹1,500.00 · GBP £250.00");

  const adViewSrc = readAdminComponent("AdminAdvertisingView.tsx");
  assert.match(adViewSrc, /getAdvertisingRevenueEntries\(overview\)/);
  assert.equal(/total_revenue_minor/.test(adViewSrc), false);
});

// ---------------------------------------------------------------------------
// 4 & 5. Empty API responses, missing currency fields, and historical currencies
// ---------------------------------------------------------------------------
test("Empty API responses and missing currency fields never fabricate GBP or INR symbols", () => {
  assert.deepEqual(getAdvertisingRevenueEntries(null), []);
  assert.deepEqual(getAdvertisingRevenueEntries(undefined), []);
  assert.deepEqual(getAdvertisingRevenueEntries({ revenue_by_currency: {} }), []);
  assert.equal(formatAdvertisingRevenueSummary({ revenue_by_currency: {} }), "No paid revenue");

  // Missing currency preserves numeric value without £ or ₹
  const missingCurrMajor = formatAdminMonetaryAmount("1250.00", "");
  assert.equal(missingCurrMajor, "1,250.00");
  assert.equal(/[£₹]/.test(missingCurrMajor), false);

  const missingCurrMinor = formatAdminMinorAmount(125000, null);
  assert.equal(missingCurrMinor, "1250.00");
  assert.equal(/[£₹]/.test(missingCurrMinor), false);

  // Empty/invalid amounts
  assert.equal(formatAdminMonetaryAmount(null, "INR"), "—");
  assert.equal(formatAdminMonetaryAmount("", "GBP"), "—");
  assert.equal(formatAdminMinorAmount(undefined, "GBP"), "—");
  assert.equal(formatAdminOdometer(null, null, null), "—");
  assert.equal(formatAdminCountryName(""), "—");

  // Historical / other ISO currencies preserve their own symbol/code
  assert.equal(formatAdminMonetaryAmount("100.00", "USD"), "$100.00");
  assert.equal(formatAdminMonetaryAmount("250.00", "EUR"), "€250.00");
});

// ---------------------------------------------------------------------------
// 6. Admin component currency wiring & hardcoded £ elimination verification
// ---------------------------------------------------------------------------
test("Audited Admin views use authoritative API currencies and remove hardcoded currency symbols", () => {
  const mpReviewSrc = readAdminComponent("AdminMarketplaceReviewView.tsx");
  assert.equal(/£\{/.test(mpReviewSrc), false);
  assert.match(mpReviewSrc, /formatAdminMonetaryAmount\(v\.price,\s*v\.currency/);
  assert.match(mpReviewSrc, /formatAdminMonetaryAmount\(p\.price,\s*p\.currency\)/);
  assert.match(mpReviewSrc, /formatAdminOdometer\(/);
  assert.match(mpReviewSrc, /getTaxRegimeDisplay\(/);

  const wsMgmtSrc = readAdminComponent("AdminWorkshopManagementView.tsx");
  assert.equal(/£\{/.test(wsMgmtSrc), false);
  assert.match(wsMgmtSrc, /svc\.currency \|\| workshopDetail\.workshop\.currency/);
  assert.match(wsMgmtSrc, /wo\.currency \|\| workshopDetail\.workshop\.currency/);
  assert.match(wsMgmtSrc, /workshopDetail\.workshop\.country/);

  const wsOversightSrc = readAdminComponent("AdminWorkshopOversightView.tsx");
  assert.equal(/£\{/.test(wsOversightSrc), false);
  assert.match(wsOversightSrc, /activeQuote\.currency \|\| b\.currency/);
  assert.match(wsOversightSrc, /q\.currency \|\| selectedBooking\.currency/);
  assert.match(wsOversightSrc, /selectedBooking\.work_order\.quotation_currency \|\| selectedBooking\.currency/);
  assert.match(wsOversightSrc, /getTaxRegimeDisplay\(/);

  const sellerMgmtSrc = readAdminComponent("AdminSellerManagementView.tsx");
  assert.match(sellerMgmtSrc, /recent_vehicles/);
  assert.match(sellerMgmtSrc, /recent_parts/);
  assert.match(sellerMgmtSrc, /formatAdminMonetaryAmount\(veh\.price,\s*veh\.currency/);
  assert.match(sellerMgmtSrc, /formatAdminMonetaryAmount\(part\.price,\s*part\.currency/);
  assert.match(sellerMgmtSrc, /formatAdminMonetaryAmount\(ord\.total_amount,\s*ord\.currency\)/);

  const approvalsSrc = readAdminComponent("AdminApprovalsView.tsx");
  assert.equal(/currency === "GBP" \? "£"/.test(approvalsSrc), false);
  assert.match(approvalsSrc, /formatAdminMonetaryAmount\(req\.amount,\s*req\.currency\)/);

  const disputesSrc = readAdminComponent("AdminDisputesRefundsView.tsx");
  assert.match(disputesSrc, /formatAdminMonetaryAmount\(refund\.amount,\s*refund\.currency\)/);
  assert.match(disputesSrc, /formatAdminMonetaryAmount\(refundSummary\.total_amount,\s*refundSummary\.currency\)/);

  const ordersSrc = readAdminComponent("AdminOrdersMonitoringView.tsx");
  assert.match(ordersSrc, /formatAdminMonetaryAmount\(ord\.total_amount,\s*ord\.currency\)/);
  assert.match(ordersSrc, /formatAdminMonetaryAmount\(item\.total_price,\s*selectedOrder\.currency\)/);
});

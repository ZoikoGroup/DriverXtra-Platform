import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import {
  formatEnquiryAnnualDistance,
  formatFICountryName,
  formatFIMonetaryAmount,
  formatPartnerQuoteOneLiner,
  formatSeparatedIndicativeQuoteBuckets,
  formatSeparatedRequestedFinanceBuckets,
  getFIQuoteTaxNote,
  getFIRegionalPlaceholders,
  getFITaxRegimeDisplay,
  isSupportedFICurrency,
  resolveEnquiryCountry,
  resolveEnquiryCurrency,
} from "../src/lib/fi-currency";

const PLATFORM_DIR = path.resolve(__dirname, "../src/components/platform");

function readPlatformComponent(filename: string): string {
  return fs.readFileSync(path.join(PLATFORM_DIR, filename), "utf-8");
}

// ---------------------------------------------------------------------------
// 1. Indian & UK Finance/Insurance Enquiry Regional Resolution
// ---------------------------------------------------------------------------
test("Resolves IN/INR (km, GST) and GB/GBP (mi, VAT) cleanly without fabricating defaults", () => {
  const inEnquiry = {
    currency: "INR",
    country: "IN",
    listing: { id: "v-in", title: "Tata Harrier", price: "2200000.00", currency: "INR", country: "IN" },
  };
  assert.equal(resolveEnquiryCurrency(inEnquiry), "INR");
  assert.equal(resolveEnquiryCountry(inEnquiry), "IN");
  assert.equal(formatFICountryName("IN"), "India");
  assert.equal(formatFIMonetaryAmount("1500000.00", "INR"), "₹15,00,000.00");
  assert.equal(formatEnquiryAnnualDistance(12000, "INR", "IN"), "12,000 km");
  assert.equal(getFITaxRegimeDisplay(null, { currency: "INR", country: "IN" }).scheme, "GST");
  assert.match(getFIQuoteTaxNote("INR", "IN"), /Indicative partner quote.*GST/);

  const gbEnquiry = {
    currency: "GBP",
    country: "GB",
    listing: { id: "v-gb", title: "BMW 3 Series", price: "32000.00", currency: "GBP", country: "GB" },
  };
  assert.equal(resolveEnquiryCurrency(gbEnquiry), "GBP");
  assert.equal(resolveEnquiryCountry(gbEnquiry), "GB");
  assert.equal(formatFICountryName("GB"), "United Kingdom");
  assert.equal(formatFIMonetaryAmount("25000.00", "GBP"), "£25,000.00");
  assert.equal(formatEnquiryAnnualDistance(12000, "GBP", "GB"), "12,000 mi");
  assert.equal(getFITaxRegimeDisplay(null, { currency: "GBP", country: "GB" }).scheme, "VAT");
  assert.match(getFIQuoteTaxNote("GBP", "GB"), /Indicative partner quote.*VAT/);
});

// ---------------------------------------------------------------------------
// 2. Missing & Unsupported Currency Safety (Never Invents GBP/INR or miles)
// ---------------------------------------------------------------------------
test("Missing or unsupported currency never fabricates GBP, INR, or miles", () => {
  const missingEnq = { currency: "", listing: { id: "v-x", title: "Unknown", price: "1000.00" } };
  assert.equal(resolveEnquiryCurrency(missingEnq), "");
  assert.equal(resolveEnquiryCountry(missingEnq), "");
  assert.equal(isSupportedFICurrency(""), false);
  assert.equal(isSupportedFICurrency("USD"), false);
  assert.equal(isSupportedFICurrency("INR"), true);
  assert.equal(isSupportedFICurrency("GBP"), true);

  assert.equal(formatFIMonetaryAmount("1000.00", ""), "1,000.00");
  assert.equal(formatEnquiryAnnualDistance(10000, "", ""), "10,000");

  const inHints = getFIRegionalPlaceholders("IN");
  const gbHints = getFIRegionalPlaceholders("GB");
  assert.equal(inHints.monthlyExample.includes("₹"), true);
  assert.equal(gbHints.monthlyExample.includes("£"), true);
  assert.equal(inHints.licenseLabel.includes("RBI"), true);
  assert.equal(gbHints.licenseLabel.includes("FCA"), true);
});

// ---------------------------------------------------------------------------
// 3. Revenue & Indicative Quote Separation by Currency (Never Merge INR+GBP)
// ---------------------------------------------------------------------------
test("Indicative quote and requested finance buckets keep INR and GBP strictly separated", () => {
  const finBuckets = formatSeparatedRequestedFinanceBuckets([
    { currency: "GBP", enquiry_count: 2, indicative_requested_loan_total: "35000.00" },
    { currency: "INR", enquiry_count: 3, indicative_requested_loan_total: "2850000.00" },
  ]);
  assert.equal(finBuckets.length, 2);
  assert.equal(finBuckets[0].requestedLoanTotalFormatted, "£35,000.00");
  assert.equal(finBuckets[1].requestedLoanTotalFormatted, "₹28,50,000.00");

  const quoteBuckets = formatSeparatedIndicativeQuoteBuckets([
    {
      currency: "INR",
      quote_count: 2,
      approved_quote_count: 1,
      indicative_offered_loan_total: "1200000.00",
      indicative_annual_premium_total: "45000.00",
    },
    {
      currency: "GBP",
      quote_count: 1,
      approved_quote_count: 1,
      indicative_offered_loan_total: "18000.00",
      indicative_annual_premium_total: "650.00",
    },
  ]);
  assert.equal(quoteBuckets.length, 2);
  assert.equal(quoteBuckets[0].loanTotalFormatted, "₹12,00,000.00");
  assert.equal(quoteBuckets[0].annualPremiumTotalFormatted, "₹45,000.00");
  assert.equal(quoteBuckets[1].loanTotalFormatted, "£18,000.00");
  assert.equal(quoteBuckets[1].annualPremiumTotalFormatted, "£650.00");
});

// ---------------------------------------------------------------------------
// 4. Partner Quote One-Liner Formatting in Exact Currency
// ---------------------------------------------------------------------------
test("formatPartnerQuoteOneLiner formats finance and insurance quotes in their authoritative currency", () => {
  const inFinSummary = formatPartnerQuoteOneLiner({
    id: "q-1",
    enquiry_type: "FINANCE",
    enquiry_id: "e-1",
    enquiry_number: "DX-FIN-1",
    partner: "p-1",
    partner_name: "Mumbai Auto Finance",
    version: 1,
    currency: "INR",
    offered_loan_amount: "1200000.00",
    monthly_instalment: "28500.00",
    apr_percent: "9.25",
    loan_term_months: 48,
    valid_until: "2027-01-31",
    review_status: "APPROVED_FOR_BUYER",
    created_at: "2026-12-23T00:00:00Z",
    updated_at: "2026-12-23T00:00:00Z",
  });
  assert.equal(inFinSummary, "₹12,00,000.00 · ₹28,500.00/mo · APR 9.25% (48m)");

  const gbInsSummary = formatPartnerQuoteOneLiner({
    id: "q-2",
    enquiry_type: "INSURANCE",
    enquiry_id: "e-2",
    enquiry_number: "DX-INS-1",
    partner: "p-2",
    partner_name: "London Underwriting",
    version: 1,
    currency: "GBP",
    annual_premium: "780.00",
    insurer_name: "Thames Motor Cover",
    valid_until: "2027-01-31",
    review_status: "PENDING_STAFF_REVIEW",
    created_at: "2026-12-23T00:00:00Z",
    updated_at: "2026-12-23T00:00:00Z",
  });
  assert.equal(gbInsSummary, "Thames Motor Cover · £780.00/yr");
});

// ---------------------------------------------------------------------------
// 5. F&I Component Static Regression Guards
// ---------------------------------------------------------------------------
test("Admin, Partner, and Buyer F&I components remove silent GBP/mi fallbacks and label indicative quotes", () => {
  const adminFi = readPlatformComponent("AdminFinanceInsuranceManagementView.tsx");
  const partnerEnq = readPlatformComponent("PartnerEnquiriesView.tsx");
  const partnerHist = readPlatformComponent("PartnerHistoryView.tsx");
  const partnerDash = readPlatformComponent("PartnerDashboardView.tsx");
  const buyerFi = readPlatformComponent("BuyerFinanceInsuranceView.tsx");

  assert.equal(adminFi.includes('currency || "GBP"'), false);
  assert.equal(adminFi.includes("mi/yr"), false);
  assert.equal(adminFi.includes("0800-123456"), false);
  assert.equal(adminFi.includes("formatSeparatedRequestedFinanceBuckets"), true);
  assert.equal(adminFi.includes("formatSeparatedIndicativeQuoteBuckets"), true);
  assert.equal(adminFi.includes("getFIQuoteTaxNote"), true);

  assert.equal(partnerEnq.includes('|| "GBP"'), false);
  assert.equal(partnerEnq.includes("isSupportedFICurrency"), true);
  assert.equal(partnerEnq.includes("formatFIMonetaryAmount"), true);
  assert.equal(partnerEnq.includes("getFIQuoteTaxNote"), true);

  assert.equal(partnerHist.includes("formatFIMonetaryAmount"), true);
  assert.equal(partnerHist.includes("getFIQuoteTaxNote"), true);

  assert.equal(partnerDash.includes("formatSeparatedIndicativeQuoteBuckets"), true);
  assert.equal(buyerFi.includes("getFIQuoteTaxNote"), true);
});

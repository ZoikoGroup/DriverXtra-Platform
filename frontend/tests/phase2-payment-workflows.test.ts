import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import React from "react";
import { renderToString } from "react-dom/server";

import {
  formatCurrencyAmount,
  getCurrencyForCountry,
  getCurrencySymbol,
} from "../src/lib/currencies";
import {
  formatMinorTotalsSummary,
  isOrderEligibleForOnlinePayment,
  isSandboxSimulationAllowed,
  isValidStripeCheckoutUrl,
  resolveStripeReturnOrder,
} from "../src/lib/payment-helpers";
import {
  normalizeWorkOrderInvoice,
  normalizeWorkOrderSettlementDetail,
  normalizeWorkshopInvoicesResponse,
} from "../src/lib/api/client";

const SRC_DIR = path.resolve(__dirname, "../src/components/platform");

function readComponent(name: string): string {
  return fs.readFileSync(path.join(SRC_DIR, name), "utf-8");
}

// ---------------------------------------------------------------------------
// 1 & 2. Buyer Stripe success/cancel return & target resolution
// ---------------------------------------------------------------------------
test("resolveStripeReturnOrder matches order_id hint or exact session_id and ignores unrelated pending orders", () => {
  const orders = [
    { id: "ord-1", order_number: "DX-ORD-1", payment_reference: "cs_other", payment_status: "PENDING" },
    { id: "ord-2", order_number: "DX-ORD-2", payment_reference: "cs_target_2", payment_status: "PENDING" },
  ];

  assert.equal(resolveStripeReturnOrder(orders, "ord-2", "cs_target_2")?.id, "ord-2");
  assert.equal(resolveStripeReturnOrder(orders, "DX-ORD-2", null)?.id, "ord-2");
  assert.equal(resolveStripeReturnOrder(orders, null, "cs_target_2")?.id, "ord-2");
  assert.equal(resolveStripeReturnOrder(orders, null, "cs_nonexistent"), undefined);
});

test("BuyerOrdersView handles Stripe success return, missing session_id, cancel return, and clears CartContext only on verified success", () => {
  const src = readComponent("BuyerOrdersView.tsx");
  assert.match(src, /useCart\(\)/);
  assert.match(src, /stripeCheckout === "cancelled"/);
  assert.match(src, /stripeCheckout === "true"/);
  assert.match(src, /if \(!sessionId \|\| !sessionId\.trim\(\)\)/);
  assert.match(src, /if \(res\.status === "success"\)\s*\{\s*clearCart\(\)/);
  assert.match(src, /if \(target\.payment_status === "PAID"\)\s*\{\s*clearCart\(\)/);
});

// ---------------------------------------------------------------------------
// 3 & 4. Buyer pending-order Pay Now retry & Cart clearing only after confirm
// ---------------------------------------------------------------------------
test("isOrderEligibleForOnlinePayment identifies only unpaid, non-cancelled ONLINE orders", () => {
  assert.equal(
    isOrderEligibleForOnlinePayment({ payment_method: "ONLINE", payment_status: "PENDING", status: "PENDING_CONFIRMATION" }),
    true
  );
  assert.equal(
    isOrderEligibleForOnlinePayment({ payment_method: "ONLINE", payment_status: "FAILED", status: "PENDING_CONFIRMATION" }),
    true
  );
  assert.equal(
    isOrderEligibleForOnlinePayment({ payment_method: "ONLINE", payment_status: "PAID", status: "CONFIRMED" }),
    false
  );
  assert.equal(
    isOrderEligibleForOnlinePayment({ payment_method: "ONLINE", payment_status: "PENDING", status: "CANCELLED" }),
    false
  );
  assert.equal(
    isOrderEligibleForOnlinePayment({ payment_method: "COD", payment_status: "PENDING", status: "PENDING_CONFIRMATION" }),
    false
  );
});

test("BuyerOrdersView renders Pay Now retry with duplicate-submission lock and CartDrawer keeps cart until payment confirmed", () => {
  const ordersSrc = readComponent("BuyerOrdersView.tsx");
  assert.match(ordersSrc, /handlePayNowOrder/);
  assert.match(ordersSrc, /payingOrderLockRef/);
  assert.match(ordersSrc, /<span>Pay Now<\/span>/);

  const cartSrc = readComponent("CartDrawer.tsx");
  assert.match(cartSrc, /if \(verifyRes\.status === "success" && verifyRes\.order\)\s*\{\s*clearCart\(\)/);
  assert.match(cartSrc, /isValidStripeCheckoutUrl\(checkoutUrl\)/);
  assert.match(cartSrc, /Simulate Test Verification \(Sandbox\)/);
  assert.match(cartSrc, /isSandboxSimulationAllowed\(process\.env\.NODE_ENV,\s*pendingSession\?\.is_test_mode\)/);
});

// ---------------------------------------------------------------------------
// 5. Seller advertising Stripe success/cancel & no client_secret bypass
// ---------------------------------------------------------------------------
test("SellerAdvertisingView implements Stripe Hosted Checkout return handling and removes client_secret bypass", () => {
  const adSrc = readComponent("SellerAdvertisingView.tsx");
  assert.match(adSrc, /stripe_checkout=true&campaign_id=/);
  assert.match(adSrc, /stripe_checkout=cancelled&campaign_id=/);
  assert.match(adSrc, /confirmAdvertisingPayment\(campaignId,\s*verifyPayload\)/);
  assert.match(adSrc, /isValidStripeCheckoutUrl\(rawCheckoutUrl\)/);
  assert.equal(/client_secret:\s*session_data\.client_secret/.test(adSrc), false);
});

// ---------------------------------------------------------------------------
// 7 & 8. Workshop settlement & invoice normalization (deposit_paid_amount, FULLY_PAID, SUCCESS, nested invoice_data)
// ---------------------------------------------------------------------------
test("normalizeWorkOrderSettlementDetail aligns backend deposit_paid_amount, FULLY_PAID, SUCCESS, and provider keys", () => {
  const detail = normalizeWorkOrderSettlementDetail({
    work_order_id: "wo-99",
    work_order_number: "WO-20261223-99",
    status: "COMPLETED",
    settlement_status: "FULLY_PAID",
    original_quotation_amount: "400.00",
    approved_change_orders_amount: "100.00",
    authorized_total_amount: "500.00",
    deposit_paid_amount: "100.00",
    balance_paid_amount: "400.00",
    total_paid_amount: "500.00",
    outstanding_balance: "0.00",
    is_fully_settled: true,
    currency: "GBP",
    payments: [
      {
        id: "pmt-1",
        payment_number: "WP-001",
        payment_type: "FINAL",
        amount: "400.00",
        currency: "GBP",
        provider: "STRIPE",
        status: "SUCCESS",
      },
    ],
    invoice: {
      id: "inv-99",
      invoice_number: "INV-2026-099",
      workshop_name: "Apex Garage UK",
      customer_name: "Alice Buyer",
      currency: "GBP",
      subtotal_amount: "500.00",
      tax_rate_percent: "20.00",
      tax_amount: "0.00",
      discount_amount: "0.00",
      total_amount: "500.00",
      deposit_paid_amount: "100.00",
      balance_paid_amount: "400.00",
      total_paid_amount: "500.00",
      amount_due: "0.00",
      status: "PAID",
      issued_at: "2026-12-23T08:00:00Z",
      invoice_data: {
        workshop: { name: "Apex Garage UK", city: "London", contact_phone: "+44123456" },
        customer: { name: "Alice Buyer", email: "alice@example.test" },
        vehicle: { make: "BMW", model: "330e", year: 2022, registration_plate: "AB22 XYZ" },
        work_order_number: "WO-20261223-99",
        booking_number: "BK-2026-99",
        line_items: [
          {
            source: "QUOTATION",
            item_type: "LABOUR",
            description: "Brake Overhaul",
            quantity: "1.00",
            unit_price: "500.00",
            line_total: "500.00",
          },
        ],
      },
    },
  });

  assert.equal(detail.workshop_name, "Apex Garage UK");
  assert.equal(detail.deposit_paid_amount, "100.00");
  assert.equal(detail.verified_deposit_amount, "100.00");
  assert.equal(detail.balance_paid_amount, "400.00");
  assert.equal(detail.verified_balance_paid_amount, "400.00");
  assert.equal(detail.total_paid_amount, "500.00");
  assert.equal(detail.total_amount_paid, "500.00");
  assert.equal(detail.settlement_status, "FULLY_PAID");
  assert.equal(detail.payments[0].payment_provider, "STRIPE");
  assert.equal(detail.payments[0].status, "SUCCESS");

  assert.equal(detail.invoice?.customer_email, "alice@example.test");
  assert.equal(detail.invoice?.workshop_city, "London");
  assert.equal(detail.invoice?.booking_number, "BK-2026-99");
  assert.equal(detail.invoice?.line_items_snapshot.length, 1);
  assert.equal(detail.invoice?.line_items_snapshot[0].type, "LABOUR");
});

test("normalizeWorkOrderInvoice & normalizeWorkshopInvoicesResponse extract nested invoice_data and render cleanly", () => {
  const rawInvoice = {
    id: "inv-1",
    work_order: "wo-uuid-1",
    work_order_number: "WO-1",
    booking_number: "BK-1",
    invoice_number: "INV-1",
    status: "PAID",
    issued_at: "2026-12-23T10:00:00Z",
    subtotal_amount: "1000.00",
    tax_amount: "180.00",
    tax_rate_percent: "18.00",
    discount_amount: "0.00",
    total_amount: "1180.00",
    deposit_paid_amount: "200.00",
    balance_paid_amount: "980.00",
    total_paid_amount: "1180.00",
    amount_due: "0.00",
    outstanding_balance: "0.00",
    currency: "INR",
    workshop_name: "Mumbai Auto Works",
    customer_name: "Rohan Mehta",
    invoice_data: {
      workshop: { name: "Mumbai Auto Works", city: "Mumbai" },
      customer: { name: "Rohan Mehta", email: "rohan@example.test" },
      vehicle: { make: "Hyundai", model: "Creta", year: 2023, registration_plate: "MH01AB1234" },
      line_items: [
        {
          item_type: "PART",
          description: "OEM Ceramic Pads",
          quantity: "2.00",
          unit_price: "500.00",
          line_total: "1000.00",
        },
      ],
    },
  };

  const single = normalizeWorkOrderInvoice(rawInvoice);
  assert.equal(single.work_order_id, "wo-uuid-1");
  assert.equal(single.workshop_city, "Mumbai");
  assert.equal(single.customer_email, "rohan@example.test");
  assert.equal(single.line_items_snapshot[0].type, "PART");

  const list = normalizeWorkshopInvoicesResponse({ results: [rawInvoice], count: 1 });
  assert.equal(list.results[0].work_order_id, "wo-uuid-1");
  assert.equal(list.results[0].vehicle_display, "2023 Hyundai Creta");
  assert.equal(list.results[0].vehicle_registration_plate, "MH01AB1234");
  assert.equal(list.results[0].invoice_date, "2026-12-23");
  assert.equal(list.results[0].subtotal, "1000.00");
  assert.equal(list.results[0].amount_paid, "1180.00");

  const html = renderToString(
    React.createElement(
      "div",
      null,
      single.line_items_snapshot.map((li, i) =>
        React.createElement("span", { key: i }, `${li.type}:${li.description}:${li.line_total}`)
      )
    )
  );
  assert.match(html, /PART:OEM Ceramic Pads:1000\.00/);
});

// ---------------------------------------------------------------------------
// 9. Workshop cancelled-payment modal, client_secret bypass removal, & service_price
// ---------------------------------------------------------------------------
test("BuyerWorkshopsView opens cancelled modals on return and removes client_secret bypasses; WorkshopLandingView uses service_price", () => {
  const buyerWsSrc = readComponent("BuyerWorkshopsView.tsx");
  assert.match(buyerWsSrc, /depositCancelled === "true"[\s\S]*setDepositModalOpen\(true\)/);
  assert.match(buyerWsSrc, /settleCancelled === "true"[\s\S]*setSettlementModalOpen\(true\)/);
  assert.match(buyerWsSrc, /settlementUIState === "cancelled"/);
  assert.equal(/Confirm Stripe Payment/.test(buyerWsSrc), false);
  assert.equal(/client_secret:\s*pSession\.client_secret/.test(buyerWsSrc), false);

  const wsLandingSrc = readComponent("WorkshopLandingView.tsx");
  assert.match(wsLandingSrc, /svc\.service_price \|\| svc\.quoted_price \|\| 65/);
  assert.match(wsLandingSrc, /settlement_status === "FULLY_PAID" \|\| settlementDetail\.settlement_status === "SETTLED"/);
  assert.match(wsLandingSrc, /p\.status === "SUCCESS" \|\| p\.status === "VERIFIED"/);
});

// ---------------------------------------------------------------------------
// 10. Production sandbox controls & Hosted Checkout URL validation
// ---------------------------------------------------------------------------
test("Sandbox simulation controls are strictly blocked in production and non-test sessions", () => {
  assert.equal(isSandboxSimulationAllowed("production", true), false);
  assert.equal(isSandboxSimulationAllowed("production", false), false);
  assert.equal(isSandboxSimulationAllowed("development", false), false);
  assert.equal(isSandboxSimulationAllowed("development", undefined), false);
  assert.equal(isSandboxSimulationAllowed("development", true), true);

  assert.equal(isValidStripeCheckoutUrl("https://checkout.stripe.com/c/pay/cs_test_123"), true);
  assert.equal(isValidStripeCheckoutUrl("https://billing.stripe.com/p/session/123"), true);
  assert.equal(isValidStripeCheckoutUrl("http://localhost:3000/platform?tab=my_orders"), false);
  assert.equal(isValidStripeCheckoutUrl("https://evil.example.com/pay"), false);
});

// ---------------------------------------------------------------------------
// 11. Multi-currency formatting & Seller currency derivation
// ---------------------------------------------------------------------------
test("Multi-currency helpers format INR and GBP consistently and handle mixed totals cleanly", () => {
  assert.equal(getCurrencySymbol("INR"), "₹");
  assert.equal(getCurrencySymbol("GBP"), "£");
  assert.equal(getCurrencyForCountry("India"), "INR");
  assert.equal(getCurrencyForCountry("United Kingdom"), "GBP");

  assert.equal(formatCurrencyAmount("1250.5", "INR"), "₹ 1250.50");
  assert.equal(formatCurrencyAmount(99.9, "GBP"), "£ 99.90");

  assert.equal(
    formatMinorTotalsSummary([
      { currency: "GBP", amountMinor: 5000 },
      { currency: "GBP", amountMinor: 2500 },
    ]),
    "£ 75.00"
  );
  assert.equal(
    formatMinorTotalsSummary([
      { currency: "GBP", amountMinor: 5000 },
      { currency: "INR", amountMinor: 100000 },
    ]),
    "£ 50.00 · ₹ 1000.00"
  );

  const invSrc = readComponent("SellerInventoryView.tsx");
  assert.match(invSrc, /resolveSellerCurrency/);
  assert.equal(/currency:\s*"GBP"/.test(invSrc), false);
  const sellerOrdersSrc = readComponent("SellerOrdersView.tsx");
  assert.match(sellerOrdersSrc, /ret\.currency \|\|[\s\S]*ret\.order_currency/);
});

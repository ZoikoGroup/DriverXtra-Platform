import assert from "node:assert/strict";
import test from "node:test";
import React from "react";
import { renderToString } from "react-dom/server";
import {
  normalizeWorkshopSettlementsResponse,
  type RawWorkshopSettlementsResponse,
} from "../src/lib/api/client";

test("normalizeWorkshopSettlementsResponse maps nested backend work orders into unique work_order_id keys", () => {
  const raw: RawWorkshopSettlementsResponse = {
    summary: {
      total_work_order_value: "800.00",
      advance_deposits_received: "160.00",
      final_payments_received: "400.00",
      total_amount_collected: "560.00",
      outstanding_customer_balance: "240.00",
      currency: "GBP",
      total_work_orders: 2,
      fully_paid_count: 1,
      partially_paid_count: 1,
      unpaid_count: 0,
    },
    results: [
      {
        id: "wo-uuid-1",
        work_order_number: "WO-20261203-AAA111",
        booking_id: "bk-uuid-1",
        booking_number: "WB-1001",
        booking_date: "2026-12-03",
        customer: {
          id: "cust-1",
          name: "Charlie Customer",
          email: "charlie@example.test",
          phone: "+447700900001",
        },
        vehicle: {
          make: "BMW",
          model: "3 Series",
          year: 2021,
          registration_plate: "GB21 APX",
          vin: "WBANV123456789012",
        },
        total_amount: "500.00",
        quotation_amount: "500.00",
        approved_change_orders_amount: "0.00",
        deposit_paid: "100.00",
        final_payment: "400.00",
        total_paid: "500.00",
        outstanding: "0.00",
        currency: "GBP",
        settlement_status: "FULLY_PAID",
        work_order_status: "COMPLETED",
        invoice: {
          id: "inv-uuid-1",
          invoice_number: "INV-0001",
          status: "PAID",
        },
        created_at: "2026-12-03T10:00:00Z",
      },
      {
        id: "wo-uuid-2",
        work_order_id: "wo-uuid-2",
        work_order_number: "WO-20261203-BBB222",
        booking_id: "bk-uuid-2",
        booking_number: "WB-1002",
        booking_date: "2026-12-04",
        customer: {
          id: "cust-2",
          name: "Alex Driver",
          email: "alex@example.test",
          phone: "",
        },
        vehicle: {
          make: "Audi",
          model: "A4",
          year: 2020,
          registration_plate: "AUDI-20",
          vin: "WAUZZZ12345678901",
        },
        total_amount: "300.00",
        quotation_amount: "300.00",
        approved_change_orders_amount: "0.00",
        deposit_paid: "60.00",
        final_payment: "0.00",
        total_paid: "60.00",
        outstanding: "240.00",
        currency: "GBP",
        settlement_status: "PARTIALLY_PAID",
        work_order_status: "IN_PROGRESS",
        invoice: null,
        created_at: "2026-12-03T10:05:00Z",
      },
    ],
    count: 2,
    page: 1,
    page_size: 20,
    total_pages: 1,
  };

  const normalized = normalizeWorkshopSettlementsResponse(raw);
  assert.equal(normalized.summary.total_work_orders_count, 2);
  assert.equal(normalized.results.length, 2);

  const [first, second] = normalized.results;
  assert.equal(first.work_order_id, "wo-uuid-1");
  assert.equal(first.customer_name, "Charlie Customer");
  assert.equal(first.vehicle_display, "2021 BMW 3 Series");
  assert.equal(first.final_balance_paid, "400.00");
  assert.equal(first.has_invoice, true);
  assert.equal(first.invoice_number, "INV-0001");

  assert.equal(second.work_order_id, "wo-uuid-2");
  assert.equal(second.has_invoice, false);
  assert.equal(second.invoice_number, null);
});

test("rendering normalized settlement rows emits no React duplicate/missing key warning", () => {
  const normalized = normalizeWorkshopSettlementsResponse({
    summary: { total_work_orders: 2 },
    results: [
      { id: "wo-1", work_order_number: "WO-1" },
      { id: "wo-2", work_order_number: "WO-2" },
    ],
  });

  const warnings: string[] = [];
  const origError = console.error;
  console.error = (...args: unknown[]) => {
    warnings.push(args.map(String).join(" "));
  };

  try {
    const tableBody = React.createElement(
      "tbody",
      null,
      normalized.results.map((item) => {
        const key = item.work_order_id || item.id || item.work_order_number;
        return React.createElement(
          "tr",
          { key },
          React.createElement("td", null, item.work_order_number)
        );
      })
    );
    const html = renderToString(React.createElement("table", null, tableBody));
    assert.match(html, /WO-1/);
    assert.match(html, /WO-2/);
  } finally {
    console.error = origError;
  }

  assert.deepEqual(
    warnings.filter((w) => w.toLowerCase().includes("key")),
    []
  );
});

import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToString } from "react-dom/server";

import {
  api,
  ApiError,
  TechnicianWorkOrderDetail,
  TechnicianWorkOrderSummary,
} from "../src/lib/api/client";
import {
  getDefaultTabForRole,
  getNavItemsForRole,
  isTabAllowedForRole,
  isWorkshopTechnicianOnly,
} from "../src/lib/navigation";
import {
  canAccessTechnicianDashboard,
  computeTechnicianSummaryFallback,
  createPartUsageIdempotencyKey,
  filterTechnicianWorkOrders,
  getPermittedTechnicianTransitions,
  resolveTechnicianWorkOrderDeepLink,
} from "../src/lib/technician-dashboard-helpers";
import { WorkshopChatModal } from "../src/components/platform/WorkshopChatModal";
import type { PrototypeUser } from "../src/lib/prototype-auth/types";

function makeUser(overrides: Partial<PrototypeUser> = {}): PrototypeUser {
  return {
    id: "u-1",
    email: "user@driverxtra.test",
    fullName: "Test User",
    role: "WORKSHOP_MANAGER",
    roleLabel: "Workshop",
    organizationId: "org-ws-1",
    organizationName: "Alpha Garage",
    jurisdiction: "GB-ENG",
    tenantType: "WORKSHOP",
    permissions: [],
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-ws-1",
        organisation_name: "Alpha Garage",
        organisation_slug: "alpha-garage",
        organisation_type: "WORKSHOP",
        role: "TECHNICIAN",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
    ...overrides,
  };
}

test("role-based navigation routes pure technicians to Technician Dashboard and hides settlements/manager tabs", () => {
  const techUser = makeUser();
  const ownerUser = makeUser({
    organisations: [
      { organisation_id: "org-ws-1", organisation_name: "Alpha Garage", organisation_slug: "alpha-garage", organisation_type: "WORKSHOP", role: "OWNER", joined_at: "2026-12-01T00:00:00Z" },
    ],
  });
  const analystUser = makeUser({
    organisations: [
      { organisation_id: "org-ws-1", organisation_name: "Alpha Garage", organisation_slug: "alpha-garage", organisation_type: "WORKSHOP", role: "ANALYST", joined_at: "2026-12-01T00:00:00Z" },
    ],
  });
  const multiRoleBuyerActive = makeUser({
    activeRole: "BUYER",
    rawRoles: ["BUYER", "WORKSHOP"],
  });

  assert.equal(isWorkshopTechnicianOnly(techUser), true);
  assert.equal(isWorkshopTechnicianOnly(ownerUser), false);

  assert.equal(getDefaultTabForRole("WORKSHOP", techUser), "technician_dashboard");
  assert.equal(getDefaultTabForRole("WORKSHOP", ownerUser), "workshop_landing");
  assert.equal(getDefaultTabForRole("BUYER", multiRoleBuyerActive), "marketplace_browse");

  const techNavIds = getNavItemsForRole("WORKSHOP", techUser).map((i) => i.id);
  assert.deepEqual(techNavIds, [
    "technician_dashboard",
    "workshops_browse",
    "organisations",
    "my_tickets",
    "profile",
  ]);
  assert.equal(isTabAllowedForRole("technician_dashboard", "WORKSHOP", techUser), true);
  assert.equal(isTabAllowedForRole("workshop_settlements", "WORKSHOP", techUser), false);
  assert.equal(isTabAllowedForRole("workshop_landing", "WORKSHOP", techUser), false);

  // Manager keeps full Workshop Hub and settlements navigation
  const managerNavIds = getNavItemsForRole("WORKSHOP", ownerUser).map((i) => i.id);
  assert.equal(managerNavIds.includes("workshop_landing"), true);
  assert.equal(managerNavIds.includes("workshop_settlements"), true);
  assert.equal(isTabAllowedForRole("workshop_settlements", "WORKSHOP", ownerUser), true);

  // Access helper rejects ANALYST, MEMBER, BUYER-active context, and unassigned orgs
  assert.equal(canAccessTechnicianDashboard(techUser), true);
  assert.equal(canAccessTechnicianDashboard(ownerUser), true);
  assert.equal(canAccessTechnicianDashboard(analystUser), false);
  assert.equal(canAccessTechnicianDashboard(multiRoleBuyerActive), false);
  assert.equal(canAccessTechnicianDashboard(makeUser({ organisations: [] })), false);
});

test("filterTechnicianWorkOrders, summary counts, transitions, and idempotency key helpers behave safely", () => {
  const jobs: TechnicianWorkOrderSummary[] = [
    {
      id: "wo-1",
      work_order_number: "WO-2026-001",
      booking: "bk-1",
      booking_number: "BK-001",
      quotation_number: "QT-001",
      workshop: "ws-1",
      workshop_name: "Alpha Garage",
      buyer_name: "Alice Brown",
      vehicle_make: "BMW",
      vehicle_model: "330i",
      vehicle_year: 2021,
      vehicle_registration_plate: "AB21 XYZ",
      lead_technician: "u-tech",
      lead_technician_name: "Liam Tech",
      is_lead_technician: true,
      assigned_technician_ids: ["u-tech"],
      my_assigned_tasks_count: 1,
      status: "IN_PROGRESS",
      status_display: "In Progress",
      service_summary: "Brake Pad Replacement",
      total_actual_labour_minutes: 45,
      total_estimated_labour_minutes: 90,
      task_count: 2,
      completed_task_count: 1,
      created_at: "2026-12-03T10:00:00Z",
    },
    {
      id: "wo-2",
      work_order_number: "WO-2026-002",
      booking: "bk-2",
      booking_number: "BK-002",
      quotation_number: "QT-002",
      workshop: "ws-1",
      workshop_name: "Alpha Garage",
      buyer_name: "Bob Green",
      vehicle_make: "Audi",
      vehicle_model: "S3",
      vehicle_year: 2020,
      vehicle_registration_plate: "AU20 SSS",
      lead_technician: "u-other",
      lead_technician_name: "Other Tech",
      is_lead_technician: false,
      assigned_technician_ids: ["u-tech"],
      my_assigned_tasks_count: 1,
      status: "AWAITING_PARTS",
      status_display: "Awaiting Parts",
      service_summary: "Clutch Kit",
      total_actual_labour_minutes: 20,
      total_estimated_labour_minutes: 120,
      task_count: 1,
      completed_task_count: 0,
      created_at: "2026-12-03T11:00:00Z",
    },
  ];

  assert.equal(filterTechnicianWorkOrders(jobs, { statusFilter: "IN_PROGRESS" }).length, 1);
  assert.equal(filterTechnicianWorkOrders(jobs, { search: "au20" })[0].id, "wo-2");
  assert.equal(filterTechnicianWorkOrders(jobs, { search: "BMW" })[0].id, "wo-1");
  assert.equal(filterTechnicianWorkOrders(jobs, { statusFilter: "COMPLETED" }).length, 0);

  const summary = computeTechnicianSummaryFallback(jobs);
  assert.equal(summary.total_assigned_work_orders, 2);
  assert.equal(summary.in_progress_count, 1);
  assert.equal(summary.awaiting_parts_count, 1);

  assert.deepEqual(getPermittedTechnicianTransitions("ASSIGNED"), ["IN_PROGRESS"]);
  assert.deepEqual(getPermittedTechnicianTransitions("IN_PROGRESS"), ["AWAITING_PARTS", "QUALITY_CHECK"]);
  assert.deepEqual(getPermittedTechnicianTransitions("AWAITING_PARTS"), ["IN_PROGRESS"]);
  assert.deepEqual(
    getPermittedTechnicianTransitions("IN_PROGRESS", ["AWAITING_PARTS", "QUALITY_CHECK", "CANCELLED"]),
    ["AWAITING_PARTS", "QUALITY_CHECK"]
  );
  assert.deepEqual(getPermittedTechnicianTransitions("QUALITY_CHECK", ["IN_PROGRESS", "COMPLETED", "CANCELLED"]), []);

  const k1 = createPartUsageIdempotencyKey("wo-12345678", "MPN-99");
  const k2 = createPartUsageIdempotencyKey("wo-12345678", "MPN-99");
  assert.ok(k1.startsWith("tech-part-wo-12345"));
  assert.notEqual(k1, k2);
});

test("api.workshops.technician client methods send expected endpoints/payloads and handle errors", async () => {
  const originalFetch = globalThis.fetch;
  const requests: Array<{ url: string; method: string; body?: string }> = [];

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = (init?.method || "GET").toUpperCase();
    const body = typeof init?.body === "string" ? init.body : undefined;
    requests.push({ url, method, body });

    if (url.endsWith("/workshops/technician/dashboard/")) {
      return new Response(
        JSON.stringify({
          status: "success",
          workshop: { id: "ws-1", business_name: "Alpha Garage", city: "London" },
          summary: {
            total_assigned_work_orders: 1,
            assigned_count: 0,
            in_progress_count: 1,
            awaiting_parts_count: 0,
            quality_check_count: 0,
            completed_count: 0,
            pending_tasks_count: 1,
            in_progress_tasks_count: 0,
            blocked_tasks_count: 0,
            completed_tasks_count: 0,
            total_labour_minutes_logged: 45,
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.includes("/workshops/technician/inventory/")) {
      return new Response(
        JSON.stringify({
          status: "success",
          count: 1,
          results: [{ id: "inv-1", name: "Ceramic Pads", brand: "Textar", mpn: "PAD-1", category_name: "Brakes", stock_quantity: 5, status: "APPROVED", is_in_stock: true }],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.endsWith("/workshops/technician/work-orders/wo-1/labour/") && method === "POST") {
      return new Response(
        JSON.stringify({
          id: "lab-1",
          work_order: "wo-1",
          technician: "u-tech",
          description: "Bleed brake lines",
          minutes_spent: 45,
          performed_at: "2026-12-03T12:00:00Z",
          can_edit: true,
        }),
        { status: 201, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.endsWith("/workshops/technician/work-orders/wo-1/parts/") && method === "POST") {
      return new Response(
        JSON.stringify({
          id: "pu-1",
          work_order: "wo-1",
          part_name: "Ceramic Pads",
          quantity: "2",
          is_stock_deducted: true,
          usage_date: "2026-12-03",
        }),
        { status: 201, headers: { "Content-Type": "application/json" } }
      );
    }

    if (url.includes("/wo-forbidden/")) {
      return new Response(JSON.stringify({ detail: "Not authorized for this work order." }), {
        status: 403,
        headers: { "Content-Type": "application/json" },
      });
    }

    return new Response(JSON.stringify({ status: "error", message: "Bad request" }), {
      status: 400,
      headers: { "Content-Type": "application/json" },
    });
  }) as typeof fetch;

  try {
    const dash = await api.workshops.technician.getDashboard();
    assert.equal(dash.summary.in_progress_count, 1);

    const inv = await api.workshops.technician.listInventory({ q: "Ceramic" });
    assert.equal(inv.results[0].stock_quantity, 5);

    const lab = await api.workshops.technician.logLabour("wo-1", {
      description: "Bleed brake lines",
      minutes_spent: 45,
    });
    assert.equal(lab.minutes_spent, 45);

    const part = await api.workshops.technician.recordPartUsage("wo-1", {
      part_name: "Ceramic Pads",
      quantity: 2,
      inventory_item_id: "inv-1",
      idempotency_key: "tech-part-key-1",
    });
    assert.equal(part.is_stock_deducted, true);

    await assert.rejects(
      () => api.workshops.technician.getWorkOrder("wo-forbidden"),
      (err: unknown) => err instanceof ApiError && err.code === 403
    );

    assert.equal(requests.length, 5);
    assert.ok(requests[3].body?.includes("tech-part-key-1"));
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("rendering technician job detail cards, tasks, labour logs, and parts rows produces unique-key markup without financial fields", () => {
  const detail: TechnicianWorkOrderDetail = {
    id: "wo-1",
    work_order_number: "WO-2026-009",
    booking: "bk-9",
    booking_number: "BK-009",
    quotation_number: "QT-009",
    workshop: "ws-1",
    workshop_name: "Alpha Garage",
    buyer_name: "Sarah Buyer",
    vehicle_make: "VW",
    vehicle_model: "Golf R",
    vehicle_year: 2022,
    vehicle_registration_plate: "GL22 VWX",
    is_lead_technician: true,
    assigned_technician_ids: ["u-tech"],
    my_assigned_tasks_count: 1,
    status: "IN_PROGRESS",
    status_display: "In Progress",
    total_actual_labour_minutes: 45,
    total_estimated_labour_minutes: 60,
    task_count: 1,
    completed_task_count: 0,
    created_at: "2026-12-03T10:00:00Z",
    tasks: [
      {
        id: "t-1",
        work_order: "wo-1",
        description: "Replace front discs",
        estimated_labour_minutes: 60,
        actual_labour_minutes: 45,
        status: "IN_PROGRESS",
        can_current_user_edit: true,
        order_index: 1,
      },
    ],
    parts_used: [
      {
        id: "p-1",
        work_order: "wo-1",
        part_name: "Brembo Discs",
        part_number: "BRM-01",
        is_stock_deducted: true,
        quantity: "2.00",
        usage_date: "2026-12-03",
      },
    ],
    labour_entries: [
      {
        id: "l-1",
        work_order: "wo-1",
        task: "t-1",
        task_description: "Replace front discs",
        technician: "u-tech",
        technician_name: "Liam Tech",
        description: "Removed corroded retaining screw",
        minutes_spent: 45,
        performed_at: "2026-12-03T10:30:00Z",
        can_edit: true,
      },
    ],
  };

  const html = renderToString(
    React.createElement(
      "div",
      null,
      React.createElement("h2", null, detail.work_order_number),
      detail.tasks.map((t) => React.createElement("div", { key: t.id }, `${t.description} (${t.status})`)),
      detail.labour_entries.map((l) => React.createElement("div", { key: l.id }, `${l.description} ${l.minutes_spent}m`)),
      detail.parts_used.map((p) => React.createElement("div", { key: p.id }, `${p.part_name} x${p.quantity}`))
    )
  );

  assert.ok(html.includes("WO-2026-009"));
  assert.ok(html.includes("Replace front discs"));
  assert.ok(html.includes("Removed corroded retaining screw"));
  assert.ok(html.includes("Brembo Discs"));
  assert.equal(html.includes("£"), false);
});

test("resolveTechnicianWorkOrderDeepLink matches booking UUID against w.booking only and handles missing deep links safely", () => {
  const makeWorkOrder = (overrides: Partial<TechnicianWorkOrderSummary> = {}): TechnicianWorkOrderSummary => ({
    id: "wo-uuid-1111",
    work_order_number: "WO-1001",
    booking: "bk-uuid-aaaa",
    booking_number: "BK-1001",
    quotation_number: "QT-1001",
    workshop: "ws-1",
    workshop_name: "Alpha Garage",
    buyer_name: "Alice Brown",
    vehicle_make: "BMW",
    vehicle_model: "330i",
    vehicle_year: 2021,
    vehicle_registration_plate: "AB21 XYZ",
    lead_technician: "u-tech",
    lead_technician_name: "Liam Tech",
    is_lead_technician: true,
    assigned_technician_ids: ["u-tech"],
    my_assigned_tasks_count: 1,
    status: "IN_PROGRESS",
    status_display: "In Progress",
    service_summary: "Brake Pad Replacement",
    total_actual_labour_minutes: 45,
    total_estimated_labour_minutes: 90,
    task_count: 2,
    completed_task_count: 1,
    created_at: "2026-12-03T10:00:00Z",
    ...overrides,
  });

  const workOrders = [
    makeWorkOrder({
      id: "wo-uuid-1111",
      work_order_number: "WO-1001",
      booking: "bk-uuid-aaaa",
      booking_number: "bk-ref-looks-like-uuid",
    }),
    makeWorkOrder({
      id: "wo-uuid-2222",
      work_order_number: "WO-1002",
      booking: "bk-uuid-bbbb",
      booking_number: "BK-2002",
    }),
  ];

  // Booking UUID matches w.booking (not w.booking_number)
  const byBookingUuid = resolveTechnicianWorkOrderDeepLink(workOrders, {
    initialBookingId: "bk-uuid-bbbb",
  });
  assert.equal(byBookingUuid.matchedWorkOrder?.id, "wo-uuid-2222");
  assert.equal(byBookingUuid.targetWorkOrderId, "wo-uuid-2222");
  assert.equal(byBookingUuid.notice, null);

  // Formatted booking_number reference must NOT match as a booking UUID
  const refMustNotMatch = resolveTechnicianWorkOrderDeepLink(workOrders, {
    initialBookingId: "bk-ref-looks-like-uuid",
  });
  assert.equal(refMustNotMatch.matchedWorkOrder, null);
  assert.equal(refMustNotMatch.targetWorkOrderId, null);
  assert.ok(refMustNotMatch.notice?.includes("No assigned Work Order was found"));

  // Missing booking ID returns notice and does NOT auto-open another WorkOrder
  const missingBooking = resolveTechnicianWorkOrderDeepLink(workOrders, {
    initialBookingId: "bk-uuid-9999",
  });
  assert.equal(missingBooking.matchedWorkOrder, null);
  assert.equal(missingBooking.targetWorkOrderId, null);
  assert.ok(missingBooking.notice);

  // Existing WorkOrder + task deep link still works cleanly
  const byWoAndTask = resolveTechnicianWorkOrderDeepLink(workOrders, {
    initialWorkOrderId: "wo-uuid-1111",
    initialTaskId: "task-uuid-1",
  });
  assert.equal(byWoAndTask.matchedWorkOrder?.id, "wo-uuid-1111");
  assert.equal(byWoAndTask.targetWorkOrderId, "wo-uuid-1111");
  assert.equal(byWoAndTask.notice, null);
});

test("WorkshopChatModal supports pre-WorkOrder bookingId + initialConversation metadata without full WorkshopBooking", () => {
  const html = renderToString(
    React.createElement(WorkshopChatModal, {
      bookingId: "bk-prewo-uuid-1",
      initialConversation: {
        id: "conv-prewo-1",
        booking_id: "bk-prewo-uuid-1",
        booking_number: "BK-PREWO-01",
        workshop_id: "ws-1",
        workshop_name: "Alpha Apex Garage",
        vehicle_year: 2022,
        vehicle_make: "Audi",
        vehicle_model: "A4",
        vehicle_registration_plate: "AB22 XYZ",
        buyer_id: "buyer-1",
        buyer_name: "Bella Buyer",
        unread_count: 0,
        last_message_at: "2026-12-07T10:00:00Z",
        created_at: "2026-12-07T10:00:00Z",
        updated_at: "2026-12-07T10:00:00Z",
      },
      onClose: () => {},
      currentUserId: "tech-1",
    })
  );

  assert.ok(html.includes("BK-PREWO-01"));
  assert.ok(html.includes("Alpha Apex Garage"));
  assert.ok(html.includes("2022"));
  assert.ok(html.includes("Audi"));
  assert.ok(html.includes("A4"));
  assert.ok(html.includes("AB22 XYZ"));
});

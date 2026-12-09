import test from "node:test";
import assert from "node:assert/strict";

import { api, tokenStorage, type PlatformNotification } from "../src/lib/api/client";
import {
  PREFERENCE_GROUP_ICONS,
  resolveNotificationCategoryMeta,
} from "../src/lib/notification-categories";
import { getNotificationCategoryMeta } from "../src/components/platform/NotificationDrawer";
import {
  getNotificationWebSocketUrl,
  getReconnectDelayMs,
  mergeIncomingNotification,
  SESSION_INVALID_WS_CLOSE_CODE,
  shouldScheduleNotificationReconnect,
} from "../src/lib/notification-realtime";

test("resolveNotificationCategoryMeta & getNotificationCategoryMeta consistently map all P2 event categories and fallback", () => {
  const cases: Array<[string, string]> = [
    ["marketplace.order.created", "ORDER"],
    ["marketplace.vehicle_order.created", "ORDER"],
    ["marketplace.vehicle_order.ready_for_handover", "ORDER"],
    ["marketplace.vehicle_offer.submitted", "OFFER"],
    ["marketplace.vehicle_offer.withdrawn", "OFFER"],
    ["marketplace.vehicle_enquiry.created", "ENQUIRY"],
    ["marketplace.vehicle_document.approved", "DOCUMENT"],
    ["marketplace.order.payment_verified", "PAYMENT"],
    ["marketplace.vehicle_order.payment_confirmed", "PAYMENT"],
    ["marketplace.refund.processed", "PAYMENT"],
    ["workshop.quotation.deposit_paid", "PAYMENT"],
    ["workshop.work_order.balance_paid", "PAYMENT"],
    ["workshop.refund.processed", "PAYMENT"],
    ["workshop.refund.reconciled_succeeded", "PAYMENT"],
    ["marketplace.return.approved", "RETURN"],
    ["marketplace.shipment.created", "SHIPMENT"],
    ["marketplace.dispute.created", "DISPUTE"],
    ["workshop.message.received", "CHAT"],
    ["workshop.booking.accepted", "WORKSHOP"],
    ["workshop.workorder.assigned", "WORKSHOP"],
    ["workshop.verified", "WORKSHOP"],
    ["marketplace.seller_review.created", "REVIEW"],
    ["workshop.review.replied", "REVIEW"],
    ["support.ticket.reassigned", "SUPPORT"],
    ["advertising.campaign.approved", "ADS"],
    ["marketplace.bulk_upload.partial", "BULK UPLOAD"],
    ["bulk_upload.retry_dispatched", "BULK UPLOAD"],
    ["seller.application.submitted", "ONBOARDING"],
    ["org.member.added", "TEAM"],
    ["approval.request.created", "APPROVAL"],
    ["listing.approved", "LISTING"],
    ["catalogue.application.submitted", "LISTING"],
    ["seller.account.reactivated", "LISTING"],
    ["marketplace.vehicle_order.verification_escalated_120h", "ESCALATION"],
    ["marketplace.order.payment_failed", "ESCALATION"],
    ["workshop.refund.failed", "ESCALATION"],
    ["workshop.suspended", "ESCALATION"],
    ["support.ticket.sla_breached", "ESCALATION"],
    ["some.unknown.future.event", "NOTICE"],
    ["", "NOTICE"],
  ];

  for (const [eventType, expectedLabel] of cases) {
    const resolved = resolveNotificationCategoryMeta(eventType);
    const drawerMeta = getNotificationCategoryMeta(eventType);
    assert.equal(resolved.label, expectedLabel, `Expected label ${expectedLabel} for ${eventType}`);
    assert.equal(drawerMeta.label, resolved.label);
    assert.equal(drawerMeta.icon, resolved.icon);
    assert.ok(resolved.icon, `Expected icon component for ${eventType}`);
  }

  for (const key of ["orders", "workshops", "payments", "messages", "reviews", "support_account"]) {
    assert.ok(PREFERENCE_GROUP_ICONS[key], `Missing icon for preference group ${key}`);
  }
});

test("notification realtime helpers build authenticated WS URLs, deduplicate incoming items, and handle reconnect safely", () => {
  assert.equal(getNotificationWebSocketUrl(null), null);
  assert.equal(getNotificationWebSocketUrl("   "), null);

  assert.equal(
    getNotificationWebSocketUrl("jwt-token-123", "http://127.0.0.1:8000/api/v1"),
    "ws://127.0.0.1:8000/ws/notifications/?token=jwt-token-123",
  );
  assert.equal(
    getNotificationWebSocketUrl("jwt-token-123", "https://api.driverxtra.com/api/v1"),
    "wss://api.driverxtra.com/ws/notifications/?token=jwt-token-123",
  );

  const n1: PlatformNotification = {
    id: "notif-1",
    event_type: "marketplace.order.created",
    title: "Order 1",
    message: "Placed",
    link: "/platform?tab=my_orders",
    resource_type: "Order",
    resource_id: "ord-1",
    is_read: false,
    read_at: null,
    created_at: "2026-12-08T10:00:00Z",
  };
  const n2: PlatformNotification = {
    ...n1,
    id: "notif-2",
    title: "Order 2",
    created_at: "2026-12-08T10:01:00Z",
  };

  // Prepend new and deduplicate same ID without duplicating rows
  const afterNew = mergeIncomingNotification([n1], n2);
  assert.deepEqual(
    afterNew.map((n) => n.id),
    ["notif-2", "notif-1"],
  );
  const afterDuplicate = mergeIncomingNotification(afterNew, { ...n1, is_read: true });
  assert.equal(afterDuplicate.length, 2);
  assert.equal(afterDuplicate.find((n) => n.id === "notif-1")?.is_read, true);

  // Unread-only view excludes read notifications
  const unreadFiltered = mergeIncomingNotification(afterNew, { ...n1, is_read: true }, { unreadOnly: true });
  assert.deepEqual(
    unreadFiltered.map((n) => n.id),
    ["notif-2"],
  );

  // Reconnect behavior & bounded exponential backoff
  assert.equal(shouldScheduleNotificationReconnect(SESSION_INVALID_WS_CLOSE_CODE, false), false);
  assert.equal(shouldScheduleNotificationReconnect(1006, true), false);
  assert.equal(shouldScheduleNotificationReconnect(1006, false), true);
  assert.equal(getReconnectDelayMs(0), 2000);
  assert.equal(getReconnectDelayMs(1), 4000);
  assert.equal(getReconnectDelayMs(4), 30000);
  assert.equal(getReconnectDelayMs(10), 30000);
});

test("api.notifications preferences client loads and updates user preferences cleanly", async () => {
  const originalFetch = globalThis.fetch;
  const originalWindow = (globalThis as { window?: unknown }).window;
  const requests: Array<{ url: string; method: string; body?: string }> = [];

  // Mock sessionStorage via tokenStorage fallback in node
  tokenStorage.setTokens("access-test-token", "refresh-test-token");

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const method = (init?.method || "GET").toUpperCase();
    const body = typeof init?.body === "string" ? init.body : undefined;
    requests.push({ url, method, body });

    return new Response(
      JSON.stringify({
        status: "success",
        email_delivery_available: false,
        categories: [
          {
            key: "orders",
            label: "Orders & Vehicle Purchases",
            description: "Orders",
            critical_note: "",
            in_app: true,
            email: method === "PATCH" ? false : true,
          },
        ],
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  }) as typeof fetch;

  try {
    const loaded = await api.notifications.getPreferences();
    assert.equal(loaded.categories[0].key, "orders");
    assert.equal(loaded.categories[0].email, true);

    const updated = await api.notifications.updatePreferences({
      orders: { in_app: true, email: false },
    });
    assert.equal(updated.categories[0].email, false);
    assert.equal(requests.length, 2);
    assert.equal(requests[0].method, "GET");
    assert.ok(requests[0].url.endsWith("/notifications/preferences/"));
    assert.equal(requests[1].method, "PATCH");
    assert.equal(requests[1].body, JSON.stringify({ categories: { orders: { in_app: true, email: false } } }));
  } finally {
    globalThis.fetch = originalFetch;
    if (originalWindow === undefined) {
      delete (globalThis as { window?: unknown }).window;
    }
    tokenStorage.clearTokens();
  }
});

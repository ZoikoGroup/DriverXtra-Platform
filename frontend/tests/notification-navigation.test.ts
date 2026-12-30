import test from "node:test";
import assert from "node:assert/strict";
import React from "react";
import { renderToString } from "react-dom/server";

import {
  hasNavigableNotificationLink,
  resolveBuyerBookingDeepLink,
  resolveNotificationNavigation,
  sanitizeNotificationIdentifier,
} from "../src/lib/notification-navigation";
import type { WorkshopBooking } from "../src/lib/api/client";
import NotificationDrawer, { getNotificationCategoryMeta } from "../src/components/platform/NotificationDrawer";
import type { PrototypeUser } from "../src/lib/prototype-auth/types";

function makeUser(overrides: Partial<PrototypeUser> = {}): PrototypeUser {
  return {
    id: "user-1",
    email: "user@driverxtra.test",
    fullName: "Test User",
    role: "WORKSHOP_MANAGER",
    roleLabel: "Workshop",
    organizationId: "org-1",
    organizationName: "Apex Workshop",
    jurisdiction: "GB-ENG",
    tenantType: "WORKSHOP",
    permissions: [],
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "OWNER",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
    ...overrides,
  };
}

test("resolves technician WorkOrder and task notifications to technician_dashboard with exact IDs", () => {
  const techUser = makeUser({
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "TECHNICIAN",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
  });

  const woRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.assigned",
      link: "/platform?tab=technician_dashboard&work_order_id=11111111-1111-1111-1111-111111111111",
      resource_type: "WorkOrder",
      resource_id: "11111111-1111-1111-1111-111111111111",
    },
    "WORKSHOP",
    techUser,
  );
  assert.equal(woRes.kind, "navigate");
  if (woRes.kind === "navigate") {
    assert.equal(woRes.tab, "technician_dashboard");
    assert.equal(woRes.itemData?.type, "technician_work_order");
    assert.equal(woRes.itemData?.workOrderId, "11111111-1111-1111-1111-111111111111");
  }

  const taskRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.task_assigned",
      link: "/platform?tab=technician_dashboard&work_order_id=wo-1234&task_id=task-5678",
      resource_type: "WorkOrderTask",
      resource_id: "task-5678",
    },
    "WORKSHOP",
    techUser,
  );
  assert.equal(taskRes.kind, "navigate");
  if (taskRes.kind === "navigate") {
    assert.equal(taskRes.tab, "technician_dashboard");
    assert.equal(taskRes.itemData?.workOrderId, "wo-1234");
    assert.equal(taskRes.itemData?.taskId, "task-5678");
  }
});

test("resolves buyer workshop booking, quotation, and chat notifications to workshops_browse / my_bookings", () => {
  const buyerUser = makeUser({
    role: "CONSUMER",
    tenantType: "INDIVIDUAL",
    activeRole: "BUYER",
    rawRoles: ["BUYER"],
    organisations: [],
  });

  const res = resolveNotificationNavigation(
    {
      event_type: "workshop.quotation.issued",
      link: "/platform?tab=workshops_browse&subtab=my_bookings&booking_id=bk-1111",
      resource_type: "WorkshopQuotation",
      resource_id: "qt-2222",
    },
    "BUYER",
    buyerUser,
  );
  assert.equal(res.kind, "navigate");
  if (res.kind === "navigate") {
    assert.equal(res.tab, "workshops_browse");
    assert.equal(res.itemData?.subtab, "my_bookings");
    assert.equal(res.itemData?.bookingId, "bk-1111");
    assert.equal(res.itemData?.quotationId, "qt-2222");
  }

  const chatRes = resolveNotificationNavigation(
    {
      event_type: "workshop.message.received",
      link: "/platform?tab=workshops_browse&subtab=my_bookings&booking_id=bk-1111&open_chat=1",
      resource_type: "WorkshopConversation",
      resource_id: "conv-3333",
    },
    "BUYER",
    buyerUser,
  );
  assert.equal(chatRes.kind, "navigate");
  if (chatRes.kind === "navigate") {
    assert.equal(chatRes.tab, "workshops_browse");
    assert.equal(chatRes.itemData?.bookingId, "bk-1111");
    assert.equal(chatRes.itemData?.openChat, true);
  }
});

test("resolves workshop owner/manager booking, WorkOrder, and chat notifications to workshop_landing", () => {
  const ownerUser = makeUser({ activeRole: "WORKSHOP", rawRoles: ["WORKSHOP"] });

  const chatRes = resolveNotificationNavigation(
    {
      event_type: "workshop.message.received",
      link: "/platform?tab=workshop_landing&subtab=bookings&booking_id=bk-9999&open_chat=1",
      resource_type: "WorkshopConversation",
      resource_id: "conv-9999",
    },
    "WORKSHOP",
    ownerUser,
  );
  assert.equal(chatRes.kind, "navigate");
  if (chatRes.kind === "navigate") {
    assert.equal(chatRes.tab, "workshop_landing");
    assert.equal(chatRes.itemData?.subtab, "bookings");
    assert.equal(chatRes.itemData?.bookingId, "bk-9999");
    assert.equal(chatRes.itemData?.openChat, true);
  }

  const woRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.quality_check",
      link: "/platform?tab=workshop_landing&subtab=work_orders&work_order_id=wo-7777",
      resource_type: "WorkOrder",
      resource_id: "wo-7777",
    },
    "WORKSHOP",
    ownerUser,
  );
  assert.equal(woRes.kind, "navigate");
  if (woRes.kind === "navigate") {
    assert.equal(woRes.tab, "workshop_landing");
    assert.equal(woRes.itemData?.subtab, "work_orders");
    assert.equal(woRes.itemData?.workOrderId, "wo-7777");
  }
});

test("handles invalid/missing resource IDs safely and blocks unauthorized destinations without silent fallback", () => {
  assert.equal(sanitizeNotificationIdentifier("undefined"), undefined);
  assert.equal(sanitizeNotificationIdentifier("null"), undefined);
  assert.equal(sanitizeNotificationIdentifier("../bad"), undefined);
  assert.equal(sanitizeNotificationIdentifier("wo-1234"), "wo-1234");

  const techOnlyUser = makeUser({
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "TECHNICIAN",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
  });

  // Technician-only user cannot access workshop_landing -> blocked explicitly
  const blockedMgrTab = resolveNotificationNavigation(
    {
      event_type: "workshop.booking.created",
      link: "/platform?tab=workshop_landing&subtab=bookings&booking_id=bk-1111",
      resource_type: "WorkshopBooking",
      resource_id: "bk-1111",
    },
    "WORKSHOP",
    techOnlyUser,
  );
  assert.equal(blockedMgrTab.kind, "blocked");

  // Multi-role BUYER+WORKSHOP user active in BUYER gets safe switch_role prompt (no silent fallback)
  const dualUser = makeUser({
    activeRole: "BUYER",
    rawRoles: ["BUYER", "WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "TECHNICIAN",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
  });
  const switchPrompt = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.assigned",
      link: "/platform?tab=technician_dashboard&work_order_id=wo-4444",
      resource_type: "WorkOrder",
      resource_id: "wo-4444",
    },
    "BUYER",
    dualUser,
  );
  assert.equal(switchPrompt.kind, "switch_role");
  if (switchPrompt.kind === "switch_role") {
    assert.equal(switchPrompt.targetRole, "WORKSHOP");
    assert.equal(switchPrompt.tab, "technician_dashboard");
    assert.equal(switchPrompt.itemData?.workOrderId, "wo-4444");
  }

  // Missing link / external link / missing tab are safely blocked
  const emptyLink = resolveNotificationNavigation(
    { event_type: "advertising.campaign.approved", link: "", resource_type: "AdvertisingCampaign", resource_id: "ad-1" },
    "SELLER",
    makeUser({ activeRole: "SELLER", rawRoles: ["SELLER"] }),
  );
  assert.equal(emptyLink.kind, "blocked");

  const noTab = resolveNotificationNavigation(
    { event_type: "workshop.booking.cancelled", link: "/platform", resource_type: "WorkshopBooking", resource_id: "bk-1" },
    "BUYER",
    makeUser({ activeRole: "BUYER", rawRoles: ["BUYER"] }),
  );
  assert.equal(noTab.kind, "blocked");

  // Closed NotificationDrawer renders cleanly in SSR without runtime errors
  const html = renderToString(
    React.createElement(NotificationDrawer, {
      open: false,
      onClose: () => {},
      onUnreadCountChange: () => {},
      onNavigateTab: () => {},
    }),
  );
  assert.equal(html, "");
});

test("resolves pre-WorkOrder technician chat notification with bookingId and openChat", () => {
  const techOnlyUser = makeUser({
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "TECHNICIAN",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
  });

  const navRes = resolveNotificationNavigation(
    {
      event_type: "workshop.message.received",
      link: "/platform?tab=technician_dashboard&booking_id=bk-pre-wo-9000&open_chat=1",
      resource_type: "WorkshopConversation",
      resource_id: "conv-9000",
    },
    "WORKSHOP",
    techOnlyUser,
  );
  assert.equal(navRes.kind, "navigate");
  if (navRes.kind === "navigate") {
    assert.equal(navRes.tab, "technician_dashboard");
    assert.equal(navRes.itemData?.type, "technician_work_order");
    assert.equal(navRes.itemData?.bookingId, "bk-pre-wo-9000");
    assert.equal(navRes.itemData?.workOrderId, undefined);
    assert.equal(navRes.itemData?.openChat, true);
  }
});

test("resolveBuyerBookingDeepLink prevents loading error flash, separates API failures, and updates on mount changes", () => {
  const sampleBooking = {
    id: "bk-uuid-1001",
    booking_number: "BK-1001",
    work_order_id: "wo-uuid-1001",
  } as WorkshopBooking;
  const secondBooking = {
    id: "bk-uuid-2002",
    booking_number: "BK-2002",
    work_order_id: null,
  } as WorkshopBooking;

  // 1. While loading before initial data arrives -> no false error notice
  const whileLoading = resolveBuyerBookingDeepLink([], {
    initialTab: "my_bookings",
    initialBookingId: "bk-uuid-1001",
    loadingBookings: true,
    hasLoadedBookings: false,
    bookingsError: null,
  });
  assert.equal(whileLoading.status, "loading");
  assert.equal(whileLoading.deepLinkNotice, null);
  assert.equal(whileLoading.shouldSwitchToMyBookings, true);

  // 2. Booking exists once loaded -> matches without any error flash and opens chat when requested
  const loadedMatch = resolveBuyerBookingDeepLink([sampleBooking], {
    initialTab: "my_bookings",
    initialBookingId: "bk-uuid-1001",
    initialOpenChat: true,
    loadingBookings: false,
    hasLoadedBookings: true,
    bookingsError: null,
  });
  assert.equal(loadedMatch.status, "matched");
  assert.equal(loadedMatch.focusedBookingId, "bk-uuid-1001");
  assert.equal(loadedMatch.openChatBooking?.id, "bk-uuid-1001");
  assert.equal(loadedMatch.deepLinkNotice, null);

  // 3. Booking genuinely does not exist after load -> sets missing booking notice
  const genuineMissing = resolveBuyerBookingDeepLink([sampleBooking], {
    initialTab: "my_bookings",
    initialBookingId: "bk-missing-9999",
    loadingBookings: false,
    hasLoadedBookings: true,
    bookingsError: null,
  });
  assert.equal(genuineMissing.status, "not_found");
  assert.equal(
    genuineMissing.deepLinkNotice,
    "The referenced workshop booking could not be located in your bookings.",
  );

  // 4. API failure -> reports error status separately and does not display missing-booking notice
  const apiFailure = resolveBuyerBookingDeepLink([], {
    initialTab: "my_bookings",
    initialBookingId: "bk-uuid-1001",
    loadingBookings: false,
    hasLoadedBookings: true,
    bookingsError: "Network timeout",
  });
  assert.equal(apiFailure.status, "error");
  assert.equal(apiFailure.deepLinkNotice, null);

  // 5. Receiving a new booking ID while already mounted selects the new booking
  const updatedPropMatch = resolveBuyerBookingDeepLink([sampleBooking, secondBooking], {
    initialTab: "my_bookings",
    initialBookingId: "bk-uuid-2002",
    initialOpenChat: false,
    loadingBookings: false,
    hasLoadedBookings: true,
    bookingsError: null,
  });
  assert.equal(updatedPropMatch.status, "matched");
  assert.equal(updatedPropMatch.focusedBookingId, "bk-uuid-2002");
  assert.equal(updatedPropMatch.openChatBooking, null);

  // 6. Quotation ID fallback matches booking even without explicit booking_id
  const quoteMatch = resolveBuyerBookingDeepLink(
    [
      {
        id: "bk-quote-1",
        booking_number: "BK-Q1",
        active_quotation: { id: "quote-9999" },
      } as WorkshopBooking,
    ],
    {
      initialQuotationId: "quote-9999",
      loadingBookings: false,
      hasLoadedBookings: true,
      bookingsError: null,
    },
  );
  assert.equal(quoteMatch.status, "matched");
  assert.equal(quoteMatch.focusedBookingId, "bk-quote-1");
});

test("resolves Priority 1 seller/admin advertising, bulk upload, onboarding, support, and escalation links", () => {
  const sellerUser = makeUser({
    role: "INVENTORY_MANAGER",
    tenantType: "DEALER_GROUP",
    activeRole: "SELLER",
    rawRoles: ["SELLER"],
    organisations: [],
  });
  const adminUser = makeUser({
    role: "MARKETPLACE_ADMIN",
    tenantType: "INTERNAL_OPS",
    activeRole: "ADMIN",
    rawRoles: ["ADMIN"],
    is_staff: true,
    is_superuser: true,
    organisations: [],
  });
  const buyerUser = makeUser({
    role: "CONSUMER",
    tenantType: "INDIVIDUAL",
    activeRole: "BUYER",
    rawRoles: ["BUYER"],
    organisations: [],
  });

  // Seller advertising campaign link
  const sellerAd = resolveNotificationNavigation(
    {
      event_type: "advertising.campaign.approved",
      link: "/platform?tab=seller_advertising&campaign_id=camp-1001",
      resource_type: "AdvertisingCampaign",
      resource_id: "camp-1001",
    },
    "SELLER",
    sellerUser,
  );
  assert.equal(sellerAd.kind, "navigate");
  if (sellerAd.kind === "navigate") {
    assert.equal(sellerAd.tab, "seller_advertising");
    assert.equal(sellerAd.itemData?.type, "advertising_campaign");
    assert.equal(sellerAd.itemData?.campaignId, "camp-1001");
  }

  // Admin advertising review link + role-switch safety when active role is BUYER
  const adminAdSwitch = resolveNotificationNavigation(
    {
      event_type: "advertising.campaign.submitted",
      link: "/platform?tab=admin_advertising&campaign_id=camp-2002",
      resource_type: "AdvertisingCampaign",
      resource_id: "camp-2002",
    },
    "BUYER",
    makeUser({
      activeRole: "BUYER",
      rawRoles: ["BUYER", "ADMIN"],
      is_staff: true,
      is_superuser: true,
      organisations: [],
    }),
  );
  assert.equal(adminAdSwitch.kind, "switch_role");
  if (adminAdSwitch.kind === "switch_role") {
    assert.equal(adminAdSwitch.targetRole, "ADMIN");
    assert.equal(adminAdSwitch.tab, "admin_advertising");
    assert.equal(adminAdSwitch.itemData?.campaignId, "camp-2002");
  }

  // Bulk upload job link
  const bulkRes = resolveNotificationNavigation(
    {
      event_type: "marketplace.bulk_upload.partial",
      link: "/platform?tab=seller_inventory&subtab=bulk_upload&job_id=job-3003",
      resource_type: "BulkUploadJob",
      resource_id: "job-3003",
    },
    "SELLER",
    sellerUser,
  );
  assert.equal(bulkRes.kind, "navigate");
  if (bulkRes.kind === "navigate") {
    assert.equal(bulkRes.tab, "seller_inventory");
    assert.equal(bulkRes.itemData?.type, "bulk_upload_job");
    assert.equal(bulkRes.itemData?.subtab, "bulk_upload");
    assert.equal(bulkRes.itemData?.jobId, "job-3003");
  }

  // 120h Admin Order Escalation link
  const escOrderRes = resolveNotificationNavigation(
    {
      event_type: "marketplace.vehicle_order.verification_escalated_120h",
      link: "/platform?tab=admin_orders_monitoring&order_id=ord-4004",
      resource_type: "VehicleOrder",
      resource_id: "ord-4004",
    },
    "ADMIN",
    adminUser,
  );
  assert.equal(escOrderRes.kind, "navigate");
  if (escOrderRes.kind === "navigate") {
    assert.equal(escOrderRes.tab, "admin_orders_monitoring");
    assert.equal(escOrderRes.itemData?.type, "admin_order");
    assert.equal(escOrderRes.itemData?.orderId, "ord-4004");
  }

  // Workshop refund failure Admin Oversight link
  const refundFailRes = resolveNotificationNavigation(
    {
      event_type: "workshop.refund.failed",
      link: "/platform?tab=admin_workshop_oversight&booking_id=bk-5005",
      resource_type: "WorkshopBooking",
      resource_id: "bk-5005",
    },
    "ADMIN",
    adminUser,
  );
  assert.equal(refundFailRes.kind, "navigate");
  if (refundFailRes.kind === "navigate") {
    assert.equal(refundFailRes.tab, "admin_workshop_oversight");
    assert.equal(refundFailRes.itemData?.type, "admin_workshop_booking");
    assert.equal(refundFailRes.itemData?.bookingId, "bk-5005");
  }

  // Support ticket links for both agent and customer
  const staffSupportRes = resolveNotificationNavigation(
    {
      event_type: "support.ticket.created",
      link: "/platform?tab=support_overview&ticket_id=tkt-6006",
      resource_type: "SupportTicket",
      resource_id: "tkt-6006",
    },
    "ADMIN",
    adminUser,
  );
  assert.equal(staffSupportRes.kind, "navigate");
  if (staffSupportRes.kind === "navigate") {
    assert.equal(staffSupportRes.tab, "support_overview");
    assert.equal(staffSupportRes.itemData?.ticketId, "tkt-6006");
  }

  const buyerSupportRes = resolveNotificationNavigation(
    {
      event_type: "support.ticket.replied",
      link: "/platform?tab=my_tickets&ticket_id=tkt-6006",
      resource_type: "SupportTicket",
      resource_id: "tkt-6006",
    },
    "BUYER",
    buyerUser,
  );
  assert.equal(buyerSupportRes.kind, "navigate");
  if (buyerSupportRes.kind === "navigate") {
    assert.equal(buyerSupportRes.tab, "my_tickets");
    assert.equal(buyerSupportRes.itemData?.ticketId, "tkt-6006");
  }

  // Onboarding review & workshop approval links
  const onboardingAdminRes = resolveNotificationNavigation(
    {
      event_type: "seller.application.submitted",
      link: "/platform?tab=seller_reviews&application_id=app-7007",
      resource_type: "SellerApplication",
      resource_id: "app-7007",
    },
    "ADMIN",
    adminUser,
  );
  assert.equal(onboardingAdminRes.kind, "navigate");
  if (onboardingAdminRes.kind === "navigate") {
    assert.equal(onboardingAdminRes.tab, "seller_reviews");
    assert.equal(onboardingAdminRes.itemData?.applicationId, "app-7007");
  }
});

test("marks empty or invalid notification links as non-navigable informational updates and assigns P1 category badges", () => {
  assert.equal(
    hasNavigableNotificationLink({ event_type: "info", link: "", resource_type: "", resource_id: "" }),
    false,
  );
  assert.equal(
    hasNavigableNotificationLink({
      event_type: "info",
      link: "https://evil.example.com/platform?tab=seller_advertising",
      resource_type: "",
      resource_id: "",
    }),
    false,
  );
  assert.equal(
    hasNavigableNotificationLink({
      event_type: "advertising.campaign.approved",
      link: "/platform?tab=seller_advertising&campaign_id=camp-1",
      resource_type: "AdvertisingCampaign",
      resource_id: "camp-1",
    }),
    true,
  );

  assert.equal(getNotificationCategoryMeta("advertising.campaign.approved").label, "ADS");
  assert.equal(getNotificationCategoryMeta("marketplace.bulk_upload.partial").label, "BULK UPLOAD");
  assert.equal(getNotificationCategoryMeta("seller.application.approved").label, "ONBOARDING");
  assert.equal(getNotificationCategoryMeta("marketplace.vehicle_order.verification_escalated_120h").label, "ESCALATION");
  assert.equal(getNotificationCategoryMeta("workshop.refund.failed").label, "ESCALATION");
  assert.equal(getNotificationCategoryMeta("support.ticket.replied").label, "SUPPORT");
});

test("prompts Seller+Technician to switch to WORKSHOP for WorkOrder notifications (modern and legacy) without breaking Seller or Owner/Admin navigation", () => {
  const sellerAndTechUser = makeUser({
    role: "INVENTORY_MANAGER",
    tenantType: "DEALER_GROUP",
    activeRole: "SELLER",
    rawRoles: ["BUYER", "SELLER", "WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-dealer-1",
        organisation_name: "Prime Auto Parts Ltd",
        organisation_slug: "prime-auto-parts",
        organisation_type: "DEALER_GROUP",
        role: "OWNER",
        joined_at: "2026-12-01T00:00:00Z",
      },
      {
        organisation_id: "org-ws-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "TECHNICIAN",
        joined_at: "2026-12-02T00:00:00Z",
      },
    ],
  });

  // 1. Existing Seller navigation stays under SELLER active role
  const sellerOrderRes = resolveNotificationNavigation(
    {
      event_type: "marketplace.order.placed",
      link: "/platform?tab=seller_orders&order_id=ord-1234",
      resource_type: "Order",
      resource_id: "ord-1234",
    },
    "SELLER",
    sellerAndTechUser,
  );
  assert.equal(sellerOrderRes.kind, "navigate");
  if (sellerOrderRes.kind === "navigate") {
    assert.equal(sellerOrderRes.tab, "seller_orders");
  }

  // 2. Modern technician_dashboard notification prompts WORKSHOP role switch while active in SELLER
  const modernWoRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.assigned",
      link: "/platform?tab=technician_dashboard&work_order_id=wo-9001",
      resource_type: "WorkOrder",
      resource_id: "wo-9001",
    },
    "SELLER",
    sellerAndTechUser,
  );
  assert.equal(modernWoRes.kind, "switch_role");
  if (modernWoRes.kind === "switch_role") {
    assert.equal(modernWoRes.targetRole, "WORKSHOP");
    assert.equal(modernWoRes.tab, "technician_dashboard");
    assert.equal(modernWoRes.itemData?.workOrderId, "wo-9001");
  }

  // 3. Legacy workshop_landing Work Order Assigned notification routes to technician_dashboard (never Workshop Partner Hub error)
  const legacyWoRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.assigned",
      link: "/platform?tab=workshop_landing",
      resource_type: "WorkOrder",
      resource_id: "wo-legacy-77",
    },
    "SELLER",
    sellerAndTechUser,
  );
  assert.equal(legacyWoRes.kind, "switch_role");
  if (legacyWoRes.kind === "switch_role") {
    assert.equal(legacyWoRes.targetRole, "WORKSHOP");
    assert.equal(legacyWoRes.tab, "technician_dashboard");
    assert.equal(legacyWoRes.itemData?.type, "technician_work_order");
    assert.equal(legacyWoRes.itemData?.workOrderId, "wo-legacy-77");
  }

  // 4. Legacy task notification preserves both workOrderId and taskId
  const legacyTaskRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.task_assigned",
      link: "/platform?tab=workshop_landing&work_order_id=wo-legacy-77&task_id=task-legacy-88",
      resource_type: "WorkOrderTask",
      resource_id: "task-legacy-88",
    },
    "SELLER",
    sellerAndTechUser,
  );
  assert.equal(legacyTaskRes.kind, "switch_role");
  if (legacyTaskRes.kind === "switch_role") {
    assert.equal(legacyTaskRes.targetRole, "WORKSHOP");
    assert.equal(legacyTaskRes.tab, "technician_dashboard");
    assert.equal(legacyTaskRes.itemData?.workOrderId, "wo-legacy-77");
    assert.equal(legacyTaskRes.itemData?.taskId, "task-legacy-88");
  }

  // 5. After switching to WORKSHOP role, the same notification navigates directly to technician_dashboard
  const afterSwitchRes = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.assigned",
      link: "/platform?tab=workshop_landing",
      resource_type: "WorkOrder",
      resource_id: "wo-legacy-77",
    },
    "WORKSHOP",
    { ...sellerAndTechUser, activeRole: "WORKSHOP" },
  );
  assert.equal(afterSwitchRes.kind, "navigate");
  if (afterSwitchRes.kind === "navigate") {
    assert.equal(afterSwitchRes.tab, "technician_dashboard");
    assert.equal(afterSwitchRes.itemData?.workOrderId, "wo-legacy-77");
  }

  // 6. Seller-only user without WORKSHOP role remains blocked from technician_dashboard
  const sellerOnlyUser = makeUser({
    role: "INVENTORY_MANAGER",
    tenantType: "DEALER_GROUP",
    activeRole: "SELLER",
    rawRoles: ["SELLER"],
    organisations: [],
  });
  const blockedSeller = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.assigned",
      link: "/platform?tab=technician_dashboard&work_order_id=wo-9001",
      resource_type: "WorkOrder",
      resource_id: "wo-9001",
    },
    "SELLER",
    sellerOnlyUser,
  );
  assert.equal(blockedSeller.kind, "blocked");

  // 7. Workshop Owner / Admin notifications on workshop_landing remain directed to workshop_landing
  const ownerUser = makeUser({
    activeRole: "WORKSHOP",
    rawRoles: ["WORKSHOP"],
    organisations: [
      {
        organisation_id: "org-ws-1",
        organisation_name: "Apex Workshop",
        organisation_slug: "apex-workshop",
        organisation_type: "WORKSHOP",
        role: "OWNER",
        joined_at: "2026-12-01T00:00:00Z",
      },
    ],
  });
  const ownerWoCreated = resolveNotificationNavigation(
    {
      event_type: "workshop.workorder.created",
      link: "/platform?tab=workshop_landing&subtab=work_orders&work_order_id=wo-9001",
      resource_type: "WorkOrder",
      resource_id: "wo-9001",
    },
    "WORKSHOP",
    ownerUser,
  );
  assert.equal(ownerWoCreated.kind, "navigate");
  if (ownerWoCreated.kind === "navigate") {
    assert.equal(ownerWoCreated.tab, "workshop_landing");
    assert.equal(ownerWoCreated.itemData?.subtab, "work_orders");
    assert.equal(ownerWoCreated.itemData?.workOrderId, "wo-9001");
  }

  // 8. Refund / Return notifications with order_id resolve type "order" so BuyerOrdersView opens the order
  const buyerUser = makeUser({ activeRole: "BUYER", rawRoles: ["BUYER"], organisations: [] });
  const refundNav = resolveNotificationNavigation(
    {
      event_type: "marketplace.refund.approved",
      link: "/platform?tab=my_orders&order_id=ord-9999",
      resource_type: "Refund",
      resource_id: "ref-1111",
    },
    "BUYER",
    buyerUser,
  );
  assert.equal(refundNav.kind, "navigate");
  if (refundNav.kind === "navigate") {
    assert.equal(refundNav.tab, "my_orders");
    assert.equal(refundNav.itemData?.type, "order");
    assert.equal(refundNav.itemData?.id, "ord-9999");
  }
});

import type { PlatformNotification, WorkshopBooking } from "@/lib/api/client";
import type { PrototypeUser } from "@/lib/prototype-auth/types";
import {
  getTabLabel,
  isTabAllowedForRole,
  isWorkshopTechnicianOnly,
  normalizeTabAlias,
} from "@/lib/navigation";

const LEGACY_TECHNICIAN_EVENT_TYPES = new Set([
  "workshop.workorder.assigned",
  "workshop.workorder.reassigned",
  "workshop.workorder.task_assigned",
  "workshop.workorder.task_reassigned",
  "workshop.workorder.rework_required",
  "workshop.booking.technician_assigned",
  "workshop.booking.technician_reassigned",
]);

const SHARED_TECHNICIAN_MANAGER_EVENTS = new Set([
  "workshop.workorder.cancelled",
  "workshop.message.received",
]);

function normalizeLegacyNotificationTab(
  rawTab: string,
  eventType?: string | null,
  user?: PrototypeUser | null,
): string {
  const normalized = normalizeTabAlias(rawTab);
  const cleanEvent = String(eventType || "").trim();
  if (normalized === "workshop_landing") {
    if (LEGACY_TECHNICIAN_EVENT_TYPES.has(cleanEvent)) {
      return "technician_dashboard";
    }
    if (SHARED_TECHNICIAN_MANAGER_EVENTS.has(cleanEvent) && isWorkshopTechnicianOnly(user)) {
      return "technician_dashboard";
    }
  }
  return normalized;
}

export interface PlatformItemData {
  type: string;
  id: string;
  raw?: unknown;
  subtab?: string;
  bookingId?: string;
  workOrderId?: string;
  taskId?: string;
  quotationId?: string;
  changeOrderId?: string;
  campaignId?: string;
  jobId?: string;
  orderId?: string;
  applicationId?: string;
  ticketId?: string;
  openChat?: boolean;
}

export type NotificationNavigationResolution =
  | {
      kind: "navigate";
      tab: string;
      itemData?: PlatformItemData;
    }
  | {
      kind: "switch_role";
      tab: string;
      targetRole: string;
      tabLabel: string;
      itemData?: PlatformItemData;
      reason: string;
    }
  | {
      kind: "blocked";
      tab?: string;
      reason: string;
      isInvalidLink?: boolean;
    };

const SAFE_IDENTIFIER_RE = /^[A-Za-z0-9_-]{4,128}$/;

export function sanitizeNotificationIdentifier(value: string | null | undefined): string | undefined {
  if (!value) return undefined;
  const trimmed = String(value).trim();
  if (!trimmed) return undefined;
  const lower = trimmed.toLowerCase();
  if (lower === "undefined" || lower === "null" || lower === "none") {
    return undefined;
  }
  if (!SAFE_IDENTIFIER_RE.test(trimmed)) {
    return undefined;
  }
  return trimmed;
}

export function extractDeepLinkItemData(
  tab: string,
  searchParams: URLSearchParams,
  resourceType?: string | null,
  resourceId?: string | null,
  eventType?: string | null,
): PlatformItemData | undefined {
  const resType = String(resourceType || "").trim();
  const cleanResId = sanitizeNotificationIdentifier(resourceId);

  const subtab = sanitizeNotificationIdentifier(searchParams.get("subtab"));
  const bookingId =
    sanitizeNotificationIdentifier(searchParams.get("booking_id")) ||
    (resType === "WorkshopBooking" ? cleanResId : undefined);
  const workOrderId =
    sanitizeNotificationIdentifier(searchParams.get("work_order_id")) ||
    (resType === "WorkOrder" ? cleanResId : undefined);
  const taskId =
    sanitizeNotificationIdentifier(searchParams.get("task_id")) ||
    (resType === "WorkOrderTask" ? cleanResId : undefined);
  const quotationId =
    sanitizeNotificationIdentifier(searchParams.get("quotation_id")) ||
    (resType === "WorkshopQuotation" ? cleanResId : undefined);
  const changeOrderId =
    sanitizeNotificationIdentifier(searchParams.get("change_order_id")) ||
    (resType === "ChangeOrder" ? cleanResId : undefined);
  const campaignId =
    sanitizeNotificationIdentifier(searchParams.get("campaign_id")) ||
    (resType === "AdvertisingCampaign" ? cleanResId : undefined);
  const jobId =
    sanitizeNotificationIdentifier(searchParams.get("job_id")) ||
    (resType === "BulkUploadJob" ? cleanResId : undefined);
  const orderId =
    sanitizeNotificationIdentifier(searchParams.get("order_id")) ||
    (resType === "VehicleOrder" || resType === "Order" ? cleanResId : undefined);
  const applicationId =
    sanitizeNotificationIdentifier(searchParams.get("application_id")) ||
    (resType === "SellerApplication" ? cleanResId : undefined);
  const ticketId =
    sanitizeNotificationIdentifier(searchParams.get("ticket_id")) ||
    (resType === "SupportTicket" || resType === "Ticket" ? cleanResId : undefined);
  const openChat =
    searchParams.get("open_chat") === "1" ||
    searchParams.get("open_chat") === "true" ||
    eventType === "workshop.message.received";

  if (tab === "technician_dashboard") {
    const targetId = workOrderId || bookingId || taskId || cleanResId;
    if (!targetId && !subtab && !openChat) return undefined;
    return {
      type: "technician_work_order",
      id: targetId || "",
      subtab,
      workOrderId,
      taskId,
      bookingId,
      openChat,
    };
  }

  if (tab === "workshop_landing") {
    const targetId = workOrderId || bookingId || quotationId || changeOrderId || cleanResId;
    if (!targetId && !subtab && !openChat) return undefined;
    return {
      type: "workshop_record",
      id: targetId || "",
      subtab: subtab || (workOrderId || changeOrderId ? "work_orders" : bookingId ? "bookings" : undefined),
      bookingId,
      workOrderId,
      quotationId,
      changeOrderId,
      openChat,
    };
  }

  if (tab === "workshops_browse") {
    const targetId = bookingId || workOrderId || quotationId || changeOrderId || cleanResId;
    if (!targetId && !subtab && !openChat) return undefined;
    return {
      type: "buyer_workshop_record",
      id: targetId || "",
      subtab: subtab || (targetId ? "my_bookings" : undefined),
      bookingId,
      workOrderId,
      quotationId,
      changeOrderId,
      openChat,
    };
  }

  if (tab === "my_orders" || tab === "seller_orders" || tab === "seller_disputes") {
    if (resType === "Dispute" || tab === "seller_disputes") {
      return {
        type: "tab",
        id: cleanResId || "disputes",
        subtab: "disputes",
      };
    }
    const targetOrderId = orderId || (resType === "Order" ? cleanResId : undefined);
    if (targetOrderId) {
      return { type: "order", id: targetOrderId, subtab };
    }
    if (cleanResId) {
      return { type: resType || "order", id: cleanResId, subtab };
    }
    return undefined;
  }

  if (tab === "seller_advertising" || tab === "admin_advertising") {
    const targetId = campaignId || cleanResId;
    if (!targetId && !subtab) return undefined;
    return {
      type: "advertising_campaign",
      id: targetId || "",
      subtab,
      campaignId: targetId,
    };
  }

  if (tab === "seller_inventory") {
    const targetJobId = jobId || (resType === "BulkUploadJob" ? cleanResId : undefined);
    const resolvedSubtab = subtab || (targetJobId ? "bulk_upload" : undefined);
    if (!targetJobId && !cleanResId && !resolvedSubtab) return undefined;
    return {
      type: resolvedSubtab === "bulk_upload" || targetJobId ? "bulk_upload_job" : "seller_inventory_record",
      id: targetJobId || cleanResId || "",
      subtab: resolvedSubtab,
      jobId: targetJobId,
    };
  }

  if (tab === "admin_orders_monitoring") {
    const targetId = orderId || cleanResId;
    if (!targetId && !subtab) return undefined;
    return {
      type: "admin_order",
      id: targetId || "",
      subtab,
      orderId: targetId,
    };
  }

  if (tab === "admin_workshop_oversight") {
    const targetId = bookingId || cleanResId;
    if (!targetId && !subtab) return undefined;
    return {
      type: "admin_workshop_booking",
      id: targetId || "",
      subtab,
      bookingId: targetId,
    };
  }

  if (tab === "seller_reviews" || tab === "seller_onboarding") {
    const targetId = applicationId || cleanResId;
    if (!targetId && !subtab) return undefined;
    return {
      type: "seller_application",
      id: targetId || "",
      subtab,
      applicationId: targetId,
    };
  }

  if (tab === "support_overview" || tab === "my_tickets") {
    const targetId = ticketId || cleanResId;
    if (!targetId && !subtab) return undefined;
    return {
      type: "support_ticket",
      id: targetId || "",
      subtab,
      ticketId: targetId,
    };
  }

  if (tab === "admin_marketplace_review" && cleanResId) {
    if (resType === "VehicleListing") return { type: "admin_vehicle", id: cleanResId };
    if (resType === "SparePartListing") return { type: "admin_part", id: cleanResId };
  }

  if (tab === "garage" && cleanResId) {
    return { type: "garage_vehicle", id: cleanResId };
  }

  if ((tab === "catalogue" || tab === "parts_fitment") && cleanResId) {
    return { type: "catalogue_part", id: cleanResId };
  }

  if (cleanResId) {
    return { type: resType || "record", id: cleanResId, subtab };
  }
  return undefined;
}

export function getHeldRolesForUser(user?: PrototypeUser | null): string[] {
  if (!user) return [];
  const held: string[] = [];
  if (Array.isArray(user.rawRoles)) {
    for (const r of user.rawRoles) {
      const upper = String(r || "").trim().toUpperCase();
      if (upper && !held.includes(upper)) held.push(upper);
    }
  }
  if (user.activeRole) {
    const upper = String(user.activeRole).trim().toUpperCase();
    if (upper && !held.includes(upper)) held.push(upper);
  }
  if (user.is_superuser && !held.includes("ADMIN")) {
    held.push("ADMIN");
  } else if (user.is_staff && !held.includes("STAFF") && !held.includes("ADMIN")) {
    held.push("STAFF");
  }
  return held;
}

export function findEligibleHeldRoleForTab(
  tabId: string,
  user?: PrototypeUser | null,
): string | null {
  const heldRoles = getHeldRolesForUser(user);
  for (const role of heldRoles) {
    if (isTabAllowedForRole(tabId, role, user)) {
      return role;
    }
  }
  return null;
}

export function resolveNotificationNavigation(
  notification: Pick<PlatformNotification, "link" | "resource_type" | "resource_id" | "event_type">,
  activeRole: string,
  user?: PrototypeUser | null,
  currentOrigin = "http://driverxtra.local",
): NotificationNavigationResolution {
  const rawLink = String(notification.link || "").trim();
  if (!rawLink) {
    return {
      kind: "blocked",
      reason: "This notification does not specify a destination page.",
      isInvalidLink: true,
    };
  }

  let parsed: URL;
  try {
    parsed = new URL(rawLink, currentOrigin);
  } catch {
    return {
      kind: "blocked",
      reason: "This notification contains an invalid destination link.",
      isInvalidLink: true,
    };
  }

  if (parsed.origin !== currentOrigin || parsed.pathname !== "/platform") {
    return {
      kind: "blocked",
      reason: "This notification link is not a valid internal platform route.",
      isInvalidLink: true,
    };
  }

  const rawTab = parsed.searchParams.get("tab");
  if (!rawTab) {
    return {
      kind: "blocked",
      reason: "This notification link does not target a dashboard tab.",
      isInvalidLink: true,
    };
  }

  const targetTab = normalizeLegacyNotificationTab(rawTab, notification.event_type, user);
  const itemData = extractDeepLinkItemData(
    targetTab,
    parsed.searchParams,
    notification.resource_type,
    notification.resource_id,
    notification.event_type,
  );

  if (isTabAllowedForRole(targetTab, activeRole, user)) {
    return {
      kind: "navigate",
      tab: targetTab,
      itemData,
    };
  }

  const targetRole = findEligibleHeldRoleForTab(targetTab, user);
  const tabLabel = getTabLabel(targetTab);
  if (targetRole) {
    return {
      kind: "switch_role",
      tab: targetTab,
      targetRole,
      tabLabel,
      itemData,
      reason: `This notification opens "${tabLabel}" under your ${targetRole} role (currently active: ${activeRole}).`,
    };
  }

  return {
    kind: "blocked",
    tab: targetTab,
    reason: `You do not have permission to open "${tabLabel}" with your current account roles.`,
    isInvalidLink: false,
  };
}

export function hasNavigableNotificationLink(
  notification: Pick<PlatformNotification, "link" | "resource_type" | "resource_id" | "event_type">,
  currentOrigin = "http://driverxtra.local",
): boolean {
  const resolution = resolveNotificationNavigation(notification, "BUYER", undefined, currentOrigin);
  return !(resolution.kind === "blocked" && resolution.isInvalidLink);
}

export interface BuyerBookingDeepLinkInput {
  initialTab?: "browse" | "my_bookings";
  initialBookingId?: string;
  initialWorkOrderId?: string;
  initialQuotationId?: string;
  initialChangeOrderId?: string;
  initialOpenChat?: boolean;
  loadingBookings: boolean;
  hasLoadedBookings: boolean;
  bookingsError?: string | null;
}

export interface BuyerBookingDeepLinkResolution {
  shouldSwitchToMyBookings: boolean;
  status: "idle" | "loading" | "error" | "matched" | "not_found";
  focusedBookingId: string | null;
  openChatBooking: WorkshopBooking | null;
  deepLinkNotice: string | null;
}

/**
 * Resolves buyer workshop booking deep links only after bookings have finished loading
 * without error, preventing transient "not found" flashes while loading or masking API errors.
 */
export function resolveBuyerBookingDeepLink(
  bookings: WorkshopBooking[] | null | undefined,
  input: BuyerBookingDeepLinkInput,
): BuyerBookingDeepLinkResolution {
  const list = Array.isArray(bookings) ? bookings : [];
  const bookingId = sanitizeNotificationIdentifier(input.initialBookingId);
  const workOrderId = sanitizeNotificationIdentifier(input.initialWorkOrderId);
  const quotationId = sanitizeNotificationIdentifier(input.initialQuotationId);
  const changeOrderId = sanitizeNotificationIdentifier(input.initialChangeOrderId);
  const shouldSwitchToMyBookings = Boolean(
    input.initialTab === "my_bookings" || bookingId || workOrderId || quotationId || changeOrderId,
  );

  if (!shouldSwitchToMyBookings) {
    return {
      shouldSwitchToMyBookings: false,
      status: "idle",
      focusedBookingId: null,
      openChatBooking: null,
      deepLinkNotice: null,
    };
  }

  if (input.loadingBookings || !input.hasLoadedBookings) {
    return {
      shouldSwitchToMyBookings: true,
      status: "loading",
      focusedBookingId: null,
      openChatBooking: null,
      deepLinkNotice: null,
    };
  }

  if (input.bookingsError) {
    return {
      shouldSwitchToMyBookings: true,
      status: "error",
      focusedBookingId: null,
      openChatBooking: null,
      deepLinkNotice: null,
    };
  }

  if (!bookingId && !workOrderId && !quotationId) {
    return {
      shouldSwitchToMyBookings: true,
      status: "idle",
      focusedBookingId: null,
      openChatBooking: null,
      deepLinkNotice: null,
    };
  }

  const match =
    list.find(
      (b) =>
        (bookingId && b.id === bookingId) ||
        (workOrderId && b.work_order_id === workOrderId) ||
        (quotationId &&
          (b.active_quotation?.id === quotationId ||
            (Array.isArray(b.quotations) && b.quotations.some((q) => q.id === quotationId)))),
    ) || null;

  if (match) {
    return {
      shouldSwitchToMyBookings: true,
      status: "matched",
      focusedBookingId: match.id,
      openChatBooking: input.initialOpenChat ? match : null,
      deepLinkNotice: null,
    };
  }

  return {
    shouldSwitchToMyBookings: true,
    status: "not_found",
    focusedBookingId: null,
    openChatBooking: null,
    deepLinkNotice: "The referenced workshop booking could not be located in your bookings.",
  };
}

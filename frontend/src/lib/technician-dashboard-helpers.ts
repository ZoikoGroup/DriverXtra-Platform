import type {
  TechnicianWorkOrderSummary,
  WorkOrderStatus,
} from "@/lib/api/client";
import type { PrototypeUser } from "@/lib/prototype-auth/types";

export const TECHNICIAN_ASSIGNABLE_STATUSES: WorkOrderStatus[] = [
  "ASSIGNED",
  "IN_PROGRESS",
  "AWAITING_PARTS",
  "QUALITY_CHECK",
  "COMPLETED",
];

/**
 * Returns the logged-in user's active WORKSHOP organisation role if present.
 */
export function getActiveWorkshopOrgRole(user?: PrototypeUser | null): string | null {
  if (!user) return null;
  const orgs = Array.isArray(user.organisations) ? user.organisations : [];
  const workshopOrg = orgs.find(
    (org) => String(org.organisation_type || "").toUpperCase() === "WORKSHOP"
  );
  return workshopOrg?.role ? String(workshopOrg.role).trim().toUpperCase() : null;
}

/**
 * Returns true if the user is operating in an active WORKSHOP context
 * specifically as a non-manager TECHNICIAN (and not platform ADMIN/STAFF).
 */
export function isPureWorkshopTechnician(user?: PrototypeUser | null): boolean {
  if (!user) return false;
  const activeRole = String(user.activeRole || (user.rawRoles && user.rawRoles[0]) || "").toUpperCase();
  const isWorkshopContext =
    activeRole === "WORKSHOP" || (!user.activeRole && Boolean(user.rawRoles?.includes("WORKSHOP")));
  if (!isWorkshopContext) return false;

  const isPlatformAdmin =
    activeRole === "ADMIN" && Boolean(user.is_superuser || user.rawRoles?.includes("ADMIN"));
  const hasWorkshopOversight =
    activeRole === "STAFF" &&
    Boolean(user.is_staff || user.rawRoles?.includes("STAFF")) &&
    Boolean(user.permissions?.includes("workshop.oversight"));
  if (isPlatformAdmin || hasWorkshopOversight) return false;

  const orgRole = getActiveWorkshopOrgRole(user);
  return orgRole === "TECHNICIAN";
}

/**
 * Determines whether the user is eligible to view and use the dedicated Technician Dashboard
 * (active TECHNICIAN, OWNER, ADMIN in WORKSHOP context, or authorized platform oversight).
 */
export function canAccessTechnicianDashboard(user?: PrototypeUser | null): boolean {
  if (!user) return false;
  const activeRole = String(user.activeRole || (user.rawRoles && user.rawRoles[0]) || "").toUpperCase();
  const permissionsList = Array.isArray(user.permissions) ? user.permissions : [];

  const isPlatformAdmin =
    activeRole === "ADMIN" && Boolean(user.is_superuser || user.rawRoles?.includes("ADMIN"));
  const hasWorkshopOversight =
    activeRole === "STAFF" &&
    Boolean(user.is_staff || user.rawRoles?.includes("STAFF")) &&
    permissionsList.includes("workshop.oversight");
  if (isPlatformAdmin || hasWorkshopOversight) return true;

  const isWorkshopContext =
    activeRole === "WORKSHOP" || (!user.activeRole && Boolean(user.rawRoles?.includes("WORKSHOP")));
  if (!isWorkshopContext) return false;

  const orgRole = getActiveWorkshopOrgRole(user);
  return orgRole === "TECHNICIAN" || orgRole === "OWNER" || orgRole === "ADMIN";
}

export function filterTechnicianWorkOrders(
  workOrders: TechnicianWorkOrderSummary[] | null | undefined,
  options: {
    statusFilter?: string;
    search?: string;
  } = {}
): TechnicianWorkOrderSummary[] {
  if (!Array.isArray(workOrders)) return [];
  const statusFilter = String(options.statusFilter || "ALL").trim().toUpperCase();
  const q = String(options.search || "").trim().toLowerCase();

  return workOrders.filter((wo) => {
    if (statusFilter !== "ALL" && String(wo.status || "").toUpperCase() !== statusFilter) {
      return false;
    }
    if (q) {
      const haystack = [
        wo.work_order_number,
        wo.booking_number,
        wo.vehicle_registration_plate,
        wo.vehicle_vin,
        wo.vehicle_make,
        wo.vehicle_model,
        wo.buyer_name,
        wo.service_summary,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(q)) return false;
    }
    return true;
  });
}

/**
 * Computes client-side fallback summary counts matching backend TechnicianDashboardSummary.
 */
export function computeTechnicianSummaryFallback(workOrders: TechnicianWorkOrderSummary[]) {
  return {
    total_assigned_work_orders: workOrders.length,
    assigned_count: workOrders.filter((w) => w.status === "ASSIGNED").length,
    in_progress_count: workOrders.filter((w) => w.status === "IN_PROGRESS").length,
    awaiting_parts_count: workOrders.filter((w) => w.status === "AWAITING_PARTS").length,
    quality_check_count: workOrders.filter((w) => w.status === "QUALITY_CHECK").length,
    completed_count: workOrders.filter((w) => w.status === "COMPLETED").length,
  };
}

/**
 * Restricts work-order state transition buttons shown on Technician UI strictly
 * to non-restricted repair progress transitions:
 *   ASSIGNED -> IN_PROGRESS
 *   IN_PROGRESS -> AWAITING_PARTS | QUALITY_CHECK
 *   AWAITING_PARTS -> IN_PROGRESS
 */
export function getPermittedTechnicianTransitions(
  currentStatus: string,
  backendAvailableTransitions?: string[] | null
): Array<"IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK"> {
  const allowedByRule = new Set<"IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK">();
  if (currentStatus === "ASSIGNED") {
    allowedByRule.add("IN_PROGRESS");
  } else if (currentStatus === "IN_PROGRESS") {
    allowedByRule.add("AWAITING_PARTS");
    allowedByRule.add("QUALITY_CHECK");
  } else if (currentStatus === "AWAITING_PARTS") {
    allowedByRule.add("IN_PROGRESS");
  }

  if (Array.isArray(backendAvailableTransitions)) {
    return backendAvailableTransitions.filter(
      (t): t is "IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK" =>
        allowedByRule.has(t as "IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK")
    );
  }
  return Array.from(allowedByRule);
}

/**
 * Generates an idempotency key for a single spare-part consumption submission.
 * Retained across retries of the exact form submission until the form succeeds or resets.
 */
export function createPartUsageIdempotencyKey(workOrderId: string, discriminator = ""): string {
  const randomPart =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  const cleanDisc = discriminator.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 24);
  return `tech-part-${workOrderId.slice(0, 8)}-${cleanDisc || "manual"}-${randomPart}`;
}

export interface TechnicianDeepLinkTarget {
  initialWorkOrderId?: string;
  initialBookingId?: string;
  initialTaskId?: string;
}

export interface TechnicianDeepLinkResolution {
  matchedWorkOrder: TechnicianWorkOrderSummary | null;
  targetWorkOrderId: string | null;
  notice: string | null;
}

/**
 * Resolves a Technician Dashboard deep link against the authenticated technician's
 * own assigned work orders. Never compares booking UUIDs against booking_number, and
 * never selects another unrelated work order when an explicit deep link fails to match.
 */
export function resolveTechnicianWorkOrderDeepLink(
  workOrders: TechnicianWorkOrderSummary[] | null | undefined,
  target: TechnicianDeepLinkTarget
): TechnicianDeepLinkResolution {
  const list = Array.isArray(workOrders) ? workOrders : [];
  const woId = target.initialWorkOrderId ? String(target.initialWorkOrderId).trim() : "";
  const bookingId = target.initialBookingId ? String(target.initialBookingId).trim() : "";

  if (!woId && !bookingId) {
    const first = list[0] || null;
    return {
      matchedWorkOrder: first,
      targetWorkOrderId: first?.id || null,
      notice: null,
    };
  }

  const matchedByWo = woId ? list.find((w) => w.id === woId) || null : null;
  if (matchedByWo) {
    return {
      matchedWorkOrder: matchedByWo,
      targetWorkOrderId: matchedByWo.id,
      notice: null,
    };
  }

  const matchedByBooking = bookingId
    ? list.find((w) => String(w.booking || "").trim() === bookingId) || null
    : null;
  if (matchedByBooking) {
    return {
      matchedWorkOrder: matchedByBooking,
      targetWorkOrderId: matchedByBooking.id,
      notice: null,
    };
  }

  if (woId) {
    return {
      matchedWorkOrder: null,
      targetWorkOrderId: null,
      notice:
        "The referenced Work Order is not in your assigned work orders (it may have been reassigned or is unavailable).",
    };
  }

  return {
    matchedWorkOrder: null,
    targetWorkOrderId: null,
    notice:
      "No assigned Work Order was found for the referenced booking (it may not have a Work Order yet or is assigned to another technician).",
  };
}

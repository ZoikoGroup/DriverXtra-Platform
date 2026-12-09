import type {
  WorkshopTeamMember,
  WorkshopTechnicianMember,
} from "@/lib/api/client";
import type { PrototypeUser } from "@/lib/prototype-auth/types";

export const WORKSHOP_ASSIGNABLE_ROLES = new Set(["TECHNICIAN", "OWNER", "ADMIN"]);

/**
 * Filters candidate members for work-order and task assignment dropdowns:
 * includes only active operational members (TECHNICIAN, OWNER, ADMIN).
 */
export function filterAssignableTechnicians(
  members: WorkshopTechnicianMember[] | null | undefined
): WorkshopTechnicianMember[] {
  if (!Array.isArray(members)) return [];
  return members.filter((member) => {
    if (member.is_active === false) return false;
    const role = String(member.role || "").trim().toUpperCase();
    return WORKSHOP_ASSIGNABLE_ROLES.has(role);
  });
}

/**
 * Client-side search & status/role filter helper matching the Workshop Team management panel.
 */
export function filterWorkshopTeamMembers(
  members: WorkshopTeamMember[] | null | undefined,
  options: {
    search?: string;
    statusFilter?: "ALL" | "ACTIVE" | "INACTIVE";
    roleFilter?: string;
  } = {}
): WorkshopTeamMember[] {
  if (!Array.isArray(members)) return [];
  const q = String(options.search || "").trim().toLowerCase();
  const statusFilter = options.statusFilter || "ALL";
  const roleFilter = String(options.roleFilter || "ALL").trim().toUpperCase();

  return members.filter((member) => {
    if (statusFilter === "ACTIVE" && !member.is_active) return false;
    if (statusFilter === "INACTIVE" && member.is_active) return false;

    const memberRole = String(member.role || "").trim().toUpperCase();
    if (roleFilter !== "ALL" && memberRole !== roleFilter) return false;

    if (q) {
      const haystack = `${member.full_name || ""} ${member.email || ""} ${member.role_display || member.role || ""}`.toLowerCase();
      if (!haystack.includes(q)) return false;
    }

    return true;
  });
}

export function isLeadTechnicianReassignmentRecommended(workOrder: {
  status?: string;
  lead_technician?: string | null;
  lead_technician_is_active?: boolean;
}): boolean {
  if (!workOrder.lead_technician) return false;
  if (workOrder.status === "COMPLETED" || workOrder.status === "CANCELLED") return false;
  return workOrder.lead_technician_is_active === false;
}

/**
 * Determines whether the current user is authorized to view and use Workshop Team management.
 */
export function canManageWorkshopTeam(
  user?: PrototypeUser | null,
  workshopOrganisationId?: string | null
): boolean {
  if (!user) return false;
  const activeRole = user.activeRole || (user.rawRoles && user.rawRoles[0]) || "BUYER";
  const permissionsList = Array.isArray(user.permissions) ? user.permissions : [];

  const isPlatformAdmin =
    activeRole === "ADMIN" &&
    Boolean(user.is_superuser || user.rawRoles?.includes("ADMIN"));
  const hasWorkshopOversight =
    activeRole === "STAFF" &&
    Boolean(user.is_staff || user.rawRoles?.includes("STAFF")) &&
    permissionsList.includes("workshop.oversight");

  if (isPlatformAdmin || hasWorkshopOversight) {
    return true;
  }

  const isWorkshopContext =
    activeRole === "WORKSHOP" ||
    (!user.activeRole && Boolean(user.rawRoles?.includes("WORKSHOP")));
  if (!isWorkshopContext) return false;

  const orgs = Array.isArray(user.organisations) ? user.organisations : [];
  const workshopOrgs = orgs.filter((o) => o.organisation_type === "WORKSHOP");
  const matchedOrg = workshopOrganisationId
    ? workshopOrgs.find((o) => o.organisation_id === workshopOrganisationId)
    : undefined;
  const effectiveOrg = matchedOrg || workshopOrgs[0];
  const orgRole = effectiveOrg?.role || null;

  return orgRole === "OWNER" || orgRole === "ADMIN";
}

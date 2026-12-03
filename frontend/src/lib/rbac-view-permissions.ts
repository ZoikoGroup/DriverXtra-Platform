import type { PrototypeUser } from "@/lib/prototype-auth/types";

export type FinanceInsuranceTab = "FINANCE" | "INSURANCE" | "PARTNERS";
export type ModerationQueue = "vehicles" | "parts" | "applications" | "photo_proposals" | "reviews";

export interface FinanceInsurancePermissions {
  isPlatformAdmin: boolean;
  canManageFinance: boolean;
  canManageInsurance: boolean;
  canManagePartners: boolean;
  canDispatchReferrals: boolean;
  canRecordQuotes: boolean;
  canReviewQuotes: boolean;
  canLoadMetrics: boolean;
  defaultTab: FinanceInsuranceTab;
  allowedTabs: FinanceInsuranceTab[];
}

export interface MarketplaceReviewPermissions {
  isPlatformAdmin: boolean;
  hasListingReview: boolean;
  hasReviewModerate: boolean;
  hasCatalogueManage: boolean;
  firstAllowedQueue: ModerationQueue;
  allowedQueues: ModerationQueue[];
}

function isEffectiveAdminUser(user?: PrototypeUser | null): boolean {
  return Boolean(
    user?.activeRole === "ADMIN" ||
      (!user?.activeRole && (user?.is_superuser || user?.rawRoles?.includes("ADMIN")))
  );
}

function userHasPerm(user: PrototypeUser | null | undefined, isAdmin: boolean, code: string): boolean {
  if (isAdmin) return true;
  if (user?.activeRole && user.activeRole !== "STAFF" && user.activeRole !== "ADMIN") {
    return false;
  }
  return Boolean(Array.isArray(user?.permissions) && user.permissions.includes(code));
}

/**
 * Derives UI tab, fetch, and action permissions for AdminFinanceInsuranceManagementView.
 */
export function getFinanceInsurancePermissions(
  user?: PrototypeUser | null
): FinanceInsurancePermissions {
  const isPlatformAdmin = isEffectiveAdminUser(user);
  const canManageFinance = userHasPerm(user, isPlatformAdmin, "fi.finance_enquiry.manage");
  const canManageInsurance = userHasPerm(user, isPlatformAdmin, "fi.insurance_enquiry.manage");
  const canManagePartners = userHasPerm(user, isPlatformAdmin, "fi.partner.manage");
  const canDispatchReferrals = userHasPerm(user, isPlatformAdmin, "fi.referral.dispatch");
  const canRecordQuotes = userHasPerm(user, isPlatformAdmin, "fi.quote.record");
  const canReviewQuotes = canRecordQuotes && (canManageFinance || canManageInsurance);

  const allowedTabs: FinanceInsuranceTab[] = [];
  if (canManageFinance) allowedTabs.push("FINANCE");
  if (canManageInsurance) allowedTabs.push("INSURANCE");
  if (canManagePartners) allowedTabs.push("PARTNERS");

  const defaultTab: FinanceInsuranceTab = allowedTabs[0] ?? "FINANCE";
  return {
    isPlatformAdmin,
    canManageFinance,
    canManageInsurance,
    canManagePartners,
    canDispatchReferrals,
    canRecordQuotes,
    canReviewQuotes,
    canLoadMetrics: canManageFinance || canManageInsurance,
    defaultTab,
    allowedTabs,
  };
}

/**
 * Resolves the active F&I tab against permitted tabs so partial-permission roles never
 * stay on or trigger fetches for an unauthorized tab.
 */
export function resolveFinanceInsuranceTab(
  requestedTab: FinanceInsuranceTab,
  perms: FinanceInsurancePermissions
): FinanceInsuranceTab {
  return perms.allowedTabs.includes(requestedTab) ? requestedTab : perms.defaultTab;
}

/**
 * Derives allowed moderation queues and initial queue for AdminMarketplaceReviewView.
 */
export function getMarketplaceReviewPermissions(
  user?: PrototypeUser | null
): MarketplaceReviewPermissions {
  const isPlatformAdmin = isEffectiveAdminUser(user);
  const hasListingReview = userHasPerm(user, isPlatformAdmin, "listing.review");
  const hasReviewModerate = userHasPerm(user, isPlatformAdmin, "review.moderate");
  const hasCatalogueManage = userHasPerm(user, isPlatformAdmin, "catalogue.manage");

  const allowedQueues: ModerationQueue[] = [];
  if (hasListingReview) {
    allowedQueues.push("vehicles", "parts");
  }
  if (hasCatalogueManage) {
    allowedQueues.push("applications", "photo_proposals");
  }
  if (hasReviewModerate) {
    allowedQueues.push("reviews");
  }

  const firstAllowedQueue: ModerationQueue = hasListingReview
    ? "vehicles"
    : hasReviewModerate
    ? "reviews"
    : hasCatalogueManage
    ? "applications"
    : "vehicles";

  return {
    isPlatformAdmin,
    hasListingReview,
    hasReviewModerate,
    hasCatalogueManage,
    firstAllowedQueue,
    allowedQueues,
  };
}

/**
 * Resolves the active moderation queue against permitted queues.
 */
export function resolveMarketplaceReviewQueue(
  requestedQueue: ModerationQueue,
  perms: MarketplaceReviewPermissions
): ModerationQueue {
  return perms.allowedQueues.includes(requestedQueue) ? requestedQueue : perms.firstAllowedQueue;
}

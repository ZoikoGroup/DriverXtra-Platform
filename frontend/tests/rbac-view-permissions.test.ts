import assert from "node:assert/strict";
import test from "node:test";
import {
  getFinanceInsurancePermissions,
  resolveFinanceInsuranceTab,
  getMarketplaceReviewPermissions,
  resolveMarketplaceReviewQueue,
} from "../src/lib/rbac-view-permissions";
import type { CanonicalRole, PrototypeUser } from "../src/lib/prototype-auth/types";

function makeUser(overrides: Partial<PrototypeUser> = {}): PrototypeUser {
  return {
    id: "user-1",
    email: "staff@driverxtra.com",
    fullName: "Staff User",
    role: "DISPUTE_ANALYST" as CanonicalRole,
    roleLabel: "Staff",
    jurisdiction: "GB-ENG",
    tenantType: "INTERNAL_OPS",
    activeRole: "STAFF",
    rawRoles: ["STAFF"],
    permissions: [],
    is_superuser: false,
    ...overrides,
  };
}

test("F&I partial permissions: finance-only fetches finance enquiries, skips insurance & partners", () => {
  const user = makeUser({ permissions: ["fi.finance_enquiry.manage"] });
  const perms = getFinanceInsurancePermissions(user);

  assert.equal(perms.canManageFinance, true);
  assert.equal(perms.canManageInsurance, false);
  assert.equal(perms.canManagePartners, false);
  assert.equal(perms.canDispatchReferrals, false);
  assert.equal(perms.canRecordQuotes, false);
  assert.equal(perms.canLoadMetrics, true);
  assert.deepEqual(perms.allowedTabs, ["FINANCE"]);
  assert.equal(perms.defaultTab, "FINANCE");
  assert.equal(resolveFinanceInsuranceTab("PARTNERS", perms), "FINANCE");
});

test("F&I partial permissions: insurance-only defaults to INSURANCE tab without finance/partner fetches", () => {
  const user = makeUser({ permissions: ["fi.insurance_enquiry.manage"] });
  const perms = getFinanceInsurancePermissions(user);

  assert.equal(perms.canManageFinance, false);
  assert.equal(perms.canManageInsurance, true);
  assert.equal(perms.canManagePartners, false);
  assert.equal(perms.defaultTab, "INSURANCE");
  assert.deepEqual(perms.allowedTabs, ["INSURANCE"]);
  assert.equal(resolveFinanceInsuranceTab("FINANCE", perms), "INSURANCE");
});

test("F&I partial permissions: partner-only defaults to PARTNERS and disables metrics & enquiry actions", () => {
  const user = makeUser({ permissions: ["fi.partner.manage"] });
  const perms = getFinanceInsurancePermissions(user);

  assert.equal(perms.canManagePartners, true);
  assert.equal(perms.canLoadMetrics, false);
  assert.equal(perms.canDispatchReferrals, false);
  assert.equal(perms.canRecordQuotes, false);
  assert.equal(perms.defaultTab, "PARTNERS");
  assert.deepEqual(perms.allowedTabs, ["PARTNERS"]);
  assert.equal(resolveFinanceInsuranceTab("FINANCE", perms), "PARTNERS");
});

test("F&I full FINANCE_OFFICER and ADMIN receive all tabs and action capabilities", () => {
  const officer = makeUser({
    permissions: [
      "fi.finance_enquiry.manage",
      "fi.insurance_enquiry.manage",
      "fi.partner.manage",
      "fi.referral.dispatch",
      "fi.quote.record",
    ],
  });
  const officerPerms = getFinanceInsurancePermissions(officer);
  assert.deepEqual(officerPerms.allowedTabs, ["FINANCE", "INSURANCE", "PARTNERS"]);
  assert.equal(officerPerms.canDispatchReferrals, true);
  assert.equal(officerPerms.canRecordQuotes, true);

  const downgradedAdmin = makeUser({
    activeRole: "BUYER",
    rawRoles: ["ADMIN", "BUYER"],
    is_superuser: true,
    permissions: [],
  });
  const downgradedPerms = getFinanceInsurancePermissions(downgradedAdmin);
  assert.deepEqual(downgradedPerms.allowedTabs, []);
  assert.equal(downgradedPerms.canManageFinance, false);
});

test("Marketplace moderation: review.moderate-only defaults to reviews queue and blocks vehicles/parts", () => {
  const moderator = makeUser({ permissions: ["review.moderate"] });
  const perms = getMarketplaceReviewPermissions(moderator);

  assert.equal(perms.hasListingReview, false);
  assert.equal(perms.hasCatalogueManage, false);
  assert.equal(perms.hasReviewModerate, true);
  assert.equal(perms.firstAllowedQueue, "reviews");
  assert.deepEqual(perms.allowedQueues, ["reviews"]);
  assert.equal(resolveMarketplaceReviewQueue("vehicles", perms), "reviews");
  assert.equal(resolveMarketplaceReviewQueue("parts", perms), "reviews");
});

test("Marketplace moderation: listing.review-only exposes vehicles & parts and blocks reviews & catalogue", () => {
  const reviewer = makeUser({ permissions: ["listing.review"] });
  const perms = getMarketplaceReviewPermissions(reviewer);

  assert.equal(perms.hasListingReview, true);
  assert.equal(perms.hasReviewModerate, false);
  assert.equal(perms.hasCatalogueManage, false);
  assert.equal(perms.firstAllowedQueue, "vehicles");
  assert.deepEqual(perms.allowedQueues, ["vehicles", "parts"]);
  assert.equal(resolveMarketplaceReviewQueue("reviews", perms), "vehicles");
});

test("Marketplace moderation: ADMIN active role grants all queues while downgraded ADMIN gets none", () => {
  const admin = makeUser({
    activeRole: "ADMIN",
    rawRoles: ["ADMIN", "STAFF"],
    is_superuser: true,
    permissions: [],
  });
  const adminPerms = getMarketplaceReviewPermissions(admin);
  assert.deepEqual(adminPerms.allowedQueues, [
    "vehicles",
    "parts",
    "applications",
    "photo_proposals",
    "reviews",
  ]);

  const supportAsStaff = makeUser({
    activeRole: "STAFF",
    rawRoles: ["ADMIN", "STAFF"],
    is_superuser: true,
    permissions: ["support.ticket.manage"],
  });
  const staffPerms = getMarketplaceReviewPermissions(supportAsStaff);
  assert.deepEqual(staffPerms.allowedQueues, []);
  assert.equal(staffPerms.hasListingReview, false);
  assert.equal(staffPerms.hasReviewModerate, false);
});

import {
  getDefaultTabForRole,
  getNavItemsForRole,
  isTabAllowedForRole,
} from "../src/lib/navigation";

test("F&I quote review permission requires quote.record and finance or insurance management", () => {
  const quoteOfficer = makeUser({
    permissions: ["fi.finance_enquiry.manage", "fi.quote.record"],
  });
  const perms = getFinanceInsurancePermissions(quoteOfficer);
  assert.equal(perms.canReviewQuotes, true);

  const dispatchOnly = makeUser({
    permissions: ["fi.finance_enquiry.manage", "fi.referral.dispatch"],
  });
  assert.equal(getFinanceInsurancePermissions(dispatchOnly).canReviewQuotes, false);

  const downgraded = makeUser({
    activeRole: "FI_PARTNER",
    rawRoles: ["ADMIN", "FI_PARTNER"],
    is_superuser: true,
    permissions: ["fi.finance_enquiry.manage", "fi.quote.record"],
  });
  assert.equal(getFinanceInsurancePermissions(downgraded).canReviewQuotes, false);
});

test("FI_PARTNER navigation isolation: exposes team only to OWNER/ADMIN and blocks internal admin/buyer tabs", () => {
  assert.equal(getDefaultTabForRole("FI_PARTNER"), "partner_dashboard");

  const makePartnerUser = (orgRole: string) =>
    makeUser({
      activeRole: "FI_PARTNER",
      rawRoles: ["FI_PARTNER"],
      organisations: [
        {
          organisation_id: "org-partner-1",
          organisation_name: "Alpha Auto Finance",
          organisation_slug: "alpha-auto-finance",
          organisation_type: "FI_PARTNER",
          role: orgRole,
          joined_at: "2026-01-01T00:00:00Z",
        },
      ],
    });

  const ownerUser = makePartnerUser("OWNER");
  const adminUser = makePartnerUser("ADMIN");
  const memberUser = makePartnerUser("MEMBER");
  const analystUser = makePartnerUser("ANALYST");

  assert.deepEqual(
    getNavItemsForRole("FI_PARTNER", ownerUser).map((item) => item.id),
    [
      "partner_dashboard",
      "partner_enquiries",
      "partner_history",
      "partner_profile",
      "partner_team",
      "profile",
    ]
  );
  assert.equal(isTabAllowedForRole("partner_team", "FI_PARTNER", ownerUser), true);
  assert.equal(isTabAllowedForRole("partner_team", "FI_PARTNER", adminUser), true);

  assert.deepEqual(
    getNavItemsForRole("FI_PARTNER", memberUser).map((item) => item.id),
    ["partner_dashboard", "partner_enquiries", "partner_history", "partner_profile", "profile"]
  );
  assert.equal(isTabAllowedForRole("partner_team", "FI_PARTNER", memberUser), false);
  assert.equal(isTabAllowedForRole("partner_team", "FI_PARTNER", analystUser), false);
  assert.equal(isTabAllowedForRole("partner_team", "FI_PARTNER"), false);

  assert.equal(isTabAllowedForRole("partner_enquiries", "FI_PARTNER", memberUser), true);
  assert.equal(isTabAllowedForRole("admin_finance_insurance", "FI_PARTNER", ownerUser), false);
  assert.equal(isTabAllowedForRole("admin_staff_management", "FI_PARTNER", ownerUser), false);
  assert.equal(isTabAllowedForRole("finance_insurance", "FI_PARTNER", ownerUser), false);

  // Buyers can apply to become a partner but cannot access partner portal tabs
  assert.equal(isTabAllowedForRole("partner_application", "BUYER"), true);
  assert.equal(isTabAllowedForRole("partner_dashboard", "BUYER"), false);
  assert.equal(isTabAllowedForRole("partner_enquiries", "BUYER"), false);
});

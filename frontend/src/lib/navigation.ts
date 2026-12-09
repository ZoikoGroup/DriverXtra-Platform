import React from "react";
import {
  ShoppingBag,
  Wrench,
  Package,
  RotateCcw,
  Heart,
  MessageSquare,
  Layers,
  FileCheck2,
  Building2,
  Headphones,
  User,
  Boxes,
  ShieldCheck,
  Scale,
  ClipboardCheck,
  CheckCircle2,
  Landmark,
  UserPlus,
  LayoutDashboard,
  Store,
  Users,
  Receipt,
  Megaphone,
} from "lucide-react";
import { PrototypeUser } from "@/lib/prototype-auth/types";

export interface NavItem {
  id: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  badge?: string;
}

export const BUYER_NAV_ITEMS: NavItem[] = [
  { id: "marketplace_browse", label: "Marketplace (Vehicles & Parts)", icon: ShoppingBag, badge: "Browse" },
  { id: "workshops_browse", label: "Workshops & Bookings", icon: Wrench, badge: "Book" },
  { id: "my_orders", label: "My Orders", icon: Package, badge: "Purchases" },
  { id: "buyer_returns_refunds", label: "My Returns & Refunds", icon: RotateCcw, badge: "Returns" },
  { id: "favourites", label: "Saved Items", icon: Heart, badge: "Saved" },
  { id: "my_enquiries", label: "My Enquiries", icon: MessageSquare, badge: "Direct" },
  { id: "buyer_finance_insurance", label: "Finance & Insurance Enquiries", icon: Landmark, badge: "F&I" },
  { id: "garage", label: "My Garage", icon: Layers, badge: "Vehicles" },
  { id: "seller_onboarding", label: "Apply to sell / Apply as workshop", icon: FileCheck2, badge: "Apply" },
  { id: "partner_application", label: "Apply as F&I Partner", icon: Landmark, badge: "Partner" },
  { id: "organisations", label: "Organisations & Teams", icon: Building2 },
  { id: "my_tickets", label: "Help & Support", icon: Headphones, badge: "Help" },
  { id: "profile", label: "My Profile", icon: User },
];

export const SELLER_NAV_ITEMS: NavItem[] = [
  { id: "seller_inventory", label: "My Inventory (Vehicles & Parts)", icon: Layers, badge: "Manage" },
  { id: "seller_advertising", label: "Sponsored Listings & Ads", icon: Megaphone, badge: "Promote" },
  { id: "seller_orders", label: "Customer Orders", icon: Boxes, badge: "Orders" },
  { id: "seller_onboarding", label: "Seller Verification Status", icon: FileCheck2, badge: "Verified" },
  { id: "organisations", label: "Dealership & Teams", icon: Building2, badge: "Organisation" },
  { id: "my_tickets", label: "Help & Support", icon: Headphones, badge: "Help" },
  { id: "profile", label: "My Profile", icon: User },
];

export const WORKSHOP_NAV_ITEMS: NavItem[] = [
  { id: "workshop_landing", label: "Workshop Operations Hub", icon: Wrench, badge: "Workshop" },
  { id: "workshop_settlements", label: "Settlements & Invoices", icon: Receipt, badge: "Finance" },
  { id: "workshops_browse", label: "Workshops Directory", icon: Wrench, badge: "Directory" },
  { id: "seller_onboarding", label: "Workshop Partner Status", icon: FileCheck2, badge: "Partner" },
  { id: "organisations", label: "Workshop & Teams", icon: Building2, badge: "Organisation" },
  { id: "my_tickets", label: "Help & Support", icon: Headphones, badge: "Help" },
  { id: "profile", label: "My Profile", icon: User },
];

export const TECHNICIAN_NAV_ITEMS: NavItem[] = [
  { id: "technician_dashboard", label: "Technician Dashboard", icon: Wrench, badge: "My Jobs" },
  { id: "workshops_browse", label: "Workshops Directory", icon: Wrench, badge: "Directory" },
  { id: "organisations", label: "Workshop & Teams", icon: Building2, badge: "Organisation" },
  { id: "my_tickets", label: "Help & Support", icon: Headphones, badge: "Help" },
  { id: "profile", label: "My Profile", icon: User },
];

export const FI_PARTNER_NAV_ITEMS: NavItem[] = [
  { id: "partner_dashboard", label: "Partner Dashboard", icon: LayoutDashboard, badge: "Live" },
  { id: "partner_enquiries", label: "Assigned Enquiries", icon: Landmark, badge: "Referrals" },
  { id: "partner_history", label: "Quote History", icon: Receipt, badge: "Quotes" },
  { id: "partner_profile", label: "Partner Profile", icon: Building2, badge: "Org" },
  { id: "partner_team", label: "Team Management", icon: Users, badge: "Team" },
  { id: "profile", label: "Account & MFA Settings", icon: User },
];

export const ADMIN_NAV_ITEMS: NavItem[] = [
  { id: "admin_overview", label: "Admin Overview", icon: LayoutDashboard, badge: "Live" },
  { id: "admin_marketplace_review", label: "Marketplace Moderation", icon: ShieldCheck, badge: "Review" },
  { id: "admin_finance_insurance", label: "F&I Enquiries & Partners", icon: Landmark, badge: "F&I" },
  { id: "admin_advertising", label: "Advertising Oversight", icon: Megaphone, badge: "Ads" },
  { id: "admin_sellers", label: "Seller Management", icon: Store, badge: "Sellers" },
  { id: "admin_workshops", label: "Workshop Management", icon: Wrench, badge: "Workshops" },
  { id: "admin_buyers", label: "Buyer Management", icon: Users, badge: "Buyers" },
  { id: "admin_orders_monitoring", label: "Customer Orders", icon: Boxes, badge: "Orders" },
  { id: "admin_disputes_refunds", label: "Disputes & Refunds", icon: Scale, badge: "Disputes" },
  { id: "admin_staff_management", label: "Staff Management", icon: UserPlus, badge: "Staff" },
  { id: "organisations", label: "Organisations & Teams", icon: Building2, badge: "Admin" },
  { id: "support_overview", label: "Support Operations", icon: Headphones, badge: "Support" },
  { id: "commercial_admin", label: "Commercial Control Plane", icon: Landmark, badge: "R1" },
  { id: "profile", label: "My Profile", icon: User },
];

export function getStaffNavItems(user?: PrototypeUser | null): NavItem[] {
  const userPerms = Array.isArray(user?.permissions) ? user.permissions : [];
  const hasPerm = (p: string) => userPerms.includes(p);

  const staffItems: NavItem[] = [];

  if (hasPerm("listing.review") || hasPerm("review.moderate")) {
    staffItems.push({ id: "admin_marketplace_review", label: "Marketplace Moderation", icon: ShieldCheck, badge: "Review" });
  }

  if (hasPerm("seller.verify")) {
    staffItems.push({ id: "seller_reviews", label: "Seller Applications Queue", icon: FileCheck2, badge: "Review" });
  }

  if (hasPerm("dispute.manage") || hasPerm("order.refund")) {
    staffItems.push({ id: "admin_disputes_refunds", label: "Disputes & Refunds", icon: Scale, badge: "Disputes" });
  }

  if (hasPerm("finance.payout")) {
    staffItems.push({ id: "admin_approvals", label: "Finance & Approvals", icon: CheckCircle2, badge: "Approvals" });
  }

  if (
    hasPerm("fi.finance_enquiry.manage") ||
    hasPerm("fi.insurance_enquiry.manage") ||
    hasPerm("fi.partner.manage")
  ) {
    staffItems.push({ id: "admin_finance_insurance", label: "F&I Enquiries & Partners", icon: Landmark, badge: "F&I" });
  }

  if (hasPerm("advertising.review") || hasPerm("advertising.manage")) {
    staffItems.push({ id: "admin_advertising", label: "Advertising Oversight", icon: Megaphone, badge: "Ads" });
  }

  if (hasPerm("support.ticket.manage")) {
    staffItems.push({ id: "support_overview", label: "Support Operations", icon: Headphones, badge: "Support" });
  }

  if (hasPerm("workshop.oversight")) {
    staffItems.push({ id: "admin_workshop_oversight", label: "Workshop Oversight", icon: ClipboardCheck, badge: "Audit" });
  }

  if (hasPerm("seller.verify")) {
    staffItems.push({ id: "organisations", label: "Organisations & Teams", icon: Building2, badge: "Operations" });
  }

  staffItems.push({ id: "profile", label: "My Profile", icon: User });

  return staffItems;
}

export function isPartnerOrgAdmin(user?: PrototypeUser | null): boolean {
  const orgs = Array.isArray(user?.organisations) ? user.organisations : [];
  const partnerOrg = orgs.find(
    (org) => String(org.organisation_type || "").toUpperCase() === "FI_PARTNER"
  );
  if (!partnerOrg) return false;
  const orgRole = String(partnerOrg.role || "").toUpperCase();
  return orgRole === "OWNER" || orgRole === "ADMIN";
}

export function getPartnerNavItems(user?: PrototypeUser | null): NavItem[] {
  if (isPartnerOrgAdmin(user)) {
    return FI_PARTNER_NAV_ITEMS;
  }
  return FI_PARTNER_NAV_ITEMS.filter((item) => item.id !== "partner_team");
}

export function isWorkshopTechnicianOnly(user?: PrototypeUser | null): boolean {
  const orgs = Array.isArray(user?.organisations) ? user.organisations : [];
  const workshopOrgs = orgs.filter(
    (org) => String(org.organisation_type || "").toUpperCase() === "WORKSHOP"
  );
  if (workshopOrgs.length === 0) return false;
  const hasManagerRole = workshopOrgs.some((org) => {
    const r = String(org.role || "").toUpperCase();
    return r === "OWNER" || r === "ADMIN";
  });
  if (hasManagerRole) return false;
  return workshopOrgs.some((org) => String(org.role || "").toUpperCase() === "TECHNICIAN");
}

export function getWorkshopNavItems(user?: PrototypeUser | null): NavItem[] {
  if (isWorkshopTechnicianOnly(user)) {
    return TECHNICIAN_NAV_ITEMS;
  }
  return WORKSHOP_NAV_ITEMS;
}

export function getNavItemsForRole(activeRole: string, user?: PrototypeUser | null): NavItem[] {
  const normRole = (activeRole || "").toUpperCase();
  switch (normRole) {
    case "ADMIN":
      return ADMIN_NAV_ITEMS;
    case "STAFF":
      return getStaffNavItems(user);
    case "SELLER":
      return SELLER_NAV_ITEMS;
    case "WORKSHOP":
      return getWorkshopNavItems(user);
    case "FI_PARTNER":
      return getPartnerNavItems(user);
    case "BUYER":
    default:
      return BUYER_NAV_ITEMS;
  }
}

export function getDefaultTabForRole(activeRole: string, user?: PrototypeUser | null): string {
  const normRole = (activeRole || "").toUpperCase();
  switch (normRole) {
    case "ADMIN":
      return "admin_overview";
    case "STAFF": {
      const userPerms = Array.isArray(user?.permissions) ? user.permissions : [];
      const hasPerm = (p: string) => userPerms.includes(p);
      if (hasPerm("support.ticket.manage")) return "support_overview";
      if (hasPerm("dispute.manage")) return "admin_disputes_refunds";
      if (hasPerm("finance.payout")) return "admin_approvals";
      if (
        hasPerm("fi.finance_enquiry.manage") ||
        hasPerm("fi.insurance_enquiry.manage") ||
        hasPerm("fi.partner.manage")
      ) {
        return "admin_finance_insurance";
      }
      if (hasPerm("order.refund")) return "admin_disputes_refunds";
      if (hasPerm("listing.review") || hasPerm("review.moderate")) return "admin_marketplace_review";
      if (hasPerm("seller.verify")) return "seller_reviews";
      if (hasPerm("advertising.review") || hasPerm("advertising.manage")) return "admin_advertising";
      if (hasPerm("workshop.oversight")) return "admin_workshop_oversight";
      return "profile";
    }
    case "SELLER":
      return "seller_inventory";
    case "WORKSHOP":
      return isWorkshopTechnicianOnly(user) ? "technician_dashboard" : "workshop_landing";
    case "FI_PARTNER":
      return "partner_dashboard";
    case "BUYER":
    default:
      return "marketplace_browse";
  }
}

export function normalizeTabAlias(tabId: string): string {
  const norm = (tabId || "").trim().toLowerCase();
  if (norm === "orders" || norm === "buyer_orders") {
    return "my_orders";
  }
  if (norm === "workshops" || norm === "workshop") {
    return "workshops_browse";
  }
  return tabId;
}

export function isTabAllowedForRole(tabId: string, activeRole: string, user?: PrototypeUser | null): boolean {
  const effectiveTab = normalizeTabAlias(tabId);
  const normRole = (activeRole || "").toUpperCase();

  if (effectiveTab === "profile") {
    return true;
  }

  // Non-staff/non-partner platform roles retain their standard organisations tab access
  if (effectiveTab === "organisations" && normRole !== "STAFF" && normRole !== "FI_PARTNER") {
    return true;
  }

  // External F&I Partner tabs are strictly isolated to partner nav items (Team requires OWNER/ADMIN)
  if (normRole === "FI_PARTNER") {
    return getPartnerNavItems(user).some((i) => i.id === effectiveTab);
  }

  // Admin has access to all admin items plus legacy moderation tabs
  if (normRole === "ADMIN") {
    return (
      ADMIN_NAV_ITEMS.some((i) => i.id === effectiveTab) ||
      effectiveTab === "admin_approvals" ||
      effectiveTab === "admin_workshop_oversight" ||
      effectiveTab === "seller_reviews" ||
      effectiveTab === "admin_finance_insurance"
    );
  }

  // Staff access is strictly derived from granted permissions
  if (normRole === "STAFF") {
    return getStaffNavItems(user).some((i) => i.id === effectiveTab);
  }

  // Seller tabs
  if (normRole === "SELLER") {
    if (effectiveTab === "seller_disputes") return true; // maps into seller_orders
    return SELLER_NAV_ITEMS.some((i) => i.id === effectiveTab);
  }

  // Workshop tabs
  if (normRole === "WORKSHOP") {
    if (isWorkshopTechnicianOnly(user)) {
      return TECHNICIAN_NAV_ITEMS.some((i) => i.id === effectiveTab);
    }
    return WORKSHOP_NAV_ITEMS.some((i) => i.id === effectiveTab) || effectiveTab === "technician_dashboard";
  }

  // Buyer tabs (default)
  return BUYER_NAV_ITEMS.some((i) => i.id === effectiveTab);
}

export const TAB_LABELS: Record<string, string> = {
  admin_overview: "Admin Platform Overview & Analytics",
  admin_sellers: "Seller Account Directory & Verification",
  admin_workshops: "Workshop Network & Operations",
  admin_buyers: "Buyer Accounts & Activity Governance",
  admin_orders_monitoring: "Platform Orders Monitoring & Fulfillment",
  marketplace_browse: "Marketplace — Vehicles & Spare Parts",
  my_orders: "My Orders & Vehicle Purchases",
  orders: "My Orders & Vehicle Purchases",
  buyer_orders: "My Orders & Vehicle Purchases",
  buyer_returns_refunds: "My Returns & Refunds",
  favourites: "Saved Vehicles & Spare Parts",
  my_enquiries: "Direct Dealership Enquiries",
  buyer_finance_insurance: "Finance & Insurance Enquiries",
  partner_application: "F&I Partner Onboarding Application",
  partner_dashboard: "F&I Partner Portal — Operations Dashboard",
  partner_enquiries: "Assigned Referrals — Finance & Insurance",
  partner_history: "Submitted Quote & Referral History",
  partner_profile: "F&I Partner Profile & Compliance",
  partner_team: "F&I Partner Team & Access Control",
  admin_finance_insurance: "Finance & Insurance Partner Directory & Enquiries",
  seller_inventory: "Seller Inventory Management",
  seller_orders: "Customer Orders & Returns",
  seller_disputes: "Customer Disputes & Mediation",
  admin_marketplace_review: "Marketplace Moderation & Approval",
  admin_advertising: "Advertising Oversight & Campaign Review",
  admin_disputes_refunds: "Platform Dispute Resolution & Refunds",
  admin_staff_management: "Platform Staff Directory & RBAC",
  admin_workshop_oversight: "Workshop Operations & Compliance",
  admin_approvals: "Maker-Checker Financial Approvals",
  support_overview: "Customer Support Agent Workspace",
  commercial_admin: "Commercial Control Plane (SKUs & Rates)",
  profile: "Account Profile & Security",
  organisations: "Organisations & Teams",
  my_tickets: "Help & Support Tickets",
  garage: "My Garage — Vehicle Management",
  catalogue: "Vehicle & Parts Catalogue",
  parts_fitment: "Vehicle Parts & Fitment Verification",
  seller_onboarding: "Apply to sell / Apply as workshop",
  seller_reviews: "Seller Applications Compliance Queue",
  workshop_landing: "Workshop Services — Workshop Partner Hub",
  technician_dashboard: "Workshop Technician Dashboard — Assigned Work Orders",
  workshop_settlements: "Workshop Settlements & Invoices",
  workshops_browse: "Workshop Services & Bookings",
  workshops: "Workshop Services & Bookings",
  workshop: "Workshop Services & Bookings",
};

export function getTabLabel(tabId: string): string {
  return TAB_LABELS[tabId] || "Dashboard Overview";
}


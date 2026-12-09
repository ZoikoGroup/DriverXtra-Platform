import {
  AlertTriangle,
  Bell,
  Building2,
  Car,
  ClipboardList,
  CreditCard,
  FileSpreadsheet,
  FileText,
  Handshake,
  Headphones,
  Megaphone,
  MessageCircle,
  MessageSquare,
  Package,
  RotateCcw,
  Scale,
  ShieldCheck,
  Star,
  Truck,
  Wrench,
  type LucideIcon,
} from "lucide-react";

export type NotificationCategoryKey =
  | "BULK_UPLOAD"
  | "ESCALATION"
  | "DISPUTE"
  | "REVIEW"
  | "CHAT"
  | "ENQUIRY"
  | "OFFER"
  | "DOCUMENT"
  | "PAYMENT"
  | "RETURN"
  | "SHIPMENT"
  | "ORDER"
  | "APPROVAL"
  | "WORKSHOP"
  | "SUPPORT"
  | "ADS"
  | "ONBOARDING"
  | "TEAM"
  | "LISTING"
  | "NOTICE";

export interface NotificationCategoryMeta {
  key: NotificationCategoryKey;
  icon: LucideIcon;
  label: string;
  badgeClass: string;
}

const CATEGORY_META_MAP: Record<NotificationCategoryKey, NotificationCategoryMeta> = {
  BULK_UPLOAD: {
    key: "BULK_UPLOAD",
    icon: FileSpreadsheet,
    label: "BULK UPLOAD",
    badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200",
  },
  ESCALATION: {
    key: "ESCALATION",
    icon: AlertTriangle,
    label: "ESCALATION",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
  },
  DISPUTE: {
    key: "DISPUTE",
    icon: Scale,
    label: "DISPUTE",
    badgeClass: "bg-rose-50 text-rose-700 border-rose-200",
  },
  REVIEW: {
    key: "REVIEW",
    icon: Star,
    label: "REVIEW",
    badgeClass: "bg-amber-50 text-amber-700 border-amber-200",
  },
  CHAT: {
    key: "CHAT",
    icon: MessageSquare,
    label: "CHAT",
    badgeClass: "bg-sky-50 text-sky-700 border-sky-200",
  },
  ENQUIRY: {
    key: "ENQUIRY",
    icon: MessageCircle,
    label: "ENQUIRY",
    badgeClass: "bg-cyan-50 text-cyan-700 border-cyan-200",
  },
  OFFER: {
    key: "OFFER",
    icon: Handshake,
    label: "OFFER",
    badgeClass: "bg-violet-50 text-violet-700 border-violet-200",
  },
  DOCUMENT: {
    key: "DOCUMENT",
    icon: FileText,
    label: "DOCUMENT",
    badgeClass: "bg-slate-100 text-slate-700 border-slate-300",
  },
  PAYMENT: {
    key: "PAYMENT",
    icon: CreditCard,
    label: "PAYMENT",
    badgeClass: "bg-emerald-50 text-emerald-700 border-emerald-200",
  },
  RETURN: {
    key: "RETURN",
    icon: RotateCcw,
    label: "RETURN",
    badgeClass: "bg-amber-50 text-amber-700 border-amber-200",
  },
  SHIPMENT: {
    key: "SHIPMENT",
    icon: Truck,
    label: "SHIPMENT",
    badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200",
  },
  ORDER: {
    key: "ORDER",
    icon: Package,
    label: "ORDER",
    badgeClass: "bg-blue-50 text-blue-700 border-blue-200",
  },
  APPROVAL: {
    key: "APPROVAL",
    icon: ShieldCheck,
    label: "APPROVAL",
    badgeClass: "bg-amber-50 text-amber-800 border-amber-300",
  },
  WORKSHOP: {
    key: "WORKSHOP",
    icon: Wrench,
    label: "WORKSHOP",
    badgeClass: "bg-indigo-50 text-indigo-700 border-indigo-200",
  },
  SUPPORT: {
    key: "SUPPORT",
    icon: Headphones,
    label: "SUPPORT",
    badgeClass: "bg-cyan-50 text-cyan-700 border-cyan-200",
  },
  ADS: {
    key: "ADS",
    icon: Megaphone,
    label: "ADS",
    badgeClass: "bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200",
  },
  ONBOARDING: {
    key: "ONBOARDING",
    icon: ClipboardList,
    label: "ONBOARDING",
    badgeClass: "bg-violet-50 text-violet-700 border-violet-200",
  },
  TEAM: {
    key: "TEAM",
    icon: Building2,
    label: "TEAM",
    badgeClass: "bg-teal-50 text-teal-700 border-teal-200",
  },
  LISTING: {
    key: "LISTING",
    icon: Car,
    label: "LISTING",
    badgeClass: "bg-purple-50 text-purple-700 border-purple-200",
  },
  NOTICE: {
    key: "NOTICE",
    icon: Bell,
    label: "NOTICE",
    badgeClass: "bg-slate-50 text-slate-700 border-slate-200",
  },
};

const ESCALATION_EVENT_TYPES = new Set([
  "marketplace.vehicle_order.verification_escalated_120h",
  "marketplace.vehicle_order.verification_overdue_72h",
  "marketplace.vehicle_order.verification_warning_48h",
  "marketplace.vehicle_order.payment_rejected",
  "marketplace.vehicle_order.payment_flagged",
  "marketplace.order.payment_verification_failed",
  "marketplace.order.payment_failed",
  "marketplace.refund.failed",
  "marketplace.refund.reconciled_failed",
  "workshop.refund.failed",
  "workshop.refund.reconciled_failed",
  "workshop.refund.gateway_timeout",
  "workshop.quotation.deposit_failed",
  "workshop.work_order.settlement_failed",
  "workshop.suspended",
  "workshop.unverified",
  "seller.account.suspended",
  "buyer.account.suspended",
  "support.ticket.escalated",
  "support.ticket.sla_breached",
]);

export function resolveNotificationCategoryMeta(eventType: string | null | undefined): NotificationCategoryMeta {
  const normalized = String(eventType || "").trim().toLowerCase();
  if (!normalized) {
    return CATEGORY_META_MAP.NOTICE;
  }

  // 1. Critical escalations & payment/account warnings
  if (ESCALATION_EVENT_TYPES.has(normalized)) {
    return CATEGORY_META_MAP.ESCALATION;
  }

  // 2. Bulk uploads
  if (normalized.startsWith("marketplace.bulk_upload.") || normalized.startsWith("bulk_upload.")) {
    return CATEGORY_META_MAP.BULK_UPLOAD;
  }

  // 3. Disputes
  if (normalized.startsWith("marketplace.dispute.")) {
    return CATEGORY_META_MAP.DISPUTE;
  }

  // 4. Advertising
  if (normalized.startsWith("advertising.")) {
    return CATEGORY_META_MAP.ADS;
  }

  // 5. Workshop chat vs review vs core workshop operations
  if (normalized === "workshop.message.received") {
    return CATEGORY_META_MAP.CHAT;
  }
  if (normalized.includes("review")) {
    return CATEGORY_META_MAP.REVIEW;
  }

  // 6. Payments & refunds (explicit financial milestones)
  if (
    normalized.startsWith("marketplace.refund.") ||
    normalized.startsWith("marketplace.payment.") ||
    normalized === "marketplace.order.payment_verified" ||
    normalized === "marketplace.order.late_payment_refunded" ||
    normalized === "marketplace.order.late_webhook_refunded" ||
    normalized === "marketplace.order.cod_collection_updated" ||
    normalized === "marketplace.vehicle_order.payment_confirmed" ||
    normalized === "marketplace.vehicle_order.payment_reported" ||
    normalized === "marketplace.vehicle_order.payment_reminder" ||
    normalized === "workshop.quotation.deposit_paid" ||
    normalized === "workshop.work_order.balance_paid" ||
    normalized === "workshop.work_order.late_settlement_refunded" ||
    normalized === "workshop.refund.processed" ||
    normalized === "workshop.refund.reconciled_succeeded"
  ) {
    return CATEGORY_META_MAP.PAYMENT;
  }

  // 7. Returns & shipments
  if (normalized.startsWith("marketplace.return.")) {
    return CATEGORY_META_MAP.RETURN;
  }
  if (normalized.startsWith("marketplace.shipment.")) {
    return CATEGORY_META_MAP.SHIPMENT;
  }

  // 8. Enquiries, offers, vehicle documents, and orders
  if (normalized.startsWith("marketplace.vehicle_enquiry.")) {
    return CATEGORY_META_MAP.ENQUIRY;
  }
  if (normalized.startsWith("marketplace.vehicle_offer.")) {
    return CATEGORY_META_MAP.OFFER;
  }
  if (normalized.startsWith("marketplace.vehicle_document.")) {
    return CATEGORY_META_MAP.DOCUMENT;
  }
  if (normalized.startsWith("marketplace.order.") || normalized.startsWith("marketplace.vehicle_order.")) {
    return CATEGORY_META_MAP.ORDER;
  }

  // 9. Workshops & support
  if (normalized.startsWith("workshop.")) {
    return CATEGORY_META_MAP.WORKSHOP;
  }
  if (normalized.startsWith("support.")) {
    return CATEGORY_META_MAP.SUPPORT;
  }

  // 10. Approvals, onboarding, team, listings/catalogue/account
  if (normalized.startsWith("approval.")) {
    return CATEGORY_META_MAP.APPROVAL;
  }
  if (normalized.startsWith("seller.application.")) {
    return CATEGORY_META_MAP.ONBOARDING;
  }
  if (normalized.startsWith("org.")) {
    return CATEGORY_META_MAP.TEAM;
  }
  if (
    normalized.startsWith("listing.") ||
    normalized.startsWith("catalogue.") ||
    normalized.startsWith("inventory.") ||
    normalized.startsWith("seller.account.") ||
    normalized.startsWith("buyer.account.")
  ) {
    return CATEGORY_META_MAP.LISTING;
  }

  return CATEGORY_META_MAP.NOTICE;
}

export const PREFERENCE_GROUP_ICONS: Record<string, LucideIcon> = {
  orders: Package,
  workshops: Wrench,
  payments: CreditCard,
  messages: MessageSquare,
  reviews: Star,
  support_account: Headphones,
};

"use client";

import React, { useState, useEffect, useCallback, useRef, useId } from "react";
import Image from "next/image";
import {
  api,
  ApiError,
  resolveMediaUrl,
  VehicleFinanceEnquiry,
  VehicleInsuranceEnquiry,
  EnquiryReferralActivity,
  FinanceInsurancePartner,
  FinanceInsuranceMetrics,
  FinanceInsurancePartnerType,
  EnquiryStatus,
  CreatePartnerPayload,
  PartnerQuoteSubmission,
  PartnerApplication,
  PartnerTeamMember,
  PartnerInviteRecord,
  getEmploymentStatusLabel,
} from "@/lib/api/client";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import {
  getFinanceInsurancePermissions,
  resolveFinanceInsuranceTab,
} from "@/lib/rbac-view-permissions";
import {
  formatEnquiryAnnualDistance,
  formatFICountryName,
  formatFIMonetaryAmount,
  formatPartnerQuoteOneLiner,
  formatSeparatedIndicativeQuoteBuckets,
  formatSeparatedRequestedFinanceBuckets,
  getFIQuoteTaxNote,
  getFIRegionalPlaceholders,
  resolveEnquiryCountry,
  resolveEnquiryCurrency,
} from "@/lib/fi-currency";
import {
  Landmark,
  Shield,
  Car,
  Clock,
  CheckCircle2,
  XCircle,
  AlertCircle,
  Plus,
  RefreshCw,
  Search,
  ExternalLink,
  Ban,
  FileText,
  Building,
  SlidersHorizontal,
  UserPlus,
  Users,
  ShieldCheck,
  Copy,
} from "lucide-react";

const STATUS_CONFIG: Record<
  EnquiryStatus,
  { label: string; bg: string; text: string; border: string; icon: React.ComponentType<{ className?: string }> }
> = {
  SUBMITTED: {
    label: "Submitted",
    bg: "bg-blue-50",
    text: "text-blue-800",
    border: "border-blue-300",
    icon: Clock,
  },
  UNDER_REVIEW: {
    label: "Under Review",
    bg: "bg-amber-50",
    text: "text-amber-800",
    border: "border-amber-300",
    icon: Clock,
  },
  ASSIGNED: {
    label: "Partner Assigned",
    bg: "bg-indigo-50",
    text: "text-indigo-800",
    border: "border-indigo-300",
    icon: Landmark,
  },
  REFERRED: {
    label: "Referred to Partner",
    bg: "bg-purple-50",
    text: "text-purple-800",
    border: "border-purple-300",
    icon: ExternalLink,
  },
  PARTNER_RESPONDED: {
    label: "Quote Received",
    bg: "bg-cyan-50",
    text: "text-cyan-800",
    border: "border-cyan-300",
    icon: FileText,
  },
  IN_PROGRESS: {
    label: "In Progress",
    bg: "bg-sky-50",
    text: "text-sky-800",
    border: "border-sky-300",
    icon: Clock,
  },
  APPROVED: {
    label: "Approved",
    bg: "bg-emerald-50",
    text: "text-emerald-800",
    border: "border-emerald-300",
    icon: CheckCircle2,
  },
  REJECTED: {
    label: "Rejected",
    bg: "bg-rose-50",
    text: "text-rose-800",
    border: "border-rose-300",
    icon: XCircle,
  },
  COMPLETED: {
    label: "Completed",
    bg: "bg-teal-50",
    text: "text-teal-800",
    border: "border-teal-300",
    icon: CheckCircle2,
  },
  CANCELLED: {
    label: "Cancelled",
    bg: "bg-slate-100",
    text: "text-slate-600",
    border: "border-slate-300",
    icon: Ban,
  },
};

function formatCurrencyValue(amount?: string | number | null, currency?: string | null): string {
  return formatFIMonetaryAmount(amount, currency);
}

function formatSafeTimestamp(value?: string | null, fallback = "Timestamp unavailable"): string {
  if (!value) return fallback;
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return fallback;
  return parsed.toLocaleString();
}

function formatActivityTitle(act: EnquiryReferralActivity): string {
  if (act.activity_type_display?.trim()) {
    return act.activity_type_display.trim();
  }
  const rawType = (act.activity_type || act.action_type || "").trim();
  if (!rawType) {
    return "Activity Update";
  }
  return rawType.replace(/_/g, " ");
}

function formatActivityStatusLabel(act: EnquiryReferralActivity): string {
  const toStatus = (act.to_status || "").trim();
  const fromStatus = (act.from_status || "").trim();
  if (fromStatus && toStatus) {
    return `${fromStatus} → ${toStatus}`;
  }
  if (toStatus) {
    return toStatus;
  }
  return "";
}

function getPartnerDisplayName(enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry): string {
  return (
    enquiry.assigned_partner?.name ||
    enquiry.assigned_partner_name ||
    enquiry.partner_name ||
    ""
  );
}

function getEnquiryCurrency(enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry): string {
  return resolveEnquiryCurrency(enquiry);
}

function getListingPriceDisplay(enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry): string {
  const raw = enquiry.listing?.price ?? enquiry.listing?.asking_price;
  if (raw === undefined || raw === null || raw === "") {
    return "Not listed";
  }
  const curr = getEnquiryCurrency(enquiry);
  return curr ? formatCurrencyValue(raw, curr) : `${String(raw)} (Currency unavailable)`;
}

export default function AdminFinanceInsuranceManagementView() {
  const { user } = useAuth();
  const {
    canManageFinance,
    canManageInsurance,
    canManagePartners,
    canDispatchReferrals,
    canRecordQuotes,
    canReviewQuotes,
    canLoadMetrics,
    defaultTab,
    ...fiPermsRest
  } = getFinanceInsurancePermissions(user);

  // Control tabs — default and resolve to permitted tabs only
  const [requestedTab, setActiveTab] = useState<"FINANCE" | "INSURANCE" | "PARTNERS">(defaultTab);
  const [extraTab, setExtraTab] = useState<"QUOTE_REVIEWS" | "APPLICATIONS" | null>(null);
  const activeTab = resolveFinanceInsuranceTab(requestedTab, {
    canManageFinance,
    canManageInsurance,
    canManagePartners,
    canDispatchReferrals,
    canRecordQuotes,
    canReviewQuotes,
    canLoadMetrics,
    defaultTab,
    ...fiPermsRest,
  });
  const effectiveTab: "FINANCE" | "INSURANCE" | "PARTNERS" | "QUOTE_REVIEWS" | "APPLICATIONS" =
    extraTab === "QUOTE_REVIEWS" && canReviewQuotes
      ? "QUOTE_REVIEWS"
      : extraTab === "APPLICATIONS" && canManagePartners
      ? "APPLICATIONS"
      : activeTab;
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState("");

  // Data
  const [metrics, setMetrics] = useState<FinanceInsuranceMetrics | null>(null);
  const [financeEnquiries, setFinanceEnquiries] = useState<VehicleFinanceEnquiry[]>([]);
  const [insuranceEnquiries, setInsuranceEnquiries] = useState<VehicleInsuranceEnquiry[]>([]);
  const [partners, setPartners] = useState<FinanceInsurancePartner[]>([]);
  const [partnerQuotes, setPartnerQuotes] = useState<PartnerQuoteSubmission[]>([]);
  const [partnerApplications, setPartnerApplications] = useState<PartnerApplication[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Modals
  const [showAssignModal, setShowAssignModal] = useState(false);
  const [showStatusModal, setShowStatusModal] = useState(false);
  const [showPartnerModal, setShowPartnerModal] = useState(false);
  const [showToggleModal, setShowToggleModal] = useState(false);
  const [showDetailModal, setShowDetailModal] = useState(false);
  const [detailLoading, setDetailLoading] = useState(false);

  // Phase 4 Partner Portal Staff Modals
  const [selectedQuoteReview, setSelectedQuoteReview] = useState<PartnerQuoteSubmission | null>(null);
  const [quoteReviewNotes, setQuoteReviewNotes] = useState("");
  const [quoteBuyerRemarks, setQuoteBuyerRemarks] = useState("");
  const [quoteReviewBusy, setQuoteReviewBusy] = useState(false);

  const [selectedAppReview, setSelectedAppReview] = useState<PartnerApplication | null>(null);
  const [appReviewNotes, setAppReviewNotes] = useState("");
  const [appSlaHours, setAppSlaHours] = useState("48");
  const [appEnablePortal, setAppEnablePortal] = useState(true);
  const [appReviewBusy, setAppReviewBusy] = useState(false);

  const [invitePartnerTarget, setInvitePartnerTarget] = useState<FinanceInsurancePartner | null>(null);
  const [inviteEmailInput, setInviteEmailInput] = useState("");
  const [inviteRoleInput, setInviteRoleInput] = useState<"OWNER" | "ADMIN" | "MEMBER" | "ANALYST">("OWNER");
  const [inviteEnablePortal, setInviteEnablePortal] = useState(true);
  const [inviteBusy, setInviteBusy] = useState(false);
  const [inviteResultToken, setInviteResultToken] = useState<string | null>(null);
  const [partnerInvites, setPartnerInvites] = useState<PartnerInviteRecord[]>([]);

  const [membersPartnerTarget, setMembersPartnerTarget] = useState<FinanceInsurancePartner | null>(null);
  const [partnerMembers, setPartnerMembers] = useState<PartnerTeamMember[]>([]);
  const [membersLoading, setMembersLoading] = useState(false);

  const detailDialogRef = useRef<HTMLDialogElement>(null);
  const detailBaseId = useId();
  const detailTitleId = `${detailBaseId}-detail-title`;

  // Selected entities
  const [selectedEnquiry, setSelectedEnquiry] = useState<VehicleFinanceEnquiry | VehicleInsuranceEnquiry | null>(null);
  const [selectedPartner, setSelectedPartner] = useState<FinanceInsurancePartner | null>(null);

  // Sync native top-layer <dialog> for Full Enquiry Details modal
  useEffect(() => {
    const dialog = detailDialogRef.current;
    if (!dialog) return;
    if (showDetailModal && selectedEnquiry) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  }, [showDetailModal, selectedEnquiry]);

  const closeDetailModal = () => {
    setShowDetailModal(false);
    setSelectedEnquiry(null);
    setDetailLoading(false);
  };

  const openEnquiryDetails = async (enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry) => {
    setSelectedEnquiry(enquiry);
    setShowDetailModal(true);
    setDetailLoading(true);
    try {
      const isFinance = "requested_loan_amount" in enquiry;
      const fresh = isFinance
        ? await api.financeInsurance.staff.getFinanceEnquiry(enquiry.id)
        : await api.financeInsurance.staff.getInsuranceEnquiry(enquiry.id);
      setSelectedEnquiry((curr) => (curr && curr.id === enquiry.id ? fresh : curr));
    } catch {
      // Keep already-loaded row snapshot open if background refresh fails
    } finally {
      setDetailLoading(false);
    }
  };

  // Form states for Partner Assignment
  const [assignPartnerId, setAssignPartnerId] = useState("");
  const [assignNotes, setAssignNotes] = useState("");
  const [assignLoading, setAssignLoading] = useState(false);
  const [eligiblePartners, setEligiblePartners] = useState<FinanceInsurancePartner[]>([]);
  const [eligibleCountry, setEligibleCountry] = useState<string>("");
  const [eligibleLoading, setEligibleLoading] = useState(false);
  const [assignError, setAssignError] = useState<string | null>(null);

  const openAssignModal = async (enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry) => {
    setSelectedEnquiry(enquiry);
    setAssignPartnerId(
      enquiry.assigned_partner?.is_active ? enquiry.assigned_partner.id : ""
    );
    setAssignNotes("");
    setAssignError(null);
    setEligiblePartners([]);
    setEligibleCountry("");
    setShowAssignModal(true);
    setEligibleLoading(true);
    try {
      const isFinance = "requested_loan_amount" in enquiry;
      const res = isFinance
        ? await api.financeInsurance.staff.getEligibleFinancePartners(enquiry.id)
        : await api.financeInsurance.staff.getEligibleInsurancePartners(enquiry.id);
      const list = Array.isArray(res.results) ? res.results : [];
      setEligiblePartners(list);
      setEligibleCountry(res.country || "");
      if (enquiry.assigned_partner && !list.some((p) => p.id === enquiry.assigned_partner?.id)) {
        setAssignPartnerId("");
      }
    } catch (err: unknown) {
      setAssignError(err instanceof Error ? err.message : "Failed to load eligible partners.");
    } finally {
      setEligibleLoading(false);
    }
  };

  // Form states for Status Update
  const [newStatus, setNewStatus] = useState<EnquiryStatus>("PARTNER_RESPONDED");
  const [statusQuoteApr, setStatusQuoteApr] = useState("");
  const [statusQuoteMonthly, setStatusQuoteMonthly] = useState("");
  const [statusQuoteRef, setStatusQuoteRef] = useState("");
  const [statusStaffNotes, setStatusStaffNotes] = useState("");
  const [statusBuyerRemarks, setStatusBuyerRemarks] = useState("");
  const [statusLoading, setStatusLoading] = useState(false);

  // Form states for Add/Edit Partner
  const [partnerForm, setPartnerForm] = useState<CreatePartnerPayload>({
    name: "",
    partner_type: "FINANCE",
    contact_name: "",
    contact_email: "",
    contact_phone: "",
    website: "",
    supported_countries: ["GB"],
    supported_products: ["Hire Purchase"],
    is_active: true,
    api_endpoint: "",
    notes: "",
  });
  const [partnerCountriesStr, setPartnerCountriesStr] = useState("GB, IN");
  const [partnerProductsStr, setPartnerProductsStr] = useState("HP, PCP, Comprehensive, GAP");
  const [partnerSubmitting, setPartnerSubmitting] = useState(false);
  const [partnerModalError, setPartnerModalError] = useState<string | null>(null);

  // Toggle status state
  const [toggleReason, setToggleReason] = useState("");
  const [toggleLoading, setToggleLoading] = useState(false);

  const loadAllData = useCallback(async () => {
    if (!user) return;
    setLoading(true);
    setError(null);
    try {
      const [mRes, finRes, insRes, pRes, qRes, appRes] = await Promise.all([
        canManageFinance || canManageInsurance
          ? api.financeInsurance.staff.getMetrics().catch(() => null)
          : Promise.resolve(null),
        canManageFinance
          ? api.financeInsurance.staff.listFinanceEnquiries({ status: statusFilter, search: searchQuery })
          : Promise.resolve({ results: [] as VehicleFinanceEnquiry[] }),
        canManageInsurance
          ? api.financeInsurance.staff.listInsuranceEnquiries({ status: statusFilter, search: searchQuery })
          : Promise.resolve({ results: [] as VehicleInsuranceEnquiry[] }),
        canManagePartners
          ? api.financeInsurance.staff.listPartners({ page_size: 100 })
          : Promise.resolve({ results: [] as FinanceInsurancePartner[] }),
        canReviewQuotes
          ? api.financeInsurance.staff.listQuotes().catch(() => ({ count: 0, results: [] as PartnerQuoteSubmission[] }))
          : Promise.resolve({ count: 0, results: [] as PartnerQuoteSubmission[] }),
        canManagePartners
          ? api.financeInsurance.staff.listPartnerApplications().catch(() => ({ count: 0, results: [] as PartnerApplication[] }))
          : Promise.resolve({ count: 0, results: [] as PartnerApplication[] }),
      ]);

      setMetrics(mRes);
      setFinanceEnquiries(finRes?.results || []);
      setInsuranceEnquiries(insRes?.results || []);
      setPartners(pRes?.results || []);
      setPartnerQuotes(qRes?.results || []);
      setPartnerApplications(appRes?.results || []);
    } catch (err: unknown) {
      console.error("Failed to load staff F&I control plane data", err);
      const msg = err instanceof Error ? err.message : "Failed to load management data.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [user, statusFilter, searchQuery, canManageFinance, canManageInsurance, canManagePartners, canReviewQuotes]);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        loadAllData();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadAllData]);

  // Partner Portal Staff Actions
  const handlePortalAccessControl = async (
    partner: FinanceInsurancePartner,
    action: "suspend" | "reactivate" | "enable_portal" | "disable_portal"
  ) => {
    try {
      setError(null);
      const res = await api.financeInsurance.staff.controlPartnerPortal(partner.id, { action });
      setPartners((prev) => prev.map((p) => (p.id === partner.id ? res.partner : p)));
      setSuccessMsg(`Updated portal control (${action.replace(/_/g, " ")}) for ${partner.name}.`);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to update partner portal control.");
    }
  };

  const openInviteModal = async (partner: FinanceInsurancePartner) => {
    setInvitePartnerTarget(partner);
    setInviteEmailInput(partner.contact_email || "");
    setInviteRoleInput("OWNER");
    setInviteEnablePortal(true);
    setInviteResultToken(null);
    setPartnerInvites([]);
    try {
      const res = await api.financeInsurance.staff.listPartnerInvites(partner.id);
      setPartnerInvites(res.results || []);
    } catch {
      // Ignore secondary list error
    }
  };

  const handleCreatePartnerInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!invitePartnerTarget || !inviteEmailInput.trim()) return;
    try {
      setInviteBusy(true);
      setError(null);
      const res = await api.financeInsurance.staff.createPartnerInvite(invitePartnerTarget.id, {
        invited_email: inviteEmailInput.trim(),
        intended_org_role: inviteRoleInput,
        enable_portal: inviteEnablePortal,
      });
      setInviteResultToken(res.invite_token || null);
      if (res.email_sent === false) {
        setError(res.message || "Invitation created, but email delivery failed.");
      } else {
        setSuccessMsg(res.message || "Partner invitation issued.");
      }
      const listRes = await api.financeInsurance.staff.listPartnerInvites(invitePartnerTarget.id);
      setPartnerInvites(listRes.results || []);
      await loadAllData();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to issue partner invite.");
    } finally {
      setInviteBusy(false);
    }
  };

  const handleRevokeStaffInvite = async (inviteId: string) => {
    if (!invitePartnerTarget) return;
    try {
      setInviteBusy(true);
      await api.financeInsurance.staff.revokePartnerInvite(inviteId);
      const listRes = await api.financeInsurance.staff.listPartnerInvites(invitePartnerTarget.id);
      setPartnerInvites(listRes.results || []);
      setSuccessMsg("Partner invitation revoked.");
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to revoke invitation.");
    } finally {
      setInviteBusy(false);
    }
  };

  const openMembersModal = async (partner: FinanceInsurancePartner) => {
    setMembersPartnerTarget(partner);
    setPartnerMembers([]);
    setMembersLoading(true);
    try {
      const res = await api.financeInsurance.staff.listPartnerMembers(partner.id);
      setPartnerMembers(res.results || []);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to load partner members.");
    } finally {
      setMembersLoading(false);
    }
  };

  const handleRevokePartnerMember = async (member: PartnerTeamMember) => {
    if (!membersPartnerTarget) return;
    try {
      setMembersLoading(true);
      await api.financeInsurance.staff.revokePartnerMember(
        membersPartnerTarget.id,
        member.user_id,
        "Revoked by DriverXtra F&I staff"
      );
      setSuccessMsg(`Revoked ${member.email} and invalidated sessions.`);
      const res = await api.financeInsurance.staff.listPartnerMembers(membersPartnerTarget.id);
      setPartnerMembers(res.results || []);
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to revoke member.");
    } finally {
      setMembersLoading(false);
    }
  };

  const handleApproveQuote = async () => {
    if (!selectedQuoteReview) return;
    try {
      setQuoteReviewBusy(true);
      setError(null);
      await api.financeInsurance.staff.approveQuote(selectedQuoteReview.id, {
        review_notes: quoteReviewNotes.trim(),
        buyer_visible_remarks: quoteBuyerRemarks.trim(),
      });
      setSelectedQuoteReview(null);
      setQuoteReviewNotes("");
      setQuoteBuyerRemarks("");
      setSuccessMsg("Quote approved and published to the buyer.");
      await loadAllData();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to approve quote.");
    } finally {
      setQuoteReviewBusy(false);
    }
  };

  const handleRejectQuote = async () => {
    if (!selectedQuoteReview) return;
    if (!quoteReviewNotes.trim()) {
      setError("Please provide review notes explaining the quote rejection.");
      return;
    }
    try {
      setQuoteReviewBusy(true);
      setError(null);
      await api.financeInsurance.staff.rejectQuote(selectedQuoteReview.id, quoteReviewNotes.trim());
      setSelectedQuoteReview(null);
      setQuoteReviewNotes("");
      setQuoteBuyerRemarks("");
      setSuccessMsg("Quote submission rejected.");
      await loadAllData();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to reject quote.");
    } finally {
      setQuoteReviewBusy(false);
    }
  };

  const handleApproveApplication = async () => {
    if (!selectedAppReview) return;
    try {
      setAppReviewBusy(true);
      setError(null);
      await api.financeInsurance.staff.approvePartnerApplication(selectedAppReview.id, {
        review_notes: appReviewNotes.trim(),
        sla_response_hours: Number(appSlaHours) || 48,
        enable_portal: appEnablePortal,
      });
      setSelectedAppReview(null);
      setAppReviewNotes("");
      setSuccessMsg("Partner application approved and organisation provisioned.");
      await loadAllData();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to approve partner application.");
    } finally {
      setAppReviewBusy(false);
    }
  };

  const handleRejectApplication = async () => {
    if (!selectedAppReview) return;
    if (!appReviewNotes.trim()) {
      setError("Please provide a rejection reason for the applicant.");
      return;
    }
    try {
      setAppReviewBusy(true);
      setError(null);
      await api.financeInsurance.staff.rejectPartnerApplication(selectedAppReview.id, appReviewNotes.trim());
      setSelectedAppReview(null);
      setAppReviewNotes("");
      setSuccessMsg("Partner application rejected.");
      await loadAllData();
    } catch (err: unknown) {
      setError(err instanceof ApiError ? err.message : "Failed to reject partner application.");
    } finally {
      setAppReviewBusy(false);
    }
  };

  // Handle Partner Assignment
  const handleAssignPartner = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedEnquiry || !assignPartnerId || assignLoading) return;

    setAssignLoading(true);
    setAssignError(null);
    setError(null);
    try {
      const isFinance = "requested_loan_amount" in selectedEnquiry;
      if (isFinance) {
        const res = await api.financeInsurance.staff.assignFinancePartner(selectedEnquiry.id, {
          partner_id: assignPartnerId,
          notes: assignNotes,
        });
        setFinanceEnquiries((prev) =>
          prev.map((item) => (item.id === selectedEnquiry.id ? res.enquiry : item))
        );
        setSuccessMsg(res.message);
      } else {
        const res = await api.financeInsurance.staff.assignInsurancePartner(selectedEnquiry.id, {
          partner_id: assignPartnerId,
          notes: assignNotes,
        });
        setInsuranceEnquiries((prev) =>
          prev.map((item) => (item.id === selectedEnquiry.id ? res.enquiry : item))
        );
        setSuccessMsg(res.message);
      }
      setShowAssignModal(false);
      setSelectedEnquiry(null);
      setAssignPartnerId("");
      setAssignNotes("");
    } catch (err: unknown) {
      console.error("Assignment failed", err);
      const msg = err instanceof Error ? err.message : "Failed to assign partner.";
      setAssignError(msg);
    } finally {
      setAssignLoading(false);
    }
  };

  // Handle Dispatch / Refer to Partner
  const handleReferToPartner = async (enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry) => {
    if (!enquiry.assigned_partner) {
      setError("Please assign a certified partner before referring.");
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const isFinance = "requested_loan_amount" in enquiry;
      if (isFinance) {
        const res = await api.financeInsurance.staff.referFinancePartner(enquiry.id, "Referral dispatched by staff.");
        setFinanceEnquiries((prev) =>
          prev.map((item) => (item.id === enquiry.id ? res.enquiry : item))
        );
        setSuccessMsg(res.message);
      } else {
        const res = await api.financeInsurance.staff.referInsurancePartner(enquiry.id, "Referral dispatched by staff.");
        setInsuranceEnquiries((prev) =>
          prev.map((item) => (item.id === enquiry.id ? res.enquiry : item))
        );
        setSuccessMsg(res.message);
      }
    } catch (err: unknown) {
      console.error("Referral failed", err);
      const msg = err instanceof Error ? err.message : "Failed to refer enquiry.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  // Handle Status & Quote Update
  const handleStatusUpdate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedEnquiry) return;

    setStatusLoading(true);
    setError(null);
    try {
      const quoteDetails: Record<string, string> = {};
      if (statusQuoteApr) quoteDetails.apr_percent = statusQuoteApr;
      if (statusQuoteMonthly) quoteDetails.monthly_payment = statusQuoteMonthly;
      if (statusQuoteRef) quoteDetails.partner_reference = statusQuoteRef;

      const isFinance = "requested_loan_amount" in selectedEnquiry;
      if (isFinance) {
        const res = await api.financeInsurance.staff.updateFinanceStatus(selectedEnquiry.id, {
          new_status: newStatus,
          partner_quote_details: Object.keys(quoteDetails).length > 0 ? quoteDetails : undefined,
          staff_internal_notes: statusStaffNotes,
          buyer_visible_remarks: statusBuyerRemarks,
        });
        setFinanceEnquiries((prev) =>
          prev.map((item) => (item.id === selectedEnquiry.id ? res.enquiry : item))
        );
        setSuccessMsg(res.message);
      } else {
        const res = await api.financeInsurance.staff.updateInsuranceStatus(selectedEnquiry.id, {
          new_status: newStatus,
          partner_quote_details: Object.keys(quoteDetails).length > 0 ? quoteDetails : undefined,
          staff_internal_notes: statusStaffNotes,
          buyer_visible_remarks: statusBuyerRemarks,
        });
        setInsuranceEnquiries((prev) =>
          prev.map((item) => (item.id === selectedEnquiry.id ? res.enquiry : item))
        );
        setSuccessMsg(res.message);
      }
      setShowStatusModal(false);
      setSelectedEnquiry(null);
      setStatusQuoteApr("");
      setStatusQuoteMonthly("");
      setStatusQuoteRef("");
      setStatusStaffNotes("");
      setStatusBuyerRemarks("");
    } catch (err: unknown) {
      console.error("Status update failed", err);
      const msg = err instanceof Error ? err.message : "Failed to update status.";
      setError(msg);
    } finally {
      setStatusLoading(false);
    }
  };

  // Handle Save / Add Partner
  const handlePartnerSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (partnerSubmitting) return;
    setPartnerSubmitting(true);
    setPartnerModalError(null);
    setError(null);

    const countries = partnerCountriesStr
      .split(",")
      .map((c) => c.trim().toUpperCase())
      .filter(Boolean);
    const products = partnerProductsStr
      .split(",")
      .map((p) => p.trim())
      .filter(Boolean);

    try {
      if (selectedPartner) {
        // Edit Partner
        const updated = await api.financeInsurance.staff.updatePartner(selectedPartner.id, {
          ...partnerForm,
          supported_countries: countries,
          supported_products: products,
        });
        setPartners((prev) => prev.map((p) => (p.id === selectedPartner.id ? updated : p)));
        setSuccessMsg(`Partner '${updated.name}' updated successfully.`);
      } else {
        // Create Partner
        const created = await api.financeInsurance.staff.createPartner({
          ...partnerForm,
          supported_countries: countries,
          supported_products: products,
        });
        setPartners((prev) => [created, ...prev]);
        setSuccessMsg(`Partner '${created.name}' onboarded successfully.`);
      }
      setShowPartnerModal(false);
      setSelectedPartner(null);
    } catch (err: unknown) {
      console.error("Partner save failed", err);
      const msg = err instanceof Error ? err.message : "Failed to save partner.";
      setPartnerModalError(msg);
    } finally {
      setPartnerSubmitting(false);
    }
  };

  // Handle Toggle Partner Active / Disabled Status
  const handleToggleStatus = async () => {
    if (!selectedPartner) return;
    setToggleLoading(true);
    setError(null);
    try {
      const res = await api.financeInsurance.staff.togglePartnerStatus(
        selectedPartner.id,
        !selectedPartner.is_active,
        toggleReason
      );
      setPartners((prev) =>
        prev.map((p) => (p.id === selectedPartner.id ? res.partner : p))
      );
      setFinanceEnquiries((prev) =>
        prev.map((enq) =>
          enq.assigned_partner?.id === res.partner.id
            ? { ...enq, assigned_partner: res.partner }
            : enq
        )
      );
      setInsuranceEnquiries((prev) =>
        prev.map((enq) =>
          enq.assigned_partner?.id === res.partner.id
            ? { ...enq, assigned_partner: res.partner }
            : enq
        )
      );
      setSuccessMsg(res.message);
      setShowToggleModal(false);
      setSelectedPartner(null);
      setToggleReason("");
    } catch (err: unknown) {
      console.error("Toggle failed", err);
      const msg = err instanceof Error ? err.message : "Failed to toggle partner status.";
      setError(msg);
    } finally {
      setToggleLoading(false);
    }
  };

  return (
    <div className="space-y-6 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
      {/* Header & KPI Summary */}
      <div className="bg-gradient-to-r from-slate-900 via-indigo-950 to-slate-900 rounded-2xl p-6 sm:p-8 text-white shadow-xl relative overflow-hidden">
        <div className="absolute inset-0 bg-grid-white/[0.05] bg-[size:20px_20px]" />
        <div className="relative z-10 flex flex-col md:flex-row md:items-center justify-between gap-6">
          <div className="space-y-2 max-w-2xl">
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-indigo-500/20 text-indigo-300 text-xs font-semibold tracking-wide border border-indigo-400/30">
              <Landmark className="w-3.5 h-3.5" />
              Administrative Operations & Partner Management
            </div>
            <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight">
              Finance & Insurance Control Plane
            </h1>
            <p className="text-slate-300 text-sm leading-relaxed">
              Review incoming vehicle finance and insurance enquiries, assign and dispatch referrals to certified underwriters, record APR offers, and manage partner network governance.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            {canManagePartners && (
            <button
              onClick={() => {
                setSelectedPartner(null);
                setPartnerModalError(null);
                setPartnerForm({
                  name: "",
                  partner_type: "FINANCE",
                  contact_name: "",
                  contact_email: "",
                  contact_phone: "",
                  website: "",
                  supported_countries: ["GB"],
                  supported_products: ["Hire Purchase"],
                  is_active: true,
                  api_endpoint: "",
                  notes: "",
                });
                setPartnerCountriesStr("GB, IN");
                setPartnerProductsStr("HP, PCP, Comprehensive, GAP");
                setShowPartnerModal(true);
              }}
              className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-medium text-sm transition-all duration-150 shadow-md cursor-pointer"
            >
              <Plus className="w-4 h-4" />
              Add Partner
            </button>
            )}
            <button
              onClick={loadAllData}
              disabled={loading}
              className="p-2.5 rounded-xl bg-white/10 hover:bg-white/20 text-white transition-all cursor-pointer"
              title="Refresh All"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin" : ""}`} />
            </button>
          </div>
        </div>

        {/* Metrics Grid */}
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3.5 mt-8 pt-6 border-t border-white/10 relative z-10">
          <div className="bg-white/5 rounded-xl p-3 border border-white/5">
            <p className="text-xs text-slate-400">Total Finance</p>
            <p className="text-2xl font-bold text-white mt-1">{metrics?.total_finance_enquiries ?? financeEnquiries.length}</p>
          </div>
          <div className="bg-white/5 rounded-xl p-3 border border-white/5">
            <p className="text-xs text-slate-400">Total Insurance</p>
            <p className="text-2xl font-bold text-white mt-1">{metrics?.total_insurance_enquiries ?? insuranceEnquiries.length}</p>
          </div>
          <div className="bg-white/5 rounded-xl p-3 border border-white/5">
            <p className="text-xs text-slate-400">Active Partners</p>
            <p className="text-2xl font-bold text-emerald-400 mt-1">{metrics?.active_partners_count ?? partners.filter((p) => p.is_active).length}</p>
          </div>
          <div className="bg-white/5 rounded-xl p-3 border border-white/5">
            <p className="text-xs text-slate-400">Pending Assignment</p>
            <p className="text-2xl font-bold text-amber-300 mt-1">
              {financeEnquiries.filter((e) => e.status === "SUBMITTED").length +
                insuranceEnquiries.filter((e) => e.status === "SUBMITTED").length}
            </p>
          </div>
          <div className="bg-white/5 rounded-xl p-3 border border-white/5">
            <p className="text-xs text-slate-400">Dispatched Referrals</p>
            <p className="text-2xl font-bold text-purple-300 mt-1">
              {financeEnquiries.filter((e) => e.status === "REFERRED").length +
                insuranceEnquiries.filter((e) => e.status === "REFERRED").length}
            </p>
          </div>
          <div className="bg-white/5 rounded-xl p-3 border border-white/5">
            <p className="text-xs text-slate-400">Recent Activity</p>
            <p className="text-2xl font-bold text-cyan-300 mt-1">{metrics?.recent_activity_count ?? 0}</p>
          </div>
        </div>

        {/* Separated Currency Breakdowns (Indicative Only - No Mixed Totals) */}
        {(() => {
          const finBuckets = formatSeparatedRequestedFinanceBuckets(metrics?.requested_finance_by_currency);
          const quoteBuckets = formatSeparatedIndicativeQuoteBuckets(metrics?.indicative_quotes_by_currency);
          if (finBuckets.length === 0 && quoteBuckets.length === 0) return null;
          return (
            <div className="mt-4 pt-4 border-t border-white/10 relative z-10 flex flex-wrap items-center justify-between gap-3 text-[11px]">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-slate-300 font-semibold">Indicative Volume by Currency:</span>
                {finBuckets.map((b) => (
                  <span
                    key={`fin-${b.currency}`}
                    className="px-2.5 py-1 rounded-lg bg-white/10 border border-white/10 text-white font-semibold"
                  >
                    {b.currency} Requested Finance ({b.enquiryCount}): {b.requestedLoanTotalFormatted}
                  </span>
                ))}
                {quoteBuckets.map((q) => (
                  <span
                    key={`qt-${q.currency}`}
                    className="px-2.5 py-1 rounded-lg bg-indigo-500/20 border border-indigo-400/30 text-indigo-100 font-semibold"
                  >
                    {q.currency} Quotes ({q.approvedQuoteCount}/{q.quoteCount} approved)
                  </span>
                ))}
              </div>
              <span className="text-slate-300">
                Indicative partner quotations only (no platform commission or settlement flow).
              </span>
            </div>
          );
        })()}
      </div>

      {/* Alerts */}
      {error && (
        <div className="flex items-start gap-3 p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          <AlertCircle className="w-5 h-5 flex-shrink-0 mt-0.5 text-rose-600" />
          <div className="flex-1">
            <p className="font-semibold">Error</p>
            <p className="mt-0.5 text-rose-700">{error}</p>
          </div>
          <button onClick={() => setError(null)} className="text-rose-500 hover:text-rose-700">
            <XCircle className="w-4 h-4" />
          </button>
        </div>
      )}

      {successMsg && (
        <div className="flex items-start gap-3 p-4 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-sm">
          <CheckCircle2 className="w-5 h-5 flex-shrink-0 mt-0.5 text-emerald-600" />
          <div className="flex-1">
            <p className="font-semibold">Success</p>
            <p className="mt-0.5 text-emerald-700">{successMsg}</p>
          </div>
          <button onClick={() => setSuccessMsg(null)} className="text-emerald-500 hover:text-emerald-700">
            <XCircle className="w-4 h-4" />
          </button>
        </div>
      )}

      {/* Tabs and Filtering Controls */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-200 pb-4">
        <div className="flex flex-wrap items-center gap-2 bg-slate-100 p-1 rounded-xl">
          {canManageFinance && (
          <button
            onClick={() => {
              setExtraTab(null);
              setActiveTab("FINANCE");
            }}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              effectiveTab === "FINANCE"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Landmark className="w-4 h-4 text-indigo-600" />
            Finance Applications ({financeEnquiries.length})
          </button>
          )}
          {canManageInsurance && (
          <button
            onClick={() => {
              setExtraTab(null);
              setActiveTab("INSURANCE");
            }}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              effectiveTab === "INSURANCE"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Shield className="w-4 h-4 text-cyan-600" />
            Insurance Enquiries ({insuranceEnquiries.length})
          </button>
          )}
          {canReviewQuotes && (
          <button
            onClick={() => setExtraTab("QUOTE_REVIEWS")}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              effectiveTab === "QUOTE_REVIEWS"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <FileText className="w-4 h-4 text-emerald-600" />
            Quote Reviews ({partnerQuotes.filter((q) => q.review_status === "PENDING_STAFF_REVIEW").length})
          </button>
          )}
          {canManagePartners && (
          <button
            onClick={() => {
              setExtraTab(null);
              setActiveTab("PARTNERS");
            }}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              effectiveTab === "PARTNERS"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Building className="w-4 h-4 text-amber-600" />
            Partner Directory ({partners.length})
          </button>
          )}
          {canManagePartners && (
          <button
            onClick={() => setExtraTab("APPLICATIONS")}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              effectiveTab === "APPLICATIONS"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <ShieldCheck className="w-4 h-4 text-purple-600" />
            Partner Applications ({partnerApplications.filter((a) => a.status === "PENDING_REVIEW").length})
          </button>
          )}
        </div>

        {(effectiveTab === "FINANCE" || effectiveTab === "INSURANCE") && (
          <div className="flex items-center gap-3">
            <div className="relative">
              <Search className="w-3.5 h-3.5 absolute left-3 top-2.5 text-slate-400" />
              <input
                type="text"
                placeholder="Search enquiry / buyer..."
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                className="text-xs pl-8 pr-3 py-1.5 border border-slate-300 rounded-lg bg-white text-slate-800 focus:outline-none focus:ring-2 focus:ring-indigo-500"
              />
            </div>
            <select
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value)}
              className="text-xs bg-white border border-slate-300 rounded-lg px-3 py-1.5 text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-500 font-medium"
            >
              <option value="ALL">All Statuses</option>
              <option value="SUBMITTED">Submitted</option>
              <option value="UNDER_REVIEW">Under Review</option>
              <option value="ASSIGNED">Assigned</option>
              <option value="REFERRED">Referred</option>
              <option value="PARTNER_RESPONDED">Quote Received</option>
              <option value="APPROVED">Approved</option>
              <option value="REJECTED">Rejected</option>
              <option value="COMPLETED">Completed</option>
              <option value="CANCELLED">Cancelled</option>
            </select>
          </div>
        )}
      </div>

      {/* Main Tab Content */}
      {loading ? (
        <div className="flex flex-col items-center justify-center py-20 text-slate-500 space-y-3">
          <RefreshCw className="w-8 h-8 animate-spin text-indigo-600" />
          <p className="text-sm font-medium">Loading control plane queue...</p>
        </div>
      ) : effectiveTab === "FINANCE" ? (
        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-bold uppercase tracking-wider">
                <tr>
                  <th className="py-3 px-4">Enquiry No.</th>
                  <th className="py-3 px-4">Buyer</th>
                  <th className="py-3 px-4">Vehicle Listing</th>
                  <th className="py-3 px-4">Loan Terms</th>
                  <th className="py-3 px-4">Assigned Partner</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {financeEnquiries.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-12 text-center text-slate-400">
                      No finance applications matching the selected criteria.
                    </td>
                  </tr>
                ) : (
                  financeEnquiries.map((enquiry) => {
                    const cfg = STATUS_CONFIG[enquiry.status] || STATUS_CONFIG.SUBMITTED;
                    const StatusIcon = cfg.icon;
                    return (
                      <tr key={enquiry.id} className="hover:bg-slate-50 transition-colors">
                        <td className="py-3 px-4 font-mono font-bold text-slate-900">
                          {enquiry.enquiry_number}
                          <span className="block font-normal text-slate-400 text-[10px] mt-0.5">
                            {new Date(enquiry.created_at).toLocaleDateString()}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-semibold text-slate-800 block">{enquiry.buyer_email}</span>
                          {enquiry.buyer_phone && (
                            <span className="text-slate-500 text-[11px] block">{enquiry.buyer_phone}</span>
                          )}
                        </td>
                        <td className="py-3 px-4 max-w-xs">
                          <span className="font-medium text-slate-900 block truncate">
                            {enquiry.listing?.title}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            Asking: {getListingPriceDisplay(enquiry)}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-bold text-indigo-700 block">
                            {formatCurrencyValue(enquiry.requested_loan_amount, getEnquiryCurrency(enquiry))}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            {enquiry.loan_tenure_months} mo · DP:{" "}
                            {formatCurrencyValue(enquiry.down_payment_amount, getEnquiryCurrency(enquiry))}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          {getPartnerDisplayName(enquiry) ? (
                            <div className="space-y-1">
                              <span
                                className={`inline-flex items-center gap-1 font-semibold px-2 py-0.5 rounded-md border ${
                                  enquiry.assigned_partner?.is_active === false
                                    ? "text-rose-900 bg-rose-50 border-rose-200"
                                    : "text-indigo-900 bg-indigo-50 border-indigo-200"
                                }`}
                              >
                                <Landmark
                                  className={`w-3 h-3 ${
                                    enquiry.assigned_partner?.is_active === false ? "text-rose-600" : "text-indigo-600"
                                  }`}
                                />
                                {getPartnerDisplayName(enquiry)}
                              </span>
                              {enquiry.assigned_partner?.is_active === false && (
                                <span className="block text-[10px] font-bold text-rose-600">
                                  Disabled — Reassign Required
                                </span>
                              )}
                            </div>
                          ) : (
                            <span className="text-slate-400 italic">Unassigned</span>
                          )}
                        </td>
                        <td className="py-3 px-4">
                          <span
                            className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full font-semibold border ${cfg.bg} ${cfg.text} ${cfg.border}`}
                          >
                            <StatusIcon className="w-3 h-3" />
                            {cfg.label}
                          </span>
                        </td>
                        <td className="py-3 px-4 text-right space-x-1.5 whitespace-nowrap">
                          {/* Assign / Reassign action */}
                          {canDispatchReferrals && (
                          <button
                            type="button"
                            onClick={() => openAssignModal(enquiry)}
                            className={`px-2.5 py-1 rounded-lg border font-semibold cursor-pointer ${
                              enquiry.assigned_partner?.is_active === false
                                ? "border-rose-300 bg-rose-50 hover:bg-rose-100 text-rose-800"
                                : "border-slate-200 hover:bg-slate-100 text-slate-700"
                            }`}
                          >
                            {enquiry.assigned_partner ? "Reassign" : "Assign"}
                          </button>
                          )}

                          {/* Dispatch action (only when assigned partner is active and status is ASSIGNED) */}
                          {canDispatchReferrals &&
                            enquiry.assigned_partner &&
                            enquiry.assigned_partner.is_active &&
                            enquiry.status === "ASSIGNED" && (
                              <button
                                type="button"
                                onClick={() => handleReferToPartner(enquiry)}
                                className="px-2.5 py-1 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-semibold cursor-pointer"
                              >
                                Dispatch
                              </button>
                            )}

                          {/* Status & Quote update */}
                          {canRecordQuotes && (
                          <button
                            onClick={() => {
                              setSelectedEnquiry(enquiry);
                              setNewStatus(enquiry.status);
                              setStatusStaffNotes(enquiry.staff_internal_notes || "");
                              setStatusBuyerRemarks(enquiry.buyer_visible_remarks || "");
                              setShowStatusModal(true);
                            }}
                            className="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer"
                          >
                            Update
                          </button>
                          )}

                          {/* Details */}
                          <button
                            type="button"
                            onClick={() => openEnquiryDetails(enquiry)}
                            className="px-2 py-1 rounded-lg hover:bg-slate-100 text-slate-500 font-medium cursor-pointer"
                          >
                            Details
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : effectiveTab === "INSURANCE" ? (
        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-bold uppercase tracking-wider">
                <tr>
                  <th className="py-3 px-4">Enquiry No.</th>
                  <th className="py-3 px-4">Buyer</th>
                  <th className="py-3 px-4">Vehicle Listing</th>
                  <th className="py-3 px-4">Coverage & Usage</th>
                  <th className="py-3 px-4">Assigned Underwriter</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {insuranceEnquiries.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-12 text-center text-slate-400">
                      No insurance quote requests matching the selected criteria.
                    </td>
                  </tr>
                ) : (
                  insuranceEnquiries.map((enquiry) => {
                    const cfg = STATUS_CONFIG[enquiry.status] || STATUS_CONFIG.SUBMITTED;
                    const StatusIcon = cfg.icon;
                    return (
                      <tr key={enquiry.id} className="hover:bg-slate-50 transition-colors">
                        <td className="py-3 px-4 font-mono font-bold text-slate-900">
                          {enquiry.enquiry_number}
                          <span className="block font-normal text-slate-400 text-[10px] mt-0.5">
                            {new Date(enquiry.created_at).toLocaleDateString()}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-semibold text-slate-800 block">{enquiry.buyer_email}</span>
                          {enquiry.buyer_phone && (
                            <span className="text-slate-500 text-[11px] block">{enquiry.buyer_phone}</span>
                          )}
                        </td>
                        <td className="py-3 px-4 max-w-xs">
                          <span className="font-medium text-slate-900 block truncate">
                            {enquiry.listing?.title || "Vehicle Listing"}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            {[enquiry.listing?.year, enquiry.listing?.make_name || enquiry.listing?.make?.name, enquiry.listing?.model]
                              .filter(Boolean)
                              .join(" · ") || "Vehicle specifications unavailable"}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-bold text-cyan-800 block">
                            {enquiry.insurance_type_display || enquiry.insurance_type}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            {formatEnquiryAnnualDistance(
                              enquiry.estimated_annual_mileage,
                              resolveEnquiryCurrency(enquiry),
                              resolveEnquiryCountry(enquiry)
                            )}
                            /yr · {enquiry.vehicle_usage_display || enquiry.vehicle_usage}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          {getPartnerDisplayName(enquiry) ? (
                            <div className="space-y-1">
                              <span
                                className={`inline-flex items-center gap-1 font-semibold px-2 py-0.5 rounded-md border ${
                                  enquiry.assigned_partner?.is_active === false
                                    ? "text-rose-900 bg-rose-50 border-rose-200"
                                    : "text-cyan-900 bg-cyan-50 border-cyan-200"
                                }`}
                              >
                                <Shield
                                  className={`w-3 h-3 ${
                                    enquiry.assigned_partner?.is_active === false ? "text-rose-600" : "text-cyan-600"
                                  }`}
                                />
                                {getPartnerDisplayName(enquiry)}
                              </span>
                              {enquiry.assigned_partner?.is_active === false && (
                                <span className="block text-[10px] font-bold text-rose-600">
                                  Disabled — Reassign Required
                                </span>
                              )}
                            </div>
                          ) : (
                            <span className="text-slate-400 italic">Unassigned</span>
                          )}
                        </td>
                        <td className="py-3 px-4">
                          <span
                            className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full font-semibold border ${cfg.bg} ${cfg.text} ${cfg.border}`}
                          >
                            <StatusIcon className="w-3 h-3" />
                            {cfg.label}
                          </span>
                        </td>
                        <td className="py-3 px-4 text-right space-x-1.5 whitespace-nowrap">
                          {/* Assign / Reassign action */}
                          {canDispatchReferrals && (
                          <button
                            type="button"
                            onClick={() => openAssignModal(enquiry)}
                            className={`px-2.5 py-1 rounded-lg border font-semibold cursor-pointer ${
                              enquiry.assigned_partner?.is_active === false
                                ? "border-rose-300 bg-rose-50 hover:bg-rose-100 text-rose-800"
                                : "border-slate-200 hover:bg-slate-100 text-slate-700"
                            }`}
                          >
                            {enquiry.assigned_partner ? "Reassign" : "Assign"}
                          </button>
                          )}

                          {/* Refer action (only when assigned partner is active and status is ASSIGNED) */}
                          {canDispatchReferrals &&
                            enquiry.assigned_partner &&
                            enquiry.assigned_partner.is_active &&
                            enquiry.status === "ASSIGNED" && (
                              <button
                                type="button"
                                onClick={() => handleReferToPartner(enquiry)}
                                className="px-2.5 py-1 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-semibold cursor-pointer"
                              >
                                Dispatch
                              </button>
                            )}

                          {/* Status & Quote update */}
                          {canRecordQuotes && (
                          <button
                            onClick={() => {
                              setSelectedEnquiry(enquiry);
                              setNewStatus(enquiry.status);
                              setStatusStaffNotes(enquiry.staff_internal_notes || "");
                              setStatusBuyerRemarks(enquiry.buyer_visible_remarks || "");
                              setShowStatusModal(true);
                            }}
                            className="px-2.5 py-1 rounded-lg bg-cyan-600 hover:bg-cyan-700 text-white font-semibold cursor-pointer"
                          >
                            Update
                          </button>
                          )}

                          {/* Details */}
                          <button
                            type="button"
                            onClick={() => openEnquiryDetails(enquiry)}
                            className="px-2 py-1 rounded-lg hover:bg-slate-100 text-slate-500 font-medium cursor-pointer"
                          >
                            Details
                          </button>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : effectiveTab === "PARTNERS" ? (
        /* PARTNER DIRECTORY TAB */
        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-bold uppercase tracking-wider">
                <tr>
                  <th className="py-3 px-4">Partner Name</th>
                  <th className="py-3 px-4">Category</th>
                  <th className="py-3 px-4">Contact Person</th>
                  <th className="py-3 px-4">Supported Countries</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {partners.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-12 text-center text-slate-400">
                      No partners onboarded yet. Click &apos;Add Partner&apos; to register referral underwriters.
                    </td>
                  </tr>
                ) : (
                  partners.map((partner) => (
                    <tr key={partner.id} className="hover:bg-slate-50 transition-colors">
                      <td className="py-3 px-4">
                        <span className="font-bold text-slate-900 block">{partner.name}</span>
                        {partner.website && (
                          <a
                            href={partner.website}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="text-indigo-600 hover:underline text-[11px] inline-flex items-center gap-1 mt-0.5"
                          >
                            {partner.website}
                            <ExternalLink className="w-3 h-3" />
                          </a>
                        )}
                      </td>
                      <td className="py-3 px-4">
                        <span
                          className={`inline-flex items-center px-2 py-0.5 rounded text-[11px] font-bold ${
                            partner.partner_type === "FINANCE"
                              ? "bg-indigo-50 text-indigo-700"
                              : partner.partner_type === "INSURANCE"
                              ? "bg-cyan-50 text-cyan-700"
                              : "bg-purple-50 text-purple-700"
                          }`}
                        >
                          {partner.partner_type_display || partner.partner_type}
                        </span>
                      </td>
                      <td className="py-3 px-4">
                        <span className="font-medium text-slate-800 block">{partner.contact_name}</span>
                        <span className="text-slate-500 text-[11px] block">{partner.contact_email}</span>
                      </td>
                      <td className="py-3 px-4">
                        <span className="font-mono text-slate-700 font-semibold">
                          {partner.supported_countries?.join(", ") || "All"}
                        </span>
                      </td>
                      <td className="py-3 px-4">
                        <span
                          className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full font-semibold border ${
                            partner.is_active
                              ? "bg-emerald-50 text-emerald-800 border-emerald-200"
                              : "bg-slate-100 text-slate-600 border-slate-300"
                          }`}
                        >
                          {partner.is_active ? <CheckCircle2 className="w-3 h-3" /> : <Ban className="w-3 h-3" />}
                          {partner.is_active ? "Active" : "Disabled"}
                        </span>
                      </td>
                      <td className="py-3 px-4 text-right space-x-1.5 whitespace-nowrap">
                        <button
                          onClick={() => {
                            setSelectedPartner(partner);
                            setPartnerModalError(null);
                            setPartnerForm({
                              name: partner.name,
                              partner_type: partner.partner_type,
                              contact_name: partner.contact_name,
                              contact_email: partner.contact_email,
                              contact_phone: partner.contact_phone || "",
                              website: partner.website || "",
                              supported_countries: partner.supported_countries || ["GB"],
                              supported_products: partner.supported_products || [],
                              is_active: partner.is_active,
                              api_endpoint: partner.api_endpoint || "",
                              notes: partner.notes || "",
                            });
                            setPartnerCountriesStr(partner.supported_countries?.join(", ") || "");
                            setPartnerProductsStr(partner.supported_products?.join(", ") || "");
                            setShowPartnerModal(true);
                          }}
                          className="px-2.5 py-1 rounded-lg border border-slate-200 hover:bg-slate-100 text-slate-700 font-semibold cursor-pointer"
                        >
                          Edit
                        </button>

                        <button
                          onClick={() => {
                            setSelectedPartner(partner);
                            setToggleReason("");
                            setShowToggleModal(true);
                          }}
                          className={`px-2.5 py-1 rounded-lg font-semibold cursor-pointer ${
                            partner.is_active
                              ? "text-rose-700 hover:bg-rose-50 border border-rose-200"
                              : "text-emerald-700 hover:bg-emerald-50 border border-emerald-200"
                          }`}
                        >
                          {partner.is_active ? "Disable" : "Enable"}
                        </button>

                        <button
                          type="button"
                          onClick={() => openInviteModal(partner)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-indigo-200 text-indigo-700 hover:bg-indigo-50 font-semibold cursor-pointer"
                        >
                          <UserPlus className="w-3 h-3" /> Invite
                        </button>

                        <button
                          type="button"
                          onClick={() => openMembersModal(partner)}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 text-slate-700 hover:bg-slate-100 font-semibold cursor-pointer"
                        >
                          <Users className="w-3 h-3" /> Members
                        </button>

                        <button
                          type="button"
                          onClick={() =>
                            handlePortalAccessControl(
                              partner,
                              partner.portal_enabled ? "disable_portal" : "enable_portal"
                            )
                          }
                          className={`px-2.5 py-1 rounded-lg border font-semibold cursor-pointer ${
                            partner.portal_enabled
                              ? "border-amber-200 text-amber-800 hover:bg-amber-50"
                              : "border-emerald-200 text-emerald-700 hover:bg-emerald-50"
                          }`}
                        >
                          {partner.portal_enabled ? "Portal On" : "Portal Off"}
                        </button>

                        <button
                          type="button"
                          onClick={() =>
                            handlePortalAccessControl(
                              partner,
                              partner.approval_status === "SUSPENDED" ? "reactivate" : "suspend"
                            )
                          }
                          className={`px-2.5 py-1 rounded-lg border font-semibold cursor-pointer ${
                            partner.approval_status === "SUSPENDED"
                              ? "border-emerald-200 text-emerald-700 hover:bg-emerald-50"
                              : "border-rose-200 text-rose-700 hover:bg-rose-50"
                          }`}
                        >
                          {partner.approval_status === "SUSPENDED" ? "Reactivate" : "Suspend"}
                        </button>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : effectiveTab === "QUOTE_REVIEWS" ? (
        /* PARTNER QUOTE SUBMISSIONS REVIEW QUEUE */
        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-bold uppercase tracking-wider">
                <tr>
                  <th className="py-3 px-4">Enquiry</th>
                  <th className="py-3 px-4">Partner</th>
                  <th className="py-3 px-4">Quote Summary</th>
                  <th className="py-3 px-4">Valid Until</th>
                  <th className="py-3 px-4">Review Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {partnerQuotes.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-12 text-center text-slate-400">
                      No partner-submitted quotes in queue.
                    </td>
                  </tr>
                ) : (
                  partnerQuotes.map((q) => (
                    <tr key={q.id} className="hover:bg-slate-50">
                      <td className="py-3 px-4">
                        <div className="font-mono font-bold text-slate-900">{q.enquiry_number}</div>
                        <div className="text-[11px] text-slate-500">{q.enquiry_type} · v{q.version}</div>
                      </td>
                      <td className="py-3 px-4 font-semibold text-slate-800">{q.partner_name}</td>
                      <td className="py-3 px-4 text-slate-700">
                        <div>{formatPartnerQuoteOneLiner(q)}</div>
                        <div className="text-[10px] text-slate-500 mt-0.5">
                          {getFIQuoteTaxNote(q.currency, q.country)}
                        </div>
                      </td>
                      <td className="py-3 px-4 font-mono text-slate-600">{q.valid_until}</td>
                      <td className="py-3 px-4">
                        <span className="px-2.5 py-0.5 rounded-full border text-[11px] font-bold bg-slate-50 border-slate-200 text-slate-800">
                          {q.review_status.replace(/_/g, " ")}
                        </span>
                      </td>
                      <td className="py-3 px-4 text-right">
                        {q.review_status === "PENDING_STAFF_REVIEW" ? (
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedQuoteReview(q);
                              setQuoteReviewNotes("");
                              setQuoteBuyerRemarks("");
                            }}
                            className="px-3 py-1 rounded-lg bg-slate-900 hover:bg-slate-800 text-white font-semibold cursor-pointer"
                          >
                            Review &amp; Publish
                          </button>
                        ) : (
                          <span className="text-[11px] text-slate-400">
                            {q.reviewed_by_email ? `By ${q.reviewed_by_email}` : "Reviewed"}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        /* PARTNER APPLICATIONS REVIEW QUEUE */
        <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-sm">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-slate-50 border-b border-slate-200 text-slate-600 font-bold uppercase tracking-wider">
                <tr>
                  <th className="py-3 px-4">Company</th>
                  <th className="py-3 px-4">Type &amp; License</th>
                  <th className="py-3 px-4">Applicant</th>
                  <th className="py-3 px-4">Markets</th>
                  <th className="py-3 px-4">Status</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {partnerApplications.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="py-12 text-center text-slate-400">
                      No partner onboarding applications submitted yet.
                    </td>
                  </tr>
                ) : (
                  partnerApplications.map((app) => (
                    <tr key={app.id} className="hover:bg-slate-50">
                      <td className="py-3 px-4">
                        <div className="font-bold text-slate-900">{app.company_name}</div>
                        <div className="text-[11px] text-slate-500">Reg: {app.company_registration_number}</div>
                      </td>
                      <td className="py-3 px-4">
                        <div className="font-semibold text-slate-800">{app.partner_type}</div>
                        <div className="text-[11px] text-slate-500">{app.regulator_license_number || "No license provided"}</div>
                      </td>
                      <td className="py-3 px-4">
                        <div className="font-medium text-slate-800">{app.contact_name}</div>
                        <div className="text-[11px] text-slate-500">{app.applicant_email}</div>
                      </td>
                      <td className="py-3 px-4 font-mono text-slate-600">
                        {app.supported_countries?.join(", ") || "—"}
                      </td>
                      <td className="py-3 px-4">
                        <span className="px-2.5 py-0.5 rounded-full border text-[11px] font-bold bg-slate-50 border-slate-200 text-slate-800">
                          {app.status.replace(/_/g, " ")}
                        </span>
                      </td>
                      <td className="py-3 px-4 text-right">
                        {app.status === "PENDING_REVIEW" ? (
                          <button
                            type="button"
                            onClick={() => {
                              setSelectedAppReview(app);
                              setAppReviewNotes("");
                              setAppSlaHours("48");
                              setAppEnablePortal(true);
                            }}
                            className="px-3 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-700 text-white font-semibold cursor-pointer"
                          >
                            Review Application
                          </button>
                        ) : (
                          <span className="text-[11px] text-slate-400">
                            {app.reviewed_by_email ? `Reviewed by ${app.reviewed_by_email}` : "Processed"}
                          </span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: Assign Partner */}
      {/* ========================================================================= */}
      {showAssignModal && selectedEnquiry && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2 text-indigo-700 font-bold text-base">
                <Landmark className="w-5 h-5" />
                {selectedEnquiry.assigned_partner ? "Reassign Certified Referral Partner" : "Assign Certified Referral Partner"}
              </div>
              <button
                type="button"
                onClick={() => setShowAssignModal(false)}
                className="text-slate-400 hover:text-slate-600 cursor-pointer"
              >
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            {assignError && (
              <div role="alert" className="flex items-start gap-2 p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs">
                <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                <span className="font-semibold">{assignError}</span>
              </div>
            )}

            <form onSubmit={handleAssignPartner} className="space-y-4">
              <div className="p-3 bg-slate-50 rounded-xl border border-slate-200 text-xs space-y-0.5">
                <span className="text-slate-500 block">Target Enquiry:</span>
                <span className="font-bold text-slate-900 block font-mono">{selectedEnquiry.enquiry_number}</span>
                <span className="text-slate-600 block">Vehicle: {selectedEnquiry.listing?.title}</span>
                <span className="text-slate-500 block">
                  Region:{" "}
                  <strong>
                    {eligibleCountry || resolveEnquiryCountry(selectedEnquiry) || "Unspecified"}
                  </strong>
                  {" · "}
                  Category: <strong>{"requested_loan_amount" in selectedEnquiry ? "Finance" : "Insurance"}</strong>
                </span>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Select Partner <span className="text-rose-500">*</span>
                </label>
                <select
                  value={assignPartnerId}
                  onChange={(e) => {
                    setAssignPartnerId(e.target.value);
                    setAssignError(null);
                  }}
                  required
                  disabled={eligibleLoading}
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2.5 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500 disabled:bg-slate-100"
                >
                  <option value="">
                    {eligibleLoading ? "Loading compatible partners..." : "-- Choose active compatible partner --"}
                  </option>
                  {eligiblePartners.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.partner_type_display || p.partner_type} ·{" "}
                      {p.supported_countries?.length ? p.supported_countries.join(", ") : "All Regions"})
                    </option>
                  ))}
                </select>

                {!eligibleLoading && eligiblePartners.length === 0 && (
                  <div className="mt-2 p-3 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs space-y-1.5">
                    <p className="font-semibold">
                      {partners.length === 0
                        ? "No partners have been registered in the Partner Directory yet."
                        : `No active compatible partners match this ${
                            "requested_loan_amount" in selectedEnquiry ? "Finance" : "Insurance"
                          } enquiry (${eligibleCountry || resolveEnquiryCountry(selectedEnquiry) || "Unspecified"}).`}
                    </p>
                    <p className="text-[11px] text-amber-800">
                      Only active partners matching the enquiry category, destination country, and supported products can be assigned.
                    </p>
                    {canManagePartners && (
                    <button
                      type="button"
                      onClick={() => {
                        setShowAssignModal(false);
                        setActiveTab("PARTNERS");
                      }}
                      className="text-xs font-bold text-indigo-700 hover:underline cursor-pointer"
                    >
                      Open Partner Directory →
                    </button>
                    )}
                  </div>
                )}
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Staff Internal Assignment Notes
                </label>
                <textarea
                  rows={2}
                  value={assignNotes}
                  onChange={(e) => setAssignNotes(e.target.value)}
                  placeholder="e.g. Assigned to tier-1 underwriter based on customer credit band..."
                  className="w-full text-sm border border-slate-300 rounded-xl p-2.5 text-slate-800 focus:ring-2 focus:ring-indigo-500"
                />
              </div>

              <div className="flex items-center justify-end gap-3 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => setShowAssignModal(false)}
                  className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={assignLoading || eligibleLoading || !assignPartnerId}
                  className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
                >
                  {assignLoading && <RefreshCw className="w-4 h-4 animate-spin" />}
                  Save Assignment
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: Update Status & Record Partner Quote */}
      {/* ========================================================================= */}
      {showStatusModal && selectedEnquiry && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2 text-indigo-700 font-bold text-base">
                <SlidersHorizontal className="w-5 h-5" />
                Update Status & Record Decision
              </div>
              <button onClick={() => setShowStatusModal(false)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleStatusUpdate} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Enquiry Status <span className="text-rose-500">*</span>
                </label>
                <select
                  value={newStatus}
                  onChange={(e) => setNewStatus(e.target.value as EnquiryStatus)}
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500"
                >
                  <option value="UNDER_REVIEW">UNDER REVIEW</option>
                  <option value="PARTNER_RESPONDED">PARTNER RESPONDED (Quote Received)</option>
                  <option value="IN_PROGRESS">IN PROGRESS</option>
                  <option value="APPROVED">APPROVED (Offer Accepted)</option>
                  <option value="REJECTED">REJECTED (Declined)</option>
                  <option value="COMPLETED">COMPLETED (Policy / Loan Executed)</option>
                  <option value="CANCELLED">CANCELLED</option>
                </select>
              </div>

              {/* Quote details inputs */}
              <div className="p-3.5 bg-slate-50 rounded-xl border border-slate-200 space-y-3">
                <span className="text-xs font-bold text-slate-800 block">Partner Quote / Terms Details</span>
                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[11px] font-semibold text-slate-600 mb-1">APR / Premium Rate</label>
                    <input
                      type="text"
                      placeholder={getFIRegionalPlaceholders(getEnquiryCurrency(selectedEnquiry)).aprOrPremiumExample}
                      value={statusQuoteApr}
                      onChange={(e) => setStatusQuoteApr(e.target.value)}
                      className="w-full text-xs border border-slate-300 rounded-lg p-2 text-slate-800"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] font-semibold text-slate-600 mb-1">Monthly Payment</label>
                    <input
                      type="text"
                      placeholder={getFIRegionalPlaceholders(getEnquiryCurrency(selectedEnquiry)).monthlyExample}
                      value={statusQuoteMonthly}
                      onChange={(e) => setStatusQuoteMonthly(e.target.value)}
                      className="w-full text-xs border border-slate-300 rounded-lg p-2 text-slate-800"
                    />
                  </div>
                </div>
                <div>
                  <label className="block text-[11px] font-semibold text-slate-600 mb-1">Partner Quote Ref #</label>
                  <input
                    type="text"
                    placeholder="e.g. QUOTE-2026-X88"
                    value={statusQuoteRef}
                    onChange={(e) => setStatusQuoteRef(e.target.value)}
                    className="w-full text-xs border border-slate-300 rounded-lg p-2 text-slate-800"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Buyer-Visible Remarks (Customer will see this)
                </label>
                <textarea
                  rows={2}
                  value={statusBuyerRemarks}
                  onChange={(e) => setStatusBuyerRemarks(e.target.value)}
                  placeholder="e.g. Partner offered 7.9% indicative APR. Reference QUOTE-X88."
                  className="w-full text-sm border border-slate-300 rounded-xl p-2.5 text-slate-800 focus:ring-2 focus:ring-indigo-500"
                />
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Internal Staff Notes (Confidential - Strictly Hidden from Buyer)
                </label>
                <textarea
                  rows={2}
                  value={statusStaffNotes}
                  onChange={(e) => setStatusStaffNotes(e.target.value)}
                  placeholder="e.g. Verified customer proof of income and identity via partner portal..."
                  className="w-full text-sm border border-slate-300 rounded-xl p-2.5 text-slate-800 focus:ring-2 focus:ring-indigo-500 bg-amber-50/40"
                />
              </div>

              <div className="flex items-center justify-end gap-3 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => setShowStatusModal(false)}
                  className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={statusLoading}
                  className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
                >
                  {statusLoading && <RefreshCw className="w-4 h-4 animate-spin" />}
                  Save Decision
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: Add or Edit Partner */}
      {/* ========================================================================= */}
      {showPartnerModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2 text-indigo-700 font-bold text-base">
                <Building className="w-5 h-5" />
                {selectedPartner ? "Edit Partner Profile" : "Register Referral Partner"}
              </div>
              <button
                type="button"
                onClick={() => setShowPartnerModal(false)}
                className="text-slate-400 hover:text-slate-600 cursor-pointer"
              >
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            {partnerModalError && (
              <div role="alert" className="flex items-start gap-2 p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs">
                <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                <span className="font-semibold">{partnerModalError}</span>
              </div>
            )}

            <form onSubmit={handlePartnerSubmit} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Partner / Company Name <span className="text-rose-500">*</span>
                </label>
                <input
                  type="text"
                  required
                  value={partnerForm.name}
                  onChange={(e) => setPartnerForm({ ...partnerForm, name: e.target.value })}
                  placeholder="e.g. Apex Auto Finance Ltd"
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Partner Category <span className="text-rose-500">*</span>
                  </label>
                  <select
                    value={partnerForm.partner_type}
                    onChange={(e) =>
                      setPartnerForm({ ...partnerForm, partner_type: e.target.value as FinanceInsurancePartnerType })
                    }
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800"
                  >
                    <option value="FINANCE">Finance Provider</option>
                    <option value="INSURANCE">Insurance Underwriter</option>
                    <option value="BOTH">Both (Finance & Insurance)</option>
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">Contact Name</label>
                  <input
                    type="text"
                    required
                    value={partnerForm.contact_name}
                    onChange={(e) => setPartnerForm({ ...partnerForm, contact_name: e.target.value })}
                    placeholder="e.g. John Doe"
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">Contact Email</label>
                  <input
                    type="email"
                    required
                    value={partnerForm.contact_email}
                    onChange={(e) => setPartnerForm({ ...partnerForm, contact_email: e.target.value })}
                    placeholder="partner@example.com"
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800"
                  />
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">Contact Phone</label>
                  <input
                    type="tel"
                    value={partnerForm.contact_phone}
                    onChange={(e) => setPartnerForm({ ...partnerForm, contact_phone: e.target.value })}
                    placeholder={getFIRegionalPlaceholders(partnerCountriesStr.includes("IN") && !partnerCountriesStr.includes("GB") ? "IN" : "").phonePlaceholder}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">Website URL</label>
                <input
                  type="url"
                  value={partnerForm.website}
                  onChange={(e) => setPartnerForm({ ...partnerForm, website: e.target.value })}
                  placeholder="https://apexfinance.example.com"
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800"
                />
              </div>

              <div className="grid grid-cols-2 gap-3">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Supported Countries (comma separated)
                  </label>
                  <input
                    type="text"
                    value={partnerCountriesStr}
                    onChange={(e) => setPartnerCountriesStr(e.target.value)}
                    placeholder="GB, IN"
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 font-mono"
                  />
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Supported Products (comma separated)
                  </label>
                  <input
                    type="text"
                    value={partnerProductsStr}
                    onChange={(e) => setPartnerProductsStr(e.target.value)}
                    placeholder="HP, PCP, Comprehensive, GAP"
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">Internal Notes</label>
                <textarea
                  rows={2}
                  value={partnerForm.notes}
                  onChange={(e) => setPartnerForm({ ...partnerForm, notes: e.target.value })}
                  placeholder="Compliance SLA, accredited broker license info..."
                  className="w-full text-sm border border-slate-300 rounded-xl p-2 text-slate-800"
                />
              </div>

              <div className="flex items-center justify-end gap-3 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => setShowPartnerModal(false)}
                  className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={partnerSubmitting}
                  className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
                >
                  {partnerSubmitting && <RefreshCw className="w-4 h-4 animate-spin" />}
                  Save Partner
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: Toggle Partner Status (Enable / Disable) */}
      {/* ========================================================================= */}
      {showToggleModal && selectedPartner && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-md w-full p-6 shadow-2xl space-y-4">
            <div className="flex items-center gap-3 font-bold text-lg text-slate-800">
              {selectedPartner.is_active ? (
                <Ban className="w-6 h-6 text-rose-600" />
              ) : (
                <CheckCircle2 className="w-6 h-6 text-emerald-600" />
              )}
              {selectedPartner.is_active ? "Disable Partner" : "Enable Partner"}
            </div>

            <p className="text-sm text-slate-600">
              Are you sure you want to {selectedPartner.is_active ? "disable" : "enable"}{" "}
              <strong className="text-slate-900">{selectedPartner.name}</strong>?
              {selectedPartner.is_active && (
                <span className="block mt-1 text-xs text-rose-600 font-medium">
                  Notice: Disabled partners cannot receive any new enquiries or referral assignments.
                </span>
              )}
            </p>

            <div>
              <label className="block text-xs font-bold text-slate-700 mb-1">
                Reason for status change <span className="text-rose-500">*</span>
              </label>
              <textarea
                rows={2}
                value={toggleReason}
                onChange={(e) => setToggleReason(e.target.value)}
                required
                placeholder="e.g. Temporary license review or restored certification..."
                className="w-full text-sm border border-slate-300 rounded-xl p-2.5 text-slate-800"
              />
            </div>

            <div className="flex items-center justify-end gap-3 pt-2">
              <button
                type="button"
                onClick={() => {
                  setShowToggleModal(false);
                  setSelectedPartner(null);
                }}
                className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleToggleStatus}
                disabled={toggleLoading}
                className={`px-5 py-2 rounded-xl text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50 ${
                  selectedPartner.is_active ? "bg-rose-600 hover:bg-rose-700" : "bg-emerald-600 hover:bg-emerald-700"
                }`}
              >
                {toggleLoading && <RefreshCw className="w-4 h-4 animate-spin" />}
                Confirm {selectedPartner.is_active ? "Disable" : "Enable"}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: Full Enquiry Details & Audit Timeline */}
      {/* ========================================================================= */}
      <dialog
        ref={detailDialogRef}
        aria-labelledby={detailTitleId}
        onCancel={(e) => {
          e.preventDefault();
          closeDetailModal();
        }}
        className="m-auto w-[calc(100%-1.5rem)] max-w-2xl rounded-2xl border border-slate-200 bg-white p-0 shadow-2xl overscroll-contain backdrop:bg-slate-950/60 backdrop:backdrop-blur-xs open:flex open:flex-col max-h-[90dvh]"
      >
        {showDetailModal && selectedEnquiry && (() => {
          const isFinance = "requested_loan_amount" in selectedEnquiry;
          const statusMeta = STATUS_CONFIG[selectedEnquiry.status] || STATUS_CONFIG.SUBMITTED;
          const currencyCode = getEnquiryCurrency(selectedEnquiry);
          const partnerName = getPartnerDisplayName(selectedEnquiry);
          const quoteEntries =
            selectedEnquiry.partner_quote_details &&
            typeof selectedEnquiry.partner_quote_details === "object" &&
            !Array.isArray(selectedEnquiry.partner_quote_details)
              ? Object.entries(selectedEnquiry.partner_quote_details).filter(
                  ([, v]) => v !== null && v !== undefined && String(v).trim() !== ""
                )
              : [];
          const activities = Array.isArray(selectedEnquiry.activities) ? selectedEnquiry.activities : [];

          return (
            <div className="p-6 space-y-5 overflow-y-auto">
              {/* Header */}
              <div className="flex items-start justify-between gap-3 border-b border-slate-100 pb-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h1 id={detailTitleId} className="font-mono text-sm font-bold text-slate-800 bg-slate-100 px-2.5 py-1 rounded-md">
                      {selectedEnquiry.enquiry_number || "Enquiry Details"}
                    </h1>
                    <span
                      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold border ${statusMeta.bg} ${statusMeta.text} ${statusMeta.border}`}
                    >
                      {statusMeta.label}
                    </span>
                    {detailLoading && (
                      <RefreshCw className="w-3.5 h-3.5 animate-spin text-indigo-500" aria-label="Refreshing enquiry details" />
                    )}
                  </div>
                  <p className="text-xs text-slate-500 mt-1.5">
                    Buyer:{" "}
                    <strong className="text-slate-700">
                      {selectedEnquiry.buyer_name?.trim()
                        ? `${selectedEnquiry.buyer_name} (${selectedEnquiry.buyer_email || "No email"})`
                        : selectedEnquiry.buyer_email || "Unknown buyer"}
                    </strong>{" "}
                    · Phone: {selectedEnquiry.buyer_phone || "Not provided"}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={closeDetailModal}
                  aria-label="Close enquiry details"
                  className="text-slate-400 hover:text-slate-600 p-1 cursor-pointer"
                >
                  <XCircle className="w-5 h-5" />
                </button>
              </div>

              {/* Vehicle Card */}
              <div className="flex items-center gap-4 bg-slate-50 p-4 rounded-xl border border-slate-200">
                <div className="w-14 h-14 rounded-xl bg-white border border-slate-200 overflow-hidden relative flex-shrink-0">
                  {selectedEnquiry.listing?.primary_image_url ? (
                    <Image
                      src={resolveMediaUrl(selectedEnquiry.listing.primary_image_url)}
                      alt={selectedEnquiry.listing.title || "Vehicle"}
                      fill
                      className="object-cover"
                      sizes="56px"
                    />
                  ) : (
                    <div className="w-full h-full flex items-center justify-center text-slate-400">
                      <Car className="w-6 h-6" />
                    </div>
                  )}
                </div>
                <div className="flex-1 min-w-0 space-y-0.5">
                  <h4 className="font-bold text-slate-900 text-sm truncate">
                    {selectedEnquiry.listing?.title || "Vehicle Listing"}
                  </h4>
                  <p className="text-[11px] text-slate-500">
                    {[
                      selectedEnquiry.listing?.year,
                      selectedEnquiry.listing?.make_name || selectedEnquiry.listing?.make?.name,
                      selectedEnquiry.listing?.model,
                      selectedEnquiry.listing?.vin ? `VIN: ${selectedEnquiry.listing.vin}` : null,
                    ]
                      .filter(Boolean)
                      .join(" · ") || "Vehicle metadata unavailable"}
                  </p>
                  <p className="text-xs font-semibold text-indigo-700">
                    Asking Price: {getListingPriceDisplay(selectedEnquiry)}
                  </p>
                </div>
              </div>

              {/* Application Specific Details */}
              {isFinance ? (
                <div className="space-y-2">
                  <span className="text-xs font-bold text-slate-700 block uppercase tracking-wider">
                    Finance Application Terms
                  </span>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 bg-slate-50 p-3.5 rounded-xl text-xs border border-slate-200">
                    <div>
                      <span className="text-slate-400 block">Requested Loan</span>
                      <span className="font-bold text-indigo-700">
                        {formatCurrencyValue(selectedEnquiry.requested_loan_amount, currencyCode)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Down Payment</span>
                      <span className="font-semibold text-slate-800">
                        {formatCurrencyValue(selectedEnquiry.down_payment_amount, currencyCode)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Loan Tenure</span>
                      <span className="font-semibold text-slate-800">
                        {selectedEnquiry.loan_tenure_months ?? 36} Months
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Employment Status</span>
                      <span className="font-semibold text-slate-800">
                        {selectedEnquiry.employment_status_display ||
                          getEmploymentStatusLabel(selectedEnquiry.employment_status)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Annual Income</span>
                      <span className="font-semibold text-slate-800">
                        {selectedEnquiry.annual_income_range || "Not specified"}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Assigned Partner</span>
                      <span className="font-semibold text-slate-800">
                        {partnerName || "Unassigned"}
                      </span>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="space-y-2">
                  <span className="text-xs font-bold text-slate-700 block uppercase tracking-wider">
                    Insurance Quote Requirements
                  </span>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 bg-slate-50 p-3.5 rounded-xl text-xs border border-slate-200">
                    <div>
                      <span className="text-slate-400 block">Coverage Type</span>
                      <span className="font-bold text-cyan-800">
                        {selectedEnquiry.insurance_type_display || selectedEnquiry.insurance_type || "Not specified"}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Vehicle Usage</span>
                      <span className="font-semibold text-slate-800">
                        {selectedEnquiry.vehicle_usage_display || selectedEnquiry.vehicle_usage || "Not specified"}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Annual Distance</span>
                      <span className="font-semibold text-slate-800">
                        {formatEnquiryAnnualDistance(
                          selectedEnquiry.estimated_annual_mileage,
                          currencyCode,
                          resolveEnquiryCountry(selectedEnquiry)
                        )}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">License Held</span>
                      <span className="font-semibold text-slate-800">
                        {selectedEnquiry.driver_license_years ?? 0} Years
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">No Claims Bonus</span>
                      <span className="font-semibold text-slate-800">
                        {selectedEnquiry.no_claims_bonus_years ?? 0} Years
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Assigned Underwriter</span>
                      <span className="font-semibold text-slate-800">
                        {partnerName || "Unassigned"}
                      </span>
                    </div>
                  </div>
                </div>
              )}

              {/* Buyer Notes & Partner Quote Offer */}
              {selectedEnquiry.buyer_notes && (
                <div className="p-3.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1 text-xs">
                  <span className="font-bold text-slate-700 block">Buyer Notes</span>
                  <p className="text-slate-600">{selectedEnquiry.buyer_notes}</p>
                </div>
              )}

              {quoteEntries.length > 0 && (
                <div className="p-3.5 bg-emerald-50 border border-emerald-200 rounded-xl space-y-2 text-xs">
                  <span className="font-bold text-emerald-900 flex items-center gap-1.5">
                    <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" />
                    Partner Quote Details
                  </span>
                  <div className="grid grid-cols-2 sm:grid-cols-3 gap-2">
                    {quoteEntries.map(([key, val]) => (
                      <div key={key} className="bg-white p-2 rounded-lg border border-emerald-100">
                        <span className="text-slate-400 block capitalize">{key.replace(/_/g, " ")}</span>
                        <span className="font-bold text-slate-800">{String(val)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {selectedEnquiry.buyer_visible_remarks && (
                <div className="p-3.5 bg-indigo-50/60 border border-indigo-200 rounded-xl space-y-1 text-xs">
                  <span className="font-bold text-indigo-900 block">Buyer-Visible Remarks</span>
                  <p className="text-indigo-800">{selectedEnquiry.buyer_visible_remarks}</p>
                </div>
              )}

              {selectedEnquiry.cancellation_reason && (
                <div className="p-3.5 bg-rose-50 border border-rose-200 rounded-xl space-y-1 text-xs">
                  <span className="font-bold text-rose-900 block">Cancellation Reason</span>
                  <p className="text-rose-700">{selectedEnquiry.cancellation_reason}</p>
                </div>
              )}

              {/* Staff Internal Notes Box */}
              <div className="p-3.5 bg-amber-50/70 border border-amber-200 rounded-xl space-y-1">
                <span className="text-xs font-bold text-amber-900 flex items-center gap-1.5">
                  <Shield className="w-3.5 h-3.5" />
                  Staff Internal Notes (Confidential)
                </span>
                <p className="text-xs text-amber-800 whitespace-pre-line">
                  {selectedEnquiry.staff_internal_notes || "No internal staff notes recorded."}
                </p>
              </div>

              {/* Referral Audit Activity Log */}
              <div className="space-y-2">
                <span className="text-xs font-bold text-slate-700 block uppercase tracking-wider">
                  Referral Activity Log ({activities.length})
                </span>
                {activities.length === 0 ? (
                  <div className="p-4 text-center text-xs text-slate-500 border border-slate-200 rounded-xl bg-slate-50">
                    No activity history recorded yet for this application.
                  </div>
                ) : (
                  <div className="divide-y divide-slate-100 max-h-56 overflow-y-auto border border-slate-200 rounded-xl">
                    {activities.map((act, index) => {
                      const title = formatActivityTitle(act);
                      const statusLabel = formatActivityStatusLabel(act);
                      const actorLabel = act.actor_name?.trim() || act.actor_email?.trim() || "System";
                      const timestampLabel = formatSafeTimestamp(act.created_at);

                      return (
                        <div key={act.id || `activity-${index}`} className="p-3 text-xs flex items-start gap-2.5">
                          <div className="w-2 h-2 rounded-full bg-indigo-500 mt-1.5 flex-shrink-0" />
                          <div className="flex-1 min-w-0 space-y-0.5">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="font-semibold text-slate-800">
                                {title}
                                {statusLabel ? `: ${statusLabel}` : ""}
                              </span>
                              <span className="text-[10px] text-slate-400 shrink-0">
                                {timestampLabel}
                              </span>
                            </div>
                            {act.notes && (
                              <p className="text-slate-600">{act.notes}</p>
                            )}
                            <div className="flex flex-wrap items-center gap-2 text-[10px] text-slate-400">
                              <span>By: {actorLabel}</span>
                              {act.partner_name && <span>· Partner: {act.partner_name}</span>}
                              {typeof act.is_internal === "boolean" && (
                                <span
                                  className={`px-1.5 py-0.2 rounded font-medium ${
                                    act.is_internal
                                      ? "bg-amber-100 text-amber-800"
                                      : "bg-slate-100 text-slate-600"
                                  }`}
                                >
                                  {act.is_internal ? "Internal" : "Buyer Visible"}
                                </span>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="flex items-center justify-end pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={closeDetailModal}
                  className="px-4 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-semibold cursor-pointer"
                >
                  Close
                </button>
              </div>
            </div>
          );
        })()}
      </dialog>

      {/* Modal: Staff Quote Review */}
      {selectedQuoteReview && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4 text-xs">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="font-bold text-base text-slate-900">
                Review Partner Quote ({selectedQuoteReview.enquiry_number} · v{selectedQuoteReview.version})
              </div>
              <button type="button" onClick={() => setSelectedQuoteReview(null)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>
            <div className="p-3 rounded-xl bg-slate-50 border border-slate-200 space-y-1">
              <div><strong>Partner:</strong> {selectedQuoteReview.partner_name}</div>
              <div><strong>Type:</strong> {selectedQuoteReview.enquiry_type}</div>
              <div className="space-y-1 text-[11px] text-slate-600">
                <div>
                  <strong>Terms:</strong> {formatPartnerQuoteOneLiner(selectedQuoteReview)}
                </div>
                <div>
                  <strong>Market:</strong> {formatFICountryName(selectedQuoteReview.country)} ({selectedQuoteReview.currency})
                </div>
                <div className="text-amber-800 font-medium">
                  {getFIQuoteTaxNote(selectedQuoteReview.currency, selectedQuoteReview.country)}
                </div>
              </div>
              <div><strong>Valid Until:</strong> {selectedQuoteReview.valid_until}</div>
              {selectedQuoteReview.conditions && <div><strong>Conditions:</strong> {selectedQuoteReview.conditions}</div>}
              {selectedQuoteReview.partner_remarks && <div><strong>Partner Remarks:</strong> {selectedQuoteReview.partner_remarks}</div>}
            </div>
            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">Staff Review Notes (required if rejecting)</span>
              <textarea
                rows={2}
                value={quoteReviewNotes}
                onChange={(e) => setQuoteReviewNotes(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-slate-200"
              />
            </label>
            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">Buyer-Visible Remarks (on approval)</span>
              <textarea
                rows={2}
                value={quoteBuyerRemarks}
                onChange={(e) => setQuoteBuyerRemarks(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-slate-200"
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                disabled={quoteReviewBusy}
                onClick={handleRejectQuote}
                className="px-4 py-2 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 font-bold"
              >
                Reject Quote
              </button>
              <button
                type="button"
                disabled={quoteReviewBusy}
                onClick={handleApproveQuote}
                className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white font-bold"
              >
                Approve &amp; Publish to Buyer
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal: Staff Partner Application Review */}
      {selectedAppReview && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4 text-xs">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="font-bold text-base text-slate-900">
                Review Partner Application: {selectedAppReview.company_name}
              </div>
              <button type="button" onClick={() => setSelectedAppReview(null)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>
            <div className="p-3 rounded-xl bg-slate-50 border border-slate-200 space-y-1">
              <div><strong>Registration #:</strong> {selectedAppReview.company_registration_number}</div>
              <div><strong>Regulator License:</strong> {selectedAppReview.regulator_license_number || "—"}</div>
              <div><strong>Applicant:</strong> {selectedAppReview.contact_name} ({selectedAppReview.applicant_email})</div>
              <div><strong>Type:</strong> {selectedAppReview.partner_type}</div>
              <div><strong>Countries:</strong> {selectedAppReview.supported_countries?.join(", ") || "—"}</div>
              <div><strong>Products:</strong> {selectedAppReview.supported_products?.join(", ") || "—"}</div>
            </div>
            <div className="grid grid-cols-2 gap-3">
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">Response SLA (Hours)</span>
                <input
                  type="number"
                  min="1"
                  value={appSlaHours}
                  onChange={(e) => setAppSlaHours(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200"
                />
              </label>
              <label className="flex items-center gap-2 pt-5 font-semibold text-slate-700">
                <input
                  type="checkbox"
                  checked={appEnablePortal}
                  onChange={(e) => setAppEnablePortal(e.target.checked)}
                />
                Enable Partner Portal immediately
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">Review Notes (required if rejecting)</span>
              <textarea
                rows={2}
                value={appReviewNotes}
                onChange={(e) => setAppReviewNotes(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-slate-200"
              />
            </label>
            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                disabled={appReviewBusy}
                onClick={handleRejectApplication}
                className="px-4 py-2 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 font-bold"
              >
                Reject Application
              </button>
              <button
                type="button"
                disabled={appReviewBusy}
                onClick={handleApproveApplication}
                className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white font-bold"
              >
                Approve &amp; Provision Partner
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Modal: Invite Partner Portal User */}
      {invitePartnerTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4 text-xs">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="font-bold text-base text-slate-900">
                Invite Portal User · {invitePartnerTarget.name}
              </div>
              <button type="button" onClick={() => setInvitePartnerTarget(null)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>
            <form onSubmit={handleCreatePartnerInvite} className="space-y-3">
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700">Partner User Email *</span>
                <input
                  type="email"
                  required
                  value={inviteEmailInput}
                  onChange={(e) => setInviteEmailInput(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200"
                />
              </label>
              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-1">
                  <span className="font-semibold text-slate-700">Organisation Role</span>
                  <select
                    value={inviteRoleInput}
                    onChange={(e) => setInviteRoleInput(e.target.value as "OWNER" | "ADMIN" | "MEMBER" | "ANALYST")}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 bg-white"
                  >
                    <option value="OWNER">Owner</option>
                    <option value="ADMIN">Admin</option>
                    <option value="MEMBER">Member</option>
                    <option value="ANALYST">Analyst</option>
                  </select>
                </label>
                <label className="flex items-center gap-2 pt-5 font-semibold text-slate-700">
                  <input
                    type="checkbox"
                    checked={inviteEnablePortal}
                    onChange={(e) => setInviteEnablePortal(e.target.checked)}
                  />
                  Enable portal access
                </label>
              </div>
              <button
                type="submit"
                disabled={inviteBusy}
                className="w-full py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold"
              >
                {inviteBusy ? "Issuing Invite..." : "Issue Single-Use Invite Token"}
              </button>
            </form>

            {inviteResultToken && (
              <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 space-y-2">
                <div className="font-bold text-emerald-900">Single-Use Invite Link (copy now):</div>
                <div className="flex items-center justify-between gap-2 bg-white p-2 rounded-lg border border-emerald-200">
                  <code className="text-[11px] break-all">/partner-invite?token={inviteResultToken}</code>
                  <button
                    type="button"
                    onClick={() => navigator.clipboard?.writeText(`${window.location.origin}/partner-invite?token=${inviteResultToken}`)}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-900 text-white font-bold shrink-0"
                  >
                    <Copy className="w-3 h-3" /> Copy
                  </button>
                </div>
              </div>
            )}

            {partnerInvites.length > 0 && (
              <div className="space-y-2 max-h-40 overflow-y-auto pt-2 border-t border-slate-100">
                <div className="font-bold text-slate-700">Recent Invitations</div>
                {partnerInvites.map((inv) => (
                  <div key={inv.id} className="flex items-center justify-between gap-2 p-2 rounded-lg bg-slate-50">
                    <div>
                      <span className="font-semibold text-slate-900">{inv.invited_email}</span>{" "}
                      <span className="text-slate-500">({inv.intended_org_role} · {inv.status})</span>
                    </div>
                    {inv.status === "PENDING" && (
                      <button
                        type="button"
                        disabled={inviteBusy}
                        onClick={() => handleRevokeStaffInvite(inv.id)}
                        className="px-2 py-1 rounded border border-rose-200 text-rose-700 font-semibold"
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Modal: Partner Organisation Members */}
      {membersPartnerTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm">
          <div className="bg-white rounded-2xl max-w-lg w-full p-6 shadow-2xl space-y-4 text-xs">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="font-bold text-base text-slate-900">
                Partner Members · {membersPartnerTarget.name}
              </div>
              <button type="button" onClick={() => setMembersPartnerTarget(null)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>
            {membersLoading ? (
              <div className="py-6 text-center text-slate-500">Loading partner members...</div>
            ) : partnerMembers.length === 0 ? (
              <div className="py-6 text-center text-slate-500">No partner members provisioned yet.</div>
            ) : (
              <div className="divide-y divide-slate-100 max-h-64 overflow-y-auto">
                {partnerMembers.map((m) => (
                  <div key={m.id} className="py-2.5 flex items-center justify-between gap-2">
                    <div>
                      <div className="font-bold text-slate-900">{m.full_name || m.email}</div>
                      <div className="text-[11px] text-slate-500">
                        {m.email} · {m.role} · {m.is_active ? "Active" : "Revoked"}
                      </div>
                    </div>
                    {m.is_active && (
                      <button
                        type="button"
                        disabled={membersLoading}
                        onClick={() => handleRevokePartnerMember(m)}
                        className="px-3 py-1 rounded-lg border border-rose-200 text-rose-700 hover:bg-rose-50 font-semibold"
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

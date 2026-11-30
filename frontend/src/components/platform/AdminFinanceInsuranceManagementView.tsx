"use client";

import React, { useState, useEffect, useCallback } from "react";
import Image from "next/image";
import {
  api,
  resolveMediaUrl,
  VehicleFinanceEnquiry,
  VehicleInsuranceEnquiry,
  FinanceInsurancePartner,
  FinanceInsuranceMetrics,
  FinanceInsurancePartnerType,
  EnquiryStatus,
  CreatePartnerPayload,
} from "@/lib/api/client";
import { useAuth } from "@/lib/prototype-auth/auth-context";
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

export default function AdminFinanceInsuranceManagementView() {
  const { user } = useAuth();

  // Control tabs
  const [activeTab, setActiveTab] = useState<"FINANCE" | "INSURANCE" | "PARTNERS">("FINANCE");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [searchQuery, setSearchQuery] = useState("");

  // Data
  const [metrics, setMetrics] = useState<FinanceInsuranceMetrics | null>(null);
  const [financeEnquiries, setFinanceEnquiries] = useState<VehicleFinanceEnquiry[]>([]);
  const [insuranceEnquiries, setInsuranceEnquiries] = useState<VehicleInsuranceEnquiry[]>([]);
  const [partners, setPartners] = useState<FinanceInsurancePartner[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Modals
  const [showAssignModal, setShowAssignModal] = useState(false);
  const [showStatusModal, setShowStatusModal] = useState(false);
  const [showPartnerModal, setShowPartnerModal] = useState(false);
  const [showToggleModal, setShowToggleModal] = useState(false);
  const [showDetailModal, setShowDetailModal] = useState(false);

  // Selected entities
  const [selectedEnquiry, setSelectedEnquiry] = useState<VehicleFinanceEnquiry | VehicleInsuranceEnquiry | null>(null);
  const [selectedPartner, setSelectedPartner] = useState<FinanceInsurancePartner | null>(null);

  // Form states for Partner Assignment
  const [assignPartnerId, setAssignPartnerId] = useState("");
  const [assignNotes, setAssignNotes] = useState("");
  const [assignLoading, setAssignLoading] = useState(false);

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

  // Toggle status state
  const [toggleReason, setToggleReason] = useState("");
  const [toggleLoading, setToggleLoading] = useState(false);

  const loadAllData = useCallback(async () => {
    if (!user) return;
    setLoading(true);
    setError(null);
    try {
      const [mRes, finRes, insRes, pRes] = await Promise.all([
        api.financeInsurance.staff.getMetrics().catch(() => null),
        api.financeInsurance.staff.listFinanceEnquiries({ status: statusFilter, search: searchQuery }),
        api.financeInsurance.staff.listInsuranceEnquiries({ status: statusFilter, search: searchQuery }),
        api.financeInsurance.staff.listPartners(),
      ]);

      setMetrics(mRes);
      setFinanceEnquiries(finRes?.results || []);
      setInsuranceEnquiries(insRes?.results || []);
      setPartners(pRes?.results || []);
    } catch (err: unknown) {
      console.error("Failed to load staff F&I control plane data", err);
      const msg = err instanceof Error ? err.message : "Failed to load management data.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [user, statusFilter, searchQuery]);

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

  // Handle Partner Assignment
  const handleAssignPartner = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedEnquiry || !assignPartnerId) return;

    setAssignLoading(true);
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
      setError(msg);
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
    setPartnerSubmitting(true);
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
      setError(msg);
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
            <button
              onClick={() => {
                setSelectedPartner(null);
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
        <div className="flex items-center gap-2 bg-slate-100 p-1 rounded-xl">
          <button
            onClick={() => setActiveTab("FINANCE")}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              activeTab === "FINANCE"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Landmark className="w-4 h-4 text-indigo-600" />
            Finance Applications ({financeEnquiries.length})
          </button>
          <button
            onClick={() => setActiveTab("INSURANCE")}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              activeTab === "INSURANCE"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Shield className="w-4 h-4 text-cyan-600" />
            Insurance Enquiries ({insuranceEnquiries.length})
          </button>
          <button
            onClick={() => setActiveTab("PARTNERS")}
            className={`flex items-center gap-2 px-4 py-2 rounded-lg font-semibold text-sm transition-all cursor-pointer ${
              activeTab === "PARTNERS"
                ? "bg-white text-slate-900 shadow-sm"
                : "text-slate-600 hover:text-slate-900"
            }`}
          >
            <Building className="w-4 h-4 text-amber-600" />
            Partner Directory ({partners.length})
          </button>
        </div>

        {activeTab !== "PARTNERS" && (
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
      ) : activeTab === "FINANCE" ? (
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
                            Asking: {enquiry.currency} {parseFloat(enquiry.listing?.asking_price || "0").toLocaleString()}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-bold text-indigo-700 block">
                            {enquiry.currency} {parseFloat(enquiry.requested_loan_amount || "0").toLocaleString()}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            {enquiry.loan_tenure_months} mo · DP: {enquiry.currency} {parseFloat(enquiry.down_payment_amount || "0").toLocaleString()}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          {enquiry.assigned_partner_name ? (
                            <span className="inline-flex items-center gap-1 font-semibold text-indigo-900 bg-indigo-50 px-2 py-0.5 rounded-md border border-indigo-200">
                              <Landmark className="w-3 h-3 text-indigo-600" />
                              {enquiry.assigned_partner_name}
                            </span>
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
                          {/* Assign action */}
                          <button
                            onClick={() => {
                              setSelectedEnquiry(enquiry);
                              setAssignPartnerId(enquiry.assigned_partner?.id || "");
                              setAssignNotes("");
                              setShowAssignModal(true);
                            }}
                            className="px-2.5 py-1 rounded-lg border border-slate-200 hover:bg-slate-100 text-slate-700 font-semibold cursor-pointer"
                          >
                            Assign
                          </button>

                          {/* Refer action */}
                          {enquiry.assigned_partner && enquiry.status === "ASSIGNED" && (
                            <button
                              onClick={() => handleReferToPartner(enquiry)}
                              className="px-2.5 py-1 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-semibold cursor-pointer"
                            >
                              Dispatch
                            </button>
                          )}

                          {/* Status & Quote update */}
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

                          {/* Details */}
                          <button
                            onClick={() => {
                              setSelectedEnquiry(enquiry);
                              setShowDetailModal(true);
                            }}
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
      ) : activeTab === "INSURANCE" ? (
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
                            {enquiry.listing?.title}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            {enquiry.listing?.year} · {enquiry.listing?.make?.name} {enquiry.listing?.model}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          <span className="font-bold text-cyan-800 block">
                            {enquiry.insurance_type_display || enquiry.insurance_type}
                          </span>
                          <span className="text-slate-500 text-[11px]">
                            {enquiry.estimated_annual_mileage.toLocaleString()} mi/yr · {enquiry.vehicle_usage_display || enquiry.vehicle_usage}
                          </span>
                        </td>
                        <td className="py-3 px-4">
                          {enquiry.assigned_partner_name ? (
                            <span className="inline-flex items-center gap-1 font-semibold text-cyan-900 bg-cyan-50 px-2 py-0.5 rounded-md border border-cyan-200">
                              <Shield className="w-3 h-3 text-cyan-600" />
                              {enquiry.assigned_partner_name}
                            </span>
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
                          {/* Assign action */}
                          <button
                            onClick={() => {
                              setSelectedEnquiry(enquiry);
                              setAssignPartnerId(enquiry.assigned_partner?.id || "");
                              setAssignNotes("");
                              setShowAssignModal(true);
                            }}
                            className="px-2.5 py-1 rounded-lg border border-slate-200 hover:bg-slate-100 text-slate-700 font-semibold cursor-pointer"
                          >
                            Assign
                          </button>

                          {/* Refer action */}
                          {enquiry.assigned_partner && enquiry.status === "ASSIGNED" && (
                            <button
                              onClick={() => handleReferToPartner(enquiry)}
                              className="px-2.5 py-1 rounded-lg bg-purple-600 hover:bg-purple-700 text-white font-semibold cursor-pointer"
                            >
                              Dispatch
                            </button>
                          )}

                          {/* Status & Quote update */}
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

                          {/* Details */}
                          <button
                            onClick={() => {
                              setSelectedEnquiry(enquiry);
                              setShowDetailModal(true);
                            }}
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
      ) : (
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
                Assign Certified Referral Partner
              </div>
              <button onClick={() => setShowAssignModal(false)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleAssignPartner} className="space-y-4">
              <div className="p-3 bg-slate-50 rounded-xl border border-slate-200 text-xs">
                <span className="text-slate-500 block">Target Enquiry:</span>
                <span className="font-bold text-slate-900 block font-mono mt-0.5">{selectedEnquiry.enquiry_number}</span>
                <span className="text-slate-600 mt-1 block">Vehicle: {selectedEnquiry.listing?.title}</span>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Select Partner <span className="text-rose-500">*</span>
                </label>
                <select
                  value={assignPartnerId}
                  onChange={(e) => setAssignPartnerId(e.target.value)}
                  required
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2.5 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500"
                >
                  <option value="">-- Choose active compatible partner --</option>
                  {partners
                    .filter((p) => {
                      const isFinance = "requested_loan_amount" in selectedEnquiry;
                      if (isFinance) return p.partner_type === "FINANCE" || p.partner_type === "BOTH";
                      return p.partner_type === "INSURANCE" || p.partner_type === "BOTH";
                    })
                    .map((p) => (
                      <option key={p.id} value={p.id} disabled={!p.is_active}>
                        {p.name} {!p.is_active ? "(DISABLED - CANNOT ASSIGN)" : `(${p.partner_type})`}
                      </option>
                    ))}
                </select>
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
                  disabled={assignLoading}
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
                      placeholder="e.g. 7.9% APR or £650/yr"
                      value={statusQuoteApr}
                      onChange={(e) => setStatusQuoteApr(e.target.value)}
                      className="w-full text-xs border border-slate-300 rounded-lg p-2 text-slate-800"
                    />
                  </div>
                  <div>
                    <label className="block text-[11px] font-semibold text-slate-600 mb-1">Monthly Payment</label>
                    <input
                      type="text"
                      placeholder="e.g. £285.50/mo"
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
                  placeholder="e.g. Partner has offered 7.9% APR. Please contact them at 0800-123456 with reference QUOTE-X88."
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
              <button onClick={() => setShowPartnerModal(false)} className="text-slate-400 hover:text-slate-600">
                <XCircle className="w-5 h-5" />
              </button>
            </div>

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
                    placeholder="+44 20 7946 0990"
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
                    placeholder="GB, IN, US"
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
      {showDetailModal && selectedEnquiry && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-2xl w-full p-6 shadow-2xl space-y-5 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div>
                <div className="flex items-center gap-2">
                  <span className="font-mono text-sm font-bold text-slate-700 bg-slate-100 px-2.5 py-1 rounded-md">
                    {selectedEnquiry.enquiry_number}
                  </span>
                  <span
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold border ${
                      STATUS_CONFIG[selectedEnquiry.status]?.bg
                    } ${STATUS_CONFIG[selectedEnquiry.status]?.text} ${
                      STATUS_CONFIG[selectedEnquiry.status]?.border
                    }`}
                  >
                    {STATUS_CONFIG[selectedEnquiry.status]?.label}
                  </span>
                </div>
                <p className="text-xs text-slate-400 mt-1">
                  Buyer: {selectedEnquiry.buyer_email} | Phone: {selectedEnquiry.buyer_phone || "N/A"}
                </p>
              </div>
              <button
                onClick={() => {
                  setShowDetailModal(false);
                  setSelectedEnquiry(null);
                }}
                className="text-slate-400 hover:text-slate-600 p-1"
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
              <div className="flex-1 min-w-0">
                <h4 className="font-bold text-slate-900 text-sm">{selectedEnquiry.listing?.title}</h4>
                <p className="text-xs text-slate-500">
                  Price: {selectedEnquiry.currency} {parseFloat(selectedEnquiry.listing?.asking_price || "0").toLocaleString()}
                </p>
              </div>
            </div>

            {/* Staff Internal Notes Box */}
            <div className="p-3.5 bg-amber-50/70 border border-amber-200 rounded-xl space-y-1">
              <span className="text-xs font-bold text-amber-900 block flex items-center gap-1.5">
                <Shield className="w-3.5 h-3.5" />
                Staff Internal Notes (Confidential)
              </span>
              <p className="text-xs text-amber-800">
                {selectedEnquiry.staff_internal_notes || "No internal staff notes recorded."}
              </p>
            </div>

            {/* Referral Audit Activity Log */}
            <div className="space-y-2">
              <span className="text-xs font-bold text-slate-700 block uppercase tracking-wider">
                Referral Activity Log ({selectedEnquiry.activities?.length || 0})
              </span>
              <div className="divide-y divide-slate-100 max-h-48 overflow-y-auto border border-slate-200 rounded-xl">
                {selectedEnquiry.activities?.map((act) => (
                  <div key={act.id} className="p-2.5 text-xs flex items-start gap-2.5">
                    <div className="w-2 h-2 rounded-full bg-indigo-500 mt-1 flex-shrink-0" />
                    <div className="flex-1">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-slate-800">
                          {act.action_type.replace(/_/g, " ")}: {act.to_status}
                        </span>
                        <span className="text-[10px] text-slate-400">
                          {new Date(act.created_at).toLocaleString()}
                        </span>
                      </div>
                      <p className="text-slate-600 mt-0.5">{act.notes}</p>
                      <span className="text-[10px] text-slate-400">By: {act.actor_email}</span>
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <div className="flex items-center justify-end pt-3 border-t border-slate-100">
              <button
                onClick={() => {
                  setShowDetailModal(false);
                  setSelectedEnquiry(null);
                }}
                className="px-4 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-semibold cursor-pointer"
              >
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

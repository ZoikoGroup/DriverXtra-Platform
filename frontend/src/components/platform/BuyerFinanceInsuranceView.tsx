"use client";

import React, { useState, useEffect, useCallback, useMemo } from "react";
import Image from "next/image";
import {
  api,
  resolveMediaUrl,
  VehicleFinanceEnquiry,
  VehicleInsuranceEnquiry,
  EmploymentStatus,
  InsuranceType,
  VehicleUsage,
  EnquiryStatus,
  MarketplaceVehicleListing,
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
  ExternalLink,
  Plus,
  RefreshCw,
  ChevronRight,
  Ban,
  FileText,
} from "lucide-react";

interface BuyerFinanceInsuranceViewProps {
  onNavigateToBrowse?: () => void;
}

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
    label: "Pre-Approved",
    bg: "bg-emerald-50",
    text: "text-emerald-800",
    border: "border-emerald-300",
    icon: CheckCircle2,
  },
  REJECTED: {
    label: "Declined",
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

export default function BuyerFinanceInsuranceView({ onNavigateToBrowse }: BuyerFinanceInsuranceViewProps) {
  const { user } = useAuth();

  // Navigation tabs
  const [activeTab, setActiveTab] = useState<"FINANCE" | "INSURANCE">("FINANCE");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");

  // Data states
  const [financeEnquiries, setFinanceEnquiries] = useState<VehicleFinanceEnquiry[]>([]);
  const [insuranceEnquiries, setInsuranceEnquiries] = useState<VehicleInsuranceEnquiry[]>([]);
  const [availableVehicles, setAvailableVehicles] = useState<MarketplaceVehicleListing[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Modals
  const [showFinanceModal, setShowFinanceModal] = useState(false);
  const [showInsuranceModal, setShowInsuranceModal] = useState(false);
  const [showCancelModal, setShowCancelModal] = useState(false);
  const [selectedEnquiry, setSelectedEnquiry] = useState<VehicleFinanceEnquiry | VehicleInsuranceEnquiry | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [cancelLoading, setCancelLoading] = useState(false);
  const [showDetailModal, setShowDetailModal] = useState(false);

  // Form states for New Finance Enquiry
  const [finVehicleId, setFinVehicleId] = useState("");
  const [finLoanAmount, setFinLoanAmount] = useState("");
  const [finTenureMonths, setFinTenureMonths] = useState("36");
  const [finDownPayment, setFinDownPayment] = useState("0");
  const [finEmployment, setFinEmployment] = useState<EmploymentStatus>("EMPLOYED");
  const [finAnnualIncome, setFinAnnualIncome] = useState("£30,000 - £50,000");
  const [finPhone, setFinPhone] = useState("");
  const [finNotes, setFinNotes] = useState("");
  const [finSubmitting, setFinSubmitting] = useState(false);

  // Form states for New Insurance Enquiry
  const [insVehicleId, setInsVehicleId] = useState("");
  const [insType, setInsType] = useState<InsuranceType>("COMPREHENSIVE");
  const [insUsage, setInsUsage] = useState<VehicleUsage>("PERSONAL");
  const [insMileage, setInsMileage] = useState("10000");
  const [insStartDate, setInsStartDate] = useState(new Date().toISOString().split("T")[0]);
  const [insLicenseYears, setInsLicenseYears] = useState("5");
  const [insNcbYears, setInsNcbYears] = useState("3");
  const [insPhone, setInsPhone] = useState("");
  const [insNotes, setInsNotes] = useState("");
  const [insSubmitting, setInsSubmitting] = useState(false);

  const loadData = useCallback(async () => {
    if (!user) {
      setFinanceEnquiries([]);
      setInsuranceEnquiries([]);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const [finRes, insRes, vehiclesRes] = await Promise.all([
        api.financeInsurance.buyer.listFinanceEnquiries(),
        api.financeInsurance.buyer.listInsuranceEnquiries(),
        api.marketplace.browseVehicles().catch(() => []),
      ]);

      setFinanceEnquiries(finRes?.results || []);
      setInsuranceEnquiries(insRes?.results || []);

      const vList = Array.isArray(vehiclesRes)
        ? vehiclesRes
        : (vehiclesRes as { results?: MarketplaceVehicleListing[] })?.results || [];
      setAvailableVehicles(vList);
    } catch (err: unknown) {
      console.error("Failed to load finance & insurance enquiries", err);
      const msg = err instanceof Error ? err.message : "Failed to load enquiries.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, [user]);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        loadData();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadData]);

  // Handle vehicle select in finance form to auto-fill requested loan amount
  const handleFinVehicleChange = (vId: string) => {
    setFinVehicleId(vId);
    const vehicle = availableVehicles.find((v) => v.id === vId);
    if (vehicle && vehicle.price) {
      const priceNum = parseFloat(String(vehicle.price));
      if (!isNaN(priceNum) && priceNum > 0) {
        const dp = Math.round(priceNum * 0.1);
        setFinDownPayment(String(dp));
        setFinLoanAmount(String(priceNum - dp));
      }
    }
  };

  // Submit Finance Enquiry
  const handleFinanceSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!finVehicleId) {
      setError("Please select a vehicle listing.");
      return;
    }
    const loanNum = parseFloat(finLoanAmount);
    if (isNaN(loanNum) || loanNum <= 0) {
      setError("Please enter a valid requested loan amount greater than zero.");
      return;
    }

    setFinSubmitting(true);
    setError(null);
    try {
      const newEnquiry = await api.financeInsurance.buyer.createFinanceEnquiry({
        listing_id: finVehicleId,
        requested_loan_amount: finLoanAmount,
        loan_tenure_months: parseInt(finTenureMonths, 10) || 36,
        down_payment_amount: finDownPayment || "0",
        employment_status: finEmployment,
        annual_income_range: finAnnualIncome,
        buyer_phone: finPhone,
        buyer_notes: finNotes,
      });

      setFinanceEnquiries((prev) => [newEnquiry, ...prev]);
      setShowFinanceModal(false);
      setSuccessMsg(`Finance enquiry ${newEnquiry.enquiry_number} submitted successfully!`);
      // Reset form
      setFinVehicleId("");
      setFinLoanAmount("");
      setFinDownPayment("0");
      setFinNotes("");
    } catch (err: unknown) {
      console.error("Finance submission failed", err);
      const msg = err instanceof Error ? err.message : "Failed to submit finance enquiry.";
      setError(msg);
    } finally {
      setFinSubmitting(false);
    }
  };

  // Submit Insurance Enquiry
  const handleInsuranceSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!insVehicleId) {
      setError("Please select a vehicle listing.");
      return;
    }

    setInsSubmitting(true);
    setError(null);
    try {
      const newEnquiry = await api.financeInsurance.buyer.createInsuranceEnquiry({
        listing_id: insVehicleId,
        insurance_type: insType,
        vehicle_usage: insUsage,
        estimated_annual_mileage: parseInt(insMileage, 10) || 10000,
        coverage_start_date: insStartDate,
        driver_license_years: parseInt(insLicenseYears, 10) || 5,
        no_claims_bonus_years: parseInt(insNcbYears, 10) || 0,
        buyer_phone: insPhone,
        buyer_notes: insNotes,
      });

      setInsuranceEnquiries((prev) => [newEnquiry, ...prev]);
      setShowInsuranceModal(false);
      setSuccessMsg(`Insurance enquiry ${newEnquiry.enquiry_number} submitted successfully!`);
      // Reset form
      setInsVehicleId("");
      setInsNotes("");
    } catch (err: unknown) {
      console.error("Insurance submission failed", err);
      const msg = err instanceof Error ? err.message : "Failed to submit insurance enquiry.";
      setError(msg);
    } finally {
      setInsSubmitting(false);
    }
  };

  // Cancel Enquiry
  const handleCancelEnquiry = async () => {
    if (!selectedEnquiry) return;
    setCancelLoading(true);
    setError(null);
    try {
      const isFinance = "requested_loan_amount" in selectedEnquiry;
      if (isFinance) {
        const res = await api.financeInsurance.buyer.cancelFinanceEnquiry(selectedEnquiry.id, cancelReason);
        setFinanceEnquiries((prev) =>
          prev.map((e) => (e.id === selectedEnquiry.id ? { ...e, status: "CANCELLED" as EnquiryStatus, cancellation_reason: cancelReason } : e))
        );
        setSuccessMsg(res.message || "Finance enquiry cancelled.");
      } else {
        const res = await api.financeInsurance.buyer.cancelInsuranceEnquiry(selectedEnquiry.id, cancelReason);
        setInsuranceEnquiries((prev) =>
          prev.map((e) => (e.id === selectedEnquiry.id ? { ...e, status: "CANCELLED" as EnquiryStatus, cancellation_reason: cancelReason } : e))
        );
        setSuccessMsg(res.message || "Insurance enquiry cancelled.");
      }
      setShowCancelModal(false);
      setSelectedEnquiry(null);
      setCancelReason("");
    } catch (err: unknown) {
      console.error("Cancel failed", err);
      const msg = err instanceof Error ? err.message : "Failed to cancel enquiry.";
      setError(msg);
    } finally {
      setCancelLoading(false);
    }
  };

  // Can cancel check
  const canCancel = (enquiry: VehicleFinanceEnquiry | VehicleInsuranceEnquiry) => {
    return ["SUBMITTED", "UNDER_REVIEW", "ASSIGNED"].includes(enquiry.status);
  };

  // Metrics
  const finMetrics = useMemo(() => {
    const total = financeEnquiries.length;
    const active = financeEnquiries.filter((e) => ["SUBMITTED", "UNDER_REVIEW", "ASSIGNED", "REFERRED", "IN_PROGRESS"].includes(e.status)).length;
    const quotes = financeEnquiries.filter((e) => ["PARTNER_RESPONDED", "APPROVED", "COMPLETED"].includes(e.status)).length;
    return { total, active, quotes };
  }, [financeEnquiries]);

  const insMetrics = useMemo(() => {
    const total = insuranceEnquiries.length;
    const active = insuranceEnquiries.filter((e) => ["SUBMITTED", "UNDER_REVIEW", "ASSIGNED", "REFERRED", "IN_PROGRESS"].includes(e.status)).length;
    const quotes = insuranceEnquiries.filter((e) => ["PARTNER_RESPONDED", "APPROVED", "COMPLETED"].includes(e.status)).length;
    return { total, active, quotes };
  }, [insuranceEnquiries]);

  // Filtered enquiries
  const filteredFinance = useMemo(() => {
    if (statusFilter === "ALL") return financeEnquiries;
    return financeEnquiries.filter((e) => e.status === statusFilter);
  }, [financeEnquiries, statusFilter]);

  const filteredInsurance = useMemo(() => {
    if (statusFilter === "ALL") return insuranceEnquiries;
    return insuranceEnquiries.filter((e) => e.status === statusFilter);
  }, [insuranceEnquiries, statusFilter]);

  return (
    <div className="space-y-6 max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 py-8">
      {/* Hero Header */}
      <div className="bg-gradient-to-r from-slate-900 via-indigo-950 to-slate-900 rounded-2xl p-6 sm:p-8 text-white shadow-xl relative overflow-hidden">
        <div className="absolute inset-0 bg-grid-white/[0.05] bg-[size:20px_20px]" />
        <div className="relative z-10 flex flex-col md:flex-row md:items-center justify-between gap-6">
          <div className="space-y-2 max-w-2xl">
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-indigo-500/20 text-indigo-300 text-xs font-semibold tracking-wide border border-indigo-400/30">
              <Landmark className="w-3.5 h-3.5" />
              DriverXtra Finance & Insurance Desk
            </div>
            <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight">
              Vehicle Finance & Insurance Referrals
            </h1>
            <p className="text-slate-300 text-sm leading-relaxed">
              Connect directly with verified automotive finance providers and certified insurance underwriters. Request low APR finance rates or comprehensive motor quotes for any vehicle in our marketplace.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3">
            <button
              onClick={() => {
                setShowFinanceModal(true);
                setError(null);
              }}
              className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-medium text-sm transition-all duration-150 shadow-md hover:shadow-indigo-500/25 cursor-pointer"
            >
              <Plus className="w-4 h-4" />
              New Finance Enquiry
            </button>
            <button
              onClick={() => {
                setShowInsuranceModal(true);
                setError(null);
              }}
              className="inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-white/10 hover:bg-white/20 text-white font-medium text-sm transition-all duration-150 backdrop-blur-sm border border-white/20 cursor-pointer"
            >
              <Shield className="w-4 h-4" />
              New Insurance Enquiry
            </button>
          </div>
        </div>

        {/* Metrics Bar */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 mt-8 pt-6 border-t border-white/10 relative z-10">
          <div className="bg-white/5 rounded-xl p-3.5 border border-white/5">
            <p className="text-xs text-slate-400 font-medium">Total Finance Applications</p>
            <p className="text-2xl font-bold text-white mt-1">{finMetrics.total}</p>
          </div>
          <div className="bg-white/5 rounded-xl p-3.5 border border-white/5">
            <p className="text-xs text-slate-400 font-medium">Active In Review</p>
            <p className="text-2xl font-bold text-amber-300 mt-1">{finMetrics.active}</p>
          </div>
          <div className="bg-white/5 rounded-xl p-3.5 border border-white/5">
            <p className="text-xs text-slate-400 font-medium">Total Insurance Quotes</p>
            <p className="text-2xl font-bold text-white mt-1">{insMetrics.total}</p>
          </div>
          <div className="bg-white/5 rounded-xl p-3.5 border border-white/5">
            <p className="text-xs text-slate-400 font-medium">Quotes Ready / Approved</p>
            <p className="text-2xl font-bold text-emerald-300 mt-1">{finMetrics.quotes + insMetrics.quotes}</p>
          </div>
        </div>
      </div>

      {/* Notifications */}
      {error && (
        <div className="flex items-start gap-3 p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-sm">
          <AlertCircle className="w-5 h-5 flex-shrink-0 mt-0.5 text-rose-600" />
          <div className="flex-1">
            <p className="font-semibold">Action could not be completed</p>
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

      {/* Navigation & Filters Bar */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-200 pb-4">
        {/* Main Tab Toggle */}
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
            Finance Enquiries ({financeEnquiries.length})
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
        </div>

        {/* Status Filter & Refresh */}
        <div className="flex items-center gap-3">
          <label className="text-xs font-medium text-slate-500">Status:</label>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="text-xs font-medium bg-white border border-slate-300 rounded-lg px-3 py-1.5 text-slate-700 focus:outline-none focus:ring-2 focus:ring-indigo-500"
          >
            <option value="ALL">All Statuses</option>
            <option value="SUBMITTED">Submitted</option>
            <option value="UNDER_REVIEW">Under Review</option>
            <option value="ASSIGNED">Partner Assigned</option>
            <option value="REFERRED">Referred</option>
            <option value="PARTNER_RESPONDED">Quote Received</option>
            <option value="APPROVED">Pre-Approved</option>
            <option value="CANCELLED">Cancelled</option>
          </select>

          <button
            onClick={loadData}
            disabled={loading}
            className="p-1.5 rounded-lg border border-slate-200 hover:bg-slate-50 text-slate-600 hover:text-slate-900 transition-colors"
            title="Refresh"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? "animate-spin text-indigo-600" : ""}`} />
          </button>
        </div>
      </div>

      {/* Main Content Area */}
      {loading ? (
        <div className="flex flex-col items-center justify-center py-20 text-slate-500 space-y-3">
          <RefreshCw className="w-8 h-8 animate-spin text-indigo-600" />
          <p className="text-sm font-medium">Loading your enquiries...</p>
        </div>
      ) : activeTab === "FINANCE" ? (
        filteredFinance.length === 0 ? (
          <div className="text-center py-16 bg-white rounded-2xl border border-slate-200 p-8 shadow-sm">
            <Landmark className="w-12 h-12 text-slate-300 mx-auto mb-4" />
            <h3 className="text-lg font-bold text-slate-800">No finance enquiries found</h3>
            <p className="text-slate-500 text-sm max-w-md mx-auto mt-1 mb-6">
              You haven&apos;t submitted any finance applications yet. Browse marketplace vehicles and submit an enquiry to get custom interest rates.
            </p>
            <button
              onClick={onNavigateToBrowse || (() => setShowFinanceModal(true))}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-indigo-600 text-white font-medium text-sm hover:bg-indigo-700 cursor-pointer shadow-sm"
            >
              <Plus className="w-4 h-4" />
              Submit Finance Enquiry
            </button>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
            {filteredFinance.map((enquiry) => {
              const cfg = STATUS_CONFIG[enquiry.status] || STATUS_CONFIG.SUBMITTED;
              const StatusIcon = cfg.icon;
              return (
                <div
                  key={enquiry.id}
                  className="bg-white rounded-2xl border border-slate-200 hover:border-indigo-300 shadow-sm hover:shadow-md transition-all duration-200 overflow-hidden flex flex-col justify-between"
                >
                  <div className="p-5 space-y-4">
                    {/* Header: Enquiry Number & Status Badge */}
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-bold text-slate-600 bg-slate-100 px-2.5 py-1 rounded-md">
                        {enquiry.enquiry_number}
                      </span>
                      <span
                        className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold border ${cfg.bg} ${cfg.text} ${cfg.border}`}
                      >
                        <StatusIcon className="w-3.5 h-3.5" />
                        {cfg.label}
                      </span>
                    </div>

                    {/* Vehicle Info */}
                    <div className="flex items-center gap-3 pt-1">
                      <div className="w-14 h-14 rounded-xl bg-slate-100 flex-shrink-0 overflow-hidden relative border border-slate-200">
                        {enquiry.listing?.primary_image_url ? (
                          <Image
                            src={resolveMediaUrl(enquiry.listing.primary_image_url)}
                            alt={enquiry.listing.title || "Vehicle"}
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
                      <div className="min-w-0 flex-1">
                        <h4 className="font-bold text-slate-900 text-sm truncate">
                          {enquiry.listing?.title || "Vehicle Listing"}
                        </h4>
                        <p className="text-xs text-slate-500 mt-0.5">
                          Asking:{" "}
                          <span className="font-semibold text-slate-800">
                            {enquiry.currency} {parseFloat(enquiry.listing?.asking_price || "0").toLocaleString()}
                          </span>
                        </p>
                      </div>
                    </div>

                    {/* Finance Details Summary */}
                    <div className="bg-slate-50 rounded-xl p-3 grid grid-cols-2 gap-2 text-xs">
                      <div>
                        <span className="text-slate-400 block">Requested Loan</span>
                        <span className="font-bold text-indigo-700 text-sm">
                          {enquiry.currency} {parseFloat(enquiry.requested_loan_amount || "0").toLocaleString()}
                        </span>
                      </div>
                      <div>
                        <span className="text-slate-400 block">Tenure</span>
                        <span className="font-semibold text-slate-800">
                          {enquiry.loan_tenure_months} months
                        </span>
                      </div>
                      <div>
                        <span className="text-slate-400 block">Down Payment</span>
                        <span className="font-semibold text-slate-800">
                          {enquiry.currency} {parseFloat(enquiry.down_payment_amount || "0").toLocaleString()}
                        </span>
                      </div>
                      <div>
                        <span className="text-slate-400 block">Employment</span>
                        <span className="font-semibold text-slate-800 capitalize">
                          {enquiry.employment_status?.toLowerCase().replace("_", " ") || "Not specified"}
                        </span>
                      </div>
                    </div>

                    {/* Partner Referral Notice or Quotes */}
                    {enquiry.assigned_partner_name && (
                      <div className="rounded-xl p-2.5 bg-indigo-50/70 border border-indigo-100 flex items-center gap-2 text-xs text-indigo-900">
                        <Landmark className="w-4 h-4 text-indigo-600 flex-shrink-0" />
                        <span className="truncate">
                          Partner: <strong className="font-semibold">{enquiry.assigned_partner_name}</strong>
                        </span>
                      </div>
                    )}

                    {enquiry.buyer_visible_remarks && (
                      <div className="rounded-xl p-2.5 bg-slate-100 text-xs text-slate-700 italic border border-slate-200">
                        &quot;{enquiry.buyer_visible_remarks}&quot;
                      </div>
                    )}
                  </div>

                  {/* Actions Bar */}
                  <div className="p-3 bg-slate-50 border-t border-slate-100 flex items-center justify-between gap-2">
                    <button
                      onClick={() => {
                        setSelectedEnquiry(enquiry);
                        setShowDetailModal(true);
                      }}
                      className="text-xs font-semibold text-indigo-600 hover:text-indigo-800 hover:underline inline-flex items-center gap-1 cursor-pointer"
                    >
                      View Details
                      <ChevronRight className="w-3.5 h-3.5" />
                    </button>

                    {canCancel(enquiry) && (
                      <button
                        onClick={() => {
                          setSelectedEnquiry(enquiry);
                          setShowCancelModal(true);
                        }}
                        className="text-xs font-medium text-rose-600 hover:text-rose-800 cursor-pointer"
                      >
                        Cancel
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )
      ) : filteredInsurance.length === 0 ? (
        <div className="text-center py-16 bg-white rounded-2xl border border-slate-200 p-8 shadow-sm">
          <Shield className="w-12 h-12 text-slate-300 mx-auto mb-4" />
          <h3 className="text-lg font-bold text-slate-800">No insurance enquiries found</h3>
          <p className="text-slate-500 text-sm max-w-md mx-auto mt-1 mb-6">
            You haven&apos;t requested any insurance quotes yet. Request quotes from verified insurance underwriters directly for any vehicle.
          </p>
          <button
            onClick={() => setShowInsuranceModal(true)}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-cyan-600 text-white font-medium text-sm hover:bg-cyan-700 cursor-pointer shadow-sm"
          >
            <Plus className="w-4 h-4" />
            Request Insurance Quote
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-6">
          {filteredInsurance.map((enquiry) => {
            const cfg = STATUS_CONFIG[enquiry.status] || STATUS_CONFIG.SUBMITTED;
            const StatusIcon = cfg.icon;
            return (
              <div
                key={enquiry.id}
                className="bg-white rounded-2xl border border-slate-200 hover:border-cyan-300 shadow-sm hover:shadow-md transition-all duration-200 overflow-hidden flex flex-col justify-between"
              >
                <div className="p-5 space-y-4">
                  {/* Header: Enquiry Number & Status Badge */}
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-xs font-bold text-slate-600 bg-slate-100 px-2.5 py-1 rounded-md">
                      {enquiry.enquiry_number}
                    </span>
                    <span
                      className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold border ${cfg.bg} ${cfg.text} ${cfg.border}`}
                    >
                      <StatusIcon className="w-3.5 h-3.5" />
                      {cfg.label}
                    </span>
                  </div>

                  {/* Vehicle Info */}
                  <div className="flex items-center gap-3 pt-1">
                    <div className="w-14 h-14 rounded-xl bg-slate-100 flex-shrink-0 overflow-hidden relative border border-slate-200">
                      {enquiry.listing?.primary_image_url ? (
                        <Image
                          src={resolveMediaUrl(enquiry.listing.primary_image_url)}
                          alt={enquiry.listing.title || "Vehicle"}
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
                    <div className="min-w-0 flex-1">
                      <h4 className="font-bold text-slate-900 text-sm truncate">
                        {enquiry.listing?.title || "Vehicle Listing"}
                      </h4>
                      <p className="text-xs text-slate-500 mt-0.5">
                        Vehicle: {enquiry.listing?.year} {enquiry.listing?.make?.name} {enquiry.listing?.model}
                      </p>
                    </div>
                  </div>

                  {/* Insurance Details Summary */}
                  <div className="bg-slate-50 rounded-xl p-3 grid grid-cols-2 gap-2 text-xs">
                    <div>
                      <span className="text-slate-400 block">Coverage</span>
                      <span className="font-bold text-cyan-800">
                        {enquiry.insurance_type_display || enquiry.insurance_type?.replace(/_/g, " ")}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Vehicle Usage</span>
                      <span className="font-semibold text-slate-800 capitalize">
                        {enquiry.vehicle_usage_display || enquiry.vehicle_usage?.toLowerCase()}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Annual Mileage</span>
                      <span className="font-semibold text-slate-800">
                        {enquiry.estimated_annual_mileage.toLocaleString()} mi/yr
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">NCB Bonus</span>
                      <span className="font-semibold text-slate-800">
                        {enquiry.no_claims_bonus_years} Years
                      </span>
                    </div>
                  </div>

                  {/* Partner Referral Notice */}
                  {enquiry.assigned_partner_name && (
                    <div className="rounded-xl p-2.5 bg-cyan-50/70 border border-cyan-100 flex items-center gap-2 text-xs text-cyan-900">
                      <Shield className="w-4 h-4 text-cyan-600 flex-shrink-0" />
                      <span className="truncate">
                        Underwriter: <strong className="font-semibold">{enquiry.assigned_partner_name}</strong>
                      </span>
                    </div>
                  )}

                  {enquiry.buyer_visible_remarks && (
                    <div className="rounded-xl p-2.5 bg-slate-100 text-xs text-slate-700 italic border border-slate-200">
                      &quot;{enquiry.buyer_visible_remarks}&quot;
                    </div>
                  )}
                </div>

                {/* Actions Bar */}
                <div className="p-3 bg-slate-50 border-t border-slate-100 flex items-center justify-between gap-2">
                  <button
                    onClick={() => {
                      setSelectedEnquiry(enquiry);
                      setShowDetailModal(true);
                    }}
                    className="text-xs font-semibold text-cyan-700 hover:text-cyan-900 hover:underline inline-flex items-center gap-1 cursor-pointer"
                  >
                    View Details
                    <ChevronRight className="w-3.5 h-3.5" />
                  </button>

                  {canCancel(enquiry) && (
                    <button
                      onClick={() => {
                        setSelectedEnquiry(enquiry);
                        setShowCancelModal(true);
                      }}
                      className="text-xs font-medium text-rose-600 hover:text-rose-800 cursor-pointer"
                    >
                      Cancel
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: New Finance Enquiry */}
      {/* ========================================================================= */}
      {showFinanceModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-xl w-full p-6 shadow-2xl space-y-5 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2 text-indigo-700 font-bold text-lg">
                <Landmark className="w-5 h-5" />
                New Vehicle Finance Enquiry
              </div>
              <button
                onClick={() => setShowFinanceModal(false)}
                className="text-slate-400 hover:text-slate-600 p-1"
              >
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleFinanceSubmit} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Select Vehicle Listing <span className="text-rose-500">*</span>
                </label>
                <select
                  value={finVehicleId}
                  onChange={(e) => handleFinVehicleChange(e.target.value)}
                  required
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2.5 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500"
                >
                  <option value="">-- Choose from available marketplace vehicles --</option>
                  {availableVehicles.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.title} ({v.currency || "GBP"} {parseFloat(String(v.price || "0")).toLocaleString()})
                    </option>
                  ))}
                </select>
                {availableVehicles.length === 0 && (
                  <p className="text-xs text-amber-600 mt-1">
                    No approved vehicles found. You can browse the marketplace to view listings first.
                  </p>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Requested Loan Amount <span className="text-rose-500">*</span>
                  </label>
                  <div className="relative">
                    <span className="absolute left-3 top-2.5 text-slate-400 text-sm font-semibold">£/₹</span>
                    <input
                      type="number"
                      step="100"
                      min="100"
                      value={finLoanAmount}
                      onChange={(e) => setFinLoanAmount(e.target.value)}
                      required
                      placeholder="e.g. 15000"
                      className="w-full text-sm border border-slate-300 rounded-xl pl-8 pr-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500"
                    />
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Down Payment Amount
                  </label>
                  <div className="relative">
                    <span className="absolute left-3 top-2.5 text-slate-400 text-sm font-semibold">£/₹</span>
                    <input
                      type="number"
                      step="50"
                      min="0"
                      value={finDownPayment}
                      onChange={(e) => setFinDownPayment(e.target.value)}
                      placeholder="e.g. 2000"
                      className="w-full text-sm border border-slate-300 rounded-xl pl-8 pr-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500"
                    />
                  </div>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Loan Tenure (Months)
                  </label>
                  <select
                    value={finTenureMonths}
                    onChange={(e) => setFinTenureMonths(e.target.value)}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500"
                  >
                    <option value="12">12 Months (1 Year)</option>
                    <option value="24">24 Months (2 Years)</option>
                    <option value="36">36 Months (3 Years)</option>
                    <option value="48">48 Months (4 Years)</option>
                    <option value="60">60 Months (5 Years)</option>
                    <option value="72">72 Months (6 Years)</option>
                    <option value="84">84 Months (7 Years)</option>
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Employment Status
                  </label>
                  <select
                    value={finEmployment}
                    onChange={(e) => setFinEmployment(e.target.value as EmploymentStatus)}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500"
                  >
                    <option value="EMPLOYED">Employed Full-Time</option>
                    <option value="SELF_EMPLOYED">Self-Employed / Contractor</option>
                    <option value="BUSINESS_OWNER">Business Owner</option>
                    <option value="RETIRED">Retired</option>
                    <option value="OTHER">Other</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Annual Income Range
                  </label>
                  <select
                    value={finAnnualIncome}
                    onChange={(e) => setFinAnnualIncome(e.target.value)}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500"
                  >
                    <option value="Under £20,000">Under £20,000 / ₹4,00,000</option>
                    <option value="£20,000 - £35,000">£20,000 - £35,000 / ₹4L - ₹8L</option>
                    <option value="£35,000 - £50,000">£35,000 - £50,000 / ₹8L - ₹12L</option>
                    <option value="£50,000 - £80,000">£50,000 - £80,000 / ₹12L - ₹20L</option>
                    <option value="Over £80,000">Over £80,000 / ₹20,00,000+</option>
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Contact Phone Number
                  </label>
                  <input
                    type="tel"
                    value={finPhone}
                    onChange={(e) => setFinPhone(e.target.value)}
                    placeholder="+44 7123 456789"
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Additional Notes or Preferences
                </label>
                <textarea
                  rows={2}
                  value={finNotes}
                  onChange={(e) => setFinNotes(e.target.value)}
                  placeholder="e.g. Prefer PCP structure with balloon payment, or balloon-free HP..."
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500"
                />
              </div>

              <div className="flex items-center justify-end gap-3 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => setShowFinanceModal(false)}
                  className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={finSubmitting}
                  className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
                >
                  {finSubmitting && <RefreshCw className="w-4 h-4 animate-spin" />}
                  Submit Application
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: New Insurance Enquiry */}
      {/* ========================================================================= */}
      {showInsuranceModal && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-xl w-full p-6 shadow-2xl space-y-5 max-h-[90vh] overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2 text-cyan-700 font-bold text-lg">
                <Shield className="w-5 h-5" />
                Request Insurance Quote
              </div>
              <button
                onClick={() => setShowInsuranceModal(false)}
                className="text-slate-400 hover:text-slate-600 p-1"
              >
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            <form onSubmit={handleInsuranceSubmit} className="space-y-4">
              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Select Vehicle Listing <span className="text-rose-500">*</span>
                </label>
                <select
                  value={insVehicleId}
                  onChange={(e) => setInsVehicleId(e.target.value)}
                  required
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2.5 bg-white text-slate-800 focus:ring-2 focus:ring-cyan-500"
                >
                  <option value="">-- Choose from available marketplace vehicles --</option>
                  {availableVehicles.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.title} ({v.year || "Vehicle"})
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Insurance Coverage Type <span className="text-rose-500">*</span>
                  </label>
                  <select
                    value={insType}
                    onChange={(e) => setInsType(e.target.value as InsuranceType)}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  >
                    <option value="COMPREHENSIVE">Comprehensive</option>
                    <option value="THIRD_PARTY_FIRE_THEFT">Third Party, Fire & Theft</option>
                    <option value="THIRD_PARTY_ONLY">Third Party Only</option>
                    <option value="GAP_INSURANCE">GAP Insurance (Asset Protection)</option>
                  </select>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Vehicle Usage <span className="text-rose-500">*</span>
                  </label>
                  <select
                    value={insUsage}
                    onChange={(e) => setInsUsage(e.target.value as VehicleUsage)}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  >
                    <option value="PERSONAL">Social, Domestic & Pleasure</option>
                    <option value="COMMUTE">Commuting to Single Place of Work</option>
                    <option value="BUSINESS">Business Use (Driver Only)</option>
                    <option value="COMMERCIAL">Commercial / Fleet Use</option>
                  </select>
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Est. Annual Mileage
                  </label>
                  <input
                    type="number"
                    step="500"
                    min="1000"
                    max="100000"
                    value={insMileage}
                    onChange={(e) => setInsMileage(e.target.value)}
                    required
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  />
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    License Held (Years)
                  </label>
                  <input
                    type="number"
                    min="0"
                    max="70"
                    value={insLicenseYears}
                    onChange={(e) => setInsLicenseYears(e.target.value)}
                    required
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  />
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    No Claims Bonus (Years)
                  </label>
                  <input
                    type="number"
                    min="0"
                    max="20"
                    value={insNcbYears}
                    onChange={(e) => setInsNcbYears(e.target.value)}
                    required
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  />
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Preferred Cover Start Date
                  </label>
                  <input
                    type="date"
                    value={insStartDate}
                    onChange={(e) => setInsStartDate(e.target.value)}
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  />
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Contact Phone Number
                  </label>
                  <input
                    type="tel"
                    value={insPhone}
                    onChange={(e) => setInsPhone(e.target.value)}
                    placeholder="+44 7123 456789"
                    className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-cyan-500"
                  />
                </div>
              </div>

              <div>
                <label className="block text-xs font-bold text-slate-700 mb-1">
                  Additional Notes or Driving Convictions/Modifications
                </label>
                <textarea
                  rows={2}
                  value={insNotes}
                  onChange={(e) => setInsNotes(e.target.value)}
                  placeholder="e.g. Parked overnight on secure driveway, immobiliser fitted..."
                  className="w-full text-sm border border-slate-300 rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-cyan-500"
                />
              </div>

              <div className="flex items-center justify-end gap-3 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => setShowInsuranceModal(false)}
                  className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={insSubmitting}
                  className="px-5 py-2 rounded-xl bg-cyan-600 hover:bg-cyan-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
                >
                  {insSubmitting && <RefreshCw className="w-4 h-4 animate-spin" />}
                  Submit Quote Request
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: Cancel Enquiry Confirmation */}
      {/* ========================================================================= */}
      {showCancelModal && selectedEnquiry && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60 backdrop-blur-sm animate-fade-in">
          <div className="bg-white rounded-2xl max-w-md w-full p-6 shadow-2xl space-y-4">
            <div className="flex items-center gap-3 text-rose-600 font-bold text-lg">
              <Ban className="w-6 h-6" />
              Cancel Enquiry
            </div>
            <p className="text-sm text-slate-600">
              Are you sure you want to cancel enquiry{" "}
              <strong className="text-slate-900 font-mono">{selectedEnquiry.enquiry_number}</strong>? Once cancelled, referral processing will halt.
            </p>

            <div>
              <label className="block text-xs font-bold text-slate-700 mb-1">
                Reason for Cancellation (Optional)
              </label>
              <textarea
                rows={2}
                value={cancelReason}
                onChange={(e) => setCancelReason(e.target.value)}
                placeholder="e.g. Arranged alternative financing, purchased different car..."
                className="w-full text-sm border border-slate-300 rounded-xl p-2.5 text-slate-800 focus:ring-2 focus:ring-rose-500"
              />
            </div>

            <div className="flex items-center justify-end gap-3 pt-2">
              <button
                type="button"
                onClick={() => {
                  setShowCancelModal(false);
                  setSelectedEnquiry(null);
                }}
                className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer"
              >
                Keep Active
              </button>
              <button
                type="button"
                onClick={handleCancelEnquiry}
                disabled={cancelLoading}
                className="px-5 py-2 rounded-xl bg-rose-600 hover:bg-rose-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
              >
                {cancelLoading && <RefreshCw className="w-4 h-4 animate-spin" />}
                Confirm Cancellation
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ========================================================================= */}
      {/* Modal: View Full Details */}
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
                  Submitted on {new Date(selectedEnquiry.created_at).toLocaleDateString()} at{" "}
                  {new Date(selectedEnquiry.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}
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
              <div className="w-16 h-16 rounded-xl bg-white border border-slate-200 overflow-hidden relative flex-shrink-0">
                {selectedEnquiry.listing?.primary_image_url ? (
                  <Image
                    src={resolveMediaUrl(selectedEnquiry.listing.primary_image_url)}
                    alt={selectedEnquiry.listing.title || "Vehicle"}
                    fill
                    className="object-cover"
                    sizes="64px"
                  />
                ) : (
                  <div className="w-full h-full flex items-center justify-center text-slate-400">
                    <Car className="w-6 h-6" />
                  </div>
                )}
              </div>
              <div className="flex-1 min-w-0">
                <h4 className="font-bold text-slate-900 text-sm">{selectedEnquiry.listing?.title}</h4>
                <p className="text-xs text-slate-500 mt-0.5">
                  VIN: {selectedEnquiry.listing?.vin || "Not recorded"} | Reg: {selectedEnquiry.listing?.registration_number || "N/A"}
                </p>
                <p className="text-xs text-indigo-700 font-bold mt-1">
                  Listing Price: {selectedEnquiry.currency} {parseFloat(selectedEnquiry.listing?.asking_price || "0").toLocaleString()}
                </p>
              </div>
            </div>

            {/* Application Data Grid */}
            {"requested_loan_amount" in selectedEnquiry ? (
              // Finance Details
              <div className="space-y-3">
                <h5 className="text-xs font-bold text-slate-700 uppercase tracking-wider">Loan Application Terms</h5>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 bg-slate-50 p-3.5 rounded-xl text-xs border border-slate-200">
                  <div>
                    <span className="text-slate-400 block">Requested Loan</span>
                    <span className="font-bold text-indigo-700 text-sm">
                      {selectedEnquiry.currency} {parseFloat(selectedEnquiry.requested_loan_amount || "0").toLocaleString()}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Down Payment</span>
                    <span className="font-semibold text-slate-800">
                      {selectedEnquiry.currency} {parseFloat(selectedEnquiry.down_payment_amount || "0").toLocaleString()}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Tenure</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.loan_tenure_months} Months</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Employment Status</span>
                    <span className="font-semibold text-slate-800 capitalize">
                      {selectedEnquiry.employment_status?.toLowerCase().replace("_", " ")}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Income Range</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.annual_income_range || "N/A"}</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Contact Phone</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.buyer_phone || "Not provided"}</span>
                  </div>
                </div>
              </div>
            ) : (
              // Insurance Details
              <div className="space-y-3">
                <h5 className="text-xs font-bold text-slate-700 uppercase tracking-wider">Underwriting Requirements</h5>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-3 bg-slate-50 p-3.5 rounded-xl text-xs border border-slate-200">
                  <div>
                    <span className="text-slate-400 block">Coverage Type</span>
                    <span className="font-bold text-cyan-800">
                      {selectedEnquiry.insurance_type_display || selectedEnquiry.insurance_type}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Vehicle Usage</span>
                    <span className="font-semibold text-slate-800">
                      {selectedEnquiry.vehicle_usage_display || selectedEnquiry.vehicle_usage}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Est. Annual Mileage</span>
                    <span className="font-semibold text-slate-800">
                      {selectedEnquiry.estimated_annual_mileage.toLocaleString()} miles
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">License Held</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.driver_license_years} Years</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">No Claims Bonus</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.no_claims_bonus_years} Years</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Start Date</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.coverage_start_date || "Immediate"}</span>
                  </div>
                </div>
              </div>
            )}

            {/* Partner Decision & Quote Section */}
            {selectedEnquiry.partner_quote_details && Object.keys(selectedEnquiry.partner_quote_details).length > 0 && (
              <div className="p-4 rounded-xl bg-emerald-50 border border-emerald-200 space-y-2">
                <div className="flex items-center gap-2 text-emerald-800 font-bold text-sm">
                  <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                  Partner Quote Offer
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
                  {Object.entries(selectedEnquiry.partner_quote_details).map(([key, val]) => (
                    <div key={key} className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block capitalize">{key.replace(/_/g, " ")}</span>
                      <span className="font-bold text-slate-800">{String(val)}</span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Remarks / Notes */}
            {selectedEnquiry.buyer_visible_remarks && (
              <div className="p-3.5 bg-slate-50 border border-slate-200 rounded-xl space-y-1">
                <span className="text-xs font-bold text-slate-700 block">Partner & Desk Remarks:</span>
                <p className="text-xs text-slate-600 leading-relaxed">{selectedEnquiry.buyer_visible_remarks}</p>
              </div>
            )}

            {selectedEnquiry.cancellation_reason && (
              <div className="p-3.5 bg-rose-50 border border-rose-200 rounded-xl space-y-1">
                <span className="text-xs font-bold text-rose-800 block">Cancellation Reason:</span>
                <p className="text-xs text-rose-700">{selectedEnquiry.cancellation_reason}</p>
              </div>
            )}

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

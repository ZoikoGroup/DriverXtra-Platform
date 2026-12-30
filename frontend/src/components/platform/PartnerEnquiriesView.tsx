"use client";

import React, { useState, useEffect, useCallback } from "react";
import {
  api,
  ApiError,
  PartnerPortalEnquiry,
  PartnerQuoteCreatePayload,
  PartnerQuoteReviewStatus,
} from "@/lib/api/client";
import {
  formatEnquiryAnnualDistance,
  formatFICountryName,
  formatFIMonetaryAmount,
  formatPartnerQuoteOneLiner,
  getFIQuoteTaxNote,
  isSupportedFICurrency,
  resolveEnquiryCountry,
  resolveEnquiryCurrency,
} from "@/lib/fi-currency";
import {
  Search,
  RefreshCw,
  FileText,
  Clock,
  CheckCircle2,
  XCircle,
  Send,
  Shield,
  Car,
  AlertTriangle,
  Eye,
  X,
} from "lucide-react";

const STATUS_BADGE: Record<string, string> = {
  REFERRED: "bg-sky-50 text-sky-800 border-sky-200",
  IN_PROGRESS: "bg-indigo-50 text-indigo-800 border-indigo-200",
  PARTNER_RESPONDED: "bg-amber-50 text-amber-800 border-amber-200",
  APPROVED: "bg-emerald-100 text-emerald-900 border-emerald-300",
  COMPLETED: "bg-slate-900 text-white border-slate-900",
  REJECTED: "bg-rose-50 text-rose-800 border-rose-200",
  CANCELLED: "bg-slate-100 text-slate-600 border-slate-200",
};

const QUOTE_STATUS_BADGE: Record<PartnerQuoteReviewStatus, string> = {
  PENDING_STAFF_REVIEW: "bg-amber-50 text-amber-800 border-amber-200",
  APPROVED_FOR_BUYER: "bg-emerald-50 text-emerald-800 border-emerald-200",
  REJECTED_BY_STAFF: "bg-rose-50 text-rose-800 border-rose-200",
  WITHDRAWN: "bg-slate-100 text-slate-600 border-slate-200",
  SUPERSEDED: "bg-slate-100 text-slate-500 border-slate-200",
  EXPIRED: "bg-slate-100 text-slate-500 border-slate-200",
};

export default function PartnerEnquiriesView() {
  const [enquiries, setEnquiries] = useState<PartnerPortalEnquiry[]>([]);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [typeFilter, setTypeFilter] = useState<string>("ALL");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");
  const [searchTerm, setSearchTerm] = useState("");

  const [selected, setSelected] = useState<PartnerPortalEnquiry | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);

  // Action states inside drawer/modal
  const [actionBusy, setActionBusy] = useState(false);
  const [actionNotes, setActionNotes] = useState("");
  const [declineReason, setDeclineReason] = useState("");
  const [showDeclineBox, setShowDeclineBox] = useState(false);
  const [newStatus, setNewStatus] = useState("IN_PROGRESS");

  // Quote submission form
  const [showQuoteForm, setShowQuoteForm] = useState(false);
  const [externalRef, setExternalRef] = useState("");
  const [validUntil, setValidUntil] = useState("");
  const [conditions, setConditions] = useState("");
  const [partnerRemarks, setPartnerRemarks] = useState("");
  // Finance fields
  const [offeredLoanAmount, setOfferedLoanAmount] = useState("");
  const [depositRequired, setDepositRequired] = useState("");
  const [interestRate, setInterestRate] = useState("");
  const [aprPercent, setAprPercent] = useState("");
  const [loanTermMonths, setLoanTermMonths] = useState("36");
  const [monthlyInstalment, setMonthlyInstalment] = useState("");
  const [arrangementFee, setArrangementFee] = useState("0");
  const [totalPayable, setTotalPayable] = useState("");
  // Insurance fields
  const [annualPremium, setAnnualPremium] = useState("");
  const [monthlyPremium, setMonthlyPremium] = useState("");
  const [excessAmount, setExcessAmount] = useState("");
  const [policyTermMonths, setPolicyTermMonths] = useState("12");
  const [insurerName, setInsurerName] = useState("");
  const [coverageSummaryText, setCoverageSummaryText] = useState("");
  const [quoteErrorMsg, setQuoteErrorMsg] = useState<string | null>(null);

  const loadEnquiries = useCallback(async () => {
    try {
      setLoading(true);
      setErrorMsg(null);
      const res = await api.financeInsurance.partner.listEnquiries({
        enquiry_type: typeFilter,
        status: statusFilter,
        search: searchTerm.trim() || undefined,
      });
      setEnquiries(res.results || []);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to load referred enquiries.");
    } finally {
      setLoading(false);
    }
  }, [typeFilter, statusFilter, searchTerm]);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        void loadEnquiries();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadEnquiries]);

  const openDetail = async (item: PartnerPortalEnquiry) => {
    try {
      setLoadingDetail(true);
      setErrorMsg(null);
      setSuccessMsg(null);
      setShowDeclineBox(false);
      setShowQuoteForm(false);
      const full = await api.financeInsurance.partner.getEnquiry(item.enquiry_type, item.id);
      setSelected(full);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to load enquiry details.");
    } finally {
      setLoadingDetail(false);
    }
  };

  const handleAccept = async () => {
    if (!selected) return;
    try {
      setActionBusy(true);
      setErrorMsg(null);
      const res = await api.financeInsurance.partner.acceptEnquiry(
        selected.enquiry_type,
        selected.id,
        actionNotes.trim()
      );
      setSelected(res.enquiry);
      setActionNotes("");
      setSuccessMsg("Referral accepted and moved to Under Partner Review.");
      await loadEnquiries();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to accept referral.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleDecline = async () => {
    if (!selected) return;
    if (!declineReason.trim()) {
      setErrorMsg("Please provide a reason for declining this referral.");
      return;
    }
    try {
      setActionBusy(true);
      setErrorMsg(null);
      const res = await api.financeInsurance.partner.declineEnquiry(
        selected.enquiry_type,
        selected.id,
        declineReason.trim()
      );
      setSelected(res.enquiry);
      setDeclineReason("");
      setShowDeclineBox(false);
      setSuccessMsg("Referral declined. DriverXtra staff have been notified.");
      await loadEnquiries();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to decline referral.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleStatusUpdate = async () => {
    if (!selected) return;
    try {
      setActionBusy(true);
      setErrorMsg(null);
      const res = await api.financeInsurance.partner.updateEnquiryStatus(
        selected.enquiry_type,
        selected.id,
        { new_status: newStatus, notes: actionNotes.trim() }
      );
      setSelected(res.enquiry);
      setActionNotes("");
      setSuccessMsg(`Enquiry status updated to ${res.enquiry.status}.`);
      await loadEnquiries();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to update enquiry status.");
    } finally {
      setActionBusy(false);
    }
  };

  const handleQuoteSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selected) return;
    setQuoteErrorMsg(null);
    setErrorMsg(null);
    if (!validUntil) {
      const msg = "Please select a quote validity date.";
      setQuoteErrorMsg(msg);
      setErrorMsg(msg);
      return;
    }

    const enquiryCurr = resolveEnquiryCurrency(selected);
    if (!isSupportedFICurrency(enquiryCurr)) {
      const msg = `Cannot submit quote: enquiry currency "${enquiryCurr || "MISSING"}" is unsupported (only INR and GBP are supported).`;
      setQuoteErrorMsg(msg);
      setErrorMsg(msg);
      return;
    }

    const payload: PartnerQuoteCreatePayload = {
      external_reference: externalRef.trim(),
      currency: enquiryCurr,
      valid_until: validUntil,
      conditions: conditions.trim(),
      partner_remarks: partnerRemarks.trim(),
    };

    if (selected.enquiry_type === "FINANCE") {
      const termNum = Number(loanTermMonths);
      const aprNum = Number(aprPercent);
      if (!offeredLoanAmount || Number(offeredLoanAmount) < 1 || !monthlyInstalment || Number(monthlyInstalment) < 1) {
        const msg = "Offered loan amount and monthly instalment must be at least 1.00.";
        setQuoteErrorMsg(msg);
        setErrorMsg(msg);
        return;
      }
      if (aprPercent === "" || Number.isNaN(aprNum) || aprNum < 0 || aprNum > 99.99 || !Number.isInteger(termNum) || termNum < 6 || termNum > 120) {
        const msg = "APR % must be between 0 and 99.99, and loan term must be between 6 and 120 months.";
        setQuoteErrorMsg(msg);
        setErrorMsg(msg);
        return;
      }
      payload.offered_loan_amount = offeredLoanAmount;
      if (depositRequired !== "") payload.deposit_required = depositRequired;
      if (interestRate !== "") payload.interest_rate_percent = interestRate;
      payload.apr_percent = aprPercent;
      payload.loan_term_months = termNum;
      payload.monthly_instalment = monthlyInstalment;
      if (arrangementFee !== "") payload.arrangement_fee = arrangementFee;
      if (totalPayable !== "") payload.total_payable = totalPayable;
    } else {
      const termNum = Number(policyTermMonths);
      const excessNum = Number(excessAmount);
      if (!annualPremium || Number(annualPremium) < 1) {
        const msg = "Annual premium must be at least 1.00.";
        setQuoteErrorMsg(msg);
        setErrorMsg(msg);
        return;
      }
      if (excessAmount === "" || Number.isNaN(excessNum) || excessNum < 0) {
        const msg = "Excess amount is required and must be 0 or greater.";
        setQuoteErrorMsg(msg);
        setErrorMsg(msg);
        return;
      }
      if (!Number.isInteger(termNum) || termNum < 1 || termNum > 60) {
        const msg = "Policy term must be between 1 and 60 months.";
        setQuoteErrorMsg(msg);
        setErrorMsg(msg);
        return;
      }
      payload.annual_premium = annualPremium;
      payload.excess_amount = excessAmount;
      payload.policy_term_months = termNum;
      if (monthlyPremium !== "" && Number(monthlyPremium) >= 1) {
        payload.monthly_premium = monthlyPremium;
      }
      if (insurerName.trim()) {
        payload.insurer_name = insurerName.trim();
      }
      const rawCoverage = coverageSummaryText.trim();
      if (rawCoverage) {
        if (rawCoverage.startsWith("{")) {
          try {
            const parsed = JSON.parse(rawCoverage);
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
              payload.coverage_summary = parsed as Record<string, unknown>;
            } else {
              payload.coverage_summary = { summary: rawCoverage };
            }
          } catch {
            payload.coverage_summary = { summary: rawCoverage };
          }
        } else {
          payload.coverage_summary = { summary: rawCoverage };
        }
      }
    }

    try {
      setActionBusy(true);
      await api.financeInsurance.partner.submitQuote(selected.enquiry_type, selected.id, payload);
      const refreshed = await api.financeInsurance.partner.getEnquiry(selected.enquiry_type, selected.id);
      setSelected(refreshed);
      setShowQuoteForm(false);
      setQuoteErrorMsg(null);
      setCoverageSummaryText("");
      setSuccessMsg("Quote submitted and queued for DriverXtra staff review (PENDING_STAFF_REVIEW).");
      await loadEnquiries();
    } catch (err: unknown) {
      let msg = "Failed to submit quote.";
      if (err instanceof ApiError) {
        if (err.details && typeof err.details === "object" && !Array.isArray(err.details)) {
          const fieldParts = Object.entries(err.details)
            .filter(([key]) => key !== "detail")
            .map(([key, val]) => `${key.replace(/_/g, " ")}: ${Array.isArray(val) ? val.join(", ") : String(val)}`);
          msg = fieldParts.length > 0 ? fieldParts.join(" · ") : err.message;
        } else {
          msg = err.message;
        }
      }
      setQuoteErrorMsg(msg);
      setErrorMsg(msg);
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-black text-slate-900">Assigned F&amp;I Referrals</h1>
          <p className="text-xs text-slate-600 mt-1">
            View enquiries explicitly referred to your partner organisation. Buyer contact details remain masked unless the buyer granted consent.
          </p>
        </div>
        <button
          type="button"
          onClick={loadEnquiries}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-xs font-bold text-slate-700"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {errorMsg && (
        <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs">
          {errorMsg}
        </div>
      )}
      {successMsg && (
        <div className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs">
          {successMsg}
        </div>
      )}

      {/* Filters */}
      <div className="bg-white rounded-2xl border border-slate-200 p-4 flex flex-wrap items-center gap-3">
        <div className="relative flex-1 min-w-[200px]">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            value={searchTerm}
            onChange={(e) => setSearchTerm(e.target.value)}
            placeholder="Search enquiry #, vehicle make/model..."
            className="w-full pl-9 pr-3 py-2 text-xs rounded-xl border border-slate-200 focus:outline-none focus:ring-2 focus:ring-slate-900"
          />
        </div>
        <select
          value={typeFilter}
          onChange={(e) => setTypeFilter(e.target.value)}
          className="px-3 py-2 text-xs rounded-xl border border-slate-200 bg-white"
        >
          <option value="ALL">All Types</option>
          <option value="FINANCE">Finance Only</option>
          <option value="INSURANCE">Insurance Only</option>
        </select>
        <select
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="px-3 py-2 text-xs rounded-xl border border-slate-200 bg-white"
        >
          <option value="ALL">All Statuses</option>
          <option value="REFERRED">Referred (Awaiting Accept)</option>
          <option value="IN_PROGRESS">In Progress</option>
          <option value="PARTNER_RESPONDED">Quote Submitted</option>
          <option value="APPROVED">Approved for Buyer</option>
          <option value="COMPLETED">Completed</option>
          <option value="REJECTED">Declined / Rejected</option>
          <option value="CANCELLED">Cancelled</option>
        </select>
      </div>

      {/* Enquiry List */}
      <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden">
        {loading ? (
          <div className="p-8 text-center text-xs text-slate-500">Loading assigned referrals...</div>
        ) : enquiries.length === 0 ? (
          <div className="p-10 text-center text-xs text-slate-500">
            No referred enquiries match your current filters.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead className="bg-slate-50 border-b border-slate-200 text-[11px] uppercase tracking-wider text-slate-500">
                <tr>
                  <th className="py-3 px-4 font-bold">Enquiry</th>
                  <th className="py-3 px-4 font-bold">Vehicle</th>
                  <th className="py-3 px-4 font-bold">Buyer</th>
                  <th className="py-3 px-4 font-bold">Status</th>
                  <th className="py-3 px-4 font-bold">SLA / Quotes</th>
                  <th className="py-3 px-4 font-bold text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100 text-xs">
                {enquiries.map((item) => (
                  <tr key={`${item.enquiry_type}-${item.id}`} className="hover:bg-slate-50/70">
                    <td className="py-3 px-4">
                      <div className="font-mono font-bold text-slate-900">{item.enquiry_number}</div>
                      <span className="inline-flex items-center gap-1 mt-1 px-2 py-0.5 rounded-md bg-slate-100 text-slate-700 text-[10px] font-bold">
                        {item.enquiry_type === "FINANCE" ? <Car className="w-3 h-3" /> : <Shield className="w-3 h-3" />}
                        {item.enquiry_type}
                      </span>
                    </td>
                    <td className="py-3 px-4 text-slate-700">
                      <div className="font-semibold">{item.listing?.title || "Vehicle Listing"}</div>
                      <div className="text-[11px] text-slate-500">
                        {resolveEnquiryCurrency(item) || "Currency unavailable"}
                        {resolveEnquiryCountry(item)
                          ? ` · ${formatFICountryName(resolveEnquiryCountry(item))}`
                          : ""}
                      </div>
                    </td>
                    <td className="py-3 px-4">
                      <div className="font-medium text-slate-800">{item.buyer_display_name}</div>
                      <div className="text-[11px] text-slate-500">
                        {item.share_contact_with_partner ? item.buyer_email || "Consent granted" : "Contact masked (no consent)"}
                      </div>
                    </td>
                    <td className="py-3 px-4">
                      <span className={`inline-block px-2.5 py-1 rounded-full border text-[10px] font-bold ${STATUS_BADGE[item.status] || "bg-slate-100 text-slate-700"}`}>
                        {item.status.replace(/_/g, " ")}
                      </span>
                    </td>
                    <td className="py-3 px-4">
                      {item.is_sla_overdue ? (
                        <span className="inline-flex items-center gap-1 text-rose-700 font-bold text-[11px]">
                          <AlertTriangle className="w-3.5 h-3.5" /> SLA Overdue
                        </span>
                      ) : (
                        <span className="inline-flex items-center gap-1 text-slate-600 text-[11px]">
                          <Clock className="w-3.5 h-3.5" /> {item.response_deadline_at ? new Date(item.response_deadline_at).toLocaleDateString() : "Active"}
                        </span>
                      )}
                      <div className="text-[11px] text-slate-500 mt-0.5">
                        Quotes: {item.quote_count} {item.latest_quote_status ? `(${item.latest_quote_status.replace(/_/g, " ")})` : ""}
                      </div>
                    </td>
                    <td className="py-3 px-4 text-right">
                      <button
                        type="button"
                        onClick={() => openDetail(item)}
                        className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg bg-slate-900 hover:bg-slate-800 text-white text-[11px] font-bold"
                      >
                        <Eye className="w-3.5 h-3.5" /> Manage
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Detail & Action Modal */}
      {(selected || loadingDetail) && (
        <div className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-sm flex items-center justify-center p-4 overflow-y-auto">
          <div className="bg-white rounded-2xl border border-slate-200 max-w-3xl w-full max-h-[90vh] overflow-y-auto shadow-2xl">
            {loadingDetail || !selected ? (
              <div className="p-10 text-center text-xs text-slate-500">Loading referral details...</div>
            ) : (
              <div className="p-6 space-y-5">
                <div className="flex items-start justify-between gap-4 border-b border-slate-100 pb-4">
                  <div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-black text-slate-900">{selected.enquiry_number}</span>
                      <span className="px-2 py-0.5 rounded bg-slate-100 text-[10px] font-bold text-slate-700">
                        {selected.enquiry_type}
                      </span>
                      <span className={`px-2.5 py-0.5 rounded-full border text-[10px] font-bold ${STATUS_BADGE[selected.status] || "bg-slate-100"}`}>
                        {selected.status.replace(/_/g, " ")}
                      </span>
                    </div>
                    <p className="text-xs text-slate-600 mt-1">
                      {selected.listing?.title || "Vehicle Enquiry"}
                      {resolveEnquiryCurrency(selected)
                        ? ` · Currency: ${resolveEnquiryCurrency(selected)}`
                        : " · Currency unavailable"}
                      {resolveEnquiryCountry(selected)
                        ? ` · Market: ${formatFICountryName(resolveEnquiryCountry(selected))}`
                        : ""}
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={() => setSelected(null)}
                    className="p-1.5 rounded-lg hover:bg-slate-100 text-slate-500"
                  >
                    <X className="w-4 h-4" />
                  </button>
                </div>

                {/* Buyer & Underwriting Info */}
                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                  <div className="p-4 rounded-xl bg-slate-50 border border-slate-200 space-y-1.5 text-xs">
                    <div className="text-[11px] font-bold uppercase tracking-wider text-slate-500">Applicant Details</div>
                    <div><strong>Buyer:</strong> {selected.buyer_display_name}</div>
                    <div>
                      <strong>Contact Consent:</strong>{" "}
                      {selected.share_contact_with_partner ? (
                        <span className="text-emerald-700 font-semibold">Granted by Buyer</span>
                      ) : (
                        <span className="text-amber-700 font-semibold">Masked (Staff-mediated only)</span>
                      )}
                    </div>
                    {selected.share_contact_with_partner ? (
                      <>
                        <div><strong>Email:</strong> {selected.buyer_email || "—"}</div>
                        <div><strong>Phone:</strong> {selected.buyer_phone || "—"}</div>
                      </>
                    ) : (
                      <p className="text-[11px] text-slate-500">
                        Direct contact details are hidden because the buyer did not opt into direct sharing.
                      </p>
                    )}
                  </div>

                  <div className="p-4 rounded-xl bg-slate-50 border border-slate-200 space-y-1.5 text-xs">
                    <div className="text-[11px] font-bold uppercase tracking-wider text-slate-500">Underwriting Summary</div>
                    {Object.entries(selected.underwriting || {}).map(([k, v]) => {
                      const curr = resolveEnquiryCurrency(selected);
                      const ctry = resolveEnquiryCountry(selected);
                      let displayVal = String(v ?? "—");
                      if ((k === "requested_loan_amount" || k === "down_payment_amount") && v !== null && v !== undefined) {
                        displayVal = formatFIMonetaryAmount(v as string | number, curr);
                      } else if (k === "estimated_annual_mileage" && typeof v === "number") {
                        displayVal = formatEnquiryAnnualDistance(v, curr, ctry);
                      }
                      return (
                        <div key={k} className="flex justify-between gap-2">
                          <span className="text-slate-600 capitalize">{k.replace(/_/g, " ")}:</span>
                          <span className="font-semibold text-slate-900">{displayVal}</span>
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Partner Action Controls */}
                <div className="p-4 rounded-xl border border-slate-200 space-y-3 bg-white">
                  <div className="text-xs font-bold text-slate-900">Partner Actions</div>

                  {selected.status === "REFERRED" && (
                    <div className="space-y-3">
                      <input
                        type="text"
                        value={actionNotes}
                        onChange={(e) => setActionNotes(e.target.value)}
                        placeholder="Optional acceptance / review notes..."
                        className="w-full px-3 py-2 text-xs rounded-xl border border-slate-200"
                      />
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          disabled={actionBusy}
                          onClick={handleAccept}
                          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-xs font-bold"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" /> Accept Referral
                        </button>
                        <button
                          type="button"
                          disabled={actionBusy}
                          onClick={() => setShowDeclineBox((v) => !v)}
                          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-rose-50 border border-rose-200 text-rose-700 hover:bg-rose-100 text-xs font-bold"
                        >
                          <XCircle className="w-3.5 h-3.5" /> Decline Referral
                        </button>
                      </div>
                      {showDeclineBox && (
                        <div className="flex gap-2 pt-1">
                          <input
                            type="text"
                            value={declineReason}
                            onChange={(e) => setDeclineReason(e.target.value)}
                            placeholder="Reason for declining (required)..."
                            className="flex-1 px-3 py-2 text-xs rounded-xl border border-rose-300"
                          />
                          <button
                            type="button"
                            disabled={actionBusy}
                            onClick={handleDecline}
                            className="px-4 py-2 rounded-xl bg-rose-600 text-white text-xs font-bold"
                          >
                            Confirm Decline
                          </button>
                        </div>
                      )}
                    </div>
                  )}

                  {["IN_PROGRESS", "PARTNER_RESPONDED"].includes(selected.status) && (
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        value={newStatus}
                        onChange={(e) => setNewStatus(e.target.value)}
                        className="px-3 py-2 text-xs rounded-xl border border-slate-200 bg-white"
                      >
                        <option value="IN_PROGRESS">In Progress</option>
                      </select>
                      <input
                        type="text"
                        value={actionNotes}
                        onChange={(e) => setActionNotes(e.target.value)}
                        placeholder="Status note for DriverXtra staff..."
                        className="flex-1 min-w-[180px] px-3 py-2 text-xs rounded-xl border border-slate-200"
                      />
                      <button
                        type="button"
                        disabled={actionBusy}
                        onClick={handleStatusUpdate}
                        className="px-3.5 py-2 rounded-xl bg-slate-800 text-white text-xs font-bold"
                      >
                        Update Status
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowQuoteForm((v) => !v)}
                        className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black"
                      >
                        <Send className="w-3.5 h-3.5" /> {showQuoteForm ? "Hide Quote Form" : "Submit / Revise Quote"}
                      </button>
                    </div>
                  )}
                </div>

                {/* Quote Submission Form */}
                {showQuoteForm && (
                  <form onSubmit={handleQuoteSubmit} className="p-4 rounded-xl bg-amber-50/50 border border-amber-200 space-y-3 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-bold text-slate-900">
                        Submit Indicative {selected.enquiry_type === "FINANCE" ? "Finance" : "Insurance"} Quote
                      </span>
                      <span className="text-[11px] text-amber-800 font-semibold">
                        Enters PENDING_STAFF_REVIEW before buyer visibility
                      </span>
                    </div>
                    <p className="text-[11px] text-amber-900/90">
                      {getFIQuoteTaxNote(resolveEnquiryCurrency(selected), resolveEnquiryCountry(selected))}
                    </p>

                    {selected.enquiry_type === "FINANCE" ? (
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Offered Loan ({selected.currency}) *</span>
                          <input type="number" step="0.01" required value={offeredLoanAmount} onChange={(e) => setOfferedLoanAmount(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Deposit Required</span>
                          <input type="number" step="0.01" value={depositRequired} onChange={(e) => setDepositRequired(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Monthly Instalment *</span>
                          <input type="number" step="0.01" required value={monthlyInstalment} onChange={(e) => setMonthlyInstalment(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">APR % *</span>
                          <input type="number" step="0.01" required value={aprPercent} onChange={(e) => setAprPercent(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Interest Rate %</span>
                          <input type="number" step="0.01" value={interestRate} onChange={(e) => setInterestRate(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Loan Term (Months) *</span>
                          <input type="number" min="1" required value={loanTermMonths} onChange={(e) => setLoanTermMonths(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Arrangement Fee</span>
                          <input type="number" step="0.01" value={arrangementFee} onChange={(e) => setArrangementFee(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                        <label className="space-y-1">
                          <span className="text-[11px] font-semibold">Total Payable</span>
                          <input type="number" step="0.01" value={totalPayable} onChange={(e) => setTotalPayable(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                        </label>
                      </div>
                    ) : (
                      <div className="space-y-3">
                        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                          <label className="space-y-1">
                            <span className="text-[11px] font-semibold">Insurer / Underwriter Name</span>
                            <input type="text" value={insurerName} onChange={(e) => setInsurerName(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[11px] font-semibold">Annual Premium ({selected.currency}) *</span>
                            <input type="number" step="0.01" min="1" required value={annualPremium} onChange={(e) => setAnnualPremium(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[11px] font-semibold">Monthly Premium</span>
                            <input type="number" step="0.01" min="1" value={monthlyPremium} onChange={(e) => setMonthlyPremium(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[11px] font-semibold">Excess Amount ({selected.currency}) *</span>
                            <input type="number" step="0.01" min="0" required value={excessAmount} onChange={(e) => setExcessAmount(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                          </label>
                          <label className="space-y-1">
                            <span className="text-[11px] font-semibold">Policy Term (Months) *</span>
                            <input type="number" min="1" max="60" required value={policyTermMonths} onChange={(e) => setPolicyTermMonths(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                          </label>
                        </div>
                        <label className="block space-y-1">
                          <span className="text-[11px] font-semibold">Coverage Summary</span>
                          <textarea
                            rows={2}
                            value={coverageSummaryText}
                            onChange={(e) => setCoverageSummaryText(e.target.value)}
                            placeholder="Key coverage inclusions, courtesy vehicle, breakdown cover, or JSON details..."
                            className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white"
                          />
                        </label>
                      </div>
                    )}

                    {quoteErrorMsg && (
                      <div className="p-2.5 rounded-lg bg-rose-50 border border-rose-200 text-rose-800 text-[11px] font-medium">
                        {quoteErrorMsg}
                      </div>
                    )}

                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                      <label className="space-y-1">
                        <span className="text-[11px] font-semibold">External Reference</span>
                        <input type="text" value={externalRef} onChange={(e) => setExternalRef(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                      </label>
                      <label className="space-y-1">
                        <span className="text-[11px] font-semibold">Valid Until *</span>
                        <input type="date" required value={validUntil} onChange={(e) => setValidUntil(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                      </label>
                    </div>
                    <label className="block space-y-1">
                      <span className="text-[11px] font-semibold">Conditions / Key Exclusions</span>
                      <textarea rows={2} value={conditions} onChange={(e) => setConditions(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                    </label>
                    <label className="block space-y-1">
                      <span className="text-[11px] font-semibold">Partner Remarks (for Staff Review)</span>
                      <textarea rows={2} value={partnerRemarks} onChange={(e) => setPartnerRemarks(e.target.value)} className="w-full px-3 py-2 rounded-lg border border-slate-200 bg-white" />
                    </label>

                    <div className="flex justify-end gap-2">
                      <button
                        type="button"
                        onClick={() => setShowQuoteForm(false)}
                        className="px-4 py-2 rounded-xl border border-slate-300 bg-white text-slate-700 font-bold"
                      >
                        Cancel
                      </button>
                      <button
                        type="submit"
                        disabled={actionBusy}
                        className="px-5 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold"
                      >
                        {actionBusy ? "Submitting..." : "Submit Quote for Review"}
                      </button>
                    </div>
                  </form>
                )}

                {/* Existing Quotes */}
                <div className="space-y-2">
                  <div className="text-xs font-bold text-slate-900 flex items-center gap-1.5">
                    <FileText className="w-3.5 h-3.5 text-slate-500" /> Submitted Quotes ({selected.quotes?.length || 0})
                  </div>
                  {!selected.quotes?.length ? (
                    <p className="text-xs text-slate-500">No quotes submitted yet for this enquiry.</p>
                  ) : (
                    <div className="space-y-2">
                      {selected.quotes.map((q) => (
                        <div key={q.id} className="p-3 rounded-xl border border-slate-200 text-xs flex flex-wrap items-center justify-between gap-2">
                          <div>
                            <div className="font-bold text-slate-900">
                              v{q.version} • {q.external_reference || "Standard Quote"}
                            </div>
                            <div className="text-[11px] text-slate-600">
                              {formatPartnerQuoteOneLiner(q)}
                              {" • "}Valid until {q.valid_until}
                            </div>
                            {q.review_notes && (
                              <div className="text-[11px] text-slate-500 mt-0.5">Staff notes: {q.review_notes}</div>
                            )}
                          </div>
                          <span className={`px-2.5 py-1 rounded-full border text-[10px] font-bold ${QUOTE_STATUS_BADGE[q.review_status]}`}>
                            {q.review_status.replace(/_/g, " ")}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {/* Activity Timeline (Partner-safe visibility only) */}
                {selected.activities && selected.activities.length > 0 && (
                  <div className="space-y-2">
                    <div className="text-xs font-bold text-slate-900">Activity Timeline</div>
                    <div className="space-y-1.5 max-h-48 overflow-y-auto pr-1">
                      {selected.activities.map((a) => (
                        <div key={a.id} className="p-2.5 rounded-lg bg-slate-50 border border-slate-100 text-[11px]">
                          <div className="flex justify-between gap-2">
                            <span className="font-bold text-slate-800">{a.activity_type_display || a.activity_type}</span>
                            <span className="text-slate-400">{new Date(a.created_at).toLocaleString()}</span>
                          </div>
                          {a.notes && <p className="text-slate-600 mt-0.5">{a.notes}</p>}
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

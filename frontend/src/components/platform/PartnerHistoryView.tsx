"use client";

import React, { useState, useEffect, useCallback } from "react";
import { api, ApiError, PartnerQuoteSubmission } from "@/lib/api/client";
import {
  formatFICountryName,
  formatFIMonetaryAmount,
  getFIQuoteTaxNote,
} from "@/lib/fi-currency";
import { Receipt, RefreshCw, CheckCircle2, Clock, XCircle } from "lucide-react";

export default function PartnerHistoryView() {
  const [quotes, setQuotes] = useState<PartnerQuoteSubmission[]>([]);
  const [statusFilter, setStatusFilter] = useState("ALL");
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadQuotes = useCallback(async () => {
    try {
      setLoading(true);
      setErrorMsg(null);
      const res = await api.financeInsurance.partner.listQuotes({ review_status: statusFilter });
      setQuotes(Array.isArray(res.results) ? res.results : []);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to load quote history.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter]);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        void loadQuotes();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadQuotes]);

  const badgeClass = (status: PartnerQuoteSubmission["review_status"]) => {
    switch (status) {
      case "APPROVED_FOR_BUYER":
        return "bg-emerald-50 text-emerald-700 border-emerald-200";
      case "REJECTED_BY_STAFF":
        return "bg-rose-50 text-rose-700 border-rose-200";
      case "PENDING_STAFF_REVIEW":
        return "bg-amber-50 text-amber-800 border-amber-200";
      default:
        return "bg-slate-100 text-slate-600 border-slate-200";
    }
  };

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4 border-b border-slate-200 pb-4">
        <div>
          <h1 className="text-xl font-black text-slate-900 flex items-center gap-2">
            <Receipt className="w-5 h-5 text-amber-500" />
            <span>Submitted Quote History</span>
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            Versioned record of quotes submitted to DriverXtra for staff compliance review.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="h-9 px-3 rounded-xl border border-slate-300 text-xs bg-white"
          >
            <option value="ALL">All Review Statuses</option>
            <option value="PENDING_STAFF_REVIEW">Pending Staff Review</option>
            <option value="APPROVED_FOR_BUYER">Approved for Buyer</option>
            <option value="REJECTED_BY_STAFF">Rejected by Staff</option>
            <option value="SUPERSEDED">Superseded</option>
            <option value="EXPIRED">Expired</option>
          </select>
          <button
            type="button"
            onClick={loadQuotes}
            className="h-9 px-3 rounded-xl border border-slate-300 bg-white hover:bg-slate-50 text-xs font-bold inline-flex items-center gap-1"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs">{errorMsg}</div>
      )}

      {loading ? (
        <div className="space-y-3">
          {Array.from({ length: 3 }).map((_, idx) => (
            <div key={idx} className="h-24 bg-white rounded-2xl border border-slate-200 animate-pulse" />
          ))}
        </div>
      ) : quotes.length === 0 ? (
        <div className="bg-white rounded-2xl border border-slate-200 p-10 text-center text-xs text-slate-500">
          No quote submissions match your selected filter.
        </div>
      ) : (
        <div className="space-y-3">
          {quotes.map((q) => (
            <div key={q.id} className="bg-white rounded-2xl border border-slate-200 p-5 space-y-3">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-mono font-bold text-xs text-slate-900">{q.enquiry_number}</span>
                  <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 text-[10px] font-bold">
                    {q.enquiry_type} • v{q.version}
                  </span>
                  {q.country && (
                    <span className="px-2 py-0.5 rounded bg-indigo-50 text-indigo-700 text-[10px] font-bold">
                      {formatFICountryName(q.country)} ({q.currency})
                    </span>
                  )}
                  {q.external_reference && (
                    <span className="text-[11px] font-mono text-slate-500">Ref: {q.external_reference}</span>
                  )}
                </div>
                <span className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] font-bold border ${badgeClass(q.review_status)}`}>
                  {q.review_status === "APPROVED_FOR_BUYER" ? (
                    <CheckCircle2 className="w-3 h-3" />
                  ) : q.review_status === "REJECTED_BY_STAFF" ? (
                    <XCircle className="w-3 h-3" />
                  ) : (
                    <Clock className="w-3 h-3" />
                  )}
                  <span>{q.review_status.replace(/_/g, " ")}</span>
                </span>
              </div>

              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs bg-slate-50 p-3 rounded-xl border border-slate-200">
                {q.enquiry_type === "FINANCE" ? (
                  <>
                    <div>
                      <span className="text-slate-400 block">Indicative Loan Offer</span>
                      <span className="font-bold text-slate-900">
                        {formatFIMonetaryAmount(q.offered_loan_amount, q.currency)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">APR</span>
                      <span className="font-bold text-slate-900">{q.apr_percent}%</span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Monthly</span>
                      <span className="font-bold text-slate-900">
                        {formatFIMonetaryAmount(q.monthly_instalment, q.currency)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Term</span>
                      <span className="font-bold text-slate-900">{q.loan_term_months} months</span>
                    </div>
                    {q.arrangement_fee && Number(q.arrangement_fee) > 0 && (
                      <div>
                        <span className="text-slate-400 block">Indicative Fee</span>
                        <span className="font-bold text-slate-900">
                          {formatFIMonetaryAmount(q.arrangement_fee, q.currency)}
                        </span>
                      </div>
                    )}
                  </>
                ) : (
                  <>
                    <div>
                      <span className="text-slate-400 block">Indicative Annual Premium</span>
                      <span className="font-bold text-slate-900">
                        {formatFIMonetaryAmount(q.annual_premium, q.currency)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Excess</span>
                      <span className="font-bold text-slate-900">
                        {formatFIMonetaryAmount(q.excess_amount, q.currency)}
                      </span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Term</span>
                      <span className="font-bold text-slate-900">{q.policy_term_months} months</span>
                    </div>
                    <div>
                      <span className="text-slate-400 block">Insurer</span>
                      <span className="font-bold text-slate-900">{q.insurer_name || "--"}</span>
                    </div>
                  </>
                )}
              </div>

              <div className="text-[11px] text-slate-500">
                {getFIQuoteTaxNote(q.currency, q.country)}
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                <span>Valid until: <strong>{q.valid_until}</strong> • Submitted: {new Date(q.created_at).toLocaleString()}</span>
                {q.review_notes && (
                  <span className="text-slate-700 font-medium">Staff Review: {q.review_notes}</span>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

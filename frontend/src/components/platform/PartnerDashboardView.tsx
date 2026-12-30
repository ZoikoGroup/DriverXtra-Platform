"use client";

import React, { useState, useEffect, useCallback } from "react";
import { api, ApiError, PartnerPortalDashboard } from "@/lib/api/client";
import {
  formatFICountryName,
  formatSeparatedIndicativeQuoteBuckets,
} from "@/lib/fi-currency";
import {
  Landmark,
  Clock,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  FileText,
  RefreshCw,
  ArrowRight,
  Users,
} from "lucide-react";

interface PartnerDashboardViewProps {
  onNavigateTab?: (tab: string) => void;
}

export default function PartnerDashboardView({ onNavigateTab }: PartnerDashboardViewProps) {
  const [metrics, setMetrics] = useState<PartnerPortalDashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadDashboard = useCallback(async () => {
    try {
      setLoading(true);
      setErrorMsg(null);
      const data = await api.financeInsurance.partner.getDashboard();
      setMetrics(data);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to load partner dashboard metrics.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        void loadDashboard();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadDashboard]);

  return (
    <div className="p-6 max-w-6xl mx-auto space-y-6">
      <div className="bg-slate-900 rounded-2xl p-6 text-white flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <div className="inline-flex items-center gap-2 text-[11px] uppercase tracking-wider font-bold text-amber-400">
            <Landmark className="w-3.5 h-3.5" />
            <span>External F&amp;I Partner Portal</span>
          </div>
          <h1 className="text-2xl font-black mt-1">
            {metrics?.partner_name || "Partner Operations Dashboard"}
          </h1>
          <p className="text-xs text-slate-300 mt-1">
            Manage referred finance and insurance enquiries, track response SLAs ({metrics?.sla_response_hours ?? 48}h target), and submit indicative quotes for DriverXtra staff review.
            {metrics?.organisation_country ? ` · Home Market: ${formatFICountryName(metrics.organisation_country)}` : ""}
            {metrics?.supported_countries?.length ? ` · Regions: ${metrics.supported_countries.join(", ")}` : ""}
          </p>
        </div>

        <button
          type="button"
          onClick={loadDashboard}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-white/10 hover:bg-white/20 text-xs font-bold shrink-0"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {errorMsg && (
        <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs">
          {errorMsg}
        </div>
      )}

      {loading && !metrics ? (
        <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
          {Array.from({ length: 4 }).map((_, i) => (
            <div key={i} className="h-28 rounded-2xl bg-white border border-slate-200 animate-pulse" />
          ))}
        </div>
      ) : metrics ? (
        <>
          {metrics.overdue_sla_count > 0 && (
            <div className="p-4 rounded-xl bg-amber-50 border border-amber-300 text-amber-950 text-xs flex items-center justify-between gap-3">
              <div className="flex items-center gap-2.5">
                <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" />
                <span>
                  <strong>SLA Attention Required:</strong> {metrics.overdue_sla_count} referred enquiry(ies) have exceeded the {metrics.sla_response_hours}-hour response target.
                </span>
              </div>
              {onNavigateTab && (
                <button
                  type="button"
                  onClick={() => onNavigateTab("partner_enquiries")}
                  className="px-3 py-1.5 rounded-lg bg-amber-500 text-slate-950 font-bold shrink-0"
                >
                  Review Queue
                </button>
              )}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
            <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-1">
              <div className="text-xs font-semibold text-slate-500 flex items-center justify-between">
                <span>Total Assigned Enquiries</span>
                <Landmark className="w-4 h-4 text-indigo-500" />
              </div>
              <div className="text-3xl font-black text-slate-900">{metrics.total_assigned_enquiries}</div>
              <div className="text-[11px] text-slate-500">All referred finance &amp; insurance cases</div>
            </div>

            <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-1">
              <div className="text-xs font-semibold text-slate-500 flex items-center justify-between">
                <span>Pending Initial Response</span>
                <Clock className="w-4 h-4 text-amber-500" />
              </div>
              <div className="text-3xl font-black text-amber-600">{metrics.pending_responses}</div>
              <div className="text-[11px] text-slate-500">Awaiting partner acceptance or decline</div>
            </div>

            <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-1">
              <div className="text-xs font-semibold text-slate-500 flex items-center justify-between">
                <span>In-Progress Underwriting</span>
                <FileText className="w-4 h-4 text-sky-500" />
              </div>
              <div className="text-3xl font-black text-sky-600">{metrics.in_progress_enquiries}</div>
              <div className="text-[11px] text-slate-500">Accepted and currently being processed</div>
            </div>

            <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-1">
              <div className="text-xs font-semibold text-slate-500 flex items-center justify-between">
                <span>Pending Staff Quote Review</span>
                <Clock className="w-4 h-4 text-purple-500" />
              </div>
              <div className="text-3xl font-black text-purple-600">{metrics.pending_quote_submissions}</div>
              <div className="text-[11px] text-slate-500">Hidden from buyers until staff approves</div>
            </div>

            <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-1">
              <div className="text-xs font-semibold text-slate-500 flex items-center justify-between">
                <span>Approved &amp; Published Quotes</span>
                <CheckCircle2 className="w-4 h-4 text-emerald-600" />
              </div>
              <div className="text-3xl font-black text-emerald-600">{metrics.approved_quotes}</div>
              <div className="text-[11px] text-slate-500">Live offers released to buyers</div>
            </div>

            <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-1">
              <div className="text-xs font-semibold text-slate-500 flex items-center justify-between">
                <span>Declined / Rejected</span>
                <XCircle className="w-4 h-4 text-rose-500" />
              </div>
              <div className="text-3xl font-black text-rose-600">{metrics.rejected_declined_referrals}</div>
              <div className="text-[11px] text-slate-500">Declined referrals or rejected quote versions</div>
            </div>
          </div>

          {(() => {
            const buckets = formatSeparatedIndicativeQuoteBuckets(metrics.indicative_quotes_by_currency);
            if (buckets.length === 0) return null;
            return (
              <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-xs font-black uppercase tracking-wider text-slate-800">
                      Indicative Quote Volume by Currency
                    </h2>
                    <p className="text-[11px] text-slate-500">
                      Indicative partner offers only — separated by market currency (not settled payments or commissions).
                    </p>
                  </div>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                  {buckets.map((b) => (
                    <div key={b.currency} className="p-3.5 rounded-xl bg-slate-50 border border-slate-200 space-y-1">
                      <div className="flex items-center justify-between font-bold text-slate-900">
                        <span>{b.currency} Market Quotes</span>
                        <span className="text-[11px] font-semibold text-slate-500">
                          {b.quoteCount} submitted · {b.approvedQuoteCount} approved
                        </span>
                      </div>
                      <div className="text-[11px] text-slate-600">
                        Indicative Finance Offered: <strong className="text-slate-900">{b.loanTotalFormatted}</strong>
                      </div>
                      <div className="text-[11px] text-slate-600">
                        Indicative Annual Premiums: <strong className="text-slate-900">{b.annualPremiumTotalFormatted}</strong>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            );
          })()}

          {onNavigateTab && (
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <button
                type="button"
                onClick={() => onNavigateTab("partner_enquiries")}
                className="p-4 rounded-2xl bg-white border border-slate-200 hover:border-amber-400 text-left flex items-center justify-between transition-colors"
              >
                <div>
                  <div className="text-xs font-bold text-slate-900">Open Referral Queue</div>
                  <div className="text-[11px] text-slate-500 mt-0.5">Accept, decline, or submit quotes</div>
                </div>
                <ArrowRight className="w-4 h-4 text-amber-600" />
              </button>
              <button
                type="button"
                onClick={() => onNavigateTab("partner_history")}
                className="p-4 rounded-2xl bg-white border border-slate-200 hover:border-amber-400 text-left flex items-center justify-between transition-colors"
              >
                <div>
                  <div className="text-xs font-bold text-slate-900">Quote Submission History</div>
                  <div className="text-[11px] text-slate-500 mt-0.5">Track approval decisions &amp; feedback</div>
                </div>
                <ArrowRight className="w-4 h-4 text-amber-600" />
              </button>
              <button
                type="button"
                onClick={() => onNavigateTab("partner_team")}
                className="p-4 rounded-2xl bg-white border border-slate-200 hover:border-amber-400 text-left flex items-center justify-between transition-colors"
              >
                <div>
                  <div className="text-xs font-bold text-slate-900 flex items-center gap-1.5">
                    <Users className="w-3.5 h-3.5 text-slate-600" />
                    <span>Team &amp; Access ({metrics.org_role})</span>
                  </div>
                  <div className="text-[11px] text-slate-500 mt-0.5">Manage partner organisation members</div>
                </div>
                <ArrowRight className="w-4 h-4 text-amber-600" />
              </button>
            </div>
          )}
        </>
      ) : null}
    </div>
  );
}

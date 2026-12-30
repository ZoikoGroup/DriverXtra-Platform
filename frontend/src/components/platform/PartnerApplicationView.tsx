"use client";

import React, { useState, useEffect, useCallback } from "react";
import { api, ApiError, FinanceInsurancePartnerType, PartnerApplication } from "@/lib/api/client";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import { getFIRegionalPlaceholders } from "@/lib/fi-currency";
import { Landmark, CheckCircle2, AlertCircle, Clock, XCircle, FileCheck2 } from "lucide-react";

export default function PartnerApplicationView() {
  const { user } = useAuth();
  const [applications, setApplications] = useState<PartnerApplication[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [companyName, setCompanyName] = useState("");
  const [regNumber, setRegNumber] = useState("");
  const [partnerType, setPartnerType] = useState<FinanceInsurancePartnerType>("FINANCE");
  const [licenseNumber, setLicenseNumber] = useState("");
  const [contactName, setContactName] = useState(user?.fullName || "");
  const [contactEmail, setContactEmail] = useState(user?.email || "");
  const [contactPhone, setContactPhone] = useState(user?.phone_number || "");
  const [website, setWebsite] = useState("");
  const [countriesStr, setCountriesStr] = useState("GB, IN");
  const [productsStr, setProductsStr] = useState("HP, PCP, COMPREHENSIVE, GAP_INSURANCE");
  const [docUrl, setDocUrl] = useState("");
  const primarySelectedMarket = countriesStr
    .split(",")
    .map((c) => c.trim().toUpperCase())
    .filter(Boolean);
  const regionalHints = getFIRegionalPlaceholders(
    primarySelectedMarket.length === 1 ? primarySelectedMarket[0] : ""
  );

  const loadApplications = useCallback(async () => {
    try {
      setLoading(true);
      const res = await api.financeInsurance.applications.listMine();
      setApplications(Array.isArray(res.results) ? res.results : []);
    } catch {
      // keep existing list
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        void loadApplications();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadApplications]);

  const hasPending = applications.some((a) => a.status === "PENDING_REVIEW");

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSubmitting(true);
    setErrorMsg(null);
    setSuccessMsg(null);

    try {
      const supported_countries = countriesStr
        .split(",")
        .map((c) => c.trim().toUpperCase())
        .filter(Boolean);
      const supported_products = productsStr
        .split(",")
        .map((p) => p.trim().toUpperCase())
        .filter(Boolean);

      const compliance_documents = docUrl.trim()
        ? [{ title: "Regulatory Licence / Incorporation Evidence", reference: docUrl.trim() }]
        : [];

      const res = await api.financeInsurance.applications.submit({
        company_name: companyName.trim(),
        company_registration_number: regNumber.trim(),
        partner_type: partnerType,
        regulator_license_number: licenseNumber.trim(),
        contact_name: contactName.trim(),
        contact_email: contactEmail.trim(),
        contact_phone: contactPhone.trim(),
        website: website.trim(),
        supported_countries,
        supported_products,
        compliance_documents,
      });
      setSuccessMsg(res.message);
      setCompanyName("");
      setRegNumber("");
      setLicenseNumber("");
      setDocUrl("");
      await loadApplications();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to submit partner application.");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-6">
      <div className="border-b border-slate-200 pb-4">
        <h1 className="text-xl font-black text-slate-900 flex items-center gap-2">
          <Landmark className="w-5 h-5 text-amber-500" />
          <span>Finance &amp; Insurance Partner Onboarding</span>
        </h1>
        <p className="text-xs text-slate-500 mt-1">
          Apply to become a verified automotive finance lender or insurance underwriter on DriverXtra. Applications require staff compliance review before portal access is provisioned.
        </p>
      </div>

      {errorMsg && (
        <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs flex items-center gap-2">
          <AlertCircle className="w-4 h-4 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}
      {successMsg && (
        <div className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0" />
          <span>{successMsg}</span>
        </div>
      )}

      {/* Existing Applications */}
      <div className="bg-white rounded-2xl border border-slate-200 p-5 space-y-3">
        <h2 className="text-sm font-bold text-slate-900 flex items-center gap-2">
          <FileCheck2 className="w-4 h-4 text-slate-500" />
          <span>My Partner Applications</span>
        </h2>

        {loading ? (
          <p className="text-xs text-slate-400 py-4">Loading application history...</p>
        ) : applications.length === 0 ? (
          <p className="text-xs text-slate-500 py-2">No applications submitted yet.</p>
        ) : (
          <div className="space-y-2.5">
            {applications.map((app) => (
              <div key={app.id} className="p-3.5 rounded-xl border border-slate-200 bg-slate-50 flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs">
                <div>
                  <div className="font-bold text-slate-900">{app.company_name}</div>
                  <div className="text-slate-500 mt-0.5">
                    Type: {app.partner_type} • Reg #: {app.company_registration_number}
                    {app.regulator_license_number ? ` • Licence: ${app.regulator_license_number}` : ""}
                  </div>
                  {app.review_notes && (
                    <div className="mt-1 text-slate-700 bg-white border border-slate-200 rounded-lg px-2.5 py-1">
                      Review notes: {app.review_notes}
                    </div>
                  )}
                </div>

                <span
                  className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-[11px] font-bold border shrink-0 ${
                    app.status === "APPROVED"
                      ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                      : app.status === "REJECTED"
                      ? "bg-rose-50 text-rose-700 border-rose-200"
                      : "bg-amber-50 text-amber-800 border-amber-200"
                  }`}
                >
                  {app.status === "APPROVED" ? (
                    <CheckCircle2 className="w-3.5 h-3.5" />
                  ) : app.status === "REJECTED" ? (
                    <XCircle className="w-3.5 h-3.5" />
                  ) : (
                    <Clock className="w-3.5 h-3.5" />
                  )}
                  <span>{app.status.replace(/_/g, " ")}</span>
                </span>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Application Form */}
      <form onSubmit={handleSubmit} className="bg-white rounded-2xl border border-slate-200 p-6 space-y-4">
        <h2 className="text-sm font-bold text-slate-900">Submit New Partner Application</h2>
        {hasPending && (
          <div className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs">
            You already have an application under compliance review. Please await staff decision before submitting another.
          </div>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Registered Company Name *</label>
            <input
              type="text"
              required
              disabled={hasPending}
              value={companyName}
              onChange={(e) => setCompanyName(e.target.value)}
              placeholder="e.g. Meridian Motor Finance Ltd"
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Company Registration Number *</label>
            <input
              type="text"
              required
              disabled={hasPending}
              value={regNumber}
              onChange={(e) => setRegNumber(e.target.value)}
              placeholder={regionalHints.regPlaceholder}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Partner Category *</label>
            <select
              disabled={hasPending}
              value={partnerType}
              onChange={(e) => setPartnerType(e.target.value as FinanceInsurancePartnerType)}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs bg-white"
            >
              <option value="FINANCE">Finance Provider</option>
              <option value="INSURANCE">Insurance Provider</option>
              <option value="BOTH">Finance &amp; Insurance Provider</option>
            </select>
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">{regionalHints.licenseLabel}</label>
            <input
              type="text"
              disabled={hasPending}
              value={licenseNumber}
              onChange={(e) => setLicenseNumber(e.target.value)}
              placeholder={regionalHints.licensePlaceholder}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Primary Contact Name *</label>
            <input
              type="text"
              required
              disabled={hasPending}
              value={contactName}
              onChange={(e) => setContactName(e.target.value)}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Business Contact Email *</label>
            <input
              type="email"
              required
              disabled={hasPending}
              value={contactEmail}
              onChange={(e) => setContactEmail(e.target.value)}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Phone</label>
            <input
              type="text"
              disabled={hasPending}
              value={contactPhone}
              onChange={(e) => setContactPhone(e.target.value)}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Website</label>
            <input
              type="url"
              disabled={hasPending}
              value={website}
              onChange={(e) => setWebsite(e.target.value)}
              placeholder="https://example.com"
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Supported ISO Countries (comma-separated)</label>
            <input
              type="text"
              disabled={hasPending}
              value={countriesStr}
              onChange={(e) => setCountriesStr(e.target.value)}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">Supported Products (comma-separated)</label>
            <input
              type="text"
              disabled={hasPending}
              value={productsStr}
              onChange={(e) => setProductsStr(e.target.value)}
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
            />
          </div>
        </div>

        <div>
          <label className="block text-xs font-bold text-slate-700 mb-1">Compliance Document Reference / Link</label>
          <input
            type="text"
            disabled={hasPending}
            value={docUrl}
            onChange={(e) => setDocUrl(e.target.value)}
            placeholder="Certificate reference or regulatory register link"
            className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs"
          />
        </div>

        <button
          type="submit"
          disabled={submitting || hasPending}
          className="px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-slate-950 font-bold text-xs shadow disabled:opacity-50"
        >
          {submitting ? "Submitting Application..." : "Submit Partner Application"}
        </button>
      </form>
    </div>
  );
}

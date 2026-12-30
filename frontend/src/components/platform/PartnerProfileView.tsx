"use client";

import React, { useState, useEffect, useCallback } from "react";
import { api, ApiError, FinanceInsurancePartner } from "@/lib/api/client";
import { formatFICountryName } from "@/lib/fi-currency";
import { Building2, ShieldCheck, Globe, Save, RefreshCw } from "lucide-react";

export default function PartnerProfileView() {
  const [profile, setProfile] = useState<FinanceInsurancePartner | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [contactName, setContactName] = useState("");
  const [contactEmail, setContactEmail] = useState("");
  const [contactPhone, setContactPhone] = useState("");
  const [website, setWebsite] = useState("");
  const [notes, setNotes] = useState("");

  const loadProfile = useCallback(async () => {
    try {
      setLoading(true);
      setErrorMsg(null);
      const data = await api.financeInsurance.partner.getProfile();
      setProfile(data);
      setContactName(data.contact_name || "");
      setContactEmail(data.contact_email || "");
      setContactPhone(data.contact_phone || "");
      setWebsite(data.website || "");
      setNotes(data.notes || "");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to load partner profile.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        void loadProfile();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadProfile]);

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      setSaving(true);
      setErrorMsg(null);
      setSuccessMsg(null);
      const updated = await api.financeInsurance.partner.updateProfile({
        contact_name: contactName.trim(),
        contact_email: contactEmail.trim(),
        contact_phone: contactPhone.trim(),
        website: website.trim(),
        notes: notes.trim(),
      });
      setProfile(updated);
      setSuccessMsg("Partner contact details updated.");
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to update partner profile.");
    } finally {
      setSaving(false);
    }
  };

  if (loading && !profile) {
    return <div className="p-8 text-xs text-slate-500">Loading partner organisation profile...</div>;
  }

  return (
    <div className="p-6 max-w-4xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-black text-slate-900">Partner Organisation Profile</h1>
          <p className="text-xs text-slate-600 mt-1">
            Review your DriverXtra partner governance settings and maintain contact details. Approval status, regulatory license, and supported markets are managed by DriverXtra staff.
          </p>
        </div>
        <button
          type="button"
          onClick={loadProfile}
          disabled={loading}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-200 bg-white text-xs font-bold text-slate-700"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      {errorMsg && (
        <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs">{errorMsg}</div>
      )}
      {successMsg && (
        <div className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs">{successMsg}</div>
      )}

      {profile && (
        <>
          <div className="bg-white rounded-2xl border border-slate-200 p-5 grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
            <div className="space-y-1">
              <div className="flex items-center gap-1.5 text-slate-500 font-semibold">
                <Building2 className="w-3.5 h-3.5" /> Organisation
              </div>
              <div className="text-sm font-black text-slate-900">{profile.name}</div>
              <div className="text-[11px] text-slate-500">Type: {profile.partner_type}</div>
            </div>

            <div className="space-y-1">
              <div className="flex items-center gap-1.5 text-slate-500 font-semibold">
                <ShieldCheck className="w-3.5 h-3.5" /> Governance &amp; SLA
              </div>
              <div className="font-bold text-slate-900">
                Status: {profile.approval_status} • Portal: {profile.portal_enabled ? "Enabled" : "Disabled"}
              </div>
              <div className="text-[11px] text-slate-500">
                Regulator License: {profile.regulator_license_number || "Not recorded"} • SLA: {profile.sla_response_hours ?? 48}h
              </div>
            </div>

            <div className="space-y-1">
              <div className="flex items-center gap-1.5 text-slate-500 font-semibold">
                <Globe className="w-3.5 h-3.5" /> Coverage
              </div>
              <div className="font-bold text-slate-900">
                Countries: {profile.supported_countries?.join(", ") || "—"}
              </div>
              {profile.organisation_country && (
                <div className="text-[11px] text-slate-600">
                  Home Market: {formatFICountryName(profile.organisation_country)}
                  {profile.organisation_currency ? ` (${profile.organisation_currency})` : ""}
                </div>
              )}
              <div className="text-[11px] text-slate-500">
                Products: {profile.supported_products?.join(", ") || "—"}
              </div>
            </div>
          </div>

          <form onSubmit={handleSave} className="bg-white rounded-2xl border border-slate-200 p-6 space-y-4 text-xs">
            <h2 className="text-sm font-black text-slate-900">Editable Contact Details</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">Primary Contact Name</span>
                <input
                  type="text"
                  value={contactName}
                  onChange={(e) => setContactName(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200"
                />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">Contact Email</span>
                <input
                  type="email"
                  value={contactEmail}
                  onChange={(e) => setContactEmail(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200"
                />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">Contact Phone</span>
                <input
                  type="text"
                  value={contactPhone}
                  onChange={(e) => setContactPhone(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200"
                />
              </label>
              <label className="space-y-1">
                <span className="font-semibold text-slate-700">Website</span>
                <input
                  type="url"
                  value={website}
                  onChange={(e) => setWebsite(e.target.value)}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200"
                />
              </label>
            </div>
            <label className="block space-y-1">
              <span className="font-semibold text-slate-700">Operational Notes</span>
              <textarea
                rows={3}
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-slate-200"
              />
            </label>
            <div className="flex justify-end">
              <button
                type="submit"
                disabled={saving}
                className="inline-flex items-center gap-1.5 px-5 py-2.5 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold"
              >
                <Save className="w-3.5 h-3.5" />
                <span>{saving ? "Saving..." : "Save Profile Changes"}</span>
              </button>
            </div>
          </form>
        </>
      )}
    </div>
  );
}

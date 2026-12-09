"use client";

import React, { useEffect, useState, useCallback } from "react";
import { api, ApiError, NotificationPreferenceCategory } from "@/lib/api/client";
import { PREFERENCE_GROUP_ICONS } from "@/lib/notification-categories";
import {
  Bell,
  Mail,
  Shield,
  CheckCircle2,
  AlertCircle,
  Save,
  RefreshCw,
} from "lucide-react";

export default function NotificationPreferencesSection() {
  const [categories, setCategories] = useState<NotificationPreferenceCategory[]>([]);
  const [emailAvailable, setEmailAvailable] = useState<boolean>(false);
  const [loading, setLoading] = useState<boolean>(true);
  const [saving, setSaving] = useState<boolean>(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [dirty, setDirty] = useState<boolean>(false);

  const loadPreferences = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await api.notifications.getPreferences();
      setCategories(res.categories || []);
      setEmailAvailable(Boolean(res.email_delivery_available));
      setDirty(false);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to load notification preferences.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    queueMicrotask(() => {
      void loadPreferences();
    });
  }, [loadPreferences]);

  const handleToggle = (key: string, channel: "in_app" | "email") => {
    setSuccessMsg(null);
    setDirty(true);
    setCategories((prev) =>
      prev.map((cat) =>
        cat.key === key
          ? {
              ...cat,
              [channel]: !cat[channel],
            }
          : cat
      )
    );
  };

  const handleSave = async () => {
    setSaving(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      const payload: Record<string, { in_app: boolean; email: boolean }> = {};
      for (const cat of categories) {
        payload[cat.key] = {
          in_app: cat.in_app,
          email: cat.email,
        };
      }
      const res = await api.notifications.updatePreferences(payload);
      setCategories(res.categories || []);
      setEmailAvailable(Boolean(res.email_delivery_available));
      setDirty(false);
      setSuccessMsg("Notification preferences saved.");
      setTimeout(() => setSuccessMsg(null), 4000);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to save notification preferences.");
    } finally {
      setSaving(false);
    }
  };

  return (
    <div id="notification-preferences" className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6 space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 pb-4 border-b border-slate-100">
        <div>
          <h2 className="text-sm font-bold text-slate-900 flex items-center gap-2">
            <Bell className="w-4 h-4 text-amber-600" />
            <span>Notification Preferences</span>
          </h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Choose which workflow updates appear in your inbox or by email. Critical security, dispute, escalation, and failed-payment alerts cannot be turned off.
          </p>
        </div>

        <div className="flex items-center gap-2 shrink-0">
          <button
            type="button"
            onClick={() => void loadPreferences()}
            disabled={loading || saving}
            className="p-2 rounded-xl border border-slate-200 text-slate-500 hover:text-slate-900 hover:bg-slate-50 disabled:opacity-50"
            title="Reload preferences"
            aria-label="Reload notification preferences"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>
          <button
            type="button"
            onClick={() => void handleSave()}
            disabled={loading || saving || !dirty}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 disabled:opacity-45 disabled:cursor-not-allowed text-slate-950 text-xs font-bold transition-all shadow-sm"
          >
            <Save className="w-3.5 h-3.5" />
            <span>{saving ? "Saving..." : "Save Preferences"}</span>
          </button>
        </div>
      </div>

      {!loading && !emailAvailable && (
        <div className="p-3 rounded-xl bg-slate-50 border border-slate-200 text-slate-700 text-[11px] flex items-start gap-2">
          <Mail className="w-4 h-4 text-slate-500 shrink-0 mt-0.5" />
          <span>
            Email notification delivery is currently disabled by environment configuration. Your email preferences are saved and will apply automatically whenever email delivery is enabled.
          </span>
        </div>
      )}

      {successMsg && (
        <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs font-semibold flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
          <span>{successMsg}</span>
        </div>
      )}

      {errorMsg && (
        <div className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-900 text-xs font-semibold flex items-center gap-2">
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {loading ? (
        <div className="py-8 flex items-center justify-center gap-2 text-xs text-slate-500">
          <div className="w-4 h-4 border-2 border-amber-400 border-t-transparent rounded-full animate-spin" />
          <span>Loading notification preferences...</span>
        </div>
      ) : (
        <div className="divide-y divide-slate-100">
          {categories.map((cat) => {
            const Icon = PREFERENCE_GROUP_ICONS[cat.key] || Bell;
            return (
              <div key={cat.key} className="py-3.5 first:pt-0 last:pb-0 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="flex items-start gap-3 min-w-0">
                  <div className="w-8 h-8 rounded-xl bg-slate-100 text-slate-700 flex items-center justify-center shrink-0 mt-0.5">
                    <Icon className="w-4 h-4" />
                  </div>
                  <div className="min-w-0">
                    <h3 className="text-xs font-bold text-slate-900">{cat.label}</h3>
                    <p className="text-[11px] text-slate-500 mt-0.5 leading-relaxed">{cat.description}</p>
                    {cat.critical_note && (
                      <p className="text-[10px] text-amber-700 mt-1 flex items-center gap-1 font-medium">
                        <Shield className="w-3 h-3 shrink-0" />
                        <span>{cat.critical_note}</span>
                      </p>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-4 shrink-0 pl-11 sm:pl-0">
                  <label className="inline-flex items-center gap-2 text-[11px] font-semibold text-slate-700 cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={cat.in_app}
                      onChange={() => handleToggle(cat.key, "in_app")}
                      className="w-4 h-4 rounded border-slate-300 text-amber-500 focus:ring-amber-500"
                    />
                    <span>In-App</span>
                  </label>

                  <label className="inline-flex items-center gap-2 text-[11px] font-semibold text-slate-700 cursor-pointer select-none">
                    <input
                      type="checkbox"
                      checked={cat.email}
                      onChange={() => handleToggle(cat.key, "email")}
                      className="w-4 h-4 rounded border-slate-300 text-amber-500 focus:ring-amber-500"
                    />
                    <span>Email</span>
                  </label>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

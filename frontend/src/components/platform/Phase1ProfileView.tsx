"use client";

import React, { useState } from "react";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import { useMarket } from "@/context/MarketContext";
import { PrototypeUser } from "@/lib/prototype-auth/types";
import { api, ApiError } from "@/lib/api/client";
import AddressBookSection from "./AddressBookSection";
import MfaRecoveryCodesPanel from "./MfaRecoveryCodesPanel";
import NotificationPreferencesSection from "./NotificationPreferencesSection";
import { QRCodeSVG } from "qrcode.react";
import {
  User,
  Mail,
  Phone,
  Shield,
  Building2,
  Lock,
  CheckCircle2,
  AlertCircle,
  Save,
  RefreshCw,
  KeyRound,
  ShieldCheck,
  Copy,
  Check
} from "lucide-react";

interface ProfileEditFormProps {
  user: PrototypeUser;
  onUpdate: (data: { first_name?: string; last_name?: string; phone_number?: string }) => Promise<boolean>;
}

function ProfileEditForm({ user, onUpdate }: ProfileEditFormProps) {
  const [firstName, setFirstName] = useState(user.first_name || "");
  const [lastName, setLastName] = useState(user.last_name || "");
  const [phoneNumber, setPhoneNumber] = useState(user.phone_number || "");
  const [isSaving, setIsSaving] = useState(false);
  const [saveSuccess, setSaveSuccess] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSaving(true);
    setSaveSuccess(false);
    setErrorMsg(null);

    const success = await onUpdate({
      first_name: firstName,
      last_name: lastName,
      phone_number: phoneNumber,
    });

    setIsSaving(false);
    if (success) {
      setSaveSuccess(true);
      setTimeout(() => setSaveSuccess(false), 4000);
    } else {
      setErrorMsg("Failed to update profile. Please verify input values.");
    }
  };

  return (
    <div className="space-y-4">
      {/* Success Notification */}
      {saveSuccess && (
        <div className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-300 text-emerald-900 text-xs font-semibold flex items-center gap-2 shadow-sm animate-in fade-in">
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
          <span>Profile details updated successfully.</span>
        </div>
      )}

      {/* Error Notification */}
      {errorMsg && (
        <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-300 text-rose-900 text-xs font-semibold flex items-center gap-2 shadow-sm animate-in fade-in">
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      <form onSubmit={handleSubmit} className="space-y-4">
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">
              First Name
            </label>
            <input
              type="text"
              value={firstName}
              onChange={(e) => setFirstName(e.target.value)}
              placeholder="e.g. John"
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs text-slate-900 focus:border-amber-500 focus:outline-none focus:ring-1 focus:ring-amber-500 bg-slate-50/50"
            />
          </div>

          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">
              Last Name
            </label>
            <input
              type="text"
              value={lastName}
              onChange={(e) => setLastName(e.target.value)}
              placeholder="e.g. Doe"
              className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs text-slate-900 focus:border-amber-500 focus:outline-none focus:ring-1 focus:ring-amber-500 bg-slate-50/50"
            />
          </div>
        </div>

        <div>
          <label className="block text-xs font-bold text-slate-700 mb-1">
            Contact Phone Number
          </label>
          <div className="relative">
            <input
              type="tel"
              value={phoneNumber}
              onChange={(e) => setPhoneNumber(e.target.value)}
              placeholder="e.g. +44 7000 000000"
              className="w-full h-10 px-3 pl-9 rounded-xl border border-slate-300 text-xs text-slate-900 focus:border-amber-500 focus:outline-none focus:ring-1 focus:ring-amber-500 bg-slate-50/50"
            />
            <Phone className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-3.5 pointer-events-none" />
          </div>
        </div>

        <div className="pt-2">
          <button
            type="submit"
            disabled={isSaving}
            className="inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-slate-950 text-xs font-bold transition-all shadow hover:shadow-amber-500/20 disabled:opacity-60"
          >
            <Save className="w-3.5 h-3.5" />
            <span>{isSaving ? "Saving changes..." : "Save Profile Changes"}</span>
          </button>
        </div>
      </form>
    </div>
  );
}

function MFAEnrolmentSection({
  user,
  onRefresh,
}: {
  user: PrototypeUser;
  onRefresh: () => Promise<void>;
}) {
  const [enrolData, setEnrolData] = useState<{ secret: string; qr_code_uri: string; rotation_pending?: boolean } | null>(null);
  const [confirmCode, setConfirmCode] = useState("");
  const [isStartingEnrol, setIsStartingEnrol] = useState(false);
  const [isConfirming, setIsConfirming] = useState(false);
  const [copied, setCopied] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [recoveryCodes, setRecoveryCodes] = useState<string[] | null>(null);

  // Re-authentication state for MFA rotation & recovery-code regeneration
  const [reauthAction, setReauthAction] = useState<"rotate" | "regenerate" | null>(null);
  const [reauthMode, setReauthMode] = useState<"code" | "password">("code");
  const [reauthValue, setReauthValue] = useState("");
  const [isSubmittingReauth, setIsSubmittingReauth] = useState(false);

  const isStaffOrAdmin = Boolean(
    user.is_staff ||
    user.is_superuser ||
    user.activeRole === "ADMIN" ||
    user.activeRole === "STAFF" ||
    user.rawRoles?.includes("ADMIN") ||
    user.rawRoles?.includes("STAFF")
  );

  const handleStartEnrol = async () => {
    setIsStartingEnrol(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    setRecoveryCodes(null);
    try {
      const data = await api.auth.enrolMfa();
      setEnrolData(data);
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to generate MFA secret.");
    } finally {
      setIsStartingEnrol(false);
    }
  };

  const handleConfirmMfa = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!confirmCode || confirmCode.trim().length !== 6) {
      setErrorMsg("Please enter a valid 6-digit TOTP code.");
      return;
    }

    setIsConfirming(true);
    setErrorMsg(null);
    try {
      const res = await api.auth.verifyMfa(confirmCode.trim());
      setSuccessMsg(
        enrolData?.rotation_pending
          ? "Authenticator key rotated and previous sessions revoked."
          : "MFA has been successfully verified and activated on your account!"
      );
      if (res.recovery_codes && res.recovery_codes.length > 0) {
        setRecoveryCodes(res.recovery_codes);
      }
      setEnrolData(null);
      setConfirmCode("");
      await onRefresh();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Invalid code. Please re-enter the 6 digits from your app.");
    } finally {
      setIsConfirming(false);
    }
  };

  const handleSubmitReauth = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleaned = reauthValue.trim();
    if (!cleaned) {
      setErrorMsg(reauthMode === "code" ? "Enter your current 6-digit TOTP code." : "Enter your current password.");
      return;
    }

    setIsSubmittingReauth(true);
    setErrorMsg(null);
    setSuccessMsg(null);

    try {
      if (reauthAction === "rotate") {
        const payload = reauthMode === "code" ? { current_code: cleaned } : { password: cleaned };
        const data = await api.auth.enrolMfa(payload);
        setEnrolData(data);
        setReauthAction(null);
        setReauthValue("");
      } else if (reauthAction === "regenerate") {
        const payload = reauthMode === "code" ? { code: cleaned } : { password: cleaned };
        const data = await api.auth.regenerateRecoveryCodes(payload);
        setRecoveryCodes(data.recovery_codes);
        setSuccessMsg(data.message);
        setReauthAction(null);
        setReauthValue("");
        await onRefresh();
      }
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Re-authentication failed. Please check your credentials.");
    } finally {
      setIsSubmittingReauth(false);
    }
  };

  const handleCopySecret = () => {
    if (enrolData?.secret) {
      navigator.clipboard.writeText(enrolData.secret);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    }
  };

  return (
    <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6 space-y-4">
      <div className="flex items-center justify-between pb-3 border-b border-slate-100">
        <div>
          <h2 className="text-sm font-bold text-slate-900 flex items-center gap-1.5">
            <ShieldCheck className="w-4 h-4 text-amber-500" />
            <span>Two-Factor Authentication (TOTP MFA)</span>
          </h2>
          <p className="text-xs text-slate-500 mt-0.5">
            Time-based one-time password (TOTP) two-factor authentication for account security.
          </p>
        </div>

        <span
          className={`text-[10px] font-bold px-2 py-0.5 rounded border ${
            user.has_mfa_enabled
              ? "bg-emerald-50 text-emerald-700 border-emerald-300"
              : "bg-amber-50 text-amber-800 border-amber-300"
          }`}
        >
          {user.has_mfa_enabled ? "MFA Active" : "Not Configured"}
        </span>
      </div>

      {!user.has_mfa_enabled && isStaffOrAdmin && (
        <div className="p-3.5 rounded-xl bg-amber-50 border border-amber-300 text-amber-950 text-xs flex items-start gap-2.5">
          <AlertCircle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
          <div>
            <div className="font-bold">Recommended Staff Security Setup</div>
            <p className="text-amber-900 mt-0.5">
              Enroll your authenticator app now so your account is ready before mandatory MFA enforcement is enabled.
            </p>
          </div>
        </div>
      )}

      {successMsg && (
        <div className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-300 text-emerald-900 text-xs font-semibold flex items-center gap-2">
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
          <span>{successMsg}</span>
        </div>
      )}

      {errorMsg && (
        <div className="p-3.5 rounded-xl bg-rose-50 border border-rose-300 text-rose-900 text-xs font-semibold flex items-center gap-2">
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
          <span>{errorMsg}</span>
        </div>
      )}

      {recoveryCodes && recoveryCodes.length > 0 && (
        <MfaRecoveryCodesPanel
          codes={recoveryCodes}
          continueLabel="Dismiss Recovery Codes"
          onContinue={() => setRecoveryCodes(null)}
        />
      )}

      {enrolData ? (
        <form onSubmit={handleConfirmMfa} className="p-4 rounded-xl bg-slate-50 border border-slate-200 space-y-4">
          <div className="text-xs text-slate-700 font-medium leading-relaxed">
            {enrolData.rotation_pending
              ? "Scan the new QR code or enter the setup key below into your authenticator app to replace your existing MFA key:"
              : "Scan the QR code below or enter the setup key into your authenticator app (Google Authenticator, Authy, 1Password):"}
          </div>

          {enrolData.qr_code_uri && (
            <div className="flex justify-center p-4 bg-white border border-slate-200 rounded-xl">
              <QRCodeSVG value={enrolData.qr_code_uri} size={168} level="M" />
            </div>
          )}

          <div className="flex items-center gap-2 p-2.5 bg-white border border-slate-300 rounded-xl">
            <code className="text-xs font-mono font-bold text-slate-900 tracking-wider flex-1 truncate">
              {enrolData.secret}
            </code>
            <button
              type="button"
              onClick={handleCopySecret}
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 text-slate-700 text-xs font-bold transition-colors"
            >
              {copied ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
              <span>{copied ? "Copied" : "Copy"}</span>
            </button>
          </div>

          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1">
              Enter 6-Digit Code to {enrolData.rotation_pending ? "Confirm Key Rotation" : "Confirm Enrolment"}
            </label>
            <div className="relative">
              <input
                type="text"
                maxLength={6}
                value={confirmCode}
                onChange={(e) => setConfirmCode(e.target.value.replace(/\D/g, ""))}
                placeholder="123456"
                required
                className="w-full h-11 px-3.5 pl-10 bg-white border border-slate-300 rounded-xl text-center text-base tracking-[0.3em] font-mono font-bold text-slate-900 focus:border-amber-500 focus:outline-none focus:ring-1 focus:ring-amber-500"
              />
              <KeyRound className="w-4 h-4 text-slate-400 absolute left-3.5 top-3.5 pointer-events-none" />
            </div>
          </div>

          <div className="flex items-center gap-2 pt-1">
            <button
              type="submit"
              disabled={isConfirming || confirmCode.length !== 6}
              className="inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-600 text-slate-950 text-xs font-bold transition-all shadow hover:shadow-amber-500/20 disabled:opacity-60"
            >
              <ShieldCheck className="w-4 h-4" />
              <span>
                {isConfirming
                  ? "Verifying..."
                  : enrolData.rotation_pending
                  ? "Confirm Key Rotation"
                  : "Confirm & Enable 2FA"}
              </span>
            </button>

            <button
              type="button"
              onClick={() => {
                setEnrolData(null);
                setConfirmCode("");
                setErrorMsg(null);
              }}
              className="px-3.5 py-2.5 rounded-xl text-xs font-bold text-slate-600 hover:text-slate-900 hover:bg-slate-200 transition-colors"
            >
              Cancel
            </button>
          </div>
        </form>
      ) : user.has_mfa_enabled ? (
        <div className="space-y-4">
          <div className="p-4 rounded-xl bg-emerald-50/60 border border-emerald-200 text-xs text-emerald-950 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-start gap-3">
              <CheckCircle2 className="w-5 h-5 text-emerald-600 shrink-0 mt-0.5" />
              <div>
                <div className="font-bold">Two-Factor Authentication Is Active</div>
                <p className="text-emerald-800 mt-0.5 leading-relaxed">
                  Your account is protected by TOTP MFA. Unused single-use recovery codes remaining:{" "}
                  <strong className="font-mono">{user.mfa_recovery_codes_remaining ?? 0}</strong>
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => {
                  setReauthAction("rotate");
                  setReauthMode("code");
                  setReauthValue("");
                  setErrorMsg(null);
                  setSuccessMsg(null);
                }}
                className="px-3 py-1.5 rounded-xl border border-slate-300 bg-white hover:bg-slate-50 text-slate-800 text-xs font-bold transition-colors"
              >
                Rotate Authenticator Key
              </button>
              <button
                type="button"
                onClick={() => {
                  setReauthAction("regenerate");
                  setReauthMode("code");
                  setReauthValue("");
                  setErrorMsg(null);
                  setSuccessMsg(null);
                }}
                className="px-3 py-1.5 rounded-xl border border-amber-300 bg-amber-100 hover:bg-amber-200 text-amber-950 text-xs font-bold transition-colors"
              >
                Regenerate Recovery Codes
              </button>
            </div>
          </div>

          {reauthAction && (
            <form onSubmit={handleSubmitReauth} className="p-4 rounded-xl bg-slate-50 border border-slate-200 space-y-3">
              <div className="flex items-center justify-between">
                <div className="text-xs font-bold text-slate-900">
                  {reauthAction === "rotate"
                    ? "Confirm Identity to Rotate Authenticator Key"
                    : "Confirm Identity to Regenerate 10 Recovery Codes"}
                </div>
                <button
                  type="button"
                  onClick={() => setReauthMode(reauthMode === "code" ? "password" : "code")}
                  className="text-[11px] font-bold text-amber-800 hover:text-amber-950 underline"
                >
                  {reauthMode === "code" ? "Confirm with Password instead" : "Confirm with Authenticator Code"}
                </button>
              </div>
              <p className="text-[11px] text-slate-600">
                {reauthAction === "rotate"
                  ? "Existing MFA stays active until you verify the new key. Completing rotation revokes all other sessions."
                  : "All previous unused recovery codes will be invalidated and active sessions will be revoked."}
              </p>

              <input
                type={reauthMode === "password" ? "password" : "text"}
                maxLength={reauthMode === "code" ? 6 : undefined}
                value={reauthValue}
                onChange={(e) =>
                  setReauthValue(reauthMode === "code" ? e.target.value.replace(/\D/g, "") : e.target.value)
                }
                placeholder={reauthMode === "code" ? "Enter current 6-digit code" : "Enter your account password"}
                required
                className="w-full h-10 px-3 bg-white border border-slate-300 rounded-xl text-xs font-mono text-slate-900 focus:border-amber-500 focus:outline-none"
              />

              <div className="flex items-center gap-2">
                <button
                  type="submit"
                  disabled={isSubmittingReauth || (reauthMode === "code" && reauthValue.trim().length !== 6)}
                  className="px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-600 text-slate-950 text-xs font-bold disabled:opacity-60"
                >
                  {isSubmittingReauth
                    ? "Confirming..."
                    : reauthAction === "rotate"
                    ? "Stage New Key"
                    : "Regenerate Codes"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setReauthAction(null);
                    setReauthValue("");
                    setErrorMsg(null);
                  }}
                  className="px-3 py-2 rounded-xl text-xs font-bold text-slate-600 hover:bg-slate-200"
                >
                  Cancel
                </button>
              </div>
            </form>
          )}
        </div>
      ) : (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-4 rounded-xl bg-slate-50 border border-slate-200">
          <div>
            <div className="text-xs font-bold text-slate-900">Authenticator Application (TOTP)</div>
            <div className="text-[11px] text-slate-500 mt-0.5">
              Enforce two-step login verification with temporary codes. Recommended for all accounts, required for Staff and Admin.
            </div>
          </div>

          <button
            type="button"
            onClick={handleStartEnrol}
            disabled={isStartingEnrol}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold transition-all shadow shrink-0 disabled:opacity-60"
          >
            <KeyRound className="w-3.5 h-3.5 text-amber-400" />
            <span>{isStartingEnrol ? "Generating Secret..." : "Enrol Authenticator"}</span>
          </button>
        </div>
      )}
    </div>
  );
}

export default function Phase1ProfileView() {
  const { user, updateProfile, refreshProfile, isLoading } = useAuth();
  const {
    allCountries,
    activeCountries,
    preferredCountry,
    selectedConfig,
    ipSuggestedCountry,
    marketSource,
    setPreferredCountry,
  } = useMarket();
  const [savingMarket, setSavingMarket] = useState(false);

  if (!user) return null;

  const activeCodeSet = new Set(activeCountries.map((c) => c.code));

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-6">
      {/* Page Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 pb-4 border-b border-slate-200">
        <div>
          <h1 className="text-xl font-black text-slate-900 tracking-tight flex items-center gap-2">
            <User className="w-5 h-5 text-amber-500" />
            <span>User Profile & Account Settings</span>
          </h1>
          <p className="text-xs text-slate-500 mt-0.5">
            Manage your personal profile details, contact information, and account security.
          </p>
        </div>

        <button
          onClick={() => refreshProfile()}
          disabled={isLoading}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-slate-300 bg-white hover:bg-slate-50 text-slate-700 text-xs font-bold transition-colors shadow-sm disabled:opacity-50"
          title="Refresh profile details"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? "animate-spin text-amber-500" : ""}`} />
          <span>Sync Profile</span>
        </button>
      </div>

      {/* Main Grid: Form on Left, Protected Identity on Right */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left Column: Editable Profile Fields & MFA Enrolment */}
        <div className="lg:col-span-2 space-y-6">
          <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6">
            <div className="flex items-center justify-between pb-4 mb-5 border-b border-slate-100">
              <div>
                <h2 className="text-sm font-bold text-slate-900">Personal Information</h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  These fields can be modified by the authenticated user.
                </p>
              </div>
              <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">
                Permitted to Edit
              </span>
            </div>

            <ProfileEditForm
              key={`${user.id}-${user.first_name || ""}-${user.last_name || ""}-${user.phone_number || ""}`}
              user={user}
              onUpdate={updateProfile}
            />
          </div>

          {/* Regional Market & Currency Preference Card */}
          <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6 space-y-4">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div>
                <h2 className="text-sm font-bold text-slate-900">Market &amp; Currency Preference</h2>
                <p className="text-xs text-slate-500 mt-0.5">
                  Choose your default browse country and local display currency. Verified delivery country and organisation country still govern binding checkout and invoicing.
                </p>
              </div>
              {selectedConfig && (
                <span className="text-[10px] font-bold px-2.5 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 shrink-0">
                  {selectedConfig.flag} {selectedConfig.currency} ({selectedConfig.symbol})
                </span>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 items-end">
              <div>
                <label
                  htmlFor="profile-preferred-country"
                  className="block text-xs font-bold text-slate-700 mb-1"
                >
                  Preferred Market Country
                </label>
                <select
                  id="profile-preferred-country"
                  value={preferredCountry}
                  disabled={savingMarket}
                  onChange={async (e) => {
                    const nextCode = e.target.value;
                    if (!nextCode) return;
                    setSavingMarket(true);
                    try {
                      await setPreferredCountry(nextCode);
                    } finally {
                      setSavingMarket(false);
                    }
                  }}
                  className="w-full h-10 px-3 rounded-xl border border-slate-300 text-xs text-slate-900 focus:border-amber-500 focus:outline-none focus:ring-1 focus:ring-amber-500 bg-slate-50/50 disabled:opacity-60"
                >
                  <option value="">Select preferred country...</option>
                  {allCountries.map((c) => (
                    <option key={c.code} value={c.code}>
                      {c.flag} {c.name} — {c.currency} ({c.symbol})
                      {activeCodeSet.has(c.code) ? "" : " [Display Only]"}
                    </option>
                  ))}
                </select>
              </div>

              <div className="text-xs text-slate-600 bg-slate-50 rounded-xl border border-slate-200 p-3 space-y-1">
                <div>
                  <span className="font-bold text-slate-800">Source:</span>{" "}
                  <span>
                    {marketSource === "user"
                      ? "Saved user preference"
                      : marketSource === "organisation"
                      ? "Primary organisation market"
                      : marketSource === "ip"
                      ? "IP geolocation suggestion"
                      : "Not set"}
                  </span>
                </div>
                {ipSuggestedCountry && (
                  <div className="text-[11px] text-slate-500">
                    Detected region hint: <span className="font-semibold text-slate-700">{ipSuggestedCountry}</span>
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* Saved Delivery Addresses Book Card */}
          <div className="bg-white rounded-2xl border border-slate-200 shadow-sm p-6">
            <AddressBookSection
              mode="manage"
              defaultRecipientName={user.fullName || ""}
              defaultPhoneNumber={user.phone_number || ""}
            />
          </div>

          {/* MFA Enrolment Card */}
          <MFAEnrolmentSection user={user} onRefresh={refreshProfile} />

          {/* Notification Channel Preferences Card */}
          <NotificationPreferencesSection />
        </div>

        {/* Right Column: Protected & Read-Only Fields */}
        <div className="bg-slate-50 rounded-2xl border border-slate-200 p-6 space-y-5">
          <div className="flex items-center justify-between pb-3 border-b border-slate-200">
            <div>
              <h2 className="text-sm font-bold text-slate-900 flex items-center gap-1.5">
                <Lock className="w-3.5 h-3.5 text-slate-500" />
                <span>Protected Attributes</span>
              </h2>
              <p className="text-[11px] text-slate-500 mt-0.5">
                Restricted fields managed by platform access controls.
              </p>
            </div>
            <span className="text-[10px] font-bold px-2 py-0.5 rounded bg-slate-200 text-slate-700">
              Read-Only
            </span>
          </div>

          {/* Primary Email */}
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
              Account Email
            </label>
            <div className="flex items-center gap-2 p-2.5 bg-white border border-slate-200 rounded-xl text-xs text-slate-800">
              <Mail className="w-3.5 h-3.5 text-slate-400 shrink-0" />
              <span className="truncate font-semibold">{user.email}</span>
            </div>
          </div>

          {/* Account Status */}
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
              Account Lifecycle Status
            </label>
            <div className="flex items-center gap-2 p-2.5 bg-white border border-slate-200 rounded-xl text-xs">
              <span className="w-2 h-2 rounded-full bg-emerald-500"></span>
              <span className="font-bold text-slate-800">{user.status || "ACTIVE"}</span>
              <span className="text-[10px] text-slate-400 ml-auto">Verified</span>
            </div>
          </div>

          {/* Active Role and Assigned Roles */}
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
              Active Role & Platform Roles
            </label>
            <div className="mb-2 p-2 rounded-xl bg-white border border-slate-200 flex items-center justify-between text-xs">
              <span className="text-slate-500 text-[11px]">Active Role Claim:</span>
              <span className="font-mono font-bold text-amber-700 bg-amber-50 px-2 py-0.5 rounded border border-amber-200">
                {user.activeRole || user.role}
              </span>
            </div>
            <div className="flex flex-wrap gap-1.5 mt-1">
              {(user.rawRoles && user.rawRoles.length > 0 ? user.rawRoles : [user.role]).map((r) => (
                <span
                  key={r}
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-100/80 border border-amber-300 text-amber-900 text-[11px] font-bold"
                >
                  <Shield className="w-3 h-3 text-amber-600" />
                  <span>{r}</span>
                </span>
              ))}
            </div>
          </div>

          {/* Staff Sub-Role & Permissions */}
          {user.staff_role && (
            <div>
              <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
                Staff Sub-Role & Permissions
              </label>
              <div className="p-2.5 bg-white border border-slate-200 rounded-xl space-y-1.5">
                <div className="flex items-center justify-between text-xs font-bold text-slate-900">
                  <span>{user.staff_role.name}</span>
                  <span className="text-[10px] font-mono text-purple-700 bg-purple-50 px-1.5 py-0.5 rounded border border-purple-200">
                    {user.staff_role.code}
                  </span>
                </div>
                {user.permissions && user.permissions.length > 0 && (
                  <div className="flex flex-wrap gap-1 pt-1">
                    {user.permissions.map((p) => (
                      <span key={p} className="text-[10px] font-mono bg-slate-100 text-slate-700 px-1.5 py-0.5 rounded">
                        {p}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Administrative Privileges */}
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
              Elevated Privileges
            </label>
            <div className="grid grid-cols-2 gap-2 mt-1">
              <div className="p-2 rounded-xl bg-white border border-slate-200 text-center">
                <span className="block text-[10px] text-slate-500 font-bold uppercase">Platform Staff</span>
                <span className={`text-xs font-black ${user.is_staff ? "text-emerald-600" : "text-slate-400"}`}>
                  {user.is_staff ? "ENABLED" : "NONE"}
                </span>
              </div>
              <div className="p-2 rounded-xl bg-white border border-slate-200 text-center">
                <span className="block text-[10px] text-slate-500 font-bold uppercase">Superuser</span>
                <span className={`text-xs font-black ${user.is_superuser ? "text-emerald-600" : "text-slate-400"}`}>
                  {user.is_superuser ? "ENABLED" : "NONE"}
                </span>
              </div>
            </div>
          </div>

          {/* Organisation Memberships Summary */}
          <div>
            <label className="block text-[11px] font-bold uppercase tracking-wider text-slate-500 mb-1">
              Active Organisations ({user.organisations ? user.organisations.length : 0})
            </label>
            <div className="space-y-1.5 mt-1">
              {user.organisations && user.organisations.length > 0 ? (
                user.organisations.map((org) => (
                  <div
                    key={org.organisation_id}
                    className="p-2 rounded-xl bg-white border border-slate-200 flex items-center justify-between text-xs"
                  >
                    <div className="flex items-center gap-2 min-w-0">
                      <Building2 className="w-3.5 h-3.5 text-slate-400 shrink-0" />
                      <span className="font-bold text-slate-800 truncate">{org.organisation_name}</span>
                    </div>
                    <span className="text-[10px] font-black px-2 py-0.5 rounded bg-slate-100 text-slate-700 shrink-0">
                      {org.role}
                    </span>
                  </div>
                ))
              ) : (
                <div className="p-2.5 rounded-xl bg-white border border-slate-200 text-[11px] text-slate-500 text-center">
                  No organisation memberships assigned.
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

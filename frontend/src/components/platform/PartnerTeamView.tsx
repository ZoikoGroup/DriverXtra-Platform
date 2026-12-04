"use client";

import React, { useState, useEffect, useCallback } from "react";
import { api, ApiError, PartnerInviteRecord, PartnerTeamMember } from "@/lib/api/client";
import { Users, UserPlus, Ban, Mail, RefreshCw, Copy } from "lucide-react";

export default function PartnerTeamView() {
  const [members, setMembers] = useState<PartnerTeamMember[]>([]);
  const [invites, setInvites] = useState<PartnerInviteRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);
  const [issuedInviteToken, setIssuedInviteToken] = useState<string | null>(null);

  const [inviteEmail, setInviteEmail] = useState("");
  const [intendedRole, setIntendedRole] = useState<"ADMIN" | "MEMBER" | "ANALYST">("MEMBER");

  const loadTeam = useCallback(async () => {
    try {
      setLoading(true);
      setErrorMsg(null);
      const data = await api.financeInsurance.partner.getTeam();
      setMembers(data.members || []);
      setInvites(data.invites || []);
    } catch (err: unknown) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : "Unable to load partner team management. Partner Admin/Owner access is required."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let ignore = false;
    Promise.resolve().then(() => {
      if (!ignore) {
        void loadTeam();
      }
    });
    return () => {
      ignore = true;
    };
  }, [loadTeam]);

  const handleInvite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!inviteEmail.trim()) return;
    try {
      setBusy(true);
      setErrorMsg(null);
      setSuccessMsg(null);
      setIssuedInviteToken(null);
      const res = await api.financeInsurance.partner.inviteTeamMember({
        invited_email: inviteEmail.trim(),
        intended_org_role: intendedRole,
      });
      setInviteEmail("");
      if (res.email_sent === false) {
        setErrorMsg(res.message || "Team invitation created, but email delivery failed.");
      } else {
        setSuccessMsg(res.message || "Team invitation created.");
      }
      if (res.invite_token) {
        setIssuedInviteToken(res.invite_token);
      }
      await loadTeam();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to invite team member.");
    } finally {
      setBusy(false);
    }
  };

  const handleRevokeMember = async (member: PartnerTeamMember) => {
    try {
      setBusy(true);
      setErrorMsg(null);
      await api.financeInsurance.partner.revokeTeamMember(
        member.user_id,
        "Revoked by partner organisation administrator"
      );
      setSuccessMsg(`Revoked access for ${member.email} and invalidated active sessions.`);
      await loadTeam();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to revoke member.");
    } finally {
      setBusy(false);
    }
  };

  const handleRevokeInvite = async (invite: PartnerInviteRecord) => {
    try {
      setBusy(true);
      setErrorMsg(null);
      await api.financeInsurance.partner.revokeTeamInvite(invite.id);
      setSuccessMsg(`Revoked invitation for ${invite.invited_email}.`);
      await loadTeam();
    } catch (err: unknown) {
      setErrorMsg(err instanceof ApiError ? err.message : "Failed to revoke invite.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-6">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-black text-slate-900">Partner Team &amp; Invitations</h1>
          <p className="text-xs text-slate-600 mt-1">
            Organisation Owners and Admins can invite team members and revoke portal access within your partner tenant.
          </p>
        </div>
        <button
          type="button"
          onClick={loadTeam}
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
        <div className="p-3.5 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-800 text-xs space-y-2">
          <div>{successMsg}</div>
          {issuedInviteToken && (
            <div className="p-2.5 rounded-lg bg-white border border-emerald-200 flex items-center justify-between gap-2">
              <code className="text-[11px] break-all text-slate-900">
                /partner-invite?token={issuedInviteToken}
              </code>
              <button
                type="button"
                onClick={() => navigator.clipboard?.writeText(`${window.location.origin}/partner-invite?token=${issuedInviteToken}`)}
                className="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-slate-900 text-white text-[11px] font-bold shrink-0"
              >
                <Copy className="w-3 h-3" /> Copy Link
              </button>
            </div>
          )}
        </div>
      )}

      {/* Invite Form */}
      <form onSubmit={handleInvite} className="bg-white rounded-2xl border border-slate-200 p-5 space-y-3 text-xs">
        <div className="flex items-center gap-2 font-bold text-slate-900">
          <UserPlus className="w-4 h-4 text-amber-500" /> Invite Partner Team Member
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <input
            type="email"
            required
            value={inviteEmail}
            onChange={(e) => setInviteEmail(e.target.value)}
            placeholder="colleague@partner.com"
            className="flex-1 min-w-[220px] px-3 py-2 rounded-xl border border-slate-200"
          />
          <select
            value={intendedRole}
            onChange={(e) => setIntendedRole(e.target.value as "ADMIN" | "MEMBER" | "ANALYST")}
            className="px-3 py-2 rounded-xl border border-slate-200 bg-white"
          >
            <option value="MEMBER">Member (Underwriter / Case Handler)</option>
            <option value="ANALYST">Analyst</option>
            <option value="ADMIN">Admin</option>
          </select>
          <button
            type="submit"
            disabled={busy}
            className="px-4 py-2 rounded-xl bg-slate-900 hover:bg-slate-800 text-white font-bold"
          >
            Send Invite
          </button>
        </div>
      </form>

      {/* Active Members */}
      <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-100 flex items-center gap-2 text-xs font-bold text-slate-900">
          <Users className="w-4 h-4 text-slate-500" /> Active Members ({members.length})
        </div>
        {loading ? (
          <div className="p-6 text-xs text-slate-500">Loading members...</div>
        ) : members.length === 0 ? (
          <div className="p-6 text-xs text-slate-500">No active members found.</div>
        ) : (
          <div className="divide-y divide-slate-100 text-xs">
            {members.map((m) => (
              <div key={m.id} className="px-5 py-3 flex items-center justify-between gap-4">
                <div>
                  <div className="font-bold text-slate-900">{m.full_name || m.email}</div>
                  <div className="text-[11px] text-slate-500">
                    {m.email} • Org Role: <span className="font-semibold text-slate-700">{m.role}</span> •{" "}
                    {m.is_active ? "Active" : "Revoked"}
                  </div>
                </div>
                {m.is_active && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleRevokeMember(m)}
                    className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg border border-rose-200 text-rose-700 hover:bg-rose-50 text-[11px] font-bold"
                  >
                    <Ban className="w-3.5 h-3.5" /> Revoke Access
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Pending / Past Invites */}
      <div className="bg-white rounded-2xl border border-slate-200 overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-100 flex items-center gap-2 text-xs font-bold text-slate-900">
          <Mail className="w-4 h-4 text-slate-500" /> Invitations ({invites.length})
        </div>
        {invites.length === 0 ? (
          <div className="p-6 text-xs text-slate-500">No invitations have been issued.</div>
        ) : (
          <div className="divide-y divide-slate-100 text-xs">
            {invites.map((inv) => (
              <div key={inv.id} className="px-5 py-3 flex items-center justify-between gap-4">
                <div>
                  <div className="font-bold text-slate-900">{inv.invited_email}</div>
                  <div className="text-[11px] text-slate-500">
                    Role: {inv.intended_org_role} • Status: {inv.status} • Expires{" "}
                    {new Date(inv.expires_at).toLocaleDateString()}
                  </div>
                </div>
                {inv.status === "PENDING" && (
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => handleRevokeInvite(inv)}
                    className="px-3 py-1.5 rounded-lg border border-slate-200 text-slate-700 hover:bg-slate-50 text-[11px] font-bold"
                  >
                    Revoke Invite
                  </button>
                )}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

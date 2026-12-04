"use client";

import React, { useState } from "react";
import { Check, Copy, Download, ShieldAlert, ArrowRight } from "lucide-react";

interface MfaRecoveryCodesPanelProps {
  codes: string[];
  title?: string;
  subtitle?: string;
  continueLabel?: string;
  onContinue?: () => void;
}

export default function MfaRecoveryCodesPanel({
  codes,
  title = "Save Your One-Time Recovery Codes",
  subtitle = "Each code can be used once if you lose access to your authenticator app. Store them securely — they will not be shown again.",
  continueLabel = "I Have Saved These Codes — Continue",
  onContinue,
}: MfaRecoveryCodesPanelProps) {
  const [copied, setCopied] = useState(false);
  const [downloaded, setDownloaded] = useState(false);

  const formattedText = [
    "DriverXtra Two-Factor Authentication Recovery Codes",
    "Keep these single-use backup codes in a secure password manager or offline vault.",
    "",
    ...codes.map((c, idx) => `${idx + 1}. ${c}`),
    "",
  ].join("\n");

  const handleCopyAll = async () => {
    try {
      await navigator.clipboard.writeText(codes.join("\n"));
      setCopied(true);
      setTimeout(() => setCopied(false), 2500);
    } catch {
      // Clipboard fallback unavailable
    }
  };

  const handleDownload = () => {
    const blob = new Blob([formattedText], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "driverxtra-recovery-codes.txt";
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
    setDownloaded(true);
  };

  return (
    <div className="p-4 sm:p-5 rounded-2xl bg-amber-50/70 border border-amber-300 space-y-4">
      <div className="flex items-start gap-3">
        <div className="w-9 h-9 rounded-xl bg-amber-200/70 flex items-center justify-center shrink-0 text-amber-900">
          <ShieldAlert className="w-5 h-5" />
        </div>
        <div className="text-xs">
          <div className="font-bold text-slate-900">{title}</div>
          <p className="text-slate-600 mt-0.5 leading-relaxed">{subtitle}</p>
        </div>
      </div>

      <div className="grid grid-cols-2 gap-2 bg-white p-3 rounded-xl border border-amber-200">
        {codes.map((code) => (
          <code
            key={code}
            className="text-xs font-mono font-bold text-slate-900 tracking-wider px-2 py-1.5 rounded-lg bg-slate-50 border border-slate-200 text-center select-all"
          >
            {code}
          </code>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={handleCopyAll}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white hover:bg-slate-50 border border-slate-300 text-slate-800 text-xs font-bold transition-colors"
        >
          {copied ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Copy className="w-3.5 h-3.5" />}
          <span>{copied ? "Copied All" : "Copy All"}</span>
        </button>

        <button
          type="button"
          onClick={handleDownload}
          className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-white hover:bg-slate-50 border border-slate-300 text-slate-800 text-xs font-bold transition-colors"
        >
          {downloaded ? <Check className="w-3.5 h-3.5 text-emerald-600" /> : <Download className="w-3.5 h-3.5" />}
          <span>{downloaded ? "Downloaded (.txt)" : "Download .txt"}</span>
        </button>
      </div>

      {onContinue && (
        <button
          type="button"
          onClick={onContinue}
          className="w-full h-11 bg-[#ffc20e] hover:bg-[#e8ac00] text-slate-950 font-black rounded-xl text-xs sm:text-sm flex items-center justify-center gap-2 shadow transition-all"
        >
          <span>{continueLabel}</span>
          <ArrowRight className="w-4 h-4" />
        </button>
      )}
    </div>
  );
}

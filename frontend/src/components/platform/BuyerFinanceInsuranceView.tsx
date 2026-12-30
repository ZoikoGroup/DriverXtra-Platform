"use client";

import React, { useState, useEffect, useCallback, useMemo, useRef, useId } from "react";
import Image from "next/image";
import {
  api,
  ApiError,
  resolveMediaUrl,
  VehicleFinanceEnquiry,
  VehicleInsuranceEnquiry,
  EmploymentStatus,
  EMPLOYMENT_STATUS_OPTIONS,
  getEmploymentStatusLabel,
  InsuranceType,
  VehicleUsage,
  EnquiryStatus,
  MarketplaceVehicleListing,
} from "@/lib/api/client";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import {
  formatAnnualDistance,
  formatBuyerMonetaryAmount,
  getCurrencyPrefixSymbol,
  getRegionalPhonePlaceholder,
  normalizeCurrencyCode,
  resolveBuyerRegionContext,
} from "@/lib/buyer-currency";
import { isSupportedFICurrency, getFIQuoteTaxNote } from "@/lib/fi-currency";
import {
  getActiveCheckoutCurrencies,
  getCountryConfig,
  getCurrencyDecimalPlaces,
} from "@/lib/currencies";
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

const INCOME_RANGES_BY_CURRENCY: Record<string, ReadonlyArray<{ value: string; label: string }>> = {
  GBP: [
    { value: "Under £20,000", label: "Under £20,000" },
    { value: "£20,000 - £35,000", label: "£20,000 - £35,000" },
    { value: "£35,000 - £50,000", label: "£35,000 - £50,000" },
    { value: "£50,000 - £80,000", label: "£50,000 - £80,000" },
    { value: "Over £80,000", label: "Over £80,000" },
  ],
  INR: [
    { value: "Under ₹4,00,000", label: "Under ₹4,00,000" },
    { value: "₹4,00,000 - ₹8,00,000", label: "₹4,00,000 - ₹8,00,000" },
    { value: "₹8,00,000 - ₹12,00,000", label: "₹8,00,000 - ₹12,00,000" },
    { value: "₹12,00,000 - ₹20,00,000", label: "₹12,00,000 - ₹20,00,000" },
    { value: "Over ₹20,00,000", label: "Over ₹20,00,000" },
  ],
};

function getIncomeRangesForCurrency(currency?: string | null) {
  const code = normalizeCurrencyCode(currency);
  return INCOME_RANGES_BY_CURRENCY[code] || [];
}

function getDefaultIncomeForCurrency(currency?: string | null): string {
  const ranges = getIncomeRangesForCurrency(currency);
  return ranges[2]?.value || ranges[0]?.value || "";
}

function parseFinanceSubmissionError(err: unknown): {
  banner: string;
  fields: Record<string, string>;
} {
  const fields: Record<string, string> = {};
  let banner = "Unable to submit your finance enquiry. Please review your entries and try again.";

  if (err instanceof ApiError) {
    const details = err.details;
    if (details && typeof details === "object" && !Array.isArray(details)) {
      const record = details as Record<string, unknown>;
      for (const [key, rawVal] of Object.entries(record)) {
        if (["status", "code", "message", "details"].includes(key)) continue;
        const msg = Array.isArray(rawVal)
          ? String(rawVal[0] || "")
          : typeof rawVal === "string"
          ? rawVal
          : "";
        if (!msg) continue;

        if (key === "detail" || key === "non_field_errors" || key === "error") {
          banner = msg;
        } else if (key === "employment_status" && msg.includes("is not a valid choice")) {
          fields[key] = "Please select one of the listed employment status options.";
        } else {
          fields[key] = msg;
        }
      }
      if (Object.keys(fields).length > 0 && typeof record.detail !== "string") {
        banner = "Please check the highlighted finance application fields below.";
      }
      return { banner, fields };
    }
    if (err.message && !err.message.includes("is not a valid choice")) {
      banner = err.message;
    } else if (err.message?.includes("employment_status")) {
      fields.employment_status = "Please select one of the listed employment status options.";
      banner = "Please check the highlighted finance application fields below.";
    }
  } else if (err instanceof Error && err.message) {
    banner = err.message;
  }

  return { banner, fields };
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

  // Native <dialog> ref & accessible IDs for New Finance Enquiry modal
  const finDialogRef = useRef<HTMLDialogElement>(null);
  const finFormBaseId = useId();
  const finModalTitleId = `${finFormBaseId}-fin-title`;
  const finErrorSummaryId = `${finFormBaseId}-fin-error-summary`;

  // Form states for New Finance Enquiry
  const [finVehicleId, setFinVehicleId] = useState("");
  const [finLoanAmount, setFinLoanAmount] = useState("");
  const [finTenureMonths, setFinTenureMonths] = useState("36");
  const [finDownPayment, setFinDownPayment] = useState("0");
  const [finEmployment, setFinEmployment] = useState<EmploymentStatus>("FULL_TIME");
  const [finAnnualIncome, setFinAnnualIncome] = useState(() =>
    getDefaultIncomeForCurrency(resolveBuyerRegionContext(user).currency)
  );
  const [finPhone, setFinPhone] = useState("");
  const [finNotes, setFinNotes] = useState("");
  const [finShareContact, setFinShareContact] = useState(false);
  const [finFieldErrors, setFinFieldErrors] = useState<Record<string, string>>({});
  const [finSubmitError, setFinSubmitError] = useState<string | null>(null);
  const [finSubmitting, setFinSubmitting] = useState(false);

  // Selected vehicle & active currency context
  const buyerRegion = useMemo(() => resolveBuyerRegionContext(user), [user]);
  const selectedFinVehicle = useMemo(
    () => availableVehicles.find((v) => v.id === finVehicleId) || null,
    [availableVehicles, finVehicleId]
  );
  const finCurrency = normalizeCurrencyCode(selectedFinVehicle?.currency || buyerRegion.currency);
  const finCurrencySymbol = getCurrencyPrefixSymbol(finCurrency);
  const finVehiclePrice = selectedFinVehicle ? parseFloat(String(selectedFinVehicle.price || "0")) : 0;
  const finIncomeOptions = useMemo(() => getIncomeRangesForCurrency(finCurrency), [finCurrency]);

  // Sync native top-layer <dialog> for New Finance Enquiry
  useEffect(() => {
    const dialog = finDialogRef.current;
    if (!dialog) return;
    if (showFinanceModal) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  }, [showFinanceModal]);

  const clearFinFieldError = (field: string) => {
    if (finFieldErrors[field]) {
      setFinFieldErrors((prev) => {
        const next = { ...prev };
        delete next[field];
        return next;
      });
    }
    if (finSubmitError) {
      setFinSubmitError(null);
    }
  };

  const focusFirstInvalidFinField = (errors: Record<string, string>) => {
    const fieldOrder: Array<[string, string]> = [
      ["listing_id", `${finFormBaseId}-listing`],
      ["requested_loan_amount", `${finFormBaseId}-loan`],
      ["down_payment_amount", `${finFormBaseId}-downpayment`],
      ["loan_tenure_months", `${finFormBaseId}-tenure`],
      ["employment_status", `${finFormBaseId}-employment`],
      ["annual_income_range", `${finFormBaseId}-income`],
      ["buyer_phone", `${finFormBaseId}-phone`],
      ["buyer_notes", `${finFormBaseId}-notes`],
    ];
    for (const [key, domId] of fieldOrder) {
      if (errors[key]) {
        const el = document.getElementById(domId);
        if (el instanceof HTMLElement) {
          el.focus();
          return;
        }
      }
    }
    const summaryEl = document.getElementById(finErrorSummaryId);
    if (summaryEl instanceof HTMLElement) {
      summaryEl.focus();
    }
  };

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
  const [insShareContact, setInsShareContact] = useState(false);
  const [insSubmitting, setInsSubmitting] = useState(false);

  const selectedInsVehicle = useMemo(
    () => availableVehicles.find((v) => v.id === insVehicleId) || null,
    [availableVehicles, insVehicleId]
  );
  const insCurrency = normalizeCurrencyCode(selectedInsVehicle?.currency || buyerRegion.currency);
    const insCountry = (selectedInsVehicle?.country || buyerRegion.countryCode || "").trim().toUpperCase();
  const insConf = getCountryConfig(insCountry);
  const insDistanceUnit =
    insConf?.odometerUnit ||
    (insCountry === "IN" || insCurrency === "INR"
      ? "km"
      : insCountry === "GB" || insCurrency === "GBP"
      ? "mi"
      : buyerRegion.odometerUnit);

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

  // Handle vehicle select in finance form to auto-fill requested loan amount & sync currency income options
  const handleFinVehicleChange = (vId: string) => {
    setFinVehicleId(vId);
    setFinFieldErrors({});
    setFinSubmitError(null);

    const vehicle = availableVehicles.find((v) => v.id === vId);
    if (!vehicle) return;

    const vCurrency = normalizeCurrencyCode(vehicle.currency);
    const validRanges = getIncomeRangesForCurrency(vCurrency);
    if (!validRanges.some((opt) => opt.value === finAnnualIncome)) {
      setFinAnnualIncome(getDefaultIncomeForCurrency(vCurrency));
    }

    if (vehicle.price) {
      const priceNum = parseFloat(String(vehicle.price));
      if (!isNaN(priceNum) && priceNum > 0) {
        const dp = Math.round(priceNum * 0.1);
        setFinDownPayment(String(dp));
        setFinLoanAmount(String(Math.max(1, priceNum - dp)));
      }
    }
  };

  // Validate and submit Finance Enquiry
  const handleFinanceSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (finSubmitting) return;

    const validationErrors: Record<string, string> = {};
    const vehicle = availableVehicles.find((v) => v.id === finVehicleId);

    if (!finVehicleId || !vehicle) {
      validationErrors.listing_id = "Please select a vehicle listing to finance.";
    } else {
      const vehicleCurrency = (vehicle.currency || "").toUpperCase();
      if (!isSupportedFICurrency(vehicleCurrency)) {
        const supportedList = Array.from(getActiveCheckoutCurrencies()).join(", ");
        validationErrors.listing_id = `Vehicle financing is not currently supported for ${vehicleCurrency || "this currency"}. Supported: ${supportedList}.`;
      }

      const vehiclePrice = parseFloat(String(vehicle.price || "0"));
      if (isNaN(vehiclePrice) || vehiclePrice <= 0) {
        validationErrors.listing_id = "Selected vehicle does not have a valid listing price.";
      } else {
        const loanNum = parseFloat(finLoanAmount);
        const downNum = finDownPayment.trim() === "" ? 0 : parseFloat(finDownPayment);

        if (isNaN(loanNum) || loanNum <= 0) {
          validationErrors.requested_loan_amount = "Enter a valid requested loan amount greater than zero.";
        } else if (loanNum > vehiclePrice) {
          validationErrors.requested_loan_amount = `Requested loan amount cannot exceed the vehicle price (${vehicleCurrency} ${vehiclePrice.toLocaleString()}).`;
        }

        if (isNaN(downNum) || downNum < 0) {
          validationErrors.down_payment_amount = "Down payment amount cannot be negative.";
        } else if (downNum >= vehiclePrice) {
          validationErrors.down_payment_amount = `Down payment must be less than the vehicle price (${vehicleCurrency} ${vehiclePrice.toLocaleString()}).`;
        } else if (!isNaN(loanNum) && loanNum > 0 && loanNum + downNum > vehiclePrice) {
          validationErrors.requested_loan_amount = `Loan amount plus down payment cannot exceed the vehicle price (${vehicleCurrency} ${vehiclePrice.toLocaleString()}).`;
        }
      }
    }

    const tenureNum = parseInt(finTenureMonths, 10);
    if (isNaN(tenureNum) || tenureNum < 6 || tenureNum > 84) {
      validationErrors.loan_tenure_months = "Select a loan tenure between 6 and 84 months.";
    }

    const validEmploymentValues = EMPLOYMENT_STATUS_OPTIONS.map((opt) => opt.value);
    if (!validEmploymentValues.includes(finEmployment)) {
      validationErrors.employment_status = "Please select a valid employment status.";
    }

    const validIncomeValues = finIncomeOptions.map((opt) => opt.value);
    if (!finAnnualIncome || !validIncomeValues.includes(finAnnualIncome)) {
      validationErrors.annual_income_range = "Please select your annual income range.";
    }

    const cleanedPhone = finPhone.trim();
    const phoneDigits = cleanedPhone.replace(/\D/g, "");
    if (!cleanedPhone) {
      validationErrors.buyer_phone = "Please provide a contact phone number for finance follow-up.";
    } else if (!/^[0-9+\-\s().]+$/.test(cleanedPhone) || phoneDigits.length < 7 || phoneDigits.length > 20) {
      validationErrors.buyer_phone = "Enter a valid phone number (7 to 20 digits).";
    }

    if (finNotes.length > 2000) {
      validationErrors.buyer_notes = "Additional notes must be 2,000 characters or fewer.";
    }

    if (Object.keys(validationErrors).length > 0) {
      setFinFieldErrors(validationErrors);
      setFinSubmitError("Please fix the highlighted fields below before submitting.");
      focusFirstInvalidFinField(validationErrors);
      return;
    }

    setFinSubmitting(true);
    setFinFieldErrors({});
    setFinSubmitError(null);
    setError(null);

    try {
      const finDecimals = getCurrencyDecimalPlaces(vehicle?.currency || "");
      const newEnquiry = await api.financeInsurance.buyer.createFinanceEnquiry({
        listing_id: finVehicleId,
        requested_loan_amount: parseFloat(finLoanAmount).toFixed(finDecimals),
        loan_tenure_months: tenureNum,
        down_payment_amount: (finDownPayment.trim() === "" ? 0 : parseFloat(finDownPayment)).toFixed(finDecimals),
        currency: normalizeCurrencyCode(vehicle?.currency),
        employment_status: finEmployment,
        annual_income_range: finAnnualIncome,
        buyer_phone: cleanedPhone,
        buyer_notes: finNotes.trim(),
        share_contact_with_partner: finShareContact,
      });

      setFinanceEnquiries((prev) => [newEnquiry, ...prev]);
      setShowFinanceModal(false);
      setSuccessMsg(`Finance enquiry ${newEnquiry.enquiry_number} submitted successfully!`);
      // Reset form only after confirmed creation
      setFinVehicleId("");
      setFinLoanAmount("");
      setFinDownPayment("0");
      setFinTenureMonths("36");
      setFinEmployment("FULL_TIME");
      setFinAnnualIncome(getDefaultIncomeForCurrency(buyerRegion.currency));
      setFinNotes("");
      setFinShareContact(false);
      setFinFieldErrors({});
      setFinSubmitError(null);
    } catch (err: unknown) {
      console.error("Finance submission failed", err);
      const parsed = parseFinanceSubmissionError(err);
      setFinFieldErrors(parsed.fields);
      setFinSubmitError(parsed.banner);
      focusFirstInvalidFinField(parsed.fields);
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

    const insVehicle = availableVehicles.find((v) => v.id === insVehicleId);
    const insCurr = normalizeCurrencyCode(insVehicle?.currency);
    if (!isSupportedFICurrency(insCurr)) {
      const supportedList = Array.from(getActiveCheckoutCurrencies()).join(", ");
      setError(
        `Vehicle insurance referrals are not currently supported for ${insCurr || "this currency"}. Supported: ${supportedList}.`
      );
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
        share_contact_with_partner: insShareContact,
      });

      setInsuranceEnquiries((prev) => [newEnquiry, ...prev]);
      setShowInsuranceModal(false);
      setSuccessMsg(`Insurance enquiry ${newEnquiry.enquiry_number} submitted successfully!`);
      // Reset form
      setInsVehicleId("");
      setInsNotes("");
      setInsShareContact(false);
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
                setFinFieldErrors({});
                setFinSubmitError(null);
                setError(null);
                setShowFinanceModal(true);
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
              onClick={
                onNavigateToBrowse ||
                (() => {
                  setFinFieldErrors({});
                  setFinSubmitError(null);
                  setError(null);
                  setShowFinanceModal(true);
                })
              }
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
                            {formatBuyerMonetaryAmount(
                              enquiry.listing?.price || enquiry.listing?.asking_price,
                              enquiry.currency
                            )}
                          </span>
                        </p>
                      </div>
                    </div>

                    {/* Finance Details Summary */}
                    <div className="bg-slate-50 rounded-xl p-3 grid grid-cols-2 gap-2 text-xs">
                      <div>
                        <span className="text-slate-400 block">Requested Loan</span>
                        <span className="font-bold text-indigo-700 text-sm">
                          {formatBuyerMonetaryAmount(enquiry.requested_loan_amount, enquiry.currency)}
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
                          {formatBuyerMonetaryAmount(enquiry.down_payment_amount, enquiry.currency)}
                        </span>
                      </div>
                      <div>
                        <span className="text-slate-400 block">Employment</span>
                        <span className="font-semibold text-slate-800">
                          {enquiry.employment_status_display || getEmploymentStatusLabel(enquiry.employment_status)}
                        </span>
                      </div>
                    </div>

                    {/* Partner Referral Notice or Quotes */}
                    {(enquiry.partner_name || enquiry.assigned_partner_name) && (
                      <div className="rounded-xl p-2.5 bg-indigo-50/70 border border-indigo-100 flex items-center gap-2 text-xs text-indigo-900">
                        <Landmark className="w-4 h-4 text-indigo-600 flex-shrink-0" />
                        <span className="truncate">
                          Partner: <strong className="font-semibold">{enquiry.partner_name || enquiry.assigned_partner_name}</strong>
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
                      <span className="text-slate-400 block">Est. Annual Distance</span>
                      <span className="font-semibold text-slate-800">
                        {formatAnnualDistance(
                          enquiry.estimated_annual_mileage,
                          enquiry.currency,
                          enquiry.listing?.country || enquiry.country
                        )}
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
                  {(enquiry.partner_name || enquiry.assigned_partner_name) && (
                    <div className="rounded-xl p-2.5 bg-cyan-50/70 border border-cyan-100 flex items-center gap-2 text-xs text-cyan-900">
                      <Shield className="w-4 h-4 text-cyan-600 flex-shrink-0" />
                      <span className="truncate">
                        Underwriter: <strong className="font-semibold">{enquiry.partner_name || enquiry.assigned_partner_name}</strong>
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
      {/* Modal: New Finance Enquiry (Native Top-Layer <dialog>) */}
      {/* ========================================================================= */}
      <dialog
        ref={finDialogRef}
        aria-labelledby={finModalTitleId}
        onCancel={(e) => {
          e.preventDefault();
          if (!finSubmitting) {
            setShowFinanceModal(false);
          }
        }}
        className="m-auto w-[calc(100%-1.5rem)] max-w-xl rounded-2xl border border-slate-200 bg-white p-0 shadow-2xl overscroll-contain backdrop:bg-slate-950/60 backdrop:backdrop-blur-xs open:flex open:flex-col max-h-[90dvh]"
      >
        {showFinanceModal && (
          <div className="p-6 space-y-5 overflow-y-auto">
            <div className="flex items-center justify-between border-b border-slate-100 pb-3">
              <div className="flex items-center gap-2 text-indigo-700 font-bold text-lg">
                <Landmark className="w-5 h-5" />
                <h1 id={finModalTitleId}>New Vehicle Finance Enquiry</h1>
              </div>
              <button
                type="button"
                onClick={() => {
                  if (!finSubmitting) setShowFinanceModal(false);
                }}
                disabled={finSubmitting}
                aria-label="Close finance enquiry dialog"
                className="text-slate-400 hover:text-slate-600 p-1 disabled:opacity-50"
              >
                <XCircle className="w-5 h-5" />
              </button>
            </div>

            {finSubmitError && (
              <div
                id={finErrorSummaryId}
                tabIndex={-1}
                role="alert"
                aria-live="polite"
                className="flex items-start gap-2.5 p-3.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs"
              >
                <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                <p className="font-semibold">{finSubmitError}</p>
              </div>
            )}

            <form onSubmit={handleFinanceSubmit} noValidate className="space-y-4">
              <div>
                <label htmlFor={`${finFormBaseId}-listing`} className="block text-xs font-bold text-slate-700 mb-1">
                  Select Vehicle Listing <span className="text-rose-500">*</span>
                </label>
                <select
                  id={`${finFormBaseId}-listing`}
                  name="listing_id"
                  value={finVehicleId}
                  onChange={(e) => handleFinVehicleChange(e.target.value)}
                  required
                  aria-invalid={Boolean(finFieldErrors.listing_id)}
                  aria-describedby={finFieldErrors.listing_id ? `${finFormBaseId}-listing-error` : undefined}
                  className={`w-full text-sm border rounded-xl px-3 py-2.5 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                    finFieldErrors.listing_id ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                  }`}
                >
                  <option value="">-- Choose from available marketplace vehicles --</option>
                  {availableVehicles.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.title} ({formatBuyerMonetaryAmount(v.price, v.currency)})
                    </option>
                  ))}
                </select>
                {finFieldErrors.listing_id && (
                  <p id={`${finFormBaseId}-listing-error`} className="text-xs text-rose-600 font-medium mt-1">
                    {finFieldErrors.listing_id}
                  </p>
                )}
                {selectedFinVehicle && finVehiclePrice > 0 && (
                  <p className="text-xs text-slate-600 mt-1.5 bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5">
                    Vehicle Price:{" "}
                    <strong className="text-slate-900">
                      {formatBuyerMonetaryAmount(finVehiclePrice, finCurrency)} ({finCurrency})
                    </strong>
                  </p>
                )}
                {availableVehicles.length === 0 && (
                  <p className="text-xs text-amber-600 mt-1">
                    No approved vehicles found. You can browse the marketplace to view listings first.
                  </p>
                )}
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label htmlFor={`${finFormBaseId}-loan`} className="block text-xs font-bold text-slate-700 mb-1">
                    Requested Loan Amount ({finCurrency}) <span className="text-rose-500">*</span>
                  </label>
                  <div className="relative">
                    <span className="absolute left-3 top-2.5 text-slate-500 text-sm font-semibold">
                      {finCurrencySymbol}
                    </span>
                    <input
                      id={`${finFormBaseId}-loan`}
                      name="requested_loan_amount"
                      type="number"
                      step={(() => {
                        const dec = getCurrencyDecimalPlaces(finCurrency);
                        return dec === 0 ? "1" : dec === 3 ? "0.001" : "0.01";
                      })()}
                      min="1"
                      inputMode="decimal"
                      value={finLoanAmount}
                      onChange={(e) => {
                        setFinLoanAmount(e.target.value);
                        clearFinFieldError("requested_loan_amount");
                      }}
                      required
                      aria-invalid={Boolean(finFieldErrors.requested_loan_amount)}
                      aria-describedby={
                        finFieldErrors.requested_loan_amount ? `${finFormBaseId}-loan-error` : undefined
                      }
                      placeholder="e.g. 15000"
                      className={`w-full text-sm border rounded-xl pl-8 pr-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                        finFieldErrors.requested_loan_amount ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                      }`}
                    />
                  </div>
                  {finFieldErrors.requested_loan_amount && (
                    <p id={`${finFormBaseId}-loan-error`} className="text-xs text-rose-600 font-medium mt-1">
                      {finFieldErrors.requested_loan_amount}
                    </p>
                  )}
                </div>

                <div>
                  <label htmlFor={`${finFormBaseId}-downpayment`} className="block text-xs font-bold text-slate-700 mb-1">
                    Down Payment Amount ({finCurrency})
                  </label>
                  <div className="relative">
                    <span className="absolute left-3 top-2.5 text-slate-500 text-sm font-semibold">
                      {finCurrencySymbol}
                    </span>
                    <input
                      id={`${finFormBaseId}-downpayment`}
                      name="down_payment_amount"
                      type="number"
                      step={(() => {
                        const dec = getCurrencyDecimalPlaces(finCurrency);
                        return dec === 0 ? "1" : dec === 3 ? "0.001" : "0.01";
                      })()}
                      min="0"
                      inputMode="decimal"
                      value={finDownPayment}
                      onChange={(e) => {
                        setFinDownPayment(e.target.value);
                        clearFinFieldError("down_payment_amount");
                        clearFinFieldError("requested_loan_amount");
                      }}
                      aria-invalid={Boolean(finFieldErrors.down_payment_amount)}
                      aria-describedby={
                        finFieldErrors.down_payment_amount ? `${finFormBaseId}-downpayment-error` : undefined
                      }
                      placeholder="e.g. 2000"
                      className={`w-full text-sm border rounded-xl pl-8 pr-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                        finFieldErrors.down_payment_amount ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                      }`}
                    />
                  </div>
                  {finFieldErrors.down_payment_amount && (
                    <p id={`${finFormBaseId}-downpayment-error`} className="text-xs text-rose-600 font-medium mt-1">
                      {finFieldErrors.down_payment_amount}
                    </p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label htmlFor={`${finFormBaseId}-tenure`} className="block text-xs font-bold text-slate-700 mb-1">
                    Loan Tenure (Months) <span className="text-rose-500">*</span>
                  </label>
                  <select
                    id={`${finFormBaseId}-tenure`}
                    name="loan_tenure_months"
                    value={finTenureMonths}
                    onChange={(e) => {
                      setFinTenureMonths(e.target.value);
                      clearFinFieldError("loan_tenure_months");
                    }}
                    required
                    aria-invalid={Boolean(finFieldErrors.loan_tenure_months)}
                    aria-describedby={
                      finFieldErrors.loan_tenure_months ? `${finFormBaseId}-tenure-error` : undefined
                    }
                    className={`w-full text-sm border rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                      finFieldErrors.loan_tenure_months ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                    }`}
                  >
                    <option value="12">12 Months (1 Year)</option>
                    <option value="24">24 Months (2 Years)</option>
                    <option value="36">36 Months (3 Years)</option>
                    <option value="48">48 Months (4 Years)</option>
                    <option value="60">60 Months (5 Years)</option>
                    <option value="72">72 Months (6 Years)</option>
                    <option value="84">84 Months (7 Years)</option>
                  </select>
                  {finFieldErrors.loan_tenure_months && (
                    <p id={`${finFormBaseId}-tenure-error`} className="text-xs text-rose-600 font-medium mt-1">
                      {finFieldErrors.loan_tenure_months}
                    </p>
                  )}
                </div>

                <div>
                  <label htmlFor={`${finFormBaseId}-employment`} className="block text-xs font-bold text-slate-700 mb-1">
                    Employment Status <span className="text-rose-500">*</span>
                  </label>
                  <select
                    id={`${finFormBaseId}-employment`}
                    name="employment_status"
                    value={finEmployment}
                    onChange={(e) => {
                      setFinEmployment(e.target.value as EmploymentStatus);
                      clearFinFieldError("employment_status");
                    }}
                    required
                    aria-invalid={Boolean(finFieldErrors.employment_status)}
                    aria-describedby={
                      finFieldErrors.employment_status ? `${finFormBaseId}-employment-error` : undefined
                    }
                    className={`w-full text-sm border rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                      finFieldErrors.employment_status ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                    }`}
                  >
                    {EMPLOYMENT_STATUS_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                  {finFieldErrors.employment_status && (
                    <p id={`${finFormBaseId}-employment-error`} className="text-xs text-rose-600 font-medium mt-1">
                      {finFieldErrors.employment_status}
                    </p>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label htmlFor={`${finFormBaseId}-income`} className="block text-xs font-bold text-slate-700 mb-1">
                    Annual Income Range ({finCurrency}) <span className="text-rose-500">*</span>
                  </label>
                  <select
                    id={`${finFormBaseId}-income`}
                    name="annual_income_range"
                    value={finAnnualIncome}
                    onChange={(e) => {
                      setFinAnnualIncome(e.target.value);
                      clearFinFieldError("annual_income_range");
                    }}
                    required
                    aria-invalid={Boolean(finFieldErrors.annual_income_range)}
                    aria-describedby={
                      finFieldErrors.annual_income_range ? `${finFormBaseId}-income-error` : undefined
                    }
                    className={`w-full text-sm border rounded-xl px-3 py-2 bg-white text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                      finFieldErrors.annual_income_range ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                    }`}
                  >
                    {finIncomeOptions.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                  {finFieldErrors.annual_income_range && (
                    <p id={`${finFormBaseId}-income-error`} className="text-xs text-rose-600 font-medium mt-1">
                      {finFieldErrors.annual_income_range}
                    </p>
                  )}
                </div>

                <div>
                  <label htmlFor={`${finFormBaseId}-phone`} className="block text-xs font-bold text-slate-700 mb-1">
                    Contact Phone Number <span className="text-rose-500">*</span>
                  </label>
                  <input
                    id={`${finFormBaseId}-phone`}
                    name="buyer_phone"
                    type="tel"
                    autoComplete="tel"
                    inputMode="tel"
                    value={finPhone}
                    onChange={(e) => {
                      setFinPhone(e.target.value);
                      clearFinFieldError("buyer_phone");
                    }}
                    required
                    aria-invalid={Boolean(finFieldErrors.buyer_phone)}
                    aria-describedby={finFieldErrors.buyer_phone ? `${finFormBaseId}-phone-error` : undefined}
                    placeholder={getRegionalPhonePlaceholder(finCurrency, selectedFinVehicle?.country)}
                    className={`w-full text-sm border rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                      finFieldErrors.buyer_phone ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                    }`}
                  />
                  {finFieldErrors.buyer_phone && (
                    <p id={`${finFormBaseId}-phone-error`} className="text-xs text-rose-600 font-medium mt-1">
                      {finFieldErrors.buyer_phone}
                    </p>
                  )}
                </div>
              </div>

              <div>
                <label htmlFor={`${finFormBaseId}-notes`} className="block text-xs font-bold text-slate-700 mb-1">
                  Additional Notes or Preferences
                </label>
                <textarea
                  id={`${finFormBaseId}-notes`}
                  name="buyer_notes"
                  rows={2}
                  maxLength={2000}
                  value={finNotes}
                  onChange={(e) => {
                    setFinNotes(e.target.value);
                    clearFinFieldError("buyer_notes");
                  }}
                  aria-invalid={Boolean(finFieldErrors.buyer_notes)}
                  aria-describedby={finFieldErrors.buyer_notes ? `${finFormBaseId}-notes-error` : undefined}
                  placeholder="e.g. Prefer PCP structure with balloon payment, or balloon-free HP..."
                  className={`w-full text-sm border rounded-xl px-3 py-2 text-slate-800 focus:ring-2 focus:ring-indigo-500 ${
                    finFieldErrors.buyer_notes ? "border-rose-400 bg-rose-50/40" : "border-slate-300"
                  }`}
                />
                {finFieldErrors.buyer_notes && (
                  <p id={`${finFormBaseId}-notes-error`} className="text-xs text-rose-600 font-medium mt-1">
                    {finFieldErrors.buyer_notes}
                  </p>
                )}
              </div>

              <label className="flex items-start gap-2.5 p-3 rounded-xl bg-slate-50 border border-slate-200 text-xs text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={finShareContact}
                  onChange={(e) => setFinShareContact(e.target.checked)}
                  className="mt-0.5 rounded border-slate-300 text-indigo-600 focus:ring-indigo-500"
                />
                <span>
                  Allow DriverXtra to share my direct contact details (email and phone) with the assigned certified finance partner. If unchecked, communication stays masked via DriverXtra staff.
                </span>
              </label>

              <div className="flex items-center justify-end gap-3 pt-3 border-t border-slate-100">
                <button
                  type="button"
                  onClick={() => {
                    if (!finSubmitting) setShowFinanceModal(false);
                  }}
                  disabled={finSubmitting}
                  className="px-4 py-2 rounded-xl text-slate-600 hover:bg-slate-100 text-sm font-semibold cursor-pointer disabled:opacity-50"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={finSubmitting}
                  className="px-5 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-700 text-white text-sm font-semibold shadow-md flex items-center gap-2 cursor-pointer disabled:opacity-50"
                >
                  {finSubmitting && <RefreshCw className="w-4 h-4 animate-spin" />}
                  {finSubmitting ? "Submitting..." : "Submit Application"}
                </button>
              </div>
            </form>
          </div>
        )}
      </dialog>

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
                    Est. Annual Distance{insDistanceUnit ? ` (${insDistanceUnit}/yr)` : ""}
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
                    placeholder={getRegionalPhonePlaceholder(insCurrency, insCountry)}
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

              <label className="flex items-start gap-2.5 p-3 rounded-xl bg-slate-50 border border-slate-200 text-xs text-slate-700 cursor-pointer">
                <input
                  type="checkbox"
                  checked={insShareContact}
                  onChange={(e) => setInsShareContact(e.target.checked)}
                  className="mt-0.5 rounded border-slate-300 text-cyan-600 focus:ring-cyan-500"
                />
                <span>
                  Allow DriverXtra to share my direct contact details (email and phone) with the assigned insurance partner. If unchecked, communication remains staff-mediated.
                </span>
              </label>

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
                  Listing Price:{" "}
                  {formatBuyerMonetaryAmount(
                    selectedEnquiry.listing?.price || selectedEnquiry.listing?.asking_price,
                    selectedEnquiry.currency
                  )}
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
                      {formatBuyerMonetaryAmount(selectedEnquiry.requested_loan_amount, selectedEnquiry.currency)}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Down Payment</span>
                    <span className="font-semibold text-slate-800">
                      {formatBuyerMonetaryAmount(selectedEnquiry.down_payment_amount, selectedEnquiry.currency)}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Tenure</span>
                    <span className="font-semibold text-slate-800">{selectedEnquiry.loan_tenure_months} Months</span>
                  </div>
                  <div>
                    <span className="text-slate-400 block">Employment Status</span>
                    <span className="font-semibold text-slate-800">
                      {selectedEnquiry.employment_status_display ||
                        getEmploymentStatusLabel(selectedEnquiry.employment_status)}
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
                      {formatAnnualDistance(
                        selectedEnquiry.estimated_annual_mileage,
                        selectedEnquiry.currency,
                        selectedEnquiry.listing?.country
                      )}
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

            {/* Partner Decision & Approved Quote Section (never shows unapproved/rejected quotes) */}
            {selectedEnquiry.approved_quote ? (
              <div className="p-4 rounded-xl bg-emerald-50 border border-emerald-200 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-emerald-800 font-bold text-sm">
                    <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                    Official Staff-Approved Quote ({selectedEnquiry.approved_quote.partner_name})
                  </div>
                  <span className="px-2 py-0.5 rounded-full bg-emerald-100 border border-emerald-300 text-emerald-900 text-[10px] font-bold">
                    v{selectedEnquiry.approved_quote.version} · Valid until {selectedEnquiry.approved_quote.valid_until}
                  </span>
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs">
                  {selectedEnquiry.approved_quote.offered_loan_amount && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Offered Loan</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.offered_loan_amount,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.monthly_instalment && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Monthly Instalment</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.monthly_instalment,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.apr_percent && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">APR %</span>
                      <span className="font-bold text-slate-800">{selectedEnquiry.approved_quote.apr_percent}%</span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.loan_term_months && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Term</span>
                      <span className="font-bold text-slate-800">{selectedEnquiry.approved_quote.loan_term_months} months</span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.annual_premium && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Annual Premium</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.annual_premium,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.monthly_premium && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Monthly Premium</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.monthly_premium,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.excess_amount && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Policy Excess</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.excess_amount,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.insurer_name && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Insurer</span>
                      <span className="font-bold text-slate-800">{selectedEnquiry.approved_quote.insurer_name}</span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.external_reference && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Reference</span>
                      <span className="font-bold text-slate-800 font-mono">{selectedEnquiry.approved_quote.external_reference}</span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.arrangement_fee && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Indicative Arrangement Fee</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.arrangement_fee,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                  {selectedEnquiry.approved_quote.total_payable && (
                    <div className="bg-white p-2 rounded-lg border border-emerald-100">
                      <span className="text-slate-400 block">Indicative Total Payable</span>
                      <span className="font-bold text-slate-800">
                        {formatBuyerMonetaryAmount(
                          selectedEnquiry.approved_quote.total_payable,
                          selectedEnquiry.approved_quote.currency
                        )}
                      </span>
                    </div>
                  )}
                </div>
                <p className="text-[11px] text-emerald-900/90 font-medium">
                  {getFIQuoteTaxNote(
                    selectedEnquiry.approved_quote.currency,
                    selectedEnquiry.listing?.country || selectedEnquiry.country
                  )}
                </p>
                {selectedEnquiry.approved_quote.conditions && (
                  <p className="text-xs text-emerald-900 bg-white/80 p-2.5 rounded-lg border border-emerald-100">
                    <strong>Conditions:</strong> {selectedEnquiry.approved_quote.conditions}
                  </p>
                )}
              </div>
            ) : (
              selectedEnquiry.partner_quote_details &&
              Object.keys(selectedEnquiry.partner_quote_details).length > 0 && (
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
              )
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

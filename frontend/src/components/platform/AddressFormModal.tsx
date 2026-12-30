"use client";

import React, { useEffect, useId, useRef, useState } from "react";
import {
  X,
  MapPin,
  Home,
  Building2,
  Tag,
  AlertCircle,
  Loader2,
  Info,
  Save,
} from "lucide-react";
import {
  api,
  ApiError,
  AddressLabelType,
  CreateDeliveryAddressPayload,
  DeliveryAddress,
} from "@/lib/api/client";
import {
  SUPPORTED_COUNTRIES,
  INDIAN_STATES,
  UK_REGIONS,
  getCountryConfig,
  isCountryCheckoutSupported,
  getCheckoutEligibilityMessage,
} from "@/lib/currencies";

interface AddressFormModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSuccess: (savedAddress: DeliveryAddress) => void;
  editingAddress?: DeliveryAddress | null;
  initialCountry?: string;
  initialRecipientName?: string;
  initialPhoneNumber?: string;
  defaultIsDefault?: boolean;
}

function getDefaultStateForCountry(countryName: string, currentState?: string): string {
  const conf = getCountryConfig(countryName);
  const code = conf?.code || "";
  if (code === "IN") {
    const exists = INDIAN_STATES.some((s) => s.code === currentState);
    return exists ? (currentState as string) : "MH";
  }
  if (code === "GB") {
    const exists = UK_REGIONS.some((r) => r.code === currentState);
    return exists ? (currentState as string) : "London";
  }
  return currentState && !INDIAN_STATES.some((s) => s.code === currentState) && !UK_REGIONS.some((r) => r.code === currentState)
    ? currentState
    : "";
}

function extractBackendFieldErrors(err: unknown): {
  banner: string;
  fields: Record<string, string>;
} {
  const fields: Record<string, string> = {};
  if (!(err instanceof ApiError)) {
    return {
      banner: err instanceof Error ? err.message : "Failed to save delivery address. Please retry.",
      fields,
    };
  }

  let banner = err.message || "Please review the highlighted fields.";
  const details = err.details;
  if (details && typeof details === "object" && !Array.isArray(details)) {
    const record = details as Record<string, unknown>;
    for (const [key, val] of Object.entries(record)) {
      const msg = Array.isArray(val) ? String(val[0] || "") : typeof val === "string" ? val : "";
      if (!msg) continue;
      if (key === "non_field_errors" || key === "error" || key === "detail") {
        banner = msg;
      } else {
        fields[key] = msg;
      }
    }
    if (Object.keys(fields).length > 0 && !record.non_field_errors && !record.error) {
      banner = "Please correct the highlighted address fields.";
    }
  }
  return { banner, fields };
}

export default function AddressFormModal({
  isOpen,
  onClose,
  onSuccess,
  editingAddress = null,
  initialCountry = "",
  initialRecipientName = "",
  initialPhoneNumber = "",
  defaultIsDefault = false,
}: AddressFormModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const baseId = useId();
  const titleId = `${baseId}-title`;
  const [isSaving, setIsSaving] = useState(false);

  // Sync modal open/close state with native top-layer <dialog>
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;

    if (isOpen) {
      if (!dialog.open) {
        dialog.showModal();
      }
    } else if (dialog.open) {
      dialog.close();
    }
  }, [isOpen]);

  const formKey = editingAddress ? `edit-${editingAddress.id}` : `new-${initialCountry}`;

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onCancel={(e) => {
        e.preventDefault();
        if (!isSaving) {
          onClose();
        }
      }}
      className="m-auto w-[calc(100%-1.5rem)] max-w-xl rounded-2xl border border-slate-200 bg-white p-0 shadow-2xl overscroll-contain backdrop:bg-slate-950/60 backdrop:backdrop-blur-xs open:flex open:flex-col max-h-[92dvh]"
    >
      {isOpen && (
        <AddressFormBody
          key={formKey}
          baseId={baseId}
          titleId={titleId}
          onClose={onClose}
          onSuccess={onSuccess}
          editingAddress={editingAddress}
          initialCountry={initialCountry}
          initialRecipientName={initialRecipientName}
          initialPhoneNumber={initialPhoneNumber}
          defaultIsDefault={defaultIsDefault}
          isSaving={isSaving}
          setIsSaving={setIsSaving}
        />
      )}
    </dialog>
  );
}

interface AddressFormBodyProps {
  baseId: string;
  titleId: string;
  onClose: () => void;
  onSuccess: (address: DeliveryAddress) => void;
  editingAddress: DeliveryAddress | null;
  initialCountry: string;
  initialRecipientName: string;
  initialPhoneNumber: string;
  defaultIsDefault: boolean;
  isSaving: boolean;
  setIsSaving: React.Dispatch<React.SetStateAction<boolean>>;
}

function AddressFormBody({
  baseId,
  titleId,
  onClose,
  onSuccess,
  editingAddress,
  initialCountry,
  initialRecipientName,
  initialPhoneNumber,
  defaultIsDefault,
  isSaving,
  setIsSaving,
}: AddressFormBodyProps) {
  const errorBannerId = `${baseId}-error`;
  const initialCanonicalCountry = (() => {
    if (editingAddress) {
      const conf = getCountryConfig(editingAddress.country || editingAddress.country_code);
      return conf ? conf.name : editingAddress.country || "";
    }
    const conf = initialCountry ? getCountryConfig(initialCountry) : null;
    return conf ? conf.name : "";
  })();

  const [label, setLabel] = useState<AddressLabelType>(editingAddress?.label || "HOME");
  const [customLabel, setCustomLabel] = useState(editingAddress?.custom_label || "");
  const [recipientName, setRecipientName] = useState(
    editingAddress ? editingAddress.recipient_name || "" : initialRecipientName
  );
  const [phoneNumber, setPhoneNumber] = useState(
    editingAddress ? editingAddress.phone_number || "" : initialPhoneNumber
  );
  const [addressLine1, setAddressLine1] = useState(editingAddress?.address_line1 || "");
  const [addressLine2, setAddressLine2] = useState(editingAddress?.address_line2 || "");
  const [city, setCity] = useState(editingAddress?.city || "");
  const [country, setCountry] = useState(initialCanonicalCountry);
  const [stateValue, setStateValue] = useState(
    editingAddress
      ? editingAddress.state || getDefaultStateForCountry(initialCanonicalCountry)
      : getDefaultStateForCountry(initialCanonicalCountry)
  );
  const [postalCode, setPostalCode] = useState(editingAddress?.postal_code || "");
  const [isDefault, setIsDefault] = useState(
    editingAddress ? Boolean(editingAddress.is_default) : defaultIsDefault
  );

  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [submitError, setSubmitError] = useState<string | null>(null);

  const clearFieldError = (field: string) => {
    if (fieldErrors[field]) {
      setFieldErrors((prev) => {
        const next = { ...prev };
        delete next[field];
        return next;
      });
    }
    if (submitError) {
      setSubmitError(null);
    }
  };

  const handleCountryChange = (newCountry: string) => {
    setCountry(newCountry);
    setStateValue((prev) => getDefaultStateForCountry(newCountry, prev));
    clearFieldError("country");
    clearFieldError("state");
  };

  const validateClientFields = (): boolean => {
    const errors: Record<string, string> = {};

    if (!recipientName.trim()) {
      errors.recipient_name = "Recipient full name is required.";
    }
    const cleanPhone = phoneNumber.trim();
    const digits = cleanPhone.replace(/\D/g, "");
    if (!cleanPhone) {
      errors.phone_number = "Contact phone number is required.";
    } else if (!/^[0-9+\-\s().]+$/.test(cleanPhone) || digits.length < 7 || digits.length > 20) {
      errors.phone_number = "Enter a valid phone number (at least 7 digits).";
    }
    if (!addressLine1.trim()) {
      errors.address_line1 = "Address line 1 is required.";
    }
    if (!city.trim()) {
      errors.city = "City / District is required.";
    }
    if (!stateValue.trim()) {
      errors.state = "State / Region is required.";
    }
    if (!postalCode.trim()) {
      errors.postal_code = "Postal / PIN code is required.";
    }
    if (!getCountryConfig(country)) {
      errors.country = "Please select a valid country from the list.";
    }

    setFieldErrors(errors);
    if (Object.keys(errors).length > 0) {
      setSubmitError("Please fill in all required delivery address fields.");
      return false;
    }
    return true;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSaving) return;

    setSubmitError(null);
    if (!validateClientFields()) return;

    const conf = getCountryConfig(country);
    const payload: CreateDeliveryAddressPayload = {
      label,
      custom_label: label === "OTHER" ? customLabel.trim() : "",
      recipient_name: recipientName.trim(),
      phone_number: phoneNumber.trim(),
      address_line1: addressLine1.trim(),
      address_line2: addressLine2.trim(),
      city: city.trim(),
      state: stateValue.trim(),
      postal_code: postalCode.trim(),
      country: conf ? conf.name : country.trim(),
      country_code: conf?.code,
      is_default: isDefault,
    };

    setIsSaving(true);
    try {
      const saved = editingAddress
        ? await api.users.addresses.update(editingAddress.id, payload)
        : await api.users.addresses.create(payload);
      onSuccess(saved);
      onClose();
    } catch (err: unknown) {
      // Preserve all entered form values and display server errors clearly
      const parsed = extractBackendFieldErrors(err);
      if (Object.keys(parsed.fields).length > 0) {
        setFieldErrors((prev) => ({ ...prev, ...parsed.fields }));
      }
      setSubmitError(parsed.banner);
    } finally {
      setIsSaving(false);
    }
  };

  const selectedCountryConfig = getCountryConfig(country);
  const countryCode = selectedCountryConfig?.code || "";
  const checkoutEligible = isCountryCheckoutSupported(country);
  const eligibilityMessage = getCheckoutEligibilityMessage(country);

  return (
    <>
      {/* Header */}
      <div className="flex items-center justify-between px-5 py-4 border-b border-slate-200 bg-slate-950 text-white rounded-t-2xl shrink-0">
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-xl bg-amber-500 text-slate-950 flex items-center justify-center shrink-0">
            <MapPin className="w-4 h-4" />
          </div>
          <div>
            <h1 id={titleId} className="text-sm sm:text-base font-black tracking-tight">
              {editingAddress ? "Edit Delivery Address" : "Add a New Delivery Address"}
            </h1>
            <p className="text-[11px] text-slate-400">
              {editingAddress
                ? "Updates apply to future orders only; historical orders remain unchanged."
                : "Save an address for faster checkout across DriverXtra."}
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => {
            if (!isSaving) onClose();
          }}
          disabled={isSaving}
          aria-label="Close address form"
          className="p-2 rounded-xl text-slate-400 hover:text-white hover:bg-slate-800 transition-colors disabled:opacity-50"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* Form Body */}
      <form onSubmit={handleSubmit} noValidate className="flex-1 overflow-y-auto p-5 space-y-4 text-xs">
        {submitError && (
          <div
            id={errorBannerId}
            role="alert"
            aria-live="polite"
            className="p-3 rounded-xl bg-rose-50 border border-rose-300 text-rose-900 flex items-start gap-2 font-semibold"
          >
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
            <span>{submitError}</span>
          </div>
        )}

        {/* Address Label (Radio Group) */}
        <fieldset className="space-y-1.5">
          <legend className="font-bold text-slate-700 mb-1">Address Label</legend>
          <div className="grid grid-cols-3 gap-2">
            {(
              [
                { value: "HOME", text: "Home", Icon: Home },
                { value: "OFFICE", text: "Office", Icon: Building2 },
                { value: "OTHER", text: "Other", Icon: Tag },
              ] as const
            ).map(({ value, text, Icon }) => {
              const inputId = `${baseId}-label-${value.toLowerCase()}`;
              const active = label === value;
              return (
                <label
                  key={value}
                  htmlFor={inputId}
                  className={`flex items-center justify-center gap-1.5 px-3 py-2.5 rounded-xl border font-bold cursor-pointer transition-all min-h-[44px] ${
                    active
                      ? "bg-amber-50 border-amber-500 text-amber-950 ring-1 ring-amber-500"
                      : "bg-slate-50 border-slate-200 text-slate-700 hover:bg-slate-100"
                  }`}
                >
                  <input
                    id={inputId}
                    type="radio"
                    name="address-label"
                    value={value}
                    checked={active}
                    onChange={() => {
                      setLabel(value);
                      clearFieldError("label");
                    }}
                    className="sr-only"
                  />
                  <Icon className={`w-3.5 h-3.5 ${active ? "text-amber-600" : "text-slate-400"}`} />
                  <span>{text}</span>
                </label>
              );
            })}
          </div>
        </fieldset>

        {label === "OTHER" && (
          <div className="space-y-1">
            <label htmlFor={`${baseId}-custom-label`} className="block font-bold text-slate-700">
              Custom Label (Optional)
            </label>
            <input
              id={`${baseId}-custom-label`}
              name="custom_label"
              type="text"
              maxLength={50}
              value={customLabel}
              onChange={(e) => {
                setCustomLabel(e.target.value);
                clearFieldError("custom_label");
              }}
              placeholder="e.g. Parents House, Garage Bay 2"
              className="w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border border-slate-200 focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs"
            />
          </div>
        )}

        {/* Country Selection */}
        <div className="space-y-1">
          <label htmlFor={`${baseId}-country`} className="block font-bold text-slate-700">
            Country <span aria-hidden="true">*</span>
          </label>
          <select
            id={`${baseId}-country`}
            name="country"
            autoComplete="country-name"
            required
            value={country}
            onChange={(e) => handleCountryChange(e.target.value)}
            aria-invalid={Boolean(fieldErrors.country)}
            aria-describedby={fieldErrors.country ? `${baseId}-country-err` : undefined}
            className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium text-sm sm:text-xs ${
              fieldErrors.country ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
            }`}
          >
            <option value="">Select country...</option>
            {SUPPORTED_COUNTRIES.map((c) => (
              <option key={c.code} value={c.name}>
                {c.flag} {c.name} ({c.currency})
              </option>
            ))}
          </select>
          {fieldErrors.country && (
            <p id={`${baseId}-country-err`} className="text-[11px] text-rose-600 font-medium">
              {fieldErrors.country}
            </p>
          )}
          {!checkoutEligible && eligibilityMessage && (
            <div className="p-2.5 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-[11px] flex items-start gap-2">
              <Info className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
              <span>
                You can save this address in your address book. However, {eligibilityMessage}
              </span>
            </div>
          )}
        </div>

        {/* Recipient & Phone */}
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5">
          <div className="space-y-1">
            <label htmlFor={`${baseId}-recipient`} className="block font-bold text-slate-700">
              Recipient Full Name <span aria-hidden="true">*</span>
            </label>
            <input
              id={`${baseId}-recipient`}
              name="recipient_name"
              type="text"
              autoComplete="name"
              required
              maxLength={255}
              value={recipientName}
              onChange={(e) => {
                setRecipientName(e.target.value);
                clearFieldError("recipient_name");
              }}
              aria-invalid={Boolean(fieldErrors.recipient_name)}
              aria-describedby={fieldErrors.recipient_name ? `${baseId}-recipient-err` : undefined}
              placeholder="e.g. Rithika Sharma"
              className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs ${
                fieldErrors.recipient_name ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
              }`}
            />
            {fieldErrors.recipient_name && (
              <p id={`${baseId}-recipient-err`} className="text-[11px] text-rose-600 font-medium">
                {fieldErrors.recipient_name}
              </p>
            )}
          </div>

          <div className="space-y-1">
            <label htmlFor={`${baseId}-phone`} className="block font-bold text-slate-700">
              Phone Number <span aria-hidden="true">*</span>
            </label>
            <input
              id={`${baseId}-phone`}
              name="phone_number"
              type="tel"
              inputMode="tel"
              autoComplete="tel"
              required
              maxLength={30}
              value={phoneNumber}
              onChange={(e) => {
                setPhoneNumber(e.target.value);
                clearFieldError("phone_number");
              }}
              aria-invalid={Boolean(fieldErrors.phone_number)}
              aria-describedby={fieldErrors.phone_number ? `${baseId}-phone-err` : undefined}
              placeholder={
                countryCode === "GB"
                  ? "+44 7911 123456"
                  : countryCode === "IN"
                  ? "+91 98765 43210"
                  : "Phone number with country code"
              }
              className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs ${
                fieldErrors.phone_number ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
              }`}
            />
            {fieldErrors.phone_number && (
              <p id={`${baseId}-phone-err`} className="text-[11px] text-rose-600 font-medium">
                {fieldErrors.phone_number}
              </p>
            )}
          </div>
        </div>

        {/* Address Line 1 */}
        <div className="space-y-1">
          <label htmlFor={`${baseId}-line1`} className="block font-bold text-slate-700">
            Address Line 1 (House / Flat / Street) <span aria-hidden="true">*</span>
          </label>
          <input
            id={`${baseId}-line1`}
            name="address_line1"
            type="text"
            autoComplete="address-line1"
            required
            maxLength={255}
            value={addressLine1}
            onChange={(e) => {
              setAddressLine1(e.target.value);
              clearFieldError("address_line1");
            }}
            aria-invalid={Boolean(fieldErrors.address_line1)}
            aria-describedby={fieldErrors.address_line1 ? `${baseId}-line1-err` : undefined}
            placeholder="e.g. Plot 42, Jubilee Hills Road No 10"
            className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs ${
              fieldErrors.address_line1 ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
            }`}
          />
          {fieldErrors.address_line1 && (
            <p id={`${baseId}-line1-err`} className="text-[11px] text-rose-600 font-medium">
              {fieldErrors.address_line1}
            </p>
          )}
        </div>

        {/* Address Line 2 */}
        <div className="space-y-1">
          <label htmlFor={`${baseId}-line2`} className="block font-medium text-slate-600">
            Address Line 2 (Optional landmark, apartment, suite)
          </label>
          <input
            id={`${baseId}-line2`}
            name="address_line2"
            type="text"
            autoComplete="address-line2"
            maxLength={255}
            value={addressLine2}
            onChange={(e) => {
              setAddressLine2(e.target.value);
              clearFieldError("address_line2");
            }}
            placeholder="Landmark or building wing"
            className="w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border border-slate-200 focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs"
          />
        </div>

        {/* City, State/Region, Postal Code */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3.5">
          <div className="space-y-1">
            <label htmlFor={`${baseId}-city`} className="block font-bold text-slate-700">
              City / District <span aria-hidden="true">*</span>
            </label>
            <input
              id={`${baseId}-city`}
              name="city"
              type="text"
              autoComplete="address-level2"
              required
              maxLength={100}
              value={city}
              onChange={(e) => {
                setCity(e.target.value);
                clearFieldError("city");
              }}
              aria-invalid={Boolean(fieldErrors.city)}
              aria-describedby={fieldErrors.city ? `${baseId}-city-err` : undefined}
              placeholder={
                countryCode === "GB" ? "London" : countryCode === "IN" ? "Hyderabad" : "City / Town"
              }
              className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs ${
                fieldErrors.city ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
              }`}
            />
            {fieldErrors.city && (
              <p id={`${baseId}-city-err`} className="text-[11px] text-rose-600 font-medium">
                {fieldErrors.city}
              </p>
            )}
          </div>

          <div className="space-y-1">
            <label htmlFor={`${baseId}-state`} className="block font-bold text-slate-700">
              {countryCode === "GB"
                ? "County / Region"
                : countryCode === "IN"
                ? "State"
                : "State / Province"}{" "}
              <span aria-hidden="true">*</span>
            </label>
            {countryCode === "IN" ? (
              <select
                id={`${baseId}-state`}
                name="state"
                autoComplete="address-level1"
                required
                value={stateValue}
                onChange={(e) => {
                  setStateValue(e.target.value);
                  clearFieldError("state");
                }}
                aria-invalid={Boolean(fieldErrors.state)}
                aria-describedby={fieldErrors.state ? `${baseId}-state-err` : undefined}
                className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium text-sm sm:text-xs ${
                  fieldErrors.state ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                }`}
              >
                {INDIAN_STATES.map((st) => (
                  <option key={st.code} value={st.code}>
                    {st.name}
                  </option>
                ))}
              </select>
            ) : countryCode === "GB" ? (
              <select
                id={`${baseId}-state`}
                name="state"
                autoComplete="address-level1"
                required
                value={stateValue}
                onChange={(e) => {
                  setStateValue(e.target.value);
                  clearFieldError("state");
                }}
                aria-invalid={Boolean(fieldErrors.state)}
                aria-describedby={fieldErrors.state ? `${baseId}-state-err` : undefined}
                className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium text-sm sm:text-xs ${
                  fieldErrors.state ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                }`}
              >
                {UK_REGIONS.map((reg) => (
                  <option key={reg.code} value={reg.code}>
                    {reg.name}
                  </option>
                ))}
              </select>
            ) : (
              <input
                id={`${baseId}-state`}
                name="state"
                type="text"
                autoComplete="address-level1"
                required
                maxLength={100}
                value={stateValue}
                onChange={(e) => {
                  setStateValue(e.target.value);
                  clearFieldError("state");
                }}
                aria-invalid={Boolean(fieldErrors.state)}
                aria-describedby={fieldErrors.state ? `${baseId}-state-err` : undefined}
                placeholder="State / Province"
                className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs ${
                  fieldErrors.state ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                }`}
              />
            )}
            {fieldErrors.state && (
              <p id={`${baseId}-state-err`} className="text-[11px] text-rose-600 font-medium">
                {fieldErrors.state}
              </p>
            )}
          </div>

          <div className="space-y-1">
            <label htmlFor={`${baseId}-postal`} className="block font-bold text-slate-700">
              Postal / PIN Code <span aria-hidden="true">*</span>
            </label>
            <input
              id={`${baseId}-postal`}
              name="postal_code"
              type="text"
              autoComplete="postal-code"
              required
              maxLength={20}
              value={postalCode}
              onChange={(e) => {
                setPostalCode(e.target.value);
                clearFieldError("postal_code");
              }}
              aria-invalid={Boolean(fieldErrors.postal_code)}
              aria-describedby={fieldErrors.postal_code ? `${baseId}-postal-err` : undefined}
              placeholder={countryCode === "GB" ? "SW1A 2AA" : "500033"}
              className={`w-full min-h-[44px] px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 text-sm sm:text-xs ${
                fieldErrors.postal_code ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
              }`}
            />
            {fieldErrors.postal_code && (
              <p id={`${baseId}-postal-err`} className="text-[11px] text-rose-600 font-medium">
                {fieldErrors.postal_code}
              </p>
            )}
          </div>
        </div>

        {/* Default Address Checkbox */}
        <div className="pt-1">
          <label
            htmlFor={`${baseId}-default`}
            className="inline-flex items-center gap-2.5 cursor-pointer py-1 select-none"
          >
            <input
              id={`${baseId}-default`}
              name="is_default"
              type="checkbox"
              checked={isDefault}
              onChange={(e) => setIsDefault(e.target.checked)}
              className="w-4 h-4 rounded border-slate-300 accent-amber-500 cursor-pointer"
            />
            <span className="font-semibold text-slate-700">
              Make this my default delivery address
            </span>
          </label>
        </div>

        {/* Footer Actions */}
        <div className="pt-3 border-t border-slate-100 flex flex-col-reverse sm:flex-row sm:items-center sm:justify-end gap-2.5">
          <button
            type="button"
            onClick={() => {
              if (!isSaving) onClose();
            }}
            disabled={isSaving}
            className="min-h-[44px] px-4 py-2.5 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 font-bold transition-colors disabled:opacity-50"
          >
            Cancel
          </button>
          <button
            type="submit"
            disabled={isSaving}
            className="min-h-[44px] px-5 py-2.5 rounded-xl bg-amber-500 hover:bg-amber-400 text-slate-950 font-black transition-all shadow-sm flex items-center justify-center gap-2 disabled:opacity-60"
          >
            {isSaving ? (
              <>
                <Loader2 className="w-4 h-4 animate-spin" />
                <span>Saving Address...</span>
              </>
            ) : (
              <>
                <Save className="w-4 h-4" />
                <span>{editingAddress ? "Save Changes" : "Save Address"}</span>
              </>
            )}
          </button>
        </div>
      </form>
    </>
  );
}

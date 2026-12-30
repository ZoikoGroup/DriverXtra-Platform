"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  MapPin,
  Plus,
  Edit3,
  Trash2,
  Star,
  Home,
  Building2,
  Tag,
  CheckCircle2,
  AlertCircle,
  Loader2,
  RefreshCw,
  Info,
  Phone,
} from "lucide-react";
import { api, ApiError, DeliveryAddress } from "@/lib/api/client";
import {
  getCountryConfig,
  getCheckoutEligibilityMessage,
  isCountryCheckoutSupported,
} from "@/lib/currencies";
import { resolveAddressInitialCountry } from "@/lib/buyer-currency";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import AddressFormModal from "./AddressFormModal";

interface AddressBookSectionProps {
  mode: "manage" | "select";
  selectedAddressId?: string | null;
  onSelectAddress?: (address: DeliveryAddress | null) => void;
  onAddressesLoaded?: (addresses: DeliveryAddress[]) => void;
  onAddressSaved?: (address: DeliveryAddress, wasEdit: boolean) => void;
  onAddressDeleted?: (deletedId: string, remaining: DeliveryAddress[]) => void;
  onUseOneTimeAddress?: () => void;
  initialCountryForNew?: string;
  defaultRecipientName?: string;
  defaultPhoneNumber?: string;
  refreshKey?: number;
}

function getLabelMeta(addr: DeliveryAddress) {
  if (addr.label === "OFFICE") {
    return { text: "Office", Icon: Building2 };
  }
  if (addr.label === "OTHER") {
    return { text: addr.custom_label?.trim() || "Other", Icon: Tag };
  }
  return { text: "Home", Icon: Home };
}

export default function AddressBookSection({
  mode,
  selectedAddressId = null,
  onSelectAddress,
  onAddressesLoaded,
  onAddressSaved,
  onAddressDeleted,
  onUseOneTimeAddress,
  initialCountryForNew = "",
  defaultRecipientName = "",
  defaultPhoneNumber = "",
  refreshKey = 0,
}: AddressBookSectionProps) {
  const { user } = useAuth();
  const resolvedInitialCountry = resolveAddressInitialCountry(user, initialCountryForNew);
  const [addresses, setAddresses] = useState<DeliveryAddress[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionSuccess, setActionSuccess] = useState<string | null>(null);

  const [modalOpen, setModalOpen] = useState(false);
  const [editingAddress, setEditingAddress] = useState<DeliveryAddress | null>(null);

  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [busyAddressId, setBusyAddressId] = useState<string | null>(null);

  const fetchAddresses = useCallback(async () => {
    setIsLoading(true);
    setLoadError(null);
    try {
      const list = await api.users.addresses.list();
      const safeList = Array.isArray(list) ? list : [];
      setAddresses(safeList);
      onAddressesLoaded?.(safeList);
    } catch (err: unknown) {
      setLoadError(
        err instanceof ApiError
          ? err.message
          : "Unable to load your saved delivery addresses. Please try again."
      );
    } finally {
      setIsLoading(false);
    }
  }, [onAddressesLoaded]);

  useEffect(() => {
    let active = true;
    api.users.addresses
      .list()
      .then((list) => {
        if (!active) return;
        const safeList = Array.isArray(list) ? list : [];
        setAddresses(safeList);
        setLoadError(null);
        onAddressesLoaded?.(safeList);
      })
      .catch((err: unknown) => {
        if (!active) return;
        setLoadError(
          err instanceof ApiError
            ? err.message
            : "Unable to load your saved delivery addresses. Please try again."
        );
      })
      .finally(() => {
        if (active) setIsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [onAddressesLoaded, refreshKey]);

  const showTempSuccess = (msg: string) => {
    setActionSuccess(msg);
    setTimeout(() => {
      setActionSuccess((curr) => (curr === msg ? null : curr));
    }, 4000);
  };

  const handleOpenAdd = () => {
    setActionError(null);
    setEditingAddress(null);
    setModalOpen(true);
  };

  const handleOpenEdit = (addr: DeliveryAddress) => {
    setActionError(null);
    setConfirmDeleteId(null);
    setEditingAddress(addr);
    setModalOpen(true);
  };

  const handleModalSuccess = async (saved: DeliveryAddress) => {
    const wasEdit = Boolean(editingAddress);
    await fetchAddresses();
    showTempSuccess(
      wasEdit ? "Delivery address updated." : "New delivery address saved."
    );
    onAddressSaved?.(saved, wasEdit);
    if (mode === "select") {
      const eligible = saved.is_checkout_eligible && isCountryCheckoutSupported(saved.country);
      if (eligible) {
        onSelectAddress?.(saved);
      } else if (wasEdit && selectedAddressId === saved.id) {
        // Deselect if edited into an unsupported country
        onSelectAddress?.(null);
      }
    }
  };

  const handleSetDefault = async (addr: DeliveryAddress) => {
    if (busyAddressId) return;
    setActionError(null);
    setActionSuccess(null);
    setBusyAddressId(addr.id);
    try {
      await api.users.addresses.setDefault(addr.id);
      await fetchAddresses();
      showTempSuccess("Default delivery address updated.");
    } catch (err: unknown) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to update default address."
      );
    } finally {
      setBusyAddressId(null);
    }
  };

  const handleConfirmDelete = async (addrId: string) => {
    if (busyAddressId) return;
    setActionError(null);
    setActionSuccess(null);
    setBusyAddressId(addrId);
    try {
      await api.users.addresses.remove(addrId);
      setConfirmDeleteId(null);
      const updatedList = await api.users.addresses.list();
      const safeRemaining = Array.isArray(updatedList) ? updatedList : [];
      setAddresses(safeRemaining);
      onAddressesLoaded?.(safeRemaining);
      onAddressDeleted?.(addrId, safeRemaining);
      showTempSuccess("Delivery address deleted.");
    } catch (err: unknown) {
      setActionError(
        err instanceof ApiError ? err.message : "Failed to delete delivery address."
      );
    } finally {
      setBusyAddressId(null);
    }
  };

  const isSelectMode = mode === "select";

  return (
    <div className="space-y-4">
      {/* Section Action Bar */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          {isSelectMode ? (
            <>
              <h4 className="text-xs font-black text-slate-900 uppercase tracking-wide flex items-center gap-1.5">
                <MapPin className="w-3.5 h-3.5 text-amber-600" />
                <span>Select Delivery Address</span>
              </h4>
              <p className="text-[11px] text-slate-500 mt-0.5">
                Choose a saved address or add a new one without leaving checkout.
              </p>
            </>
          ) : (
            <>
              <h2 className="text-sm font-bold text-slate-900 flex items-center gap-1.5">
                <MapPin className="w-4 h-4 text-amber-500" />
                <span>Saved Delivery Addresses ({addresses.length}/25)</span>
              </h2>
              <p className="text-xs text-slate-500 mt-0.5">
                Manage your shipping addresses for faster spare-parts checkout.
              </p>
            </>
          )}
        </div>

        <div className="flex items-center gap-2 shrink-0">
          {!isSelectMode && (
            <button
              type="button"
              onClick={fetchAddresses}
              disabled={isLoading}
              className="inline-flex items-center gap-1 px-3 py-2 rounded-xl border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-bold transition-colors disabled:opacity-50"
              title="Refresh saved addresses"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${isLoading ? "animate-spin text-amber-500" : ""}`} />
              <span className="hidden sm:inline">Refresh</span>
            </button>
          )}
          <button
            type="button"
            onClick={handleOpenAdd}
            className="inline-flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black transition-all shadow-xs"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>+ Add New Address</span>
          </button>
        </div>
      </div>

      {/* Feedback Banners */}
      {actionSuccess && (
        <div
          role="status"
          aria-live="polite"
          className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-emerald-900 text-xs font-semibold flex items-center gap-2"
        >
          <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
          <span>{actionSuccess}</span>
        </div>
      )}

      {actionError && (
        <div
          role="alert"
          className="p-3 rounded-xl bg-rose-50 border border-rose-200 text-rose-900 text-xs font-semibold flex items-center gap-2"
        >
          <AlertCircle className="w-4 h-4 text-rose-600 shrink-0" />
          <span>{actionError}</span>
        </div>
      )}

      {/* Content States */}
      {isLoading ? (
        <div className="p-6 rounded-2xl border border-slate-200 bg-slate-50/70 flex items-center justify-center gap-2.5 text-xs text-slate-500 font-semibold">
          <Loader2 className="w-4 h-4 animate-spin text-amber-500" />
          <span>Loading saved delivery addresses...</span>
        </div>
      ) : loadError ? (
        <div className="p-4 rounded-2xl border border-rose-200 bg-rose-50 text-rose-900 text-xs space-y-2.5">
          <div className="flex items-start gap-2 font-semibold">
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
            <span>{loadError}</span>
          </div>
          <button
            type="button"
            onClick={fetchAddresses}
            className="px-3 py-1.5 rounded-lg bg-white border border-rose-300 text-rose-800 font-bold hover:bg-rose-100 transition-colors"
          >
            Retry Loading Addresses
          </button>
        </div>
      ) : addresses.length === 0 ? (
        <div className="p-6 rounded-2xl border border-dashed border-slate-300 bg-slate-50/70 text-center space-y-3">
          <div className="w-10 h-10 rounded-full bg-amber-100 text-amber-700 flex items-center justify-center mx-auto">
            <MapPin className="w-5 h-5" />
          </div>
          <div className="space-y-1 max-w-sm mx-auto">
            <h5 className="text-xs font-bold text-slate-900">No Saved Addresses Yet</h5>
            <p className="text-[11px] text-slate-500">
              {isSelectMode
                ? "Add a delivery address now or use a one-time address below."
                : "Add your Home, Office, or workshop delivery addresses so you can check out in one click."}
            </p>
          </div>
          <div className="flex flex-wrap items-center justify-center gap-2">
            <button
              type="button"
              onClick={handleOpenAdd}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black transition-all shadow-xs"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Add First Address</span>
            </button>
            {isSelectMode && onUseOneTimeAddress && (
              <button
                type="button"
                onClick={onUseOneTimeAddress}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-300 bg-white hover:bg-slate-50 text-slate-700 text-xs font-bold transition-colors"
              >
                <span>Enter One-Time Address</span>
              </button>
            )}
          </div>
        </div>
      ) : (
        <div className={isSelectMode ? "space-y-2.5" : "grid grid-cols-1 md:grid-cols-2 gap-3.5"}>
          {addresses.map((addr) => {
            const { text: labelText, Icon: LabelIcon } = getLabelMeta(addr);
            const countryCfg = getCountryConfig(addr.country || addr.country_code);
            const isEligible =
              Boolean(addr.is_checkout_eligible) &&
              isCountryCheckoutSupported(addr.country || addr.country_code);
            const eligibilityMsg = !isEligible
              ? getCheckoutEligibilityMessage(addr.country || addr.country_code)
              : null;
            const isSelected = isSelectMode && selectedAddressId === addr.id;
            const isConfirmingDelete = confirmDeleteId === addr.id;
            const isBusy = busyAddressId === addr.id;

            return (
              <div
                key={addr.id}
                className={`rounded-2xl border p-4 transition-all ${
                  isSelectMode && !isEligible
                    ? "bg-slate-50 border-slate-200 opacity-85"
                    : isSelected
                    ? "bg-amber-50/60 border-amber-500 ring-1 ring-amber-500 shadow-xs"
                    : "bg-white border-slate-200 hover:border-slate-300 shadow-xs"
                }`}
              >
                <div className="flex items-start gap-3">
                  {isSelectMode && (
                    <div className="pt-0.5 shrink-0">
                      <input
                        id={`select-addr-${addr.id}`}
                        type="radio"
                        name="checkout-delivery-address"
                        checked={isSelected}
                        disabled={!isEligible || isBusy}
                        onChange={() => {
                          if (isEligible && onSelectAddress) {
                            onSelectAddress(addr);
                          }
                        }}
                        aria-label={`Deliver to ${labelText} address for ${addr.recipient_name}`}
                        className="w-4 h-4 accent-amber-500 cursor-pointer disabled:cursor-not-allowed"
                      />
                    </div>
                  )}

                  <div className="flex-1 min-w-0 space-y-2">
                    {/* Badges row */}
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-slate-100 text-slate-800 border border-slate-200 text-[10px] font-bold uppercase tracking-wide">
                        <LabelIcon className="w-3 h-3 text-slate-500" />
                        <span>{labelText}</span>
                      </span>

                      {addr.is_default && (
                        <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-md bg-amber-100 text-amber-900 border border-amber-300 text-[10px] font-black uppercase">
                          <Star className="w-2.5 h-2.5 fill-amber-500 text-amber-600" />
                          <span>Default</span>
                        </span>
                      )}

                      <span className="text-[11px] font-semibold text-slate-500 ml-auto">
                        {countryCfg ? `${countryCfg.flag} ${countryCfg.name}` : addr.country}
                      </span>
                    </div>

                    {/* Address content (clickable in select mode if eligible) */}
                    {isSelectMode ? (
                      <label
                        htmlFor={`select-addr-${addr.id}`}
                        className={`block space-y-1 text-xs ${
                          isEligible ? "cursor-pointer" : "cursor-not-allowed"
                        }`}
                      >
                        <div className="font-black text-slate-900">{addr.recipient_name}</div>
                        <p className="text-slate-600 text-[11px] leading-relaxed">
                          {addr.address_line1}
                          {addr.address_line2 ? `, ${addr.address_line2}` : ""}
                          <br />
                          {addr.city}, {addr.state} - {addr.postal_code}
                          <br />
                          {addr.country}
                        </p>
                        <p className="text-[11px] text-slate-500 font-mono flex items-center gap-1">
                          <Phone className="w-3 h-3 text-slate-400" />
                          <span>{addr.phone_number}</span>
                        </p>
                      </label>
                    ) : (
                      <div className="space-y-1 text-xs">
                        <div className="font-black text-slate-900">{addr.recipient_name}</div>
                        <p className="text-slate-600 text-[11px] leading-relaxed">
                          {addr.address_line1}
                          {addr.address_line2 ? `, ${addr.address_line2}` : ""}
                          <br />
                          {addr.city}, {addr.state} - {addr.postal_code}
                          <br />
                          {addr.country}
                        </p>
                        <p className="text-[11px] text-slate-500 font-mono flex items-center gap-1">
                          <Phone className="w-3 h-3 text-slate-400" />
                          <span>{addr.phone_number}</span>
                        </p>
                      </div>
                    )}

                    {/* Unsupported Checkout Notice */}
                    {!isEligible && eligibilityMsg && (
                      <div className="p-2 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-[10px] flex items-start gap-1.5">
                        <Info className="w-3.5 h-3.5 text-amber-600 shrink-0 mt-0.5" />
                        <span>
                          {isSelectMode
                            ? `Unavailable for checkout: ${eligibilityMsg}`
                            : "Saved in address book. Checkout is currently enabled only for India and the UK."}
                        </span>
                      </div>
                    )}

                    {/* Card Actions */}
                    <div className="pt-2 border-t border-slate-100 flex flex-wrap items-center gap-2 text-[11px]">
                      <button
                        type="button"
                        onClick={() => handleOpenEdit(addr)}
                        disabled={isBusy}
                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 font-bold transition-colors disabled:opacity-50"
                      >
                        <Edit3 className="w-3 h-3" />
                        <span>Edit</span>
                      </button>

                      {!addr.is_default && (
                        <button
                          type="button"
                          onClick={() => handleSetDefault(addr)}
                          disabled={isBusy}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-amber-200 bg-amber-50/70 hover:bg-amber-100 text-amber-900 font-bold transition-colors disabled:opacity-50"
                        >
                          {isBusy ? (
                            <Loader2 className="w-3 h-3 animate-spin" />
                          ) : (
                            <Star className="w-3 h-3 text-amber-600" />
                          )}
                          <span>Set as Default</span>
                        </button>
                      )}

                      {!isConfirmingDelete ? (
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(addr.id)}
                          disabled={isBusy}
                          className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-rose-200 bg-white hover:bg-rose-50 text-rose-600 font-bold transition-colors ml-auto disabled:opacity-50"
                        >
                          <Trash2 className="w-3 h-3" />
                          <span>Delete</span>
                        </button>
                      ) : (
                        <div className="flex items-center gap-1.5 ml-auto">
                          <button
                            type="button"
                            onClick={() => handleConfirmDelete(addr.id)}
                            disabled={isBusy}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-bold transition-colors disabled:opacity-50"
                          >
                            {isBusy && <Loader2 className="w-3 h-3 animate-spin" />}
                            <span>Confirm Delete</span>
                          </button>
                          <button
                            type="button"
                            onClick={() => setConfirmDeleteId(null)}
                            disabled={isBusy}
                            className="px-2 py-1 rounded-lg border border-slate-200 text-slate-600 hover:bg-slate-100 font-semibold"
                          >
                            Cancel
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {isSelectMode && addresses.length > 0 && onUseOneTimeAddress && (
        <div className="pt-1 flex justify-end">
          <button
            type="button"
            onClick={onUseOneTimeAddress}
            className="text-[11px] font-bold text-amber-700 hover:text-amber-800 underline underline-offset-2"
          >
            Or enter a one-time delivery address without selecting from saved addresses
          </button>
        </div>
      )}

      {/* Modal for Adding / Editing Addresses */}
      <AddressFormModal
        isOpen={modalOpen}
        onClose={() => {
          setModalOpen(false);
          setEditingAddress(null);
        }}
        onSuccess={handleModalSuccess}
        editingAddress={editingAddress}
        initialCountry={resolvedInitialCountry}
        initialRecipientName={defaultRecipientName}
        initialPhoneNumber={defaultPhoneNumber}
        defaultIsDefault={addresses.length === 0}
      />
    </div>
  );
}

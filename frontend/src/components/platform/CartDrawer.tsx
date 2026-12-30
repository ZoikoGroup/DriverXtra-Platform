"use client";

import React, { useEffect, useRef, useState } from "react";
import Image from "next/image";
import {
  ShoppingCart,
  X,
  Plus,
  Minus,
  Trash2,
  Store,
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ArrowRight,
  ArrowLeft,
  ShieldCheck,
  RefreshCw,
  Wrench,
  PackageCheck,
  Car,
  MapPin,
  Phone,
  User as UserIcon,
  Check,
  Copy,
  Loader2,
  Receipt,
  Truck,
  Package,
  CreditCard,
  Banknote,
  Clock,
} from "lucide-react";
import { useCart, CartItem } from "@/context/CartContext";
import {
  api,
  ApiError,
  resolveMediaUrl,
  PlatformOrder,
  PaymentMethodOption,
  PaymentSessionResponse,
  DeliveryAddress,
  AddressLabelType,
} from "@/lib/api/client";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import { useMarket } from "@/context/MarketContext";
import {
  SUPPORTED_COUNTRIES,
  INDIAN_STATES,
  UK_REGIONS,
  getActiveCheckoutCurrencies,
  getCountryConfig,
  getCurrencyForCountry as getRegistryCurrency,
  getCurrencyDecimalPlaces,
  formatCurrencyAmount,
  isCountryCheckoutSupported,
  getCheckoutEligibilityMessage,
} from "@/lib/currencies";
import { parseMajorToMinor } from "@/lib/money";
import {
  isSandboxSimulationAllowed,
  isValidStripeCheckoutUrl,
  resolvePaymentProvider,
} from "@/lib/payment-helpers";
import {
  convertBuyerCurrencyAmount,
  formatBuyerMonetaryAmount,
  formatSubtotalsByCurrency,
  getRegionalPhonePlaceholder,
  getTaxRegimeDisplay,
  isSupportedCheckoutCurrency,
  normalizeCurrencyCode,
  summarizeCartCurrencies,
} from "@/lib/buyer-currency";
import AddressBookSection from "./AddressBookSection";

// ENG-01 / ENG-03: the buyer must choose a delivery country explicitly. There is no implicit default country.
const DELIVERY_COUNTRY_REQUIRED_MESSAGE = "Please select a delivery country to continue.";

// User-facing text for the backend's payment-availability reason codes (ENG-01). These only explain the
// backend's decision; they never imply that any method or country is available.
const PAYMENT_REASON_MESSAGES: Record<string, string> = {
  MARKET_NOT_SPECIFIED: "Select a delivery country to see which payment methods are available.",
  MARKET_NOT_ENABLED: "Online payment is not available for deliveries to the selected country.",
  CURRENCY_NOT_SUPPORTED: "Online payment is not available in this currency for the selected delivery country.",
  PROVIDER_NOT_CONFIGURED: "Online payment is temporarily unavailable. Please try again later.",
  PROVIDER_NOT_ELIGIBLE: "Online payment is not yet approved for the selected delivery country and currency.",
  COD_NOT_ELIGIBLE: "Cash on Delivery is not available for this order.",
};

function paymentUnavailableMessage(reasonCode?: string | null, backendReason?: string | null): string {
  const known = reasonCode ? PAYMENT_REASON_MESSAGES[reasonCode] : undefined;
  if (known && (reasonCode === "COD_NOT_ELIGIBLE" || reasonCode === "PROVIDER_NOT_ELIGIBLE") && backendReason) {
    return `${known} ${backendReason}`;
  }
  return known || backendReason || "This payment method is not available for this order.";
}

// The API client keeps the backend error body in ApiError.details; read its machine-readable fields.
function getApiErrorBody(err: unknown): Record<string, unknown> | null {
  if (err instanceof ApiError && err.details && typeof err.details === "object" && !Array.isArray(err.details)) {
    return err.details as Record<string, unknown>;
  }
  return null;
}

function generateNewIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && crypto.randomUUID) {
    return crypto.randomUUID();
  }
  return `dx-idem-${Date.now()}-${Math.random().toString(36).substring(2, 9)}`;
}

interface RazorpaySuccessResponse {
  razorpay_payment_id: string;
  razorpay_order_id: string;
  razorpay_signature: string;
}

interface RazorpayErrorResponse {
  error?: {
    code?: string;
    description?: string;
    source?: string;
    step?: string;
    reason?: string;
    metadata?: {
      payment_id?: string;
      order_id?: string;
    };
    payment_id?: string;
  };
}

interface RazorpayOptions {
  key: string;
  amount: number;
  currency: string;
  name: string;
  description: string;
  order_id: string;
  prefill?: {
    name?: string;
    email?: string;
    contact?: string;
  };
  notes?: Record<string, string>;
  theme?: {
    color?: string;
  };
  config?: unknown;
  modal?: {
    confirm_close?: boolean;
    ondismiss?: () => void;
  };
  handler?: (response: RazorpaySuccessResponse) => void | Promise<void>;
}

interface RazorpayInstance {
  open: () => void;
  on: (event: string, handler: (resp: RazorpayErrorResponse) => void) => void;
}

interface StripeInstance {
  elements?: () => unknown;
}

export interface ActiveCheckoutSession extends Partial<PaymentSessionResponse> {
  is_available?: boolean;
  amount_minor?: number;
  is_test_mode?: boolean;
  error?: string;
  methods_info?: {
    upi?: boolean;
    upi_intent?: boolean;
    card?: boolean;
    netbanking?: boolean;
  };
}

declare global {
  interface Window {
    Razorpay?: new (options: RazorpayOptions) => RazorpayInstance;
    Stripe?: (publishableKey: string) => StripeInstance | null;
  }
}

interface CartDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  onNavigate?: (tab: string, itemData?: { type: string; id: string; raw?: unknown }) => void;
}

type CheckoutStep = "cart" | "shipping" | "review" | "confirmed";

interface ShippingFormData {
  shipping_name: string;
  shipping_phone: string;
  shipping_address_line1: string;
  shipping_address_line2: string;
  shipping_city: string;
  shipping_state: string;
  shipping_postal_code: string;
  shipping_country: string;
}

interface CalculatedItem {
  listing_id: string;
  title: string;
  brand: string;
  mpn?: string;
  hsn_code?: string;
  gst_rate: string;
  unit_price: string;
  source_price?: string;
  source_currency?: string;
  is_converted?: boolean;
  retail_unit_price?: string;
  discount_amount?: string;
  pricing_tier?: string;
  quantity: number;
  taxable_amount: string;
  cgst_amount: string;
  sgst_amount: string;
  igst_amount: string;
  tax_amount: string;
  total_amount: string;
}

interface AuthoritativeCalculation {
  subtotal_taxable_amount: string;
  cgst_amount: string;
  sgst_amount: string;
  igst_amount: string;
  total_tax_amount: string;
  total_amount: string;
  currency: string;
  has_fx_conversion?: boolean;
  place_of_supply?: string;
  seller_state?: string;
  total_discount_amount?: string;
  is_dealer_order?: boolean;
  pricing_tier?: string;
  items: CalculatedItem[];
}

function loadRazorpayScript(): Promise<boolean> {
  return new Promise((resolve) => {
    if (typeof window === "undefined") {
      resolve(false);
      return;
    }
    if (window.Razorpay) {
      resolve(true);
      return;
    }
    const existing = document.getElementById("razorpay-checkout-js");
    if (existing) {
      if (window.Razorpay) {
        resolve(true);
      } else {
        existing.addEventListener("load", () => resolve(true));
        existing.addEventListener("error", () => resolve(false));
      }
      return;
    }
    const script = document.createElement("script");
    script.id = "razorpay-checkout-js";
    script.src = "https://checkout.razorpay.com/v1/checkout.js";
    script.async = true;
    script.onload = () => resolve(true);
    script.onerror = () => resolve(false);
    document.body.appendChild(script);
  });
}

export default function CartDrawer({ isOpen, onClose, onNavigate }: CartDrawerProps) {
  const { user } = useAuth();
  const { selectedConfig, exchangeRates } = useMarket();
  const {
    items,
    totalUnits,
    displayedSubtotal,
    estimatedLocalSubtotal,
    estimatedLocalCurrency,
    currency,
    currencies,
    hasMixedCurrencies,
    hasMissingCurrency,
    hasUnsupportedCurrency,
    canConvertMixedCurrencies,
    subtotalsByCurrency,
    mixedCurrencyWarning,
    currencyValidationError,
    canCheckoutCurrency,
    groupedBySeller,
    updateQuantity,
    removeItem,
    clearCart,
    validateInventory,
    isValidating,
    lastValidationResult,
  } = useCart();

  // Multi-step checkout states
  const [step, setStep] = useState<CheckoutStep>("cart");
  const [confirmClearOpen, setConfirmClearOpen] = useState(false);
  const [checkoutNotice, setCheckoutNotice] = useState<string | null>(null);
  const [checkoutError, setCheckoutError] = useState<string | null>(null);
  const [priceChangeAlert, setPriceChangeAlert] = useState<{
    reviewed: string;
    updated: string;
  } | null>(null);

  // Loading & submission locks
  const [isCalculating, setIsCalculating] = useState(false);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [idempotencyKey, setIdempotencyKey] = useState<string>("");
  const [copiedOrderId, setCopiedOrderId] = useState(false);

  // Authoritative calculation & order confirmation data
  const [calculation, setCalculation] = useState<AuthoritativeCalculation | null>(null);
  const [confirmedOrder, setConfirmedOrder] = useState<PlatformOrder | null>(null);
  const [pendingSession, setPendingSession] = useState<ActiveCheckoutSession | null>(null);
  const [isCancellingOrder, setIsCancellingOrder] = useState<boolean>(false);

  // Shipping Form State
  const [shippingForm, setShippingForm] = useState<ShippingFormData>(() => ({
    shipping_name: user?.fullName || "",
    shipping_phone: "",
    shipping_address_line1: "",
    shipping_address_line2: "",
    shipping_city: "",
    shipping_state: "",
    shipping_postal_code: "",
    shipping_country: "", // ENG-01/ENG-03: no implicit default; the buyer must select a delivery country
  }));
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});

  // Saved Delivery Address State (Stage 2B)
  const [savedAddresses, setSavedAddresses] = useState<DeliveryAddress[]>([]);
  const [selectedAddressId, setSelectedAddressId] = useState<string | null>(null);
  const [entryMode, setEntryMode] = useState<"saved" | "manual">("manual");
  const [saveManualAddress, setSaveManualAddress] = useState<boolean>(false); // unchecked by default
  const [manualAddressLabel, setManualAddressLabel] = useState<AddressLabelType>("HOME");
  const [manualCustomLabel, setManualCustomLabel] = useState<string>("");
  const [addressRefreshKey, setAddressRefreshKey] = useState<number>(0);

  const selectedAddressIdRef = React.useRef<string | null>(null);
  const hasAutoAppliedDefaultRef = React.useRef<boolean>(false);
  const userExplicitEntryModeRef = React.useRef<boolean>(false);
  const shippingCountryRef = React.useRef<string>("");
  const validateInventoryRef = React.useRef(validateInventory);

  useEffect(() => {
    selectedAddressIdRef.current = selectedAddressId;
  }, [selectedAddressId]);

  useEffect(() => {
    shippingCountryRef.current = shippingForm.shipping_country;
  }, [shippingForm.shipping_country]);

  useEffect(() => {
    validateInventoryRef.current = validateInventory;
  }, [validateInventory]);

  // Payment Method & Status
  const [paymentMethod, setPaymentMethod] = useState<"ONLINE" | "COD">("ONLINE");
  const [availableMethods, setAvailableMethods] = useState<PaymentMethodOption[]>([]);
  const [isVerifyingPayment, setIsVerifyingPayment] = useState(false);
  const [paymentVerifiedSuccess, setPaymentVerifiedSuccess] = useState<string | null>(null);

  const getCurrencyForCountry = (country: string): string => {
    const curr = getRegistryCurrency(country);
    return curr || "";
  };

  const getValidRegionForCountry = (country: string, currentRegion?: string): string => {
    const conf = getCountryConfig(country);
    const countryCode = conf ? conf.code : "";
    if (countryCode === "GB") {
      const exists = UK_REGIONS.some((r) => r.code === currentRegion);
      return exists ? (currentRegion as string) : "London";
    } else if (countryCode === "IN") {
      const exists = INDIAN_STATES.some((s) => s.code === currentRegion);
      return exists ? (currentRegion as string) : "MH";
    } else {
      return currentRegion || "International";
    }
  };

  const hasDeliveryCountry = shippingForm.shipping_country.trim() !== "";
  const isDeliveryCountryEligible = hasDeliveryCountry
    ? isCountryCheckoutSupported(shippingForm.shipping_country)
    : false;
  const selectedSavedAddress = savedAddresses.find((a) => a.id === selectedAddressId) || null;
  const buyerDisplayCurrency = normalizeCurrencyCode(selectedConfig?.currency || "");
  const cartCurrencyBlockReason =
    hasMissingCurrency ||
    hasUnsupportedCurrency ||
    (hasMixedCurrencies && !canConvertMixedCurrencies)
      ? currencyValidationError ||
        `Checkout requires a single supported currency (${Array.from(getActiveCheckoutCurrencies()).join(", ") || "INR, GBP"}). Review your cart items before continuing.`
      : null;

  // Show the "select a delivery country" validation on the country field and in the checkout banner.
  const flagDeliveryCountryRequired = () => {
    setFieldErrors((prev) => ({ ...prev, shipping_country: DELIVERY_COUNTRY_REQUIRED_MESSAGE }));
    setCheckoutError(DELIVERY_COUNTRY_REQUIRED_MESSAGE);
  };

  // Handles backend delivery-country, address, and payment method errors clearly.
  const handleCheckoutCodeError = (err: unknown): boolean => {
    const body = getApiErrorBody(err);
    if (body?.code === "DELIVERY_COUNTRY_REQUIRED") {
      flagDeliveryCountryRequired();
      setStep("shipping");
      return true;
    }
    if (body?.code === "UNSUPPORTED_CHECKOUT_COUNTRY") {
      const msg =
        (typeof body.error === "string" && body.error) ||
        getCheckoutEligibilityMessage(shippingForm.shipping_country);
      setCalculation(null);
      setAvailableMethods([]);
      setCheckoutError(msg);
      setStep("shipping");
      return true;
    }
    if (body?.code === "ADDRESS_NOT_FOUND") {
      const msg =
        (typeof body.error === "string" && body.error) ||
        "The selected delivery address could not be found. Please choose another address.";
      setSelectedAddressId(null);
      setCalculation(null);
      setAvailableMethods([]);
      setAddressRefreshKey((k) => k + 1);
      setCheckoutError(msg);
      setStep("shipping");
      return true;
    }
    if (body?.code === "PAYMENT_METHOD_UNAVAILABLE") {
      if (Array.isArray(body.available_payment_methods)) {
        setAvailableMethods(body.available_payment_methods as PaymentMethodOption[]);
      }
      const reasonCode = typeof body.reason_code === "string" ? body.reason_code : null;
      setCheckoutError(paymentUnavailableMessage(reasonCode, null));
      return true;
    }
    return false;
  };

  const applySavedAddress = React.useCallback(
    (addr: DeliveryAddress | null, options?: { skipValidate?: boolean }) => {
      if (!addr) {
        setSelectedAddressId(null);
        setCalculation(null);
        setAvailableMethods([]);
        return;
      }

      if (!addr.is_checkout_eligible || !isCountryCheckoutSupported(addr.country)) {
        setCheckoutError(getCheckoutEligibilityMessage(addr.country));
        return;
      }

      setSelectedAddressId(addr.id);
      setEntryMode("saved");
      setShippingForm({
        shipping_name: addr.recipient_name,
        shipping_phone: addr.phone_number,
        shipping_address_line1: addr.address_line1,
        shipping_address_line2: addr.address_line2 || "",
        shipping_city: addr.city,
        shipping_state: addr.state,
        shipping_postal_code: addr.postal_code,
        shipping_country: addr.country,
      });
      setFieldErrors({});
      setCalculation(null);
      setAvailableMethods([]);
      setCheckoutError(null);
      setPriceChangeAlert(null);
      setIdempotencyKey("");
      setStep((prev) => (prev === "review" ? "shipping" : prev));

      if (!options?.skipValidate) {
        const destCurrency = getRegistryCurrency(addr.country);
        if (destCurrency) {
          validateInventoryRef.current({
            country: addr.country,
            currency: destCurrency,
            place_of_supply: addr.state,
          });
        }
      }
    },
    []
  );

  const handleAddressesLoaded = React.useCallback(
    (addresses: DeliveryAddress[]) => {
      setSavedAddresses(addresses);
      if (addresses.length === 0) {
        setSelectedAddressId(null);
        setEntryMode("manual");
        return;
      }

      const currentSelectedId = selectedAddressIdRef.current;
      if (currentSelectedId) {
        const stillExists = addresses.find((a) => a.id === currentSelectedId);
        if (!stillExists || !stillExists.is_checkout_eligible || !isCountryCheckoutSupported(stillExists.country)) {
          setSelectedAddressId(null);
          setCalculation(null);
          setAvailableMethods([]);
        }
      }

      // Auto-apply eligible default saved address once on first load (never auto-select unsupported defaults)
      if (!hasAutoAppliedDefaultRef.current && !userExplicitEntryModeRef.current) {
        hasAutoAppliedDefaultRef.current = true;
        setEntryMode("saved");
        const defaultAddr = addresses.find(
          (a) => a.is_default && a.is_checkout_eligible && isCountryCheckoutSupported(a.country)
        );
        if (defaultAddr && (!shippingCountryRef.current || shippingCountryRef.current === defaultAddr.country)) {
          applySavedAddress(defaultAddr, { skipValidate: true });
          const destCurrency = getRegistryCurrency(defaultAddr.country);
          if (destCurrency) {
            validateInventoryRef.current({
              country: defaultAddr.country,
              currency: destCurrency,
              place_of_supply: defaultAddr.state,
            });
          }
        }
      }
    },
    [applySavedAddress]
  );

  // Pre-load saved addresses when drawer opens so eligible default address applies immediately
  useEffect(() => {
    if (!isOpen || !user) return;
    let active = true;
    api.users.addresses
      .list()
      .then((addresses) => {
        if (!active) return;
        handleAddressesLoaded(Array.isArray(addresses) ? addresses : []);
      })
      .catch(() => {
        // Non-blocking: AddressBookSection handles explicit loading errors on Step 2
      });
    return () => {
      active = false;
    };
  }, [isOpen, user, handleAddressesLoaded]);

  // Reset auto-apply flag when drawer closes or user signs out
  useEffect(() => {
    if (!isOpen) {
      hasAutoAppliedDefaultRef.current = false;
      userExplicitEntryModeRef.current = false;
    }
  }, [isOpen]);

  const handleCountryChange = (newCountry: string) => {
    if (!newCountry.trim()) return; // the placeholder is not a country
    const validRegion = getValidRegionForCountry(newCountry, shippingForm.shipping_state);
    const newCurrency = getCurrencyForCountry(newCountry);

    // Clear selected saved address if switching to a different destination country
    if (selectedSavedAddress && selectedSavedAddress.country !== newCountry) {
      setSelectedAddressId(null);
    }

    setShippingForm((prev) => ({
      ...prev,
      shipping_country: newCountry,
      shipping_state: validRegion,
      shipping_postal_code: "",
    }));
    setFieldErrors({});
    setCalculation(null);
    setAvailableMethods([]);
    setPriceChangeAlert(null);
    setIdempotencyKey("");
    if (step === "review") {
      setStep("shipping");
    }

    if (!isCountryCheckoutSupported(newCountry)) {
      setCheckoutError(getCheckoutEligibilityMessage(newCountry));
      return;
    }

    setCheckoutError(null);
    // Refresh authoritative prices and stock for the new destination country when cart currencies are valid
    if (!cartCurrencyBlockReason) {
      validateInventory({
        country: newCountry,
        currency: newCurrency,
        place_of_supply: validRegion,
      });
    }
  };


  const openRazorpayCheckout = async (order: PlatformOrder, session: ActiveCheckoutSession | null) => {
    setIsVerifyingPayment(true);
    setCheckoutError(null);

    let activeSession = session;
    if (activeSession && activeSession.is_available === false) {
      setIsVerifyingPayment(false);
      setIsSubmitting(false);
      setConfirmedOrder(order);
      setStep("confirmed");
      setCheckoutError(activeSession.error || "Online payments are currently unavailable on this server.");
      return;
    }
    if (!activeSession || !activeSession.provider_order_id) {
      try {
        const sessionRes = await api.marketplace.createPaymentSession(order.id);
        if (sessionRes && sessionRes.payment_session) {
          activeSession = sessionRes.payment_session;
          setPendingSession(activeSession);
        }
      } catch (err: unknown) {
        console.warn("Could not retrieve fresh payment session:", err);
      }
    }

    if (activeSession && activeSession.expires_in_seconds !== undefined && activeSession.expires_in_seconds <= 15) {
      setIsVerifyingPayment(false);
      setIsSubmitting(false);
      setConfirmedOrder(order);
      setStep("confirmed");
      setCheckoutError("Payment session has expired. The 30-minute stock reservation window has elapsed. Please restart checkout to re-reserve items.");
      return;
    }

    const loaded = await loadRazorpayScript();
    if (!loaded || !window.Razorpay) {
      setIsVerifyingPayment(false);
      setIsSubmitting(false);
      setConfirmedOrder(order);
      setStep("confirmed");
      setCheckoutError("Razorpay Checkout SDK could not be loaded directly. Please check your network connection and retry.");
      return;
    }

    try {
      const rzpCurr = activeSession?.currency || order.currency || "";
      const options: RazorpayOptions = {
        key: activeSession?.key_id || process.env.NEXT_PUBLIC_RAZORPAY_KEY_ID || "rzp_test_placeholder_key",
        amount:
          activeSession?.amount_minor ||
          parseMajorToMinor(String(order.total_amount || "0"), getCurrencyDecimalPlaces(rzpCurr)) ||
          0,
        currency: rzpCurr,
        name: "DriverXtra Platform",
        description: `Order ${order.order_number}`,
        order_id: activeSession?.provider_order_id || order.payment_reference || "",
        prefill: {
          name: shippingForm.shipping_name || user?.fullName || "",
          email: user?.email || "",
          contact: shippingForm.shipping_phone || "",
        },
        notes: {
          order_number: order.order_number,
          order_id: order.id,
        },
        theme: {
          color: "#f59e0b",
        },
        config: {
          display: {
            blocks: {
              upi: {
                name: "Pay via UPI",
                instruments: [
                  {
                    method: "upi",
                  },
                ],
              },
              other: {
                name: "Cards, NetBanking & Wallets",
                instruments: [
                  { method: "card" },
                  { method: "netbanking" },
                  { method: "wallet" },
                ],
              },
            },
            sequence: ["block.upi", "block.other"],
            preferences: {
              show_default_blocks: true,
            },
          },
        },
        handler: async function (response: {
          razorpay_payment_id: string;
          razorpay_order_id: string;
          razorpay_signature: string;
        }) {
          setIsVerifyingPayment(true);
          setCheckoutError(null);
          try {
            const verifyRes = await api.marketplace.verifyPayment(order.id, {
              razorpay_payment_id: response.razorpay_payment_id,
              razorpay_order_id: response.razorpay_order_id,
              razorpay_signature: response.razorpay_signature,
              amount: order.total_amount,
              currency: order.currency,
            });
            if (verifyRes.status === "success" && verifyRes.order) {
              clearCart(); // Cart cleared ONLY on verified success!
              setIdempotencyKey("");
              setConfirmedOrder(verifyRes.order);
              setStep("confirmed");
              setPaymentVerifiedSuccess("Online payment verified and confirmed via Razorpay!");
            } else {
              setCheckoutError(verifyRes.error || "Payment verification failed.");
            }
          } catch (err: unknown) {
            setCheckoutError(err instanceof Error ? err.message : "Payment verification failed.");
          } finally {
            setIsVerifyingPayment(false);
            setIsSubmitting(false);
          }
        },
        modal: {
          confirm_close: true,
          ondismiss: function () {
            setIsSubmitting(false);
            setIsVerifyingPayment(false);
            setConfirmedOrder(order);
            setStep("confirmed");
            setCheckoutError("Payment checkout was cancelled or dismissed. Your order is pending payment and stock is reserved. You can complete payment below or cancel the order to restore items.");
          },
        },
      };

      const RazorpayClass = window.Razorpay;
      if (!RazorpayClass) return;
      const rzp = new RazorpayClass(options);
      rzp.on("payment.failed", async function (resp: RazorpayErrorResponse) {
        setIsSubmitting(false);
        setIsVerifyingPayment(false);
        const desc = resp?.error?.description || "Payment failed or was declined.";
        const payId = resp?.error?.metadata?.payment_id || resp?.error?.payment_id || "";
        const code = resp?.error?.code || "";
        try {
          await api.marketplace.reportPaymentFailure(order.id, {
            reason: desc,
            error_description: desc,
            payment_id: payId,
            error_code: code,
          });
        } catch (failErr) {
          console.warn("Could not report payment failure to server:", failErr);
        }
        setConfirmedOrder(order);
        setStep("confirmed");
        setCheckoutError(`Payment failed: ${desc}. Please retry or choose another payment method.`);
      });
      rzp.open();
    } catch (e: unknown) {
      setIsSubmitting(false);
      setIsVerifyingPayment(false);
      setConfirmedOrder(order);
      setStep("confirmed");
      setCheckoutError(e instanceof Error ? e.message : "Failed to launch Razorpay Checkout. Please check your network connection and retry.");
    }
  };

  const openStripeCheckout = async (order: PlatformOrder, session: ActiveCheckoutSession | null) => {
    setIsVerifyingPayment(true);
    setCheckoutError(null);

    let activeSession = session;
    if (activeSession && activeSession.is_available === false) {
      setIsVerifyingPayment(false);
      setIsSubmitting(false);
      setConfirmedOrder(order);
      setStep("confirmed");
      setCheckoutError(activeSession.error || "Online card payments via Stripe are currently unavailable on this server.");
      return;
    }

    const returnUrl = typeof window !== "undefined"
      ? `${window.location.origin}/platform?tab=my_orders&stripe_checkout=true&order_id=${encodeURIComponent(order.id)}`
      : "";
    const cancelUrl = typeof window !== "undefined"
      ? `${window.location.origin}/platform?tab=my_orders&stripe_checkout=cancelled&order_id=${encodeURIComponent(order.id)}`
      : "";

    if (!activeSession || (!activeSession.checkout_url && !activeSession.url)) {
      try {
        const sessionRes = await api.marketplace.createPaymentSession(order.id, {
          return_url: returnUrl,
          cancel_url: cancelUrl,
        });
        if (sessionRes && sessionRes.payment_session) {
          activeSession = sessionRes.payment_session;
          setPendingSession(activeSession);
        }
      } catch (err: unknown) {
        console.error("Could not retrieve fresh Stripe payment session:", err);
        const errMsg =
          err instanceof Error
            ? err.message
            : "Failed to initialize Stripe payment session with server.";
        setIsVerifyingPayment(false);
        setIsSubmitting(false);
        setConfirmedOrder(order);
        setStep("confirmed");
        setCheckoutError(errMsg);
        return;
      }
    }

    if (activeSession && activeSession.expires_in_seconds !== undefined && activeSession.expires_in_seconds <= 15) {
      setIsVerifyingPayment(false);
      setIsSubmitting(false);
      setConfirmedOrder(order);
      setStep("confirmed");
      setCheckoutError("Payment session has expired. The 30-minute stock reservation window has elapsed. Please restart checkout to re-reserve items.");
      return;
    }

    const rawUrl = activeSession?.checkout_url || activeSession?.url;
    const checkoutUrl = typeof rawUrl === "string" ? rawUrl.trim() : "";

    if (isValidStripeCheckoutUrl(checkoutUrl)) {
      setConfirmedOrder(order);
      window.location.assign(checkoutUrl);
      return;
    }

    setIsVerifyingPayment(false);
    setIsSubmitting(false);
    setConfirmedOrder(order);
    setStep("confirmed");
    const errorMsg =
      activeSession?.error ||
      (checkoutUrl && (checkoutUrl.includes("tab=my_orders") || checkoutUrl.includes("localhost"))
        ? "Payment gateway returned an invalid loopback URL instead of hosted Stripe Checkout. Please verify Stripe configuration."
        : "Unable to launch Stripe Checkout: The payment gateway did not return a valid hosted checkout URL. Please try again or contact support.");
    setCheckoutError(errorMsg);
  };

  const handleCancelUnpaidOrder = async () => {
    if (!confirmedOrder || isCancellingOrder) return;
    setIsCancellingOrder(true);
    setCheckoutError(null);
    try {
      const res = await api.marketplace.cancelPayment(confirmedOrder.id, "Payment cancelled by buyer.");
      if (res.status === "success") {
        setConfirmedOrder(null);
        setPendingSession(null);
        setIdempotencyKey("");
        setStep("cart");
        setPaymentVerifiedSuccess(null);
      } else {
        setCheckoutError(res.error || "Failed to cancel order.");
      }
    } catch (err: unknown) {
      setCheckoutError(err instanceof Error ? err.message : "Failed to cancel order.");
    } finally {
      setIsCancellingOrder(false);
    }
  };

  const handleSimulatePayment = async () => {
    if (!confirmedOrder || isVerifyingPayment) return;
    if (!isSandboxSimulationAllowed(process.env.NODE_ENV, pendingSession?.is_test_mode)) {
      setCheckoutError("Simulated test-mode payments are strictly disabled in production environments.");
      return;
    }
    setIsVerifyingPayment(true);
    setCheckoutError(null);
    try {
      const res = await api.marketplace.simulateTestPayment(confirmedOrder.id);
      if (res.status === "success" && res.order) {
        clearCart();
        setIdempotencyKey("");
        setConfirmedOrder(res.order);
        setPaymentVerifiedSuccess("Online payment verified and confirmed via provider sandbox!");
      } else {
        setCheckoutError(res.error || "Payment verification failed.");
      }
    } catch (err: unknown) {
      setCheckoutError(err instanceof Error ? err.message : "Payment verification failed.");
    } finally {
      setIsVerifyingPayment(false);
    }
  };

  const drawerRef = useRef<HTMLDivElement>(null);

  const handleClose = React.useCallback(() => {
    if (step === "confirmed") {
      setStep("cart");
      setConfirmedOrder(null);
    }
    setCheckoutNotice(null);
    setCheckoutError(null);
    setPriceChangeAlert(null);
    onClose();
  }, [step, onClose]);

  // Close on Escape key (ignore when a modal <dialog> like AddressFormModal is open)
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        if (e.defaultPrevented || document.querySelector("dialog[open]")) {
          return;
        }
        handleClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, handleClose]);

  // Lock body scroll when open
  useEffect(() => {
    if (isOpen) {
      document.body.style.overflow = "hidden";
    } else {
      document.body.style.overflow = "";
    }
    return () => {
      document.body.style.overflow = "";
    };
  }, [isOpen]);

  if (!isOpen) return null;

  // Helpers
  const partItems = items.filter((i) => i.listing_type !== "vehicle");
  const hasVehicles = items.some((i) => i.listing_type === "vehicle");

  const handleBrowseParts = () => {
    onClose();
    if (onNavigate) {
      onNavigate("marketplace_browse");
    }
  };

  // Step 1 -> Step 2: Proceed from Cart to Shipping
  const handleProceedToShipping = async () => {
    setCheckoutNotice(null);
    setCheckoutError(null);
    setPriceChangeAlert(null);

    if (hasVehicles) {
      setCheckoutError(
        "Notice: Your cart contains a vehicle listing. Motor vehicles require legal documentation, physical inspection, and direct seller consultation. Please use the Contact Seller enquiry flow; online automated checkout is reserved exclusively for spare parts."
      );
      return;
    }

    if (partItems.length === 0) {
      setCheckoutError("Your cart contains no spare parts to checkout.");
      return;
    }

    if (cartCurrencyBlockReason) {
      setCheckoutError(cartCurrencyBlockReason);
      return;
    }

    if (!user) {
      setCheckoutError(
        "Please sign in to your DriverXtra account to place an order with verified statutory taxes and delivery details."
      );
      return;
    }

    // If the buyer has saved addresses and hasn't picked a country yet on Step 1,
    // advance straight to Step 2 so they can choose an eligible saved address or enter one.
    if (!hasDeliveryCountry && savedAddresses.length > 0) {
      setStep("shipping");
      return;
    }

    // ENG-01/ENG-03: prices, taxes and payment options depend on the destination; never assume one.
    if (!hasDeliveryCountry) {
      flagDeliveryCountryRequired();
      return;
    }

    if (!isCountryCheckoutSupported(shippingForm.shipping_country)) {
      setCheckoutError(getCheckoutEligibilityMessage(shippingForm.shipping_country));
      return;
    }

    // Verify stock and fetch authoritative totals for selected destination
    const destCurrency = getCurrencyForCountry(shippingForm.shipping_country);
    const valResult = await validateInventory({
      country: shippingForm.shipping_country,
      currency: destCurrency,
      place_of_supply: shippingForm.shipping_state,
    });
    if (!valResult.isValid) {
      return;
    }

    setStep("shipping");
  };

  // Step 2 -> Step 3: Validate Shipping Form (or Selected Saved Address) & Calculate Authoritative Tax
  const handleProceedToReview = async () => {
    setCheckoutError(null);
    setPriceChangeAlert(null);

    if (cartCurrencyBlockReason) {
      setCheckoutError(cartCurrencyBlockReason);
      setStep("cart");
      return;
    }

    const usingSavedAddress = entryMode === "saved" && savedAddresses.length > 0;

    if (usingSavedAddress) {
      if (!selectedSavedAddress) {
        setCheckoutError("Please select a saved delivery address or switch to one-time address entry.");
        return;
      }
      if (!selectedSavedAddress.is_checkout_eligible || !isCountryCheckoutSupported(selectedSavedAddress.country)) {
        setCheckoutError(getCheckoutEligibilityMessage(selectedSavedAddress.country));
        return;
      }
    } else {
      // Validate manual fields
      const errors: Record<string, string> = {};
      if (!shippingForm.shipping_name.trim()) {
        errors.shipping_name = "Full name is required for delivery.";
      }
      const cleanPhone = shippingForm.shipping_phone.replace(/[^0-9+]/g, "");
      if (!shippingForm.shipping_phone.trim()) {
        errors.shipping_phone = "Contact phone number is required.";
      } else if (cleanPhone.length < 7) {
        errors.shipping_phone = "A valid phone number (at least 7 digits) is required.";
      }
      if (!shippingForm.shipping_address_line1.trim()) {
        errors.shipping_address_line1 = "Delivery street address is required.";
      }
      if (!shippingForm.shipping_city.trim()) {
        errors.shipping_city = "City is required.";
      }
      if (!shippingForm.shipping_state.trim()) {
        errors.shipping_state = "State / Place of supply is required.";
      }
      if (!shippingForm.shipping_postal_code.trim()) {
        errors.shipping_postal_code = "Postal / PIN code is required.";
      }
      if (!hasDeliveryCountry) {
        errors.shipping_country = DELIVERY_COUNTRY_REQUIRED_MESSAGE;
      } else if (!isCountryCheckoutSupported(shippingForm.shipping_country)) {
        errors.shipping_country =
          getCheckoutEligibilityMessage(shippingForm.shipping_country) ||
          "Checkout is not currently enabled for this destination country.";
      }
      if (saveManualAddress && manualAddressLabel === "OTHER" && !manualCustomLabel.trim()) {
        errors.custom_address_label = "Please provide a custom label (e.g. Garage, Warehouse).";
      }

      setFieldErrors(errors);
      if (Object.keys(errors).length > 0) {
        setCheckoutError(
          errors.shipping_country && Object.keys(errors).length === 1
            ? errors.shipping_country
            : "Please fill in all required shipping and contact details."
        );
        return;
      }
    }

    const activeCountry = usingSavedAddress ? selectedSavedAddress!.country : shippingForm.shipping_country.trim();
    const activeState = usingSavedAddress ? selectedSavedAddress!.state : shippingForm.shipping_state.trim();
    const destCurrency = getCurrencyForCountry(activeCountry);

    if (!destCurrency || !isSupportedCheckoutCurrency(destCurrency)) {
      setCheckoutError(
        getCheckoutEligibilityMessage(activeCountry) ||
          "Selected delivery country does not have a supported checkout currency."
      );
      return;
    }

    setIsCalculating(true);
    try {
      const payload = usingSavedAddress
        ? {
          items: partItems.map((i) => ({
            listing_id: i.listing_id,
            quantity: i.quantity,
          })),
          shipping_address_id: selectedSavedAddress!.id,
          place_of_supply: activeState,
          currency: destCurrency,
        }
        : {
          items: partItems.map((i) => ({
            listing_id: i.listing_id,
            quantity: i.quantity,
          })),
          place_of_supply: activeState,
          shipping_name: shippingForm.shipping_name.trim(),
          shipping_phone: shippingForm.shipping_phone.trim(),
          shipping_address_line1: shippingForm.shipping_address_line1.trim(),
          shipping_address_line2: shippingForm.shipping_address_line2.trim(),
          shipping_city: shippingForm.shipping_city.trim(),
          shipping_state: activeState,
          shipping_postal_code: shippingForm.shipping_postal_code.trim(),
          shipping_country: activeCountry,
          currency: destCurrency,
        };

      const res = await api.marketplace.calculateCheckout(payload);

      const itemsList: CalculatedItem[] = Array.isArray(res.items)
        ? (res.items as CalculatedItem[])
        : [];

      const calcData: AuthoritativeCalculation = {
        subtotal_taxable_amount: String(res.subtotal_taxable_amount || "0.00"),
        cgst_amount: String(res.cgst_amount || "0.00"),
        sgst_amount: String(res.sgst_amount || "0.00"),
        igst_amount: String(res.igst_amount || "0.00"),
        total_tax_amount: String(res.total_tax_amount || "0.00"),
        total_amount: String(res.total_amount || "0.00"),
        currency: String(res.currency || destCurrency),
        place_of_supply: String(res.place_of_supply || activeState),
        seller_state: String(res.seller_state || ""),
        total_discount_amount: res.total_discount_amount ? String(res.total_discount_amount) : undefined,
        is_dealer_order: Boolean(res.is_dealer_order),
        pricing_tier: res.pricing_tier ? String(res.pricing_tier) : undefined,
        items: itemsList,
      };

      setCalculation(calcData);
      if (Array.isArray(res.available_payment_methods)) {
        const methods = res.available_payment_methods as PaymentMethodOption[];
        setAvailableMethods(methods);
        const cod = methods.find((m) => m.code === "COD");
        const online = methods.find((m) => m.code === "ONLINE");
        if (cod && !cod.is_available && paymentMethod === "COD") {
          setPaymentMethod("ONLINE");
        } else if (online && !online.is_available && paymentMethod === "ONLINE" && cod && cod.is_available) {
          setPaymentMethod("COD");
        }
      }

      // Ensure idempotency key is initialized for this checkout attempt
      if (!idempotencyKey) {
        setIdempotencyKey(generateNewIdempotencyKey());
      }
      setStep("review");
    } catch (err: unknown) {
      if (handleCheckoutCodeError(err)) {
        return;
      }
      let msg = "Failed to calculate order taxes. Please check your delivery address and try again.";
      if (err instanceof ApiError) {
        msg = err.message;
      } else if (err instanceof Error) {
        msg = err.message;
      }
      setCheckoutError(msg);
    } finally {
      setIsCalculating(false);
    }
  };

  // Step 3 -> Step 4: Final Submit Order
  const handleSubmitOrder = async () => {
    if (cartCurrencyBlockReason) {
      setCheckoutError(cartCurrencyBlockReason);
      setStep("cart");
      return;
    }
    if (!calculation || isSubmitting) return;
    const usingSavedAddress = entryMode === "saved" && savedAddresses.length > 0 && Boolean(selectedSavedAddress);

    if (entryMode === "saved" && !selectedSavedAddress) {
      setCheckoutError("Please select a delivery address before submitting your order.");
      setStep("shipping");
      return;
    }

    const activeCountry = usingSavedAddress ? selectedSavedAddress!.country : shippingForm.shipping_country.trim();
    const activeState = usingSavedAddress ? selectedSavedAddress!.state : shippingForm.shipping_state.trim();

    if (!activeCountry) {
      flagDeliveryCountryRequired();
      setStep("shipping");
      return;
    }

    if (!isCountryCheckoutSupported(activeCountry)) {
      setCheckoutError(getCheckoutEligibilityMessage(activeCountry));
      setStep("shipping");
      return;
    }

    const destCurrency = getCurrencyForCountry(activeCountry);
    if (calculation.currency !== destCurrency) {
      setCheckoutError(
        `Calculation currency (${calculation.currency}) does not match destination country currency (${destCurrency}). Please review taxes again.`
      );
      return;
    }

    setIsSubmitting(true);
    setCheckoutError(null);

    const activeIdempotencyKey = idempotencyKey || generateNewIdempotencyKey();
    if (!idempotencyKey) {
      setIdempotencyKey(activeIdempotencyKey);
    }

    try {
      const basePayload = {
        items: partItems.map((i) => ({
          listing_id: i.listing_id,
          quantity: i.quantity,
        })),
        place_of_supply: activeState,
        currency: destCurrency,
        payment_method: paymentMethod,
        expected_total_amount: calculation.total_amount,
        idempotency_key: activeIdempotencyKey,
        return_url: typeof window !== "undefined" ? `${window.location.origin}/platform?tab=my_orders&stripe_checkout=true` : undefined,
        cancel_url: typeof window !== "undefined" ? `${window.location.origin}/platform?tab=my_orders&stripe_checkout=cancelled` : undefined,
      };

      const payload = usingSavedAddress
        ? {
          ...basePayload,
          shipping_address_id: selectedSavedAddress!.id,
        }
        : {
          ...basePayload,
          shipping_name: shippingForm.shipping_name.trim(),
          shipping_phone: shippingForm.shipping_phone.trim(),
          shipping_address_line1: shippingForm.shipping_address_line1.trim(),
          shipping_address_line2: shippingForm.shipping_address_line2.trim(),
          shipping_city: shippingForm.shipping_city.trim(),
          shipping_state: activeState,
          shipping_postal_code: shippingForm.shipping_postal_code.trim(),
          shipping_country: activeCountry,
          save_address: saveManualAddress,
          ...(saveManualAddress
            ? {
              address_label: manualAddressLabel,
              custom_address_label: manualAddressLabel === "OTHER" ? manualCustomLabel.trim() : "",
            }
            : {}),
        };

      const res = await api.marketplace.checkout(payload);

      if (res.status === "success" && res.order) {
        if (res.saved_address_id) {
          setAddressRefreshKey((k) => k + 1);
          setSaveManualAddress(false);
          setManualCustomLabel("");
        }
        setPendingSession(res.payment_session ?? null);
        if (paymentMethod === "COD") {
          // COD order is immediately confirmed without online payment
          clearCart();
          setConfirmedOrder(res.order);
          setStep("confirmed");
        } else {
          // ONLINE payment: keep cart until verified! Launch provider checkout
          setConfirmedOrder(res.order);
          const resolvedProvider = resolvePaymentProvider(
            res.payment_session?.provider,
            res.order.currency || destCurrency
          );
          if (!resolvedProvider.provider) {
            setStep("confirmed");
            setCheckoutError(
              resolvedProvider.error ||
                "Unable to determine a valid payment gateway for this order."
            );
            return;
          }
          if (resolvedProvider.provider === "STRIPE") {
            await openStripeCheckout(res.order, res.payment_session ?? null);
          } else {
            await openRazorpayCheckout(res.order, res.payment_session ?? null);
          }
        }
      } else {
        throw new Error(res.message || "Failed to create order.");
      }
    } catch (err: unknown) {
      // PRICE CHANGED (HTTP 409)
      if (err instanceof ApiError && err.code === 409) {
        const details = err.details as Record<string, unknown> | undefined;
        const reviewedTotal = String(details?.reviewed_total_amount || calculation.total_amount);
        const updatedTotal = String(details?.updated_total_amount || "");

        if (updatedTotal) {
          setPriceChangeAlert({
            reviewed: reviewedTotal,
            updated: updatedTotal,
          });
          // Update calculation with newly authoritative values
          setCalculation((prev) =>
            prev
              ? {
                ...prev,
                total_amount: updatedTotal,
                subtotal_taxable_amount: String(details?.subtotal_taxable_amount || prev.subtotal_taxable_amount),
                total_tax_amount: String(details?.total_tax_amount || prev.total_tax_amount),
              }
              : null
          );
        } else {
          setPriceChangeAlert({
            reviewed: reviewedTotal,
            updated: "Updated Total",
          });
        }
        setCheckoutError(err.message);
        // Cart is NOT cleared!
        return;
      }

      // ENG-01/ENG-03 backend codes: clear messages, refreshed payment options, cart kept
      if (handleCheckoutCodeError(err)) {
        return;
      }

      // Other ApiError or Network failure
      let msg = "An error occurred during checkout submission.";
      if (err instanceof ApiError) {
        msg = err.message;
      } else if (err instanceof Error) {
        msg = err.message;
      }
      setCheckoutError(msg);
      // Cart is NOT cleared on failure or timeout!
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCopyOrderId = (idToCopy: string) => {
    if (navigator?.clipboard?.writeText) {
      navigator.clipboard.writeText(idToCopy);
      setCopiedOrderId(true);
      setTimeout(() => setCopiedOrderId(false), 2000);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex justify-end animate-in fade-in duration-200"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="Shopping Cart & Checkout"
    >
      <div
        ref={drawerRef}
        className="bg-white w-full max-w-xl h-full shadow-2xl flex flex-col border-l border-slate-200 animate-in slide-in-from-right duration-250 select-none"
        onClick={(e) => e.stopPropagation()}
      >
        {/* ========================================================= */}
        {/* TOP BAR / STEP HEADER                                      */}
        {/* ========================================================= */}
        <div className="p-4 sm:p-5 border-b border-slate-200 flex items-center justify-between bg-slate-900 text-white shrink-0">
          <div className="flex items-center gap-3">
            {step === "cart" ? (
              <div className="w-9 h-9 rounded-xl bg-amber-400 text-slate-950 flex items-center justify-center font-black shadow-md">
                <ShoppingCart className="w-5 h-5" />
              </div>
            ) : step === "shipping" ? (
              <button
                type="button"
                onClick={() => setStep("cart")}
                className="w-9 h-9 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 flex items-center justify-center transition-colors"
                title="Back to Cart"
              >
                <ArrowLeft className="w-5 h-5" />
              </button>
            ) : step === "review" ? (
              <button
                type="button"
                onClick={() => setStep("shipping")}
                className="w-9 h-9 rounded-xl bg-slate-800 hover:bg-slate-700 text-slate-200 flex items-center justify-center transition-colors"
                title="Back to Shipping Details"
              >
                <ArrowLeft className="w-5 h-5" />
              </button>
            ) : (
              <div className="w-9 h-9 rounded-xl bg-emerald-500 text-white flex items-center justify-center font-black shadow-md">
                <CheckCircle2 className="w-5 h-5" />
              </div>
            )}

            <div>
              <div className="flex items-center gap-2">
                <h3 className="text-base font-black tracking-tight">
                  {step === "cart" && "Shopping Cart"}
                  {step === "shipping" && "Checkout: Delivery Address"}
                  {step === "review" && "Checkout: Review & Confirm"}
                  {step === "confirmed" && "Order Placed Successfully"}
                </h3>
                {step === "cart" && totalUnits > 0 && (
                  <span className="px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-400 border border-amber-400/30 text-[10px] font-black font-mono">
                    {totalUnits} {totalUnits === 1 ? "unit" : "units"}
                  </span>
                )}
              </div>
              <p className="text-[11px] text-slate-400">
                {step === "cart" && "Marketplace Checkout · Spare Parts"}
                {step === "shipping" && "Step 1 of 2: Shipping & Contact Information"}
                {step === "review" && "Step 2 of 2: Authoritative Tax Breakdown & Confirmation"}
                {step === "confirmed" && "Order placed successfully"}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {step === "cart" && items.length > 0 && (
              <button
                type="button"
                onClick={() => setConfirmClearOpen(true)}
                className="text-[11px] font-bold text-slate-400 hover:text-rose-400 px-2 py-1 rounded-lg hover:bg-slate-800 transition-colors"
                title="Clear all cart items"
              >
                Clear Cart
              </button>
            )}
            <button
              onClick={onClose}
              className="p-1.5 rounded-xl text-slate-400 hover:text-white hover:bg-slate-800 transition-colors"
              aria-label="Close drawer"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* Step Progress Bar (when checking out) */}
        {step !== "cart" && (
          <div className="bg-slate-800 px-5 py-2.5 flex items-center justify-between text-[11px] font-bold text-slate-400 border-b border-slate-700">
            <div className={`flex items-center gap-1.5 ${step === "shipping" ? "text-amber-400" : "text-emerald-400"}`}>
              <span className="w-5 h-5 rounded-full bg-slate-700 flex items-center justify-center text-[10px]">1</span>
              <span>Delivery Details</span>
            </div>
            <div className="w-8 h-px bg-slate-700" />
            <div className={`flex items-center gap-1.5 ${step === "review" ? "text-amber-400" : step === "confirmed" ? "text-emerald-400" : "text-slate-500"}`}>
              <span className="w-5 h-5 rounded-full bg-slate-700 flex items-center justify-center text-[10px]">2</span>
              <span>Review & Taxes</span>
            </div>
            <div className="w-8 h-px bg-slate-700" />
            <div className={`flex items-center gap-1.5 ${step === "confirmed" ? "text-emerald-400" : "text-slate-500"}`}>
              <span className="w-5 h-5 rounded-full bg-slate-700 flex items-center justify-center text-[10px]">3</span>
              <span>Confirmed</span>
            </div>
          </div>
        )}

        {/* Clear Confirmation Prompt */}
        {confirmClearOpen && (
          <div className="p-3 bg-rose-50 border-b border-rose-200 text-rose-900 text-xs flex items-center justify-between gap-3 animate-in fade-in duration-150">
            <div className="flex items-center gap-2">
              <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0" />
              <span>Are you sure you want to remove all items from your cart?</span>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => {
                  clearCart();
                  setConfirmClearOpen(false);
                }}
                className="px-2.5 py-1 bg-rose-600 hover:bg-rose-700 text-white rounded-lg font-bold text-[11px]"
              >
                Yes, Clear
              </button>
              <button
                type="button"
                onClick={() => setConfirmClearOpen(false)}
                className="px-2.5 py-1 bg-white hover:bg-slate-100 text-slate-700 rounded-lg font-bold text-[11px] border border-slate-200"
              >
                Cancel
              </button>
            </div>
          </div>
        )}

        {/* Error Alert Banner */}
        {checkoutError && (
          <div className="p-3 bg-rose-50 border-b border-rose-200 text-rose-950 text-xs flex items-start gap-2 animate-in fade-in duration-150">
            <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="font-semibold text-rose-900">{checkoutError}</p>
            </div>
            <button
              type="button"
              onClick={() => setCheckoutError(null)}
              className="text-rose-700 hover:text-rose-900 p-0.5"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Price Change Explicit Notice Banner */}
        {priceChangeAlert && (
          <div className="p-3 bg-amber-500/10 border-b border-amber-400 text-amber-950 text-xs flex items-start gap-2 animate-in fade-in duration-150">
            <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
            <div className="flex-1 space-y-1">
              <p className="font-black text-amber-900">
                Action Required: Order Total Updated by Seller/Tax Rules
              </p>
              <p className="text-[11px] text-amber-900">
                The authoritative server total has changed from{" "}
                <span className="font-mono font-bold line-through">{priceChangeAlert.reviewed}</span> to{" "}
                <span className="font-mono font-black text-slate-950 bg-amber-200 px-1 py-0.5 rounded">
                  {priceChangeAlert.updated}
                </span>{" "}
                due to live listing price updates or place-of-supply statutory taxes. Please review the updated total and explicitly confirm before submission.
              </p>
            </div>
            <button
              type="button"
              onClick={() => setPriceChangeAlert(null)}
              className="text-amber-800 hover:text-amber-950 p-0.5"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Notice Banner */}
        {checkoutNotice && (
          <div className="p-3 bg-emerald-50 border-b border-emerald-200 text-emerald-950 text-xs flex items-start gap-2 animate-in fade-in duration-150">
            <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
            <div className="flex-1">
              <p className="font-semibold">{checkoutNotice}</p>
            </div>
            <button
              type="button"
              onClick={() => setCheckoutNotice(null)}
              className="text-emerald-700 hover:text-emerald-900 p-0.5"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Destination Country Quick-Switch Banner */}
        {step !== "confirmed" && (
          <div className="bg-slate-100/90 border-b border-slate-200 px-4 py-2.5 space-y-1.5 text-xs">
            <div className="flex items-center justify-between gap-3">
              <div className="flex items-center gap-1.5 min-w-0">
                <MapPin className="w-3.5 h-3.5 text-amber-600 shrink-0" />
                <span className="text-slate-600 font-medium">Deliver to:</span>
                <span
                  id="cart-delivery-country-label"
                  className={`font-black truncate ${!hasDeliveryCountry
                    ? "text-rose-600"
                    : !isDeliveryCountryEligible
                      ? "text-amber-700"
                      : "text-slate-900"
                    }`}
                >
                  {!hasDeliveryCountry
                    ? "Select a country"
                    : (() => {
                      const cfg = getCountryConfig(shippingForm.shipping_country);
                      return cfg ? `${cfg.name} (${cfg.currency} ${cfg.symbol})` : shippingForm.shipping_country;
                    })()}
                </span>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                <button
                  type="button"
                  id="cart-country-india-btn"
                  onClick={() => handleCountryChange("India")}
                  className={`px-2 py-1 text-[11px] font-bold rounded-lg border transition-all ${shippingForm.shipping_country === "India"
                    ? "bg-amber-500 text-slate-950 border-amber-600 shadow-xs"
                    : "bg-white text-slate-700 border-slate-300 hover:bg-slate-50"
                    }`}
                >
                  🇮🇳 India
                </button>
                <button
                  type="button"
                  id="cart-country-uk-btn"
                  onClick={() => handleCountryChange("United Kingdom")}
                  className={`px-2 py-1 text-[11px] font-bold rounded-lg border transition-all ${shippingForm.shipping_country === "United Kingdom"
                    ? "bg-amber-500 text-slate-950 border-amber-600 shadow-xs"
                    : "bg-white text-slate-700 border-slate-300 hover:bg-slate-50"
                    }`}
                >
                  🇬🇧 UK
                </button>
                <button
                  type="button"
                  id="cart-country-us-btn"
                  onClick={() => handleCountryChange("United States")}
                  className={`px-2 py-1 text-[11px] font-bold rounded-lg border transition-all ${shippingForm.shipping_country === "United States"
                    ? "bg-amber-500 text-slate-950 border-amber-600 shadow-xs"
                    : "bg-white text-slate-700 border-slate-300 hover:bg-slate-50"
                    }`}
                >
                  🇺🇸 US
                </button>
              </div>
            </div>

            {hasDeliveryCountry && !isDeliveryCountryEligible && (
              <p className="text-[11px] text-amber-800 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5 font-medium">
                {getCheckoutEligibilityMessage(shippingForm.shipping_country)}
              </p>
            )}
          </div>
        )}

        {/* ========================================================= */}
        {/* BODY CONTENT: STEP BY STEP                                */}
        {/* ========================================================= */}
        <div className="flex-1 overflow-y-auto p-4 sm:p-5 space-y-5 bg-slate-50">
          {/* STEP 1: CART VIEW */}
          {step === "cart" && (
            <>
              {items.length === 0 ? (
                <div className="h-full flex flex-col items-center justify-center text-center p-6 space-y-4">
                  <div className="w-20 h-20 rounded-3xl bg-slate-200/80 flex items-center justify-center text-slate-400">
                    <ShoppingCart className="w-10 h-10" />
                  </div>
                  <div className="space-y-1 max-w-xs">
                    <h4 className="text-base font-black text-slate-900">Your basket is empty</h4>
                    <p className="text-xs text-slate-500">
                      You haven&apos;t added any verified spare parts to your shopping cart yet.
                    </p>
                  </div>
                  <button
                    type="button"
                    onClick={handleBrowseParts}
                    className="mt-2 px-5 py-2.5 bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold rounded-xl transition-all shadow-md flex items-center gap-2"
                  >
                    <Wrench className="w-4 h-4 text-amber-400" />
                    <span>Browse Spare Parts Marketplace</span>
                  </button>
                </div>
              ) : (
                <>
                  {/* Vehicle Advisory if vehicle is in cart */}
                  {hasVehicles && (
                    <div className="p-3 bg-amber-50 rounded-xl border border-amber-200 text-amber-950 text-xs flex items-start gap-2">
                      <Car className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
                      <div className="space-y-0.5">
                        <span className="font-bold text-amber-900 block">Vehicles are enquiry-based</span>
                        <p className="text-[11px] text-amber-800">
                          Automated checkout is supported strictly for spare parts. Motor vehicles require legal documentation, physical inspection, and title transfer. Please contact the seller via the Contact Seller button on the listing.
                        </p>
                      </div>
                    </div>
                  )}

                  {/* Mixed / Missing / Unsupported Currency Cart Validation Banner */}
                  {cartCurrencyBlockReason && (
                    <div className="p-3 bg-rose-50 rounded-xl border border-rose-200 text-rose-900 text-xs flex items-start gap-2">
                      <AlertTriangle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                      <div className="space-y-0.5">
                        <span className="font-bold text-rose-900 block">
                          {hasMissingCurrency
                            ? "Missing Listing Currency in Cart"
                            : hasUnsupportedCurrency
                              ? "Unsupported Listing Currency in Cart"
                              : "Mixed Listing Currencies in Cart"}
                        </span>
                        <p className="text-[11px] text-rose-800">{cartCurrencyBlockReason}</p>
                      </div>
                    </div>
                  )}

                  {!cartCurrencyBlockReason && hasMixedCurrencies && canConvertMixedCurrencies && mixedCurrencyWarning && (
                    <div className="p-3 bg-amber-50 rounded-xl border border-amber-200 text-amber-900 text-xs flex items-start gap-2">
                      <AlertCircle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
                      <div className="space-y-0.5">
                        <span className="font-bold text-amber-900 block">
                          Multi-Market Cart ({currencies.join(" + ")}) → {estimatedLocalCurrency}
                        </span>
                        <p className="text-[11px] text-amber-800">{mixedCurrencyWarning}</p>
                      </div>
                    </div>
                  )}

                  {/* Grouped by Seller / Dealership */}
                  {groupedBySeller.map((group) => {
                    const groupSummary = summarizeCartCurrencies(group.items, {
                      targetCurrency: buyerDisplayCurrency,
                      exchangeRates,
                    });
                    let groupLocalTotal: number | null = buyerDisplayCurrency ? 0 : null;
                    if (groupLocalTotal !== null && buyerDisplayCurrency) {
                      for (const gi of group.items) {
                        const pres = gi.presentment;
                        const presCurr = normalizeCurrencyCode(pres?.presentment_currency || "");
                        const presVal = pres?.presentment_price ?? pres?.presentment_total_price;
                        if (pres && presCurr === buyerDisplayCurrency && presVal !== null && presVal !== undefined && Number.isFinite(Number(presVal))) {
                          groupLocalTotal += Number(presVal) * gi.quantity;
                          continue;
                        }
                        const conv = convertBuyerCurrencyAmount(gi.price, gi.currency, buyerDisplayCurrency, exchangeRates);
                        if (!conv) {
                          groupLocalTotal = null;
                          break;
                        }
                        groupLocalTotal += conv.amount * gi.quantity;
                      }
                    }
                    const nativeGroupStr =
                      groupSummary.hasMixedCurrencies || groupSummary.hasMissingCurrency
                        ? Object.keys(groupSummary.subtotalsByCurrency).length > 0
                          ? formatSubtotalsByCurrency(groupSummary.subtotalsByCurrency)
                          : formatBuyerMonetaryAmount(group.subtotal, "")
                        : formatBuyerMonetaryAmount(group.subtotal, groupSummary.singleCurrency);
                    const hasConvertedGroup =
                      groupLocalTotal !== null &&
                      Boolean(buyerDisplayCurrency) &&
                      (groupSummary.hasMixedCurrencies || groupSummary.singleCurrency !== buyerDisplayCurrency);
                    return (
                    <div
                      key={group.sellerKey}
                      className="bg-white rounded-2xl border border-slate-200 overflow-hidden shadow-xs space-y-3 p-4"
                    >
                      {/* Seller Header */}
                      <div className="flex items-center justify-between pb-2 border-b border-slate-100">
                        <div className="flex items-center gap-2 min-w-0">
                          <div className="w-6 h-6 rounded-lg bg-amber-50 border border-amber-200 flex items-center justify-center text-amber-600 shrink-0">
                            <Store className="w-3.5 h-3.5" />
                          </div>
                          <div className="min-w-0">
                            <span className="text-xs font-black text-slate-900 truncate block">
                              {group.sellerName}
                            </span>
                            {group.organisationName && (
                              <span className="text-[10px] text-slate-500 block truncate">
                                Dealership: {group.organisationName}
                              </span>
                            )}
                          </div>
                        </div>
                        <div className="text-right shrink-0">
                          <span className="text-[10px] uppercase font-bold text-slate-400 block">
                            Subtotal
                          </span>
                          <span className="text-xs font-black text-slate-900 font-mono">
                            {hasConvertedGroup && groupLocalTotal !== null
                              ? formatBuyerMonetaryAmount(groupLocalTotal, buyerDisplayCurrency)
                              : nativeGroupStr}
                          </span>
                          {hasConvertedGroup && (
                            <span className="block text-[9px] text-slate-400 font-mono">
                              Lists in {nativeGroupStr}
                            </span>
                          )}
                        </div>
                      </div>

                      {/* Items for this seller */}
                      <div className="space-y-3">
                        {group.items.map((item) => (
                          <CartItemRow
                            key={item.listing_id}
                            item={item}
                            buyerCurrency={buyerDisplayCurrency}
                            exchangeRates={exchangeRates}
                            onUpdateQuantity={(qty) => updateQuantity(item.listing_id, qty)}
                            onRemove={() => removeItem(item.listing_id)}
                          />
                        ))}
                      </div>
                    </div>
                  );
                  })}
                </>
              )}
            </>
          )}

          {/* STEP 2: DELIVERY ADDRESS SELECTION OR ONE-TIME MANUAL ENTRY */}
          {step === "shipping" && (
            <div className="space-y-4">
              {/* Saved Address Selector Mode */}
              {entryMode === "saved" ? (
                <div className="bg-white rounded-2xl border border-slate-200 p-4 sm:p-5 shadow-xs">
                  <AddressBookSection
                    mode="select"
                    selectedAddressId={selectedAddressId}
                    onSelectAddress={(addr) => {
                      userExplicitEntryModeRef.current = true;
                      applySavedAddress(addr);
                    }}
                    onAddressesLoaded={handleAddressesLoaded}
                    onAddressSaved={(saved) => {
                      setAddressRefreshKey((k) => k + 1);
                      if (saved.is_checkout_eligible && isCountryCheckoutSupported(saved.country)) {
                        userExplicitEntryModeRef.current = true;
                        applySavedAddress(saved);
                      } else if (selectedAddressId === saved.id) {
                        setSelectedAddressId(null);
                        setCalculation(null);
                        setAvailableMethods([]);
                        setCheckoutError(getCheckoutEligibilityMessage(saved.country));
                      }
                    }}
                    onAddressDeleted={(deletedId, remaining) => {
                      setSavedAddresses(remaining);
                      if (selectedAddressId === deletedId) {
                        setSelectedAddressId(null);
                        setCalculation(null);
                        setAvailableMethods([]);
                        setPriceChangeAlert(null);
                        setIdempotencyKey("");
                      }
                      if (remaining.length === 0) {
                        setEntryMode("manual");
                      }
                    }}
                    onUseOneTimeAddress={() => {
                      userExplicitEntryModeRef.current = true;
                      setEntryMode("manual");
                      setSelectedAddressId(null);
                      setCalculation(null);
                      setAvailableMethods([]);
                      setPriceChangeAlert(null);
                      setIdempotencyKey("");
                      setCheckoutError(null);
                    }}
                    initialCountryForNew={
                      hasDeliveryCountry ? shippingForm.shipping_country : ""
                    }
                    defaultRecipientName={user?.fullName || shippingForm.shipping_name}
                    defaultPhoneNumber={shippingForm.shipping_phone}
                    refreshKey={addressRefreshKey}
                  />
                </div>
              ) : (
                /* Manual / One-Time Address Form Mode */
                <div className="bg-white rounded-2xl border border-slate-200 p-4 sm:p-5 shadow-xs space-y-4">
                  <div className="flex items-start justify-between gap-2 pb-2 border-b border-slate-100">
                    <div className="flex items-center gap-2">
                      <div className="w-7 h-7 rounded-lg bg-amber-100 text-amber-800 flex items-center justify-center font-bold shrink-0">
                        <Truck className="w-4 h-4" />
                      </div>
                      <div>
                        <h4 className="text-xs font-black text-slate-900 uppercase tracking-wide">
                          {savedAddresses.length > 0 ? "One-Time Delivery Address" : "Buyer & Delivery Details"}
                        </h4>
                        <p className="text-[10px] text-slate-500">
                          Statutory taxes and payment methods depend on your destination
                        </p>
                      </div>
                    </div>
                    {savedAddresses.length > 0 && (
                      <button
                        type="button"
                        onClick={() => {
                          userExplicitEntryModeRef.current = true;
                          setEntryMode("saved");
                          setFieldErrors({});
                          setCheckoutError(null);
                          setSaveManualAddress(false);
                        }}
                        className="text-[11px] font-bold text-amber-700 hover:text-amber-800 underline shrink-0"
                      >
                        Choose Saved Address
                      </button>
                    )}
                  </div>

                  {hasDeliveryCountry && !isDeliveryCountryEligible && (
                    <div className="p-3 bg-amber-50 border border-amber-200 rounded-xl text-xs text-amber-900">
                      {getCheckoutEligibilityMessage(shippingForm.shipping_country)}
                    </div>
                  )}

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-3.5 text-xs">
                    {/* Recipient Full Name */}
                    <div className="sm:col-span-2 space-y-1">
                      <label htmlFor="shipping-name-input" className="font-bold text-slate-700 flex items-center gap-1">
                        <UserIcon className="w-3 h-3 text-slate-400" />
                        <span>Full Name / Company Name *</span>
                      </label>
                      <input
                        type="text"
                        id="shipping-name-input"
                        autoComplete="name"
                        value={shippingForm.shipping_name}
                        onChange={(e) =>
                          setShippingForm((p) => ({ ...p, shipping_name: e.target.value }))
                        }
                        placeholder="e.g. Rahul Sharma"
                        className={`w-full px-3 py-2 bg-slate-50 rounded-xl border ${fieldErrors.shipping_name ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                          } focus:outline-hidden focus:border-amber-500 text-slate-900`}
                      />
                      {fieldErrors.shipping_name && (
                        <p className="text-[10px] text-rose-600 font-medium">{fieldErrors.shipping_name}</p>
                      )}
                    </div>

                    {/* Phone Number */}
                    <div className="sm:col-span-2 space-y-1">
                      <label htmlFor="shipping-phone-input" className="font-bold text-slate-700 flex items-center gap-1">
                        <Phone className="w-3 h-3 text-slate-400" />
                        <span>Contact Phone Number *</span>
                      </label>
                      <input
                        type="tel"
                        id="shipping-phone-input"
                        autoComplete="tel"
                        value={shippingForm.shipping_phone}
                        onChange={(e) =>
                          setShippingForm((p) => ({ ...p, shipping_phone: e.target.value }))
                        }
                        placeholder={getRegionalPhonePlaceholder(null, shippingForm.shipping_country)}
                        className={`w-full px-3 py-2 bg-slate-50 rounded-xl border ${fieldErrors.shipping_phone ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                          } focus:outline-hidden focus:border-amber-500 text-slate-900`}
                      />
                      {fieldErrors.shipping_phone && (
                        <p className="text-[10px] text-rose-600 font-medium">{fieldErrors.shipping_phone}</p>
                      )}
                    </div>

                    {/* Street Address Line 1 */}
                    <div className="sm:col-span-2 space-y-1">
                      <label htmlFor="shipping-address1-input" className="font-bold text-slate-700 flex items-center gap-1">
                        <MapPin className="w-3 h-3 text-slate-400" />
                        <span>Address Line 1 (Street, Building, Flat) *</span>
                      </label>
                      <input
                        type="text"
                        id="shipping-address1-input"
                        autoComplete="address-line1"
                        value={shippingForm.shipping_address_line1}
                        onChange={(e) =>
                          setShippingForm((p) => ({ ...p, shipping_address_line1: e.target.value }))
                        }
                        placeholder="e.g. 104, Auto Hub Industrial Area, Andheri East"
                        className={`w-full px-3 py-2 bg-slate-50 rounded-xl border ${fieldErrors.shipping_address_line1 ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                          } focus:outline-hidden focus:border-amber-500 text-slate-900`}
                      />
                      {fieldErrors.shipping_address_line1 && (
                        <p className="text-[10px] text-rose-600 font-medium">{fieldErrors.shipping_address_line1}</p>
                      )}
                    </div>

                    {/* Street Address Line 2 */}
                    <div className="sm:col-span-2 space-y-1">
                      <label htmlFor="shipping-address2-input" className="font-medium text-slate-600">
                        Address Line 2 (Optional landmark, suite)
                      </label>
                      <input
                        type="text"
                        id="shipping-address2-input"
                        autoComplete="address-line2"
                        value={shippingForm.shipping_address_line2}
                        onChange={(e) =>
                          setShippingForm((p) => ({ ...p, shipping_address_line2: e.target.value }))
                        }
                        placeholder="Near Metro Station Pillar 12"
                        className="w-full px-3 py-2 bg-slate-50 rounded-xl border border-slate-200 focus:outline-hidden focus:border-amber-500 text-slate-900"
                      />
                    </div>

                    {/* City */}
                    <div className="space-y-1">
                      <label htmlFor="shipping-city-input" className="font-bold text-slate-700">
                        City / District *
                      </label>
                      <input
                        type="text"
                        id="shipping-city-input"
                        autoComplete="address-level2"
                        value={shippingForm.shipping_city}
                        onChange={(e) =>
                          setShippingForm((p) => ({ ...p, shipping_city: e.target.value }))
                        }
                        placeholder="e.g. Mumbai"
                        className={`w-full px-3 py-2 bg-slate-50 rounded-xl border ${fieldErrors.shipping_city ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                          } focus:outline-hidden focus:border-amber-500 text-slate-900`}
                      />
                      {fieldErrors.shipping_city && (
                        <p className="text-[10px] text-rose-600 font-medium">{fieldErrors.shipping_city}</p>
                      )}
                    </div>

                    {/* Postal Code */}
                    <div className="space-y-1">
                      <label htmlFor="shipping-postal-input" className="font-bold text-slate-700">
                        Postal / PIN Code *
                      </label>
                      <input
                        type="text"
                        id="shipping-postal-input"
                        autoComplete="postal-code"
                        value={shippingForm.shipping_postal_code}
                        onChange={(e) =>
                          setShippingForm((p) => ({ ...p, shipping_postal_code: e.target.value }))
                        }
                        placeholder="e.g. 400069"
                        className={`w-full px-3 py-2 bg-slate-50 rounded-xl border ${fieldErrors.shipping_postal_code ? "border-rose-400 bg-rose-50/30" : "border-slate-200"
                          } focus:outline-hidden focus:border-amber-500 text-slate-900`}
                      />
                      {fieldErrors.shipping_postal_code && (
                        <p className="text-[10px] text-rose-600 font-medium">{fieldErrors.shipping_postal_code}</p>
                      )}
                    </div>

                    {/* Country Selection */}
                    <div className="space-y-1">
                      <label htmlFor="shipping-country-select" className="font-bold text-slate-700 flex items-center justify-between">
                        <span>Destination Country *</span>
                        <span className="text-[10px] text-amber-600 font-semibold">
                          {!hasDeliveryCountry
                            ? ""
                            : (() => {
                              const cfg = getCountryConfig(shippingForm.shipping_country);
                              return cfg ? `${cfg.name} (${cfg.currency} ${cfg.symbol})` : "";
                            })()}
                        </span>
                      </label>
                      <select
                        id="shipping-country-select"
                        autoComplete="country-name"
                        value={shippingForm.shipping_country}
                        onChange={(e) => handleCountryChange(e.target.value)}
                        aria-invalid={Boolean(fieldErrors.shipping_country)}
                        className={`w-full px-3 py-2 bg-slate-50 rounded-xl border focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium ${fieldErrors.shipping_country ? "border-rose-400" : "border-slate-200"
                          }`}
                      >
                        <option value="" disabled>
                          Select delivery country…
                        </option>
                        {SUPPORTED_COUNTRIES.map((c) => (
                          <option key={c.code} value={c.name}>
                            {c.flag} {c.name} ({c.currency} - {c.symbol})
                          </option>
                        ))}
                      </select>
                      {fieldErrors.shipping_country && (
                        <p className="text-[10px] text-rose-600 font-medium">{fieldErrors.shipping_country}</p>
                      )}
                    </div>

                    {/* State / Place of Supply / Region */}
                    <div className="space-y-1">
                      <label
                        htmlFor={
                          !hasDeliveryCountry ||
                            shippingForm.shipping_country === "United Kingdom" ||
                            shippingForm.shipping_country === "India"
                            ? "shipping-state-select"
                            : "shipping-state-input"
                        }
                        className="font-bold text-slate-700 flex items-center justify-between"
                      >
                        <span>
                          {!hasDeliveryCountry
                            ? "State / Region *"
                            : shippingForm.shipping_country === "United Kingdom"
                              ? "County / Region *"
                              : shippingForm.shipping_country === "India"
                                ? "State (Place of Supply) *"
                                : "State / Province / Region *"}
                        </span>
                        <span className="text-[10px] text-amber-600 font-semibold">
                          {!hasDeliveryCountry
                            ? ""
                            : shippingForm.shipping_country === "United Kingdom"
                              ? "UK Delivery"
                              : shippingForm.shipping_country === "India"
                                ? "Statutory GST"
                                : "International"}
                        </span>
                      </label>
                      {!hasDeliveryCountry ? (
                        <select
                          id="shipping-state-select"
                          value=""
                          disabled
                          className="w-full px-3 py-2 bg-slate-100 rounded-xl border border-slate-200 text-slate-400 font-medium cursor-not-allowed"
                        >
                          <option value="">Select a delivery country first</option>
                        </select>
                      ) : shippingForm.shipping_country === "United Kingdom" ? (
                        <select
                          id="shipping-state-select"
                          autoComplete="address-level1"
                          value={shippingForm.shipping_state}
                          onChange={(e) =>
                            setShippingForm((p) => ({ ...p, shipping_state: e.target.value }))
                          }
                          className="w-full px-3 py-2 bg-slate-50 rounded-xl border border-slate-200 focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium"
                        >
                          {UK_REGIONS.map((reg) => (
                            <option key={reg.code} value={reg.code}>
                              {reg.name}
                            </option>
                          ))}
                        </select>
                      ) : shippingForm.shipping_country === "India" ? (
                        <select
                          id="shipping-state-select"
                          autoComplete="address-level1"
                          value={shippingForm.shipping_state}
                          onChange={(e) =>
                            setShippingForm((p) => ({ ...p, shipping_state: e.target.value }))
                          }
                          className="w-full px-3 py-2 bg-slate-50 rounded-xl border border-slate-200 focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium"
                        >
                          {INDIAN_STATES.map((st) => (
                            <option key={st.code} value={st.code}>
                              {st.name}
                            </option>
                          ))}
                        </select>
                      ) : (
                        <input
                          id="shipping-state-input"
                          type="text"
                          autoComplete="address-level1"
                          value={shippingForm.shipping_state}
                          onChange={(e) =>
                            setShippingForm((p) => ({ ...p, shipping_state: e.target.value }))
                          }
                          placeholder="State / Province / Region"
                          className="w-full px-3 py-2 bg-slate-50 rounded-xl border border-slate-200 focus:outline-hidden focus:border-amber-500 text-slate-900 font-medium"
                        />
                      )}
                    </div>
                  </div>

                  {/* Save for future orders checkbox (strictly unchecked by default) */}
                  <div className="pt-3 border-t border-slate-100 space-y-3">
                    <label htmlFor="save-manual-address-checkbox" className="flex items-start gap-2.5 cursor-pointer text-xs">
                      <input
                        id="save-manual-address-checkbox"
                        type="checkbox"
                        checked={saveManualAddress}
                        onChange={(e) => setSaveManualAddress(e.target.checked)}
                        className="mt-0.5 rounded accent-amber-500"
                      />
                      <div>
                        <span className="font-bold text-slate-800 block">Save this address for future orders</span>
                        <span className="text-[11px] text-slate-500">
                          When checked, this address is saved to your DriverXtra address book after order submission.
                        </span>
                      </div>
                    </label>

                    {saveManualAddress && (
                      <div className="pl-6 space-y-2">
                        <div className="flex flex-wrap gap-2 text-xs">
                          {(
                            [
                              { value: "HOME", text: "Home" },
                              { value: "OFFICE", text: "Office" },
                              { value: "OTHER", text: "Other" },
                            ] as const
                          ).map((opt) => (
                            <label
                              key={opt.value}
                              className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg border cursor-pointer font-bold ${manualAddressLabel === opt.value
                                ? "border-amber-500 bg-amber-50 text-amber-900"
                                : "border-slate-200 bg-slate-50 text-slate-700"
                                }`}
                            >
                              <input
                                type="radio"
                                name="manual_address_label"
                                value={opt.value}
                                checked={manualAddressLabel === opt.value}
                                onChange={() => setManualAddressLabel(opt.value)}
                                className="accent-amber-500"
                              />
                              <span>{opt.text}</span>
                            </label>
                          ))}
                        </div>

                        {manualAddressLabel === "OTHER" && (
                          <div className="space-y-1">
                            <input
                              type="text"
                              id="manual-custom-label-input"
                              value={manualCustomLabel}
                              onChange={(e) => setManualCustomLabel(e.target.value)}
                              maxLength={60}
                              placeholder="Custom label (e.g. Garage, Workshop)"
                              className={`w-full px-3 py-1.5 text-xs bg-slate-50 rounded-lg border ${fieldErrors.custom_address_label ? "border-rose-400" : "border-slate-200"
                                } focus:outline-hidden focus:border-amber-500 text-slate-900`}
                            />
                            {fieldErrors.custom_address_label && (
                              <p className="text-[10px] text-rose-600 font-medium">
                                {fieldErrors.custom_address_label}
                              </p>
                            )}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}

          {/* STEP 3: REVIEW & AUTHORITATIVE BREAKDOWN VIEW */}
          {step === "review" && calculation && (
            <div className="space-y-4">
              {/* Destination Address Pill */}
              <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs flex items-start justify-between gap-3">
                <div className="flex items-start gap-2.5">
                  <div className="w-8 h-8 rounded-xl bg-amber-100 text-amber-900 flex items-center justify-center shrink-0">
                    <MapPin className="w-4 h-4" />
                  </div>
                  <div className="text-xs space-y-0.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-black text-slate-900">{shippingForm.shipping_name}</span>
                      {selectedSavedAddress && (
                        <span className="text-[10px] font-bold uppercase tracking-wide px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200">
                          {selectedSavedAddress.label === "OFFICE"
                            ? "Office"
                            : selectedSavedAddress.label === "OTHER"
                              ? selectedSavedAddress.custom_label?.trim() || "Other"
                              : "Home"}
                        </span>
                      )}
                    </div>
                    <p className="text-slate-600 text-[11px]">
                      {shippingForm.shipping_address_line1}
                      {shippingForm.shipping_address_line2 ? `, ${shippingForm.shipping_address_line2}` : ""},{" "}
                      {shippingForm.shipping_city}, {shippingForm.shipping_state} -{" "}
                      {shippingForm.shipping_postal_code}, {shippingForm.shipping_country}
                    </p>
                    <p className="text-slate-500 text-[10px] font-mono">Contact: {shippingForm.shipping_phone}</p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setStep("shipping")}
                  className="text-xs font-bold text-amber-600 hover:text-amber-700 underline shrink-0"
                >
                  Edit
                </button>
              </div>

              {/* Items in Order */}
              <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs space-y-3">
                <div className="flex items-center justify-between pb-2 border-b border-slate-100">
                  <h4 className="text-xs font-black text-slate-900 uppercase tracking-wide flex items-center gap-1.5">
                    <PackageCheck className="w-4 h-4 text-amber-600" />
                    <span>Items to Order ({partItems.length})</span>
                  </h4>
                  <span className="text-[10px] text-slate-500 font-mono">
                    Place of Supply: {calculation.place_of_supply}
                  </span>
                </div>

                <div className="space-y-2.5">
                  {(calculation.has_fx_conversion || calculation.items.some((ci) => ci.is_converted)) && (
                    <div className="p-2.5 bg-amber-50 border border-amber-200 rounded-xl text-[11px] text-amber-950">
                      Delivery destination <strong>{shippingForm.shipping_country}</strong>: Foreign-listed items are converted to{" "}
                      <strong>{calculation.currency}</strong> using DriverXtra&apos;s approved rate with destination statutory tax applied.
                    </div>
                  )}
                  {calculation.items.map((ci) => (
                    <div
                      key={ci.listing_id}
                      className="p-3 bg-slate-50 rounded-xl border border-slate-100 flex items-start justify-between gap-3 text-xs"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="flex items-center gap-1.5">
                          <span className="text-[9px] uppercase font-bold bg-amber-100 text-amber-800 px-1.5 py-0.2 rounded">
                            {ci.brand}
                          </span>
                          {ci.hsn_code && (
                            <span className="text-[9px] text-slate-500 font-mono">
                              HSN: {ci.hsn_code}
                            </span>
                          )}
                          <span className="text-[9px] text-slate-600 font-semibold bg-slate-200 px-1 py-0.2 rounded">
                            {getTaxRegimeDisplay(null, { currency: calculation.currency }).label} {ci.gst_rate}%
                          </span>
                        </div>
                        <h5 className="font-bold text-slate-900 truncate" title={ci.title}>
                          {ci.title}
                        </h5>
                        <p className="text-[11px] text-slate-500">
                          {ci.quantity} × {formatCurrencyAmount(ci.unit_price, calculation.currency)}
                          {ci.discount_amount && Number(ci.discount_amount) > 0 && (
                            <span className="text-emerald-600 font-bold ml-1.5">
                              (Save {formatCurrencyAmount(ci.discount_amount, calculation.currency)} discount)
                            </span>
                          )}
                        </p>
                        {ci.is_converted && ci.source_currency && ci.source_price && (
                          <p className="text-[10px] text-slate-400">
                            Seller lists in {ci.source_currency}: {formatCurrencyAmount(ci.source_price, ci.source_currency)}/unit
                          </p>
                        )}
                      </div>

                      <div className="text-right shrink-0">
                        <span className="font-mono font-bold text-slate-900 block">
                          {formatCurrencyAmount(ci.total_amount, calculation.currency)}
                        </span>
                        <span className="text-[9px] text-slate-400 block">
                          Tax: {formatCurrencyAmount(ci.tax_amount, calculation.currency)}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Authoritative Tax Breakdown Card */}
              <div className="bg-slate-900 text-white rounded-2xl border border-slate-800 p-4 space-y-2.5 shadow-md">
                <div className="flex items-center justify-between pb-2 border-b border-slate-800">
                  <span className="text-xs font-black tracking-wide text-amber-400 flex items-center gap-1.5">
                    <Receipt className="w-4 h-4" />
                    <span>Statutory Tax & Order Summary</span>
                  </span>
                  <span className="text-[10px] px-2 py-0.5 rounded-full bg-emerald-500/20 text-emerald-400 border border-emerald-400/30 font-bold">
                    ✓ Server Verified
                  </span>
                </div>

                <div className="space-y-1.5 text-xs text-slate-300">
                  {calculation.total_discount_amount && Number(calculation.total_discount_amount) > 0 && (
                    <div className="flex justify-between text-emerald-400 font-bold bg-emerald-950/40 px-2 py-1 rounded-lg border border-emerald-800/40">
                      <span>Order Discount:</span>
                      <span className="font-mono">
                        - {formatCurrencyAmount(calculation.total_discount_amount, calculation.currency)}
                      </span>
                    </div>
                  )}

                  <div className="flex justify-between">
                    <span>
                      Taxable Value (Before {getTaxRegimeDisplay(null, { currency: calculation.currency }).label}):
                    </span>
                    <span className="font-mono text-white">
                      {formatCurrencyAmount(calculation.subtotal_taxable_amount, calculation.currency)}
                    </span>
                  </div>

                  {Number(calculation.cgst_amount) > 0 && (
                    <div className="flex justify-between text-[11px] text-slate-400">
                      <span>Central GST (CGST):</span>
                      <span className="font-mono">
                        + {formatCurrencyAmount(calculation.cgst_amount, calculation.currency)}
                      </span>
                    </div>
                  )}

                  {Number(calculation.sgst_amount) > 0 && (
                    <div className="flex justify-between text-[11px] text-slate-400">
                      <span>State GST (SGST):</span>
                      <span className="font-mono">
                        + {formatCurrencyAmount(calculation.sgst_amount, calculation.currency)}
                      </span>
                    </div>
                  )}

                  {Number(calculation.igst_amount) > 0 && (
                    <div className="flex justify-between text-[11px] text-slate-400">
                      <span>Integrated GST (IGST - Inter-State):</span>
                      <span className="font-mono">
                        + {formatCurrencyAmount(calculation.igst_amount, calculation.currency)}
                      </span>
                    </div>
                  )}

                  <div className="flex justify-between text-amber-400 font-semibold pt-1 border-t border-slate-800">
                    <span>
                      Total Statutory {getTaxRegimeDisplay(null, { currency: calculation.currency }).label}:
                    </span>
                    <span className="font-mono">
                      + {formatCurrencyAmount(calculation.total_tax_amount, calculation.currency)}
                    </span>
                  </div>
                </div>

                <div className="flex justify-between items-baseline pt-2 border-t border-slate-800">
                  <div>
                    <span className="text-sm font-black text-white block">Final Order Total</span>
                    <span className="text-[10px] text-slate-400">
                      {(() => {
                        const regime = getTaxRegimeDisplay(null, {
                          currency: calculation.currency,
                          country: shippingForm.shipping_country,
                        });
                        if (regime.scheme === "VAT") return "Inclusive of applicable VAT";
                        if (regime.scheme === "GST") return "Inclusive of all statutory GST";
                        if (regime.scheme === "SALES_TAX") return "Inclusive of applicable sales tax";
                        return "Inclusive of applicable taxes";
                      })()}
                    </span>
                  </div>
                  <span className="text-xl font-black text-amber-400 font-mono">
                    {formatCurrencyAmount(calculation.total_amount, calculation.currency)}
                  </span>
                </div>
              </div>

              {/* Payment Method Selection Card */}
              <div className="bg-white rounded-2xl border border-slate-200 p-4 space-y-3 shadow-xs text-left">
                <div className="flex items-center justify-between pb-2 border-b border-slate-100">
                  <span className="text-xs font-black text-slate-900 flex items-center gap-1.5">
                    <CreditCard className="w-4 h-4 text-amber-600" />
                    <span>Select Payment Method</span>
                  </span>
                  <span className="text-[10px] text-slate-500 font-semibold">
                    {shippingForm.shipping_country} ({calculation.currency})
                  </span>
                </div>

                <div className="space-y-2">
                  {/* Online Payment */}
                  {(() => {
                    const onlineOption = availableMethods.find((m) => m.code === "ONLINE");
                    const isOnlineAvailable = onlineOption ? onlineOption.is_available : true;
                    const onlineReason = onlineOption
                      ? paymentUnavailableMessage(onlineOption.reason_code, onlineOption.reason)
                      : null;

                    return (
                      <label
                        className={`flex items-start gap-3 p-3 rounded-xl border transition-all ${!isOnlineAvailable
                          ? "opacity-60 bg-slate-50 border-slate-200 cursor-not-allowed"
                          : paymentMethod === "ONLINE"
                            ? "border-amber-500 bg-amber-50/50 shadow-xs ring-1 ring-amber-500 cursor-pointer"
                            : "border-slate-200 hover:border-slate-300 bg-white cursor-pointer"
                          }`}
                      >
                        <input
                          type="radio"
                          name="checkoutPaymentMethod"
                          value="ONLINE"
                          disabled={!isOnlineAvailable}
                          checked={paymentMethod === "ONLINE"}
                          onChange={() => isOnlineAvailable && setPaymentMethod("ONLINE")}
                          className="mt-0.5 text-amber-600 focus:ring-amber-500 disabled:cursor-not-allowed"
                        />
                        <div className="flex-1 space-y-0.5 text-left">
                          <div className="flex items-center justify-between">
                            <span className="text-xs font-bold text-slate-900 flex items-center gap-1.5">
                              <CreditCard className="w-3.5 h-3.5 text-slate-600" />
                              {resolvePaymentProvider(null, calculation.currency).provider === "STRIPE"
                                ? "Online Card Payment (Stripe)"
                                : resolvePaymentProvider(null, calculation.currency).provider === "RAZORPAY"
                                  ? "Online Payment (Razorpay / UPI / NetBanking)"
                                  : "Online Payment"}
                            </span>
                            <span
                              className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${isOnlineAvailable
                                ? "text-emerald-700 bg-emerald-100"
                                : "text-rose-700 bg-rose-100"
                                }`}
                            >
                              {isOnlineAvailable ? "Instant" : "Unavailable"}
                            </span>
                          </div>
                          <p className="text-[11px] text-slate-500">
                            {(() => {
                              const resolvedProv = resolvePaymentProvider(null, calculation.currency).provider;
                              const info = onlineOption?.methods_info;
                              if (resolvedProv === "RAZORPAY") {
                                if (info) {
                                  const enabled: string[] = [];
                                  if (info.upi || info.upi_intent) enabled.push("UPI");
                                  if (info.card !== false) enabled.push("Cards");
                                  if (info.netbanking !== false) enabled.push("NetBanking");
                                  if (info.wallet) enabled.push("Wallets");
                                  if (enabled.length > 0) {
                                    return `Instant checkout via Razorpay (${enabled.join(", ")}).`;
                                  }
                                }
                                return "Instant checkout via Razorpay supporting UPI, RuPay, Indian cards, and NetBanking.";
                              }
                              if (resolvedProv === "STRIPE") {
                                const supported = Array.isArray(info?.supported_methods)
                                  ? (info?.supported_methods as string[])
                                  : null;
                                if (supported && supported.length > 0) {
                                  return `Secure checkout via Stripe (${supported.join(", ")}).`;
                                }
                                return "Secure card checkout via Stripe supporting UK debit/credit cards, Apple Pay, and Google Pay.";
                              }
                              return "Online payment availability is determined by the selected transaction currency.";
                            })()}
                          </p>
                          {!isOnlineAvailable && onlineReason && (
                            <p className="text-[10px] text-rose-600 font-semibold pt-0.5">{onlineReason}</p>
                          )}
                        </div>
                      </label>
                    );
                  })()}

                  {/* Cash on Delivery (COD) */}
                  {(() => {
                    const codOption = availableMethods.find((m) => m.code === "COD");
                    const isAvailable = codOption ? codOption.is_available : true;
                    const reason = codOption
                      ? paymentUnavailableMessage(codOption.reason_code, codOption.reason)
                      : null;

                    return (
                      <label
                        className={`flex items-start gap-3 p-3 rounded-xl border transition-all ${!isAvailable
                          ? "opacity-60 bg-slate-50 border-slate-200 cursor-not-allowed"
                          : paymentMethod === "COD"
                            ? "border-amber-500 bg-amber-50/50 shadow-xs ring-1 ring-amber-500 cursor-pointer"
                            : "border-slate-200 hover:border-slate-300 bg-white cursor-pointer"
                          }`}
                      >
                        <input
                          type="radio"
                          name="checkoutPaymentMethod"
                          value="COD"
                          disabled={!isAvailable}
                          checked={paymentMethod === "COD"}
                          onChange={() => isAvailable && setPaymentMethod("COD")}
                          className="mt-0.5 text-amber-600 focus:ring-amber-500 disabled:cursor-not-allowed"
                        />
                        <div className="flex-1 space-y-0.5 text-left">
                          <div className="flex items-center justify-between">
                            <span className="text-xs font-bold text-slate-900 flex items-center gap-1.5">
                              <Banknote className="w-3.5 h-3.5 text-slate-600" />
                              Cash on Delivery (COD)
                            </span>
                            <span
                              className={`text-[10px] font-bold px-2 py-0.5 rounded-full ${isAvailable
                                ? "text-blue-700 bg-blue-100"
                                : "text-rose-700 bg-rose-100"
                                }`}
                            >
                              {isAvailable ? "Eligible" : "Unavailable"}
                            </span>
                          </div>
                          <p className="text-[11px] text-slate-500">
                            Pay upon physical delivery to the courier agent. Audited by operations staff.
                          </p>
                          {!isAvailable && reason && (
                            <p className="text-[10px] text-rose-600 font-semibold pt-0.5">{reason}</p>
                          )}
                        </div>
                      </label>
                    );
                  })()}
                </div>
              </div>
            </div>
          )}

          {/* STEP 4: ORDER CONFIRMED VIEW */}
          {step === "confirmed" && confirmedOrder && (
            <div className="space-y-5 text-center animate-in fade-in duration-300">
              <div className="py-6 flex flex-col items-center justify-center space-y-3">
                <div
                  className={`w-16 h-16 rounded-full flex items-center justify-center shadow-inner ${confirmedOrder.payment_status === "PAID" || confirmedOrder.payment_method === "COD"
                    ? "bg-emerald-100 text-emerald-600"
                    : "bg-amber-100 text-amber-600"
                    }`}
                >
                  {confirmedOrder.payment_status === "PAID" || confirmedOrder.payment_method === "COD" ? (
                    <CheckCircle2 className="w-10 h-10" />
                  ) : (
                    <Clock className="w-10 h-10" />
                  )}
                </div>
                <div className="space-y-1 max-w-sm">
                  <h4 className="text-xl font-black text-slate-900 tracking-tight">
                    {confirmedOrder.payment_status === "PAID" || confirmedOrder.payment_method === "COD"
                      ? "Order Placed Successfully!"
                      : "Payment Pending Confirmation"}
                  </h4>
                  <p className="text-xs text-slate-500">
                    {confirmedOrder.payment_status === "PAID" || confirmedOrder.payment_method === "COD"
                      ? "Your order has been recorded with DriverXtra. Authoritative inventory and transaction records have been generated."
                      : "Your order has been created and stock is reserved. Please complete online payment to confirm your purchase."}
                  </p>
                </div>
              </div>

              {/* Order Identifier & Status */}
              <div className="bg-white rounded-2xl border border-slate-200 p-4 shadow-xs text-left space-y-3">
                <div className="flex items-center justify-between pb-2 border-b border-slate-100">
                  <span className="text-[10px] uppercase font-bold text-slate-400">Order Number</span>
                  <span className="text-[10px] font-black uppercase px-2.5 py-0.5 rounded-full bg-amber-100 text-amber-800 border border-amber-300">
                    {confirmedOrder.status}
                  </span>
                </div>

                <div className="flex items-center justify-between bg-slate-50 p-3 rounded-xl border border-slate-200/80">
                  <span className="font-mono font-black text-sm text-slate-900 tracking-wide">
                    {confirmedOrder.order_number}
                  </span>
                  <button
                    type="button"
                    onClick={() => handleCopyOrderId(confirmedOrder.order_number)}
                    className="p-1.5 rounded-lg text-slate-500 hover:text-slate-900 hover:bg-slate-200/70 transition-colors flex items-center gap-1 text-[11px] font-semibold"
                    title="Copy order number"
                  >
                    {copiedOrderId ? (
                      <>
                        <Check className="w-3.5 h-3.5 text-emerald-600" />
                        <span className="text-emerald-700">Copied</span>
                      </>
                    ) : (
                      <>
                        <Copy className="w-3.5 h-3.5" />
                        <span>Copy</span>
                      </>
                    )}
                  </button>
                </div>

                {/* Delivery details recap */}
                <div className="text-xs text-slate-600 space-y-1 pt-1">
                  <p className="font-bold text-slate-900">
                    Deliver to: {confirmedOrder.shipping_name} ({confirmedOrder.shipping_phone})
                  </p>
                  <p className="text-[11px] text-slate-500">
                    {confirmedOrder.shipping_address_line1}, {confirmedOrder.shipping_city},{" "}
                    {confirmedOrder.shipping_state} - {confirmedOrder.shipping_postal_code},{" "}
                    {confirmedOrder.shipping_country}
                  </p>
                </div>

                {/* Totals Breakdown */}
                <div className="pt-2 border-t border-slate-100 flex justify-between items-baseline">
                  <span className="text-xs font-bold text-slate-500">Total Order Amount:</span>
                  <span className="text-base font-black text-slate-950 font-mono">
                    {formatCurrencyAmount(confirmedOrder.total_amount, confirmedOrder.currency)}
                  </span>
                </div>
              </div>

              {/* Payment & Collection Card */}
              <div className="p-4 bg-slate-50 rounded-2xl border border-slate-200 text-left space-y-3">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-slate-700">Payment Method:</span>
                  <span className="text-xs font-black text-slate-900 flex items-center gap-1">
                    {confirmedOrder.payment_method === "COD" ? (
                      <>
                        <Banknote className="w-3.5 h-3.5 text-blue-600" />
                        <span>Cash on Delivery (COD)</span>
                      </>
                    ) : (
                      <>
                        <CreditCard className="w-3.5 h-3.5 text-emerald-600" />
                        <span>
                          {resolvePaymentProvider(null, confirmedOrder.currency).provider === "RAZORPAY"
                            ? "Online (Razorpay)"
                            : `Online Card (Stripe${confirmedOrder.currency ? ` · ${confirmedOrder.currency}` : ""})`}
                        </span>
                      </>
                    )}
                  </span>
                </div>

                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold text-slate-700">Payment Status:</span>
                  <span
                    className={`text-[11px] font-black px-2.5 py-0.5 rounded-full border ${confirmedOrder.payment_status === "PAID"
                      ? "bg-emerald-100 text-emerald-800 border-emerald-300"
                      : confirmedOrder.payment_method === "COD"
                        ? "bg-blue-100 text-blue-800 border-blue-300"
                        : "bg-amber-100 text-amber-800 border-amber-300"
                      }`}
                  >
                    {confirmedOrder.payment_status === "PAID"
                      ? "PAID"
                      : confirmedOrder.payment_method === "COD"
                        ? "Awaiting Delivery Collection"
                        : "Payment Pending"}
                  </span>
                </div>

                {confirmedOrder.payment_reference && (
                  <div className="flex items-center justify-between text-[11px] pt-1 border-t border-slate-200">
                    <span className="text-slate-500">Provider Reference:</span>
                    <span className="font-mono text-slate-800 font-semibold">{confirmedOrder.payment_reference}</span>
                  </div>
                )}

                {confirmedOrder.payment_method === "COD" && (
                  <p className="text-[11px] text-slate-600 bg-white p-2.5 rounded-xl border border-slate-200">
                    📦 <strong>Cash on Delivery:</strong> Please pay{" "}
                    <strong>
                      {formatCurrencyAmount(confirmedOrder.total_amount, confirmedOrder.currency)}
                    </strong>{" "}
                    to the delivery partner upon arrival. Only authorized operations personnel can mark collection status.
                  </p>
                )}

                {confirmedOrder.payment_method === "ONLINE" && confirmedOrder.payment_status !== "PAID" && (
                  <div className="pt-2 border-t border-slate-200 space-y-2">
                    {/* Primary Pay Now button (Stripe Card / Razorpay UPI) */}
                    {(() => {
                      const payNowResolved = resolvePaymentProvider(
                        pendingSession?.provider,
                        confirmedOrder.currency
                      );
                      if (!payNowResolved.provider) {
                        return (
                          <div className="p-2.5 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-[11px] font-semibold">
                            {payNowResolved.error}
                          </div>
                        );
                      }
                      if (payNowResolved.provider === "STRIPE") {
                        return (
                          <button
                            type="button"
                            onClick={() => openStripeCheckout(confirmedOrder, pendingSession)}
                            disabled={isVerifyingPayment || isCancellingOrder}
                            className="w-full py-3 bg-indigo-600 hover:bg-indigo-500 text-white rounded-xl text-xs font-black transition-all flex items-center justify-center gap-2 shadow-md cursor-pointer"
                          >
                            {isVerifyingPayment ? (
                              <>
                                <Loader2 className="w-4 h-4 animate-spin" />
                                <span>Processing Stripe Payment...</span>
                              </>
                            ) : (
                              <>
                                <CreditCard className="w-4 h-4" />
                                <span>Pay Now via Stripe ({formatCurrencyAmount(confirmedOrder.total_amount, confirmedOrder.currency)})</span>
                              </>
                            )}
                          </button>
                        );
                      }
                      return (
                        <button
                          type="button"
                          onClick={() => openRazorpayCheckout(confirmedOrder, pendingSession)}
                          disabled={isVerifyingPayment || isCancellingOrder}
                          className="w-full py-3 bg-amber-500 hover:bg-amber-400 text-slate-950 rounded-xl text-xs font-black transition-all flex items-center justify-center gap-2 shadow-md cursor-pointer"
                        >
                          {isVerifyingPayment ? (
                            <>
                              <Loader2 className="w-4 h-4 animate-spin" />
                              <span>Launching Gateway / Verifying...</span>
                            </>
                          ) : (
                            <>
                              <CreditCard className="w-4 h-4" />
                              <span>Pay Now via Razorpay / UPI</span>
                            </>
                          )}
                        </button>
                      );
                    })()}

                    {pendingSession?.methods_info && !pendingSession.methods_info.upi && pendingSession.methods_info.upi_intent && (
                      <div className="text-[11px] text-amber-800 bg-amber-50 p-2.5 rounded-xl border border-amber-200 space-y-1">
                        <div className="font-bold flex items-center gap-1.5">
                          <span>📱 UPI Intent Active</span>
                        </div>
                        <p className="text-[10px] text-amber-700 leading-normal">
                          UPI Intent is enabled for mobile checkouts (Google Pay, PhonePe, Paytm). For desktop QR &amp; VPA testing, enable UPI under <strong>Account &amp; Settings &rarr; Payment Methods</strong> in your Razorpay Dashboard.
                        </p>
                      </div>
                    )}



                    {isSandboxSimulationAllowed(process.env.NODE_ENV, pendingSession?.is_test_mode) && (
                      <button
                        type="button"
                        onClick={handleSimulatePayment}
                        disabled={isVerifyingPayment || isCancellingOrder}
                        className="w-full py-1.5 text-[11px] text-slate-500 hover:text-slate-800 underline text-center font-medium transition-colors cursor-pointer"
                      >
                        Simulate Test Verification (Sandbox)
                      </button>
                    )}

                    {/* Cancel Unpaid Order button (Restores inventory & keeps cart) */}
                    <button
                      type="button"
                      onClick={handleCancelUnpaidOrder}
                      disabled={isVerifyingPayment || isCancellingOrder}
                      className="w-full py-2 bg-rose-50 hover:bg-rose-100 text-rose-700 border border-rose-200 rounded-xl text-xs font-bold transition-all flex items-center justify-center gap-2 cursor-pointer"
                    >
                      {isCancellingOrder ? (
                        <>
                          <Loader2 className="w-3.5 h-3.5 animate-spin" />
                          <span>Cancelling & Restoring Items...</span>
                        </>
                      ) : (
                        <>
                          <X className="w-3.5 h-3.5" />
                          <span>Cancel Order & Restore Items</span>
                        </>
                      )}
                    </button>

                    {paymentVerifiedSuccess && (
                      <p className="text-[11px] text-emerald-700 font-bold text-center">
                        ✓ {paymentVerifiedSuccess}
                      </p>
                    )}
                  </div>
                )}
              </div>

              {/* Actions */}
              <div className="pt-2 space-y-2">
                <button
                  type="button"
                  id="view-my-orders-btn"
                  onClick={() => {
                    const orderId = confirmedOrder.id;
                    onClose();
                    setStep("cart");
                    setConfirmedOrder(null);
                    if (onNavigate) {
                      onNavigate("my_orders", { type: "order", id: orderId });
                    }
                  }}
                  className="w-full py-3 bg-amber-500 hover:bg-amber-400 text-slate-950 font-black text-xs rounded-xl shadow-md transition-all flex items-center justify-center gap-2"
                >
                  <Package className="w-4 h-4" />
                  <span>View in My Orders</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    onClose();
                    setStep("cart");
                    setConfirmedOrder(null);
                    if (onNavigate) {
                      onNavigate("marketplace_browse");
                    }
                  }}
                  className="w-full py-2.5 bg-slate-100 hover:bg-slate-200 text-slate-800 font-bold text-xs rounded-xl transition-all flex items-center justify-center gap-2"
                >
                  <Wrench className="w-4 h-4 text-slate-600" />
                  <span>Continue Shopping on Marketplace</span>
                </button>
              </div>
            </div>
          )}
        </div>

        {/* ========================================================= */}
        {/* FOOTER ACTIONS                                            */}
        {/* ========================================================= */}
        {step !== "confirmed" && items.length > 0 && (
          <div className="p-4 sm:p-5 border-t border-slate-200 bg-white space-y-3.5 shrink-0 shadow-lg">
            {/* STEP 1: CART ACTIONS */}
            {step === "cart" && (
              <>
                <div className="flex items-baseline justify-between">
                  <div>
                    <span className="text-xs text-slate-500 font-medium block">Cart Subtotal</span>
                    <span className="text-[10px] text-slate-400">
                      {!hasDeliveryCountry
                        ? "Select a delivery country to calculate taxes and payment options"
                        : (() => {
                            const regime = getTaxRegimeDisplay(null, {
                              country: shippingForm.shipping_country,
                              currency: getCurrencyForCountry(shippingForm.shipping_country),
                            });
                            if (regime.scheme === "VAT") {
                              return "Exclusive of applicable UK VAT (calculated at next step)";
                            }
                            if (regime.scheme === "GST") {
                              return "Exclusive of statutory GST (calculated at next step)";
                            }
                            return "Applicable taxes calculated at next step";
                          })()}
                    </span>
                  </div>
                  <div className="text-right">
                    <span className="text-xl font-black text-slate-950 font-mono block">
                      {!hasDeliveryCountry
                        ? estimatedLocalSubtotal !== null && estimatedLocalCurrency
                          ? formatBuyerMonetaryAmount(estimatedLocalSubtotal, estimatedLocalCurrency)
                          : hasMixedCurrencies || hasMissingCurrency
                            ? Object.keys(subtotalsByCurrency).length > 0
                              ? formatSubtotalsByCurrency(subtotalsByCurrency)
                              : formatBuyerMonetaryAmount(displayedSubtotal, "")
                            : formatBuyerMonetaryAmount(displayedSubtotal, currency)
                        : lastValidationResult?.calculatedSummary?.currency === getCurrencyForCountry(shippingForm.shipping_country)
                          ? formatBuyerMonetaryAmount(
                              lastValidationResult.calculatedSummary.subtotal_taxable_amount || lastValidationResult.calculatedSummary.total_amount,
                              lastValidationResult.calculatedSummary.currency
                            )
                          : calculation && calculation.currency === getCurrencyForCountry(shippingForm.shipping_country)
                            ? formatBuyerMonetaryAmount(calculation.subtotal_taxable_amount, calculation.currency)
                            : estimatedLocalSubtotal !== null && estimatedLocalCurrency
                              ? formatBuyerMonetaryAmount(estimatedLocalSubtotal, estimatedLocalCurrency)
                              : hasMixedCurrencies || hasMissingCurrency
                                ? formatSubtotalsByCurrency(subtotalsByCurrency)
                                : formatBuyerMonetaryAmount(displayedSubtotal, currency)}
                    </span>
                    {!hasDeliveryCountry &&
                      estimatedLocalSubtotal !== null &&
                      estimatedLocalCurrency &&
                      (hasMixedCurrencies || (currency && currency !== estimatedLocalCurrency)) && (
                        <span className="text-[10px] text-slate-500 font-mono block">
                          Seller totals: {formatSubtotalsByCurrency(subtotalsByCurrency)}
                        </span>
                      )}
                  </div>
                </div>

                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => {
                      if (cartCurrencyBlockReason) {
                        setCheckoutError(cartCurrencyBlockReason);
                        return;
                      }
                      if (!hasDeliveryCountry) {
                        flagDeliveryCountryRequired();
                        return;
                      }
                      if (!isCountryCheckoutSupported(shippingForm.shipping_country)) {
                        setCheckoutError(getCheckoutEligibilityMessage(shippingForm.shipping_country));
                        return;
                      }
                      validateInventory({
                        country: shippingForm.shipping_country,
                        currency: getCurrencyForCountry(shippingForm.shipping_country),
                        place_of_supply: shippingForm.shipping_state,
                      });
                    }}
                    disabled={isValidating || partItems.length === 0 || !canCheckoutCurrency}
                    className="px-3.5 py-3 rounded-xl border border-slate-200 hover:bg-slate-100 text-slate-700 text-xs font-bold flex items-center justify-center gap-1.5 transition-colors disabled:opacity-50"
                    title="Verify stock availability and calculate tax"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${isValidating ? "animate-spin text-amber-500" : ""}`} />
                    <span className="hidden sm:inline">Verify Stock</span>
                  </button>

                  <button
                    type="button"
                    id="cart-proceed-checkout-btn"
                    onClick={handleProceedToShipping}
                    disabled={isValidating || partItems.length === 0 || !canCheckoutCurrency}
                    className="flex-1 py-3 px-4 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black rounded-xl transition-all shadow-md flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <span>Proceed to Delivery & Taxes</span>
                    <ArrowRight className="w-4 h-4" />
                  </button>
                </div>
              </>
            )}

            {/* STEP 2: SHIPPING ACTIONS */}
            {step === "shipping" && (
              <div className="flex items-center gap-3">
                <button
                  type="button"
                  onClick={() => setStep("cart")}
                  className="px-4 py-3 rounded-xl border border-slate-200 hover:bg-slate-100 text-slate-700 text-xs font-bold transition-colors"
                >
                  Back to Cart
                </button>
                <button
                  type="button"
                  id="shipping-proceed-review-btn"
                  onClick={handleProceedToReview}
                  disabled={
                    isCalculating ||
                    (entryMode === "saved" && savedAddresses.length > 0 && !selectedAddressId) ||
                    (entryMode === "manual" && hasDeliveryCountry && !isDeliveryCountryEligible)
                  }
                  className="flex-1 py-3 px-4 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black rounded-xl transition-all shadow-md flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                >
                  {isCalculating ? (
                    <>
                      <Loader2 className="w-4 h-4 animate-spin" />
                      <span>Computing Taxes...</span>
                    </>
                  ) : (
                    <>
                      <span>Review Taxes & Order Total</span>
                      <ArrowRight className="w-4 h-4" />
                    </>
                  )}
                </button>
              </div>
            )}

            {/* STEP 3: REVIEW ACTIONS */}
            {step === "review" && calculation && (
              <div className="space-y-2">
                <div className="flex items-center gap-3">
                  <button
                    type="button"
                    onClick={() => setStep("shipping")}
                    disabled={isSubmitting}
                    className="px-4 py-3 rounded-xl border border-slate-200 hover:bg-slate-100 text-slate-700 text-xs font-bold transition-colors disabled:opacity-50"
                  >
                    Back
                  </button>
                  <button
                    type="button"
                    id="submit-order-checkout-btn"
                    onClick={handleSubmitOrder}
                    disabled={isSubmitting}
                    className="flex-1 py-3 px-4 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black rounded-xl transition-all shadow-md flex items-center justify-center gap-2 disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {isSubmitting ? (
                      <>
                        <Loader2 className="w-4 h-4 animate-spin" />
                        <span>Creating Order Safely...</span>
                      </>
                    ) : priceChangeAlert ? (
                      <>
                        <Check className="w-4 h-4" />
                        <span>Confirm & Submit Order ({formatCurrencyAmount(calculation.total_amount, calculation.currency)})</span>
                      </>
                    ) : (
                      <>
                        <ShieldCheck className="w-4 h-4 text-slate-950" />
                        <span>Submit Order ({formatCurrencyAmount(calculation.total_amount, calculation.currency)})</span>
                      </>
                    )}
                  </button>
                </div>
                <p className="text-[10px] text-slate-400 text-center">
                  Protected against accidental repeated submissions · Stock locked during checkout
                </p>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function CartItemRow({
  item,
  buyerCurrency,
  exchangeRates,
  onUpdateQuantity,
  onRemove,
}: {
  item: CartItem;
  buyerCurrency: string;
  exchangeRates: Record<string, Record<string, number>>;
  onUpdateQuantity: (qty: number) => void;
  onRemove: () => void;
}) {
  const isVehicle = item.listing_type === "vehicle";
  const nativeLineTotal = item.price * item.quantity;
  const nativeCurr = normalizeCurrencyCode(item.currency);
  const pres = item.presentment;
  const presCurr = normalizeCurrencyCode(pres?.presentment_currency || "");
  const presVal = pres?.presentment_price ?? pres?.presentment_total_price;
  let displayUnitPrice = item.price;
  let displayCurrency = item.currency;
  let isConverted = false;

  if (buyerCurrency && nativeCurr && buyerCurrency !== nativeCurr) {
    if (pres && presCurr === buyerCurrency && presVal !== null && presVal !== undefined && Number.isFinite(Number(presVal))) {
      displayUnitPrice = Number(presVal);
      displayCurrency = buyerCurrency;
      isConverted = true;
    } else {
      const conv = convertBuyerCurrencyAmount(item.price, nativeCurr, buyerCurrency, exchangeRates);
      if (conv) {
        displayUnitPrice = conv.amount;
        displayCurrency = conv.currency;
        isConverted = conv.isConverted;
      }
    }
  }
  const lineTotal = displayUnitPrice * item.quantity;
  const isAtMaxStock = item.quantity >= item.stock_quantity;
  const isExceedingStock = item.quantity > item.stock_quantity;

  return (
    <div className="p-3 bg-slate-50/70 rounded-xl border border-slate-100 flex gap-3 items-start relative group">
      {/* Thumbnail */}
      <div className="w-16 h-16 rounded-lg bg-slate-900 border border-slate-200 overflow-hidden flex items-center justify-center shrink-0 relative">
        {item.image_url ? (
          <Image
            src={resolveMediaUrl(item.image_url)}
            alt={item.title}
            width={64}
            height={64}
            unoptimized
            className="w-full h-full object-cover"
            onError={(e) => {
              e.currentTarget.style.display = "none";
              const fb = e.currentTarget.parentElement?.querySelector(".cart-img-fb");
              if (fb) (fb as HTMLElement).style.display = "flex";
            }}
          />
        ) : null}
        <div
          className={`cart-img-fb w-full h-full flex items-center justify-center text-slate-600 ${item.image_url ? "hidden" : "flex"
            }`}
        >
          {isVehicle ? <Car className="w-6 h-6 text-amber-400" /> : <Wrench className="w-6 h-6" />}
        </div>
      </div>

      {/* Details */}
      <div className="flex-1 min-w-0 space-y-1">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 flex-wrap">
              <span className="text-[10px] font-bold text-amber-700 bg-amber-100 px-1.5 py-0.2 rounded uppercase">
                {item.brand}
              </span>
              {isVehicle ? (
                <span className="text-[10px] font-bold text-emerald-700 bg-emerald-100 px-1.5 py-0.2 rounded flex items-center gap-0.5">
                  <Car className="w-2.5 h-2.5" />
                  Vehicle Asset
                </span>
              ) : item.mpn ? (
                <span className="text-[10px] text-slate-500 font-mono font-medium">
                  MPN: {item.mpn}
                </span>
              ) : null}
              <span className="text-[9px] text-slate-600 bg-slate-200 px-1 py-0.2 rounded font-semibold">
                {item.condition}
              </span>
            </div>
            <h4 className="text-xs font-bold text-slate-900 truncate mt-0.5" title={item.title}>
              {item.title}
            </h4>
          </div>

          {/* Remove Button */}
          <button
            type="button"
            onClick={onRemove}
            className="text-slate-400 hover:text-rose-600 p-1 rounded-lg hover:bg-slate-200/60 transition-colors shrink-0"
            title="Remove item from cart"
            aria-label={`Remove ${item.title}`}
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </div>

        {/* Pricing & Stock Warning */}
        <div className="flex items-baseline justify-between pt-1">
          <div className="text-xs">
            <span className="font-mono font-black text-slate-900">
              {formatBuyerMonetaryAmount(displayUnitPrice, displayCurrency)}
            </span>
            <span className="text-[10px] text-slate-400 ml-1">
              {isVehicle ? "/ vehicle" : "/ unit"}
            </span>
            {isConverted && (
              <span className="block text-[10px] text-slate-500">
                Seller lists in {nativeCurr}: {formatBuyerMonetaryAmount(item.price, item.currency)}
              </span>
            )}
          </div>

          <div className="text-right">
            <span className="text-[10px] text-slate-400 mr-1">Line total:</span>
            <span className="text-xs font-black text-amber-600 font-mono">
              {formatBuyerMonetaryAmount(lineTotal, displayCurrency)}
            </span>
            {isConverted && (
              <span className="block text-[10px] text-slate-400 font-mono">
                ({formatBuyerMonetaryAmount(nativeLineTotal, item.currency)})
              </span>
            )}
          </div>
        </div>

        {/* Stock Status Badge */}
        {isVehicle ? (
          <div className="text-[10px] font-bold text-amber-700 flex items-center gap-1 pt-0.5">
            <AlertCircle className="w-3 h-3 shrink-0" />
            <span>Enquiry Only · Motor vehicle asset</span>
          </div>
        ) : isExceedingStock ? (
          <div className="text-[10px] font-bold text-rose-600 flex items-center gap-1 pt-0.5">
            <AlertTriangle className="w-3 h-3 shrink-0" />
            <span>Quantity exceeds available stock ({item.stock_quantity})</span>
          </div>
        ) : isAtMaxStock ? (
          <div className="text-[10px] font-bold text-amber-600 flex items-center gap-1 pt-0.5">
            <PackageCheck className="w-3 h-3 shrink-0" />
            <span>Maximum stock reached ({item.stock_quantity} available)</span>
          </div>
        ) : null}

        {/* Quantity Controls */}
        <div className="pt-2 flex items-center justify-between">
          {isVehicle ? (
            <div className="flex items-center gap-1 bg-white border border-slate-200 rounded-lg px-2 py-0.5 shadow-2xs text-[11px] font-bold text-slate-700">
              <Car className="w-3 h-3 text-amber-500 mr-1" />
              <span>Qty: 1 (Asset)</span>
            </div>
          ) : (
            <div className="flex items-center gap-1 bg-white border border-slate-200 rounded-lg p-0.5 shadow-2xs">
              <button
                type="button"
                onClick={() => onUpdateQuantity(item.quantity - 1)}
                className="w-6 h-6 rounded flex items-center justify-center text-slate-600 hover:bg-slate-100 hover:text-slate-900 transition-colors"
                aria-label="Decrease quantity"
                title="Decrease quantity"
              >
                <Minus className="w-3 h-3" />
              </button>

              <span className="w-8 text-center text-xs font-black font-mono text-slate-900">
                {item.quantity}
              </span>

              <button
                type="button"
                onClick={() => onUpdateQuantity(item.quantity + 1)}
                disabled={isAtMaxStock}
                className="w-6 h-6 rounded flex items-center justify-center text-slate-600 hover:bg-slate-100 hover:text-slate-900 transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
                aria-label="Increase quantity"
                title={isAtMaxStock ? "Maximum available stock reached" : "Increase quantity"}
              >
                <Plus className="w-3 h-3" />
              </button>
            </div>
          )}

          <span className="text-[10px] text-slate-400">
            {isVehicle ? (
              <span>Asset: <strong className="text-slate-700">1 Unit</strong></span>
            ) : (
              <span>Stock: <strong className="text-slate-700">{item.stock_quantity}</strong></span>
            )}
          </span>
        </div>
      </div>
    </div>
  );
}

import { formatCurrencyAmount, getActiveCheckoutCurrencies } from "./currencies";
import { currencyExponent } from "./money";

export function isSandboxSimulationAllowed(
  nodeEnv: string | undefined = process.env.NODE_ENV,
  isTestMode?: boolean | null
): boolean {
  if (nodeEnv === "production") {
    return false;
  }
  return isTestMode === true;
}

export function isValidStripeCheckoutUrl(rawUrl?: string | null): boolean {
  if (!rawUrl || typeof rawUrl !== "string") return false;
  const trimmed = rawUrl.trim();
  return (
    trimmed.startsWith("https://checkout.stripe.com/") ||
    trimmed.startsWith("https://billing.stripe.com/")
  );
}

export type SupportedPaymentProvider = "STRIPE" | "RAZORPAY";

/**
 * Resolves the payment gateway strictly from an explicit backend provider or an active
 * market currency (INR -> RAZORPAY, active international Stripe currency -> STRIPE).
 * Never falls back for missing/unknown or unenabled currency.
 */
export function resolvePaymentProvider(
  explicitProvider?: string | null,
  currency?: string | null,
  enabledCurrencies?: ReadonlySet<string>
): { provider: SupportedPaymentProvider | null; error: string | null } {
  const rawProvider = (explicitProvider || "").trim().toUpperCase();
  if (rawProvider === "STRIPE" || rawProvider === "RAZORPAY") {
    return { provider: rawProvider, error: null };
  }
  if (rawProvider) {
    return {
      provider: null,
      error: `Unsupported payment provider "${rawProvider}" for this transaction.`,
    };
  }

  const code = (currency || "").trim().toUpperCase();
  if (!code) {
    return {
      provider: null,
      error:
        "Unable to determine payment gateway because both the backend provider and transaction currency are missing.",
    };
  }
  if (code === "INR") {
    return { provider: "RAZORPAY", error: null };
  }
  const activeSet = enabledCurrencies || getActiveCheckoutCurrencies();
  if (activeSet.has(code)) {
    return { provider: "STRIPE", error: null };
  }
  return {
    provider: null,
    error: `Online payment is not supported for currency "${code}". Supported online currencies are ${Array.from(activeSet).join(" and ")}.`,
  };
}

export function isOrderEligibleForOnlinePayment(order: {
  payment_method?: string | null;
  payment_status?: string | null;
  status?: string | null;
}): boolean {
  return (
    String(order.payment_method || "").toUpperCase() === "ONLINE" &&
    String(order.payment_status || "").toUpperCase() !== "PAID" &&
    String(order.payment_status || "").toUpperCase() !== "REFUNDED" &&
    String(order.status || "").toUpperCase() !== "CANCELLED"
  );
}

export function resolveStripeReturnOrder<
  T extends { id: string; order_number: string; payment_reference?: string | null }
>(
  orders: T[],
  orderIdHint?: string | null,
  sessionId?: string | null
): T | undefined {
  if (orderIdHint) {
    const byHint = orders.find(
      (o) => o.id === orderIdHint || o.order_number === orderIdHint
    );
    if (byHint) return byHint;
  }
  if (sessionId) {
    return orders.find((o) => o.payment_reference === sessionId);
  }
  return undefined;
}

export function formatMinorTotalsSummary(
  items: Array<{ currency?: string | null; amountMinor: number }>,
  fallbackCurrency = "GBP"
): string {
  const byCurrency = new Map<string, number>();
  for (const item of items) {
    const code = (item.currency || fallbackCurrency).trim().toUpperCase();
    if (!code) continue;
    byCurrency.set(code, (byCurrency.get(code) || 0) + (item.amountMinor || 0));
  }
  if (byCurrency.size === 0) {
    return formatCurrencyAmount(0, fallbackCurrency);
  }
  return Array.from(byCurrency.entries())
    .map(([code, minor]) => {
      const exp = currencyExponent(code, 2);
      return formatCurrencyAmount(minor / 10 ** exp, code);
    })
    .join(" · ");
}

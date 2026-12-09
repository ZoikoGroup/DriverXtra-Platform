import type { PlatformNotification } from "@/lib/api/client";

export const SESSION_INVALID_WS_CLOSE_CODE = 4401;
const MAX_RECONNECT_DELAY_MS = 30_000;
const BASE_RECONNECT_DELAY_MS = 2_000;

export function getNotificationWebSocketUrl(
  token: string | null | undefined,
  apiBaseUrl?: string,
  windowLocation?: { protocol: string; host: string },
): string | null {
  const cleanToken = String(token || "").trim();
  if (!cleanToken) {
    return null;
  }

  const configuredBase = String(
    apiBaseUrl ?? process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000/api/v1",
  ).trim();

  let wsOrigin = "";
  try {
    if (configuredBase.startsWith("http://") || configuredBase.startsWith("https://")) {
      const parsed = new URL(configuredBase);
      const wsProto = parsed.protocol === "https:" ? "wss:" : "ws:";
      wsOrigin = `${wsProto}//${parsed.host}`;
    } else if (windowLocation?.host) {
      const wsProto = windowLocation.protocol === "https:" ? "wss:" : "ws:";
      wsOrigin = `${wsProto}//${windowLocation.host}`;
    }
  } catch {
    wsOrigin = "";
  }

  if (!wsOrigin) {
    if (windowLocation?.host) {
      const wsProto = windowLocation.protocol === "https:" ? "wss:" : "ws:";
      wsOrigin = `${wsProto}//${windowLocation.host}`;
    } else {
      wsOrigin = "ws://127.0.0.1:8000";
    }
  }

  return `${wsOrigin}/ws/notifications/?token=${encodeURIComponent(cleanToken)}`;
}

export function shouldScheduleNotificationReconnect(closeCode: number, isDisposed: boolean): boolean {
  if (isDisposed) return false;
  if (closeCode === SESSION_INVALID_WS_CLOSE_CODE) return false;
  return true;
}

export function getReconnectDelayMs(attempt: number): number {
  const safeAttempt = Math.max(0, Math.floor(attempt));
  return Math.min(MAX_RECONNECT_DELAY_MS, BASE_RECONNECT_DELAY_MS * Math.pow(2, Math.min(safeAttempt, 4)));
}

export function mergeIncomingNotification(
  existing: PlatformNotification[],
  incoming: PlatformNotification,
  options?: { unreadOnly?: boolean },
): PlatformNotification[] {
  if (options?.unreadOnly && incoming.is_read) {
    return existing.filter((n) => n.id !== incoming.id);
  }
  const index = existing.findIndex((n) => n.id === incoming.id);
  if (index >= 0) {
    const next = [...existing];
    next[index] = incoming;
    return next;
  }
  return [incoming, ...existing];
}

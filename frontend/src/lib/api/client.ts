/**
 * DriverXtra API Client
 *
 * Lightweight, zero-dependency fetch wrapper for connecting to the Django REST Framework backend.
 * Base URL defaults to http://127.0.0.1:8000/api/v1
 *
 * Security considerations:
 * - Tokens are stored in sessionStorage (tab lifetime) rather than persistent localStorage,
 *   reducing exposure to persistent XSS attacks across sessions while preserving current-tab navigation.
 * - Sensitive values (passwords, tokens) are never logged to console.
 * - Concurrency lock prevents infinite refresh loops on 401 Unauthorized responses.
 */

const DEFAULT_BASE_URL = "http://127.0.0.1:8000/api/v1";

const STORAGE_KEYS = {
  ACCESS_TOKEN: "dx_access_token",
  REFRESH_TOKEN: "dx_refresh_token",
} as const;

export interface ApiErrorPayload {
  status: "error";
  code: number;
  message: string;
  details?: Record<string, string[] | string> | string[] | string;
}

export class ApiError extends Error {
  code: number;
  details?: Record<string, string[] | string> | string[] | string;

  constructor(message: string, code: number, details?: Record<string, string[] | string> | string[] | string) {
    super(message);
    this.name = "ApiError";
    this.code = code;
    this.details = details;
  }
}

// In-memory token fallback if sessionStorage is unavailable (e.g. SSR)
let memoryAccessToken: string | null = null;
let memoryRefreshToken: string | null = null;

export const tokenStorage = {
  getAccessToken(): string | null {
    if (typeof window === "undefined") return memoryAccessToken;
    try {
      return sessionStorage.getItem(STORAGE_KEYS.ACCESS_TOKEN) || memoryAccessToken;
    } catch {
      return memoryAccessToken;
    }
  },
  getRefreshToken(): string | null {
    if (typeof window === "undefined") return memoryRefreshToken;
    try {
      return sessionStorage.getItem(STORAGE_KEYS.REFRESH_TOKEN) || memoryRefreshToken;
    } catch {
      return memoryRefreshToken;
    }
  },
  setTokens(access: string, refresh?: string): void {
    memoryAccessToken = access;
    if (refresh) memoryRefreshToken = refresh;
    if (typeof window !== "undefined") {
      try {
        sessionStorage.setItem(STORAGE_KEYS.ACCESS_TOKEN, access);
        if (refresh) {
          sessionStorage.setItem(STORAGE_KEYS.REFRESH_TOKEN, refresh);
        }
      } catch {
        // Ignore storage quotas / disabled storage
      }
    }
  },
  clearTokens(): void {
    memoryAccessToken = null;
    memoryRefreshToken = null;
    if (typeof window !== "undefined") {
      try {
        sessionStorage.removeItem(STORAGE_KEYS.ACCESS_TOKEN);
        sessionStorage.removeItem(STORAGE_KEYS.REFRESH_TOKEN);
      } catch {
        // Ignore
      }
    }
  },
};

function getBaseUrl(): string {
  if (typeof process !== "undefined" && process.env?.NEXT_PUBLIC_API_URL) {
    const raw = process.env.NEXT_PUBLIC_API_URL.trim().replace(/\/+$/, "");
    return raw.endsWith("/api/v1") ? raw : `${raw}/api/v1`;
  }
  return DEFAULT_BASE_URL;
}

export function getBackendOrigin(): string {
  const apiBase = getBaseUrl();
  try {
    const parsed = new URL(apiBase);
    return parsed.origin;
  } catch {
    return "http://127.0.0.1:8000";
  }
}

/**
 * Resolves an image URL:
 * - Passes through http://, https://, data:, and blob: object URLs untouched.
 * - Prefixes relative media paths (/media/...) with the Django backend origin (http://127.0.0.1:8000).
 */
export function resolveMediaUrl(url?: string | null): string {
  if (!url) return "";
  const trimmed = url.trim();
  if (
    trimmed.startsWith("http://") ||
    trimmed.startsWith("https://") ||
    trimmed.startsWith("data:") ||
    trimmed.startsWith("blob:")
  ) {
    return trimmed;
  }
  const origin = getBackendOrigin();
  const cleanPath = trimmed.startsWith("/") ? trimmed : `/${trimmed}`;
  return `${origin}${cleanPath}`;
}

// Concurrency lock for refresh requests
let refreshPromise: Promise<string | null> | null = null;

async function refreshAccessToken(): Promise<string | null> {
  const refreshToken = tokenStorage.getRefreshToken();
  if (!refreshToken) {
    tokenStorage.clearTokens();
    return null;
  }

  if (refreshPromise) {
    return refreshPromise;
  }

  refreshPromise = (async () => {
    try {
      const baseUrl = getBaseUrl();
      const res = await fetch(`${baseUrl}/auth/token/refresh/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh: refreshToken }),
      });

      if (!res.ok) {
        if (res.status === 400 || res.status === 401) {
          tokenStorage.clearTokens();
          if (typeof window !== "undefined") {
            window.dispatchEvent(new CustomEvent("driverxtra:auth-revoked"));
          }
        }
        return null;
      }

      const data = await res.json();
      const newAccess = data.access;
      const newRefresh = data.refresh || refreshToken;

      if (newAccess) {
        tokenStorage.setTokens(newAccess, newRefresh);
        return newAccess;
      }

      tokenStorage.clearTokens();
      return null;
    } catch (err: unknown) {
      console.warn("[Auth] Token refresh network failure:", {
        message: err instanceof Error ? err.message : "Network error",
      });
      return null;
    } finally {
      refreshPromise = null;
    }
  })();

  return refreshPromise;
}

interface RequestOptions extends RequestInit {
  requiresAuth?: boolean;
  retryOn401?: boolean;
}

export async function apiRequest<T>(endpoint: string, options: RequestOptions = {}): Promise<T> {
  const { requiresAuth = true, retryOn401 = true, headers: customHeaders, ...restOptions } = options;
  const baseUrl = getBaseUrl();
  const url = endpoint.startsWith("http://") || endpoint.startsWith("https://")
    ? endpoint
    : `${baseUrl}${endpoint.startsWith("/") ? "" : "/"}${endpoint}`;

  const isFormData = typeof FormData !== "undefined" && restOptions.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(!isFormData ? { "Content-Type": "application/json" } : {}),
    ...(customHeaders as Record<string, string>),
  };
  if (isFormData && headers["Content-Type"]) {
    delete headers["Content-Type"];
  }

  if (requiresAuth) {
    const token = tokenStorage.getAccessToken();
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
  }

  let response: Response;
  try {
    response = await fetch(url, { ...restOptions, headers });
  } catch {
    throw new ApiError(
      "Unable to connect to DriverXtra backend. Please ensure Django is running on http://127.0.0.1:8000.",
      0
    );
  }

  // Handle 401 Unauthorized with token refresh (once per request)
  if (response.status === 401 && requiresAuth && retryOn401) {
    const newAccessToken = await refreshAccessToken();
    if (newAccessToken) {
      const retryHeaders = {
        ...headers,
        Authorization: `Bearer ${newAccessToken}`,
      };
      try {
        response = await fetch(url, { ...restOptions, headers: retryHeaders });
      } catch {
        throw new ApiError("Network error during retried request.", 0);
      }
    } else {
      // Refresh failed or no refresh token - clear auth
      tokenStorage.clearTokens();
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent("driverxtra:auth-revoked"));
      }
    }
  }

  if (response.status === 401 && requiresAuth && !retryOn401) {
    tokenStorage.clearTokens();
    if (typeof window !== "undefined") {
      window.dispatchEvent(new CustomEvent("driverxtra:auth-revoked"));
    }
  }

  if (response.status === 403 && requiresAuth && typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("driverxtra:auth-refresh-required"));
  }

  // Parse response
  let data: unknown = null;
  const text = await response.text();
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = text;
    }
  }

  if (!response.ok) {
    let message = "An unexpected error occurred.";
    let details: Record<string, string[] | string> | string[] | string | undefined = undefined;

    if (data && typeof data === "object") {
      const dataObj = data as Record<string, unknown>;
      if (typeof dataObj.error === "string") {
        message = dataObj.error;
      } else if (typeof dataObj.message === "string" && dataObj.message !== "Validation or execution error.") {
        message = dataObj.message;
      } else if (typeof dataObj.detail === "string") {
        message = dataObj.detail;
      }
      details = (dataObj.details || data) as Record<string, string[] | string> | string[] | string;

      // Extract field errors if present in details or the root payload
      const candidate = (dataObj.details && typeof dataObj.details === "object" ? dataObj.details : dataObj) as Record<string, unknown>;
      const fieldKeys = Object.keys(candidate).filter(
        (k) => !["status", "code", "message", "details", "detail", "error"].includes(k)
      );
      if (fieldKeys.length > 0) {
        const fieldErrors = fieldKeys.map((k) => {
          const val = candidate[k];
          if (Array.isArray(val) && val[0]) return `${k}: ${val[0]}`;
          if (typeof val === "string") return `${k}: ${val}`;
          return `${k}: ${JSON.stringify(val)}`;
        });
        message = fieldErrors.join("; ");
      }
    } else if (typeof data === "string") {
      const trimmed = data.trim();
      if (
        trimmed.startsWith("<!DOCTYPE") ||
        trimmed.startsWith("<html") ||
        trimmed.includes("<body") ||
        trimmed.includes("Traceback (most recent call last):")
      ) {
        // Sanitize raw Django HTML error tracebacks
        const excMatch = trimmed.match(/<pre class="exception_value">([^<]+)<\/pre>/i);
        const titleMatch = trimmed.match(/<title>([^<]+)<\/title>/i);
        if (excMatch && excMatch[1]) {
          message = `Server Error: ${excMatch[1].replace(/&quot;/g, '"').replace(/&#x27;/g, "'").replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&amp;/g, "&").trim()}`;
        } else if (titleMatch && titleMatch[1]) {
          message = `Server Error: ${titleMatch[1].trim()}`;
        } else {
          message = `Server error (${response.status}). The requested operation could not be completed.`;
        }
      } else {
        message = data;
      }
    }

    // Guard against any lingering HTML markup in error messages
    if (typeof message === "string" && message.includes("<")) {
      message = message.replace(/<[^>]*>/g, "").trim();
    }
    if (!message) {
      message = `Server error (${response.status}).`;
    }

    throw new ApiError(message, response.status, details);
  }

  return data as T;
}

export async function apiRequestBlob(endpoint: string, options: RequestOptions = {}): Promise<Blob> {
  const { requiresAuth = true, retryOn401 = true, headers: customHeaders, ...restOptions } = options;
  const baseUrl = getBaseUrl();
  const url = endpoint.startsWith("http://") || endpoint.startsWith("https://")
    ? endpoint
    : `${baseUrl}${endpoint.startsWith("/") ? "" : "/"}${endpoint}`;

  const headers: Record<string, string> = {
    ...(customHeaders as Record<string, string>),
  };

  if (requiresAuth) {
    const token = tokenStorage.getAccessToken();
    if (token) {
      headers["Authorization"] = `Bearer ${token}`;
    }
  }

  let response: Response;
  try {
    response = await fetch(url, { ...restOptions, headers });
  } catch {
    throw new ApiError(
      "Unable to connect to DriverXtra backend. Please ensure Django is running on http://127.0.0.1:8000.",
      0
    );
  }

  if (response.status === 401 && requiresAuth && retryOn401) {
    const newAccessToken = await refreshAccessToken();
    if (newAccessToken) {
      const retryHeaders = {
        ...headers,
        Authorization: `Bearer ${newAccessToken}`,
      };
      try {
        response = await fetch(url, { ...restOptions, headers: retryHeaders });
      } catch {
        throw new ApiError("Network error during retried request.", 0);
      }
    } else {
      tokenStorage.clearTokens();
    }
  }

  if (!response.ok) {
    let msg = `Failed to download file (status ${response.status})`;
    try {
      const errText = await response.text();
      const errJson = JSON.parse(errText);
      msg = errJson.detail || errJson.message || msg;
    } catch {
      // Ignore parse error
    }
    throw new ApiError(msg, response.status);
  }

  return response.blob();
}

export interface AdminPaginatedResponse<T> {
  count: number;
  total_pages: number;
  current_page: number;
  page_size: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export interface AdminOverviewMetrics {
  total_buyers: number;
  total_sellers: number;
  total_workshops: number;
  total_staff: number;
  pending_seller_applications: number;
  pending_workshop_applications: number;
  approved_sellers: number;
  approved_workshops: number;
  suspended_accounts: number;
  pending_vehicle_listings: number;
  pending_part_listings: number;
  total_orders: number;
  total_part_orders: number;
  total_vehicle_orders: number;
  pending_disputes: number;
}

export interface AdminPendingTask {
  id: string;
  type: string;
  label: string;
  count: number;
  target_tab: string;
  severity: "high" | "medium" | "neutral";
}

export interface AdminRecentActivityItem {
  id: string;
  type: string;
  description: string;
  timestamp: string;
}

export interface AdminOverviewResponse {
  metrics: AdminOverviewMetrics;
  pending_tasks: AdminPendingTask[];
  recent_activity: AdminRecentActivityItem[];
}

export interface AdminSellerItem {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  full_name: string;
  phone_number: string;
  status: string;
  is_active: boolean;
  is_email_verified: boolean;
  date_joined: string | null;
  created_at: string | null;
  business_name: string;
  business_type: string;
  company_registration_number: string;
  tax_id: string;
  verification_status: string;
  application_id: string | null;
  organisation: {
    id: string;
    name: string;
    slug: string;
    type: string;
    country: string;
  } | null;
  metrics: {
    vehicle_listings_count: number;
    part_listings_count: number;
    orders_count: number;
  };
}

export interface AdminSellerDetailResponse {
  seller: {
    id: string;
    email: string;
    first_name: string;
    last_name: string;
    full_name: string;
    phone_number: string;
    status: string;
    is_active: boolean;
    is_email_verified: boolean;
    date_joined: string | null;
    created_at: string | null;
    roles: string[];
  };
  application: {
    id: string;
    business_name: string;
    business_type: string;
    requested_roles: string[];
    company_registration_number: string;
    tax_id: string;
    contact_email: string;
    contact_phone: string;
    address_line1: string;
    address_line2: string;
    city: string;
    postal_code: string;
    country: string;
    jurisdiction: string;
    website_url: string;
    description: string;
    status: string;
    submitted_at: string | null;
    reviewed_at: string | null;
    rejection_reason?: string;
  } | null;
  organisation: {
    id: string;
    name: string;
    slug: string;
    type: string;
    country: string;
    jurisdiction: string;
  } | null;
  recent_vehicles: {
    id: string;
    title: string;
    price: string;
    currency?: string;
    status: string;
    year: number;
    created_at: string | null;
  }[];
  recent_parts: {
    id: string;
    title: string;
    part_number: string;
    price: string;
    currency?: string;
    stock_quantity: number;
    status: string;
    created_at: string | null;
  }[];
  recent_orders: {
    id: string;
    order_number: string;
    total_amount: string;
    currency: string;
    status: string;
    created_at: string | null;
  }[];
  metrics: {
    vehicle_listings_count: number;
    part_listings_count: number;
    orders_count: number;
  };
}

export interface AdminWorkshopItem {
  id: string;
  organisation_id: string | null;
  business_name: string;
  slug: string;
  description: string;
  contact_email: string;
  contact_phone: string;
  city: string;
  state_province: string;
  postal_code: string;
  country: string;
  bay_capacity: number;
  is_accepting_bookings: boolean;
  is_verified: boolean;
  is_tax_registered: boolean;
  can_collect_tax: boolean;
  default_tax_rate_percent: string;
  created_at: string | null;
  owner: {
    id: string;
    email: string;
    full_name: string;
    status: string;
  } | null;
  metrics: {
    services_count: number;
    bookings_count: number;
    work_orders_count: number;
  };
}

export interface AdminWorkshopDetailResponse {
  workshop: {
    id: string;
    business_name: string;
    slug: string;
    description: string;
    contact_email: string;
    contact_phone: string;
    address_line1: string;
    address_line2: string;
    city: string;
    state_province: string;
    postal_code: string;
    country: string;
    currency?: string;
    bay_capacity: number;
    is_accepting_bookings: boolean;
    is_verified: boolean;
    is_tax_registered: boolean;
    can_collect_tax: boolean;
    default_tax_rate_percent: string;
    created_at: string | null;
  };
  organisation: {
    id: string;
    name: string;
    slug: string;
    country: string;
    jurisdiction: string;
  } | null;
  owner: {
    id: string;
    email: string;
    full_name: string;
    status: string;
  } | null;
  services: {
    id: string;
    name: string;
    price: string;
    currency?: string;
    estimated_duration_minutes: number;
    is_active: boolean;
  }[];
  recent_bookings: {
    id: string;
    booking_number: string;
    customer_name: string;
    customer_email: string;
    status: string;
    scheduled_date: string | null;
    created_at: string | null;
  }[];
  recent_work_orders: {
    id: string;
    work_order_number: string;
    status: string;
    total_amount: string;
    currency?: string;
    created_at: string | null;
  }[];
  metrics: {
    services_count: number;
    bookings_count: number;
    work_orders_count: number;
  };
}

export interface AdminBuyerItem {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  full_name: string;
  phone_number: string;
  status: string;
  is_active: boolean;
  is_email_verified: boolean;
  date_joined: string | null;
  created_at: string | null;
  metrics: {
    orders_count: number;
    disputes_count: number;
  };
}

export interface AdminBuyerDetailResponse {
  buyer: {
    id: string;
    email: string;
    first_name: string;
    last_name: string;
    full_name: string;
    phone_number: string;
    status: string;
    is_active: boolean;
    is_email_verified: boolean;
    date_joined: string | null;
    created_at: string | null;
    roles: string[];
  };
  recent_orders: {
    id: string;
    order_number: string;
    total_amount: string;
    currency: string;
    status: string;
    created_at: string | null;
  }[];
  recent_disputes: {
    id: string;
    dispute_number: string;
    category: string;
    status: string;
    created_at: string | null;
  }[];
  metrics: {
    orders_count: number;
    disputes_count: number;
  };
}

export interface AdminOrderItem {
  id: string;
  order_number: string;
  order_type: "SPARE_PART" | "VEHICLE" | string;
  order_type_display: string;
  buyer: {
    id: string | null;
    email: string;
    full_name: string;
    phone_number?: string;
  };
  seller?: {
    id?: string | null;
    email: string;
    full_name: string;
  };
  total_amount: string;
  currency: string;
  status: string;
  fulfilment_status?: string;
  payment_status: string;
  payment_method?: string;
  item_count: number;
  items_preview: {
    id: string;
    title: string;
    brand?: string;
    part_number: string;
    model?: string;
    seller_email: string;
    seller_name?: string;
    quantity: number;
    unit_price: string;
    total_price: string;
  }[];
  created_at: string | null;
}

export interface PaginatedResponse<T> {
  count?: number;
  next?: string | null;
  previous?: string | null;
  results?: T[];
}

export async function fetchAllPages<T>(initialEndpoint: string, options: RequestOptions = {}): Promise<T[]> {
  let allItems: T[] = [];
  let currentEndpoint: string | null = initialEndpoint;

  while (currentEndpoint) {
    const res: T[] | PaginatedResponse<T> = await apiRequest<T[] | PaginatedResponse<T>>(currentEndpoint, options);
    if (Array.isArray(res)) {
      allItems = allItems.concat(res);
      break;
    }
    if (res && typeof res === "object" && Array.isArray(res.results)) {
      allItems = allItems.concat(res.results);
      currentEndpoint = res.next || null;
    } else {
      break;
    }
  }

  return allItems;
}

// ----------------------------------------------------------------------
// Specific API Endpoints & Interfaces
// ----------------------------------------------------------------------

export interface BackendOrganisationSummary {
  organisation_id: string;
  organisation_name: string;
  organisation_slug: string;
  organisation_type: string;
  country?: string;
  jurisdiction?: string;
  default_currency?: string;
  default_odometer_unit?: string;
  role: string;
  joined_at: string;
}

export interface BackendUserProfile {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  phone_number: string;
  full_name: string;
  status: "ACTIVE" | "PENDING" | "SUSPENDED" | "DEACTIVATED";
  roles: string[];
  active_role?: string;
  has_mfa_enabled?: boolean;
  mfa_mandatory_enforced?: boolean;
  mfa_recovery_codes_remaining?: number;
  staff_role?: { code: string; name: string; department?: string } | null;
  permissions?: string[];
  is_staff: boolean;
  is_superuser: boolean;
  organisations: BackendOrganisationSummary[];
  preferred_country?: string;
  preferred_currency?: string;
  ip_suggested_country?: string;
  date_joined: string;
  created_at: string;
  updated_at: string;
}

export interface LoginResponse {
  status: string;
  message: string;
  code?: string;
  active_role?: string;
  mfa_required?: boolean;
  mfa_enrollment_required?: boolean;
  pre_auth_token?: string;
  email?: string;
  tokens?: {
    access: string;
    refresh: string;
  };
  user?: BackendUserProfile;
  recovery_codes?: string[];
}

export interface LogoutResponse {
  status: string;
  message: string;
}

export interface RegisterPayload {
  email: string;
  password: string;
  first_name?: string;
  last_name?: string;
  phone_number?: string;
  roles?: string[];
}

export interface RegisterResponse {
  status: string;
  message: string;
  user: BackendUserProfile;
}

export interface BackendOrganisation {
  id: string;
  name: string;
  slug: string;
  type: "INDIVIDUAL" | "DEALER_GROUP" | "WORKSHOP" | "FLEET_OPERATOR" | "INTERNAL_OPS";
  country?: string;
  jurisdiction: string;
  created_by?: string;
  is_active: boolean;
  user_role: string | null;
  member_count: number;
  default_currency?: string;
  default_odometer_unit?: string;
  tax_scheme?: string;
  subdivision_name?: string | null;
  gst_state_code?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PaginatedOrganisations {
  count: number;
  next: string | null;
  previous: string | null;
  results: BackendOrganisation[];
}

export interface CreateOrganisationPayload {
  name: string;
  type?: "INDIVIDUAL" | "DEALER_GROUP" | "WORKSHOP" | "FLEET_OPERATOR" | "INTERNAL_OPS";
  country?: string;
  jurisdiction?: string;
}

export interface BackendOrganisationMember {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  role: "OWNER" | "ADMIN" | "MEMBER" | "TECHNICIAN" | "ANALYST";
  is_active: boolean;
  joined_at: string;
}

export interface AddMemberPayload {
  email: string;
  role: "ADMIN" | "MEMBER" | "TECHNICIAN" | "ANALYST";
}

export interface AddMemberResponse {
  status: string;
  message: string;
  member: BackendOrganisationMember;
}

export interface StaffInvitePayload {
  email: string;
  staff_role: "VERIFICATION_OFFICER" | "DISPUTE_MANAGER" | "FINANCE_OFFICER" | "SUPPORT_AGENT" | string;
  first_name?: string;
  last_name?: string;
  department?: string;
}

export interface StaffInviteResponse {
  status: string;
  message: string;
  email: string;
  staff_role: string;
  invite_token?: string | null;
}

export interface StaffRoleItem {
  id: string;
  code: string;
  name: string;
  description: string;
  permissions: string[];
}

export interface StaffMemberItem {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  full_name: string;
  phone_number: string;
  status: "ACTIVE" | "PENDING" | "SUSPENDED";
  is_active: boolean;
  is_staff: boolean;
  is_superuser: boolean;
  roles: string[];
  staff_role: {
    id: string;
    code: string;
    name: string;
    description: string;
    permissions: string[];
  } | null;
  department: string;
  has_mfa_enabled: boolean;
  totp_enrolled_at?: string | null;
  last_login: string | null;
  date_joined: string;
  created_at: string;
  pending_invite?: {
    id: string;
    created_at: string;
    expires_at: string;
    is_expired: boolean;
  } | null;
}

export interface StaffInvitationItem {
  id: string;
  user_id: string;
  email: string;
  first_name: string;
  last_name: string;
  staff_role: string;
  staff_role_name: string;
  department: string;
  status: "PENDING" | "ACCEPTED" | "EXPIRED" | "REVOKED";
  is_expired: boolean;
  is_consumed: boolean;
  created_at: string;
  expires_at: string;
  consumed_at: string | null;
}

export interface StaffMetrics {
  total_staff: number;
  active_staff: number;
  suspended_staff: number;
  pending_invitations: number;
  mfa_enrolled_count: number;
  mfa_adoption_percentage: number;
  role_distribution: Record<string, number>;
}

export interface ApprovalActorBrief {
  id: string;
  email: string;
  first_name: string;
  last_name: string;
  staff_role: string;
}

export interface ApprovalRequestItem {
  id: string;
  action_type: string;
  target_type: string;
  target_id: string;
  amount: string | null;
  currency: string;
  reason: string;
  payload: Record<string, unknown>;
  status: "PENDING" | "APPROVED" | "REJECTED" | "CANCELLED" | "EXECUTED";
  rejection_reason: string;
  notes: string;
  requested_at: string;
  reviewed_at: string | null;
  executed_at: string | null;
  execution_error: string;
  requester: ApprovalActorBrief;
  approver: ApprovalActorBrief | null;
  executed_by: ApprovalActorBrief | null;
  can_approve: boolean;
  can_execute: boolean;
  can_cancel: boolean;
  is_requester: boolean;
  created_at: string;
  updated_at: string;
}

export const api = {
  auth: {
    async login(email: string, password: string, code?: string): Promise<LoginResponse> {
      const data = await apiRequest<LoginResponse>("/auth/login/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify({ email, password, code }),
      });
      const isMfaChallenge = Boolean(
        data?.mfa_required ||
        data?.mfa_enrollment_required ||
        data?.status === "mfa_required" ||
        data?.status === "mfa_enrollment_required" ||
        data?.code === "MFA_REQUIRED" ||
        data?.code === "MFA_ENROLLMENT_REQUIRED" ||
        Boolean(data?.pre_auth_token)
      );
      // MFA challenge (login or enrollment). No tokens are stored here; they are only stored
      // after successful verification in verifyMfa().
      if (isMfaChallenge) {
        if (!data.pre_auth_token) {
          throw new ApiError("Two-factor authentication is required, but the server did not return a pre-authentication token.", 500);
        }
        return { ...data, mfa_required: true };
      }
      if (!data?.tokens?.access || !data?.tokens?.refresh) {
        throw new ApiError("Authentication failed: both access and refresh tokens are required.", 500);
      }
      tokenStorage.setTokens(data.tokens.access, data.tokens.refresh);
      return data;
    },

    async switchRole(role: string): Promise<{ status: string; message: string; active_role: string; tokens: { access: string; refresh: string } }> {
      // Send the current refresh token so the backend can blacklist it once the new pair is issued.
      const currentRefresh = tokenStorage.getRefreshToken();
      const data = await apiRequest<{ status: string; message: string; active_role: string; tokens: { access: string; refresh: string } }>("/auth/switch-role/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(currentRefresh ? { role, refresh: currentRefresh } : { role }),
      });
      if (data?.tokens?.access) {
        tokenStorage.setTokens(data.tokens.access, data.tokens.refresh);
      }
      return data;
    },

    async enrolMfa(
      param?: string | { pre_auth_token?: string; current_code?: string; password?: string }
    ): Promise<{ status: string; secret: string; qr_code_uri: string; rotation_pending?: boolean; message: string }> {
      const payload = typeof param === "string" ? { pre_auth_token: param } : param;
      const hasPreAuth = Boolean(payload?.pre_auth_token);
      return apiRequest<{ status: string; secret: string; qr_code_uri: string; rotation_pending?: boolean; message: string }>("/auth/mfa/enrol/", {
        method: "POST",
        requiresAuth: !hasPreAuth,
        body: payload ? JSON.stringify(payload) : undefined,
      });
    },

    async verifyMfa(
      codeOrPayload: string | { code?: string; recovery_code?: string; pre_auth_token?: string },
      pre_auth_token?: string
    ): Promise<LoginResponse> {
      const payload =
        typeof codeOrPayload === "string"
          ? { code: codeOrPayload, pre_auth_token }
          : codeOrPayload;
      const hasPreAuth = Boolean(payload.pre_auth_token);
      const data = await apiRequest<LoginResponse>("/auth/mfa/verify/", {
        method: "POST",
        requiresAuth: !hasPreAuth,
        body: JSON.stringify(payload),
      });
      if (data?.tokens?.access && data?.tokens?.refresh) {
        tokenStorage.setTokens(data.tokens.access, data.tokens.refresh);
      }
      return data;
    },

    async regenerateRecoveryCodes(payload: {
      code?: string;
      password?: string;
    }): Promise<{
      status: string;
      message: string;
      recovery_codes: string[];
      remaining_count: number;
      tokens?: { access: string; refresh: string };
      user?: BackendUserProfile;
    }> {
      const data = await apiRequest<{
        status: string;
        message: string;
        recovery_codes: string[];
        remaining_count: number;
        tokens?: { access: string; refresh: string };
        user?: BackendUserProfile;
      }>("/auth/mfa/recovery-codes/regenerate/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
      if (data?.tokens?.access && data?.tokens?.refresh) {
        tokenStorage.setTokens(data.tokens.access, data.tokens.refresh);
      }
      return data;
    },

    async staffSetPassword(payload: { token: string; new_password: string }): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>("/auth/staff/set-password/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },

    async register(payload: RegisterPayload): Promise<RegisterResponse> {
      return apiRequest<RegisterResponse>("/auth/register/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },

    async logout(): Promise<LogoutResponse> {
      const refreshToken = tokenStorage.getRefreshToken();
      try {
        if (refreshToken) {
          const res = await apiRequest<LogoutResponse>("/auth/logout/", {
            method: "POST",
            requiresAuth: true,
            body: JSON.stringify({ refresh: refreshToken }),
          });
          tokenStorage.clearTokens();
          return res;
        }
      } catch {
        // Even if logout request fails remotely, client credentials must be purged
      } finally {
        tokenStorage.clearTokens();
      }
      return { status: "success", message: "Logged out locally." };
    },

    async verifyEmail(token: string): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>("/auth/verify-email/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify({ token }),
      });
    },

    async resendVerification(email: string): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>("/auth/resend-verification/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify({ email }),
      });
    },

    async requestPasswordReset(email: string): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>("/auth/password-reset/request/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify({ email }),
      });
    },

    async confirmPasswordReset(payload: { token: string; new_password: string }): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>("/auth/password-reset/confirm/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },

    async acceptPartnerInvite(payload: {
      token: string;
      new_password?: string;
      current_password?: string;
      first_name?: string;
      last_name?: string;
    }): Promise<{ status: string; message: string; email: string; partner_id: string; partner_name: string }> {
      return apiRequest<{ status: string; message: string; email: string; partner_id: string; partner_name: string }>(
        "/auth/partner/accept-invite/",
        {
          method: "POST",
          requiresAuth: false,
          body: JSON.stringify(payload),
        }
      );
    },
  },

  admin: {
    async inviteStaff(payload: StaffInvitePayload): Promise<StaffInviteResponse> {
      return apiRequest<StaffInviteResponse>("/admin/staff/invite/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listStaff(params?: { search?: string; role?: string; status?: string; mfa?: boolean }): Promise<{ status: string; count: number; results: StaffMemberItem[] }> {
      const query = new URLSearchParams();
      if (params?.search) query.set("search", params.search);
      if (params?.role) query.set("role", params.role);
      if (params?.status) query.set("status", params.status);
      if (params?.mfa !== undefined) query.set("mfa", String(params.mfa));
      const qs = query.toString() ? `?${query.toString()}` : "";
      return apiRequest<{ status: string; count: number; results: StaffMemberItem[] }>(`/admin/staff/${qs}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getStaff(id: string): Promise<{ status: string; staff_member: StaffMemberItem }> {
      return apiRequest<{ status: string; staff_member: StaffMemberItem }>(`/admin/staff/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async updateStaff(id: string, payload: { staff_role?: string; department?: string; status?: string }): Promise<{ status: string; message: string; staff_member: StaffMemberItem }> {
      return apiRequest<{ status: string; message: string; staff_member: StaffMemberItem }>(`/admin/staff/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async resetStaffMfa(id: string, reason?: string): Promise<{ status: string; message: string; staff_member: StaffMemberItem }> {
      return apiRequest<{ status: string; message: string; staff_member: StaffMemberItem }>(`/admin/staff/${id}/mfa/reset/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(reason ? { reason } : {}),
      });
    },

    async listStaffRoles(): Promise<{ status: string; roles: StaffRoleItem[] }> {
      return apiRequest<{ status: string; roles: StaffRoleItem[] }>("/admin/staff/roles/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getStaffMetrics(): Promise<{ status: string; metrics: StaffMetrics }> {
      return apiRequest<{ status: string; metrics: StaffMetrics }>("/admin/staff/metrics/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async listInvitations(params?: { search?: string; status?: string }): Promise<{ status: string; count: number; results: StaffInvitationItem[] }> {
      const query = new URLSearchParams();
      if (params?.search) query.set("search", params.search);
      if (params?.status) query.set("status", params.status);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return apiRequest<{ status: string; count: number; results: StaffInvitationItem[] }>(`/admin/staff/invitations/${qs}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async resendInvitation(id: string): Promise<{ status: string; message: string; email: string; invite_token?: string }> {
      return apiRequest<{ status: string; message: string; email: string; invite_token?: string }>(`/admin/staff/invitations/${id}/resend/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async revokeInvitation(id: string): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>(`/admin/staff/invitations/${id}/revoke/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    overview: {
      async getMetrics(): Promise<AdminOverviewResponse> {
        return apiRequest<AdminOverviewResponse>("/admin/overview/metrics/", {
          method: "GET",
          requiresAuth: true,
        });
      },
    },

    sellers: {
      async list(params?: {
        page?: number;
        page_size?: number;
        q?: string;
        verification_status?: string;
        status?: string;
        ordering?: string;
      }): Promise<AdminPaginatedResponse<AdminSellerItem>> {
        const query = new URLSearchParams();
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        if (params?.q) query.set("q", params.q);
        if (params?.verification_status && params.verification_status !== "ALL") query.set("verification_status", params.verification_status);
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.ordering) query.set("ordering", params.ordering);
        const qs = query.toString() ? `?${query.toString()}` : "";
        return apiRequest<AdminPaginatedResponse<AdminSellerItem>>(`/admin/sellers/${qs}`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async get(id: string): Promise<AdminSellerDetailResponse> {
        return apiRequest<AdminSellerDetailResponse>(`/admin/sellers/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async updateStatus(id: string, payload: { action: "SUSPEND" | "REACTIVATE"; reason?: string }): Promise<{
        status: string;
        message: string;
        account_status: string;
        is_active: boolean;
      }> {
        return apiRequest(`/admin/sellers/${id}/status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
    },

    workshops: {
      async list(params?: {
        page?: number;
        page_size?: number;
        q?: string;
        is_verified?: string | boolean;
        is_accepting_bookings?: string | boolean;
        ordering?: string;
      }): Promise<AdminPaginatedResponse<AdminWorkshopItem>> {
        const query = new URLSearchParams();
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        if (params?.q) query.set("q", params.q);
        if (params?.is_verified !== undefined && params.is_verified !== "" && params.is_verified !== "ALL") {
          query.set("is_verified", String(params.is_verified));
        }
        if (params?.is_accepting_bookings !== undefined && params.is_accepting_bookings !== "" && params.is_accepting_bookings !== "ALL") {
          query.set("is_accepting_bookings", String(params.is_accepting_bookings));
        }
        if (params?.ordering) query.set("ordering", params.ordering);
        const qs = query.toString() ? `?${query.toString()}` : "";
        return apiRequest<AdminPaginatedResponse<AdminWorkshopItem>>(`/admin/workshops/${qs}`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async get(id: string): Promise<AdminWorkshopDetailResponse> {
        return apiRequest<AdminWorkshopDetailResponse>(`/admin/workshops/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async updateStatus(id: string, payload: { action: "VERIFY" | "UNVERIFY" | "SUSPEND" | "REACTIVATE"; reason?: string }): Promise<{
        status: string;
        message: string;
        is_verified: boolean;
        is_accepting_bookings: boolean;
      }> {
        return apiRequest(`/admin/workshops/${id}/status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
    },

    buyers: {
      async list(params?: {
        page?: number;
        page_size?: number;
        q?: string;
        status?: string;
        is_email_verified?: string | boolean;
        ordering?: string;
      }): Promise<AdminPaginatedResponse<AdminBuyerItem>> {
        const query = new URLSearchParams();
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        if (params?.q) query.set("q", params.q);
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.is_email_verified !== undefined && params.is_email_verified !== "" && params.is_email_verified !== "ALL") {
          query.set("is_email_verified", String(params.is_email_verified));
        }
        if (params?.ordering) query.set("ordering", params.ordering);
        const qs = query.toString() ? `?${query.toString()}` : "";
        return apiRequest<AdminPaginatedResponse<AdminBuyerItem>>(`/admin/buyers/${qs}`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async get(id: string): Promise<AdminBuyerDetailResponse> {
        return apiRequest<AdminBuyerDetailResponse>(`/admin/buyers/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async updateStatus(id: string, payload: { action: "SUSPEND" | "REACTIVATE"; reason?: string }): Promise<{
        status: string;
        message: string;
        account_status: string;
        is_active: boolean;
      }> {
        return apiRequest(`/admin/buyers/${id}/status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
    },

    orders: {
      async list(params?: {
        page?: number;
        page_size?: number;
        q?: string;
        status?: string;
        order_type?: string;
        ordering?: string;
      }): Promise<AdminPaginatedResponse<AdminOrderItem>> {
        const query = new URLSearchParams();
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        if (params?.q) query.set("q", params.q);
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.order_type && params.order_type !== "ALL") query.set("order_type", params.order_type);
        if (params?.ordering) query.set("ordering", params.ordering);
        const qs = query.toString() ? `?${query.toString()}` : "";
        return apiRequest<AdminPaginatedResponse<AdminOrderItem>>(`/admin/orders/${qs}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
    },
  },

  approvals: {
    async list(params?: { status?: string; action_type?: string; search?: string }): Promise<{ status: string; count: number; results: ApprovalRequestItem[] }> {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      if (params?.action_type) query.set("action_type", params.action_type);
      if (params?.search) query.set("search", params.search);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return apiRequest<{ status: string; count: number; results: ApprovalRequestItem[] }>(`/admin/approvals/${qs}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async get(id: string): Promise<{ status: string; approval_request: ApprovalRequestItem }> {
      return apiRequest<{ status: string; approval_request: ApprovalRequestItem }>(`/admin/approvals/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async approve(id: string, notes?: string): Promise<{ status: string; message: string; approval_request: ApprovalRequestItem }> {
      return apiRequest<{ status: string; message: string; approval_request: ApprovalRequestItem }>(`/admin/approvals/${id}/approve/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ notes: notes || "" }),
      });
    },

    async reject(id: string, reason: string, notes?: string): Promise<{ status: string; message: string; approval_request: ApprovalRequestItem }> {
      return apiRequest<{ status: string; message: string; approval_request: ApprovalRequestItem }>(`/admin/approvals/${id}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason, notes: notes || "" }),
      });
    },

    async cancel(id: string, notes?: string): Promise<{ status: string; message: string; approval_request: ApprovalRequestItem }> {
      return apiRequest<{ status: string; message: string; approval_request: ApprovalRequestItem }>(`/admin/approvals/${id}/cancel/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ notes: notes || "" }),
      });
    },

    async execute(id: string): Promise<{ status: string; message: string; approval_request: ApprovalRequestItem }> {
      return apiRequest<{ status: string; message: string; approval_request: ApprovalRequestItem }>(`/admin/approvals/${id}/execute/`, {
        method: "POST",
        requiresAuth: true,
      });
    },
  },

  users: {
    async getMe(): Promise<BackendUserProfile> {
      return apiRequest<BackendUserProfile>("/users/me/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async updateMe(payload: {
      first_name?: string;
      last_name?: string;
      phone_number?: string;
      preferred_country?: string;
      preferred_currency?: string;
    }): Promise<BackendUserProfile> {
      return apiRequest<BackendUserProfile>("/users/me/", {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    addresses: {
      async list(): Promise<DeliveryAddress[]> {
        return apiRequest<DeliveryAddress[]>("/users/addresses/", {
          method: "GET",
          requiresAuth: true,
        });
      },

      async create(payload: CreateDeliveryAddressPayload): Promise<DeliveryAddress> {
        return apiRequest<DeliveryAddress>("/users/addresses/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },

      async update(id: string, payload: UpdateDeliveryAddressPayload): Promise<DeliveryAddress> {
        return apiRequest<DeliveryAddress>(`/users/addresses/${id}/`, {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },

      async remove(id: string): Promise<void> {
        await apiRequest<void>(`/users/addresses/${id}/`, {
          method: "DELETE",
          requiresAuth: true,
        });
      },

      async setDefault(id: string): Promise<DeliveryAddress> {
        return apiRequest<DeliveryAddress>(`/users/addresses/${id}/set-default/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({}),
        });
      },
    },
  },

  organisations: {
    async list(): Promise<PaginatedOrganisations> {
      return apiRequest<PaginatedOrganisations>("/organisations/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async create(payload: CreateOrganisationPayload): Promise<BackendOrganisation> {
      return apiRequest<BackendOrganisation>("/organisations/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async get(id: string): Promise<BackendOrganisation> {
      return apiRequest<BackendOrganisation>(`/organisations/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getMembers(orgId: string): Promise<BackendOrganisationMember[]> {
      return apiRequest<BackendOrganisationMember[]>(`/organisations/${orgId}/members/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async addMember(orgId: string, payload: AddMemberPayload): Promise<AddMemberResponse> {
      return apiRequest<AddMemberResponse>(`/organisations/${orgId}/members/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },
  },

  // Phase 2: Seller Onboarding & Verification
  seller: {
    async getMyApplication(): Promise<SellerApplication | null> {
      const res = await apiRequest<{ status: string; application?: SellerApplication | null } | SellerApplication>("/seller/application/", {
        method: "GET",
        requiresAuth: true,
      });
      if (res && typeof res === "object") {
        if ("application" in res) {
          return res.application || null;
        }
        if ("id" in res) {
          return res as SellerApplication;
        }
      }
      return null;
    },

    async saveDraft(payload: SellerApplicationCreateUpdatePayload): Promise<SellerApplication> {
      const res = await apiRequest<{ status: string; application?: SellerApplication } | SellerApplication>("/seller/application/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
      if (res && typeof res === "object" && "application" in res && res.application) {
        return res.application;
      }
      return res as SellerApplication;
    },

    async submit(): Promise<{ message: string; application: SellerApplication }> {
      return apiRequest<{ message: string; application: SellerApplication }>("/seller/application/submit/", {
        method: "POST",
        requiresAuth: true,
      });
    },

    async listAdminApplications(statusFilter?: string): Promise<SellerApplication[]> {
      const q = statusFilter ? `?status=${encodeURIComponent(statusFilter)}` : "";
      const res = await apiRequest<SellerApplication[] | { results: SellerApplication[] }>(
        `/admin/seller-applications/${q}`,
        {
          method: "GET",
          requiresAuth: true,
        }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getAdminApplication(id: string): Promise<SellerApplication> {
      return apiRequest<SellerApplication>(`/admin/seller-applications/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async reviewApplication(
      id: string,
      payload: {
        action: "APPROVE" | "REJECT" | "approve" | "reject";
        reason?: string;
        rejection_reason?: string;
        admin_notes?: string;
      }
    ): Promise<SellerApplication> {
      const normalizedAction = payload.action.toUpperCase() as "APPROVE" | "REJECT";
      const reasonText = payload.reason || payload.rejection_reason || "";
      const res = await apiRequest<{ status: string; message: string; application: SellerApplication } | SellerApplication>(
        `/admin/seller-applications/${id}/review/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({
            action: normalizedAction,
            reason: reasonText,
            rejection_reason: reasonText,
            admin_notes: payload.admin_notes,
          }),
        }
      );
      if (res && typeof res === "object" && "application" in res && res.application) {
        return res.application;
      }
      return res as SellerApplication;
    },
  },

  // Phase 2: Vehicle & Parts Catalogue
  catalogue: {
    async getMakes(): Promise<VehicleMake[]> {
      return fetchAllPages<VehicleMake>("/catalogue/makes/", {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getModels(makeId?: string): Promise<VehicleModel[]> {
      const q = makeId ? `?make=${encodeURIComponent(makeId)}` : "";
      return fetchAllPages<VehicleModel>(`/catalogue/models/${q}`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getVariants(modelId?: string): Promise<VehicleVariant[]> {
      const q = modelId ? `?model=${encodeURIComponent(modelId)}` : "";
      return fetchAllPages<VehicleVariant>(`/catalogue/variants/${q}`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getCategories(): Promise<PartCategory[]> {
      return fetchAllPages<PartCategory>("/catalogue/categories/", {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getParts(params?: { category?: string; brand?: string; search?: string }): Promise<PartSummary[]> {
      const query = new URLSearchParams();
      if (params?.category) query.append("category", params.category);
      if (params?.brand) query.append("brand", params.brand);
      if (params?.search) query.append("search", params.search);
      const qs = query.toString() ? `?${query.toString()}` : "";
      return fetchAllPages<PartSummary>(`/catalogue/parts/${qs}`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getPart(id: string): Promise<PartDetail> {
      return apiRequest<PartDetail>(`/catalogue/parts/${id}/`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getPartCompatibilities(partId: string): Promise<PartCompatibilityItem[]> {
      return fetchAllPages<PartCompatibilityItem>(
        `/catalogue/parts/${partId}/compatibilities/`,
        {
          method: "GET",
          requiresAuth: false,
        }
      );
    },

    async evaluateFitment(partId: string, variantId: string): Promise<FitmentEvaluation> {
      return apiRequest<FitmentEvaluation>("/catalogue/fitment/", {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify({ part_id: partId, variant_id: variantId }),
      });
    },

    async listMakes(): Promise<VehicleMake[]> {
      return this.getMakes();
    },

    async listModels(makeId?: string): Promise<VehicleModel[]> {
      return this.getModels(makeId);
    },

    async listVariants(modelId?: string): Promise<VehicleVariant[]> {
      return this.getVariants(modelId);
    },

    async listApplications(status?: string): Promise<VehicleCatalogueApplication[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<VehicleCatalogueApplication[] | { results: VehicleCatalogueApplication[] }>(
        `/catalogue/applications/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async submitApplication(payload: CreateVehicleCatalogueApplicationPayload): Promise<VehicleCatalogueApplication> {
      return apiRequest<VehicleCatalogueApplication>("/catalogue/applications/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getApplication(id: string): Promise<VehicleCatalogueApplication> {
      return apiRequest<VehicleCatalogueApplication>(`/catalogue/applications/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async reviewApplication(
      id: string,
      payload: ReviewCatalogueApplicationPayload
    ): Promise<{ status: string; message: string; application: VehicleCatalogueApplication }> {
      return apiRequest<{ status: string; message: string; application: VehicleCatalogueApplication }>(
        `/catalogue/applications/${id}/review/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async listPhotoProposals(status?: string): Promise<CataloguePhotoProposal[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<CataloguePhotoProposal[] | { results: CataloguePhotoProposal[] }>(
        `/catalogue/photo-proposals/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async submitPhotoProposal(payload: CreateCataloguePhotoProposalPayload): Promise<CataloguePhotoProposal> {
      return apiRequest<CataloguePhotoProposal>("/catalogue/photo-proposals/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async reviewPhotoProposal(
      id: string,
      payload: ReviewCataloguePhotoProposalPayload
    ): Promise<{ status: string; message: string; proposal: CataloguePhotoProposal }> {
      return apiRequest<{ status: string; message: string; proposal: CataloguePhotoProposal }>(
        `/catalogue/photo-proposals/${id}/review/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },
  },

  // Phase 2: Personal Vehicle Garage
  garage: {
    async listVehicles(): Promise<GarageVehicle[]> {
      const res = await apiRequest<GarageVehicle[] | { results: GarageVehicle[] }>("/garage/vehicles/", {
        method: "GET",
        requiresAuth: true,
      });
      return Array.isArray(res) ? res : res.results || [];
    },

    async getVehicle(id: string): Promise<GarageVehicle> {
      return apiRequest<GarageVehicle>(`/garage/vehicles/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async addVehicle(payload: AddGarageVehiclePayload): Promise<GarageVehicle> {
      return apiRequest<GarageVehicle>("/garage/vehicles/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async updateVehicle(id: string, payload: Partial<AddGarageVehiclePayload>): Promise<GarageVehicle> {
      return apiRequest<GarageVehicle>(`/garage/vehicles/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async setPrimary(id: string): Promise<GarageVehicle> {
      return apiRequest<GarageVehicle>(`/garage/vehicles/${id}/set-primary/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async archiveVehicle(id: string): Promise<void> {
      return apiRequest<void>(`/garage/vehicles/${id}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async deleteVehicle(id: string): Promise<void> {
      return this.archiveVehicle(id);
    },

    async listServiceRecords(vehicleId: string): Promise<VehicleServiceRecord[]> {
      const res = await apiRequest<VehicleServiceRecord[] | { results: VehicleServiceRecord[] }>(`/garage/vehicles/${vehicleId}/service-history/`, {
        method: "GET",
        requiresAuth: true,
      });
      return Array.isArray(res) ? res : res.results || [];
    },

    async getServiceRecord(id: string): Promise<VehicleServiceRecord> {
      return apiRequest<VehicleServiceRecord>(`/garage/service-history/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createServiceRecord(vehicleId: string, payload: CreateServiceRecordPayload): Promise<VehicleServiceRecord> {
      return apiRequest<VehicleServiceRecord>(`/garage/vehicles/${vehicleId}/service-history/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async updateServiceRecord(id: string, payload: UpdateServiceRecordPayload): Promise<VehicleServiceRecord> {
      return apiRequest<VehicleServiceRecord>(`/garage/service-history/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async deleteServiceRecord(id: string): Promise<void> {
      return apiRequest<void>(`/garage/service-history/${id}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async downloadVehiclePassportPdf(vehicleId: string): Promise<Blob> {
      return apiRequestBlob(`/garage/vehicles/${vehicleId}/passport/pdf/`, {
        method: "GET",
        requiresAuth: true,
      });
    },
  },

  // Marketplace: Vehicles & Spare Parts Submissions, Approvals & Public Browse
  marketplace: {
    // Buyer Public Browse
    async browseVehicles(params?: Record<string, string>): Promise<MarketplaceVehicleListing[]> {
      const qs = params ? `?${new URLSearchParams(params).toString()}` : "";
      const res = await apiRequest<MarketplaceVehicleListing[] | { results: MarketplaceVehicleListing[] }>(
        `/marketplace/browse/vehicles/${qs}`,
        { method: "GET", requiresAuth: false }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getVehicle(id: string, params?: { presentment_country?: string }): Promise<MarketplaceVehicleListing> {
      const qs = params?.presentment_country
        ? `?presentment_country=${encodeURIComponent(params.presentment_country)}`
        : "";
      return apiRequest<MarketplaceVehicleListing>(`/marketplace/browse/vehicles/${id}/${qs}`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    // Buyer Saved Favourites
    async listFavourites(params?: { presentment_country?: string }): Promise<BuyerFavouriteVehicle[]> {
      const qs = params?.presentment_country
        ? `?presentment_country=${encodeURIComponent(params.presentment_country)}`
        : "";
      const res = await apiRequest<BuyerFavouriteVehicle[] | { results: BuyerFavouriteVehicle[] }>(
        `/marketplace/favourites/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async addFavourite(vehicleId: string): Promise<BuyerFavouriteVehicle> {
      return apiRequest<BuyerFavouriteVehicle>("/marketplace/favourites/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ vehicle_id: vehicleId }),
      });
    },

    async removeFavourite(idOrVehicleId: string): Promise<void> {
      return apiRequest<void>(`/marketplace/favourites/${idOrVehicleId}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    // Buyer Saved Part Favourites
    async listPartFavourites(params?: { presentment_country?: string }): Promise<BuyerFavouritePart[]> {
      const qs = params?.presentment_country
        ? `?presentment_country=${encodeURIComponent(params.presentment_country)}`
        : "";
      const res = await apiRequest<BuyerFavouritePart[] | { results: BuyerFavouritePart[] }>(
        `/marketplace/favourites/parts/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async addPartFavourite(partId: string): Promise<BuyerFavouritePart> {
      return apiRequest<BuyerFavouritePart>("/marketplace/favourites/parts/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ part_id: partId }),
      });
    },

    async removePartFavourite(idOrPartId: string): Promise<void> {
      return apiRequest<void>(`/marketplace/favourites/parts/${idOrPartId}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },


    async browsePartsPaginated(params?: BrowsePartsParams): Promise<PaginatedPartListResponse> {
      const cleanParams: Record<string, string> = {};
      if (params) {
        for (const [k, v] of Object.entries(params)) {
          if (v !== undefined && v !== null && v !== "") {
            cleanParams[k] = String(v);
          }
        }
      }
      const qs = Object.keys(cleanParams).length > 0 ? `?${new URLSearchParams(cleanParams).toString()}` : "";
      const res = await apiRequest<PaginatedPartListResponse>(
        `/marketplace/browse/parts/${qs}`,
        { method: "GET", requiresAuth: Boolean(cleanParams.fits_vehicle) }
      );
      return res;
    },

    async browseParts(params?: BrowsePartsParams): Promise<MarketplacePartListing[]> {
      const res = await this.browsePartsPaginated(params);
      return res.results || [];
    },

    async getPart(id: string, params?: Record<string, string>): Promise<MarketplacePartListing> {
      const qs = params ? `?${new URLSearchParams(params).toString()}` : "";
      return apiRequest<MarketplacePartListing>(`/marketplace/browse/parts/${id}/${qs}`, {
        method: "GET",
        requiresAuth: Boolean(params?.fits_vehicle),
      });
    },

    // Real Image Upload Management (Files from Seller's Computer)
    async uploadImage(
      file: File,
      options?: { listingType?: "vehicle" | "part" | "catalogue"; listingId?: string }
    ): Promise<UploadedImageResponse> {
      const formData = new FormData();
      formData.append("file", file);
      if (options?.listingType) formData.append("listing_type", options.listingType);
      if (options?.listingId) formData.append("listing_id", options.listingId);

      return apiRequest<UploadedImageResponse>("/marketplace/upload-image/", {
        method: "POST",
        requiresAuth: true,
        body: formData,
      });
    },

    async uploadMultipleImages(
      files: File[],
      options?: { listingType?: "vehicle" | "part" | "catalogue"; listingId?: string }
    ): Promise<{ status: string; count?: number; images: UploadedImageResponse[] }> {
      const formData = new FormData();
      files.forEach((f) => formData.append("files", f));
      if (options?.listingType) formData.append("listing_type", options.listingType);
      if (options?.listingId) formData.append("listing_id", options.listingId);

      return apiRequest<{ status: string; count?: number; images: UploadedImageResponse[] }>("/marketplace/upload-image/", {
        method: "POST",
        requiresAuth: true,
        body: formData,
      });
    },

    async deleteUploadedImage(url: string): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>("/marketplace/upload-image/", {
        method: "DELETE",
        requiresAuth: true,
        body: JSON.stringify({ url }),
      });
    },

    // Seller Inventory Management
    async listMyVehicles(status?: string): Promise<MarketplaceVehicleListing[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<MarketplaceVehicleListing[] | { results: MarketplaceVehicleListing[] }>(
        `/marketplace/vehicles/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async createVehicle(payload: CreateVehicleListingPayload): Promise<MarketplaceVehicleListing> {
      return apiRequest<MarketplaceVehicleListing>("/marketplace/vehicles/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async updateVehicle(id: string, payload: Partial<CreateVehicleListingPayload>): Promise<MarketplaceVehicleListing> {
      return apiRequest<MarketplaceVehicleListing>(`/marketplace/vehicles/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async submitVehicle(id: string): Promise<MarketplaceVehicleListing> {
      const res = await apiRequest<{ listing: MarketplaceVehicleListing }>(
        `/marketplace/vehicles/${id}/submit/`,
        { method: "POST", requiresAuth: true }
      );
      return res.listing;
    },

    async resubmitVehicle(id: string): Promise<MarketplaceVehicleListing> {
      const res = await apiRequest<{ listing: MarketplaceVehicleListing }>(
        `/marketplace/vehicles/${id}/resubmit/`,
        { method: "POST", requiresAuth: true }
      );
      return res.listing;
    },

    // Direct Buyer-Seller Enquiries
    async enquireVehicle(listingId: string, payload: CreateVehicleEnquiryPayload): Promise<VehicleEnquiry> {
      return apiRequest<VehicleEnquiry>(`/marketplace/vehicles/${listingId}/enquire/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listSellerEnquiries(params?: { status?: string; listing_id?: string }): Promise<VehicleEnquiry[]> {
      const searchParams = new URLSearchParams();
      if (params?.status && params.status !== "ALL") searchParams.set("status", params.status);
      if (params?.listing_id) searchParams.set("listing_id", params.listing_id);
      const qs = searchParams.toString() ? `?${searchParams.toString()}` : "";
      const res = await apiRequest<VehicleEnquiry[] | { results: VehicleEnquiry[] }>(
        `/marketplace/seller/enquiries/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async updateSellerEnquiry(id: string, payload: UpdateVehicleEnquiryPayload): Promise<VehicleEnquiry> {
      return apiRequest<VehicleEnquiry>(`/marketplace/seller/enquiries/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listBuyerEnquiries(): Promise<VehicleEnquiry[]> {
      const res = await apiRequest<VehicleEnquiry[] | { results: VehicleEnquiry[] }>(
        `/marketplace/buyer/enquiries/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    // Vehicle Purchase Offers (Buyer)
    async submitVehicleOffer(
      listingId: string,
      payload: { offered_price: number | string; handover_preference?: string; notes?: string }
    ): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/vehicles/${listingId}/offers/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listBuyerVehicleOffers(params?: { status?: string; listing_id?: string }): Promise<VehiclePurchaseOffer[]> {
      const sp = new URLSearchParams();
      if (params?.status && params.status !== "ALL") sp.set("status", params.status);
      if (params?.listing_id) sp.set("listing_id", params.listing_id);
      const qs = sp.toString() ? `?${sp.toString()}` : "";
      const res = await apiRequest<VehiclePurchaseOffer[] | { results: VehiclePurchaseOffer[] }>(
        `/marketplace/buyer/vehicle-offers/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getBuyerVehicleOfferDetail(offerId: string): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/buyer/vehicle-offers/${offerId}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async acceptBuyerVehicleOffer(
      offerId: string,
      payload?: { handover_address?: Record<string, unknown> }
    ): Promise<VehicleOrder> {
      return apiRequest<VehicleOrder>(`/marketplace/buyer/vehicle-offers/${offerId}/accept/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload || {}),
      });
    },

    async rejectBuyerVehicleOffer(offerId: string, reason?: string): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/buyer/vehicle-offers/${offerId}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason: reason || "" }),
      });
    },

    async counterBuyerVehicleOffer(
      offerId: string,
      payload: { counter_price: number | string; handover_preference?: string; notes?: string }
    ): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/buyer/vehicle-offers/${offerId}/counter/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async withdrawBuyerVehicleOffer(offerId: string, reason?: string): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/buyer/vehicle-offers/${offerId}/withdraw/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason: reason || "" }),
      });
    },

    async listBuyerVehicleOrders(params?: { status?: string }): Promise<VehicleOrder[]> {
      const sp = new URLSearchParams();
      if (params?.status && params.status !== "ALL") sp.set("status", params.status);
      const qs = sp.toString() ? `?${sp.toString()}` : "";
      const res = await apiRequest<VehicleOrder[] | { results: VehicleOrder[] }>(
        `/marketplace/buyer/vehicle-orders/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getBuyerVehicleOrderDetail(orderId: string): Promise<VehicleOrder> {
      return apiRequest<VehicleOrder>(`/marketplace/buyer/vehicle-orders/${orderId}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async reportBuyerVehicleOrderPayment(
      orderId: string,
      payload: {
        amount_paid: string | number;
        currency: string;
        payment_reference: string;
        paid_at: string;
        payment_notes?: string;
      }
    ): Promise<VehiclePaymentReport> {
      return apiRequest<VehiclePaymentReport>(
        `/marketplace/buyer/vehicle-orders/${orderId}/report-payment/`,
        {
          method: "POST",
          body: JSON.stringify(payload),
          requiresAuth: true,
        }
      );
    },

    async getBuyerVehicleOrderPaymentReports(
      orderId: string
    ): Promise<VehiclePaymentReport[]> {
      const res = await apiRequest<VehiclePaymentReport[] | { results: VehiclePaymentReport[] }>(
        `/marketplace/buyer/vehicle-orders/${orderId}/payment-reports/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    // Vehicle Purchase Offers (Seller)
    async listSellerVehicleOffers(params?: { status?: string; listing_id?: string }): Promise<VehiclePurchaseOffer[]> {
      const sp = new URLSearchParams();
      if (params?.status && params.status !== "ALL") sp.set("status", params.status);
      if (params?.listing_id) sp.set("listing_id", params.listing_id);
      const qs = sp.toString() ? `?${sp.toString()}` : "";
      const res = await apiRequest<VehiclePurchaseOffer[] | { results: VehiclePurchaseOffer[] }>(
        `/marketplace/seller/vehicle-offers/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getSellerVehicleOfferDetail(offerId: string): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/seller/vehicle-offers/${offerId}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async acceptSellerVehicleOffer(offerId: string): Promise<VehicleOrder> {
      return apiRequest<VehicleOrder>(`/marketplace/seller/vehicle-offers/${offerId}/accept/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async rejectSellerVehicleOffer(offerId: string, reason?: string): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/seller/vehicle-offers/${offerId}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason: reason || "" }),
      });
    },

    async counterSellerVehicleOffer(
      offerId: string,
      payload: { counter_price: number | string; handover_preference?: string; notes?: string }
    ): Promise<VehiclePurchaseOffer> {
      return apiRequest<VehiclePurchaseOffer>(`/marketplace/seller/vehicle-offers/${offerId}/counter/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listSellerVehicleOrders(params?: { status?: string }): Promise<VehicleOrder[]> {
      const sp = new URLSearchParams();
      if (params?.status && params.status !== "ALL") sp.set("status", params.status);
      const qs = sp.toString() ? `?${sp.toString()}` : "";
      const res = await apiRequest<VehicleOrder[] | { results: VehicleOrder[] }>(
        `/marketplace/seller/vehicle-orders/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getSellerVehicleOrderDetail(orderId: string): Promise<VehicleOrder> {
      return apiRequest<VehicleOrder>(`/marketplace/seller/vehicle-orders/${orderId}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getSellerVehicleOrderPaymentReports(
      orderId: string
    ): Promise<VehiclePaymentReport[]> {
      const res = await apiRequest<VehiclePaymentReport[] | { results: VehiclePaymentReport[] }>(
        `/marketplace/seller/vehicle-orders/${orderId}/payment-reports/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async confirmSellerVehicleOrderPayment(
      orderId: string,
      payload?: { notes?: string }
    ): Promise<VehiclePaymentReport> {
      return apiRequest<VehiclePaymentReport>(
        `/marketplace/seller/vehicle-orders/${orderId}/confirm-payment/`,
        {
          method: "POST",
          body: JSON.stringify(payload || {}),
          requiresAuth: true,
        }
      );
    },

    async rejectSellerVehicleOrderPayment(
      orderId: string,
      payload: { reason: string }
    ): Promise<VehiclePaymentReport> {
      return apiRequest<VehiclePaymentReport>(
        `/marketplace/seller/vehicle-orders/${orderId}/reject-payment/`,
        {
          method: "POST",
          body: JSON.stringify(payload),
          requiresAuth: true,
        }
      );
    },

    async flagSellerVehicleOrderPayment(
      orderId: string,
      payload: { reason: string }
    ): Promise<VehiclePaymentReport> {
      return apiRequest<VehiclePaymentReport>(
        `/marketplace/seller/vehicle-orders/${orderId}/flag-payment/`,
        {
          method: "POST",
          body: JSON.stringify(payload),
          requiresAuth: true,
        }
      );
    },

    // Vehicle Order Documents (Phase 3)
    async getVehicleOrderDocuments(orderId: string): Promise<VehicleOrderDocumentsResponse> {
      return apiRequest<VehicleOrderDocumentsResponse>(
        `/marketplace/vehicle-orders/${orderId}/documents/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async uploadVehicleOrderDocument(
      orderId: string,
      formData: FormData
    ): Promise<VehiclePurchaseDocument> {
      return apiRequest<VehiclePurchaseDocument>(
        `/marketplace/vehicle-orders/${orderId}/documents/upload/`,
        {
          method: "POST",
          body: formData,
          requiresAuth: true,
        }
      );
    },

    async verifyVehicleOrderDocument(
      orderId: string,
      docId: string,
      payload: { action: "APPROVE" | "REJECT"; rejection_reason?: string; notes?: string }
    ): Promise<VehiclePurchaseDocument> {
      return apiRequest<VehiclePurchaseDocument>(
        `/marketplace/vehicle-orders/${orderId}/documents/${docId}/verify/`,
        {
          method: "POST",
          body: JSON.stringify(payload),
          requiresAuth: true,
        }
      );
    },

    async downloadVehicleOrderDocument(
      orderId: string,
      docId: string
    ): Promise<Blob> {
      return apiRequestBlob(
        `/marketplace/vehicle-orders/${orderId}/documents/${docId}/download/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async listMyParts(status?: string): Promise<MarketplacePartListing[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<MarketplacePartListing[] | { results: MarketplacePartListing[] }>(
        `/marketplace/parts/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async createPart(payload: CreatePartListingPayload): Promise<MarketplacePartListing> {
      return apiRequest<MarketplacePartListing>("/marketplace/parts/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async updatePart(id: string, payload: Partial<CreatePartListingPayload>): Promise<MarketplacePartListing> {
      return apiRequest<MarketplacePartListing>(`/marketplace/parts/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async submitPart(id: string): Promise<MarketplacePartListing> {
      const res = await apiRequest<{ listing: MarketplacePartListing }>(
        `/marketplace/parts/${id}/submit/`,
        { method: "POST", requiresAuth: true }
      );
      return res.listing;
    },

    async resubmitPart(id: string): Promise<MarketplacePartListing> {
      const res = await apiRequest<{ listing: MarketplacePartListing }>(
        `/marketplace/parts/${id}/resubmit/`,
        { method: "POST", requiresAuth: true }
      );
      return res.listing;
    },

    async adjustPartStock(id: string, payload: StockAdjustmentPayload): Promise<StockAdjustmentResponse> {
      return apiRequest<StockAdjustmentResponse>(`/marketplace/parts/${id}/stock/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getPartStockHistory(id: string): Promise<StockMovement[]> {
      const res = await apiRequest<StockMovement[] | { results: StockMovement[] }>(
        `/marketplace/parts/${id}/stock-history/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getPartPriceHistory(id: string): Promise<PriceChange[]> {
      const res = await apiRequest<PriceChange[] | { results: PriceChange[] }>(
        `/marketplace/parts/${id}/price-history/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getCataloguePartOffers(
      cataloguePartId: string,
      params?: { presentment_country?: string }
    ): Promise<CataloguePartOffer[]> {
      const qs = params?.presentment_country
        ? `?presentment_country=${encodeURIComponent(params.presentment_country)}`
        : "";
      const res = await apiRequest<CataloguePartOffer[] | { results: CataloguePartOffer[] }>(
        `/marketplace/browse/parts/catalogue/${cataloguePartId}/offers/${qs}`,
        { method: "GET", requiresAuth: false }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async listLowStockParts(status?: string): Promise<MarketplacePartListing[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<MarketplacePartListing[] | { results: MarketplacePartListing[] }>(
        `/marketplace/parts/low-stock/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    // Admin Review Queues
    async listAdminVehicles(status?: string): Promise<MarketplaceVehicleListing[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<MarketplaceVehicleListing[] | { results: MarketplaceVehicleListing[] }>(
        `/marketplace/admin/vehicles/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async reviewVehicle(id: string, payload: ReviewListingPayload): Promise<MarketplaceVehicleListing> {
      const res = await apiRequest<{ listing: MarketplaceVehicleListing }>(
        `/marketplace/admin/vehicles/${id}/review/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
      return res.listing;
    },

    async listAdminParts(status?: string): Promise<MarketplacePartListing[]> {
      const qs = status ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<MarketplacePartListing[] | { results: MarketplacePartListing[] }>(
        `/marketplace/admin/parts/${qs}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async reviewPart(id: string, payload: ReviewListingPayload): Promise<MarketplacePartListing> {
      const res = await apiRequest<{ listing: MarketplacePartListing }>(
        `/marketplace/admin/parts/${id}/review/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
      return res.listing;
    },

    // Tax Options & Checkout
    async getGstOptions(): Promise<GSTOptionsResponse> {
      return apiRequest<GSTOptionsResponse>("/marketplace/tax/gst-options/", {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getPaymentMethods(params?: {
      country?: string;
      currency?: string;
      amount?: number | string;
    }): Promise<AvailablePaymentMethodsResponse> {
      const query = new URLSearchParams();
      if (params?.country) query.set("country", params.country);
      if (params?.currency) query.set("currency", params.currency);
      if (params?.amount !== undefined) query.set("amount", String(params.amount));
      const qs = query.toString();
      return apiRequest<AvailablePaymentMethodsResponse>(
        `/marketplace/orders/payment-methods/${qs ? `?${qs}` : ""}`,
        {
          method: "GET",
          requiresAuth: false,
        }
      );
    },

    async checkout(payload: OrderCheckoutPayload): Promise<{
      status: string;
      message: string;
      replayed?: boolean;
      order: PlatformOrder;
      payment_session?: PaymentSessionResponse;
      saved_address_id?: string | null;
    }> {
      const customHeaders: Record<string, string> = {};
      if (payload.idempotency_key) {
        customHeaders["Idempotency-Key"] = payload.idempotency_key;
      }
      return apiRequest<{
        status: string;
        message: string;
        replayed?: boolean;
        order: PlatformOrder;
        payment_session?: PaymentSessionResponse;
        saved_address_id?: string | null;
      }>("/marketplace/orders/checkout/", {
        method: "POST",
        requiresAuth: true,
        headers: customHeaders,
        body: JSON.stringify(payload),
      });
    },

    async calculateCheckout(payload: OrderCheckoutPayload): Promise<Record<string, unknown>> {
      return apiRequest<Record<string, unknown>>("/marketplace/orders/calculate/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ ...payload, preview_only: true }),
      });
    },

    async createPaymentSession(
      identifier: string,
      data?: { return_url?: string; cancel_url?: string }
    ): Promise<{
      status: string;
      order_number: string;
      payment_session: PaymentSessionResponse;
    }> {
      return apiRequest<{
        status: string;
        order_number: string;
        payment_session: PaymentSessionResponse;
      }>(`/marketplace/orders/${identifier}/payment/create/`, {
        method: "POST",
        requiresAuth: true,
        body: data ? JSON.stringify(data) : undefined,
      });
    },

    async verifyPayment(
      identifier: string,
      payload: PaymentVerifyPayload
    ): Promise<PaymentVerifyResponse> {
      return apiRequest<PaymentVerifyResponse>(
        `/marketplace/orders/${identifier}/payment/verify/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async simulateTestPayment(identifier: string): Promise<{
      status: string;
      message?: string;
      error?: string;
      already_paid?: boolean;
      payment_reference?: string;
      payment_status?: string;
      order?: PlatformOrder;
      extra?: Record<string, unknown>;
    }> {
      return apiRequest<{
        status: string;
        message?: string;
        error?: string;
        already_paid?: boolean;
        payment_reference?: string;
        payment_status?: string;
        order?: PlatformOrder;
        extra?: Record<string, unknown>;
      }>(`/marketplace/orders/${identifier}/payment/simulate/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async reportPaymentFailure(
      identifier: string,
      details?: {
        reason?: string;
        error_description?: string;
        payment_id?: string;
        error_code?: string;
        [key: string]: unknown;
      }
    ): Promise<{
      status: string;
      message: string;
      payment_status?: string;
      order?: PlatformOrder;
      extra?: Record<string, unknown>;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        payment_status?: string;
        order?: PlatformOrder;
        extra?: Record<string, unknown>;
      }>(`/marketplace/orders/${identifier}/payment/failed/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(details || {}),
      });
    },

    async cancelPayment(
      identifier: string,
      reason?: string
    ): Promise<{
      status: string;
      message: string;
      order?: PlatformOrder;
      error?: string;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        order?: PlatformOrder;
        error?: string;
      }>(`/marketplace/orders/${identifier}/payment/cancel/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async updateCODCollection(
      identifier: string,
      payload: CODCollectionUpdatePayload
    ): Promise<{
      status: string;
      message: string;
      order: PlatformOrder;
      details: Record<string, unknown>;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        order: PlatformOrder;
        details: Record<string, unknown>;
      }>(`/marketplace/orders/${identifier}/cod-collection/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getOrderPaymentDetail(identifier: string): Promise<OrderPaymentDetailResponse> {
      return apiRequest<OrderPaymentDetailResponse>(
        `/marketplace/orders/${identifier}/payment/`,
        {
          method: "GET",
          requiresAuth: true,
        }
      );
    },

    async listOrders(): Promise<PlatformOrder[]> {
      const res = await apiRequest<PlatformOrder[] | { results: PlatformOrder[] }>("/marketplace/orders/", {
        method: "GET",
        requiresAuth: true,
      });
      return Array.isArray(res) ? res : res.results || [];
    },

    async getOrder(identifier: string): Promise<PlatformOrder> {
      return apiRequest<PlatformOrder>(`/marketplace/orders/${identifier}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async cancelBuyerOrder(identifier: string): Promise<{
      status: string;
      message: string;
      order: PlatformOrder;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        order: PlatformOrder;
      }>(`/marketplace/orders/${identifier}/cancel/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async listSellerOrders(status?: string, search?: string): Promise<SellerOrder[]> {
      const query = new URLSearchParams();
      if (status && status !== "ALL") query.set("status", status);
      if (search) query.set("search", search);
      const qs = query.toString();
      const res = await apiRequest<SellerOrder[] | { results: SellerOrder[] }>(
        `/marketplace/seller/orders/${qs ? `?${qs}` : ""}`,
        {
          method: "GET",
          requiresAuth: true,
        }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getSellerOrder(identifier: string): Promise<SellerOrder> {
      return apiRequest<SellerOrder>(`/marketplace/seller/orders/${identifier}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async updateSellerOrderStatus(
      identifier: string,
      status: string,
      notes?: string
    ): Promise<{
      status: string;
      message: string;
      order: SellerOrder;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        order: SellerOrder;
      }>(`/marketplace/seller/orders/${identifier}/status/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify({ status, notes }),
      });
    },

    // Logistics, Shipping & Order Tracking
    async getAvailableCarriers(country?: string): Promise<AvailableCarriersResponse> {
      const q = country ? `?country=${encodeURIComponent(country)}` : "";
      return apiRequest<AvailableCarriersResponse>(`/marketplace/logistics/carriers/${q}`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    async listSellerOrderShipments(orderIdentifier: string): Promise<PlatformShipment[]> {
      const res = await apiRequest<PlatformShipment[] | { results: PlatformShipment[] }>(
        `/marketplace/seller/orders/${orderIdentifier}/shipments/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async createShipment(
      orderIdentifier: string,
      payload: CreateShipmentPayload
    ): Promise<{
      status: string;
      message: string;
      shipment: PlatformShipment;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        shipment: PlatformShipment;
      }>(`/marketplace/seller/orders/${orderIdentifier}/shipments/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getSellerShipment(shipmentIdentifier: string): Promise<PlatformShipment> {
      return apiRequest<PlatformShipment>(
        `/marketplace/seller/shipments/${shipmentIdentifier}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async updateShipmentStatus(
      shipmentIdentifier: string,
      payload: UpdateShipmentStatusPayload
    ): Promise<{
      status: string;
      message: string;
      shipment: PlatformShipment;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        shipment: PlatformShipment;
      }>(`/marketplace/seller/shipments/${shipmentIdentifier}/status/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async addTrackingEvent(
      shipmentIdentifier: string,
      payload: CreateTrackingEventPayload
    ): Promise<{
      status: string;
      message: string;
      event: PlatformTrackingEvent;
      shipment: PlatformShipment;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        event: PlatformTrackingEvent;
        shipment: PlatformShipment;
      }>(`/marketplace/seller/shipments/${shipmentIdentifier}/events/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listBuyerOrderShipments(orderIdentifier: string): Promise<PlatformShipment[]> {
      const res = await apiRequest<PlatformShipment[] | { results: PlatformShipment[] }>(
        `/marketplace/buyer/orders/${orderIdentifier}/shipments/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async trackShipment(trackingNumber: string): Promise<PlatformShipment> {
      return apiRequest<PlatformShipment>(
        `/marketplace/shipments/track/${encodeURIComponent(trackingNumber)}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    // Returns, Refunds & Dispute Management
    async getReturnEligibility(orderIdentifier: string): Promise<OrderReturnEligibilityResponse> {
      return apiRequest<OrderReturnEligibilityResponse>(
        `/marketplace/buyer/orders/${orderIdentifier}/return-eligibility/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async createReturnRequest(
      orderIdentifier: string,
      payload: CreateReturnRequestPayload
    ): Promise<{
      status: string;
      message: string;
      return_request: PlatformReturnRequest;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        return_request: PlatformReturnRequest;
      }>(`/marketplace/buyer/orders/${orderIdentifier}/returns/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listBuyerReturns(type?: string, status?: string): Promise<PlatformReturnRequest[]> {
      const q = new URLSearchParams();
      if (type && type !== "ALL") q.set("type", type);
      if (status && status !== "ALL") q.set("status", status);
      const qs = q.toString();
      const res = await apiRequest<PlatformReturnRequest[] | { results: PlatformReturnRequest[] }>(
        `/marketplace/buyer/returns/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getBuyerReturn(identifier: string): Promise<PlatformReturnRequest> {
      return apiRequest<PlatformReturnRequest>(
        `/marketplace/buyer/returns/${identifier}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async cancelBuyerReturn(identifier: string): Promise<{
      status: string;
      message: string;
      return_request: PlatformReturnRequest;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        return_request: PlatformReturnRequest;
      }>(`/marketplace/buyer/returns/${identifier}/cancel/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async listSellerReturns(status?: string, type?: string): Promise<PlatformReturnRequest[]> {
      const q = new URLSearchParams();
      if (status && status !== "ALL") q.set("status", status);
      if (type && type !== "ALL") q.set("type", type);
      const qs = q.toString();
      const res = await apiRequest<PlatformReturnRequest[] | { results: PlatformReturnRequest[] }>(
        `/marketplace/seller/returns/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getSellerReturn(identifier: string): Promise<PlatformReturnRequest> {
      return apiRequest<PlatformReturnRequest>(
        `/marketplace/seller/returns/${identifier}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async reviewSellerReturn(
      identifier: string,
      payload: ReviewReturnRequestPayload
    ): Promise<{
      status: string;
      message: string;
      return_request: PlatformReturnRequest;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        return_request: PlatformReturnRequest;
      }>(`/marketplace/seller/returns/${identifier}/review/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async completeSellerReturn(
      identifier: string,
      notes?: string
    ): Promise<{
      status: string;
      message: string;
      return_request: PlatformReturnRequest;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        return_request: PlatformReturnRequest;
      }>(`/marketplace/seller/returns/${identifier}/complete/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ notes }),
      });
    },

    async createDispute(
      orderIdentifier: string,
      payload: CreateDisputePayload
    ): Promise<{
      status: string;
      message: string;
      dispute: PlatformDispute;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        dispute: PlatformDispute;
      }>(`/marketplace/buyer/orders/${orderIdentifier}/disputes/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listBuyerDisputes(): Promise<PlatformDispute[]> {
      const res = await apiRequest<PlatformDispute[] | { results: PlatformDispute[] }>(
        "/marketplace/buyer/disputes/",
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async listSellerDisputes(): Promise<PlatformDispute[]> {
      const res = await apiRequest<PlatformDispute[] | { results: PlatformDispute[] }>(
        "/marketplace/seller/disputes/",
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getDispute(identifier: string): Promise<PlatformDispute> {
      return apiRequest<PlatformDispute>(
        `/marketplace/disputes/${identifier}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async addDisputeMessage(
      identifier: string,
      payload: CreateDisputeMessagePayload
    ): Promise<{
      status: string;
      message: string;
      event: PlatformDisputeEvent;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        event: PlatformDisputeEvent;
      }>(`/marketplace/disputes/${identifier}/messages/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getOrderRefundSummary(orderIdentifier: string): Promise<OrderRefundSummary> {
      return apiRequest<OrderRefundSummary>(
        `/marketplace/orders/${orderIdentifier}/refund-summary/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async createAdminRefund(
      orderIdentifier: string,
      payload: CreateAdminRefundPayload
    ): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/admin/orders/${orderIdentifier}/refund/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listAdminRefunds(status?: string): Promise<PlatformRefund[]> {
      const q = status && status !== "ALL" ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<PlatformRefund[] | { results: PlatformRefund[] }>(
        `/marketplace/admin/refunds/${q}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async processAdminRefund(
      identifier: string,
      gatewayReference?: string,
      notes?: string
    ): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/admin/refunds/${identifier}/process/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ gateway_reference: gatewayReference, notes }),
      });
    },

    async approveAdminRefund(
      identifier: string,
      notes?: string
    ): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/admin/refunds/${identifier}/approve/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ notes }),
      });
    },

    async rejectAdminRefund(
      identifier: string,
      reason: string
    ): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/admin/refunds/${identifier}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async reconcileAdminRefund(
      identifier: string
    ): Promise<{
      status: string;
      outcome: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        outcome: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/admin/refunds/${identifier}/reconcile/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async listBuyerRefunds(status?: string): Promise<PlatformRefund[]> {
      const q = status && status !== "ALL" ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<PlatformRefund[] | { results: PlatformRefund[] }>(
        `/marketplace/buyer/refunds/${q}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getBuyerRefund(identifier: string): Promise<PlatformRefund> {
      return apiRequest<PlatformRefund>(
        `/marketplace/buyer/refunds/${identifier}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async confirmBuyerRefundReceipt(identifier: string): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/buyer/refunds/${identifier}/confirm-receipt/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async listSellerRefunds(status?: string): Promise<PlatformRefund[]> {
      const q = status && status !== "ALL" ? `?status=${encodeURIComponent(status)}` : "";
      const res = await apiRequest<PlatformRefund[] | { results: PlatformRefund[] }>(
        `/marketplace/seller/refunds/${q}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getSellerRefund(identifier: string): Promise<PlatformRefund> {
      return apiRequest<PlatformRefund>(
        `/marketplace/seller/refunds/${identifier}/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async recordSellerDirectRefund(
      orderIdentifier: string,
      payload: RecordSellerRefundPayload
    ): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/seller/orders/${orderIdentifier}/record-refund/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async requestSellerPlatformRefund(
      orderIdentifier: string,
      payload: RequestPlatformRefundPayload
    ): Promise<{
      status: string;
      message: string;
      refund: PlatformRefund;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        refund: PlatformRefund;
      }>(`/marketplace/seller/orders/${orderIdentifier}/request-platform-refund/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async listAdminDisputes(status?: string, category?: string): Promise<PlatformDispute[]> {
      const q = new URLSearchParams();
      if (status && status !== "ALL") q.set("status", status);
      if (category && category !== "ALL") q.set("category", category);
      const qs = q.toString();
      const res = await apiRequest<PlatformDispute[] | { results: PlatformDispute[] }>(
        `/marketplace/admin/disputes/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async updateAdminDisputeStatus(
      identifier: string,
      payload: UpdateDisputeStatusPayload
    ): Promise<{
      status: string;
      message: string;
      dispute: PlatformDispute;
    }> {
      return apiRequest<{
        status: string;
        message: string;
        dispute: PlatformDispute;
      }>(`/marketplace/admin/disputes/${identifier}/status/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    // Aliases for compatibility across components
    async listSellerReturnRequests(params?: { status?: string; type?: string }): Promise<{ status: string; return_requests: PlatformReturnRequest[] }> {
      const list = await this.listSellerReturns(params?.status, params?.type);
      return { status: "success", return_requests: list };
    },

    async reviewSellerReturnRequest(
      identifier: string,
      payload: ReviewReturnRequestPayload
    ): Promise<{ status: string; message: string; return_request: PlatformReturnRequest }> {
      return this.reviewSellerReturn(identifier, payload);
    },

    async completeSellerReturnRequest(
      identifier: string,
      payload?: { return_tracking_number?: string; notes?: string }
    ): Promise<{ status: string; message: string; return_request: PlatformReturnRequest }> {
      return this.completeSellerReturn(identifier, payload?.return_tracking_number || payload?.notes);
    },

    async getDisputeDetail(
      identifier: string
    ): Promise<{ status: string; dispute: PlatformDispute; events: PlatformDisputeEvent[] }> {
      const dispute = await this.getDispute(identifier);
      return { status: "success", dispute, events: dispute.events || [] };
    },

    async postDisputeMessage(
      identifier: string,
      payload: { message: string; attachments?: string[]; evidence_urls?: string[] }
    ): Promise<{ status: string; message: string; event: PlatformDisputeEvent }> {
      return this.addDisputeMessage(identifier, {
        message: payload.message,
        attachments: payload.attachments || payload.evidence_urls,
      });
    },

    // Reviews, Ratings & Seller Reputation (Task 4)
    async getPartReviews(
      listingId: string,
      params?: { page?: number; rating?: number; page_size?: number }
    ): Promise<{ count: number; next: string | null; previous: string | null; results: PlatformProductReview[]; summary: ProductRatingSummary }> {
      const q = new URLSearchParams();
      if (params?.page) q.set("page", String(params.page));
      if (params?.rating) q.set("rating", String(params.rating));
      if (params?.page_size) q.set("page_size", String(params.page_size));
      const qs = q.toString();
      return apiRequest<{ count: number; next: string | null; previous: string | null; results: PlatformProductReview[]; summary: ProductRatingSummary }>(
        `/marketplace/browse/parts/${listingId}/reviews/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: false }
      );
    },

    async getPartRatingSummary(listingId: string): Promise<ProductRatingSummary> {
      const res = await this.getPartReviews(listingId);
      return res.summary;
    },

    async getOrderReviewEligibility(orderIdentifier: string): Promise<OrderReviewEligibilityResponse> {
      return apiRequest<OrderReviewEligibilityResponse>(
        `/marketplace/buyer/orders/${orderIdentifier}/review-eligibility/`,
        { method: "GET", requiresAuth: true }
      );
    },

    async createProductReview(
      orderIdentifier: string,
      payload: CreateProductReviewPayload
    ): Promise<PlatformProductReview> {
      return apiRequest<PlatformProductReview>(
        `/marketplace/buyer/orders/${orderIdentifier}/reviews/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async updateProductReview(
      reviewId: string,
      payload: { rating?: number; title?: string; comment?: string }
    ): Promise<PlatformProductReview> {
      return apiRequest<PlatformProductReview>(
        `/marketplace/reviews/${reviewId}/`,
        {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async deleteProductReview(reviewId: string): Promise<{ message: string }> {
      return apiRequest<{ message: string }>(
        `/marketplace/reviews/${reviewId}/`,
        { method: "DELETE", requiresAuth: true }
      );
    },

    async replyToProductReview(reviewId: string, reply: string): Promise<PlatformProductReview> {
      return apiRequest<PlatformProductReview>(
        `/marketplace/reviews/${reviewId}/reply/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reply }),
        }
      );
    },

    async reportProductReview(
      reviewId: string,
      payload: { reason: ReviewReportReason; details?: string }
    ): Promise<{ message: string; report_id: string }> {
      return apiRequest<{ message: string; report_id: string }>(
        `/marketplace/reviews/${reviewId}/report/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async voteHelpfulReview(reviewId: string): Promise<{ has_voted: boolean; helpful_votes: number }> {
      return apiRequest<{ has_voted: boolean; helpful_votes: number }>(
        `/marketplace/reviews/${reviewId}/helpful/`,
        { method: "POST", requiresAuth: true }
      );
    },

    async voteReviewHelpful(reviewId: string): Promise<{ has_voted: boolean; helpful_votes: number; helpful_count: number }> {
      const res = await this.voteHelpfulReview(reviewId);
      return { ...res, helpful_count: res.helpful_votes };
    },

    async reportReview(
      reviewId: string,
      payload: { reason: ReviewReportReason; details?: string }
    ): Promise<{ message: string; report_id: string }> {
      return this.reportProductReview(reviewId, payload);
    },

    async listBuyerReviews(): Promise<PlatformProductReview[]> {
      const res = await apiRequest<PlatformProductReview[] | { results: PlatformProductReview[] }>(
        `/marketplace/buyer/reviews/`,
        { method: "GET", requiresAuth: true }
      );
      return Array.isArray(res) ? res : res.results || [];
    },

    async getSellerReputation(sellerId: string): Promise<SellerReputationSummary> {
      return apiRequest<SellerReputationSummary>(
        `/marketplace/sellers/${sellerId}/reputation/`,
        { method: "GET", requiresAuth: false }
      );
    },

    async listSellerReviews(params?: {
      status?: string;
      rating?: number;
      has_reply?: boolean;
      page?: number;
    }): Promise<{ count: number; results: PlatformProductReview[]; reputation: SellerReputationSummary }> {
      const q = new URLSearchParams();
      if (params?.status && params.status !== "ALL") q.set("status", params.status);
      if (params?.rating) q.set("rating", String(params.rating));
      if (params?.has_reply !== undefined) q.set("has_reply", String(params.has_reply));
      if (params?.page) q.set("page", String(params.page));
      const qs = q.toString();
      return apiRequest<{ count: number; results: PlatformProductReview[]; reputation: SellerReputationSummary }>(
        `/marketplace/seller/reviews/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: true }
      );
    },

    async createSellerRating(payload: CreateSellerRatingPayload): Promise<PlatformSellerReview> {
      return apiRequest<PlatformSellerReview>(
        `/marketplace/seller-ratings/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async replyToSellerReview(reviewId: string, reply: string): Promise<PlatformSellerReview> {
      return apiRequest<PlatformSellerReview>(
        `/marketplace/seller-ratings/${reviewId}/reply/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reply }),
        }
      );
    },

    async listAdminReviews(params?: { status?: string; search?: string; rating?: number }): Promise<PlatformProductReview[] & { results: PlatformProductReview[] }> {
      const q = new URLSearchParams();
      if (params?.status && params.status !== "ALL") q.set("status", params.status);
      if (params?.search) q.set("search", params.search);
      if (params?.rating) q.set("rating", String(params.rating));
      const qs = q.toString();
      const res = await apiRequest<PlatformProductReview[] | { results: PlatformProductReview[] }>(
        `/marketplace/admin/reviews/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: true }
      );
      const arr = Array.isArray(res) ? res : res.results || [];
      (arr as unknown as { results: PlatformProductReview[] }).results = arr;
      return arr as PlatformProductReview[] & { results: PlatformProductReview[] };
    },

    async moderateAdminReview(
      reviewId: string,
      actionOrPayload:
        | "APPROVE"
        | "FLAG"
        | "HIDE"
        | "REJECT"
        | "DELETE"
        | { action: "APPROVE" | "FLAG" | "HIDE" | "REJECT" | "DELETE"; admin_notes?: string },
      admin_notes?: string
    ): Promise<{ message: string; review: PlatformProductReview }> {
      const payload =
        typeof actionOrPayload === "string"
          ? {
            action: actionOrPayload === "REJECT" ? "HIDE" : actionOrPayload,
            admin_notes,
          }
          : {
            ...actionOrPayload,
            action: actionOrPayload.action === "REJECT" ? "HIDE" : actionOrPayload.action,
          };
      return apiRequest<{ message: string; review: PlatformProductReview }>(
        `/marketplace/admin/reviews/${reviewId}/moderate/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    async listAdminReviewReports(params?: { status?: string }): Promise<PlatformReviewReport[] & { results: PlatformReviewReport[] }> {
      const q = new URLSearchParams();
      if (params?.status && params.status !== "ALL") q.set("status", params.status);
      const qs = q.toString();
      const res = await apiRequest<PlatformReviewReport[] | { results: PlatformReviewReport[] }>(
        `/marketplace/admin/review-reports/${qs ? `?${qs}` : ""}`,
        { method: "GET", requiresAuth: true }
      );
      const arr = Array.isArray(res) ? res : res.results || [];
      (arr as unknown as { results: PlatformReviewReport[] }).results = arr;
      return arr as PlatformReviewReport[] & { results: PlatformReviewReport[] };
    },

    async resolveAdminReviewReport(
      reportId: string,
      payload: { action: "DISMISS" | "HIDE_REVIEW" | "DELETE_REVIEW"; admin_notes?: string }
    ): Promise<{ message: string; report: PlatformReviewReport }> {
      return apiRequest<{ message: string; report: PlatformReviewReport }>(
        `/marketplace/admin/review-reports/${reportId}/resolve/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        }
      );
    },

    // Phase 7.1: Dealer Bulk Uploads
    async submitBulkUpload(formData: FormData): Promise<BulkUploadJob> {
      return apiRequest<BulkUploadJob>("/marketplace/bulk-upload/", {
        method: "POST",
        requiresAuth: true,
        body: formData,
      });
    },

    async listBulkUploadJobs(params?: BulkUploadListParams): Promise<PaginatedBulkUploadJobs> {
      const query = new URLSearchParams();
      if (params?.upload_type) query.set("upload_type", params.upload_type);
      if (params?.status) query.set("status", params.status);
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedBulkUploadJobs>(`/marketplace/bulk-upload/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getBulkUploadJob(id: string): Promise<BulkUploadJob> {
      return apiRequest<BulkUploadJob>(`/marketplace/bulk-upload/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getBulkUploadJobErrors(id: string, params?: BulkUploadErrorListParams): Promise<PaginatedBulkUploadRowErrors> {
      const query = new URLSearchParams();
      if (params?.is_resolved !== undefined) query.set("is_resolved", String(params.is_resolved));
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedBulkUploadRowErrors>(`/marketplace/bulk-upload/${id}/errors/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async exportBulkUploadJobErrors(id: string): Promise<Blob> {
      return apiRequestBlob(`/marketplace/bulk-upload/${id}/export-errors/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getBulkUploadJobImageErrors(
      id: string,
      params?: { error_code?: string; page?: number; page_size?: number }
    ): Promise<PaginatedBulkUploadImageErrors> {
      const query = new URLSearchParams();
      if (params?.error_code) query.set("error_code", params.error_code);
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedBulkUploadImageErrors>(
        `/marketplace/bulk-upload/${id}/image-errors/${qs ? `?${qs}` : ""}`,
        {
          method: "GET",
          requiresAuth: true,
        }
      );
    },

    async exportBulkUploadJobImageErrors(id: string): Promise<Blob> {
      return apiRequestBlob(`/marketplace/bulk-upload/${id}/export-image-errors/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async retryBulkUploadJob(id: string): Promise<{ detail: string; job_id: string; unresolved_errors: number }> {
      return apiRequest<{ detail: string; job_id: string; unresolved_errors: number }>(`/marketplace/bulk-upload/${id}/retry/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async downloadBulkUploadTemplate(
      uploadType: "vehicles" | "spare_parts" | string,
      params?: { organisation_id?: string; country?: string }
    ): Promise<Blob> {
      const query = new URLSearchParams();
      if (params?.organisation_id) query.set("organisation_id", params.organisation_id);
      if (params?.country) query.set("country", params.country);
      const qs = query.toString();
      const suffix = qs ? `?${qs}` : "";
      return apiRequestBlob(`/marketplace/bulk-upload/templates/${uploadType}/${suffix}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    // Phase 7.2: Sponsored Listings & Advertising
    async getAdvertisingQuote(data: {
      currency: string;
      duration_days?: number;
      package_code?: string;
      target_country?: string;
    }): Promise<CampaignPricingQuote> {
      return apiRequest<CampaignPricingQuote>("/marketplace/advertising/pricing-quote/", {
        method: "POST",
        body: JSON.stringify(data),
      });
    },

    async listAdvertisingCampaigns(params?: {
      status?: string;
      campaign_type?: string;
      organisation?: string;
      all?: boolean;
    }): Promise<AdvertisingCampaign[]> {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      if (params?.campaign_type) query.set("campaign_type", params.campaign_type);
      if (params?.organisation) query.set("organisation", params.organisation);
      if (params?.all) query.set("all", "true");
      const qs = query.toString();
      return apiRequest<AdvertisingCampaign[]>(`/marketplace/advertising/campaigns/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createAdvertisingCampaign(data: {
      title: string;
      description?: string;
      campaign_type: CampaignType;
      target_country: string;
      currency: string;
      package_code: string;
      duration_days?: number;
      start_date?: string | null;
      listing_ids: string[];
      organisation?: string | null;
      submit_for_review?: boolean;
    }): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>("/marketplace/advertising/campaigns/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async getAdvertisingCampaign(id: string): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>(`/marketplace/advertising/campaigns/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async updateAdvertisingCampaign(id: string, data: Partial<AdvertisingCampaign>): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>(`/marketplace/advertising/campaigns/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async deleteAdvertisingCampaign(id: string): Promise<void> {
      return apiRequest<void>(`/marketplace/advertising/campaigns/${id}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async submitAdvertisingCampaign(id: string): Promise<{ detail: string; campaign: AdvertisingCampaign }> {
      return apiRequest<{ detail: string; campaign: AdvertisingCampaign }>(`/marketplace/advertising/campaigns/${id}/submit/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async getAdvertisingPaymentSession(
      id: string,
      returnUrl?: string,
      cancelUrl?: string
    ): Promise<{
      campaign_id?: string;
      payment_id?: string;
      provider: string;
      currency?: string;
      amount_minor?: number;
      session_data: Record<string, unknown> & {
        checkout_url?: string;
        order_id?: string;
        provider_order_id?: string;
        client_secret?: string;
        publishable_key?: string;
        is_test_mode?: boolean;
      };
    }> {
      return apiRequest<{
        campaign_id?: string;
        payment_id?: string;
        provider: string;
        currency?: string;
        amount_minor?: number;
        session_data: Record<string, unknown> & {
          checkout_url?: string;
          order_id?: string;
          provider_order_id?: string;
          client_secret?: string;
          publishable_key?: string;
          is_test_mode?: boolean;
        };
      }>(`/marketplace/advertising/campaigns/${id}/payment-session/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ return_url: returnUrl, cancel_url: cancelUrl }),
      });
    },

    async confirmAdvertisingPayment(
      id: string,
      payload: Record<string, unknown>
    ): Promise<{
      detail: string;
      payment_id?: string;
      campaign: AdvertisingCampaign;
    }> {
      return apiRequest<{
        detail: string;
        payment_id?: string;
        campaign: AdvertisingCampaign;
      }>(`/marketplace/advertising/campaigns/${id}/payment-session/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ action: "confirm", payload }),
      });
    },

    async pauseAdvertisingCampaign(id: string): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>(`/marketplace/advertising/campaigns/${id}/pause/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async resumeAdvertisingCampaign(id: string): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>(`/marketplace/advertising/campaigns/${id}/resume/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async cancelAdvertisingCampaign(id: string, reason?: string): Promise<{ detail: string; refund_amount_minor: number; campaign: AdvertisingCampaign }> {
      return apiRequest<{ detail: string; refund_amount_minor: number; campaign: AdvertisingCampaign }>(`/marketplace/advertising/campaigns/${id}/cancel/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async getAdvertisingCampaignAnalytics(id: string): Promise<CampaignAnalytics> {
      return apiRequest<CampaignAnalytics>(`/marketplace/advertising/campaigns/${id}/analytics/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getSponsoredFeed(
      type: "VEHICLES" | "SPARE_PARTS",
      country?: string | null,
      limit: number = 2,
      presentmentCountry?: string | null
    ): Promise<SponsoredFeedItem[]> {
      const query = new URLSearchParams({ type, limit: String(limit) });
      if (country && country.trim()) {
        query.set("country", country.trim());
      }
      if (presentmentCountry && presentmentCountry.trim()) {
        query.set("presentment_country", presentmentCountry.trim());
      }
      return apiRequest<SponsoredFeedItem[]>(`/marketplace/advertising/sponsored-feed/?${query.toString()}`, {
        method: "GET",
      });
    },

    async trackAdvertisingImpression(sponsoredListingId: string, sessionId: string, referrer?: string): Promise<{ recorded: boolean; duplicate: boolean }> {
      return apiRequest<{ recorded: boolean; duplicate: boolean }>("/marketplace/advertising/track-impression/", {
        method: "POST",
        body: JSON.stringify({
          sponsored_listing_id: sponsoredListingId,
          session_id: sessionId,
          referrer: referrer || (typeof window !== "undefined" ? window.location.href : ""),
          user_agent: typeof navigator !== "undefined" ? navigator.userAgent : "",
        }),
      });
    },

    async trackAdvertisingClick(sponsoredListingId: string, sessionId: string, destinationUrl?: string): Promise<{ recorded: boolean; duplicate: boolean }> {
      return apiRequest<{ recorded: boolean; duplicate: boolean }>("/marketplace/advertising/track-click/", {
        method: "POST",
        body: JSON.stringify({
          sponsored_listing_id: sponsoredListingId,
          session_id: sessionId,
          destination_url: destinationUrl || "",
        }),
      });
    },

    // Admin Advertising APIs
    async adminListAdvertisingCampaigns(params?: {
      status?: string;
      campaign_type?: string;
      country?: string;
      search?: string;
    }): Promise<AdvertisingCampaign[]> {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      if (params?.campaign_type) query.set("campaign_type", params.campaign_type);
      if (params?.country) query.set("country", params.country);
      if (params?.search) query.set("search", params.search);
      const qs = query.toString();
      return apiRequest<AdvertisingCampaign[]>(`/marketplace/advertising/admin/campaigns/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async adminGetAdvertisingCampaign(id: string): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>(`/marketplace/advertising/admin/campaigns/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async adminReviewAdvertisingCampaign(id: string, action: "APPROVE" | "REJECT", rejectionReason?: string, notes?: string): Promise<{ detail: string; campaign: AdvertisingCampaign }> {
      return apiRequest<{ detail: string; campaign: AdvertisingCampaign }>(`/marketplace/advertising/admin/campaigns/${id}/review/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({
          action,
          rejection_reason: rejectionReason || "",
          notes: notes || "",
        }),
      });
    },

    async adminPauseAdvertisingCampaign(id: string): Promise<AdvertisingCampaign> {
      return apiRequest<AdvertisingCampaign>(`/marketplace/advertising/admin/campaigns/${id}/pause/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async adminTerminateAdvertisingCampaign(id: string, reason?: string): Promise<{ detail: string; refund_amount_minor: number; campaign: AdvertisingCampaign }> {
      return apiRequest<{ detail: string; refund_amount_minor: number; campaign: AdvertisingCampaign }>(`/marketplace/advertising/admin/campaigns/${id}/terminate/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async adminGetAdvertisingOverview(): Promise<AdminAdvertisingOverview> {
      return apiRequest<AdminAdvertisingOverview>("/marketplace/advertising/admin/overview/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    // -------------------------------------------------------------------------
    // Phase 7.3: Dealer B2B Pricing and Volume Discounts
    // -------------------------------------------------------------------------
    async getDealerStatus(organisationId?: string): Promise<DealerEligibilityStatus> {
      const qs = organisationId ? `?organisation_id=${encodeURIComponent(organisationId)}` : "";
      return apiRequest<DealerEligibilityStatus>(`/marketplace/b2b/dealer-status/${qs}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getDealerTiers(): Promise<DealerTier[]> {
      return apiRequest<DealerTier[]>("/marketplace/b2b/tiers/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createDealerTier(data: Partial<DealerTier>): Promise<DealerTier> {
      return apiRequest<DealerTier>("/marketplace/b2b/tiers/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async getDealerPricingRules(params?: { organisation_id?: string; tier?: string; rule_type?: string }): Promise<DealerPricingRule[]> {
      const query = new URLSearchParams();
      if (params?.organisation_id) query.set("organisation_id", params.organisation_id);
      if (params?.tier) query.set("tier", params.tier);
      if (params?.rule_type) query.set("rule_type", params.rule_type);
      const qs = query.toString();
      return apiRequest<DealerPricingRule[]>(`/marketplace/b2b/pricing-rules/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createDealerPricingRule(data: Partial<DealerPricingRule>): Promise<DealerPricingRule> {
      return apiRequest<DealerPricingRule>("/marketplace/b2b/pricing-rules/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async updateDealerPricingRule(id: string, data: Partial<DealerPricingRule>): Promise<DealerPricingRule> {
      return apiRequest<DealerPricingRule>(`/marketplace/b2b/pricing-rules/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async deleteDealerPricingRule(id: string): Promise<void> {
      return apiRequest<void>(`/marketplace/b2b/pricing-rules/${id}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async assignDealerTier(organisationId: string, data: { tier: string; notes?: string; custom_discount_cap?: number }): Promise<DealerOrganisationProfile> {
      return apiRequest<DealerOrganisationProfile>(`/marketplace/b2b/organisations/${organisationId}/tier/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async submitDealerApplication(data: DealerApplicationSubmitPayload): Promise<DealerOrganisationProfile> {
      return apiRequest<DealerOrganisationProfile>("/marketplace/b2b/applications/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async getMyDealerApplication(organisationId?: string): Promise<{ has_application: boolean; organisation_id?: string; organisation_name?: string; application: DealerOrganisationProfile | null; message?: string }> {
      const qs = organisationId ? `?organisation_id=${organisationId}` : "";
      return apiRequest<{ has_application: boolean; organisation_id?: string; organisation_name?: string; application: DealerOrganisationProfile | null; message?: string }>(`/marketplace/b2b/applications/me/${qs}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getAdminDealerApplications(params?: { status?: string; search?: string }): Promise<DealerOrganisationProfile[]> {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      if (params?.search) query.set("search", params.search);
      const qs = query.toString();
      return apiRequest<DealerOrganisationProfile[]>(`/marketplace/b2b/admin/applications/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getAdminDealerApplicationDetail(id: string): Promise<DealerOrganisationProfile> {
      return apiRequest<DealerOrganisationProfile>(`/marketplace/b2b/admin/applications/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async reviewDealerApplication(id: string, data: DealerApplicationReviewPayload): Promise<DealerOrganisationProfile> {
      return apiRequest<DealerOrganisationProfile>(`/marketplace/b2b/admin/applications/${id}/review/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async getB2BPriceQuote(payload: { listing_id: string; listing_type: "PART" | "VEHICLE"; quantity: number; organisation_id?: string }): Promise<B2BPriceQuote> {
      return apiRequest<B2BPriceQuote>("/marketplace/b2b/quote/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getListingVolumeDiscounts(listingId: string): Promise<B2BListingVolumeDiscounts> {
      return apiRequest<B2BListingVolumeDiscounts>(`/marketplace/b2b/listings/${listingId}/volume-discounts/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    // Phase 7: B2B Purchase Orders
    async listPurchaseOrders(params?: PurchaseOrderListParams): Promise<PaginatedPurchaseOrders> {
      const query = new URLSearchParams();
      if (params?.organisation_id) query.set("organisation_id", params.organisation_id);
      if (params?.status) query.set("status", params.status);
      if (params?.search) query.set("search", params.search);
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedPurchaseOrders>(`/marketplace/b2b/purchase-orders/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getPurchaseOrder(id: string): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createPurchaseOrder(data: { organisation_id?: string; notes?: string; currency?: string }): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>("/marketplace/b2b/purchase-orders/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async updatePurchaseOrder(id: string, data: { notes?: string }): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async deletePurchaseOrder(id: string): Promise<void> {
      return apiRequest<void>(`/marketplace/b2b/purchase-orders/${id}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async addPurchaseOrderItem(
      id: string,
      data: { listing_id: string; item_type: "PART" | "VEHICLE"; quantity: number }
    ): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/items/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async updatePurchaseOrderItem(
      id: string,
      itemId: string,
      data: { quantity: number }
    ): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/items/${itemId}/`, {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async removePurchaseOrderItem(id: string, itemId: string): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/items/${itemId}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async submitPurchaseOrder(id: string): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/submit/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async approvePurchaseOrder(id: string, data?: { notes?: string }): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/approve/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data || {}),
      });
    },

    async rejectPurchaseOrder(id: string, data: { reason: string }): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async cancelPurchaseOrder(id: string, data?: { reason?: string }): Promise<PurchaseOrder> {
      return apiRequest<PurchaseOrder>(`/marketplace/b2b/purchase-orders/${id}/cancel/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data || {}),
      });
    },

    async convertPurchaseOrderToOrder(
      id: string,
      data?: ConvertPurchaseOrderPayload
    ): Promise<{ purchase_order: PurchaseOrder; order_id: string; order_number: string; total_amount: string }> {
      return apiRequest<{ purchase_order: PurchaseOrder; order_id: string; order_number: string; total_amount: string }>(
        `/marketplace/b2b/purchase-orders/${id}/convert-to-order/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data || {}),
        }
      );
    },

    async downloadPurchaseOrderPDF(id: string): Promise<Blob> {
      return apiRequestBlob(`/marketplace/b2b/purchase-orders/${id}/pdf/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    // Phase 7: B2B Trade Credit & Invoices
    async getDealerTradeCreditAccount(organisationId?: string): Promise<DealerCreditAccount> {
      const qs = organisationId ? `?organisation_id=${organisationId}` : "";
      return apiRequest<DealerCreditAccount>(`/marketplace/b2b/trade-credit/${qs}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async requestTradeCreditLimit(data: CreditLimitRequestPayload): Promise<{
      credit_account: DealerCreditAccount;
      approval_request?: ApprovalRequestItem | Record<string, unknown> | null;
      message: string;
    }> {
      return apiRequest<{
        credit_account: DealerCreditAccount;
        approval_request?: ApprovalRequestItem | Record<string, unknown> | null;
        message: string;
      }>("/marketplace/b2b/trade-credit/request-limit/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async getTradeCreditLedger(params?: {
      organisation_id?: string;
      page?: number;
      page_size?: number;
    }): Promise<PaginatedCreditLedgerEntries> {
      const query = new URLSearchParams();
      if (params?.organisation_id) query.set("organisation_id", params.organisation_id);
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedCreditLedgerEntries>(`/marketplace/b2b/trade-credit/ledger/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async listB2BInvoices(params?: B2BInvoiceListParams): Promise<PaginatedB2BInvoices> {
      const query = new URLSearchParams();
      if (params?.organisation_id) query.set("organisation_id", params.organisation_id);
      if (params?.status) query.set("status", params.status);
      if (params?.search) query.set("search", params.search);
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedB2BInvoices>(`/marketplace/b2b/invoices/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getB2BInvoice(id: string): Promise<B2BInvoice> {
      return apiRequest<B2BInvoice>(`/marketplace/b2b/invoices/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async downloadB2BInvoicePDF(id: string): Promise<Blob> {
      return apiRequestBlob(`/marketplace/b2b/invoices/${id}/pdf/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    // Phase 7: B2B Finance Accounts Receivable
    async getAccountsReceivableOverview(): Promise<AccountsReceivableMetrics> {
      return apiRequest<AccountsReceivableMetrics>("/marketplace/b2b/finance/ar-overview/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async listFinanceCreditAccounts(params?: {
      status?: string;
      search?: string;
      page?: number;
      page_size?: number;
    }): Promise<PaginatedFinanceCreditAccounts> {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      if (params?.search) query.set("search", params.search);
      if (params?.page) query.set("page", String(params.page));
      if (params?.page_size) query.set("page_size", String(params.page_size));
      const qs = query.toString();
      return apiRequest<PaginatedFinanceCreditAccounts>(`/marketplace/b2b/finance/credit-accounts/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async approveCreditLimit(
      id: string,
      data: CreditLimitApprovalPayload
    ): Promise<{ credit_account: DealerCreditAccount; message: string }> {
      return apiRequest<{ credit_account: DealerCreditAccount; message: string }>(
        `/marketplace/b2b/finance/credit-accounts/${id}/approve/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        }
      );
    },

    async rejectCreditLimit(
      id: string,
      data: CreditLimitRejectionPayload
    ): Promise<{ credit_account: DealerCreditAccount; message: string }> {
      return apiRequest<{ credit_account: DealerCreditAccount; message: string }>(
        `/marketplace/b2b/finance/credit-accounts/${id}/reject/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        }
      );
    },

    async suspendCreditAccount(
      id: string,
      data: { reason: string }
    ): Promise<{ credit_account: DealerCreditAccount; message: string }> {
      return apiRequest<{ credit_account: DealerCreditAccount; message: string }>(
        `/marketplace/b2b/finance/credit-accounts/${id}/suspend/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        }
      );
    },

    async reactivateCreditAccount(
      id: string,
      data?: { notes?: string }
    ): Promise<{ credit_account: DealerCreditAccount; message: string }> {
      return apiRequest<{ credit_account: DealerCreditAccount; message: string }>(
        `/marketplace/b2b/finance/credit-accounts/${id}/reactivate/`,
        {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data || {}),
        }
      );
    },

    async recordInvoicePayment(
      data: RecordInvoicePaymentPayload
    ): Promise<{
      status: string;
      payment: InvoicePayment;
      invoice: {
        id: string;
        invoice_number: string;
        status: InvoiceStatus;
        amount_paid: string;
        outstanding_balance: string;
      };
      credit_account: {
        id: string;
        available_credit: string;
        outstanding_balance: string;
      };
      message: string;
    }> {
      return apiRequest<{
        status: string;
        payment: InvoicePayment;
        invoice: {
          id: string;
          invoice_number: string;
          status: InvoiceStatus;
          amount_paid: string;
          outstanding_balance: string;
        };
        credit_account: {
          id: string;
          available_credit: string;
          outstanding_balance: string;
        };
        message: string;
      }>("/marketplace/b2b/finance/payments/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },
  },

  b2b: {
    getDealerStatus(organisationId?: string) {
      return api.marketplace.getDealerStatus(organisationId);
    },
    getDealerTiers() {
      return api.marketplace.getDealerTiers();
    },
    getB2BPriceQuote(payload: { listing_id: string; listing_type: "PART" | "VEHICLE"; quantity: number; organisation_id?: string }) {
      return api.marketplace.getB2BPriceQuote(payload);
    },
    getListingVolumeDiscounts(listingId: string) {
      return api.marketplace.getListingVolumeDiscounts(listingId);
    },
    listPurchaseOrders(params?: PurchaseOrderListParams) {
      return api.marketplace.listPurchaseOrders(params);
    },
    getPurchaseOrder(id: string) {
      return api.marketplace.getPurchaseOrder(id);
    },
    createPurchaseOrder(data: { organisation_id?: string; notes?: string; currency?: string }) {
      return api.marketplace.createPurchaseOrder(data);
    },
    updatePurchaseOrder(id: string, data: { notes?: string }) {
      return api.marketplace.updatePurchaseOrder(id, data);
    },
    deletePurchaseOrder(id: string) {
      return api.marketplace.deletePurchaseOrder(id);
    },
    addPurchaseOrderItem(id: string, data: { listing_id: string; item_type: "PART" | "VEHICLE"; quantity: number }) {
      return api.marketplace.addPurchaseOrderItem(id, data);
    },
    updatePurchaseOrderItem(id: string, itemId: string, data: { quantity: number }) {
      return api.marketplace.updatePurchaseOrderItem(id, itemId, data);
    },
    removePurchaseOrderItem(id: string, itemId: string) {
      return api.marketplace.removePurchaseOrderItem(id, itemId);
    },
    submitPurchaseOrder(id: string) {
      return api.marketplace.submitPurchaseOrder(id);
    },
    approvePurchaseOrder(id: string, data?: { notes?: string }) {
      return api.marketplace.approvePurchaseOrder(id, data);
    },
    rejectPurchaseOrder(id: string, data: { reason: string }) {
      return api.marketplace.rejectPurchaseOrder(id, data);
    },
    cancelPurchaseOrder(id: string, data?: { reason?: string }) {
      return api.marketplace.cancelPurchaseOrder(id, data);
    },
    convertPurchaseOrderToOrder(id: string, data?: ConvertPurchaseOrderPayload) {
      return api.marketplace.convertPurchaseOrderToOrder(id, data);
    },
    downloadPurchaseOrderPDF(id: string) {
      return api.marketplace.downloadPurchaseOrderPDF(id);
    },
    // Trade Credit & Invoices
    getTradeCreditAccount(organisationId?: string) {
      return api.marketplace.getDealerTradeCreditAccount(organisationId);
    },
    requestTradeCreditLimit(data: CreditLimitRequestPayload) {
      return api.marketplace.requestTradeCreditLimit(data);
    },
    getTradeCreditLedger(params?: { organisation_id?: string; page?: number; page_size?: number }) {
      return api.marketplace.getTradeCreditLedger(params);
    },
    listInvoices(params?: B2BInvoiceListParams) {
      return api.marketplace.listB2BInvoices(params);
    },
    getInvoice(id: string) {
      return api.marketplace.getB2BInvoice(id);
    },
    downloadInvoicePDF(id: string) {
      return api.marketplace.downloadB2BInvoicePDF(id);
    },
    // Finance AR
    getAccountsReceivableOverview() {
      return api.marketplace.getAccountsReceivableOverview();
    },
    listFinanceCreditAccounts(params?: { status?: string; search?: string; page?: number; page_size?: number }) {
      return api.marketplace.listFinanceCreditAccounts(params);
    },
    approveCreditLimit(id: string, data: CreditLimitApprovalPayload) {
      return api.marketplace.approveCreditLimit(id, data);
    },
    rejectCreditLimit(id: string, data: CreditLimitRejectionPayload) {
      return api.marketplace.rejectCreditLimit(id, data);
    },
    suspendCreditAccount(id: string, data: { reason: string }) {
      return api.marketplace.suspendCreditAccount(id, data);
    },
    reactivateCreditAccount(id: string, data?: { notes?: string }) {
      return api.marketplace.reactivateCreditAccount(id, data);
    },
    recordInvoicePayment(data: RecordInvoicePaymentPayload) {
      return api.marketplace.recordInvoicePayment(data);
    },
  },

  notifications: {
    async list(params?: { unread?: boolean; event_type?: string; page?: number }): Promise<PaginatedNotificationsResponse> {
      const query = new URLSearchParams();
      if (params?.unread) query.set("unread", "true");
      if (params?.event_type) query.set("event_type", params.event_type);
      if (params?.page) query.set("page", String(params.page));
      const qs = query.toString();
      return apiRequest<PaginatedNotificationsResponse>(`/notifications/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getUnreadCount(): Promise<number> {
      const data = await apiRequest<{ status: string; unread_count: number }>("/notifications/unread-count/", {
        method: "GET",
        requiresAuth: true,
      });
      return data.unread_count;
    },

    async markRead(id: string): Promise<PlatformNotification> {
      const data = await apiRequest<{ status: string; message: string; notification: PlatformNotification }>(
        `/notifications/${id}/read/`,
        { method: "POST", requiresAuth: true }
      );
      return data.notification;
    },

    async markAllRead(): Promise<number> {
      const data = await apiRequest<{ status: string; message: string; updated_count: number }>("/notifications/read-all/", {
        method: "POST",
        requiresAuth: true,
      });
      return data.updated_count;
    },

    async delete(id: string): Promise<{ status: string; message: string }> {
      return apiRequest<{ status: string; message: string }>(`/notifications/${id}/`, {
        method: "DELETE",
        requiresAuth: true,
      });
    },

    async getPreferences(): Promise<NotificationPreferencesResponse> {
      return apiRequest<NotificationPreferencesResponse>("/notifications/preferences/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async updatePreferences(
      categories: Record<string, { in_app?: boolean; email?: boolean }>
    ): Promise<NotificationPreferencesResponse> {
      return apiRequest<NotificationPreferencesResponse>("/notifications/preferences/", {
        method: "PATCH",
        requiresAuth: true,
        body: JSON.stringify({ categories }),
      });
    },
  },

  workshops: {
    async list(params?: {
      city?: string;
      q?: string;
      accepting_only?: boolean;
      country?: string;
      presentment_country?: string;
    }): Promise<{ results: WorkshopProfilePublic[]; count: number }> {
      const query = new URLSearchParams();
      if (params?.city) query.set("city", params.city);
      if (params?.q) query.set("q", params.q);
      if (params?.accepting_only) query.set("accepting_only", "true");
      if (params?.country) query.set("country", params.country);
      if (params?.presentment_country) query.set("presentment_country", params.presentment_country);
      const qs = query.toString();
      const res = await apiRequest<{ results: WorkshopProfilePublic[]; count: number } | WorkshopProfilePublic[]>(`/workshops/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: false,
      });
      if (Array.isArray(res)) {
        return { results: res, count: res.length };
      }
      return res;
    },

    async get(idOrSlug: string, params?: { presentment_country?: string }): Promise<WorkshopProfilePublic> {
      const qs = params?.presentment_country
        ? `?presentment_country=${encodeURIComponent(params.presentment_country)}`
        : "";
      return apiRequest<WorkshopProfilePublic>(`/workshops/${idOrSlug}/${qs}`, {
        method: "GET",
        requiresAuth: false,
      });
    },

    async getCategories(): Promise<WorkshopServiceCategory[]> {
      const res = await apiRequest<{ results: WorkshopServiceCategory[] } | WorkshopServiceCategory[]>("/workshops/categories/", {
        method: "GET",
        requiresAuth: false,
      });
      return Array.isArray(res) ? res : res.results;
    },

    async createBooking(data: {
      workshop_id: string;
      vehicle_id: string;
      service_ids?: string[];
      preferred_date: string;
      preferred_time_slot?: string;
      customer_notes?: string;
      reported_faults?: string;
    }): Promise<WorkshopBooking> {
      return apiRequest<WorkshopBooking>("/workshops/bookings/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(data),
      });
    },

    async listMyBookings(params?: { status?: string }): Promise<{ results: WorkshopBooking[]; count: number }> {
      const query = new URLSearchParams();
      if (params?.status) query.set("status", params.status);
      const qs = query.toString();
      return apiRequest<{ results: WorkshopBooking[]; count: number }>(`/workshops/bookings/my/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getMyBooking(id: string): Promise<WorkshopBooking> {
      return apiRequest<WorkshopBooking>(`/workshops/bookings/my/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async cancelMyBooking(id: string, reason: string): Promise<WorkshopBookingCancellationResponse> {
      return apiRequest<WorkshopBookingCancellationResponse>(`/workshops/bookings/my/${id}/cancel/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async acceptQuotation(id: string): Promise<WorkshopQuotation> {
      return apiRequest<WorkshopQuotation>(`/workshops/quotations/${id}/accept/`, {
        method: "POST",
        requiresAuth: true,
      });
    },

    async rejectQuotation(id: string, rejection_reason?: string): Promise<WorkshopQuotation> {
      return apiRequest<WorkshopQuotation>(`/workshops/quotations/${id}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ rejection_reason }),
      });
    },

    async getQuotation(id: string): Promise<WorkshopQuotation> {
      return apiRequest<WorkshopQuotation>(`/workshops/quotations/${id}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createDepositSession(id: string, payload?: WorkshopDepositSessionPayload): Promise<WorkshopDepositSessionResponse> {
      return apiRequest<WorkshopDepositSessionResponse>(`/workshops/quotations/${id}/deposit/create/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload || {}),
      });
    },

    async verifyDeposit(id: string, payload: WorkshopDepositVerifyPayload): Promise<WorkshopDepositVerifyResponse> {
      return apiRequest<WorkshopDepositVerifyResponse>(`/workshops/quotations/${id}/deposit/verify/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getDepositDetails(id: string): Promise<WorkshopDepositDetailResponse> {
      return apiRequest<WorkshopDepositDetailResponse>(`/workshops/quotations/${id}/deposit/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    reviews: {
      async list(idOrSlug: string): Promise<{ results: PlatformWorkshopReview[]; count: number; reputation?: WorkshopReputationSummary }> {
        return apiRequest<{ results: PlatformWorkshopReview[]; count: number; reputation?: WorkshopReputationSummary }>(`/workshops/${idOrSlug}/reviews/`, {
          method: "GET",
          requiresAuth: false,
        });
      },
      async create(bookingId: string, payload: {
        rating: number;
        title?: string;
        comment: string;
        communication_rating?: number;
        workmanship_rating?: number;
        pricing_transparency_rating?: number;
      }): Promise<PlatformWorkshopReview> {
        return apiRequest<PlatformWorkshopReview>(`/workshops/bookings/${bookingId}/review/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
    },

    manageProfile: {
      async get(): Promise<WorkshopProfilePublic> {
        return apiRequest<WorkshopProfilePublic>("/workshops/manage/profile/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async update(data: Partial<WorkshopProfilePublic>): Promise<WorkshopProfilePublic> {
        return apiRequest<WorkshopProfilePublic>("/workshops/manage/profile/", {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
    },

    manageHours: {
      async get(): Promise<WorkshopOperatingHours[]> {
        return apiRequest<WorkshopOperatingHours[]>("/workshops/manage/operating-hours/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async update(hours: WorkshopOperatingHours[]): Promise<WorkshopOperatingHours[]> {
        return apiRequest<WorkshopOperatingHours[]>("/workshops/manage/operating-hours/", {
          method: "PUT",
          requiresAuth: true,
          body: JSON.stringify(hours),
        });
      },
    },

    manageServices: {
      async list(): Promise<WorkshopServiceItem[]> {
        return apiRequest<WorkshopServiceItem[]>("/workshops/manage/services/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async create(data: Partial<WorkshopServiceItem>): Promise<WorkshopServiceItem> {
        return apiRequest<WorkshopServiceItem>("/workshops/manage/services/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async update(id: string, data: Partial<WorkshopServiceItem>): Promise<WorkshopServiceItem> {
        return apiRequest<WorkshopServiceItem>(`/workshops/manage/services/${id}/`, {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async delete(id: string): Promise<{ status: string }> {
        return apiRequest<{ status: string }>(`/workshops/manage/services/${id}/`, {
          method: "DELETE",
          requiresAuth: true,
        });
      },
    },

    manageBookings: {
      async list(params?: { status?: string; date?: string }): Promise<{ results: WorkshopBooking[]; count: number }> {
        const query = new URLSearchParams();
        if (params?.status) query.set("status", params.status);
        if (params?.date) query.set("date", params.date);
        const qs = query.toString();
        return apiRequest<{ results: WorkshopBooking[]; count: number }>(`/workshops/manage/bookings/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async get(id: string): Promise<WorkshopBooking> {
        return apiRequest<WorkshopBooking>(`/workshops/manage/bookings/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async updateStatus(
        id: string,
        data: {
          action: "ACCEPT" | "REJECT" | "SCHEDULE";
          rejection_reason?: string;
          scheduled_appointment_start?: string;
          scheduled_appointment_end?: string;
          assigned_technician_id?: string;
          internal_notes?: string;
        }
      ): Promise<WorkshopBooking> {
        return apiRequest<WorkshopBooking>(`/workshops/manage/bookings/${id}/status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
    },

    manageQuotations: {
      async create(
        bookingId: string,
        data: {
          discount_amount?: string | number;
          tax_rate_percent?: string | number;
          valid_until?: string | null;
          workshop_notes?: string;
          terms_and_conditions?: string;
          line_items: Array<{
            item_type: string;
            description: string;
            part_number?: string;
            catalogue_part_id?: string | null;
            quantity: string | number;
            unit_price: string | number;
          }>;
        }
      ): Promise<WorkshopQuotation> {
        return apiRequest<WorkshopQuotation>(`/workshops/manage/bookings/${bookingId}/quotations/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async issue(quotationId: string): Promise<WorkshopQuotation> {
        return apiRequest<WorkshopQuotation>(`/workshops/manage/quotations/${quotationId}/issue/`, {
          method: "POST",
          requiresAuth: true,
        });
      },
    },

    adminBookings: {
      async list(params?: { status?: string; q?: string }): Promise<{ results: WorkshopBooking[]; count: number }> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.q) query.set("q", params.q);
        const qs = query.toString();
        return apiRequest<{ results: WorkshopBooking[]; count: number }>(`/workshops/admin/bookings/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
    },

    manageWorkOrders: {
      async list(params?: { status?: string; q?: string; technician_id?: string }): Promise<{ results: WorkOrderSummary[]; count: number }> {
        const query = new URLSearchParams();
        if (params?.status) query.set("status", params.status);
        if (params?.q) query.set("q", params.q);
        if (params?.technician_id) query.set("technician_id", params.technician_id);
        const qs = query.toString();
        const res = await apiRequest<{ results: WorkOrderSummary[]; count: number } | WorkOrderSummary[]>(`/workshops/manage/work-orders/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
        return Array.isArray(res) ? { results: res, count: res.length } : res;
      },
      async get(id: string): Promise<WorkOrderDetail> {
        return apiRequest<WorkOrderDetail>(`/workshops/manage/work-orders/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async assignTechnician(id: string, technician_id: string): Promise<WorkOrderDetail> {
        // Backend: WorkOrderAssignTechnicianView responds { status, message, work_order }.
        const res = await apiRequest<{ status: string; message: string; work_order: WorkOrderDetail }>(
          `/workshops/manage/work-orders/${id}/assign-technician/`,
          {
            method: "POST",
            requiresAuth: true,
            body: JSON.stringify({ technician_id }),
          }
        );
        return res.work_order;
      },
      async updateStatus(
        id: string,
        data: {
          status: "ASSIGNED" | "IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK" | "COMPLETED" | "CANCELLED";
          internal_notes?: string;
          quality_notes?: string;
          cancellation_reason?: string;
        }
      ): Promise<WorkOrderStatusUpdateResponse> {
        return apiRequest<WorkOrderStatusUpdateResponse>(`/workshops/manage/work-orders/${id}/status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async addTask(
        id: string,
        data: {
          description: string;
          estimated_labour_minutes?: number;
          assigned_technician_id?: string;
          order_index?: number;
        }
      ): Promise<WorkOrderTaskItem> {
        return apiRequest<WorkOrderTaskItem>(`/workshops/manage/work-orders/${id}/tasks/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async updateTask(
        id: string,
        taskId: string,
        data: Partial<{
          description: string;
          status: "PENDING" | "IN_PROGRESS" | "COMPLETED" | "BLOCKED";
          actual_labour_minutes: number;
          estimated_labour_minutes: number;
          notes: string;
          assigned_technician_id: string | null;
          order_index: number;
        }>
      ): Promise<WorkOrderTaskItem> {
        return apiRequest<WorkOrderTaskItem>(`/workshops/manage/work-orders/${id}/tasks/${taskId}/`, {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async deleteTask(id: string, taskId: string): Promise<{ status: string }> {
        return apiRequest<{ status: string }>(`/workshops/manage/work-orders/${id}/tasks/${taskId}/`, {
          method: "DELETE",
          requiresAuth: true,
        });
      },
      async recordPartUsage(
        id: string,
        data: {
          part_name: string;
          quantity: string | number;
          unit_cost: string | number;
          part_number?: string;
          description?: string;
          catalogue_part_id?: string | null;
          inventory_item_id?: string | null;
        }
      ): Promise<WorkOrderPartUsageItem> {
        return apiRequest<WorkOrderPartUsageItem>(`/workshops/manage/work-orders/${id}/parts/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async deletePartUsage(id: string, partId: string): Promise<{ status: string }> {
        return apiRequest<{ status: string }>(`/workshops/manage/work-orders/${id}/parts/${partId}/`, {
          method: "DELETE",
          requiresAuth: true,
        });
      },
      async listChangeOrders(workOrderId: string): Promise<{ results: ChangeOrder[]; authorized_total_amount: string; approved_change_orders_amount: string; has_pending_change_orders: boolean }> {
        return apiRequest(`/workshops/manage/work-orders/${workOrderId}/change-orders/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async createChangeOrder(workOrderId: string, payload: CreateChangeOrderPayload): Promise<ChangeOrder> {
        return apiRequest(`/workshops/manage/work-orders/${workOrderId}/change-orders/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
      async submitChangeOrder(changeOrderId: string): Promise<ChangeOrder> {
        return apiRequest(`/workshops/manage/change-orders/${changeOrderId}/submit/`, {
          method: "POST",
          requiresAuth: true,
        });
      },
      async cancelChangeOrder(changeOrderId: string, reason?: string): Promise<ChangeOrder> {
        return apiRequest(`/workshops/manage/change-orders/${changeOrderId}/cancel/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason }),
        });
      },
    },

    manageTechnicians: {
      async list(): Promise<WorkshopTechnicianMember[]> {
        const res = await apiRequest<{ results: WorkshopTechnicianMember[] } | WorkshopTechnicianMember[]>("/workshops/manage/technicians/", {
          method: "GET",
          requiresAuth: true,
        });
        return Array.isArray(res) ? res : (res && "results" in res && Array.isArray(res.results) ? res.results : []);
      },
    },

    manageTeam: {
      async list(params?: {
        status?: "ALL" | "ACTIVE" | "INACTIVE";
        role?: string;
        q?: string;
      }): Promise<WorkshopTeamListResponse> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.role && params.role !== "ALL") query.set("role", params.role);
        if (params?.q && params.q.trim()) query.set("q", params.q.trim());
        const qs = query.toString();
        return apiRequest<WorkshopTeamListResponse>(
          `/workshops/manage/team/${qs ? `?${qs}` : ""}`,
          {
            method: "GET",
            requiresAuth: true,
          }
        );
      },

      async searchEligibleUser(email: string): Promise<WorkshopEligibleUserLookupResponse> {
        const query = new URLSearchParams({ email: email.trim().toLowerCase() });
        return apiRequest<WorkshopEligibleUserLookupResponse>(
          `/workshops/manage/team/search-user/?${query.toString()}`,
          {
            method: "GET",
            requiresAuth: true,
          }
        );
      },

      async addTechnician(payload: { email: string }): Promise<WorkshopTeamMutationResponse> {
        return apiRequest<WorkshopTeamMutationResponse>("/workshops/manage/team/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ email: payload.email.trim().toLowerCase() }),
        });
      },

      async get(membershipId: string): Promise<WorkshopTeamMember> {
        return apiRequest<WorkshopTeamMember>(`/workshops/manage/team/${membershipId}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },

      async activate(membershipId: string): Promise<WorkshopTeamMutationResponse> {
        return apiRequest<WorkshopTeamMutationResponse>(`/workshops/manage/team/${membershipId}/activate/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({}),
        });
      },

      async deactivate(membershipId: string, reason?: string): Promise<WorkshopTeamMutationResponse> {
        return apiRequest<WorkshopTeamMutationResponse>(`/workshops/manage/team/${membershipId}/deactivate/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason: reason || "" }),
        });
      },
    },

    manageSettlements: {
      async list(params?: {
        page?: number;
        page_size?: number;
        status?: string;
        q?: string;
      }): Promise<WorkshopSettlementsResponse> {
        const query = new URLSearchParams();
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.q) query.set("q", params.q);
        const qs = query.toString();
        const raw = await apiRequest<RawWorkshopSettlementsResponse>(
          `/workshops/manage/settlements/${qs ? `?${qs}` : ""}`,
          { method: "GET", requiresAuth: true }
        );
        return normalizeWorkshopSettlementsResponse(raw);
      },
      async listInvoices(params?: {
        page?: number;
        page_size?: number;
        status?: string;
        q?: string;
      }): Promise<WorkshopInvoicesResponse> {
        const query = new URLSearchParams();
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.q) query.set("q", params.q);
        const qs = query.toString();
        const raw = await apiRequest<RawWorkshopInvoicesResponse>(
          `/workshops/manage/invoices/${qs ? `?${qs}` : ""}`,
          { method: "GET", requiresAuth: true }
        );
        return normalizeWorkshopInvoicesResponse(raw);
      },
      async getWorkOrderDetail(workOrderId: string): Promise<WorkOrderSettlementDetail> {
        const raw = await apiRequest<RawWorkOrderSettlementDetail>(
          `/workshops/work-orders/${workOrderId}/settle/`,
          { method: "GET", requiresAuth: true }
        );
        return normalizeWorkOrderSettlementDetail(raw);
      },
      async getWorkOrderInvoice(workOrderId: string): Promise<WorkOrderInvoice> {
        const raw = await apiRequest<RawWorkOrderInvoice>(
          `/workshops/work-orders/${workOrderId}/invoice/`,
          { method: "GET", requiresAuth: true }
        );
        return normalizeWorkOrderInvoice(raw);
      },
    },

    technician: {
      async getDashboard(): Promise<TechnicianDashboardResponse> {
        return apiRequest<TechnicianDashboardResponse>(`/workshops/technician/dashboard/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async listInventory(params?: { q?: string; in_stock?: boolean }): Promise<{ results: TechnicianInventoryPartItem[]; count: number }> {
        const qs = new URLSearchParams();
        if (params?.q) qs.set("q", params.q);
        if (params?.in_stock) qs.set("in_stock", "true");
        const query = qs.toString();
        return apiRequest<{ results: TechnicianInventoryPartItem[]; count: number }>(
          `/workshops/technician/inventory/${query ? `?${query}` : ""}`,
          { method: "GET", requiresAuth: true }
        );
      },
      async listWorkOrders(params?: { status?: string; q?: string; all?: boolean }): Promise<{ results: TechnicianWorkOrderSummary[]; count: number }> {
        const qs = new URLSearchParams();
        if (params?.status) qs.set("status", params.status);
        if (params?.q) qs.set("q", params.q);
        if (params?.all) qs.set("all", "true");
        const query = qs.toString();
        const res = await apiRequest<{ results: TechnicianWorkOrderSummary[]; count: number } | TechnicianWorkOrderSummary[]>(
          `/workshops/technician/work-orders/${query ? `?${query}` : ""}`,
          { method: "GET", requiresAuth: true }
        );
        return Array.isArray(res) ? { results: res, count: res.length } : res;
      },
      async getWorkOrder(id: string): Promise<TechnicianWorkOrderDetail> {
        return apiRequest<TechnicianWorkOrderDetail>(
          `/workshops/technician/work-orders/${id}/`,
          { method: "GET", requiresAuth: true }
        );
      },
      async updateStatus(
        id: string,
        data: {
          status: WorkOrderStatus;
          progress_notes?: string;
          internal_notes?: string;
          quality_notes?: string;
          cancellation_reason?: string;
        }
      ): Promise<TechnicianWorkOrderStatusUpdateResponse> {
        return apiRequest<TechnicianWorkOrderStatusUpdateResponse>(
          `/workshops/technician/work-orders/${id}/status/`,
          { method: "POST", requiresAuth: true, body: JSON.stringify(data) }
        );
      },
      async updateTask(
        id: string,
        taskId: string,
        data: {
          status?: "PENDING" | "IN_PROGRESS" | "COMPLETED" | "BLOCKED";
          actual_labour_minutes?: number;
          notes?: string;
        }
      ): Promise<TechnicianWorkOrderTask> {
        return apiRequest<TechnicianWorkOrderTask>(
          `/workshops/technician/work-orders/${id}/tasks/${taskId}/`,
          { method: "PATCH", requiresAuth: true, body: JSON.stringify(data) }
        );
      },
      async listLabour(id: string): Promise<{ results: TechnicianWorkOrderLabourEntry[]; count: number }> {
        return apiRequest<{ results: TechnicianWorkOrderLabourEntry[]; count: number }>(
          `/workshops/technician/work-orders/${id}/labour/`,
          { method: "GET", requiresAuth: true }
        );
      },
      async logLabour(
        id: string,
        data: {
          description: string;
          minutes_spent: number;
          task_id?: string | null;
          performed_at?: string | null;
          notes?: string;
        }
      ): Promise<TechnicianWorkOrderLabourEntry> {
        return apiRequest<TechnicianWorkOrderLabourEntry>(
          `/workshops/technician/work-orders/${id}/labour/`,
          { method: "POST", requiresAuth: true, body: JSON.stringify(data) }
        );
      },
      async updateLabour(
        id: string,
        entryId: string,
        data: {
          description?: string;
          minutes_spent?: number;
          performed_at?: string | null;
          notes?: string;
        }
      ): Promise<TechnicianWorkOrderLabourEntry> {
        return apiRequest<TechnicianWorkOrderLabourEntry>(
          `/workshops/technician/work-orders/${id}/labour/${entryId}/`,
          { method: "PATCH", requiresAuth: true, body: JSON.stringify(data) }
        );
      },
      async deleteLabour(id: string, entryId: string): Promise<{ status: string; message: string }> {
        return apiRequest<{ status: string; message: string }>(
          `/workshops/technician/work-orders/${id}/labour/${entryId}/`,
          { method: "DELETE", requiresAuth: true }
        );
      },
      async recordPartUsage(
        id: string,
        data: {
          part_name: string;
          quantity: string | number;
          unit_cost?: string | number;
          part_number?: string;
          description?: string;
          inventory_item_id?: string | null;
          catalogue_part_id?: string | null;
          idempotency_key?: string | null;
        }
      ): Promise<TechnicianWorkOrderPartUsage> {
        return apiRequest<TechnicianWorkOrderPartUsage>(
          `/workshops/technician/work-orders/${id}/parts/`,
          { method: "POST", requiresAuth: true, body: JSON.stringify(data) }
        );
      },
    },

    async getBuyerWorkOrder(bookingId: string): Promise<WorkOrderDetail> {
      return apiRequest<WorkOrderDetail>(`/workshops/bookings/my/${bookingId}/work-order/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async listBuyerChangeOrders(bookingId: string): Promise<{ results: ChangeOrder[]; authorized_total_amount: string; approved_change_orders_amount: string; has_pending_change_orders: boolean }> {
      return apiRequest(`/workshops/bookings/my/${bookingId}/change-orders/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async approveChangeOrder(changeOrderId: string, notes?: string): Promise<ChangeOrder> {
      return apiRequest(`/workshops/change-orders/${changeOrderId}/approve/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ notes }),
      });
    },

    async rejectChangeOrder(changeOrderId: string, reason?: string): Promise<ChangeOrder> {
      return apiRequest(`/workshops/change-orders/${changeOrderId}/reject/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async getWorkOrderSettlement(workOrderId: string): Promise<WorkOrderSettlementDetail> {
      const raw = await apiRequest<RawWorkOrderSettlementDetail>(`/workshops/work-orders/${workOrderId}/settle/`, {
        method: "GET",
        requiresAuth: true,
      });
      return normalizeWorkOrderSettlementDetail(raw);
    },

    async createWorkOrderSettlementSession(
      workOrderId: string,
      payload?: WorkOrderSettlementSessionPayload
    ): Promise<WorkOrderSettlementSessionResponse> {
      return apiRequest<WorkOrderSettlementSessionResponse>(`/workshops/work-orders/${workOrderId}/settle/session/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload || {}),
      });
    },

    async verifyWorkOrderSettlement(
      workOrderId: string,
      payload: WorkOrderSettlementVerifyPayload
    ): Promise<WorkOrderSettlementVerifyResponse> {
      return apiRequest<WorkOrderSettlementVerifyResponse>(`/workshops/work-orders/${workOrderId}/settle/verify/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getWorkOrderInvoice(workOrderId: string): Promise<WorkOrderInvoice> {
      const raw = await apiRequest<RawWorkOrderInvoice>(`/workshops/work-orders/${workOrderId}/invoice/`, {
        method: "GET",
        requiresAuth: true,
      });
      return normalizeWorkOrderInvoice(raw);
    },

    messaging: {
      async getBookingConversation(bookingIdentifier: string): Promise<WorkshopConversation> {
        return apiRequest<WorkshopConversation>(`/workshops/bookings/${bookingIdentifier}/conversation/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async listConversations(): Promise<WorkshopConversation[]> {
        return apiRequest<WorkshopConversation[]>("/workshops/conversations/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getMessages(conversationId: string): Promise<WorkshopMessage[]> {
        return apiRequest<WorkshopMessage[]>(`/workshops/conversations/${conversationId}/messages/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async sendMessage(conversationId: string, content: string, attachmentUrl?: string): Promise<WorkshopMessage> {
        return apiRequest<WorkshopMessage>(`/workshops/conversations/${conversationId}/messages/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ content, attachment_url: attachmentUrl }),
        });
      },
      async markRead(conversationId: string): Promise<{ status: string; marked_read: number }> {
        return apiRequest<{ status: string; marked_read: number }>(`/workshops/conversations/${conversationId}/read/`, {
          method: "POST",
          requiresAuth: true,
        });
      },
    },
  },

  // Phase 4: Customer Support & Ticketing System
  support: {
    async getMyTickets(statusFilter?: string): Promise<{ tickets: SupportTicketSummary[]; count: number }> {
      const q = statusFilter && statusFilter !== "ALL" ? `?status=${encodeURIComponent(statusFilter)}` : "";
      return apiRequest<{ tickets: SupportTicketSummary[]; count: number }>(`/support/tickets/${q}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getMyTicket(identifier: string): Promise<{ ticket: SupportTicketDetail }> {
      return apiRequest<{ ticket: SupportTicketDetail }>(`/support/tickets/${identifier}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async createTicket(payload: CreateSupportTicketPayload): Promise<{ ticket: SupportTicketDetail; message: string }> {
      return apiRequest<{ ticket: SupportTicketDetail; message: string }>("/support/tickets/", {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async sendCustomerMessage(identifier: string, payload: { message: string }): Promise<{ message: SupportTicketMessage }> {
      return apiRequest<{ message: SupportTicketMessage }>(`/support/tickets/${identifier}/messages/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async closeCustomerTicket(identifier: string, reason?: string): Promise<{ status: string; message: string; ticket: SupportTicketDetail }> {
      return apiRequest<{ status: string; message: string; ticket: SupportTicketDetail }>(`/support/tickets/${identifier}/close/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ reason }),
      });
    },

    async getStaffTickets(params?: {
      queue?: string;
      status?: string;
      priority?: string;
      category?: string;
      is_escalated?: boolean;
      sla_breached?: boolean;
      search?: string;
    }): Promise<{ tickets: SupportTicketSummary[]; count: number }> {
      const query = new URLSearchParams();
      if (params?.queue) query.set("queue", params.queue);
      if (params?.status && params.status !== "ALL") query.set("status", params.status);
      if (params?.priority && params.priority !== "ALL") query.set("priority", params.priority);
      if (params?.category && params.category !== "ALL") query.set("category", params.category);
      if (params?.is_escalated) query.set("is_escalated", "true");
      if (params?.sla_breached) query.set("sla_breached", "true");
      if (params?.search) query.set("search", params.search);
      const qs = query.toString();
      return apiRequest<{ tickets: SupportTicketSummary[]; count: number }>(`/support/agent/tickets/${qs ? `?${qs}` : ""}`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getStaffTicket(identifier: string): Promise<{ ticket: SupportTicketDetail }> {
      return apiRequest<{ ticket: SupportTicketDetail }>(`/support/agent/tickets/${identifier}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },

    async assignStaffTicket(identifier: string, targetAgentId: string | null): Promise<{ status: string; message: string; ticket: SupportTicketDetail }> {
      return apiRequest<{ status: string; message: string; ticket: SupportTicketDetail }>(`/support/agent/tickets/${identifier}/assign/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ target_agent_id: targetAgentId }),
      });
    },

    async updateStaffTicketStatus(
      identifier: string,
      payload: { status: SupportTicketStatus; resolution_summary?: string; notes?: string }
    ): Promise<{ status: string; message: string; ticket: SupportTicketDetail }> {
      return apiRequest<{ status: string; message: string; ticket: SupportTicketDetail }>(`/support/agent/tickets/${identifier}/status/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async updateStaffTicketPriority(
      identifier: string,
      priority: SupportTicketPriority,
      notes?: string
    ): Promise<{ status: string; message: string; ticket: SupportTicketDetail }> {
      return apiRequest<{ status: string; message: string; ticket: SupportTicketDetail }>(`/support/agent/tickets/${identifier}/priority/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify({ priority, notes }),
      });
    },

    async sendStaffMessage(
      identifier: string,
      payload: { message: string; is_internal_note?: boolean }
    ): Promise<{ status: string; message: string; data: SupportTicketMessage }> {
      return apiRequest<{ status: string; message: string; data: SupportTicketMessage }>(`/support/agent/tickets/${identifier}/messages/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async escalateStaffTicket(
      identifier: string,
      payload: { reason: string; stage?: number }
    ): Promise<{ status: string; message: string; ticket: SupportTicketDetail }> {
      return apiRequest<{ status: string; message: string; ticket: SupportTicketDetail }>(`/support/agent/tickets/${identifier}/escalate/`, {
        method: "POST",
        requiresAuth: true,
        body: JSON.stringify(payload),
      });
    },

    async getStaffMetrics(): Promise<{ status: string; metrics: SupportMetrics }> {
      return apiRequest<{ status: string; metrics: SupportMetrics }>("/support/agent/metrics/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async getStaffMembers(): Promise<{ status: string; staff: SupportStaffMember[] }> {
      return apiRequest<{ status: string; staff: SupportStaffMember[] }>("/support/agent/staff-list/", {
        method: "GET",
        requiresAuth: true,
      });
    },

    async uploadAttachment(
      ticketIdentifier: string,
      file: File,
      options?: { isInternal?: boolean; messageId?: string }
    ): Promise<{ status: string; message: string; attachment: SupportTicketAttachment }> {
      const formData = new FormData();
      formData.append("file", file);
      if (options?.isInternal) formData.append("is_internal", "true");
      if (options?.messageId) formData.append("message_id", options.messageId);

      return apiRequest<{ status: string; message: string; attachment: SupportTicketAttachment }>(
        `/support/tickets/${ticketIdentifier}/attachments/`,
        {
          method: "POST",
          requiresAuth: true,
          body: formData,
        }
      );
    },

    async downloadAttachment(attachmentId: string): Promise<Blob> {
      return apiRequestBlob(`/support/attachments/${attachmentId}/`, {
        method: "GET",
        requiresAuth: true,
      });
    },
  },

  commercial: {
    // Admin: SKU catalogue
    listSkus(params?: Record<string, string>): Promise<CommercialPage<CommercialSku>> {
      return apiRequest<CommercialPage<CommercialSku>>(`/commercial/admin/skus/${commercialQuery(params)}`, { method: "GET" });
    },
    createSku(payload: CommercialSkuPayload): Promise<CommercialSku> {
      return apiRequest<CommercialSku>("/commercial/admin/skus/", { method: "POST", body: JSON.stringify(payload) });
    },
    updateSku(id: string, payload: Partial<CommercialSkuPayload>): Promise<CommercialSku> {
      return apiRequest<CommercialSku>(`/commercial/admin/skus/${id}/`, { method: "PATCH", body: JSON.stringify(payload) });
    },
    transitionSku(id: string, payload: CommercialStatusTransition): Promise<CommercialSku> {
      return apiRequest<CommercialSku>(`/commercial/admin/skus/${id}/status/`, { method: "POST", body: JSON.stringify(payload) });
    },
    newSkuVersion(id: string): Promise<CommercialSku> {
      return apiRequest<CommercialSku>(`/commercial/admin/skus/${id}/new-version/`, { method: "POST" });
    },

    // Admin: rate schedules
    listRates(params?: Record<string, string>): Promise<CommercialPage<CommercialRateSchedule>> {
      return apiRequest<CommercialPage<CommercialRateSchedule>>(`/commercial/admin/rate-schedules/${commercialQuery(params)}`, { method: "GET" });
    },
    createRate(payload: CommercialRatePayload): Promise<CommercialRateSchedule> {
      return apiRequest<CommercialRateSchedule>("/commercial/admin/rate-schedules/", { method: "POST", body: JSON.stringify(payload) });
    },
    transitionRate(id: string, payload: CommercialStatusTransition): Promise<CommercialRateSchedule> {
      return apiRequest<CommercialRateSchedule>(`/commercial/admin/rate-schedules/${id}/status/`, { method: "POST", body: JSON.stringify(payload) });
    },

    // Admin: party role profiles
    listRoleProfiles(params?: Record<string, string>): Promise<CommercialPage<PartyRoleProfile>> {
      return apiRequest<CommercialPage<PartyRoleProfile>>(`/commercial/admin/role-profiles/${commercialQuery(params)}`, { method: "GET" });
    },
    createRoleProfile(payload: PartyRoleProfilePayload): Promise<PartyRoleProfile> {
      return apiRequest<PartyRoleProfile>("/commercial/admin/role-profiles/", { method: "POST", body: JSON.stringify(payload) });
    },
    transitionRoleProfile(id: string, payload: CommercialStatusTransition): Promise<PartyRoleProfile> {
      return apiRequest<PartyRoleProfile>(`/commercial/admin/role-profiles/${id}/status/`, { method: "POST", body: JSON.stringify(payload) });
    },
    newRoleProfileVersion(id: string): Promise<PartyRoleProfile> {
      return apiRequest<PartyRoleProfile>(`/commercial/admin/role-profiles/${id}/new-version/`, { method: "POST" });
    },

    // Admin: country gates
    listGates(params?: Record<string, string>): Promise<CommercialPage<CountryGate>> {
      return apiRequest<CommercialPage<CountryGate>>(`/commercial/admin/country-gates/${commercialQuery(params)}`, { method: "GET" });
    },
    getGate(id: string): Promise<CountryGate> {
      return apiRequest<CountryGate>(`/commercial/admin/country-gates/${id}/`, { method: "GET" });
    },
    createGate(payload: CountryGatePayload): Promise<CountryGate> {
      return apiRequest<CountryGate>("/commercial/admin/country-gates/", { method: "POST", body: JSON.stringify(payload) });
    },
    updateGateConfig(id: string, payload: Partial<Pick<CountryGatePayload, "allowed_currencies" | "tax_schedule_reference" | "notes">>): Promise<CountryGate> {
      return apiRequest<CountryGate>(`/commercial/admin/country-gates/${id}/`, { method: "PATCH", body: JSON.stringify(payload) });
    },
    transitionGate(id: string, payload: { to_status: string; reason: string; evidence_reference?: string }): Promise<CountryGate> {
      return apiRequest<CountryGate>(`/commercial/admin/country-gates/${id}/transition/`, { method: "POST", body: JSON.stringify(payload) });
    },

    // Admin: preview, quotes, outbox
    previewQuote(payload: CommercialQuoteRequest): Promise<CommercialQuotePreview> {
      return apiRequest<CommercialQuotePreview>("/commercial/admin/quote-preview/", { method: "POST", body: JSON.stringify(payload) });
    },
    listAdminQuotes(params?: Record<string, string>): Promise<CommercialPage<CommercialQuote>> {
      return apiRequest<CommercialPage<CommercialQuote>>(`/commercial/admin/quotes/${commercialQuery(params)}`, { method: "GET" });
    },
    listOutbox(params?: Record<string, string>): Promise<CommercialPage<OutboxEventRecord>> {
      return apiRequest<CommercialPage<OutboxEventRecord>>(`/commercial/admin/outbox/${commercialQuery(params)}`, { method: "GET" });
    },

    // Public plans and customer quotes
    getPlans(market: string, vertical?: string): Promise<CommercialPlansResponse> {
      return apiRequest<CommercialPlansResponse>(`/commercial/plans/${commercialQuery({ market, ...(vertical ? { vertical } : {}) })}`, {
        method: "GET",
        requiresAuth: false,
      });
    },
    createQuote(payload: CommercialQuoteRequest): Promise<CommercialQuote> {
      return apiRequest<CommercialQuote>("/commercial/quotes/", { method: "POST", body: JSON.stringify(payload) });
    },
    getQuote(id: string): Promise<CommercialQuote> {
      return apiRequest<CommercialQuote>(`/commercial/quotes/${id}/`, { method: "GET" });
    },
    acceptQuote(id: string, payload: { terms_hash: string; consent_notice_version: string }): Promise<CommercialQuote> {
      return apiRequest<CommercialQuote>(`/commercial/quotes/${id}/accept/`, { method: "POST", body: JSON.stringify(payload) });
    },
  },

  // Phase 7: Finance & Insurance Enquiry Management and Partner Referrals
  financeInsurance: {
    buyer: {
      async listFinanceEnquiries(params?: { status?: string; page?: number; page_size?: number }): Promise<PaginatedFinanceEnquiries> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        const qs = query.toString();
        return apiRequest<PaginatedFinanceEnquiries>(`/marketplace/finance-enquiries/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getFinanceEnquiry(id: string): Promise<VehicleFinanceEnquiry> {
        return apiRequest<VehicleFinanceEnquiry>(`/marketplace/finance-enquiries/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async createFinanceEnquiry(data: CreateFinanceEnquiryPayload): Promise<VehicleFinanceEnquiry> {
        return apiRequest<VehicleFinanceEnquiry>("/marketplace/finance-enquiries/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async cancelFinanceEnquiry(id: string, reason?: string): Promise<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }>(`/marketplace/finance-enquiries/${id}/cancel/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason: reason || "" }),
        });
      },
      async listInsuranceEnquiries(params?: { status?: string; page?: number; page_size?: number }): Promise<PaginatedInsuranceEnquiries> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        const qs = query.toString();
        return apiRequest<PaginatedInsuranceEnquiries>(`/marketplace/insurance-enquiries/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getInsuranceEnquiry(id: string): Promise<VehicleInsuranceEnquiry> {
        return apiRequest<VehicleInsuranceEnquiry>(`/marketplace/insurance-enquiries/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async createInsuranceEnquiry(data: CreateInsuranceEnquiryPayload): Promise<VehicleInsuranceEnquiry> {
        return apiRequest<VehicleInsuranceEnquiry>("/marketplace/insurance-enquiries/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async cancelInsuranceEnquiry(id: string, reason?: string): Promise<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }>(`/marketplace/insurance-enquiries/${id}/cancel/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason: reason || "" }),
        });
      },
    },
    staff: {
      async getMetrics(): Promise<FinanceInsuranceMetrics> {
        return apiRequest<FinanceInsuranceMetrics>("/marketplace/admin/fi/metrics/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async listPartners(params?: { partner_type?: string; is_active?: boolean; search?: string; page?: number; page_size?: number }): Promise<PaginatedFIPartners> {
        const query = new URLSearchParams();
        if (params?.partner_type && params.partner_type !== "ALL") query.set("partner_type", params.partner_type);
        if (params?.is_active !== undefined) query.set("is_active", String(params.is_active));
        if (params?.search) query.set("search", params.search);
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        const qs = query.toString();
        return apiRequest<PaginatedFIPartners>(`/marketplace/admin/partners/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getPartner(id: string): Promise<FinanceInsurancePartner> {
        return apiRequest<FinanceInsurancePartner>(`/marketplace/admin/partners/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async createPartner(data: CreatePartnerPayload): Promise<FinanceInsurancePartner> {
        return apiRequest<FinanceInsurancePartner>("/marketplace/admin/partners/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async updatePartner(id: string, data: Partial<CreatePartnerPayload>): Promise<FinanceInsurancePartner> {
        return apiRequest<FinanceInsurancePartner>(`/marketplace/admin/partners/${id}/`, {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async togglePartnerStatus(id: string, isActive?: boolean, reason?: string): Promise<{ status: string; message: string; partner: FinanceInsurancePartner }> {
        return apiRequest<{ status: string; message: string; partner: FinanceInsurancePartner }>(`/marketplace/admin/partners/${id}/toggle-status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ is_active: isActive, reason: reason || "" }),
        });
      },
      async listFinanceEnquiries(params?: { status?: string; partner_id?: string; search?: string; page?: number; page_size?: number }): Promise<PaginatedFinanceEnquiries> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.partner_id) query.set("partner_id", params.partner_id);
        if (params?.search) query.set("search", params.search);
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        const qs = query.toString();
        return apiRequest<PaginatedFinanceEnquiries>(`/marketplace/admin/finance-enquiries/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getFinanceEnquiry(id: string): Promise<VehicleFinanceEnquiry> {
        return apiRequest<VehicleFinanceEnquiry>(`/marketplace/admin/finance-enquiries/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getEligibleFinancePartners(id: string): Promise<{ count: number; country: string; results: FinanceInsurancePartner[] }> {
        return apiRequest<{ count: number; country: string; results: FinanceInsurancePartner[] }>(`/marketplace/admin/finance-enquiries/${id}/eligible-partners/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async assignFinancePartner(id: string, data: AssignPartnerPayload): Promise<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }>(`/marketplace/admin/finance-enquiries/${id}/assign/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async referFinancePartner(id: string, notes?: string): Promise<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }>(`/marketplace/admin/finance-enquiries/${id}/refer/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ notes: notes || "" }),
        });
      },
      async updateFinanceStatus(id: string, data: UpdateEnquiryStatusPayload): Promise<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleFinanceEnquiry }>(`/marketplace/admin/finance-enquiries/${id}/update-status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async listInsuranceEnquiries(params?: { status?: string; partner_id?: string; search?: string; page?: number; page_size?: number }): Promise<PaginatedInsuranceEnquiries> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.partner_id) query.set("partner_id", params.partner_id);
        if (params?.search) query.set("search", params.search);
        if (params?.page) query.set("page", String(params.page));
        if (params?.page_size) query.set("page_size", String(params.page_size));
        const qs = query.toString();
        return apiRequest<PaginatedInsuranceEnquiries>(`/marketplace/admin/insurance-enquiries/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getInsuranceEnquiry(id: string): Promise<VehicleInsuranceEnquiry> {
        return apiRequest<VehicleInsuranceEnquiry>(`/marketplace/admin/insurance-enquiries/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getEligibleInsurancePartners(id: string): Promise<{ count: number; country: string; insurance_type: string; results: FinanceInsurancePartner[] }> {
        return apiRequest<{ count: number; country: string; insurance_type: string; results: FinanceInsurancePartner[] }>(`/marketplace/admin/insurance-enquiries/${id}/eligible-partners/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async assignInsurancePartner(id: string, data: AssignPartnerPayload): Promise<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }>(`/marketplace/admin/insurance-enquiries/${id}/assign/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async referInsurancePartner(id: string, notes?: string): Promise<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }>(`/marketplace/admin/insurance-enquiries/${id}/refer/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ notes: notes || "" }),
        });
      },
      async updateInsuranceStatus(id: string, data: UpdateEnquiryStatusPayload): Promise<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }> {
        return apiRequest<{ status: string; message: string; enquiry: VehicleInsuranceEnquiry }>(`/marketplace/admin/insurance-enquiries/${id}/update-status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(data),
        });
      },
      async listPartnerApplications(params?: { status?: string; page?: number }): Promise<{ count: number; results: PartnerApplication[] }> {
        const query = new URLSearchParams();
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.page) query.set("page", String(params.page));
        const qs = query.toString();
        return apiRequest<{ count: number; results: PartnerApplication[] }>(`/marketplace/admin/partner-applications/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async approvePartnerApplication(
        id: string,
        payload?: { review_notes?: string; sla_response_hours?: number; enable_portal?: boolean }
      ): Promise<{ status: string; message: string; application: PartnerApplication }> {
        return apiRequest<{ status: string; message: string; application: PartnerApplication }>(`/marketplace/admin/partner-applications/${id}/approve/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload || {}),
        });
      },
      async rejectPartnerApplication(
        id: string,
        review_notes: string
      ): Promise<{ status: string; message: string; application: PartnerApplication }> {
        return apiRequest<{ status: string; message: string; application: PartnerApplication }>(`/marketplace/admin/partner-applications/${id}/reject/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ review_notes }),
        });
      },
      async listPartnerInvites(partnerId: string): Promise<{ results: PartnerInviteRecord[] }> {
        return apiRequest<{ results: PartnerInviteRecord[] }>(`/marketplace/admin/partners/${partnerId}/invites/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async createPartnerInvite(
        partnerId: string,
        payload: { invited_email: string; intended_org_role: "OWNER" | "ADMIN" | "MEMBER" | "ANALYST"; enable_portal?: boolean }
      ): Promise<{ status: string; email_sent?: boolean; email_error?: string; message: string; invitation: PartnerInviteRecord; invite_token?: string }> {
        return apiRequest<{ status: string; email_sent?: boolean; email_error?: string; message: string; invitation: PartnerInviteRecord; invite_token?: string }>(
          `/marketplace/admin/partners/${partnerId}/invites/`,
          {
            method: "POST",
            requiresAuth: true,
            body: JSON.stringify(payload),
          }
        );
      },
      async revokePartnerInvite(inviteId: string): Promise<{ status: string; message: string; invitation: PartnerInviteRecord }> {
        return apiRequest<{ status: string; message: string; invitation: PartnerInviteRecord }>(`/marketplace/admin/partners/invites/${inviteId}/revoke/`, {
          method: "POST",
          requiresAuth: true,
        });
      },
      async controlPartnerPortal(
        partnerId: string,
        payload: { action: "suspend" | "reactivate" | "enable_portal" | "disable_portal"; reason?: string; portal_enabled?: boolean }
      ): Promise<{ status: string; partner: FinanceInsurancePartner }> {
        return apiRequest<{ status: string; partner: FinanceInsurancePartner }>(`/marketplace/admin/partners/${partnerId}/portal-access/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
      async listPartnerMembers(partnerId: string): Promise<{ results: PartnerTeamMember[] }> {
        return apiRequest<{ results: PartnerTeamMember[] }>(`/marketplace/admin/partners/${partnerId}/members/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async revokePartnerMember(partnerId: string, userId: string, reason?: string): Promise<{ status: string; message: string }> {
        return apiRequest<{ status: string; message: string }>(`/marketplace/admin/partners/${partnerId}/members/${userId}/revoke/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason: reason || "" }),
        });
      },
      async listQuotes(params?: { review_status?: string; enquiry_type?: string; page?: number }): Promise<{ count: number; results: PartnerQuoteSubmission[] }> {
        const query = new URLSearchParams();
        if (params?.review_status && params.review_status !== "ALL") query.set("review_status", params.review_status);
        if (params?.enquiry_type && params.enquiry_type !== "ALL") query.set("enquiry_type", params.enquiry_type);
        if (params?.page) query.set("page", String(params.page));
        const qs = query.toString();
        return apiRequest<{ count: number; results: PartnerQuoteSubmission[] }>(`/marketplace/admin/fi/quotes/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async approveQuote(
        quoteId: string,
        payload?: { review_notes?: string; buyer_visible_remarks?: string }
      ): Promise<{ status: string; message: string; quote: PartnerQuoteSubmission }> {
        return apiRequest<{ status: string; message: string; quote: PartnerQuoteSubmission }>(`/marketplace/admin/fi/quotes/${quoteId}/approve/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload || {}),
        });
      },
      async rejectQuote(
        quoteId: string,
        review_notes: string
      ): Promise<{ status: string; message: string; quote: PartnerQuoteSubmission }> {
        return apiRequest<{ status: string; message: string; quote: PartnerQuoteSubmission }>(`/marketplace/admin/fi/quotes/${quoteId}/reject/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ review_notes }),
        });
      },
    },
    applications: {
      async listMine(): Promise<{ results: PartnerApplication[] }> {
        return apiRequest<{ results: PartnerApplication[] }>("/marketplace/partner-applications/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async submit(payload: PartnerApplicationCreatePayload): Promise<{ status: string; message: string; application: PartnerApplication }> {
        return apiRequest<{ status: string; message: string; application: PartnerApplication }>("/marketplace/partner-applications/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
    },
    partner: {
      async getDashboard(): Promise<PartnerPortalDashboard> {
        return apiRequest<PartnerPortalDashboard>("/marketplace/partner/dashboard/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async listEnquiries(params?: { enquiry_type?: string; status?: string; search?: string }): Promise<{ count: number; results: PartnerPortalEnquiry[] }> {
        const query = new URLSearchParams();
        if (params?.enquiry_type && params.enquiry_type !== "ALL") query.set("enquiry_type", params.enquiry_type);
        if (params?.status && params.status !== "ALL") query.set("status", params.status);
        if (params?.search) query.set("search", params.search);
        const qs = query.toString();
        return apiRequest<{ count: number; results: PartnerPortalEnquiry[] }>(`/marketplace/partner/enquiries/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getEnquiry(enquiryType: "FINANCE" | "INSURANCE", id: string): Promise<PartnerPortalEnquiry> {
        return apiRequest<PartnerPortalEnquiry>(`/marketplace/partner/enquiries/${enquiryType.toLowerCase()}/${id}/`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async acceptEnquiry(enquiryType: "FINANCE" | "INSURANCE", id: string, notes?: string): Promise<{ status: string; enquiry: PartnerPortalEnquiry }> {
        return apiRequest<{ status: string; enquiry: PartnerPortalEnquiry }>(`/marketplace/partner/enquiries/${enquiryType.toLowerCase()}/${id}/accept/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ notes: notes || "" }),
        });
      },
      async declineEnquiry(enquiryType: "FINANCE" | "INSURANCE", id: string, reason: string): Promise<{ status: string; enquiry: PartnerPortalEnquiry }> {
        return apiRequest<{ status: string; enquiry: PartnerPortalEnquiry }>(`/marketplace/partner/enquiries/${enquiryType.toLowerCase()}/${id}/decline/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason }),
        });
      },
      async updateEnquiryStatus(
        enquiryType: "FINANCE" | "INSURANCE",
        id: string,
        payload: { new_status?: string; notes?: string }
      ): Promise<{ status: string; enquiry: PartnerPortalEnquiry }> {
        return apiRequest<{ status: string; enquiry: PartnerPortalEnquiry }>(`/marketplace/partner/enquiries/${enquiryType.toLowerCase()}/${id}/status/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
      async submitQuote(
        enquiryType: "FINANCE" | "INSURANCE",
        id: string,
        payload: PartnerQuoteCreatePayload
      ): Promise<{ status: string; message: string; quote: PartnerQuoteSubmission }> {
        return apiRequest<{ status: string; message: string; quote: PartnerQuoteSubmission }>(
          `/marketplace/partner/enquiries/${enquiryType.toLowerCase()}/${id}/quotes/`,
          {
            method: "POST",
            requiresAuth: true,
            body: JSON.stringify(payload),
          }
        );
      },
      async listQuotes(params?: { review_status?: string; page?: number }): Promise<{ count: number; results: PartnerQuoteSubmission[] }> {
        const query = new URLSearchParams();
        if (params?.review_status && params.review_status !== "ALL") query.set("review_status", params.review_status);
        if (params?.page) query.set("page", String(params.page));
        const qs = query.toString();
        return apiRequest<{ count: number; results: PartnerQuoteSubmission[] }>(`/marketplace/partner/quotes/${qs ? `?${qs}` : ""}`, {
          method: "GET",
          requiresAuth: true,
        });
      },
      async getProfile(): Promise<FinanceInsurancePartner> {
        return apiRequest<FinanceInsurancePartner>("/marketplace/partner/profile/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async updateProfile(payload: {
        contact_name?: string;
        contact_email?: string;
        contact_phone?: string;
        website?: string;
        notes?: string;
      }): Promise<FinanceInsurancePartner> {
        return apiRequest<FinanceInsurancePartner>("/marketplace/partner/profile/", {
          method: "PATCH",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
      async getTeam(): Promise<{ members: PartnerTeamMember[]; invites: PartnerInviteRecord[] }> {
        return apiRequest<{ members: PartnerTeamMember[]; invites: PartnerInviteRecord[] }>("/marketplace/partner/team/", {
          method: "GET",
          requiresAuth: true,
        });
      },
      async inviteTeamMember(payload: { invited_email: string; intended_org_role: "ADMIN" | "MEMBER" | "ANALYST" }): Promise<{
        status: string;
        email_sent?: boolean;
        email_error?: string;
        message: string;
        invitation: PartnerInviteRecord;
        invite_token?: string;
      }> {
        return apiRequest<{ status: string; email_sent?: boolean; email_error?: string; message: string; invitation: PartnerInviteRecord; invite_token?: string }>("/marketplace/partner/team/", {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify(payload),
        });
      },
      async revokeTeamMember(userId: string, reason?: string): Promise<{ status: string; message: string }> {
        return apiRequest<{ status: string; message: string }>(`/marketplace/partner/team/${userId}/revoke/`, {
          method: "POST",
          requiresAuth: true,
          body: JSON.stringify({ reason: reason || "" }),
        });
      },
      async revokeTeamInvite(inviteId: string): Promise<{ status: string; invitation: PartnerInviteRecord }> {
        return apiRequest<{ status: string; invitation: PartnerInviteRecord }>(`/marketplace/partner/team/invites/${inviteId}/revoke/`, {
          method: "POST",
          requiresAuth: true,
        });
      },
    },
  },
  regions: {
    async getConfig(): Promise<{
      supported_countries: Array<{
        country_code: string;
        name?: string;
        country_name?: string;
        default_currency: string;
        currency_symbol?: string;
        currency_exponent?: number;
        currency_minor_exponent?: number;
        default_odometer_unit?: string;
        odometer_unit?: string;
        checkout_enabled?: boolean;
        checkout_supported?: boolean;
        tax_ready?: boolean;
        provider_ready?: boolean;
        is_initial_priority?: boolean;
        payment_config?: {
          primary_provider?: string;
          supported_currencies?: string[];
          domestic_methods?: string[];
          merchant_eligible?: boolean;
        };
        tax_config?: Record<string, unknown>;
      }>;
      priority_countries?: Array<{
        country_code: string;
        name?: string;
        country_name?: string;
        default_currency: string;
        currency_symbol?: string;
        currency_exponent?: number;
        default_odometer_unit?: string;
        checkout_enabled?: boolean;
        tax_ready?: boolean;
        provider_ready?: boolean;
        payment_config?: {
          primary_provider?: string;
          supported_currencies?: string[];
          domestic_methods?: string[];
          merchant_eligible?: boolean;
        };
      }>;
      global_countries?: Array<{
        country_code: string;
        name?: string;
        country_name?: string;
        default_currency: string;
        currency_symbol?: string;
        currency_exponent?: number;
        default_odometer_unit?: string;
        checkout_enabled?: boolean;
        tax_ready?: boolean;
        provider_ready?: boolean;
        payment_config?: {
          primary_provider?: string;
          supported_currencies?: string[];
          domestic_methods?: string[];
          merchant_eligible?: boolean;
        };
      }>;
      exchange_rates?: Record<string, Record<string, string>>;
    }> {
      return apiRequest("/regions/", {
        method: "GET",
        requiresAuth: false,
      });
    },
    async detect(): Promise<{
      suggested_country: string | null;
      suggested_currency: string | null;
      detection_source: string;
      ip_suggested_country?: string | null;
      preferred_country?: string | null;
      preferred_currency?: string | null;
      resolved_country?: string | null;
      resolved_currency?: string | null;
      currency_exponent?: number | null;
      checkout_enabled?: boolean;
    }> {
      return apiRequest("/regions/detect/", {
        method: "GET",
        requiresAuth: false,
      });
    },
    async getAdminReadiness(): Promise<AdminRegionalReadinessResponse> {
      return apiRequest<AdminRegionalReadinessResponse>("/regions/admin/readiness/", {
        method: "GET",
      });
    },
  },
  searchV1: {
    async query(payload: {
      query: string;
      market_id?: string;
      presentment_country?: string;
      currency?: string;
      category?: string;
      location?: { city?: string; postcode?: string; geohash?: string; radius_km?: number };
      filters?: Record<string, unknown>;
      sort?: "relevance" | "price_asc" | "price_desc" | "newest";
      page?: number;
      page_size?: number;
      include_sponsored?: boolean;
      request_external_sourcing?: boolean;
    }): Promise<SearchV1QueryResponse> {
      const origin = getBackendOrigin();
      return apiRequest<SearchV1QueryResponse>(`${origin}/api/search/v1/query`, {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },
    async createSourcingRequest(payload: {
      query: string;
      category?: string;
      market_id?: string;
      search_id?: string;
      customer_consent_external_sourcing: boolean;
      idempotency_key?: string;
    }): Promise<SearchV1SourcingStatus> {
      const origin = getBackendOrigin();
      return apiRequest<SearchV1SourcingStatus>(`${origin}/api/search/v1/sourcing-requests`, {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },
    async getSourcingRequest(requestId: string, accessToken?: string): Promise<SearchV1SourcingStatus> {
      const origin = getBackendOrigin();
      return apiRequest<SearchV1SourcingStatus>(`${origin}/api/search/v1/sourcing-requests/${requestId}/`, {
        method: "GET",
        requiresAuth: false,
        ...(accessToken ? { headers: { "X-Sourcing-Token": accessToken } } : {}),
      });
    },
    async optOutSourcingRequest(requestId: string, accessToken?: string): Promise<SearchV1SourcingStatus> {
      const origin = getBackendOrigin();
      return apiRequest<SearchV1SourcingStatus>(`${origin}/api/search/v1/sourcing-requests/${requestId}/opt-out/`, {
        method: "POST",
        requiresAuth: false,
        ...(accessToken ? { headers: { "X-Sourcing-Token": accessToken } } : {}),
        body: JSON.stringify({}),
      });
    },
    async createConsentReceipt(payload: {
      sourcing_request_id?: string;
      named_recipient_type: string;
      named_recipient_id: string;
      named_recipient_name: string;
      information_categories: string[];
      purpose: string;
      commercial_relationship: string;
      policy_version?: string;
      granted: boolean;
    }): Promise<{ consent_receipt_id: string; granted: boolean; receipt_hash: string }> {
      const origin = getBackendOrigin();
      return apiRequest(`${origin}/api/referrals/v1/consents`, {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },
    async createReferralIntent(payload: {
      partner_agreement_id: string;
      transaction_mode: "T1" | "T2" | "T3" | "T4";
      market_country: string;
      search_id?: string;
      partner_offer_id?: string;
      consent_receipt_id?: string;
      lead_payload_summary?: Record<string, unknown>;
    }): Promise<{ attribution_id: string; hmac_signature: string; transaction_mode: string; lead_delivery_status: string }> {
      const origin = getBackendOrigin();
      return apiRequest(`${origin}/api/referrals/v1/intents`, {
        method: "POST",
        requiresAuth: false,
        body: JSON.stringify(payload),
      });
    },
  },
};

export interface PartPresentmentSummary {
  presentment_country: string;
  presentment_currency: string;
  presentment_price: string | null;
  presentment_total_price: string | null;
  presentment_tax_amount: string | null;
  presentment_tax_scheme: string;
  presentment_tax_rate: string | null;
  presentment_is_converted: boolean;
  presentment_source_currency: string | null;
  presentment_source_price?: string | null;
  exchange_rate?: string | null;
  cross_border_purchasable: boolean;
}

export interface SearchV1ResultItem {
  result_type: "SPARE_PART" | "VEHICLE" | "WORKSHOP" | "PARTNER_OFFER" | "FINANCE_INSURANCE_PARTNER" | "FLEET_B2B_VEHICLE";
  listing_id: string;
  id: string;
  title: string;
  brand?: string;
  mpn?: string;
  masked_vin?: string | null;
  masked_registration?: string | null;
  price?: string | null;
  total_price?: string | null;
  presentment?: PartPresentmentSummary | null;
  currency?: string | null;
  country?: string | null;
  odometer_unit?: string | null;
  mileage?: number | null;
  city?: string | null;
  location_city?: string | null;
  availability_status: string;
  availability_confirmed: boolean;
  availability_note?: string | null;
  transaction_mode?: "T1" | "T2" | "T3" | "T4" | "T5";
  external_checkout_url?: string;
  fitment?: { status: string; qualifications?: string; warning?: string } | null;
  seller: { seller_type: string; display_name: string; organisation_id: string | null; is_verified: boolean };
  seller_verified: boolean;
  source_type: string;
  source_label: string;
  is_sponsored: boolean;
  organic_score: number | null;
  ranking_explanation: { factors: string[]; commission_weight: number };
}

export interface SearchV1SourcingStatus {
  sourcing_request_id: string;
  access_token?: string;
  status: string;
  category: string;
  market_country: string;
  opted_out: boolean;
  retry_after_seconds: number;
  blocked_reason: string | null;
  candidates_identified_count: number;
  customer_message: string;
}

export interface SearchV1QueryResponse {
  search_id: string;
  stage: "INTERNAL_COMPLETE" | "EXTERNAL_PENDING" | "DEGRADED";
  degraded?: boolean;
  degraded_reason?: string;
  customer_message?: string;
  results: SearchV1ResultItem[];
  sponsored: SearchV1ResultItem[];
  coverage: {
    status: "SUFFICIENT" | "INSUFFICIENT";
    threshold_version: string;
    required_count: number;
    viable_count: number;
    total_eligible_count: number;
    reason_codes: string[];
    customer_message: string | null;
  };
  external_discovery: {
    invoked: boolean;
    permitted: boolean;
    sourcing_request_id?: string;
    retry_after_seconds?: number;
    reason?: string;
  };
  policy_version: string;
}

function commercialQuery(params?: Record<string, string>): string {
  if (!params) return "";
  const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value !== "" && value !== undefined));
  const text = query.toString();
  return text ? `?${text}` : "";
}

// ==========================================
// Phase 4 Support & Ticketing Type Definitions
// ==========================================

export type SupportTicketCategory =
  | "GENERAL_INQUIRY"
  | "ORDER_ISSUE"
  | "PART_COMPATIBILITY"
  | "WORKSHOP_BOOKING"
  | "PAYMENT_BILLING"
  | "ACCOUNT_SECURITY"
  | "RETURNS_ASSISTANCE"
  | "TECHNICAL_SUPPORT";

export type SupportTicketPriority = "LOW" | "MEDIUM" | "HIGH" | "CRITICAL";

export type SupportTicketStatus =
  | "OPEN"
  | "IN_PROGRESS"
  | "WAITING_FOR_CUSTOMER"
  | "RESOLVED"
  | "CLOSED";

export interface SupportTicketAttachment {
  id: string;
  file_name: string;
  file_size: number;
  content_type: string;
  is_internal: boolean;
  download_url: string;
  uploader_email: string;
  created_at: string;
}

export interface SupportTicketMessage {
  id: string;
  sender_type: "CUSTOMER" | "STAFF" | "SYSTEM";
  sender_email: string;
  sender_name: string;
  message: string;
  is_internal_note: boolean;
  attachments?: SupportTicketAttachment[];
  created_at: string;
}

export interface SupportTicketActivity {
  id: string;
  activity_type: string;
  actor_email: string;
  actor_name: string;
  old_value?: string;
  new_value?: string;
  notes?: string;
  created_at: string;
}

export interface SupportTicketUserBasic {
  id: string;
  email: string;
  full_name: string;
  role?: string;
}

export interface SupportTicketSummary {
  id: string;
  ticket_number: string;
  subject: string;
  category: SupportTicketCategory;
  category_display?: string;
  priority: SupportTicketPriority;
  priority_display?: string;
  status: SupportTicketStatus;
  status_display?: string;
  is_confidential: boolean;
  order_reference?: string;
  first_response_due_at?: string | null;
  resolution_due_at?: string | null;
  first_responded_at?: string | null;
  resolved_at?: string | null;
  closed_at?: string | null;
  sla_breached: boolean;
  is_first_response_overdue: boolean;
  is_resolution_overdue: boolean;
  is_escalated: boolean;
  escalation_stage: number;
  reopen_count: number;
  customer?: SupportTicketUserBasic;
  assigned_to?: SupportTicketUserBasic | null;
  last_customer_activity_at?: string;
  last_agent_activity_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SupportTicketDetail extends SupportTicketSummary {
  description: string;
  resolution_summary?: string;
  resolved_by?: SupportTicketUserBasic | null;
  escalated_at?: string | null;
  escalation_reason?: string;
  messages: SupportTicketMessage[];
  activities?: SupportTicketActivity[];
  attachments?: SupportTicketAttachment[];
}

export interface SupportMetrics {
  open: number;
  in_progress: number;
  waiting_for_customer: number;
  resolved: number;
  closed: number;
  total_active: number;
  sla_breached_count: number;
  first_response_overdue_count: number;
  resolution_overdue_count: number;
  escalated_count: number;
  unassigned_count: number;
  my_tickets_count: number;
}

export interface SupportStaffMember {
  id: string;
  email: string;
  full_name: string;
  role: string;
  department?: string;
  active_tickets_count: number;
}

export interface CreateSupportTicketPayload {
  subject: string;
  category?: SupportTicketCategory;
  priority?: SupportTicketPriority;
  description: string;
  order_reference?: string;
  is_confidential?: boolean;
}

export interface SendSupportMessagePayload {
  message: string;
  is_internal_note?: boolean;
}

export interface UpdateSupportStatusPayload {
  status: SupportTicketStatus;
  resolution_summary?: string;
  notes?: string;
}

export interface EscalateSupportTicketPayload {
  reason: string;
  stage?: number;
}

// ==========================================
// Phase 2 Type Definitions
// ==========================================

export interface SellerApplication {
  id: string;
  user: string;
  user_email: string;
  user_full_name: string;
  organisation?: string | null;
  organisation_name?: string | null;
  business_name: string;
  trading_name?: string;
  business_type: string;
  business_type_display?: string;
  requested_roles?: string[];
  registration_number?: string;
  vat_number?: string;
  contact_name: string;
  contact_email: string;
  contact_phone: string;
  business_address_line1: string;
  business_address_line2?: string;
  business_city: string;
  business_state_province?: string;
  business_postal_code: string;
  business_country: string;
  status: "DRAFT" | "PENDING" | "APPROVED" | "REJECTED";
  status_display?: string;
  rejection_reason?: string;
  submitted_at?: string | null;
  reviewed_at?: string | null;
  reviewed_by?: string | null;
  reviewed_by_email?: string | null;
  created_at: string;
  updated_at: string;
}

export interface SellerApplicationCreateUpdatePayload {
  organisation?: string | null;
  business_name: string;
  trading_name?: string;
  business_type?: string;
  requested_roles?: string[];
  registration_number?: string;
  vat_number?: string;
  contact_name?: string;
  contact_email?: string;
  contact_phone?: string;
  business_address_line1?: string;
  business_address_line2?: string;
  business_city?: string;
  business_state_province?: string;
  business_postal_code?: string;
  business_country?: string;
}

export interface VehicleMake {
  id: string;
  name: string;
  country_of_origin?: string;
  is_active: boolean;
  models_count?: number;
}

export interface VehicleModel {
  id: string;
  make: string;
  make_name?: string;
  name: string;
  year_start?: number | null;
  year_end?: number | null;
  image_url?: string;
  body_type?: string;
  is_active: boolean;
  variants_count?: number;
}

export interface VehicleVariant {
  id: string;
  model: string;
  model_name?: string;
  make_name?: string;
  name: string;
  display_name?: string;
  year: number;
  engine_code?: string;
  fuel_type: string;
  transmission: string;
  power_bhp?: number | null;
  drivetrain?: string;
  is_active: boolean;
}

export interface VehicleCatalogueApplication {
  id: string;
  seller: string;
  seller_name: string;
  make?: string | null;
  make_name: string;
  model_name: string;
  year_start: number;
  year_end?: number | null;
  variant_name?: string;
  year?: number | null;
  fuel_type?: string;
  transmission?: string;
  body_type?: string;
  engine_code?: string;
  power_bhp?: number | null;
  engine_capacity_cc?: number | null;
  primary_image_url?: string;
  images?: string[];
  notes?: string;
  status: "PENDING" | "APPROVED" | "REJECTED" | "CHANGES_REQUESTED";
  rejection_reason?: string;
  admin_notes?: string;
  reviewed_by?: string | null;
  reviewed_by_name?: string | null;
  reviewed_at?: string | null;
  created_model?: string | null;
  created_model_name?: string | null;
  created_variant?: string | null;
  created_variant_display?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateVehicleCatalogueApplicationPayload {
  make?: string | null;
  make_name: string;
  model_name: string;
  year_start: number;
  year_end?: number | null;
  variant_name?: string;
  year?: number | null;
  fuel_type?: string;
  transmission?: string;
  body_type?: string;
  engine_code?: string;
  power_bhp?: number | null;
  engine_capacity_cc?: number | null;
  primary_image_url?: string;
  images?: string[];
  notes?: string;
}

export interface ReviewCatalogueApplicationPayload {
  action: "APPROVE" | "REJECT" | "REQUEST_CHANGES";
  rejection_reason?: string;
  admin_notes?: string;
}

export interface CataloguePhotoProposal {
  id: string;
  model: string;
  model_name: string;
  make_name: string;
  current_image_url?: string;
  seller: string;
  seller_name: string;
  proposed_image_url: string;
  notes?: string;
  status: "PENDING" | "APPROVED" | "REJECTED" | "CHANGES_REQUESTED";
  rejection_reason?: string;
  admin_notes?: string;
  reviewed_by?: string | null;
  reviewed_by_name?: string | null;
  reviewed_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateCataloguePhotoProposalPayload {
  model: string;
  proposed_image_url: string;
  notes?: string;
}

export interface ReviewCataloguePhotoProposalPayload {
  action: "APPROVE" | "REJECT";
  rejection_reason?: string;
  admin_notes?: string;
}

export interface PartCategory {
  id: string;
  name: string;
  slug: string;
  description?: string;
  parent?: string | null;
  parent_name?: string | null;
  subcategories?: PartCategory[];
  is_active: boolean;
}

export interface PartCompatibilityItem {
  id: string;
  part: string;
  vehicle_variant: string;
  vehicle_display?: string;
  is_direct_fit: boolean;
  fitment_notes?: string;
  position?: string;
  model_year_from?: number | null;
  model_year_to?: number | null;
}

export interface PartSummary {
  id: string;
  name: string;
  part_number: string;
  mpn?: string;
  category: string;
  category_name?: string;
  brand: string;
  oem_numbers?: string[];
  is_universal: boolean;
  is_active: boolean;
  compatibilities_count?: number;
}

export interface PartDetail extends PartSummary {
  description?: string;
  technical_specs?: Record<string, unknown>;
  primary_image_url?: string;
  compatibilities?: PartCompatibilityItem[];
  created_at: string;
  updated_at: string;
}

export interface FitmentEvaluation {
  outcome: "CONFIRMED_FIT" | "CONDITIONAL_FIT" | "DOES_NOT_FIT" | "UNKNOWN";
  is_compatible: boolean;
  confidence?: string;
  evidence_level?: string;
  reason?: string;
  qualifications?: string;
  notes?: string;
  position?: string;
  details?: Record<string, unknown>;
  vehicle_info?: string;
}

export interface GarageVehicle {
  id: string;
  user: string;
  user_email: string;
  vehicle_variant?: string | null;
  variant_display?: string | null;
  registration_plate?: string;
  vin?: string;
  nickname?: string;
  make: string;
  model: string;
  year: number;
  trim?: string;
  engine_code?: string;
  fuel_type?: string;
  transmission?: string;
  power_bhp?: number | null;
  color?: string;
  current_odometer?: number;
  odometer_unit: string;
  country?: string;
  currency?: string;
  mot_status: string;
  mot_expiry_date?: string | null;
  mot_data_source?: string;
  active_recalls_count: number;
  recalls_data_source?: string;
  ownership_status: string;
  primary_image_url?: string;
  is_primary: boolean;
  is_archived?: boolean;
  archived_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface AddGarageVehiclePayload {
  vehicle_variant?: string;
  make?: string;
  model?: string;
  year?: number;
  trim?: string;
  registration_plate?: string;
  vin?: string;
  nickname?: string;
  engine_code?: string;
  fuel_type?: string;
  transmission?: string;
  power_bhp?: number;
  color?: string;
  current_odometer?: number;
  odometer_unit?: string;
  is_primary?: boolean;
}

export type ServiceRecordSource = "PLATFORM_VERIFIED" | "BUYER_ENTERED";

export interface ServiceRecordTask {
  id: string;
  description: string;
  status: string;
  actual_labour_minutes?: number;
}

export interface ServiceRecordPart {
  id: string;
  part_name: string;
  part_number?: string;
  quantity: string;
}

export interface VehicleServiceRecord {
  id: string;
  vehicle: string;
  vehicle_registration_plate?: string;
  work_order?: string | null;
  work_order_number?: string | null;
  workshop?: string | null;
  workshop_name?: string;
  service_centre_name?: string;
  service_title: string;
  service_type: string;
  description?: string;
  service_date: string;
  odometer_reading?: number | null;
  odometer_unit: string;
  total_cost?: string | null;
  currency: string;
  record_source: ServiceRecordSource;
  is_verified: boolean;
  notes?: string;
  work_order_tasks?: ServiceRecordTask[];
  work_order_parts?: ServiceRecordPart[];
  created_at: string;
  updated_at: string;
}

export interface CreateServiceRecordPayload {
  service_title: string;
  service_date: string;
  service_type?: string;
  service_centre_name?: string;
  odometer_reading?: number | null;
  odometer_unit?: string;
  total_cost?: string | number | null;
  currency?: string;
  description?: string;
  notes?: string;
}

export interface UpdateServiceRecordPayload {
  service_title?: string;
  service_date?: string;
  service_type?: string;
  service_centre_name?: string;
  odometer_reading?: number | null;
  odometer_unit?: string;
  total_cost?: string | number | null;
  currency?: string;
  description?: string;
  notes?: string;
}


// ==========================================
// Marketplace Types
// ==========================================

export interface MarketplaceVehicleListing {
  id: string;
  seller?: string;
  seller_name?: string;
  organisation?: string | null;
  organisation_name?: string | null;
  title: string;
  make: string;
  make_name: string;
  model: string;
  model_name: string;
  variant?: string | null;
  variant_name?: string | null;
  variant_details?: VehicleVariant | null;
  year: number;
  registration_number?: string;
  vin?: string;
  masked_vin?: string;
  masked_registration?: string;
  mileage: number;
  fuel_type: string;
  transmission: string;
  body_type?: string;
  price: string | number;
  currency: string;
  country?: string | null;
  odometer_unit?: string | null;
  quoted_price?: string;
  presentment?: PartPresentmentSummary | null;
  condition: string;
  description?: string;
  primary_image_url?: string;
  images?: string[];
  location_city?: string;
  location_postcode?: string;
  status: "DRAFT" | "PENDING_APPROVAL" | "APPROVED" | "REJECTED" | "CHANGES_REQUESTED";
  availability_status?: "AVAILABLE" | "RESERVED" | "SOLD";
  seller_info?: SellerPublicInfo;
  submitted_at?: string;
  reviewed_at?: string | null;
  reviewed_by?: string | null;
  reviewed_by_name?: string | null;
  rejection_reason?: string;
  admin_notes?: string;
  dealer_pricing?: {
    is_dealer: boolean;
    tier?: string;
    retail_price?: string;
    dealer_unit_price?: string;
    discount_percentage?: number;
    discount_amount?: string;
    min_quantity?: number;
    volume_breaks?: B2BVolumeBreak[];
  } | null;
  created_at: string;
  updated_at: string;
}

export interface BuyerFavouriteVehicle {
  id: string;
  vehicle_id: string;
  vehicle: MarketplaceVehicleListing;
  is_available: boolean;
  created_at: string;
}

export interface BuyerFavouritePart {
  id: string;
  part_id: string;
  part: MarketplacePartListing;
  is_available: boolean;
  created_at: string;
}


export interface FitmentVerificationItem {
  variant_id: string;
  display_name: string;
  status: "VERIFIED" | "CONDITIONAL" | "CONFLICT" | "SELLER_CLAIMED" | "UNKNOWN";
  qualifications: string;
  source: "CATALOGUE" | "SELLER" | "NONE";
}

export interface FitmentSummary {
  verified: number;
  conditional: number;
  seller_claimed: number;
  conflict: number;
}

export interface BuyerPartFitment {
  status: "VERIFIED" | "CONDITIONAL" | "CONFLICT" | "SELLER_CLAIMED" | "UNKNOWN";
  qualifications: string;
  source: "CATALOGUE" | "SELLER" | "NONE";
}

export interface TaxBreakdown {
  tax_scheme?: "GST" | "VAT" | string;
  price_before_gst: string | number;
  price_before_tax?: string | number;
  gst_rate: string | number;
  vat_rate?: string | number;
  gst_amount: string | number;
  vat_amount?: string | number;
  total_price: string | number;
  tax_type?:
  | "INTRA_STATE"
  | "INTER_STATE"
  | "NONE"
  | "UK_VAT"
  | "ZERO_RATED"
  | "OUTSIDE_SCOPE"
  | "UNREGISTERED"
  | "BLOCKED"
  | string;
  document_type?: string;
  statutory_category?: string;
  can_collect_tax?: boolean;
  requires_tax_review?: boolean;
  is_interstate?: boolean;
  place_of_supply?: string;
  seller_state?: string;
  cgst_rate?: string | number;
  cgst_amount?: string | number;
  sgst_rate?: string | number;
  sgst_amount?: string | number;
  igst_rate?: string | number;
  igst_amount?: string | number;
}

export interface HsnClassificationOption {
  hsn_code: string;
  description: string;
  schedule: string;
  standard_rate: string;
  allowed_rates: string[];
  permitted_rates?: string[];
  is_verified: boolean;
  legal_reference: string;
  notes: string;
}

export interface GSTOptionsResponse {
  status: string;
  count: number;
  options?: HsnClassificationOption[];
  hsn_options: HsnClassificationOption[];
  standard_slabs: string[];
}

export interface OrderCheckoutItemPayload {
  listing_id: string;
  quantity: number;
}

export type AddressLabelType = "HOME" | "OFFICE" | "OTHER";

export interface DeliveryAddress {
  id: string;
  label: AddressLabelType;
  custom_label: string;
  recipient_name: string;
  phone_number: string;
  address_line1: string;
  address_line2: string;
  city: string;
  state: string;
  postal_code: string;
  country: string;
  country_code: string;
  is_default: boolean;
  is_checkout_eligible: boolean;
  created_at: string;
  updated_at: string;
}

export interface CreateDeliveryAddressPayload {
  label?: AddressLabelType;
  custom_label?: string;
  recipient_name: string;
  phone_number: string;
  address_line1: string;
  address_line2?: string;
  city: string;
  state: string;
  postal_code: string;
  country: string;
  country_code?: string;
  is_default?: boolean;
}

export type UpdateDeliveryAddressPayload = Partial<CreateDeliveryAddressPayload>;

export interface OrderCheckoutPayload {
  items: OrderCheckoutItemPayload[];
  place_of_supply?: string;
  currency?: string;
  payment_method?: "ONLINE" | "COD";
  preview_only?: boolean;
  expected_total_amount?: string | number;
  idempotency_key?: string;
  shipping_address_id?: string | null;
  save_address?: boolean;
  address_label?: AddressLabelType;
  custom_address_label?: string;
  shipping_name?: string;
  shipping_phone?: string;
  shipping_address_line1?: string;
  shipping_address_line2?: string;
  shipping_city?: string;
  shipping_state?: string;
  shipping_postal_code?: string;
  shipping_country?: string;
  return_url?: string;
  cancel_url?: string;
}

export interface PlatformOrderItem {
  id: string;
  listing?: string | null;
  listing_id?: string | null;
  seller_id?: string | null;
  seller_name?: string | null;
  item_type: string;
  title: string;
  brand: string;
  mpn?: string;
  hsn_code?: string;
  gst_rate?: string | number;
  is_tax_verified?: boolean;
  unit_price: string | number;
  quantity: number;
  taxable_amount: string | number;
  cgst_amount: string | number;
  sgst_amount: string | number;
  igst_amount: string | number;
  tax_amount: string | number;
  total_amount: string | number;
  is_reviewed?: boolean;
  review?: PlatformProductReview | null;
}

export interface PlatformTrackingEvent {
  id: string;
  status: string;
  status_display?: string;
  location?: string;
  description: string;
  event_timestamp: string;
  external_checkpoint_id?: string;
  created_at: string;
}

export interface PlatformShipmentItem {
  id: string;
  order_item: string;
  order_item_id: string;
  listing_title: string;
  listing_brand: string;
  listing_mpn: string;
  quantity: number;
  created_at: string;
}

export interface PlatformShipment {
  id: string;
  shipment_number: string;
  order: string;
  order_number: string;
  seller_id: string;
  seller_name: string;
  organisation_name?: string | null;
  carrier: string;
  carrier_display?: string;
  carrier_name?: string;
  tracking_number: string;
  tracking_url?: string;
  status: "CREATED" | "DISPATCHED" | "IN_TRANSIT" | "OUT_FOR_DELIVERY" | "DELIVERED" | "FAILED_DELIVERY" | "RETURNED" | "CANCELLED";
  status_display?: string;
  dispatched_at?: string | null;
  delivered_at?: string | null;
  estimated_delivery_at?: string | null;
  delivery_notes?: string;
  items: PlatformShipmentItem[];
  tracking_events: PlatformTrackingEvent[];
  created_at: string;
  updated_at: string;
}

export interface CarrierOption {
  code: string;
  name: string;
}

export interface AvailableCarriersResponse {
  country: string;
  count: number;
  carriers: CarrierOption[];
}

export interface CreateShipmentPayload {
  carrier: string;
  carrier_name?: string;
  tracking_number?: string;
  tracking_url?: string;
  estimated_delivery_at?: string | null;
  delivery_notes?: string;
  dispatch_immediately?: boolean;
  items: Array<{
    order_item_id: string;
    quantity: number;
  }>;
}

export interface UpdateShipmentStatusPayload {
  status: string;
  location?: string;
  description?: string;
  carrier_reference?: string;
}

export interface CreateTrackingEventPayload {
  status?: string;
  description: string;
  location?: string;
  event_timestamp?: string;
  external_checkpoint_id?: string;
}

export interface PlatformOrder {
  id: string;
  order_number: string;
  idempotency_key?: string | null;
  buyer_email: string;
  buyer_name: string;
  status: string;
  payment_method: "ONLINE" | "COD";
  payment_status: "PENDING" | "AUTHORIZED" | "PAID" | "FAILED" | "CANCELLED" | "EXPIRED" | "REFUNDED";
  payment_reference?: string | null;
  paid_at?: string | null;
  cod_collection_status: "NOT_APPLICABLE" | "PENDING" | "AWAITING_COLLECTION" | "COLLECTED" | "FAILED_COLLECTION" | "CANCELLED";
  cod_collected_at?: string | null;
  cod_collected_by?: string | null;
  cod_collection_notes?: string;
  currency: string;
  quoted_price?: string;
  place_of_supply: string;
  seller_state: string;
  shipping_name: string;
  shipping_phone: string;
  shipping_address_line1: string;
  shipping_address_line2?: string;
  shipping_city: string;
  shipping_state: string;
  shipping_postal_code: string;
  shipping_country: string;
  subtotal_taxable_amount: string | number;
  cgst_amount: string | number;
  sgst_amount: string | number;
  igst_amount: string | number;
  total_tax_amount: string | number;
  total_amount: string | number;
  items: PlatformOrderItem[];
  shipments?: PlatformShipment[];
  return_requests?: PlatformReturnRequest[];
  refunds?: PlatformRefund[];
  disputes?: PlatformDispute[];
  created_at: string;
  updated_at?: string;
}

export interface SellerOrder {
  id: string;
  order_number: string;
  buyer_email: string;
  buyer_name: string;
  status: string;
  payment_method: "ONLINE" | "COD";
  payment_status: "PENDING" | "AUTHORIZED" | "PAID" | "FAILED" | "CANCELLED" | "EXPIRED" | "REFUNDED";
  payment_reference?: string | null;
  paid_at?: string | null;
  cod_collection_status: "NOT_APPLICABLE" | "PENDING" | "AWAITING_COLLECTION" | "COLLECTED" | "FAILED_COLLECTION" | "CANCELLED";
  currency: string;
  quoted_price?: string;
  place_of_supply: string;
  seller_state: string;
  shipping_name: string;
  shipping_phone: string;
  shipping_address_line1: string;
  shipping_address_line2?: string;
  shipping_city: string;
  shipping_state: string;
  shipping_postal_code: string;
  shipping_country: string;
  seller_subtotal_taxable_amount: string | number;
  seller_cgst_amount: string | number;
  seller_sgst_amount: string | number;
  seller_igst_amount: string | number;
  seller_total_tax_amount: string | number;
  seller_total_amount: string | number;
  seller_item_count: number;
  items: PlatformOrderItem[];
  shipments?: PlatformShipment[];
  return_requests?: PlatformReturnRequest[];
  refunds?: PlatformRefund[];
  disputes?: PlatformDispute[];
  created_at: string;
  updated_at?: string;
}

export interface PaymentMethodOption {
  code: "ONLINE" | "COD";
  provider: "RAZORPAY" | "STRIPE" | "COD";
  name: string;
  currency: string;
  quoted_price?: string;
  is_available: boolean;
  reason?: string | null;
  // ENG-01: machine-readable reason when unavailable (e.g. MARKET_NOT_SPECIFIED, CURRENCY_NOT_SUPPORTED)
  reason_code?: string | null;
  description: string;
  methods_info?: Record<string, unknown>;
}

export interface AvailablePaymentMethodsResponse {
  status: string;
  country: string;
  currency: string;
  quoted_price?: string;
  amount: string;
  payment_methods: PaymentMethodOption[];
}

export interface PaymentSessionResponse {
  provider: "RAZORPAY" | "STRIPE" | "COD";
  payment_method: "ONLINE" | "COD";
  amount: string;
  currency: string;
  quoted_price?: string;
  provider_order_id?: string;
  key_id?: string;
  publishable_key?: string;
  client_secret?: string;
  payment_status?: string;
  cod_collection_status?: string;
  message?: string;
  expires_at?: string;
  expires_in_seconds?: number;
  is_expired?: boolean;
  checkout_url?: string;
  url?: string;
  session_id?: string;
  amount_minor?: number;
  is_available?: boolean;
  is_test_mode?: boolean;
  error?: string;
}

export interface PaymentVerifyPayload {
  razorpay_payment_id?: string;
  razorpay_order_id?: string;
  razorpay_signature?: string;
  payment_intent_id?: string;
  stripe_payment_intent_id?: string;
  session_id?: string;
  checkout_session_id?: string;
  client_secret?: string;
  amount?: string | number;
  currency?: string;
}

export interface PaymentVerifyResponse {
  status: "success" | "failed";
  message?: string;
  error?: string;
  payment_reference?: string;
  payment_status: string;
  order?: PlatformOrder;
  extra?: Record<string, unknown>;
}

export interface CODCollectionUpdatePayload {
  cod_collection_status: "AWAITING_COLLECTION" | "COLLECTED" | "FAILED_COLLECTION" | "CANCELLED";
  notes?: string;
}

export interface OrderPaymentDetailResponse {
  order_number: string;
  currency: string;
  quoted_price?: string;
  total_amount: string;
  payment_method: "ONLINE" | "COD";
  payment_status: string;
  payment_reference?: string | null;
  paid_at?: string | null;
  cod_collection_status: string;
  cod_collected_at?: string | null;
  cod_collected_by?: string | null;
  cod_collection_notes?: string;
  transactions: Array<{
    id: string;
    transaction_type: string;
    provider: string;
    amount: string;
    currency: string;
    quoted_price?: string;
    status: string;
    provider_transaction_id?: string;
    provider_order_id?: string;
    error_message?: string;
    created_at: string;
  }>;
}

export interface MarketplacePartListing {
  id: string;
  seller?: string;
  seller_id?: string;
  seller_name?: string;
  organisation?: string | null;
  organisation_name?: string | null;
  name: string;
  brand: string;
  mpn: string;
  oem_numbers?: string[];
  category: string;
  category_name?: string;
  category_slug?: string;
  catalogue_part?: string | null;
  catalogue_part_name?: string | null;
  description?: string;
  price: string | number;
  compare_at_price?: string | number | null;
  price_flags?: {
    flag: string;
    median?: string | number | null;
    comparable_count?: number;
    deviation?: string | number | null;
  };
  currency: string;
  country?: string | null;
  quoted_price?: string;
  stock_quantity: number;
  low_stock_threshold?: number;
  availability?: "IN_STOCK" | "LOW_STOCK" | "OUT_OF_STOCK";
  condition: string;

  // Tax & Indian GST Fields
  hsn_code?: string;
  gst_rate?: string | number;
  is_tax_verified?: boolean;
  price_before_gst?: string | number;
  gst_amount?: string | number;
  total_price?: string | number;
  tax_breakdown?: TaxBreakdown;
  presentment?: PartPresentmentSummary | null;

  // Ratings & Reputation
  rating?: number;
  review_count?: number;
  seller_rating?: number;

  primary_image_url?: string;
  images?: string[];
  compatible_variants?: VehicleVariant[];
  compatibility_notes?: string;
  fitment?: BuyerPartFitment;
  fitment_verification?: FitmentVerificationItem[];
  fitment_summary?: FitmentSummary;
  status: "DRAFT" | "PENDING_APPROVAL" | "APPROVED" | "REJECTED" | "CHANGES_REQUESTED";
  submitted_at?: string;
  reviewed_at?: string | null;
  reviewed_by?: string | null;
  reviewed_by_name?: string | null;
  rejection_reason?: string;
  admin_notes?: string;
  dealer_pricing?: {
    is_dealer: boolean;
    tier?: string;
    retail_price?: string;
    dealer_unit_price?: string;
    discount_percentage?: number;
    discount_amount?: string;
    min_quantity?: number;
    volume_breaks?: B2BVolumeBreak[];
  } | null;
  created_at: string;
  updated_at: string;
}

export interface PartBrowseCategoryFacet {
  id: string;
  name: string;
  slug: string;
  count: number;
}

export interface PartBrowseBrandFacet {
  brand: string;
  count: number;
}

export interface PartBrowseConditionFacet {
  condition: string;
  count: number;
}

export interface PartBrowseFacets {
  brands: PartBrowseBrandFacet[] | Record<string, number>;
  categories: PartBrowseCategoryFacet[];
  conditions: PartBrowseConditionFacet[] | Record<string, number>;
}

export interface PaginatedPartListResponse {
  count: number;
  next: string | null;
  previous: string | null;
  results: MarketplacePartListing[];
  facets?: PartBrowseFacets;
}

export interface BrowsePartsParams {
  search?: string;
  country?: string;
  presentment_country?: string;
  currency?: string;
  category_id?: string;
  brand?: string;
  mpn?: string;
  condition?: string;
  in_stock?: boolean | string;
  price_max?: number | string;
  sort?: "newest" | "price_asc" | "price_desc" | "relevance" | string;
  fits_vehicle?: string;
  fits_only?: boolean | string;
  include_facets?: boolean | string;
  page?: number | string;
  page_size?: number | string;
  [key: string]: string | number | boolean | undefined;
}

export interface CreateVehicleListingPayload {
  title: string;
  make: string;
  model: string;
  variant?: string;
  year: number;
  registration_number?: string;
  vin?: string;
  mileage?: number;
  fuel_type?: string;
  transmission?: string;
  body_type?: string;
  price: number | string;
  currency?: string;
  condition?: string;
  description?: string;
  primary_image_url?: string;
  images?: string[];
  location_city?: string;
  location_postcode?: string;
  organisation?: string | null;
  status?: "DRAFT" | "PENDING_APPROVAL";
}

export interface CreatePartListingPayload {
  name: string;
  brand: string;
  mpn: string;
  oem_numbers?: string[];
  category: string;
  catalogue_part?: string | null;
  description?: string;
  price: number | string;
  compare_at_price?: number | string | null;
  currency?: string;
  stock_quantity?: number;
  low_stock_threshold?: number;
  condition?: string;
  hsn_code?: string;
  gst_rate?: number | string;
  primary_image_url?: string;
  images?: string[];
  compatible_variants?: string[];
  compatibility_notes?: string;
  organisation?: string | null;
  status?: "DRAFT" | "PENDING_APPROVAL";
}

export interface ReviewListingPayload {
  action: "APPROVE" | "REJECT" | "REQUEST_CHANGES";
  rejection_reason?: string;
  admin_notes?: string;
}

export interface StockMovement {
  id: string;
  listing: string;
  delta: number;
  resulting_quantity: number;
  reason: "INITIAL" | "ADJUSTMENT" | "SALE" | "RETURN" | "CORRECTION";
  actor?: string | null;
  actor_name?: string | null;
  note: string;
  created_at: string;
}

export interface StockAdjustmentPayload {
  delta: number;
  reason: "ADJUSTMENT" | "CORRECTION";
  note?: string;
}

export interface StockAdjustmentResponse {
  status: string;
  message: string;
  movement: StockMovement;
  listing: MarketplacePartListing;
}

export interface PriceChange {
  id: string;
  listing: string;
  old_price: string | number;
  new_price: string | number;
  old_compare_at_price?: string | number | null;
  new_compare_at_price?: string | number | null;
  actor?: string | null;
  actor_name?: string | null;
  note?: string;
  created_at: string;
}

export interface CataloguePartOffer {
  id: string;
  price: string | number;
  compare_at_price?: string | number | null;
  currency: string;
  quoted_price?: string;
  condition: string;
  stock_quantity: number;
  low_stock_threshold?: number;
  availability: "IN_STOCK" | "LOW_STOCK" | "OUT_OF_STOCK";
  seller_name?: string;
  organisation_name?: string | null;
  primary_image_url?: string;
  hsn_code?: string;
  gst_rate?: string | number;
  is_tax_verified?: boolean;
  price_before_gst?: string | number;
  gst_amount?: string | number;
  total_price?: string | number;
  tax_breakdown?: TaxBreakdown;
  presentment?: PartPresentmentSummary | null;
  created_at: string;
}

export interface UploadedImageResponse {
  id: string;
  url: string;
  absolute_url?: string;
  relative_url?: string;
  filename: string;
  size: number;
  content_type: string;
}

export interface SellerPublicInfo {
  name: string;
  seller_type: "DEALERSHIP" | "INDIVIDUAL_SELLER";
  is_verified: boolean;
  location_city: string;
  can_enquire: boolean;
}

export type VehicleEnquiryStatus = "NEW" | "RESPONDED" | "CLOSED";

export interface VehicleEnquiry {
  id: string;
  listing: string;
  listing_details?: {
    id: string;
    title: string;
    make_name?: string;
    model_name?: string;
    year?: number;
    price: string | number;
    currency: string;
    quoted_price?: string;
    primary_image_url?: string;
    location_city?: string;
    country?: string | null;
    status?: string;
  };
  buyer: string;
  buyer_name?: string;
  buyer_email?: string;
  buyer_phone?: string;
  seller: string;
  seller_name?: string;
  organisation?: string | null;
  organisation_name?: string | null;
  message: string;
  status: VehicleEnquiryStatus;
  seller_notes?: string;
  seller_reply?: string;
  replied_at?: string | null;
  responded_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CreateVehicleEnquiryPayload {
  message: string;
  buyer_phone?: string;
}

export interface UpdateVehicleEnquiryPayload {
  status?: VehicleEnquiryStatus;
  seller_notes?: string;
  seller_reply?: string;
}

// ==========================================
// Vehicle Purchase Offers & Vehicle Orders Types
// ==========================================

export type VehicleOfferStatus =
  | "PENDING_DEALER"
  | "PENDING_BUYER"
  | "ACCEPTED"
  | "REJECTED"
  | "WITHDRAWN"
  | "EXPIRED"
  | "SUPERSEDED";

export type VehicleOrderStatus =
  | "PAYMENT_PENDING"
  | "PAYMENT_SUBMITTED"
  | "PAYMENT_CONFIRMED"
  | "DOCUMENTS_PENDING"
  | "READY_FOR_HANDOVER"
  | "COMPLETED"
  | "CANCELLED"
  | "DISPUTED";

export interface VehicleOfferProposal {
  id: string;
  revision_number: number;
  proposed_by: string;
  proposed_by_name: string;
  proposed_by_email: string;
  proposed_by_role: "BUYER" | "DEALER";
  offered_price: string;
  currency: string;
  handover_preference: "COLLECTION" | "DELIVERY";
  notes: string;
  created_at: string;
}

export interface VehicleOfferAction {
  id: string;
  action_type: string;
  actor: string;
  actor_name: string;
  actor_email: string;
  proposal?: string | null;
  notes: string;
  created_at: string;
}

export interface VehiclePurchaseOffer {
  id: string;
  listing: string;
  listing_title: string;
  listing_price: string;
  listing_image_url: string;
  listing_availability: "AVAILABLE" | "RESERVED" | "SOLD";
  buyer: string;
  buyer_name: string;
  buyer_email: string;
  seller: string;
  seller_name: string;
  seller_email: string;
  organisation?: string | null;
  organisation_name?: string | null;
  status: VehicleOfferStatus;
  current_round: number;
  agreed_price?: string | null;
  currency: string;
  expires_at: string;
  accepted_at?: string | null;
  rejected_at?: string | null;
  withdrawn_at?: string | null;
  created_at: string;
  updated_at: string;
  proposals: VehicleOfferProposal[];
  actions: VehicleOfferAction[];
  order_id?: string | null;
  order_number?: string | null;
}

export interface VehicleOrder {
  id: string;
  order_number: string;
  listing: string;
  listing_title: string;
  listing_image_url: string;
  accepted_offer: string;
  buyer: string;
  buyer_name: string;
  buyer_email: string;
  seller: string;
  seller_name: string;
  seller_email: string;
  organisation?: string | null;
  organisation_name?: string | null;
  status: VehicleOrderStatus;
  agreed_price: string;
  currency: string;
  handover_type: "COLLECTION" | "DELIVERY";
  handover_address: Record<string, unknown>;
  payment_deadline: string;
  market_timezone: string;
  is_payment_overdue: boolean;
  payment_submitted_at?: string | null;
  payment_confirmed_at?: string | null;
  confirmed_by?: string | null;
  confirmed_by_name?: string | null;
  latest_payment_report?: VehiclePaymentReport | null;
  document_readiness?: VehicleDocumentReadiness | null;
  listing_snapshot: Record<string, unknown>;
  cancellation_reason: string;
  cancelled_at?: string | null;
  created_at: string;
  updated_at: string;
}

export type VehiclePaymentReportStatus =
  | "PENDING_VERIFICATION"
  | "CONFIRMED"
  | "REJECTED"
  | "FLAGGED";

export type VehiclePaymentEscalationLevel =
  | "NONE"
  | "WARNING_48H"
  | "OVERDUE_72H"
  | "ESCALATED_120H";

export interface VehiclePaymentVerificationEvent {
  id: string;
  report: string;
  order: string;
  actor?: string | null;
  actor_name?: string | null;
  actor_email?: string | null;
  event_type: string;
  notes: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface VehiclePaymentReport {
  id: string;
  order: string;
  order_number: string;
  submitted_by: string;
  submitted_by_name: string;
  submitted_by_email: string;
  amount_paid: string;
  currency: string;
  payment_reference: string;
  paid_at: string;
  payment_notes: string;
  status: VehiclePaymentReportStatus;
  verified_by?: string | null;
  verified_by_name?: string | null;
  verified_at?: string | null;
  verification_notes: string;
  escalation_level: VehiclePaymentEscalationLevel;
  escalated_at?: string | null;
  created_at: string;
  updated_at: string;
  verification_events?: VehiclePaymentVerificationEvent[];
}

// ==========================================
// Vehicle Purchase Documents (Phase 3)
// ==========================================

export type VehicleDocumentCategory =
  | "V5C_REGISTRATION"
  | "ROADWORTHINESS_MOT"
  | "SELLER_AUTHORITY"
  | "PURCHASE_INVOICE"
  | "INSURANCE_CERTIFICATE"
  | "BUYER_IDENTITY"
  | "BUYER_ADDRESS_PROOF"
  | "BUYER_FINANCE_AUTHORISATION";

export type VehicleDocumentOwnerRole = "DEALER" | "BUYER";

export type VehicleDocumentStatus =
  | "PENDING_REVIEW"
  | "VERIFIED"
  | "REJECTED"
  | "EXPIRED"
  | "SUPERSEDED";

export interface VehicleDocumentReviewEvent {
  id: string;
  document: string;
  order: string;
  reviewer?: string | null;
  reviewer_name?: string | null;
  reviewer_email?: string | null;
  event_type: "SUBMITTED" | "APPROVED" | "REJECTED" | "SUPERSEDED" | "EXPIRED";
  rejection_reason: string;
  notes: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface VehiclePurchaseDocument {
  id: string;
  order: string;
  order_number: string;
  category: VehicleDocumentCategory;
  category_display: string;
  owner_role: VehicleDocumentOwnerRole;
  submitted_by: string;
  submitted_by_name: string;
  version_number: number;
  original_filename: string;
  file_size_bytes: number;
  mime_type: string;
  status: VehicleDocumentStatus;
  status_display: string;
  expiry_date?: string | null;
  notes: string;
  is_current: boolean;
  is_expired: boolean;
  verified_by?: string | null;
  verified_by_name?: string | null;
  verified_at?: string | null;
  rejection_reason: string;
  download_url: string;
  created_at: string;
  updated_at: string;
  review_events?: VehicleDocumentReviewEvent[];
}

export interface DocumentRequirementDetail {
  category: VehicleDocumentCategory;
  owner_role: VehicleDocumentOwnerRole;
  label?: string;
  name?: string;
  required?: boolean;
  is_required?: boolean;
  notes?: string;
  description?: string;
  accepted_alternatives?: string[];
  current_status?: VehicleDocumentStatus | "MISSING" | string;
  status?: string;
  current_document_id?: string | null;
  latest_version?: number | null;
  is_verified?: boolean;
  original_filename?: string | null;
  rejection_reason?: string | null;
  download_url?: string | null;
  expiry_date?: string | null;
  requires_expiry_date?: boolean;
  previous_versions_count?: number;
  latest_document?: VehiclePurchaseDocument | null;
}

export interface VehicleDocumentReadiness {
  required_count?: number;
  total_required?: number;
  verified_count?: number;
  verified_required_count?: number;
  all_verified?: boolean;
  all_required_verified?: boolean;
  pending_count?: number;
  rejected_count?: number;
  expired_count?: number;
  has_payment_confirmed?: boolean;
  can_transition_to_handover?: boolean;
  market?: string;
  requirements?: DocumentRequirementDetail[];
  summary?: Record<string, number>;
  by_category?: Record<string, DocumentRequirementDetail>;
}

export interface VehicleOrderDocumentsResponse {
  order_id: string;
  order_number: string;
  order_status: string;
  readiness: VehicleDocumentReadiness;
  documents: VehiclePurchaseDocument[];
}

// ==========================================
// Notifications Type Definitions
// ==========================================

export interface PlatformNotification {
  id: string;
  event_type: string;
  title: string;
  message: string;
  link: string;
  resource_type: string;
  resource_id: string;
  is_read: boolean;
  read_at: string | null;
  created_at: string;
}

export interface PaginatedNotificationsResponse {
  count: number;
  next: string | null;
  previous: string | null;
  results: PlatformNotification[];
}

export interface NotificationPreferenceCategory {
  key: string;
  label: string;
  description: string;
  critical_note: string;
  in_app: boolean;
  email: boolean;
}

export interface NotificationPreferencesResponse {
  status: string;
  email_delivery_available: boolean;
  categories: NotificationPreferenceCategory[];
}

// ==========================================
// Phase 5 Task 3: Returns, Refunds & Disputes
// ==========================================

export type ReturnRequestType = "CANCELLATION" | "RETURN";
export type ReturnRequestStatus = "PENDING" | "APPROVED" | "REJECTED" | "COMPLETED" | "CANCELLED";
export type ReturnReason =
  | "DEFECTIVE_ITEM"
  | "INCORRECT_ITEM"
  | "NOT_AS_DESCRIBED"
  | "ORDERED_BY_MISTAKE"
  | "DELIVERY_DELAY"
  | "BUYER_CANCEL"
  | "OTHER";

export interface PlatformReturnRequest {
  id: string;
  request_number: string;
  order?: string;
  order_id?: string;
  order_number: string;
  order_item?: string | null;
  order_item_id?: string | null;
  item_title?: string | null;
  item_brand?: string | null;
  buyer_id: string;
  buyer_name?: string | null;
  buyer_email?: string | null;
  seller_id: string;
  seller_name?: string | null;
  seller_email?: string | null;
  request_type: ReturnRequestType;
  request_type_display?: string;
  status: ReturnRequestStatus;
  status_display?: string;
  reason: ReturnReason;
  reason_display?: string;
  reason_category?: string;
  reason_category_display?: string;
  buyer_reason?: string;
  requested_quantity: number;
  refund_amount?: string | number;
  return_tracking_number?: string;
  currency?: string;
  order_currency?: string;
  items?: Array<{
    id?: string;
    title: string;
    brand: string;
    mpn?: string;
    quantity: number;
    unit_price: string | number;
    total_amount: string | number;
  }>;
  description: string;
  evidence_urls: string[];
  seller_notes?: string;
  rejection_reason?: string;
  reviewed_by_email?: string | null;
  reviewed_at?: string | null;
  completed_at?: string | null;
  created_at: string;
  updated_at: string;
}

export type RefundStatus = "PENDING" | "PROCESSING" | "PROCESSING_UNKNOWN" | "SUCCEEDED" | "FAILED" | "CANCELLED";
export type RefundMethod = "ORIGINAL_PAYMENT" | "BANK_TRANSFER" | "MANUAL_PAYOUT";

export interface PlatformRefund {
  id: string;
  refund_number: string;
  order?: string;
  order_id?: string;
  order_number: string;
  return_request?: string | null;
  return_request_id?: string | null;
  return_request_number?: string | null;
  dispute?: string | null;
  dispute_id?: string | null;
  dispute_number?: string | null;
  amount: string | number;
  currency: string;
  quoted_price?: string;
  refund_method?: RefundMethod;
  refund_method_display?: string;
  status: RefundStatus;
  status_display?: string;
  reason: string;
  reason_category?: string;
  gateway_provider?: string;
  gateway_refund_id?: string;
  gateway_reference?: string;
  gateway_response?: Record<string, unknown>;
  failure_reason?: string;
  notes?: string;
  created_by_email?: string | null;
  approved_by_email?: string | null;
  approved_at?: string | null;
  processed_at?: string | null;
  created_at: string;
  updated_at?: string;
}

export interface OrderRefundSummary {
  order_number: string;
  currency: string;
  quoted_price?: string;
  total_amount: string | number;
  order_total?: string | number;
  payment_method: "ONLINE" | "COD" | string;
  payment_status: string;
  cod_collection_status: string;
  is_cod: boolean;
  is_cod_collected: boolean;
  is_paid?: boolean;
  paid_amount: string | number;
  active_refunded_amount: string | number;
  total_refunded?: string | number;
  available_refundable_balance: string | number;
  available_refundable?: string | number;
  can_refund: boolean;
  reason_ineligible?: string | null;
  is_vehicle_order?: boolean;
  refunds: PlatformRefund[];
}

export type DisputeCategory =
  | "ITEM_NOT_RECEIVED"
  | "SIGNIFICANTLY_NOT_AS_DESCRIBED"
  | "DAMAGED_OR_DEFECTIVE"
  | "UNAUTHORIZED_TRANSACTION"
  | "REFUND_NOT_PROCESSED"
  | "CANCELLATION_ISSUE"
  | "OTHER";

export type DisputeStatus = "OPEN" | "UNDER_REVIEW" | "RESOLVED" | "REJECTED" | "ESCALATED";
export type DisputePriority = "LOW" | "MEDIUM" | "HIGH" | "URGENT";
export type DisputeResolution = "BUYER_REFUND" | "REPLACEMENT" | "SELLER_UPHELD" | "MUTUAL_AGREEMENT" | "DISMISSED";

export interface PlatformDisputeEvent {
  id: string;
  actor_id?: string | null;
  actor_name?: string | null;
  actor_email?: string | null;
  actor_role?: string | null;
  event_type: "OPENED" | "STATUS_CHANGED" | "MESSAGE" | "EVIDENCE_UPLOADED" | "RESOLVED" | "ESCALATED";
  message: string;
  attachments: string[];
  created_at: string;
}

export interface PlatformDispute {
  id: string;
  dispute_number: string;
  order?: string;
  order_id?: string;
  order_number: string;
  buyer_id: string;
  buyer_name?: string | null;
  buyer_email?: string | null;
  seller_id: string;
  seller_name?: string | null;
  seller_email?: string | null;
  category: DisputeCategory;
  category_display?: string;
  status: DisputeStatus;
  status_display?: string;
  priority: DisputePriority;
  description: string;
  evidence_urls: string[];
  resolution?: DisputeResolution | null;
  resolution_summary?: string;
  resolution_notes?: string;
  resolved_at?: string | null;
  resolved_by_email?: string | null;
  events: PlatformDisputeEvent[];
  created_at: string;
  updated_at: string;
}

export interface ItemEligibilityInfo {
  eligible: boolean;
  reason?: string;
  estimated_refund: string;
}

export interface OrderItemReturnEligibility {
  order_item_id: string;
  title: string;
  quantity: number;
  total_amount: string;
  cancellation: ItemEligibilityInfo;
  return: ItemEligibilityInfo;
}

export interface OrderReturnEligibilityResponse {
  order_number: string;
  currency: string;
  quoted_price?: string;
  order_total: string;
  order_status: string;
  payment_status: string;
  order_cancellation: ItemEligibilityInfo;
  order_return: ItemEligibilityInfo;
  items: OrderItemReturnEligibility[];
}

export interface CreateReturnRequestPayload {
  order_item_id?: string;
  request_type: ReturnRequestType;
  reason: ReturnReason;
  requested_quantity?: number;
  description: string;
  evidence_urls?: string[];
}

export interface ReviewReturnRequestPayload {
  action: "APPROVE" | "REJECT";
  seller_notes?: string;
  rejection_reason?: string;
}

export interface CreateDisputePayload {
  category: DisputeCategory;
  description: string;
  evidence_urls?: string[];
  priority?: DisputePriority;
}

export interface CreateDisputeMessagePayload {
  message: string;
  attachments?: string[];
}

export interface CreateAdminRefundPayload {
  amount: string | number;
  reason: string;
  return_request_id?: string;
  dispute_id?: string;
  refund_method?: RefundMethod;
  notes?: string;
  auto_process?: boolean;
}

export interface RecordSellerRefundPayload {
  amount: string | number;
  transaction_reference: string;
  reason?: string;
  refund_method?: RefundMethod;
  evidence_url?: string;
  return_request_id?: string;
  notes?: string;
}

export interface RequestPlatformRefundPayload {
  amount: string | number;
  reason: string;
  return_request_id?: string;
  notes?: string;
}

export interface UpdateDisputeStatusPayload {
  status: DisputeStatus;
  resolution?: DisputeResolution;
  resolution_notes?: string;
}

// ==========================================
// Review, Rating & Reputation Types (Task 4)
// ==========================================

export type ReviewStatus = "PENDING" | "APPROVED" | "FLAGGED" | "REJECTED";
export type ReviewReportReason = "SPAM" | "ABUSIVE" | "IRRELEVANT" | "FAKE_PURCHASE" | "CONFLICT_OF_INTEREST" | "OTHER";
export type ReviewReportStatus = "PENDING" | "RESOLVED" | "DISMISSED";
export type ReviewReportAction = "NO_ACTION" | "REVIEW_HIDDEN" | "REVIEW_DELETED" | "DISMISSED";

export interface PlatformProductReview {
  id: string;
  order: string;
  order_id?: string;
  order_number: string;
  order_item: string;
  order_item_id: string;
  listing: string;
  listing_id: string;
  listing_name: string;
  part_name?: string;
  buyer_id: string;
  buyer_name: string;
  user_full_name?: string;
  user_email?: string;
  seller_id: string;
  seller_name: string;
  organisation_id?: string | null;
  organisation_name?: string | null;
  rating: number;
  title: string;
  headline?: string;
  comment: string;
  status: ReviewStatus;
  is_verified_purchase: boolean;
  seller_reply?: string;
  seller_reply_at?: string | null;
  has_seller_reply: boolean;
  seller_replied_by_name?: string | null;
  helpful_votes: number;
  helpful_count?: number;
  has_voted_helpful?: boolean;
  moderation_notes?: string;
  created_at: string;
  updated_at: string;
}

export interface PlatformSellerReview {
  id: string;
  order: string;
  order_number: string;
  buyer_id: string;
  buyer_name: string;
  seller_id: string;
  seller_name: string;
  organisation_id?: string | null;
  organisation_name?: string | null;
  rating: number;
  communication_rating?: number | null;
  delivery_rating?: number | null;
  item_description_rating?: number | null;
  comment: string;
  status: ReviewStatus;
  is_verified_purchase: boolean;
  seller_reply?: string;
  seller_reply_at?: string | null;
  has_seller_reply: boolean;
  seller_replied_by_name?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PlatformReviewReport {
  id: string;
  product_review?: string | null;
  product_review_detail?: PlatformProductReview | null;
  review_detail?: PlatformProductReview | null;
  seller_review?: string | null;
  seller_review_detail?: PlatformSellerReview | null;
  review_type: "PRODUCT" | "SELLER";
  target_review_title?: string;
  target_review_comment?: string;
  target_review_rating?: number;
  target_review_status?: string;
  reporter_id: string;
  reporter_name: string;
  reporter_email: string;
  reason: ReviewReportReason;
  reason_display?: string;
  details: string;
  status: ReviewReportStatus;
  action_taken?: ReviewReportAction;
  admin_notes?: string;
  resolved_at?: string | null;
  resolved_by_name?: string | null;
  created_at: string;
}

export interface ProductRatingSummary {
  average_rating: number;
  review_count: number;
  distribution: {
    "1": number;
    "2": number;
    "3": number;
    "4": number;
    "5": number;
  };
  recommendation_percentage: number;
}

export interface SellerReputationSummary {
  seller_id: string;
  seller_name: string;
  average_rating: number;
  positive_percentage: number;
  positive_feedback_rate?: number;
  response_rate: number;
  total_reviews_count: number;
  review_count?: number;
  seller_reviews_count: number;
  product_reviews_count: number;
  communication_avg: number;
  delivery_avg: number;
  item_description_avg: number;
  rating_distribution: {
    "1": number;
    "2": number;
    "3": number;
    "4": number;
    "5": number;
  };
  rating_breakdown?: {
    "1": number;
    "2": number;
    "3": number;
    "4": number;
    "5": number;
  };
}

export interface OrderReviewItemEligibility {
  order_item_id: string;
  listing_id: string;
  listing_title: string;
  listing_brand: string;
  seller_id: string;
  seller_name: string;
  eligible: boolean;
  reason?: string;
  is_reviewed: boolean;
  review_id?: string | null;
  rating?: number | null;
}

export interface OrderReviewEligibilityResponse {
  order_id: string;
  order_number: string;
  order_status: string;
  eligible: boolean;
  reason?: string;
  items: OrderReviewItemEligibility[];
}

export interface CreateProductReviewPayload {
  order_item_id: string;
  rating: number;
  title?: string;
  comment: string;
  seller_rating?: number;
  seller_comment?: string;
}

export interface CreateSellerRatingPayload {
  order_id: string;
  seller_id: string;
  rating: number;
  communication_rating?: number;
  delivery_rating?: number;
  item_description_rating?: number;
  comment?: string;
}



// ==========================================
// Workshop Services & Bookings Type Definitions
// ==========================================

export interface WorkshopServiceCategory {
  id: string;
  name: string;
  slug: string;
  description: string;
  icon_name: string;
  display_order: number;
  is_active: boolean;
}

export interface WorkshopOperatingHours {
  id?: string;
  day_of_week: number;
  day_name?: string;
  is_closed: boolean;
  open_time?: string | null;
  close_time?: string | null;
  slot_duration_minutes?: number;
}

export interface WorkshopServiceItem {
  id: string;
  workshop?: string;
  category?: string | null;
  category_name?: string | null;
  name: string;
  description: string;
  estimated_duration_minutes: number;
  base_price: string;
  currency: string;
  quoted_price?: string;
  presentment?: PartPresentmentSummary | null;
  is_price_variable: boolean;
  is_active: boolean;
}

export interface WorkshopProfilePublic {
  id: string;
  organisation_id: string;
  organisation_name: string;
  organisation_slug: string;
  organisation_country?: string | null;
  organisation_currency?: string | null;
  default_odometer_unit?: string | null;
  business_name: string;
  display_name: string;
  slug: string;
  description: string;
  contact_email: string;
  contact_phone: string;
  address_line1: string;
  address_line2: string;
  city: string;
  state_province: string;
  postal_code: string;
  country: string;
  latitude?: string | null;
  longitude?: string | null;
  currency: string;
  quoted_price?: string;
  presentment?: PartPresentmentSummary | null;
  bay_capacity: number;
  is_accepting_bookings: boolean;
  is_verified: boolean;
  is_tax_registered: boolean;
  can_collect_tax?: boolean;
  default_tax_rate_percent?: string;
  requires_deposit?: boolean;
  default_deposit_percentage?: string;
  average_rating?: number | null;
  review_count?: number;
  services: WorkshopServiceItem[];
  operating_hours: WorkshopOperatingHours[];
  created_at: string;
}

export interface WorkshopBookingServiceItem {
  id: string;
  service?: string | null;
  service_name: string;
  service_price: string;
  currency: string;
  quoted_price?: string;
}

export interface QuotationLineItem {
  id: string;
  item_type: "LABOUR" | "PART" | "DIAGNOSTIC" | "DISPOSAL" | "OTHER" | "FEE" | "DISCOUNT";
  item_type_display: string;
  description: string;
  part_number?: string;
  catalogue_part?: string | null;
  catalogue_part_name?: string | null;
  quantity: string;
  unit_price: string;
  line_total: string;
}

export interface WorkshopQuotation {
  id: string;
  quotation_number: string;
  booking: string;
  booking_number: string;
  version: number;
  revision_number?: number;
  subtotal?: string;
  grand_total?: string;
  status: "DRAFT" | "ISSUED" | "ACCEPTED" | "REJECTED" | "SUPERSEDED" | "EXPIRED";
  subtotal_labour: string;
  subtotal_parts: string;
  subtotal_other: string;
  discount_amount: string;
  tax_rate_percent: string;
  tax_amount: string;
  total_amount: string;
  currency: string;
  requires_deposit?: boolean;
  deposit_percentage?: string;
  deposit_amount?: string;
  deposit_status?: "NOT_REQUIRED" | "PENDING" | "PROCESSING" | "PAID" | "FAILED" | "REFUNDED";
  deposit_paid_at?: string | null;
  deposit_provider?: string;
  deposit_transaction_id?: string;
  deposit_order_id?: string;
  quoted_price?: string;
  valid_until?: string | null;
  workshop_notes?: string;
  terms_and_conditions?: string;
  customer_rejection_reason?: string;
  created_by?: string | null;
  created_by_name?: string | null;
  issued_at?: string | null;
  accepted_at?: string | null;
  rejected_at?: string | null;
  line_items: QuotationLineItem[];
  created_at: string;
  updated_at: string;
}

export interface WorkshopDepositSessionPayload {
  preferred_provider?: string;
  return_url?: string;
  cancel_url?: string;
}

export interface WorkshopDepositSessionResponse {
  status: string;
  quotation_id: string;
  quotation_number: string;
  deposit_amount: string;
  total_amount: string;
  currency: string;
  deposit_status: string;
  payment_session: {
    provider: string;
    provider_order_id: string;
    amount: string;
    amount_minor?: number;
    currency: string;
    key_id?: string;
    receipt?: string;
    customer_name?: string;
    customer_email?: string;
    customer_contact?: string;
    is_test_mode?: boolean;
    client_secret?: string;
    checkout_url?: string;
    methods_info?: Record<string, unknown>;
  };
}

export interface WorkshopDepositVerifyPayload {
  razorpay_payment_id?: string;
  razorpay_order_id?: string;
  razorpay_signature?: string;
  payment_intent_id?: string;
  stripe_payment_intent_id?: string;
  session_id?: string;
  checkout_session_id?: string;
  client_secret?: string;
  preferred_provider?: string;
  amount?: string | number;
  currency?: string;
}

export interface WorkshopDepositVerifyResponse {
  status: "success" | "error";
  message: string;
  quotation?: WorkshopQuotation;
}

export interface WorkshopDepositDetailResponse {
  quotation_id: string;
  quotation_number: string;
  booking_number: string;
  requires_deposit: boolean;
  deposit_percentage: string;
  deposit_amount: string;
  deposit_status: "NOT_REQUIRED" | "PENDING" | "PROCESSING" | "PAID" | "FAILED" | "REFUNDED";
  deposit_provider: string;
  deposit_order_id: string;
  deposit_transaction_id: string;
  deposit_paid_at: string | null;
  total_amount: string;
  currency: string;
}

export interface WorkOrderPaymentItem {
  id?: string;
  payment_number: string;
  payment_type?: "DEPOSIT" | "BALANCE" | "PARTIAL" | "FINAL" | "CHANGE_ORDER" | "REFUND";
  payment_type_display?: string;
  payment_provider?: "RAZORPAY" | "STRIPE" | "OFFLINE" | "WALLET";
  provider?: string;
  provider_order_id?: string;
  provider_payment_id: string;
  amount: string;
  currency: string;
  status:
  | "INITIATED"
  | "PENDING"
  | "PROCESSING"
  | "VERIFIED"
  | "SUCCESS"
  | "FAILED"
  | "REFUNDED"
  | "CANCELLED";
  status_display?: string;
  paid_at?: string | null;
  refund_status?: string | null;
  refunded_amount?: string;
  created_at?: string;
}

export interface WorkOrderSettlementDetail {
  work_order_id: string;
  work_order_number: string;
  workshop_id?: string;
  workshop_name: string;
  currency: string;
  status: string;
  settlement_status:
  | "UNSETTLED"
  | "UNPAID"
  | "PARTIALLY_SETTLED"
  | "PARTIALLY_PAID"
  | "SETTLED"
  | "FULLY_PAID"
  | "REFUNDED"
  | string;
  original_quotation_amount: string;
  approved_change_orders_amount: string;
  authorized_total_amount: string;
  deposit_paid_amount: string;
  balance_paid_amount: string;
  total_paid_amount: string;
  verified_deposit_amount: string;
  verified_balance_paid_amount: string;
  total_amount_paid: string;
  outstanding_balance: string;
  is_fully_settled: boolean;
  payments: WorkOrderPaymentItem[];
  invoice?: WorkOrderInvoice | null;
  has_pending_change_orders?: boolean;
}

export interface RawWorkOrderSettlementDetail {
  work_order_id?: string;
  work_order_number?: string;
  workshop_id?: string;
  workshop_name?: string;
  currency?: string;
  status?: string;
  settlement_status?: string;
  original_quotation_amount?: string;
  approved_change_orders_amount?: string;
  authorized_total_amount?: string;
  deposit_paid_amount?: string;
  balance_paid_amount?: string;
  total_paid_amount?: string;
  verified_deposit_amount?: string;
  verified_balance_paid_amount?: string;
  total_amount_paid?: string;
  outstanding_balance?: string;
  is_fully_settled?: boolean;
  payments?: Array<Partial<WorkOrderPaymentItem> & { provider?: string }>;
  invoice?: RawWorkOrderInvoice | null;
  has_pending_change_orders?: boolean;
}

export interface WorkOrderSettlementSessionPayload {
  amount?: string | number;
  preferred_provider?: string;
  return_url?: string;
  cancel_url?: string;
}

export interface WorkOrderSettlementSessionResponse {
  status: string;
  work_order_id: string;
  work_order_number: string;
  payment_number: string;
  amount: string;
  outstanding_balance?: string;
  currency: string;
  provider?: string;
  provider_order_id?: string;
  checkout_url?: string | null;
  payment_session: {
    provider: string;
    provider_order_id: string;
    session_id?: string;
    payment_intent_id?: string;
    amount: string;
    amount_minor?: number;
    currency: string;
    key_id?: string;
    receipt?: string;
    customer_name?: string;
    customer_email?: string;
    customer_contact?: string;
    is_test_mode?: boolean;
    client_secret?: string;
    checkout_url?: string;
    methods_info?: Record<string, unknown>;
  };
}

export interface WorkOrderSettlementVerifyPayload {
  payment_number?: string;
  razorpay_payment_id?: string;
  razorpay_order_id?: string;
  razorpay_signature?: string;
  payment_intent_id?: string;
  stripe_payment_intent_id?: string;
  session_id?: string;
  checkout_session_id?: string;
  client_secret?: string;
  amount?: string | number;
  currency?: string;
  preferred_provider?: string;
}

export interface WorkOrderSettlementVerifyResponse {
  status: string;
  verified?: boolean;
  work_order_id: string;
  work_order_number: string;
  payment_number?: string;
  payment_status?: WorkOrderPaymentItem["status"];
  amount_paid?: string;
  currency?: string;
  settlement_status:
  | "UNSETTLED"
  | "UNPAID"
  | "PARTIALLY_SETTLED"
  | "PARTIALLY_PAID"
  | "SETTLED"
  | "FULLY_PAID"
  | "REFUNDED";
  outstanding_balance: string;
  is_fully_settled: boolean;
  invoice_number?: string | null;
  invoice?: WorkOrderInvoice | null;
  payment: WorkOrderPaymentItem;
}

export interface WorkOrderInvoiceLineItem {
  id?: string;
  type?: string;
  item_type?: string;
  source?: string;
  description: string;
  part_number?: string;
  quantity: number | string;
  unit_price: string;
  line_total: string;
}

export interface NestedInvoiceDataSnapshot {
  workshop?: {
    name?: string;
    city?: string;
    country?: string;
    address?: string;
    contact_email?: string;
    contact_phone?: string;
    tax_number?: string;
    can_collect_tax?: boolean;
  };
  customer?: {
    name?: string;
    email?: string;
    phone?: string;
  };
  vehicle?: {
    make?: string;
    model?: string;
    year?: number | string | null;
    registration_plate?: string;
    vin?: string;
  };
  work_order_id?: string;
  work_order_number?: string;
  booking_number?: string;
  line_items?: WorkOrderInvoiceLineItem[];
  payment_history?: Array<Record<string, unknown>>;
}

export interface RawWorkOrderInvoice extends Partial<WorkOrderInvoice> {
  work_order_id?: string;
  total_paid_amount?: string;
  outstanding_balance?: string;
  invoice_data?: NestedInvoiceDataSnapshot | Record<string, unknown>;
}

export interface WorkOrderInvoice {
  id: string;
  invoice_number: string;
  work_order: string;
  work_order_id?: string;
  work_order_number: string;
  booking_number: string;
  workshop_name: string;
  workshop_country?: string | null;
  workshop_address?: string;
  workshop_city?: string;
  workshop_phone?: string;
  workshop_email?: string;
  workshop_tax_number?: string;
  customer_name: string;
  customer_email: string;
  customer_phone?: string;
  currency: string;
  subtotal_amount: string;
  tax_rate_percent: string;
  tax_amount: string;
  discount_amount: string;
  total_amount: string;
  deposit_paid_amount: string;
  balance_paid_amount: string;
  total_paid_amount?: string;
  amount_due: string;
  outstanding_balance?: string;
  status: "DRAFT" | "ISSUED" | "PAID" | "VOID" | "REFUNDED" | string;
  issued_at: string;
  paid_at?: string | null;
  line_items_snapshot: WorkOrderInvoiceLineItem[];
  invoice_data?: NestedInvoiceDataSnapshot;
  tax_breakdown?: Record<string, unknown>;
  created_at: string;
}

export function normalizeWorkOrderPaymentItem(
  raw: Partial<WorkOrderPaymentItem> & { provider?: string }
): WorkOrderPaymentItem {
  const resolvedProvider = (raw.payment_provider || raw.provider) as WorkOrderPaymentItem["payment_provider"];
  return {
    id: raw.id || "",
    payment_number: raw.payment_number || "",
    payment_type: raw.payment_type || "BALANCE",
    payment_type_display: raw.payment_type_display,
    amount: raw.amount || "0.00",
    currency: raw.currency || "",
    payment_provider: resolvedProvider,
    provider_order_id: raw.provider_order_id || "",
    provider_payment_id: raw.provider_payment_id || "",
    status: (raw.status || "PENDING") as WorkOrderPaymentItem["status"],
    status_display: raw.status_display,
    paid_at: raw.paid_at ?? null,
    refund_status: raw.refund_status ?? null,
    refunded_amount: raw.refunded_amount,
    created_at: raw.created_at,
  };
}

export function normalizeWorkOrderInvoice(raw: RawWorkOrderInvoice): WorkOrderInvoice {
  const invData = (raw.invoice_data || {}) as NestedInvoiceDataSnapshot;
  const rawItems = raw.line_items_snapshot || invData.line_items || [];
  const normalizedItems: WorkOrderInvoiceLineItem[] = rawItems.map((item) => ({
    ...item,
    type: item.type || item.item_type || "SERVICE",
    unit_price: String(item.unit_price ?? "0.00"),
    line_total: String(item.line_total ?? "0.00"),
  }));
  const depositPaid = String(raw.deposit_paid_amount ?? "0.00");
  const balancePaid = String(raw.balance_paid_amount ?? "0.00");
  const amountDue = String(raw.amount_due ?? raw.outstanding_balance ?? "0.00");
  const workOrderId = String(raw.work_order || raw.work_order_id || invData.work_order_id || raw.id || "");

  return {
    id: raw.id || "",
    invoice_number: raw.invoice_number || "",
    work_order: workOrderId,
    work_order_id: workOrderId,
    work_order_number: raw.work_order_number || invData.work_order_number || "",
    booking_number: raw.booking_number || invData.booking_number || "",
    workshop_name: raw.workshop_name || invData.workshop?.name || "Workshop Services",
    workshop_address: raw.workshop_address || invData.workshop?.address || "",
    workshop_city: raw.workshop_city || invData.workshop?.city || "",
    workshop_phone: raw.workshop_phone || invData.workshop?.contact_phone || "",
    workshop_email: raw.workshop_email || invData.workshop?.contact_email || "",
    workshop_tax_number: raw.workshop_tax_number || invData.workshop?.tax_number || "",
    customer_name: raw.customer_name || invData.customer?.name || "Valued Customer",
    customer_email: raw.customer_email || invData.customer?.email || "",
    customer_phone: raw.customer_phone || invData.customer?.phone || "",
    currency: raw.currency || "",
    subtotal_amount: String(raw.subtotal_amount ?? "0.00"),
    tax_rate_percent: String(raw.tax_rate_percent ?? "0.00"),
    tax_amount: String(raw.tax_amount ?? "0.00"),
    discount_amount: String(raw.discount_amount ?? "0.00"),
    total_amount: String(raw.total_amount ?? "0.00"),
    deposit_paid_amount: depositPaid,
    balance_paid_amount: balancePaid,
    total_paid_amount: String(raw.total_paid_amount ?? "0.00"),
    amount_due: amountDue,
    outstanding_balance: amountDue,
    status: raw.status || "ISSUED",
    issued_at: raw.issued_at || raw.created_at || "",
    paid_at: raw.paid_at ?? null,
    line_items_snapshot: normalizedItems,
    invoice_data: invData,
    tax_breakdown: raw.tax_breakdown,
    created_at: raw.created_at || raw.issued_at || "",
  };
}

export function normalizeWorkOrderSettlementDetail(
  raw: RawWorkOrderSettlementDetail
): WorkOrderSettlementDetail {
  const normalizedInvoice = raw.invoice ? normalizeWorkOrderInvoice(raw.invoice) : null;
  const depositPaid = String(raw.deposit_paid_amount ?? raw.verified_deposit_amount ?? "0.00");
  const balancePaid = String(raw.balance_paid_amount ?? raw.verified_balance_paid_amount ?? "0.00");
  const totalPaid = String(raw.total_paid_amount ?? raw.total_amount_paid ?? "0.00");

  return {
    work_order_id: raw.work_order_id || "",
    work_order_number: raw.work_order_number || normalizedInvoice?.work_order_number || "",
    workshop_id: raw.workshop_id,
    workshop_name:
      raw.workshop_name ||
      normalizedInvoice?.workshop_name ||
      "Workshop Services",
    currency: raw.currency || normalizedInvoice?.currency || "",
    status: raw.status || "",
    settlement_status: raw.settlement_status || (raw.is_fully_settled ? "FULLY_PAID" : "UNPAID"),
    original_quotation_amount: String(raw.original_quotation_amount ?? "0.00"),
    approved_change_orders_amount: String(raw.approved_change_orders_amount ?? "0.00"),
    authorized_total_amount: String(raw.authorized_total_amount ?? "0.00"),
    deposit_paid_amount: depositPaid,
    balance_paid_amount: balancePaid,
    total_paid_amount: totalPaid,
    verified_deposit_amount: depositPaid,
    verified_balance_paid_amount: balancePaid,
    total_amount_paid: totalPaid,
    outstanding_balance: String(raw.outstanding_balance ?? "0.00"),
    is_fully_settled: Boolean(raw.is_fully_settled),
    payments: (raw.payments || []).map(normalizeWorkOrderPaymentItem),
    invoice: normalizedInvoice,
    has_pending_change_orders: Boolean(raw.has_pending_change_orders),
  };
}

export interface WorkshopRefundDetail {
  id?: string;
  refund_number: string;
  amount: string;
  currency: string;
  status: string;
  gateway_refund_id?: string;
  error?: string;
  gateway_provider?: string;
  created_at?: string;
}

export interface WorkshopBookingCancellationResponse extends WorkshopBooking {
  cancellation_status?: string;
  refundable_amount?: string;
  refunded_amount?: string;
  currency?: string;
  refund_status?: "SUCCEEDED" | "PROCESSING" | "PROCESSING_UNKNOWN" | "FAILED" | "NOT_APPLICABLE" | string;
  refund_details?: WorkshopRefundDetail[];
}

export interface WorkshopSettlementSummaryMetrics {
  total_work_order_value: string | null;
  advance_deposits_received: string | null;
  final_payments_received: string | null;
  outstanding_customer_balance: string | null;
  total_amount_collected: string | null;
  currency: string | null;
  has_mixed_currencies?: boolean;
  totals_by_currency?: Array<{
    currency: string;
    total_work_order_value: string;
    advance_deposits_received: string;
    final_payments_received: string;
    total_amount_collected: string;
    outstanding_customer_balance: string;
    total_work_orders: number;
    fully_paid_count?: number;
    partially_paid_count?: number;
    unpaid_count?: number;
  }>;
  total_work_orders?: number;
  total_work_orders_count: number;
  fully_paid_count: number;
  partially_paid_count: number;
  unpaid_count: number;
}

export interface WorkshopWorkOrderSettlementItem {
  id?: string;
  work_order_id: string;
  work_order_number: string;
  booking_id: string;
  booking_number: string;
  booking_date: string | null;
  customer_id: string;
  customer_name: string;
  customer_email: string;
  customer_phone: string;
  vehicle_id: string;
  vehicle_display: string;
  vehicle_registration_plate: string;
  vehicle_vin: string;
  total_amount: string;
  quotation_amount: string;
  approved_change_orders_amount: string;
  deposit_paid: string;
  final_balance_paid: string;
  total_paid: string;
  outstanding: string;
  currency: string;
  settlement_status: "FULLY_PAID" | "PARTIALLY_PAID" | "UNPAID" | string;
  work_order_status: string;
  created_at: string;
  has_invoice: boolean;
  invoice_number: string | null;
}

export interface RawWorkshopSettlementItem extends Partial<WorkshopWorkOrderSettlementItem> {
  id?: string;
  customer?: {
    id?: string | null;
    name?: string;
    email?: string;
    phone?: string;
  };
  vehicle?: {
    id?: string | null;
    make?: string;
    model?: string;
    year?: number | string | null;
    registration_plate?: string;
    vin?: string;
  };
  final_payment?: string;
  invoice?: {
    id?: string;
    invoice_number?: string | null;
    status?: string;
  } | null;
}

export interface RawWorkshopSettlementsResponse {
  summary: Partial<WorkshopSettlementSummaryMetrics> & {
    total_work_orders?: number;
  };
  results?: RawWorkshopSettlementItem[];
  count?: number;
  page?: number;
  page_size?: number;
  total_pages?: number;
}

export function normalizeWorkshopSettlementItem(
  raw: RawWorkshopSettlementItem
): WorkshopWorkOrderSettlementItem {
  const workOrderId = raw.work_order_id || raw.id || "";
  const vehicleYear = raw.vehicle?.year ? `${raw.vehicle.year} ` : "";
  const vehicleName = `${vehicleYear}${raw.vehicle?.make || ""} ${raw.vehicle?.model || ""}`.trim();

  return {
    id: raw.id || workOrderId,
    work_order_id: workOrderId,
    work_order_number: raw.work_order_number || "",
    booking_id: raw.booking_id || "",
    booking_number: raw.booking_number || "",
    booking_date: raw.booking_date ?? null,
    customer_id: raw.customer_id || raw.customer?.id || "",
    customer_name: raw.customer_name || raw.customer?.name || "Valued Customer",
    customer_email: raw.customer_email || raw.customer?.email || "",
    customer_phone: raw.customer_phone || raw.customer?.phone || "",
    vehicle_id: raw.vehicle_id || raw.vehicle?.id || "",
    vehicle_display: raw.vehicle_display || vehicleName || "Vehicle",
    vehicle_registration_plate:
      raw.vehicle_registration_plate || raw.vehicle?.registration_plate || "",
    vehicle_vin: raw.vehicle_vin || raw.vehicle?.vin || "",
    total_amount: raw.total_amount || "0.00",
    quotation_amount: raw.quotation_amount || "0.00",
    approved_change_orders_amount: raw.approved_change_orders_amount || "0.00",
    deposit_paid: raw.deposit_paid || "0.00",
    final_balance_paid: raw.final_balance_paid || raw.final_payment || "0.00",
    total_paid: raw.total_paid || "0.00",
    outstanding: raw.outstanding || "0.00",
    currency: raw.currency || "",
    settlement_status: raw.settlement_status || "UNPAID",
    work_order_status: raw.work_order_status || "",
    created_at: raw.created_at || "",
    has_invoice: raw.has_invoice ?? Boolean(raw.invoice),
    invoice_number: raw.invoice_number ?? raw.invoice?.invoice_number ?? null,
  };
}

export function normalizeWorkshopSettlementsResponse(
  raw: RawWorkshopSettlementsResponse
): WorkshopSettlementsResponse {
  const rawSummary = raw.summary || {};
  return {
    summary: {
      total_work_order_value: rawSummary.total_work_order_value || "0.00",
      advance_deposits_received: rawSummary.advance_deposits_received || "0.00",
      final_payments_received: rawSummary.final_payments_received || "0.00",
      total_amount_collected: rawSummary.total_amount_collected || "0.00",
      outstanding_customer_balance: rawSummary.outstanding_customer_balance || "0.00",
      currency: rawSummary.currency || "",
      has_mixed_currencies: rawSummary.has_mixed_currencies,
      totals_by_currency: rawSummary.totals_by_currency,
      total_work_orders_count:
        rawSummary.total_work_orders_count ?? rawSummary.total_work_orders ?? 0,
      fully_paid_count: rawSummary.fully_paid_count ?? 0,
      partially_paid_count: rawSummary.partially_paid_count ?? 0,
      unpaid_count: rawSummary.unpaid_count ?? 0,
    },
    results: (raw.results || []).map(normalizeWorkshopSettlementItem),
    count: raw.count ?? 0,
    page: raw.page ?? 1,
    page_size: raw.page_size ?? 20,
    total_pages: raw.total_pages ?? 1,
  };
}

export interface WorkshopSettlementsResponse {
  summary: WorkshopSettlementSummaryMetrics;
  results: WorkshopWorkOrderSettlementItem[];
  count: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface WorkshopInvoiceItem {
  id: string;
  invoice_number: string;
  work_order_id: string;
  work_order_number: string;
  booking_id: string;
  booking_number: string;
  customer_name: string;
  customer_email: string;
  vehicle_display: string;
  vehicle_registration_plate: string;
  invoice_date: string;
  due_date: string | null;
  subtotal: string;
  tax_amount: string;
  total_amount: string;
  amount_paid: string;
  outstanding_balance: string;
  currency: string;
  status: "PAID" | "PARTIALLY_PAID" | "UNPAID" | "VOID" | string;
  created_at: string;
}

export interface RawWorkshopInvoicesResponse {
  results?: RawWorkOrderInvoice[];
  count?: number;
  page?: number;
  page_size?: number;
  total_pages?: number;
}

export function normalizeWorkshopInvoiceItem(raw: RawWorkOrderInvoice): WorkshopInvoiceItem {
  const normalized = normalizeWorkOrderInvoice(raw);
  const veh = normalized.invoice_data?.vehicle;
  const vehYear = veh?.year ? `${veh.year} ` : "";
  const vehName = `${vehYear}${veh?.make || ""} ${veh?.model || ""}`.trim();
  const invDate = (raw as Partial<WorkshopInvoiceItem>).invoice_date || (normalized.issued_at ? normalized.issued_at.split("T")[0] : "");
  return {
    id: normalized.id,
    invoice_number: normalized.invoice_number,
    work_order_id: normalized.work_order_id || normalized.work_order || normalized.id,
    work_order_number: normalized.work_order_number,
    booking_id: (raw as Partial<WorkshopInvoiceItem>).booking_id || "",
    booking_number: normalized.booking_number,
    customer_name: normalized.customer_name,
    customer_email: normalized.customer_email,
    vehicle_display: (raw as Partial<WorkshopInvoiceItem>).vehicle_display || vehName || "Vehicle",
    vehicle_registration_plate:
      (raw as Partial<WorkshopInvoiceItem>).vehicle_registration_plate || veh?.registration_plate || "",
    invoice_date: invDate,
    due_date: (raw as Partial<WorkshopInvoiceItem>).due_date ?? null,
    subtotal: (raw as Partial<WorkshopInvoiceItem>).subtotal ?? normalized.subtotal_amount,
    tax_amount: normalized.tax_amount,
    total_amount: normalized.total_amount,
    amount_paid: (raw as Partial<WorkshopInvoiceItem>).amount_paid ?? normalized.total_paid_amount ?? "0.00",
    outstanding_balance: (raw as Partial<WorkshopInvoiceItem>).outstanding_balance ?? normalized.amount_due,
    currency: normalized.currency,
    status: normalized.status,
    created_at: normalized.created_at,
  };
}

export function normalizeWorkshopInvoicesResponse(raw: RawWorkshopInvoicesResponse): WorkshopInvoicesResponse {
  return {
    results: (raw.results || []).map(normalizeWorkshopInvoiceItem),
    count: raw.count ?? 0,
    page: raw.page ?? 1,
    page_size: raw.page_size ?? 20,
    total_pages: raw.total_pages ?? 1,
  };
}

export interface WorkshopInvoicesResponse {
  results: WorkshopInvoiceItem[];
  count: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface WorkshopBooking {
  id: string;
  booking_number: string;
  workshop: string;
  workshop_name: string;
  workshop_city: string;
  workshop_country?: string;
  currency?: string;
  workshop_phone: string;
  workshop_email: string;
  buyer: string;
  buyer_name: string;
  buyer_email: string;
  vehicle: string;
  vehicle_make: string;
  vehicle_model: string;
  vehicle_year: number | null;
  vehicle_registration_plate: string;
  vehicle_vin: string;
  current_odometer: number | null;
  odometer_unit: string;
  preferred_date: string;
  preferred_time_slot: string;
  scheduled_appointment_start?: string | null;
  scheduled_appointment_end?: string | null;
  customer_notes: string;
  reported_faults: string;
  assigned_technician?: string | null;
  assigned_technician_name?: string | null;
  internal_notes: string;
  status: "REQUESTED" | "UNDER_REVIEW" | "ACCEPTED" | "REJECTED" | "QUOTED" | "CONFIRMED" | "CANCELLED";
  booking_reference?: string;
  customer_name?: string;
  buyer_id?: string;
  vehicle_registration?: string;
  rejection_reason?: string;
  cancellation_reason?: string;
  cancelled_at?: string | null;
  service_items: WorkshopBookingServiceItem[];
  quotations: WorkshopQuotation[];
  active_quotation?: WorkshopQuotation | null;
  work_order_id?: string | null;
  work_order_number?: string | null;
  work_order_status?: string | null;
  work_order_technician?: string | null;
  work_order_tasks_count?: number;
  work_order_created_at?: string | null;
  work_order?: WorkOrderDetail | null;
  has_review?: boolean;
  review_id?: string | null;
  review_rating?: number | null;
  is_review_eligible?: boolean;
  audit_logs?: Array<{
    id: string;
    event_type: string;
    action: string;
    created_at: string | null;
    status: string;
    metadata: Record<string, unknown>;
  }>;
  refunds?: WorkshopRefundDetail[];
  created_at: string;
  updated_at: string;
}

export interface PlatformWorkshopReview {
  id: string;
  workshop: string;
  workshop_name: string;
  booking: string;
  work_order?: string | null;
  buyer_name?: string;
  vehicle_display?: string;
  rating: number;
  communication_rating?: number | null;
  workmanship_rating?: number | null;
  pricing_transparency_rating?: number | null;
  title: string;
  comment: string;
  is_verified_service: boolean;
  status: "PENDING" | "APPROVED" | "FLAGGED" | "REJECTED";
  workshop_reply?: string;
  workshop_reply_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface WorkshopReputationSummary {
  average_rating: number;
  total_reviews: number;
  distribution: Record<string, number>;
  sub_ratings?: {
    communication?: number;
    workmanship?: number;
    pricing_transparency?: number;
  };
}

export interface WorkshopMessage {
  id: string;
  conversation_id: string;
  sender_id: string;
  sender_name: string;
  sender_type: "BUYER" | "WORKSHOP" | "SYSTEM";
  content: string;
  attachment_url?: string;
  is_read: boolean;
  read_at?: string | null;
  created_at: string;
}

export interface WorkshopConversation {
  id: string;
  booking_id: string;
  booking_number: string;
  workshop_id: string;
  workshop_name: string;
  vehicle_make?: string;
  vehicle_model?: string;
  vehicle_year?: number | null;
  vehicle_registration_plate?: string;
  buyer_id: string;
  buyer_name: string;
  last_message?: {
    id: string;
    content: string;
    sender_type: "BUYER" | "WORKSHOP" | "SYSTEM";
    is_read: boolean;
    created_at: string;
  } | null;
  unread_count: number;
  last_message_at: string;
  created_at: string;
  updated_at: string;
}

export interface WorkOrderTaskItem {
  id: string;
  work_order: string;
  description: string;
  assigned_technician?: string | null;
  assigned_technician_name?: string | null;
  estimated_labour_minutes: number;
  actual_labour_minutes: number;
  status: "PENDING" | "IN_PROGRESS" | "COMPLETED" | "BLOCKED";
  status_display?: string;
  started_at?: string | null;
  completed_at?: string | null;
  notes?: string;
  order_index: number;
  created_at?: string;
  updated_at?: string;
}

export interface WorkOrderPartUsageItem {
  id: string;
  work_order: string;
  part_name: string;
  part_number?: string;
  description?: string;
  catalogue_part?: string | null;
  inventory_item?: string | null;
  is_stock_deducted?: boolean;
  quantity: string;
  unit_cost: string;
  total_cost: string;
  usage_date: string;
  added_by?: string | null;
  added_by_name?: string | null;
  created_at?: string;
}

export type ChangeOrderStatus = "DRAFT" | "SUBMITTED" | "APPROVED" | "REJECTED" | "CANCELLED";

export interface ChangeOrderLineItem {
  id: string;
  item_type: "LABOUR" | "PART" | "DIAGNOSTIC" | "DISPOSAL" | "OTHER";
  item_type_display?: string;
  description: string;
  part_number?: string;
  catalogue_part?: string | null;
  quantity: string;
  unit_price: string;
  line_total: string;
  estimated_labour_minutes?: number | null;
  created_at?: string;
}

export interface ChangeOrder {
  id: string;
  change_order_number: string;
  work_order?: string;
  work_order_number?: string;
  version: number;
  status: ChangeOrderStatus;
  status_display?: string;
  reason: string;
  subtotal_labour: string;
  subtotal_parts: string;
  subtotal_other: string;
  discount_amount: string;
  tax_rate_percent: string;
  tax_amount: string;
  additional_amount: string;
  revised_authorized_total: string;
  currency: string;
  created_by_name?: string | null;
  submitted_at?: string | null;
  reviewed_by_name?: string | null;
  reviewed_at?: string | null;
  buyer_notes?: string;
  workshop_notes?: string;
  line_items: ChangeOrderLineItem[];
  created_at: string;
  updated_at?: string;
}

export interface CreateChangeOrderPayload {
  reason: string;
  discount_amount?: string | number;
  tax_rate_percent?: string | number;
  workshop_notes?: string;
  submit_for_approval?: boolean;
  line_items: Array<{
    item_type: string;
    description: string;
    part_number?: string;
    catalogue_part_id?: string | null;
    quantity: string | number;
    unit_price: string | number;
    estimated_labour_minutes?: number | null;
  }>;
}

export type WorkOrderStatus = "ASSIGNED" | "IN_PROGRESS" | "AWAITING_PARTS" | "QUALITY_CHECK" | "COMPLETED" | "CANCELLED";

export interface WorkOrderSummary {
  id: string;
  work_order_number: string;
  booking: string;
  booking_number: string;
  quotation: string;
  quotation_number: string;
  workshop_country?: string | null;
  quotation_currency?: string | null;
  currency?: string | null;
  vehicle_make: string;
  vehicle_model: string;
  vehicle_year: number | null;
  vehicle_registration_plate: string;
  lead_technician?: string | null;
  lead_technician_name?: string | null;
  lead_technician_is_active?: boolean;
  status: WorkOrderStatus;
  status_display: string;
  started_at?: string | null;
  completed_at?: string | null;
  total_parts_cost: string;
  total_actual_labour_minutes: number;
  total_estimated_labour_minutes: number;
  task_count: number;
  assigned_technician_ids?: string[];
  authorized_total_amount?: string;
  approved_change_orders_amount?: string;
  has_pending_change_orders?: boolean;
  current_odometer?: number | null;
  odometer_unit?: string | null;
  vehicle_odometer_unit?: string | null;
  odometer_unit_mismatch?: boolean;
  created_at: string;
  updated_at?: string;
}

export interface WorkOrderStatusUpdateWarning {
  code: string;
  message: string;
  vehicle_odometer_unit: string;
  work_order_odometer_unit: string;
  vehicle_current_odometer: number | null;
  work_order_odometer_reading: number | null;
}

export interface WorkOrderStatusUpdateResponse {
  status: string;
  message: string;
  work_order: WorkOrderDetail;
  warnings?: WorkOrderStatusUpdateWarning[];
}

export interface WorkOrderDetail extends WorkOrderSummary {
  quotation_total: string;
  quotation_currency: string;
  buyer_name: string;
  buyer_email: string;
  buyer_phone: string;
  customer_notes?: string;
  reported_faults?: string;
  lead_technician_email?: string | null;
  internal_notes: string;
  quality_notes: string;
  cancellation_reason?: string;
  tasks: WorkOrderTaskItem[];
  parts_used: WorkOrderPartUsageItem[];
  planned_parts?: QuotationLineItem[];
  change_orders?: ChangeOrder[];
  settlement_status?: "UNSETTLED" | "PARTIALLY_SETTLED" | "SETTLED" | "REFUNDED";
  settlement_status_display?: string;
  outstanding_balance?: string;
  total_amount_paid?: string;
  original_quotation_amount?: string;
  verified_deposit_amount?: string;
  verified_balance_paid_amount?: string;
  is_fully_settled?: boolean;
  payments?: WorkOrderPaymentItem[];
  invoice_number?: string | null;
}

export interface TechnicianDashboardSummary {
  total_assigned_work_orders: number;
  assigned_count: number;
  in_progress_count: number;
  awaiting_parts_count: number;
  quality_check_count: number;
  completed_count: number;
  pending_tasks_count: number;
  in_progress_tasks_count: number;
  blocked_tasks_count: number;
  completed_tasks_count: number;
  total_labour_minutes_logged: number;
}

export interface TechnicianDashboardResponse {
  status: string;
  workshop: {
    id: string;
    business_name: string;
    city: string;
  };
  summary: TechnicianDashboardSummary;
}

export interface TechnicianInventoryPartItem {
  id: string;
  name: string;
  brand: string;
  mpn: string;
  category_name: string;
  stock_quantity: number;
  status: string;
  is_in_stock: boolean;
}

export interface TechnicianWorkOrderTask {
  id: string;
  work_order: string;
  description: string;
  assigned_technician?: string | null;
  assigned_technician_name?: string | null;
  estimated_labour_minutes: number;
  actual_labour_minutes: number;
  status: "PENDING" | "IN_PROGRESS" | "COMPLETED" | "BLOCKED";
  status_display?: string;
  started_at?: string | null;
  completed_at?: string | null;
  notes?: string;
  order_index: number;
  can_current_user_edit: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface TechnicianWorkOrderPartUsage {
  id: string;
  work_order: string;
  part_name: string;
  part_number?: string;
  description?: string;
  catalogue_part?: string | null;
  inventory_item?: string | null;
  is_stock_deducted: boolean;
  quantity: string;
  usage_date: string;
  added_by?: string | null;
  added_by_name?: string | null;
  created_at?: string;
  updated_at?: string;
}

export interface TechnicianWorkOrderLabourEntry {
  id: string;
  work_order: string;
  task?: string | null;
  task_description?: string | null;
  technician: string;
  technician_name?: string | null;
  description: string;
  minutes_spent: number;
  performed_at: string;
  notes?: string;
  can_edit: boolean;
  created_at?: string;
  updated_at?: string;
}

export interface TechnicianApprovedScopeItem {
  id: string;
  item_type: string;
  description: string;
  part_number?: string;
  quantity: string;
  estimated_labour_minutes?: number | null;
}

export interface TechnicianRepairActivityItem {
  id: string;
  event_type: string;
  action: string;
  created_at: string | null;
  metadata?: Record<string, unknown>;
}

export interface TechnicianVehicleServiceHistoryItem {
  id: string;
  service_title: string;
  description: string;
  service_date: string | null;
  odometer_reading?: number | null;
  odometer_unit?: string | null;
  service_centre_name?: string;
  source?: string;
}

export interface TechnicianWorkOrderSummary {
  id: string;
  work_order_number: string;
  booking: string;
  booking_number: string;
  quotation_number: string;
  workshop: string;
  workshop_name: string;
  workshop_city?: string;
  workshop_country?: string | null;
  buyer_name: string;
  vehicle?: string | null;
  vehicle_make: string;
  vehicle_model: string;
  vehicle_year: number | null;
  vehicle_registration_plate: string;
  vehicle_vin?: string;
  current_odometer?: number | null;
  odometer_unit?: string | null;
  vehicle_odometer_unit?: string | null;
  odometer_unit_mismatch?: boolean;
  lead_technician?: string | null;
  lead_technician_name?: string | null;
  lead_technician_is_active?: boolean;
  is_lead_technician: boolean;
  assigned_technician_ids: string[];
  my_assigned_tasks_count: number;
  status: WorkOrderStatus;
  status_display: string;
  preferred_date?: string | null;
  preferred_time_slot?: string;
  scheduled_appointment_start?: string | null;
  scheduled_appointment_end?: string | null;
  schedule_urgency?: "OVERDUE" | "DUE_TODAY" | "DUE_SOON" | "NORMAL" | string;
  service_summary?: string;
  started_at?: string | null;
  completed_at?: string | null;
  total_actual_labour_minutes: number;
  total_estimated_labour_minutes: number;
  task_count: number;
  completed_task_count: number;
  created_at: string;
  updated_at?: string;
}

export interface TechnicianWorkOrderDetail extends TechnicianWorkOrderSummary {
  buyer_phone?: string;
  customer_notes?: string;
  reported_faults?: string;
  assigned_by_name?: string | null;
  assigned_at?: string | null;
  quality_inspected_at?: string | null;
  quality_inspected_by_name?: string | null;
  quality_notes?: string;
  requested_services?: Array<{ id: string; service_name: string; estimated_duration_minutes: number }>;
  approved_scope_items?: TechnicianApprovedScopeItem[];
  planned_parts?: TechnicianApprovedScopeItem[];
  approved_additional_work?: Array<{
    id: string;
    change_order_number: string;
    reason: string;
    items: Array<{
      id: string;
      item_type: string;
      description: string;
      part_number?: string;
      quantity: string;
    }>;
  }>;
  tasks: TechnicianWorkOrderTask[];
  parts_used: TechnicianWorkOrderPartUsage[];
  labour_entries: TechnicianWorkOrderLabourEntry[];
  repair_activity?: TechnicianRepairActivityItem[];
  vehicle_service_history?: TechnicianVehicleServiceHistoryItem[];
  available_transitions?: string[];
}

export interface TechnicianWorkOrderStatusUpdateResponse {
  status: string;
  message: string;
  work_order: TechnicianWorkOrderDetail;
  warnings?: WorkOrderStatusUpdateWarning[];
}

export interface WorkshopTechnicianMember {
  id: string;
  membership_id?: string;
  email: string;
  full_name: string;
  role: string;
  role_display?: string;
  is_active?: boolean;
  joined_at?: string;
}

export interface WorkshopTeamMember {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  role: "OWNER" | "ADMIN" | "TECHNICIAN" | "ANALYST" | "MEMBER" | string;
  role_display: string;
  is_active: boolean;
  joined_at: string;
  updated_at?: string;
  active_work_orders_count: number;
  completed_work_orders_count: number;
  total_work_orders_count: number;
}

export interface WorkshopTeamSummary {
  total_count: number;
  active_technicians_count: number;
  inactive_technicians_count: number;
  managers_count: number;
}

export interface WorkshopTeamListResponse {
  status: string;
  summary: WorkshopTeamSummary;
  results: WorkshopTeamMember[];
}

export interface WorkshopEligibleUserLookup {
  user_id: string;
  email: string;
  full_name: string;
  account_active: boolean;
  membership_id: string | null;
  current_workshop_role: string | null;
  current_workshop_status: "NONE" | "ACTIVE" | "INACTIVE";
  eligible_to_add: boolean;
}

export interface WorkshopEligibleUserLookupResponse {
  status: string;
  user: WorkshopEligibleUserLookup;
}

export interface WorkshopTeamMutationResponse {
  status: string;
  message: string;
  member: WorkshopTeamMember;
}

// ==========================================
// R1 Commercial Control Plane Type Definitions
// ==========================================

export interface CommercialPage<T> {
  count: number;
  next: string | null;
  previous: string | null;
  results: T[];
}

export type CommercialCatalogueStatus = "DRAFT" | "ILLUSTRATIVE" | "APPROVED" | "RETIRED";
export type CountryGateStatus =
  | "DESIGNED"
  | "LEGALLY_REVIEWED"
  | "PARTNER_VERIFIED"
  | "FINANCE_SIGNED"
  | "TECHNICAL_REHEARSED"
  | "ENABLED"
  | "SUSPENDED"
  | "WITHDRAWN";

export interface CommercialStatusTransition {
  to_status: string;
  reason: string;
  approval_reference?: string;
}

export interface CommercialSkuPayload {
  sku_code: string;
  name: string;
  description?: string;
  family: string;
  revenue_code: string;
  vertical: string;
  fee_basis: string;
  entitlement_type?: string;
  billing_interval?: string;
  tax_class?: string;
  refund_policy_id?: string;
  illustrative_band_note?: string;
}

export interface CommercialSku extends Required<Omit<CommercialSkuPayload, "description">> {
  id: string;
  version: number;
  description: string;
  is_regulated: boolean;
  status: CommercialCatalogueStatus;
  status_reason: string;
  approval_reference: string;
  approved_at: string | null;
  created_by_email: string | null;
  approved_by_email: string | null;
  created_at: string;
  updated_at: string;
}

export interface CommercialRatePayload {
  sku: string;
  name: string;
  country_code: string;
  currency: string;
  payer_role: string;
  plan_code?: string;
  priority?: number;
  effective_from: string;
  effective_to?: string | null;
  flat_amount_minor?: number | null;
  percentage_bps?: number | null;
  min_fee_minor?: number | null;
  max_fee_minor?: number | null;
}

export interface CommercialRateSchedule {
  id: string;
  name: string;
  sku: string;
  sku_code: string;
  sku_version: number;
  fee_basis: string;
  country_code: string;
  vertical: string;
  currency: string;
  currency_exponent: number | null;
  payer_role: string;
  plan_code: string;
  priority: number;
  effective_from: string;
  effective_to: string | null;
  flat_amount_minor: number | null;
  percentage_bps: number | null;
  min_fee_minor: number | null;
  max_fee_minor: number | null;
  status: CommercialCatalogueStatus;
  status_reason: string;
  approval_reference: string;
  approved_at: string | null;
  created_by_email: string | null;
  approved_by_email: string | null;
  created_at: string;
}

export interface PartyRoleProfilePayload {
  code: string;
  name: string;
  profile_type: string;
  country_code: string;
  vertical: string;
  seller_of_record: string;
  service_performer: string;
  platform_role: string;
  payment_role: string;
  tax_party: string;
  invoice_issuer: string;
  licensed_partner_required?: boolean;
  legal_memo_reference?: string;
  effective_from: string;
  effective_to?: string | null;
}

export interface PartyRoleProfile extends PartyRoleProfilePayload {
  id: string;
  version: number;
  is_gated: boolean;
  status: "DRAFT" | "APPROVED" | "RETIRED";
  status_reason: string;
  approval_reference: string;
  approved_at: string | null;
  created_by_email: string | null;
  approved_by_email: string | null;
  created_at: string;
}

export interface CountryGatePayload {
  country_code: string;
  vertical: string;
  capability: string;
  allowed_currencies?: string[];
  tax_schedule_reference?: string;
  notes?: string;
}

export interface CountryGateTransitionRecord {
  id: string;
  from_status: CountryGateStatus;
  to_status: CountryGateStatus;
  version_after: number;
  actor_email: string;
  reason: string;
  evidence_reference: string;
  created_at: string;
}

export interface CountryGateReadiness {
  country_code: string;
  currency: string | null;
  primary_provider: string | null;
  provider_ready: boolean;
  merchant_eligible: boolean;
  tax_ready: boolean;
  tax_configured: boolean;
  payment_methods_configured: boolean;
  advertising_pricing_ready: boolean;
  advertising_pricing_status?: "APPROVED" | "PLACEHOLDER" | "UNCONFIGURED";
  advertising_tax_ready: boolean;
  advertising_ready: boolean;
  can_enable: boolean;
  blocking_reasons: string[];
}

export interface AdminCountryGateEntry {
  id: string;
  vertical: string;
  capability: string;
  status: CountryGateStatus;
  version: number;
  allowed_currencies: string[];
  tax_schedule_reference: string;
  is_open: boolean;
  is_regulated: boolean;
}

export interface AdminCountryReadinessItem {
  country_code: string;
  name: string;
  currency: string;
  currency_symbol: string;
  currency_exponent: number;
  primary_provider: string | null;
  supported_methods: string[];
  verified_payment_methods?: string[];
  unverified_payment_methods?: string[];
  provider_ready: boolean;
  merchant_eligible: boolean;
  tax_ready: boolean;
  tax_configured: boolean;
  tax_scheme: string;
  tax_id_label: string;
  tax_inclusive?: boolean;
  payment_methods_configured: boolean;
  advertising_pricing_ready: boolean;
  advertising_pricing_status?: "APPROVED" | "PLACEHOLDER" | "UNCONFIGURED";
  advertising_tax_ready: boolean;
  advertising_ready: boolean;
  advertising_blocking_reasons: string[];
  country_gate_status: string;
  gates: AdminCountryGateEntry[];
  checkout_enabled: boolean;
  live_activation_ready: boolean;
  blocking_reasons: string[];
}

export interface AdminProviderReadinessSummary {
  provider: string;
  test_mode: boolean;
  is_configured: boolean;
  has_valid_webhook_secret: boolean;
  is_ready: boolean;
}

export interface AdminRegionalReadinessResponse {
  summary: {
    total_countries: number;
    enabled_checkout_count: number;
    advertising_ready_count: number;
    live_activation_ready_count: number;
    live_advertising_charges_enabled: boolean;
  };
  providers: Record<string, AdminProviderReadinessSummary>;
  countries: AdminCountryReadinessItem[];
}

export interface CountryGate {
  id: string;
  country_code: string;
  vertical: string;
  capability: string;
  status: CountryGateStatus;
  version: number;
  is_open: boolean;
  is_regulated: boolean;
  allowed_currencies: string[];
  tax_schedule_reference: string;
  notes: string;
  allowed_next_statuses: CountryGateStatus[];
  readiness?: CountryGateReadiness;
  transitions?: CountryGateTransitionRecord[];
  created_at: string;
  updated_at: string;
}

export interface CommercialFeeItem {
  sku_code: string;
  payer_role: string;
  quantity?: number;
  plan_code?: string;
}

export interface CommercialQuoteRequest {
  country_code: string;
  vertical: string;
  currency: string;
  customer_role: string;
  role_profile_code: string;
  fee_items: CommercialFeeItem[];
  face_value_minor?: number;
  discount_minor?: number;
  delivery_minor?: number;
  tax_minor?: number;
  terms_version?: string;
  tax_determination_reference?: string;
  organisation_id?: string | null;
  seller_organisation_id?: string | null;
}

export interface CommercialQuoteLine {
  position?: number;
  line_type: "FACE_VALUE" | "DISCOUNT" | "DELIVERY" | "TAX" | "PLATFORM_FEE";
  description: string;
  sku_code: string;
  sku_version: number | null;
  quantity: number;
  amount_minor: number;
  payer_role: string;
  is_customer_payable: boolean;
  sku_status?: string | null;
  rate_status?: string | null;
}

export interface CommercialBlockingReason {
  rule: string;
  message: string;
}

export interface CommercialQuotePreview {
  binding: false;
  pricing_label: "NON_BINDING_PREVIEW";
  country_code: string;
  vertical: string;
  currency: string;
  currency_exponent: number;
  face_value_minor: number;
  discount_minor: number;
  delivery_minor: number;
  tax_minor: number;
  commissionable_base_minor: number;
  platform_fee_minor: number;
  customer_total_minor: number;
  lines: CommercialQuoteLine[];
  parties: Record<string, string | number | boolean> | null;
  blocking_reasons: CommercialBlockingReason[];
  would_be_binding: boolean;
}

export interface CommercialQuote {
  id: string;
  quote_number: string;
  customer_email: string;
  customer_role: string;
  country_code: string;
  vertical: string;
  currency: string;
  currency_exponent: number;
  face_value_minor: number;
  discount_minor: number;
  delivery_minor: number;
  tax_minor: number;
  commissionable_base_minor: number;
  platform_fee_minor: number;
  customer_total_minor: number;
  gate_version: number;
  terms_version: string;
  terms_hash: string;
  expires_at: string;
  status: "ISSUED" | "ACCEPTED" | "EXPIRED" | "VOID";
  effective_status: "ISSUED" | "ACCEPTED" | "EXPIRED" | "VOID";
  accepted_at: string | null;
  lines: CommercialQuoteLine[];
  created_at: string;
}

export interface OutboxEventRecord {
  id: string;
  topic: string;
  schema_version: number;
  aggregate_type: string;
  aggregate_id: string;
  payload: Record<string, unknown>;
  correlation_id: string;
  occurred_at: string;
  status: "PENDING" | "PUBLISHED" | "FAILED";
  attempts: number;
  published_at: string | null;
  last_error: string;
}

export interface CommercialPlansResponse {
  market: string;
  activated_verticals: string[];
  plans: Array<{
    sku_code: string;
    version: number;
    name: string;
    description: string;
    family: string;
    vertical: string;
    fee_basis: string;
    billing_interval: string;
    entitlement_type: string;
    rates: Array<{
      currency: string;
      currency_exponent: number;
      payer_role: string;
      plan_code: string;
      flat_amount_minor: number | null;
      percentage_bps: number | null;
      min_fee_minor: number | null;
      max_fee_minor: number | null;
      effective_from: string;
      effective_to: string | null;
    }>;
  }>;
  disclosure: string;
}

// ==========================================
// Phase 7.1: Bulk Upload Types
// ==========================================

export interface BulkUploadJob {
  id: string;
  seller?: string | null;
  seller_name?: string | null;
  organisation?: string | null;
  organisation_name?: string | null;
  upload_type: "VEHICLES" | "SPARE_PARTS";
  status: "PENDING" | "PARSING" | "PROCESSING" | "COMPLETED" | "PARTIALLY_FAILED" | "FAILED";
  duplicate_policy: "SKIP" | "FAIL_ROW";
  filename: string;
  file_size_bytes: number;
  image_archive?: string | null;
  image_archive_size_bytes?: number;
  image_status?: "NONE" | "PENDING" | "PROCESSING" | "COMPLETED" | "PARTIALLY_FAILED" | "FAILED";
  total_rows: number;
  processed_rows: number;
  successful_rows: number;
  failed_rows: number;
  duplicate_rows: number;
  total_images?: number;
  processed_images?: number;
  matched_images?: number;
  unmatched_images?: number;
  failed_images?: number;
  progress_percentage: number;
  is_finished: boolean;
  started_at?: string | null;
  completed_at?: string | null;
  error_summary?: string;
  created_at: string;
}

export interface BulkUploadRowError {
  id: string;
  job: string;
  row_number: number;
  field_name: string;
  error_code: string;
  error_message: string;
  raw_data: Record<string, string>;
  is_resolved: boolean;
  created_at: string;
}

export interface BulkUploadImageError {
  id: string;
  job: string;
  filename: string;
  matched_identifier?: string;
  error_code: string;
  error_message: string;
  file_size_bytes: number;
  created_at: string;
}

export interface PaginatedBulkUploadJobs {
  count: number;
  next?: string | null;
  previous?: string | null;
  results: BulkUploadJob[];
}

export interface PaginatedBulkUploadRowErrors {
  count: number;
  next?: string | null;
  previous?: string | null;
  results: BulkUploadRowError[];
}

export interface PaginatedBulkUploadImageErrors {
  count: number;
  next?: string | null;
  previous?: string | null;
  results: BulkUploadImageError[];
}

export interface BulkUploadListParams {
  upload_type?: "VEHICLES" | "SPARE_PARTS" | string;
  status?: string;
  page?: number;
  page_size?: number;
}

export interface BulkUploadErrorListParams {
  is_resolved?: boolean;
  page?: number;
  page_size?: number;
}

// =============================================================================
// PHASE 7.2: SPONSORED LISTINGS & ADVERTISING TYPES
// =============================================================================

export type CampaignType = "VEHICLES" | "SPARE_PARTS";

export type CampaignStatus =
  | "DRAFT"
  | "PENDING_APPROVAL"
  | "APPROVED"
  | "PAYMENT_PENDING"
  | "SCHEDULED"
  | "ACTIVE"
  | "PAUSED"
  | "COMPLETED"
  | "REJECTED"
  | "CANCELLED";

export type CampaignPaymentStatus =
  | "UNPAID"
  | "PENDING"
  | "PAID"
  | "FAILED"
  | "REFUND_PENDING"
  | "PARTIALLY_REFUNDED"
  | "REFUNDED";

export interface SponsoredListingItem {
  id: string;
  campaign: string;
  target_type: CampaignType;
  vehicle_listing?: string | null;
  part_listing?: string | null;
  bid_weight: number;
  impression_count: number;
  click_count: number;
  ctr_percentage: number;
  is_active: boolean;
  created_at: string;
  listing_title: string;
  listing_price?: string | null;
  listing_currency: string;
  listing_image?: string | null;
  listing_status: string;
}

export interface CampaignPaymentRecord {
  id: string;
  provider: string;
  gateway_reference: string;
  gateway_payment_id: string;
  amount_minor: number;
  currency: string;
  payment_status: CampaignPaymentStatus;
  paid_at?: string | null;
  refund_amount_minor: number;
  refunded_at?: string | null;
  created_at: string;
}

export interface AdvertisingCampaign {
  id: string;
  seller: string;
  seller_email: string;
  seller_name: string;
  organisation?: string | null;
  organisation_name?: string | null;
  title: string;
  description: string;
  campaign_type: CampaignType;
  campaign_type_display: string;
  status: CampaignStatus;
  status_display: string;
  payment_status: CampaignPaymentStatus;
  payment_status_display: string;
  currency: string;
  target_country: string;
  package_code: string;
  duration_days: number;
  start_date: string;
  end_date: string;
  total_budget_minor: number;
  spent_amount_minor: number;
  daily_rate_minor: number;
  net_amount_minor: number;
  tax_amount_minor: number;
  tax_rate_percent: string;
  tax_regime: string;
  sac_code: string;
  total_impressions: number;
  total_clicks: number;
  ctr_percentage: number;
  remaining_budget_minor: number;
  listings_count: number;
  sponsored_listings: SponsoredListingItem[];
  payments: CampaignPaymentRecord[];
  approval_notes?: string | null;
  rejection_reason?: string | null;
  approved_by?: string | null;
  approved_by_email?: string | null;
  approved_at?: string | null;
  rejected_at?: string | null;
  payment_reference?: string | null;
  created_at: string;
  updated_at: string;
}

export interface CampaignPricingQuote {
  package_code: string;
  duration_days: number;
  currency: string;
  net_amount_minor: number;
  tax_amount_minor: number;
  total_amount_minor: number;
  daily_rate_minor: number;
  tax_rate_percent: number;
  tax_regime: string;
  sac_code: string;
  country: string;
}

export interface CampaignAnalytics {
  campaign_id: string;
  title: string;
  status: CampaignStatus;
  currency: string;
  total_budget_minor: number;
  spent_amount_minor: number;
  total_impressions: number;
  total_clicks: number;
  click_through_rate_pct: number;
  daily_metrics: {
    date: string;
    impressions: number;
    clicks: number;
    ctr_pct: number;
    spend_minor: number;
  }[];
  listings_metrics: {
    sponsored_listing_id: string;
    listing_id: string;
    target_type: CampaignType;
    title: string;
    impressions: number;
    clicks: number;
    ctr_pct: number;
    is_active: boolean;
  }[];
}

export interface SponsoredItemListing {
  id: string;
  title?: string;
  name?: string;
  make?: string;
  make_name?: string;
  model?: string;
  year?: number;
  mileage?: number;
  odometer_unit?: string | null;
  country?: string | null;
  price?: number;
  currency?: string;
  presentment?: PartPresentmentSummary | null;
  seller_name?: string;
  organisation_name?: string;
  part?: { name?: string; part_number?: string };
  part_category?: string;
  primary_image_url?: string;
  images?: Array<string | { image?: string; url?: string }>;
  [key: string]: unknown;
}

export interface SponsoredFeedItem {
  sponsored_listing_id: string;
  campaign_id: string;
  target_type: CampaignType;
  is_sponsored: boolean;
  badge_label: string;
  listing: SponsoredItemListing;
}

export interface AdminAdvertisingOverview {
  total_campaigns: number;
  active_campaigns: number;
  pending_approval: number;
  scheduled_campaigns: number;
  total_revenue_minor: number;
  revenue_by_currency?: Record<string, number>;
  total_impressions: number;
  total_clicks: number;
  overall_ctr_percent: number;
}

// ---------------------------------------------------------------------------
// Phase 7.3: Dealer B2B Pricing & Volume Discount Types
// ---------------------------------------------------------------------------

export interface DealerTier {
  id: string;
  tier_code: "STANDARD" | "SILVER" | "GOLD" | "PLATINUM" | "CUSTOM" | string;
  name: string;
  description?: string;
  baseline_discount_percentage: number;
  priority: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface DealerOrganisationProfile {
  id: string;
  organisation: string;
  organisation_name: string;
  organisation_slug?: string;
  organisation_country?: string;
  organisation_jurisdiction?: string;
  organisation_type?: string;
  tier?: string | null;
  tier_details?: DealerTier | null;
  dealer_tier?: DealerTier;
  dealer_tier_code?: string;
  is_verified_dealer?: boolean;
  status: "PENDING" | "ACTIVE" | "SUSPENDED" | "REJECTED";
  verified_at?: string | null;
  verified_by?: string | null;
  verified_by_name?: string;
  custom_discount_cap?: number | null;
  notes?: string;
  rejection_reason?: string;
  application_data?: {
    company_registration_number?: string;
    tax_id?: string;
    website_url?: string;
    contact_email?: string;
    contact_phone?: string;
    applicant_notes?: string;
    requested_tier?: string;
    submitted_by_name?: string;
    submitted_at?: string;
    rejection_reason?: string;
    admin_notes?: string;
    reviewed_by_name?: string;
    reviewed_at?: string;
  };
  created_at: string;
  updated_at: string;
}

export interface DealerApplicationSubmitPayload {
  organisation_id?: string;
  company_registration_number?: string;
  tax_id?: string;
  website_url?: string;
  contact_email?: string;
  contact_phone?: string;
  notes?: string;
  requested_tier?: string;
}

export interface DealerApplicationReviewPayload {
  action: "APPROVE" | "REJECT";
  tier_code?: string;
  rejection_reason?: string;
  admin_notes?: string;
  custom_discount_cap?: number;
}

export interface DealerPricingRule {
  id: string;
  name: string;
  description?: string;
  organisation?: string | null;
  organisation_name?: string | null;
  dealer_tier?: string | null;
  tier_name?: string | null;
  rule_type: "PERCENTAGE_DISCOUNT" | "FIXED_PRICE";
  discount_percentage: number;
  fixed_price?: string | null;
  part_listing?: string | null;
  vehicle_listing?: string | null;
  category?: string | null;
  category_name?: string | null;
  min_quantity: number;
  max_quantity?: number | null;
  priority: number;
  is_active: boolean;
  currency?: string | null;
  start_date?: string | null;
  end_date?: string | null;
  created_at: string;
  updated_at: string;
}

export interface B2BVolumeBreak {
  min_quantity: number;
  max_quantity: number | null;
  unit_price: string;
  discount_percentage: number;
  savings_per_unit: string;
  total_price: string;
}

export interface B2BListingVolumeDiscounts {
  listing_id: string;
  listing_type: "PART" | "VEHICLE";
  retail_price: string;
  currency: string;
  volume_breaks: B2BVolumeBreak[];
}

export interface B2BPriceQuote {
  listing_id: string;
  listing_type: "PART" | "VEHICLE";
  requested_quantity: number;
  retail_unit_price: string;
  dealer_unit_price: string;
  discount_per_unit: string;
  total_discount: string;
  total_net_price: string;
  effective_discount_percentage: number;
  currency: string;
  is_dealer_pricing_applied: boolean;
  tier_applied?: string | null;
  rule_applied?: {
    id: string;
    name: string;
    rule_type: string;
    discount_percentage: number;
    fixed_price: string | null;
    priority: number;
  } | null;
  moq: number;
  moq_satisfied: boolean;
  tax_estimate?: {
    taxable_amount: string;
    total_tax_amount: string;
    estimated_total_with_tax: string;
    tax_rate: string;
  } | null;
}

export interface DealerEligibilityStatus {
  is_eligible: boolean;
  organisation_id?: string | null;
  organisation_name?: string | null;
  tier?: string | null;
  baseline_discount_percentage?: number | null;
  status?: string | null;
  custom_discount_cap?: number | null;
}

// Phase 7: B2B Purchase Order Types
export type PurchaseOrderStatus =
  | "DRAFT"
  | "SUBMITTED"
  | "APPROVED"
  | "REJECTED"
  | "FULFILLED"
  | "CANCELLED";

export type PurchaseOrderItemType = "PART" | "VEHICLE";

export interface ConvertPurchaseOrderPayload {
  shipping_name?: string;
  shipping_phone?: string;
  shipping_address_line1?: string;
  shipping_address_line2?: string;
  shipping_city?: string;
  shipping_postal_code?: string;
  shipping_country?: string;
  notes?: string;
  [key: string]: unknown;
}

export interface PricingRuleSnapshot {
  rule_id?: string;
  name?: string;
  rule_type?: string;
  discount_percentage?: string | number;
  fixed_price?: string | number;
  min_quantity?: number;
  tier_code?: string;
  [key: string]: unknown;
}

export interface PurchaseOrderItem {
  id: string;
  item_type: PurchaseOrderItemType;
  part_listing?: string | null;
  part_name?: string | null;
  vehicle_listing?: string | null;
  vehicle_title?: string | null;
  title: string;
  sku_or_mpn: string;
  quantity: number;
  retail_unit_price: string;
  unit_price: string;
  discount_amount: string;
  subtotal_amount: string;
  tax_rate: string;
  tax_amount: string;
  total_amount: string;
  pricing_tier?: string;
  pricing_rule_snapshot?: PricingRuleSnapshot | Record<string, unknown>;
  image_url?: string;
  created_at: string;
  updated_at: string;
}

export interface PurchaseOrder {
  id: string;
  po_number: string;
  organisation: string;
  organisation_name?: string;
  organisation_country?: string;
  created_by?: string;
  created_by_email?: string;
  status: PurchaseOrderStatus;
  currency: string;
  subtotal_amount: string;
  tax_amount: string;
  total_amount: string;
  total_discount_amount: string;
  notes?: string;
  submitted_at?: string | null;
  approved_by?: string | null;
  approved_by_email?: string | null;
  approved_at?: string | null;
  approval_notes?: string;
  rejected_by?: string | null;
  rejected_by_email?: string | null;
  rejected_at?: string | null;
  rejection_reason?: string;
  cancelled_at?: string | null;
  cancellation_reason?: string;
  fulfilled_at?: string | null;
  order?: string | null;
  order_number?: string | null;
  item_count?: number;
  items?: PurchaseOrderItem[];
  created_at: string;
  updated_at: string;
}

export interface PaginatedPurchaseOrders {
  count: number;
  next: string | null;
  previous: string | null;
  results: PurchaseOrder[];
}

export interface PurchaseOrderListParams {
  organisation_id?: string;
  status?: string;
  search?: string;
  page?: number;
  page_size?: number;
}

// Phase 7: B2B Trade Credit, Invoices & Accounts Receivable Types
export type CreditAccountStatus = "PENDING_APPROVAL" | "ACTIVE" | "SUSPENDED" | "CLOSED";
export type PaymentTerms = "PREPAID" | "NET_15" | "NET_30" | "NET_60";
export type CreditLedgerEntryType =
  | "LIMIT_GRANTED"
  | "LIMIT_ADJUSTED"
  | "ORDER_RESERVATION"
  | "ORDER_CONSUMPTION"
  | "ORDER_RELEASE"
  | "PAYMENT_RECEIVED"
  | "REFUND_ADJUSTMENT"
  | "LIMIT_REVOKED";

export type InvoiceStatus =
  | "DRAFT"
  | "ISSUED"
  | "PARTIALLY_PAID"
  | "PAID"
  | "OVERDUE"
  | "CANCELLED";

export interface DealerCreditAccount {
  id: string;
  dealer_organisation: string;
  organisation_name: string;
  account_number: string;
  status: CreditAccountStatus;
  credit_limit: string;
  available_credit: string;
  reserved_credit: string;
  outstanding_balance: string;
  currency: string;
  payment_terms: PaymentTerms;
  payment_terms_display?: string;
  credit_utilization_percentage: number;
  approved_by?: string | null;
  approved_by_email?: string | null;
  approved_at?: string | null;
  approval_notes?: string;
  rejection_reason?: string;
  created_at: string;
  updated_at: string;
}

export interface CreditLedgerEntry {
  id: string;
  credit_account: string;
  entry_type: CreditLedgerEntryType;
  entry_type_display?: string;
  amount: string;
  balance_before: string;
  balance_after: string;
  reference_order?: string | null;
  reference_order_number?: string | null;
  reference_invoice?: string | null;
  reference_invoice_number?: string | null;
  performed_by?: string | null;
  performed_by_email?: string | null;
  description: string;
  created_at: string;
}

export interface PaginatedCreditLedgerEntries {
  count: number;
  next: string | null;
  previous: string | null;
  results: CreditLedgerEntry[];
}

export interface InvoicePayment {
  id: string;
  invoice: string;
  amount: string;
  payment_date: string;
  payment_reference: string;
  recorded_by?: string | null;
  recorded_by_email?: string | null;
  notes?: string;
  created_at: string;
}

export interface B2BInvoiceLineItem {
  title: string;
  sku_or_mpn: string;
  quantity: number;
  unit_price: string;
  subtotal: string;
  tax_amount: string;
  total: string;
}

export interface TaxBreakdownSnapshot {
  tax_regime?: string;
  tax_rate_percent?: string | number;
  tax_type?: string;
  cgst_rate?: string | number;
  cgst_amount?: string | number;
  sgst_rate?: string | number;
  sgst_amount?: string | number;
  igst_rate?: string | number;
  igst_amount?: string | number;
  vat_rate?: string | number;
  vat_amount?: string | number;
  total_tax?: string | number;
  [key: string]: unknown;
}

export interface B2BInvoice {
  id: string;
  invoice_number: string;
  dealer_organisation: string;
  organisation_name: string;
  order?: string | null;
  order_number?: string | null;
  purchase_order?: string | null;
  purchase_order_number?: string | null;
  credit_account?: string | null;
  status: InvoiceStatus;
  currency: string;
  issue_date: string;
  due_date: string;
  payment_terms: PaymentTerms;
  subtotal_amount: string;
  tax_amount: string;
  total_amount: string;
  amount_paid: string;
  outstanding_balance: string;
  line_items_snapshot?: B2BInvoiceLineItem[];
  tax_breakdown_snapshot?: TaxBreakdownSnapshot | Record<string, unknown>;
  remittance_instructions?: string;
  notes?: string;
  payments?: InvoicePayment[];
  is_overdue: boolean;
  days_overdue: number;
  created_at: string;
  updated_at: string;
}

export interface PaginatedB2BInvoices {
  count: number;
  next: string | null;
  previous: string | null;
  results: B2BInvoice[];
}

export interface B2BInvoiceListParams {
  organisation_id?: string;
  status?: string;
  search?: string;
  page?: number;
  page_size?: number;
}

export interface PaginatedFinanceCreditAccounts {
  count: number;
  next: string | null;
  previous: string | null;
  results: DealerCreditAccount[];
}

export interface CreditLimitRequestPayload {
  requested_credit_limit: string | number;
  payment_terms?: PaymentTerms;
  notes?: string;
  organisation_id?: string;
}

export interface CreditLimitApprovalPayload {
  approved_credit_limit?: string | number;
  payment_terms?: PaymentTerms;
  notes?: string;
}

export interface CreditLimitRejectionPayload {
  rejection_reason: string;
  notes?: string;
}

export interface RecordInvoicePaymentPayload {
  invoice_id: string;
  amount: string | number;
  payment_reference?: string;
  notes?: string;
}

export interface AccountsReceivableMetrics {
  total_receivables: string;
  total_overdue: string;
  total_paid_last_30_days: string;
  active_credit_accounts: number;
  pending_approval_accounts: number;
  suspended_accounts: number;
  average_credit_utilization: number;
  aging_buckets: {
    current: string;
    days_1_30: string;
    days_31_60: string;
    days_61_90: string;
    days_90_plus: string;
  };
}

// ==========================================
// Phase 7: Finance & Insurance Types
// ==========================================

export type FinanceInsurancePartnerType = "FINANCE" | "INSURANCE" | "BOTH";

export type EnquiryStatus =
  | "SUBMITTED"
  | "UNDER_REVIEW"
  | "ASSIGNED"
  | "REFERRED"
  | "PARTNER_RESPONDED"
  | "IN_PROGRESS"
  | "APPROVED"
  | "REJECTED"
  | "COMPLETED"
  | "CANCELLED";

export type EmploymentStatus =
  | "FULL_TIME"
  | "PART_TIME"
  | "SELF_EMPLOYED"
  | "RETIRED"
  | "OTHER";

export const EMPLOYMENT_STATUS_OPTIONS: ReadonlyArray<{
  value: EmploymentStatus;
  label: string;
}> = [
    { value: "FULL_TIME", label: "Employed (Full-Time)" },
    { value: "PART_TIME", label: "Employed (Part-Time)" },
    { value: "SELF_EMPLOYED", label: "Self-Employed / Business Owner" },
    { value: "RETIRED", label: "Retired" },
    { value: "OTHER", label: "Other" },
  ];

export function getEmploymentStatusLabel(status?: string | null): string {
  if (!status) return "Not specified";
  const found = EMPLOYMENT_STATUS_OPTIONS.find((opt) => opt.value === status);
  if (found) return found.label;
  return status.toLowerCase().replace(/_/g, " ");
}

export type InsuranceType =
  | "COMPREHENSIVE"
  | "THIRD_PARTY_FIRE_THEFT"
  | "THIRD_PARTY_ONLY"
  | "GAP_INSURANCE";

export type VehicleUsage =
  | "PERSONAL"
  | "COMMUTE"
  | "BUSINESS"
  | "COMMERCIAL";

export interface VehicleListingCompact {
  id: string;
  title: string;
  year?: number;
  make?: { id: string; name: string } | null;
  make_name?: string;
  model?: string;
  price?: string;
  asking_price?: string;
  currency?: string;
  country?: string;
  primary_image_url?: string;
  vin?: string;
  registration_number?: string;
  status?: string;
}

export interface FinanceInsurancePartner {
  id: string;
  name: string;
  partner_type: FinanceInsurancePartnerType;
  partner_type_display?: string;
  contact_name: string;
  contact_email: string;
  contact_phone?: string;
  website?: string;
  supported_countries?: string[];
  supported_products?: string[];
  is_active: boolean;
  approval_status?: PartnerApprovalStatus;
  portal_enabled?: boolean;
  is_portal_accessible?: boolean;
  company_registration_number?: string;
  regulator_license_number?: string;
  sla_response_hours?: number;
  organisation?: string | null;
  organisation_name?: string;
  organisation_country?: string | null;
  organisation_currency?: string | null;
  approved_at?: string | null;
  rejection_reason?: string;
  api_endpoint?: string;
  notes?: string;
  created_at: string;
  updated_at: string;
}

export type PartnerApprovalStatus = "PENDING_REVIEW" | "APPROVED" | "SUSPENDED" | "REJECTED";

export type PartnerQuoteReviewStatus =
  | "PENDING_STAFF_REVIEW"
  | "APPROVED_FOR_BUYER"
  | "REJECTED_BY_STAFF"
  | "WITHDRAWN"
  | "SUPERSEDED"
  | "EXPIRED";

export interface PartnerQuoteSubmission {
  id: string;
  enquiry_type: "FINANCE" | "INSURANCE";
  enquiry_id: string;
  enquiry_number: string;
  country?: string;
  finance_enquiry?: string | null;
  insurance_enquiry?: string | null;
  partner: string;
  partner_name: string;
  submitted_by_email?: string;
  version: number;
  external_reference?: string;
  currency: string;
  offered_loan_amount?: string | null;
  deposit_required?: string | null;
  interest_rate_percent?: string | null;
  apr_percent?: string | null;
  loan_term_months?: number | null;
  monthly_instalment?: string | null;
  arrangement_fee?: string | null;
  total_payable?: string | null;
  annual_premium?: string | null;
  monthly_premium?: string | null;
  excess_amount?: string | null;
  policy_term_months?: number | null;
  coverage_summary?: Record<string, unknown>;
  insurer_name?: string;
  conditions?: string;
  partner_remarks?: string;
  valid_until: string;
  raw_terms?: Record<string, unknown>;
  review_status: PartnerQuoteReviewStatus;
  reviewed_by_email?: string;
  reviewed_at?: string | null;
  review_notes?: string;
  published_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface ApprovedBuyerQuote {
  id: string;
  version: number;
  partner_name: string;
  external_reference?: string;
  currency: string;
  offered_loan_amount?: string | null;
  deposit_required?: string | null;
  interest_rate_percent?: string | null;
  apr_percent?: string | null;
  loan_term_months?: number | null;
  monthly_instalment?: string | null;
  arrangement_fee?: string | null;
  total_payable?: string | null;
  annual_premium?: string | null;
  monthly_premium?: string | null;
  excess_amount?: string | null;
  policy_term_months?: number | null;
  insurer_name?: string;
  coverage_summary?: Record<string, unknown>;
  conditions?: string;
  valid_until: string;
  published_at?: string | null;
}

export interface PartnerApplication {
  id: string;
  applicant_user: string;
  applicant_email: string;
  company_name: string;
  company_registration_number: string;
  partner_type: FinanceInsurancePartnerType;
  contact_name: string;
  contact_email: string;
  contact_phone: string;
  website: string;
  supported_countries: string[];
  supported_products: string[];
  regulator_license_number: string;
  compliance_documents: Record<string, unknown>[];
  status: "PENDING_REVIEW" | "APPROVED" | "REJECTED";
  reviewed_by_email?: string;
  reviewed_at?: string | null;
  review_notes?: string;
  created_partner_id?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PartnerApplicationCreatePayload {
  company_name: string;
  company_registration_number: string;
  partner_type: FinanceInsurancePartnerType;
  contact_name: string;
  contact_email: string;
  contact_phone?: string;
  website?: string;
  supported_countries?: string[];
  supported_products?: string[];
  regulator_license_number?: string;
  compliance_documents?: Record<string, unknown>[];
}

export interface PartnerInviteRecord {
  id: string;
  partner: string;
  partner_name: string;
  invited_email: string;
  intended_org_role: "OWNER" | "ADMIN" | "MEMBER" | "ANALYST";
  status: "PENDING" | "ACCEPTED" | "EXPIRED" | "REVOKED";
  expires_at: string;
  consumed_at?: string | null;
  revoked_at?: string | null;
  invited_by_email?: string;
  created_at: string;
}

export interface PartnerTeamMember {
  id: string;
  user_id: string;
  email: string;
  full_name: string;
  role: string;
  is_active: boolean;
  joined_at: string;
}

export interface FIAggregateCurrencyBucket {
  currency: string;
  enquiry_count: number;
  indicative_requested_loan_total: string;
}

export interface FIQuoteCurrencyBucket {
  currency: string;
  quote_count: number;
  approved_quote_count: number;
  finance_quote_count?: number;
  insurance_quote_count?: number;
  indicative_offered_loan_total: string;
  indicative_annual_premium_total: string;
}

export interface PartnerPortalDashboard {
  partner_id: string;
  partner_name: string;
  organisation_country?: string | null;
  supported_countries?: string[];
  org_role: string;
  sla_response_hours: number;
  total_assigned_enquiries: number;
  pending_responses: number;
  in_progress_enquiries: number;
  overdue_sla_count: number;
  pending_quote_submissions: number;
  approved_quotes: number;
  rejected_declined_referrals: number;
  indicative_quotes_by_currency?: FIQuoteCurrencyBucket[];
}

export interface PartnerPortalEnquiry {
  id: string;
  enquiry_type: "FINANCE" | "INSURANCE";
  enquiry_number: string;
  status: EnquiryStatus;
  listing: VehicleListingCompact | null;
  currency: string;
  country?: string;
  referred_at?: string | null;
  response_deadline_at?: string | null;
  is_sla_overdue: boolean;
  partner_responded_at?: string | null;
  share_contact_with_partner: boolean;
  buyer_display_name: string;
  buyer_email: string;
  buyer_phone: string;
  latest_quote_status?: PartnerQuoteReviewStatus | null;
  quote_count: number;
  underwriting: Record<string, unknown>;
  activities?: Array<{
    id: string;
    activity_type: string;
    activity_type_display: string;
    from_status: string;
    to_status: string;
    partner_name: string;
    visibility_scope: string;
    notes: string;
    created_at: string;
  }>;
  quotes?: PartnerQuoteSubmission[];
  created_at: string;
  updated_at: string;
}

export interface PartnerQuoteCreatePayload {
  external_reference?: string;
  currency?: string;
  valid_until: string;
  conditions?: string;
  partner_remarks?: string;
  offered_loan_amount?: string | number;
  deposit_required?: string | number;
  interest_rate_percent?: string | number;
  apr_percent?: string | number;
  loan_term_months?: number;
  monthly_instalment?: string | number;
  arrangement_fee?: string | number;
  total_payable?: string | number;
  annual_premium?: string | number;
  monthly_premium?: string | number;
  excess_amount?: string | number;
  policy_term_months?: number;
  insurer_name?: string;
  coverage_summary?: Record<string, unknown>;
}

export interface EnquiryActivityMetadata {
  rejection_reason?: string;
  cancellation_reason?: string;
  partner_quote?: Record<string, unknown>;
  quote_amount?: string | number;
  quote_reference?: string;
  [key: string]: unknown;
}

export interface PartnerQuoteDetails {
  quote_reference?: string;
  quote_amount?: string | number;
  monthly_repayment?: string | number;
  interest_rate_apr?: string | number;
  annual_premium?: string | number;
  excess_amount?: string | number;
  valid_until?: string;
  notes?: string;
  terms_and_conditions?: string;
  [key: string]: unknown;
}

export interface EnquiryReferralActivity {
  id: string;
  activity_type?: string;
  activity_type_display?: string;
  action_type?: string | null;
  actor_email?: string | null;
  actor_name?: string | null;
  actor_role?: string | null;
  from_status?: EnquiryStatus | string | null;
  to_status?: EnquiryStatus | string | null;
  partner_name?: string | null;
  notes?: string | null;
  is_internal?: boolean;
  metadata?: EnquiryActivityMetadata | Record<string, unknown>;
  created_at?: string | null;
}

export interface VehicleFinanceEnquiry {
  id: string;
  enquiry_number: string;
  buyer?: string;
  buyer_id?: string;
  buyer_email?: string;
  buyer_name?: string;
  listing: VehicleListingCompact;
  requested_loan_amount: string;
  loan_tenure_months: number;
  down_payment_amount: string;
  currency: string;
  country?: string;
  employment_status?: EmploymentStatus;
  employment_status_display?: string;
  annual_income_range?: string;
  buyer_notes?: string;
  buyer_phone?: string;
  status: EnquiryStatus;
  status_display?: string;
  partner_name?: string;
  assigned_partner?: FinanceInsurancePartner | null;
  assigned_partner_name?: string;
  assigned_by_email?: string;
  assigned_at?: string | null;
  referred_at?: string | null;
  partner_responded_at?: string | null;
  partner_quote_details?: PartnerQuoteDetails | Record<string, unknown> | null;
  approved_quote?: ApprovedBuyerQuote | null;
  quote_submissions?: PartnerQuoteSubmission[];
  share_contact_with_partner?: boolean;
  buyer_visible_remarks?: string;
  cancellation_reason?: string;
  cancelled_at?: string | null;
  staff_internal_notes?: string;
  activities?: EnquiryReferralActivity[];
  created_at: string;
  updated_at: string;
}

export interface VehicleInsuranceEnquiry {
  id: string;
  enquiry_number: string;
  buyer?: string;
  buyer_id?: string;
  buyer_email?: string;
  buyer_name?: string;
  listing: VehicleListingCompact;
  insurance_type: InsuranceType;
  insurance_type_display?: string;
  vehicle_usage: VehicleUsage;
  vehicle_usage_display?: string;
  estimated_annual_mileage: number;
  coverage_start_date?: string | null;
  driver_license_years: number;
  no_claims_bonus_years: number;
  currency?: string;
  country?: string;
  buyer_notes?: string;
  buyer_phone?: string;
  status: EnquiryStatus;
  status_display?: string;
  partner_name?: string;
  assigned_partner?: FinanceInsurancePartner | null;
  assigned_partner_name?: string;
  assigned_by_email?: string;
  assigned_at?: string | null;
  referred_at?: string | null;
  partner_responded_at?: string | null;
  partner_quote_details?: PartnerQuoteDetails | Record<string, unknown> | null;
  approved_quote?: ApprovedBuyerQuote | null;
  quote_submissions?: PartnerQuoteSubmission[];
  share_contact_with_partner?: boolean;
  buyer_visible_remarks?: string;
  cancellation_reason?: string;
  cancelled_at?: string | null;
  staff_internal_notes?: string;
  activities?: EnquiryReferralActivity[];
  created_at: string;
  updated_at: string;
}

export interface PaginatedFinanceEnquiries {
  count: number;
  next: string | null;
  previous: string | null;
  results: VehicleFinanceEnquiry[];
}

export interface PaginatedInsuranceEnquiries {
  count: number;
  next: string | null;
  previous: string | null;
  results: VehicleInsuranceEnquiry[];
}

export interface PaginatedFIPartners {
  count: number;
  next: string | null;
  previous: string | null;
  results: FinanceInsurancePartner[];
}

export interface CreateFinanceEnquiryPayload {
  listing_id: string;
  requested_loan_amount: string | number;
  loan_tenure_months: number;
  down_payment_amount: string | number;
  currency?: string;
  employment_status?: EmploymentStatus;
  annual_income_range?: string;
  buyer_notes?: string;
  buyer_phone?: string;
  share_contact_with_partner?: boolean;
}

export interface CreateInsuranceEnquiryPayload {
  listing_id: string;
  insurance_type: InsuranceType;
  vehicle_usage: VehicleUsage;
  estimated_annual_mileage?: number;
  coverage_start_date?: string;
  driver_license_years?: number;
  no_claims_bonus_years?: number;
  buyer_notes?: string;
  buyer_phone?: string;
  share_contact_with_partner?: boolean;
}

export interface CreatePartnerPayload {
  name: string;
  partner_type: FinanceInsurancePartnerType;
  contact_name: string;
  contact_email: string;
  contact_phone?: string;
  website?: string;
  supported_countries?: string[];
  supported_products?: string[];
  is_active?: boolean;
  api_endpoint?: string;
  notes?: string;
}

export interface AssignPartnerPayload {
  partner_id: string;
  notes?: string;
}

export interface UpdateEnquiryStatusPayload {
  new_status: EnquiryStatus;
  partner_quote_details?: PartnerQuoteDetails | Record<string, unknown>;
  staff_internal_notes?: string;
  buyer_visible_remarks?: string;
}

export interface FinanceInsuranceMetrics {
  total_finance_enquiries: number;
  total_insurance_enquiries: number;
  active_partners_count?: number;
  total_active_partners?: number;
  pending_partner_applications?: number;
  pending_quote_reviews?: number;
  has_payment_or_commission_workflow?: boolean;
  requested_finance_by_currency?: FIAggregateCurrencyBucket[];
  indicative_quotes_by_currency?: FIQuoteCurrencyBucket[];
  finance_status_counts?: Record<string, number>;
  insurance_status_counts?: Record<string, number>;
  recent_activity_count?: number;
}

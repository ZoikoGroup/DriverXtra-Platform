import {
  getSourceLabelBadgeStyle,
  resolveGlobalSearchMarket,
  shouldFallbackToLegacySearch,
} from "../src/lib/global-search";
import { ApiError } from "../src/lib/api/client";
import fs from "node:fs";
import path from "node:path";

function assert(cond: unknown, msg: string) {
  if (!cond) throw new Error(`Assertion failed: ${msg}`);
}

// 1. Verify DX-SRCH-001 §3.3 user-visible source labels & external handoff flags
const verified = getSourceLabelBadgeStyle("DriverXtra verified seller");
assert(verified.color === "emerald" && !verified.isExternalHandoff, "verified seller badge");

const unverified = getSourceLabelBadgeStyle("Registered seller, not verified");
assert(unverified.color === "amber" && !unverified.isExternalHandoff, "unverified seller badge");

const partner = getSourceLabelBadgeStyle("Authorized partner offer");
assert(partner.color === "blue" && partner.isExternalHandoff, "authorized partner badge");

const extOnly = getSourceLabelBadgeStyle("External source / discovery only");
assert(extOnly.color === "slate" && extOnly.isExternalHandoff, "external discovery badge");

const pending = getSourceLabelBadgeStyle("Sourcing request pending");
assert(pending.color === "amber" && !pending.isExternalHandoff, "sourcing pending badge");

const sponsored = getSourceLabelBadgeStyle("Sponsored");
assert(sponsored.color === "purple" && !sponsored.isExternalHandoff, "sponsored badge");

// 2. Verify resolveGlobalSearchMarket never invents country when user market is unknown
const unknownMkt = resolveGlobalSearchMarket(null);
assert(unknownMkt.country === null && unknownMkt.expectedCurrency === null, "no silent country invention");

// 3. OPS-05 WCAG 2.2 AA accessibility & required DX-SRCH-001 state markers present in GlobalSearch.tsx
const componentPath = path.resolve(__dirname, "../src/components/platform/GlobalSearch.tsx");
const source = fs.readFileSync(componentPath, "utf8");
for (const marker of [
  'role="combobox"',
  'aria-expanded=',
  'aria-activedescendant=',
  'role="listbox"',
  'role="option"',
  'aria-live="polite"',
  "Sponsored Placement",
  "External partner checkout",
  "Fitment UNKNOWN",
  "Sourcing request pending",
  "Internal Search Degraded",
]) {
  assert(source.includes(marker), `GlobalSearch.tsx missing DX-SRCH-001 / WCAG marker: ${marker}`);
}

// 4. Verify GlobalSearch falls back ONLY on 503 SEARCH_V1_DISABLED and never masks 400/429/500/network errors
assert(
  shouldFallbackToLegacySearch(new ApiError("Unified search v1 is currently disabled.", 503, { code: "SEARCH_V1_DISABLED" })) === true,
  "503 SEARCH_V1_DISABLED triggers legacy fallback"
);
assert(
  shouldFallbackToLegacySearch(new ApiError("Rate limit exceeded", 429, { detail: "Too many requests" })) === false,
  "429 must not trigger silent legacy fallback"
);
assert(
  shouldFallbackToLegacySearch(new ApiError("Invalid parameter", 400, { query: ["required"] })) === false,
  "400 must not trigger silent legacy fallback"
);
assert(
  shouldFallbackToLegacySearch(new ApiError("Internal Server Error", 500)) === false,
  "500 must not trigger silent legacy fallback"
);
assert(
  shouldFallbackToLegacySearch(new ApiError("Network down", 0)) === false,
  "network failure (code 0) must not trigger silent legacy fallback"
);
assert(
  shouldFallbackToLegacySearch(new ApiError("Other 503 outage", 503, { code: "GATEWAY_TIMEOUT" })) === false,
  "non-SEARCH_V1_DISABLED 503 must not trigger legacy fallback"
);

console.log("ALL search-v1-integration assertions passed.");

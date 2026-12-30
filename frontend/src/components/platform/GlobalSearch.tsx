"use client";

import React, { useState, useEffect, useRef, useCallback, useMemo } from "react";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import { useMarket } from "@/context/MarketContext";
import {
  api,
  MarketplaceVehicleListing,
  MarketplacePartListing,
  PartPresentmentSummary,
  PartSummary,
  GarageVehicle,
  SearchV1QueryResponse,
  SearchV1SourcingStatus,
  WorkshopProfilePublic,
} from "@/lib/api/client";
import {
  extractGarageVehicleRegionMeta,
  extractPartRegionMeta,
  extractVehicleRegionMeta,
  extractWorkshopRegionMeta,
  formatSearchPrice,
  formatSearchVehicleMileage,
  getSearchTaxLabel,
  getSourceLabelBadgeStyle,
  GlobalSearchMarketScope,
  matchesMarketFilter,
  resolveGlobalSearchMarket,
  resolveSearchRecordRegion,
  SearchRegionSummary,
  shouldFallbackToLegacySearch,
} from "@/lib/global-search";
import {
  Search,
  X,
  Loader2,
  Car,
  Wrench,
  ShieldCheck,
  AlertCircle,
  HelpCircle,
  ChevronRight,
  Info,
  Building2,
  Globe,
} from "lucide-react";

export type SearchRecordType =
  | "catalogue_part"
  | "marketplace_part"
  | "seller_part"
  | "admin_part"
  | "garage_vehicle"
  | "marketplace_vehicle"
  | "seller_vehicle"
  | "admin_vehicle"
  | "workshop";

export interface SearchResultItem {
  id: string;
  type: SearchRecordType;
  title: string;
  subtitle: string;
  sourceBadge: string;
  sourceBadgeColor: "amber" | "emerald" | "blue" | "purple" | "slate";
  identifierType: "MPN" | "VIN" | "PLATE" | "WORKSHOP";
  identifierValue: string;
  status?: string;
  transactionMode?: "T1" | "T2" | "T3" | "T4" | "T5";
  externalCheckoutUrl?: string;
  fitmentWarning?: string | null;
  isSponsored?: boolean;
  price?: string | number;
  currency?: string | null;
  presentment?: PartPresentmentSummary | null;
  country?: string | null;
  odometerUnit?: string | null;
  mileageDisplay?: string | null;
  taxLabel?: string | null;
  region?: SearchRegionSummary;
  subtab?: string;
  targetTab: string;
  rawItem: unknown;
}

interface GlobalSearchProps {
  onNavigate?: (tab: string, itemData?: { type: string; id: string; raw?: unknown; subtab?: string }) => void;
  className?: string;
  autoFocus?: boolean;
  onClose?: () => void;
}

export default function GlobalSearch({
  onNavigate,
  className = "",
  autoFocus = false,
  onClose,
}: GlobalSearchProps) {
  const { user } = useAuth();
  const { preferredCountry } = useMarket();
  const [query, setQuery] = useState("");
  const [isOpen, setIsOpen] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [results, setResults] = useState<SearchResultItem[]>([]);
  const [sponsoredItems, setSponsoredItems] = useState<SearchResultItem[]>([]);
  const [searchV1Meta, setSearchV1Meta] = useState<SearchV1QueryResponse | null>(null);
  const [sourcingStatus, setSourcingStatus] = useState<SearchV1SourcingStatus | null>(null);
  const [activeCategory, setActiveCategory] = useState<"all" | "parts" | "vehicles" | "workshops" | "orders">("all");
  const [marketScope, setMarketScope] = useState<GlobalSearchMarketScope>("user_market");
  const [selectedIndex, setSelectedIndex] = useState<number>(-1);

  const containerRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const activeRole = user?.activeRole || (user?.rawRoles && user.rawRoles[0]) || "BUYER";
  const isAdmin = activeRole === "ADMIN" || activeRole === "STAFF" || user?.is_superuser || user?.is_staff;
  const isSeller = activeRole === "SELLER" || user?.rawRoles?.includes("SELLER");

  const userMarket = useMemo(
    () => resolveGlobalSearchMarket(user, preferredCountry),
    [user, preferredCountry]
  );
  const effectiveMarketCountry =
    userMarket.country && marketScope === "user_market" ? userMarket.country : null;
  const presentmentCountry = userMarket.country || null;

  // Determine if query looks like an order number lookup
  const looksLikeOrderQuery = useCallback((q: string) => {
    const clean = q.trim().toUpperCase();
    return clean.includes("ORD") || clean.startsWith("DX-") || clean.startsWith("#") || /^ORD-\d+/i.test(clean);
  }, []);

  // Perform search across role-permitted live backend endpoints
  const performSearch = useCallback(
    async (searchTerm: string) => {
      const q = searchTerm.trim().toLowerCase();
      if (!q) {
        setResults([]);
        setIsLoading(false);
        setError(null);
        return;
      }

      setIsLoading(true);
      setError(null);
      setSearchV1Meta(null);
      setSponsoredItems([]);
      setSourcingStatus(null);

      // Try DX-SRCH-001 unified backend first; fall back cleanly when SEARCH_V1_ENABLED=False (HTTP 503)
      try {
        const v1Res = await api.searchV1.query({
          query: q,
          ...(effectiveMarketCountry ? { market_id: effectiveMarketCountry } : {}),
          ...(presentmentCountry ? { presentment_country: presentmentCountry } : {}),
          category: "ALL",
          include_sponsored: true,
        });
        const mapV1Item = (r: SearchV1QueryResponse["results"][number]): SearchResultItem => {
          const badge = getSourceLabelBadgeStyle(r.source_label);
          const region = resolveSearchRecordRegion({
            country: r.country,
            currency: r.currency,
            odometerUnit: r.odometer_unit,
            userCountry: userMarket.country,
          });
          return {
            id: r.id,
            type:
              r.result_type === "WORKSHOP"
                ? "workshop"
                : r.result_type === "VEHICLE" || r.result_type === "FLEET_B2B_VEHICLE"
                ? "marketplace_vehicle"
                : "marketplace_part",
            title: r.title,
            subtitle: r.seller?.display_name || r.city || r.location_city || r.availability_status,
            sourceBadge: badge.badgeText,
            sourceBadgeColor: badge.color,
            identifierType: r.result_type === "WORKSHOP" ? "WORKSHOP" : r.mpn ? "MPN" : "VIN",
            identifierValue: r.mpn || r.masked_vin || r.masked_registration || r.city || "LISTING",
            status: r.availability_status,
            transactionMode: r.transaction_mode,
            externalCheckoutUrl: r.external_checkout_url,
            fitmentWarning: r.fitment?.status === "UNKNOWN" ? (r.fitment.warning || "Fitment unverified (UNKNOWN)") : null,
            isSponsored: r.is_sponsored,
            price: r.price ?? undefined,
            currency: r.currency ?? null,
            presentment: r.presentment ?? null,
            country: region.country,
            odometerUnit: region.odometerUnit,
            region,
            targetTab: r.result_type === "WORKSHOP" ? "workshops_browse" : "marketplace_browse",
            rawItem: r,
          };
        };
        setSearchV1Meta(v1Res);
        setResults((v1Res.results || []).map(mapV1Item));
        setSponsoredItems((v1Res.sponsored || []).map(mapV1Item));
        setIsLoading(false);
        return;
      } catch (err: unknown) {
        if (!shouldFallbackToLegacySearch(err)) {
          setError(err instanceof Error ? err.message : "Search request failed.");
          setIsLoading(false);
          return;
        }
        // Fallback seamlessly to existing multi-endpoint search ONLY when SEARCH_V1_ENABLED=False (HTTP 503)
      }

      const items: SearchResultItem[] = [];

      try {
        const promises: Promise<void>[] = [];

        // 1. Catalogue Parts by MPN / Name / Brand
        promises.push(
          api.catalogue
            .getParts({ search: q })
            .then((catalogueParts: PartSummary[]) => {
              catalogueParts.slice(0, 8).forEach((p) => {
                items.push({
                  id: p.id,
                  type: "catalogue_part",
                  title: `${p.brand ? `${p.brand} ` : ""}${p.name}`,
                  subtitle: p.category_name ? `Category: ${p.category_name}` : "OEM Reference Part",
                  sourceBadge: "Catalogue OEM",
                  sourceBadgeColor: "blue",
                  identifierType: "MPN",
                  identifierValue: p.mpn || "N/A",
                  targetTab: "catalogue",
                  rawItem: p,
                });
              });
            })
            .catch(() => {
              // Ignore partial failure to preserve other results
            })
        );

        // 2. Marketplace Live Approved Spare Parts by MPN / Name
        const partParams: { search: string; country?: string; presentment_country?: string } = { search: q };
        if (effectiveMarketCountry) {
          partParams.country = effectiveMarketCountry;
        }
        if (presentmentCountry) {
          partParams.presentment_country = presentmentCountry;
        }
        promises.push(
          api.marketplace
            .browseParts(partParams)
            .then((marketParts: MarketplacePartListing[]) => {
              marketParts.slice(0, 8).forEach((p) => {
                const meta = extractPartRegionMeta(p);
                const region = resolveSearchRecordRegion({
                  country: meta.country,
                  currency: meta.currency,
                  userCountry: userMarket.country,
                });
                const taxLabel = getSearchTaxLabel({
                  taxBreakdown: meta.taxBreakdown,
                  currency: meta.currency,
                  country: meta.country,
                  hsnCode: meta.hsnCode,
                  rate: meta.rate,
                });
                items.push({
                  id: p.id,
                  type: "marketplace_part",
                  title: p.name,
                  subtitle: p.brand ? `Brand: ${p.brand} • ${p.condition}` : p.condition,
                  sourceBadge: "Marketplace Stock",
                  sourceBadgeColor: "emerald",
                  identifierType: "MPN",
                  identifierValue: p.mpn || "N/A",
                  price: p.price,
                  currency: meta.currency,
                  presentment: meta.presentment,
                  country: region.country,
                  taxLabel,
                  region,
                  status: p.status,
                  targetTab: "marketplace_browse",
                  rawItem: p,
                });
              });
            })
            .catch(() => {})
        );

        // 3. Garage Vehicles by VIN, Plate, Make/Model
        promises.push(
          api.garage
            .listVehicles()
            .then((garageVehicles: GarageVehicle[]) => {
              const matched = garageVehicles.filter((v) => {
                const vinMatch = v.vin && v.vin.toLowerCase().includes(q);
                const plateMatch = v.registration_plate && v.registration_plate.toLowerCase().includes(q);
                const makeMatch = v.make && v.make.toLowerCase().includes(q);
                const modelMatch = v.model && v.model.toLowerCase().includes(q);
                const nickMatch = v.nickname && v.nickname.toLowerCase().includes(q);
                return vinMatch || plateMatch || makeMatch || modelMatch || nickMatch;
              });

              matched.slice(0, 6).forEach((v) => {
                const meta = extractGarageVehicleRegionMeta(v);
                const region = resolveSearchRecordRegion({
                  country: meta.country,
                  odometerUnit: meta.odometerUnit,
                  userCountry: userMarket.country,
                });
                items.push({
                  id: v.id,
                  type: "garage_vehicle",
                  title: `${v.year} ${v.make} ${v.model}`,
                  subtitle: v.nickname ? `"${v.nickname}" • ${v.trim || "Standard"}` : v.trim || "Personal Garage",
                  sourceBadge: "My Garage",
                  sourceBadgeColor: "amber",
                  identifierType: v.vin ? "VIN" : "PLATE",
                  identifierValue: v.vin || v.registration_plate || "UNSET",
                  country: region.country,
                  odometerUnit: region.odometerUnit,
                  mileageDisplay: formatSearchVehicleMileage(v.current_odometer, {
                    odometerUnit: meta.odometerUnit,
                    country: meta.country,
                    currency: v.currency ?? null,
                  }),
                  region,
                  status: v.is_primary ? "PRIMARY" : undefined,
                  targetTab: "garage",
                  rawItem: v,
                });
              });
            })
            .catch(() => {})
        );

        // 4. Marketplace Browse Vehicles (Public / Buyer)
        const vehicleParams: Record<string, string> = { search: q };
        if (effectiveMarketCountry) {
          vehicleParams.country = effectiveMarketCountry;
        }
        if (presentmentCountry) {
          vehicleParams.presentment_country = presentmentCountry;
        }
        promises.push(
          api.marketplace
            .browseVehicles(vehicleParams)
            .then((browseVehicles: MarketplaceVehicleListing[]) => {
              browseVehicles.slice(0, 6).forEach((v) => {
                const meta = extractVehicleRegionMeta(v);
                const region = resolveSearchRecordRegion({
                  country: meta.country,
                  currency: meta.currency,
                  odometerUnit: meta.odometerUnit,
                  userCountry: userMarket.country,
                });
                items.push({
                  id: v.id,
                  type: "marketplace_vehicle",
                  title: v.title || `${v.year} ${v.make_name || ""} ${v.model_name || ""}`,
                  subtitle: `${v.year} • ${v.fuel_type || "Petrol"} • ${v.transmission || "Manual"}`,
                  sourceBadge: "Marketplace Vehicle",
                  sourceBadgeColor: "emerald",
                  identifierType: "VIN",
                  identifierValue: v.masked_vin || (v as unknown as { vin?: string }).vin || "VERIFIED",
                  price: v.price,
                  currency: meta.currency,
                  presentment: v.presentment ?? null,
                  country: region.country,
                  odometerUnit: region.odometerUnit,
                  mileageDisplay: formatSearchVehicleMileage(v.mileage, {
                    odometerUnit: meta.odometerUnit,
                    country: meta.country,
                    currency: meta.currency,
                  }),
                  region,
                  status: v.status,
                  targetTab: "marketplace_browse",
                  rawItem: v,
                });
              });
            })
            .catch(() => {})
        );

        // 4b. Approved Public Workshops
        promises.push(
          api.workshops
            .list({
              q,
              ...(effectiveMarketCountry ? { country: effectiveMarketCountry } : {}),
              ...(presentmentCountry ? { presentment_country: presentmentCountry } : {}),
            })
            .then((res) => {
              (res.results || []).slice(0, 5).forEach((w: WorkshopProfilePublic) => {
                const meta = extractWorkshopRegionMeta(w);
                const region = resolveSearchRecordRegion({
                  country: meta.country,
                  currency: meta.currency,
                  odometerUnit: meta.odometerUnit,
                  userCountry: userMarket.country,
                });
                const taxLabel =
                  w.can_collect_tax || w.is_tax_registered
                    ? getSearchTaxLabel({
                        currency: meta.currency,
                        country: meta.country,
                        rate: w.default_tax_rate_percent,
                      })
                    : null;
                const startingPrice = w.presentment?.presentment_source_price ?? undefined;
                items.push({
                  id: w.id,
                  type: "workshop",
                  title: w.display_name || w.business_name,
                  subtitle: [w.city, region.countryLabel].filter(Boolean).join(" • ") || "Verified Workshop",
                  sourceBadge: "Workshop",
                  sourceBadgeColor: "slate",
                  identifierType: "WORKSHOP",
                  identifierValue: w.city || w.organisation_name || "VERIFIED",
                  price: startingPrice,
                  currency: meta.currency,
                  presentment: w.presentment ?? null,
                  country: region.country,
                  taxLabel,
                  region,
                  status: w.is_accepting_bookings ? "OPEN" : "PAUSED",
                  subtab: "browse",
                  targetTab: "workshops_browse",
                  rawItem: w,
                });
              });
            })
            .catch(() => {})
        );

        // 5. Role-Specific Queues: Admin Moderation (Admin/Staff only)
        if (isAdmin) {
          promises.push(
            api.marketplace
              .listAdminVehicles()
              .then((adminVehicles: MarketplaceVehicleListing[]) => {
                const matched = adminVehicles.filter((v) => {
                  const vinMatch = (v as unknown as { vin?: string }).vin?.toLowerCase().includes(q);
                  const titleMatch = v.title?.toLowerCase().includes(q);
                  const makeMatch = v.make_name?.toLowerCase().includes(q);
                  const modelMatch = v.model_name?.toLowerCase().includes(q);
                  return vinMatch || titleMatch || makeMatch || modelMatch;
                });
                matched.slice(0, 4).forEach((v) => {
                  const meta = extractVehicleRegionMeta(v);
                  const region = resolveSearchRecordRegion({
                    country: meta.country,
                    currency: meta.currency,
                    odometerUnit: meta.odometerUnit,
                    userCountry: userMarket.country,
                  });
                  items.push({
                    id: v.id,
                    type: "admin_vehicle",
                    title: v.title || `${v.year} ${v.make_name || ""} ${v.model_name || ""}`,
                    subtitle: `Seller: ${v.seller_name || v.seller || "Verified Seller"} • Status: ${v.status}`,
                    sourceBadge: "Admin Review Queue",
                    sourceBadgeColor: "purple",
                    identifierType: "VIN",
                    identifierValue: (v as unknown as { vin?: string }).vin || "N/A",
                    price: v.price,
                    currency: meta.currency,
                    country: region.country,
                    odometerUnit: region.odometerUnit,
                    mileageDisplay: formatSearchVehicleMileage(v.mileage, {
                      odometerUnit: meta.odometerUnit,
                      country: meta.country,
                      currency: meta.currency,
                    }),
                    region,
                    status: v.status,
                    targetTab: "admin_marketplace_review",
                    rawItem: v,
                  });
                });
              })
              .catch(() => {})
          );

          promises.push(
            api.marketplace
              .listAdminParts()
              .then((adminParts: MarketplacePartListing[]) => {
                const matched = adminParts.filter((p) => {
                  const mpnMatch = p.mpn?.toLowerCase().includes(q);
                  const nameMatch = p.name?.toLowerCase().includes(q);
                  const brandMatch = p.brand?.toLowerCase().includes(q);
                  return mpnMatch || nameMatch || brandMatch;
                });
                matched.slice(0, 4).forEach((p) => {
                  const meta = extractPartRegionMeta(p);
                  const region = resolveSearchRecordRegion({
                    country: meta.country,
                    currency: meta.currency,
                    userCountry: userMarket.country,
                  });
                  const taxLabel = getSearchTaxLabel({
                    taxBreakdown: meta.taxBreakdown,
                    currency: meta.currency,
                    country: meta.country,
                    hsnCode: meta.hsnCode,
                    rate: meta.rate,
                  });
                  items.push({
                    id: p.id,
                    type: "admin_part",
                    title: p.name,
                    subtitle: `Seller: ${p.seller_name || p.seller || "Verified Seller"} • ${p.brand || ""}`,
                    sourceBadge: "Admin Review Queue",
                    sourceBadgeColor: "purple",
                    identifierType: "MPN",
                    identifierValue: p.mpn || "N/A",
                    price: p.price,
                    currency: meta.currency,
                    country: region.country,
                    taxLabel,
                    region,
                    status: p.status,
                    targetTab: "admin_marketplace_review",
                    rawItem: p,
                  });
                });
              })
              .catch(() => {})
          );
        }

        // 6. Role-Specific Queues: Seller Inventory (Seller only)
        if (isSeller && !isAdmin) {
          promises.push(
            api.marketplace
              .listMyVehicles()
              .then((myVehicles: MarketplaceVehicleListing[]) => {
                const matched = myVehicles.filter((v) => {
                  const vinMatch = (v as unknown as { vin?: string }).vin?.toLowerCase().includes(q);
                  const titleMatch = v.title?.toLowerCase().includes(q);
                  return vinMatch || titleMatch;
                });
                matched.slice(0, 4).forEach((v) => {
                  const meta = extractVehicleRegionMeta(v);
                  const region = resolveSearchRecordRegion({
                    country: meta.country,
                    currency: meta.currency,
                    odometerUnit: meta.odometerUnit,
                    userCountry: userMarket.country,
                  });
                  items.push({
                    id: v.id,
                    type: "seller_vehicle",
                    title: v.title,
                    subtitle: `My Inventory Vehicle • Status: ${v.status}`,
                    sourceBadge: "My Inventory",
                    sourceBadgeColor: "amber",
                    identifierType: "VIN",
                    identifierValue: (v as unknown as { vin?: string }).vin || "N/A",
                    price: v.price,
                    currency: meta.currency,
                    country: region.country,
                    odometerUnit: region.odometerUnit,
                    mileageDisplay: formatSearchVehicleMileage(v.mileage, {
                      odometerUnit: meta.odometerUnit,
                      country: meta.country,
                      currency: meta.currency,
                    }),
                    region,
                    status: v.status,
                    subtab: "vehicles",
                    targetTab: "seller_inventory",
                    rawItem: v,
                  });
                });
              })
              .catch(() => {})
          );

          promises.push(
            api.marketplace
              .listMyParts()
              .then((myParts: MarketplacePartListing[]) => {
                const matched = myParts.filter((p) => {
                  const mpnMatch = p.mpn?.toLowerCase().includes(q);
                  const nameMatch = p.name?.toLowerCase().includes(q);
                  return mpnMatch || nameMatch;
                });
                matched.slice(0, 4).forEach((p) => {
                  const meta = extractPartRegionMeta(p);
                  const region = resolveSearchRecordRegion({
                    country: meta.country,
                    currency: meta.currency,
                    userCountry: userMarket.country,
                  });
                  const taxLabel = getSearchTaxLabel({
                    taxBreakdown: meta.taxBreakdown,
                    currency: meta.currency,
                    country: meta.country,
                    hsnCode: meta.hsnCode,
                    rate: meta.rate,
                  });
                  items.push({
                    id: p.id,
                    type: "seller_part",
                    title: p.name,
                    subtitle: `My Spare Part • Status: ${p.status}`,
                    sourceBadge: "My Inventory",
                    sourceBadgeColor: "amber",
                    identifierType: "MPN",
                    identifierValue: p.mpn || "N/A",
                    price: p.price,
                    currency: meta.currency,
                    country: region.country,
                    taxLabel,
                    region,
                    status: p.status,
                    subtab: "parts",
                    targetTab: "seller_inventory",
                    rawItem: p,
                  });
                });
              })
              .catch(() => {})
          );
        }

        await Promise.all(promises);

        // Sort results: prioritize exact identifier matches
        items.sort((a, b) => {
          const aExact = a.identifierValue.toLowerCase() === q;
          const bExact = b.identifierValue.toLowerCase() === q;
          if (aExact && !bExact) return -1;
          if (!aExact && bExact) return 1;
          return 0;
        });

        setResults(items);
      } catch (err: unknown) {
        setError(err instanceof Error ? err.message : "Search query failed.");
      } finally {
        setIsLoading(false);
      }
    },
    [effectiveMarketCountry, presentmentCountry, isAdmin, isSeller, userMarket.country]
  );

  // Debounced search trigger (250ms)
  useEffect(() => {
    if (!query.trim()) return;

    const timer = setTimeout(() => {
      performSearch(query);
    }, 250);

    return () => clearTimeout(timer);
  }, [query, performSearch]);

  // Click outside to close dropdown
  useEffect(() => {
    function handleClickOutside(event: MouseEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, []);

  // Keyboard shortcut listener (/ or Ctrl+K to focus search)
  useEffect(() => {
    function handleKeyDown(e: KeyboardEvent) {
      if ((e.key === "/" || (e.ctrlKey && e.key.toLowerCase() === "k")) && document.activeElement !== inputRef.current) {
        if (!["INPUT", "TEXTAREA", "SELECT"].includes((document.activeElement?.tagName || "").toUpperCase())) {
          e.preventDefault();
          inputRef.current?.focus();
          setIsOpen(true);
        }
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  const marketScopedResults = results.filter((item) => {
    if (!effectiveMarketCountry) return true;
    const region =
      item.region ||
      resolveSearchRecordRegion({
        country: item.country,
        currency: item.currency,
        odometerUnit: item.odometerUnit,
        userCountry: userMarket.country,
      });
    if (
      item.type === "marketplace_part" &&
      item.presentment?.cross_border_purchasable &&
      item.presentment.presentment_price
    ) {
      return true;
    }
    return matchesMarketFilter({ type: item.type, region }, effectiveMarketCountry);
  });

  // Filter items by category tab
  const filteredResults = marketScopedResults.filter((item) => {
    if (activeCategory === "parts") {
      return item.identifierType === "MPN" || item.type.includes("part");
    }
    if (activeCategory === "vehicles") {
      return item.identifierType === "VIN" || item.identifierType === "PLATE" || item.type.includes("vehicle");
    }
    if (activeCategory === "workshops") {
      return item.type === "workshop";
    }
    if (activeCategory === "orders") {
      return false; // Order listings not supported by backend
    }
    return true;
  });

  const partsCount = marketScopedResults.filter((r) => r.identifierType === "MPN" || r.type.includes("part")).length;
  const vehiclesCount = marketScopedResults.filter(
    (r) => r.identifierType === "VIN" || r.identifierType === "PLATE" || r.type.includes("vehicle")
  ).length;
  const workshopsCount = marketScopedResults.filter((r) => r.type === "workshop").length;

  const handleSelectItem = (item: SearchResultItem) => {
    setIsOpen(false);
    if (onClose) onClose();
    if (onNavigate) {
      onNavigate(item.targetTab, {
        type: item.type,
        id: item.id,
        raw: item.rawItem,
        ...(item.subtab ? { subtab: item.subtab } : {}),
      });
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Escape") {
      setIsOpen(false);
      inputRef.current?.blur();
      if (onClose) onClose();
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      setSelectedIndex((prev) => (prev < filteredResults.length - 1 ? prev + 1 : prev));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setSelectedIndex((prev) => (prev > 0 ? prev - 1 : -1));
    } else if (e.key === "Enter") {
      if (selectedIndex >= 0 && selectedIndex < filteredResults.length) {
        e.preventDefault();
        handleSelectItem(filteredResults[selectedIndex]);
      }
    }
  };

  const getBadgeStyle = (color: SearchResultItem["sourceBadgeColor"]) => {
    switch (color) {
      case "amber":
        return "bg-amber-50 text-amber-800 border-amber-200";
      case "emerald":
        return "bg-emerald-50 text-emerald-800 border-emerald-200";
      case "purple":
        return "bg-purple-50 text-purple-800 border-purple-200";
      case "blue":
      default:
        return "bg-blue-50 text-blue-800 border-blue-200";
    }
  };

  const showOrderNotice = activeCategory === "orders" || looksLikeOrderQuery(query);

  return (
    <div ref={containerRef} className={`relative ${className}`}>
      {/* Search Input Bar */}
      <div className="flex items-center w-full h-9 rounded-lg border border-slate-200 bg-slate-50 px-3 text-xs text-slate-900 focus-within:border-amber-500 focus-within:bg-white focus-within:ring-2 focus-within:ring-amber-400/20 transition-all shadow-sm">
        <Search className="w-3.5 h-3.5 text-slate-400 mr-2 shrink-0" />
        <input
          ref={inputRef}
          type="text"
          role="combobox"
          aria-expanded={isOpen && query.trim().length > 0}
          aria-controls="dx-global-search-listbox"
          aria-activedescendant={selectedIndex >= 0 ? `dx-search-opt-${selectedIndex}` : undefined}
          aria-label="Global automotive search"
          value={query}
          autoFocus={autoFocus}
          onChange={(e) => {
            const val = e.target.value;
            setQuery(val);
            setIsOpen(true);
            setSelectedIndex(-1);
            if (!val.trim()) {
              setResults([]);
              setIsLoading(false);
              setError(null);
            }
          }}
          onFocus={() => setIsOpen(true)}
          onKeyDown={handleKeyDown}
          placeholder="Search records by VIN, Order #, or Part MPN…"
          className="w-full bg-transparent focus:outline-none placeholder:text-slate-400 font-medium text-xs"
        />

        {isLoading ? (
          <Loader2 className="w-3.5 h-3.5 text-amber-500 animate-spin shrink-0 ml-2" />
        ) : query ? (
          <button
            onClick={() => {
              setQuery("");
              setResults([]);
              setIsOpen(false);
              inputRef.current?.focus();
            }}
            className="p-0.5 rounded hover:bg-slate-200 text-slate-400 hover:text-slate-700 ml-1.5 transition-colors"
            title="Clear search"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        ) : (
          <span className="hidden xl:inline-block text-[10px] font-mono text-slate-400 bg-slate-200/60 px-1.5 py-0.5 rounded ml-2 select-none">
            /
          </span>
        )}
      </div>

      {/* Search Results Dropdown Popover */}
      {isOpen && query.trim().length > 0 && (
        <div className="absolute left-0 mt-2 w-[calc(100vw-2rem)] sm:w-[500px] md:w-[560px] lg:w-[620px] max-w-[92vw] bg-white rounded-2xl shadow-2xl border border-slate-200 z-50 overflow-hidden animate-in fade-in slide-in-from-top-2 duration-150">
          {/* Category Tabs Header */}
          <div className="p-2.5 bg-slate-50 border-b border-slate-200 flex items-center justify-between gap-2 overflow-x-auto text-xs">
            <div className="flex items-center gap-1.5 shrink-0">
              <button
                onClick={() => setActiveCategory("all")}
                className={`px-2.5 py-1 rounded-lg font-bold transition-colors shrink-0 ${
                  activeCategory === "all"
                    ? "bg-slate-900 text-white shadow-xs"
                    : "bg-white text-slate-600 hover:bg-slate-200/70 border border-slate-200"
                }`}
              >
                All Records ({marketScopedResults.length})
              </button>
              <button
                onClick={() => setActiveCategory("parts")}
                className={`px-2.5 py-1 rounded-lg font-bold transition-colors flex items-center gap-1 shrink-0 ${
                  activeCategory === "parts"
                    ? "bg-slate-900 text-white shadow-xs"
                    : "bg-white text-slate-600 hover:bg-slate-200/70 border border-slate-200"
                }`}
              >
                <Wrench className="w-3 h-3 text-amber-500" />
                <span>Parts (MPN)</span>
                {partsCount > 0 && (
                  <span className="ml-1 text-[10px] px-1.5 py-0.2 rounded-full bg-slate-200 text-slate-800 font-mono font-bold">
                    {partsCount}
                  </span>
                )}
              </button>
              <button
                onClick={() => setActiveCategory("vehicles")}
                className={`px-2.5 py-1 rounded-lg font-bold transition-colors flex items-center gap-1 shrink-0 ${
                  activeCategory === "vehicles"
                    ? "bg-slate-900 text-white shadow-xs"
                    : "bg-white text-slate-600 hover:bg-slate-200/70 border border-slate-200"
                }`}
              >
                <Car className="w-3 h-3 text-blue-500" />
                <span>Vehicles (VIN)</span>
                {vehiclesCount > 0 && (
                  <span className="ml-1 text-[10px] px-1.5 py-0.2 rounded-full bg-slate-200 text-slate-800 font-mono font-bold">
                    {vehiclesCount}
                  </span>
                )}
              </button>
              <button
                onClick={() => setActiveCategory("workshops")}
                className={`px-2.5 py-1 rounded-lg font-bold transition-colors flex items-center gap-1 shrink-0 ${
                  activeCategory === "workshops"
                    ? "bg-slate-900 text-white shadow-xs"
                    : "bg-white text-slate-600 hover:bg-slate-200/70 border border-slate-200"
                }`}
              >
                <Building2 className="w-3 h-3 text-emerald-600" />
                <span>Workshops</span>
                {workshopsCount > 0 && (
                  <span className="ml-1 text-[10px] px-1.5 py-0.2 rounded-full bg-slate-200 text-slate-800 font-mono font-bold">
                    {workshopsCount}
                  </span>
                )}
              </button>
              <button
                onClick={() => setActiveCategory("orders")}
                className={`px-2.5 py-1 rounded-lg font-bold transition-colors flex items-center gap-1 shrink-0 ${
                  activeCategory === "orders"
                    ? "bg-slate-900 text-white shadow-xs"
                    : "bg-white text-slate-600 hover:bg-slate-200/70 border border-slate-200"
                }`}
              >
                <Info className="w-3 h-3 text-amber-500" />
                <span>Order # Status</span>
              </button>
            </div>

            {userMarket.country && (
              <div className="flex items-center gap-1 shrink-0 pl-2 border-l border-slate-200">
                <Globe className="w-3 h-3 text-slate-400" />
                <button
                  onClick={() => setMarketScope("user_market")}
                  className={`px-2 py-0.5 rounded font-bold text-[10px] transition-colors ${
                    marketScope === "user_market"
                      ? "bg-amber-100 text-amber-900 border border-amber-300"
                      : "bg-white text-slate-600 border border-slate-200 hover:bg-slate-100"
                  }`}
                >
                  {userMarket.country} Only
                </button>
                <button
                  onClick={() => setMarketScope("all")}
                  className={`px-2 py-0.5 rounded font-bold text-[10px] transition-colors ${
                    marketScope === "all"
                      ? "bg-slate-800 text-white border border-slate-800"
                      : "bg-white text-slate-600 border border-slate-200 hover:bg-slate-100"
                  }`}
                >
                  All Markets
                </button>
              </div>
            )}
          </div>

          {/* Body Content */}
          <div
            id="dx-global-search-listbox"
            role="listbox"
            aria-label="Search results"
            aria-live="polite"
            className="max-h-[380px] overflow-y-auto p-2 divide-y divide-slate-100"
          >
            {searchV1Meta?.degraded && (
              <div className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-amber-900 text-xs m-2">
                <div className="font-bold">Internal Search Degraded</div>
                <div className="text-[11px] mt-0.5">{searchV1Meta.customer_message || "Internal search index temporarily unavailable."}</div>
              </div>
            )}
            {searchV1Meta?.coverage?.status === "INSUFFICIENT" && !searchV1Meta.degraded && (
              <div className="p-3 rounded-xl bg-slate-50 border border-slate-200 text-slate-800 text-xs m-2 flex items-center justify-between gap-2">
                <div>
                  <div className="font-bold">
                    {sourcingStatus?.status === "EXTERNAL_PENDING" ? "Sourcing request pending" : "Insufficient verified coverage"}
                  </div>
                  <div className="text-[11px] text-slate-600 mt-0.5">
                    {sourcingStatus?.customer_message || searchV1Meta.coverage.customer_message}
                  </div>
                </div>
                {searchV1Meta.external_discovery?.permitted && !sourcingStatus && (
                  <button
                    type="button"
                    onClick={() => {
                      api.searchV1
                        .createSourcingRequest({
                          query: query.trim(),
                          market_id: effectiveMarketCountry || undefined,
                          search_id: searchV1Meta.search_id,
                          customer_consent_external_sourcing: true,
                        })
                        .then((st) => setSourcingStatus(st))
                        .catch((err: unknown) => {
                          setError(err instanceof Error ? err.message : "Failed to queue sourcing request.");
                        });
                    }}
                    className="px-2.5 py-1 rounded bg-slate-900 text-white text-[10px] font-bold shrink-0 hover:bg-slate-800"
                  >
                    Request Sourcing
                  </button>
                )}
              </div>
            )}
            {sponsoredItems.length > 0 && (
              <div className="px-2.5 py-1.5 bg-purple-50/40 border border-purple-100 rounded-xl m-1">
                <div className="text-[10px] font-bold uppercase tracking-wider text-purple-700 mb-1">Sponsored Placement</div>
                {sponsoredItems.map((sp) => (
                  <div
                    key={`sp-${sp.id}`}
                    onClick={() => handleSelectItem(sp)}
                    className="py-1 cursor-pointer hover:underline flex items-center justify-between text-xs"
                  >
                    <span className="font-semibold text-slate-900 truncate">{sp.title}</span>
                    <span className="text-[10px] font-bold text-purple-800 ml-2 shrink-0">Sponsored</span>
                  </div>
                ))}
              </div>
            )}
            {/* Loading Indicator */}
            {isLoading && results.length === 0 && (
              <div className="p-8 text-center text-slate-500">
                <Loader2 className="w-6 h-6 animate-spin mx-auto text-amber-500 mb-2" />
                <p className="text-xs font-semibold">Searching live records across DriverXtra database...</p>
                <p className="text-[11px] text-slate-400 mt-1">Checking Garage VINs, Marketplace stock, and OEM Part MPNs.</p>
              </div>
            )}

            {/* Error Message */}
            {error && (
              <div className="p-4 rounded-xl bg-rose-50 border border-rose-200 text-rose-800 text-xs flex items-start gap-2.5 m-2">
                <AlertCircle className="w-4 h-4 text-rose-600 shrink-0 mt-0.5" />
                <div className="flex-1">
                  <div className="font-bold">Search request failed</div>
                  <div className="text-[11px] text-rose-700 mt-0.5">{error}</div>
                  <button
                    onClick={() => performSearch(query)}
                    className="mt-2 px-2.5 py-1 bg-white border border-rose-300 rounded font-bold text-[11px] text-rose-900 hover:bg-rose-100"
                  >
                    Retry Query
                  </button>
                </div>
              </div>
            )}

            {/* Order Search Notice */}
            {showOrderNotice && (
              <div className="p-3.5 rounded-xl bg-amber-50/80 border border-amber-200 text-amber-950 text-xs m-2">
                <div className="flex items-center gap-2 font-bold text-amber-900 mb-1">
                  <AlertCircle className="w-4 h-4 text-amber-600 shrink-0" />
                  <span>Order Search</span>
                </div>
                <p className="text-[11px] text-amber-800 leading-relaxed">
                  To view and manage your orders, navigate directly to <span className="font-semibold text-slate-800">My Orders</span> (for buyers) or <span className="font-semibold text-slate-800">Customer Orders</span> (for sellers).
                </p>
                <p className="text-[11px] text-slate-600 mt-1.5">
                  <span className="font-semibold text-slate-800">Quick search is available for:</span> Vehicle VIN and registration plate lookups across your garage and inventory, plus instant Part MPN searches across the catalogue and marketplace.
                </p>
              </div>
            )}

            {/* Empty State */}
            {!isLoading && !error && filteredResults.length === 0 && activeCategory !== "orders" && (
              <div className="p-8 text-center text-slate-500">
                <HelpCircle className="w-8 h-8 text-slate-300 mx-auto mb-2" />
                <p className="text-xs font-bold text-slate-800">No matching records found for &ldquo;{query}&rdquo;</p>
                <p className="text-[11px] text-slate-500 mt-1 max-w-sm mx-auto">
                  Try searching by a vehicle VIN (e.g. 17-character VIN or registration plate), or part MPN (e.g.{" "}
                  <span className="font-mono text-slate-700 bg-slate-100 px-1 py-0.5 rounded">BOSCH-0280140516</span> or{" "}
                  <span className="font-mono text-slate-700 bg-slate-100 px-1 py-0.5 rounded">BRK-4521</span>).
                </p>
              </div>
            )}

            {/* Matching Results List */}
            {filteredResults.map((item, idx) => {
              const isSelected = selectedIndex === idx;
              const pres = item.presentment;
              const presVal = pres?.presentment_total_price || pres?.presentment_price;
              const hasConvertedPresentment = Boolean(
                pres &&
                  presVal &&
                  pres.presentment_currency &&
                  pres.presentment_currency !== item.currency
              );
              const priceDisplay =
                hasConvertedPresentment && pres
                  ? formatSearchPrice(
                      presVal,
                      pres.presentment_currency
                    )
                  : item.price !== undefined
                  ? formatSearchPrice(item.price, item.currency)
                  : null;
              const nativePriceDisplay =
                hasConvertedPresentment && item.price !== undefined
                  ? formatSearchPrice(item.price, item.currency)
                  : null;
              return (
                <div
                  id={`dx-search-opt-${idx}`}
                  role="option"
                  aria-selected={isSelected}
                  key={`${item.type}-${item.id}`}
                  onClick={() => handleSelectItem(item)}
                  className={`p-2.5 rounded-xl cursor-pointer transition-all flex items-center justify-between gap-3 ${
                    isSelected ? "bg-amber-50/80 border border-amber-200" : "hover:bg-slate-50"
                  }`}
                >
                  <div className="flex items-start gap-2.5 min-w-0">
                    <div className="w-8 h-8 rounded-lg bg-slate-100 border border-slate-200 flex items-center justify-center shrink-0 mt-0.5">
                      {item.identifierType === "MPN" ? (
                        <Wrench className="w-4 h-4 text-amber-600" />
                      ) : item.identifierType === "WORKSHOP" ? (
                        <Building2 className="w-4 h-4 text-emerald-600" />
                      ) : item.type.includes("admin") ? (
                        <ShieldCheck className="w-4 h-4 text-purple-600" />
                      ) : (
                        <Car className="w-4 h-4 text-blue-600" />
                      )}
                    </div>

                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className="text-xs font-bold text-slate-900 truncate">{item.title}</span>
                        <span
                          className={`text-[9px] font-bold px-1.5 py-0.2 rounded border ${getBadgeStyle(
                            item.sourceBadgeColor
                          )}`}
                        >
                          {item.sourceBadge}
                        </span>
                        {item.region?.countryLabel && (
                          <span className="text-[9px] font-bold px-1.5 py-0.2 rounded bg-slate-100 text-slate-700 border border-slate-200">
                            {item.region.countryLabel}
                          </span>
                        )}
                        {item.taxLabel && (
                          <span className="text-[9px] font-bold px-1.5 py-0.2 rounded bg-sky-50 text-sky-800 border border-sky-200">
                            {item.taxLabel}
                          </span>
                        )}
                        {item.region?.isCrossMarketForUser && (
                          <span className="text-[9px] font-bold px-1.5 py-0.2 rounded bg-amber-50 text-amber-800 border border-amber-200">
                            Cross-market
                          </span>
                        )}
                        {(item.transactionMode === "T2" || item.transactionMode === "T3") && (
                          <span className="text-[9px] font-bold px-1.5 py-0.2 rounded bg-indigo-50 text-indigo-800 border border-indigo-200">
                            External partner checkout
                          </span>
                        )}
                        {item.fitmentWarning && (
                          <span className="text-[9px] font-bold px-1.5 py-0.2 rounded bg-rose-50 text-rose-800 border border-rose-200">
                            Fitment UNKNOWN
                          </span>
                        )}
                        {item.status && (
                          <span className="text-[9px] font-bold px-1.5 py-0.2 rounded bg-slate-100 text-slate-700 border border-slate-200">
                            {item.status}
                          </span>
                        )}
                      </div>

                      <div className="text-[11px] text-slate-500 truncate mt-0.5">
                        {item.subtitle}
                        {item.mileageDisplay ? ` • ${item.mileageDisplay}` : ""}
                      </div>

                      <div className="flex items-center gap-2 mt-1.5 flex-wrap">
                        <span className="inline-flex items-center gap-1 font-mono text-[10px] font-bold bg-slate-100 text-slate-800 px-1.5 py-0.5 rounded border border-slate-200">
                          <span className="text-slate-400 font-semibold">{item.identifierType}:</span>
                          <span>{item.identifierValue}</span>
                        </span>

                        {priceDisplay && (
                          <span
                            className={`text-[11px] font-black ${
                              priceDisplay.isValid
                                ? "text-slate-900"
                                : "px-1.5 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200 font-bold text-[10px]"
                            }`}
                          >
                            {priceDisplay.formatted}
                            {nativePriceDisplay?.isValid && (
                              <span className="ml-1 text-[10px] font-medium text-slate-500">
                                ({nativePriceDisplay.formatted})
                              </span>
                            )}
                          </span>
                        )}
                      </div>
                    </div>
                  </div>

                  <div className="flex items-center gap-1 text-amber-600 text-[11px] font-bold shrink-0 opacity-80 group-hover:opacity-100">
                    <span className="hidden sm:inline">Open</span>
                    <ChevronRight className="w-4 h-4" />
                  </div>
                </div>
              );
            })}
          </div>

          {/* Footer with Key Shortcuts and Context */}
          <div className="px-3.5 py-2 bg-slate-50 border-t border-slate-200 flex items-center justify-between text-[10px] text-slate-500 font-medium">
            <div className="flex items-center gap-3">
              <span>
                <kbd className="font-mono bg-white border border-slate-200 px-1 rounded">↑</kbd>{" "}
                <kbd className="font-mono bg-white border border-slate-200 px-1 rounded">↓</kbd> to navigate
              </span>
              <span>
                <kbd className="font-mono bg-white border border-slate-200 px-1 rounded">Enter</kbd> to select
              </span>
              <span>
                <kbd className="font-mono bg-white border border-slate-200 px-1 rounded">Esc</kbd> to close
              </span>
            </div>
            <div className="text-slate-400">DriverXtra Live Records</div>
          </div>
        </div>
      )}
    </div>
  );
}

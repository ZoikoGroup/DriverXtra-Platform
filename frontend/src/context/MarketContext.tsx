"use client";

import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api/client";
import {
  CountryCurrencyConfig,
  GLOBAL_COUNTRIES,
  SUPPORTED_COUNTRIES,
  getCountryConfig,
  mergeCountriesFromBackend,
  syncActiveMarketsFromBackend,
} from "@/lib/currencies";
import { useAuth } from "@/lib/prototype-auth/auth-context";

const STORAGE_KEY = "dx_preferred_country";

export type MarketSource = "user" | "organisation" | "ip" | "unset";

export interface MarketContextType {
  allCountries: CountryCurrencyConfig[];
  activeCountries: CountryCurrencyConfig[];
  preferredCountry: string;
  selectedConfig: CountryCurrencyConfig | null;
  ipSuggestedCountry: string | null;
  detectionSource: string | null;
  marketSource: MarketSource;
  exchangeRates: Record<string, Record<string, number>>;
  isLoaded: boolean;
  setPreferredCountry: (country: string) => Promise<void>;
  refreshMarkets: () => Promise<void>;
}

const MarketContext = createContext<MarketContextType | undefined>(undefined);

const NON_BUYER_ORG_TYPES = new Set(["DEALER_GROUP", "WORKSHOP"]);

function resolveOrgMarketCountry(
  orgs?: Array<{
    organisation_type?: string | null;
    role?: string | null;
    country?: string | null;
    jurisdiction?: string | null;
  }> | null
): string {
  if (!orgs || orgs.length === 0) return "";
  const resolved = new Set<string>();
  for (const org of orgs) {
    const orgType = (org.organisation_type || "").trim().toUpperCase();
    // Never use Seller / Dealer / Workshop organisation location as default buyer display currency
    if (NON_BUYER_ORG_TYPES.has(orgType)) continue;
    const raw = (org.country || "").trim() || (org.jurisdiction || "").split("-")[0].trim();
    const conf = getCountryConfig(raw);
    if (conf) resolved.add(conf.code);
  }
  return resolved.size === 1 ? Array.from(resolved)[0] : "";
}

function resolveBrowserTimezoneCountryHint(activeCodes: Set<string>): string {
  if (typeof Intl === "undefined" || typeof Intl.DateTimeFormat !== "function") return "";
  try {
    const tz = (Intl.DateTimeFormat().resolvedOptions().timeZone || "").trim();
    let candidate = "";
    if (tz === "Asia/Kolkata" || tz === "Asia/Calcutta") {
      candidate = "IN";
    } else if (tz === "Europe/London" || tz === "Europe/Belfast") {
      candidate = "GB";
    }
    if (candidate && activeCodes.has(candidate) && getCountryConfig(candidate)) {
      return candidate;
    }
  } catch {
    // Ignore Intl errors in restricted environments
  }
  return "";
}

export function MarketProvider({ children }: { children: React.ReactNode }) {
  const { user, isAuthenticated, updateProfile } = useAuth();
  const [allCountries, setAllCountries] = useState<CountryCurrencyConfig[]>(GLOBAL_COUNTRIES);
  const [activeCountryCodes, setActiveCountryCodes] = useState<string[]>(() =>
    SUPPORTED_COUNTRIES.filter((c) => c.checkoutSupported).map((c) => c.code)
  );
  const [manualOverride, setManualOverride] = useState<string>(() => {
    if (typeof window === "undefined") return "";
    const raw = window.localStorage.getItem(STORAGE_KEY) || "";
    return getCountryConfig(raw)?.code || "";
  });
  const [ipSuggestedCountry, setIpSuggestedCountry] = useState<string | null>(null);
  const [detectionSource, setDetectionSource] = useState<string | null>(null);
  const [exchangeRates, setExchangeRates] = useState<Record<string, Record<string, number>>>({});
  const [isLoaded, setIsLoaded] = useState<boolean>(false);

  const refreshMarkets = useCallback(async () => {
    try {
      const cfg = await api.regions.getConfig();
      if (Array.isArray(cfg?.global_countries) && cfg.global_countries.length > 0) {
        setAllCountries(mergeCountriesFromBackend(cfg.global_countries));
      }
      if (Array.isArray(cfg?.supported_countries) && cfg.supported_countries.length > 0) {
        syncActiveMarketsFromBackend(cfg.supported_countries);
        const codes = cfg.supported_countries
          .map((c) => (c.country_code || "").trim().toUpperCase())
          .filter(Boolean);
        if (codes.length > 0) {
          setActiveCountryCodes(codes);
        }
      }
      if (cfg?.exchange_rates && typeof cfg.exchange_rates === "object") {
        const parsed: Record<string, Record<string, number>> = {};
        for (const [src, targets] of Object.entries(cfg.exchange_rates)) {
          if (!targets || typeof targets !== "object") continue;
          const dstMap: Record<string, number> = {};
          for (const [dst, rate] of Object.entries(targets)) {
            const num = Number(rate);
            if (Number.isFinite(num) && num > 0) {
              dstMap[dst.trim().toUpperCase()] = num;
            }
          }
          parsed[src.trim().toUpperCase()] = dstMap;
        }
        setExchangeRates(parsed);
      }
    } catch {
      // Keep baseline active markets (IN, GB) if /regions/ is unreachable
    }
  }, []);

  useEffect(() => {
    let active = true;
    (async () => {
      await refreshMarkets();
      try {
        const detected = await api.regions.detect();
        if (!active) return;
        setDetectionSource(detected?.detection_source || null);
        const detectedCode = detected?.suggested_country || detected?.ip_suggested_country || null;
        if (detectedCode) {
          const conf = getCountryConfig(detectedCode);
          if (conf) {
            setIpSuggestedCountry(conf.code);
          }
        }
      } catch {
        // Non-blocking suggestion only
      } finally {
        if (active) setIsLoaded(true);
      }
    })();
    return () => {
      active = false;
    };
  }, [refreshMarkets, isAuthenticated]);

  const { preferredCountry, marketSource } = (() => {
    const userPrefConf = user?.preferred_country ? getCountryConfig(user.preferred_country) : null;
    if (userPrefConf) {
      return { preferredCountry: userPrefConf.code, marketSource: "user" as MarketSource };
    }
    const effectiveManualOverride =
      typeof window !== "undefined"
        ? getCountryConfig(window.localStorage.getItem(STORAGE_KEY) || "")?.code || ""
        : manualOverride;
    if (effectiveManualOverride) {
      return { preferredCountry: effectiveManualOverride, marketSource: "user" as MarketSource };
    }
    const profileIp = user?.ip_suggested_country
      ? getCountryConfig(user.ip_suggested_country)?.code || null
      : null;
    const suggestion = profileIp || ipSuggestedCountry;
    if (suggestion) {
      return { preferredCountry: suggestion, marketSource: "ip" as MarketSource };
    }
    const orgCountry = resolveOrgMarketCountry(user?.organisations);
    if (orgCountry) {
      return { preferredCountry: orgCountry, marketSource: "organisation" as MarketSource };
    }
    const tzHint = resolveBrowserTimezoneCountryHint(new Set(activeCountryCodes));
    if (tzHint) {
      return { preferredCountry: tzHint, marketSource: "ip" as MarketSource };
    }
    return { preferredCountry: "", marketSource: "unset" as MarketSource };
  })();

  const setPreferredCountry = useCallback(
    async (country: string) => {
      const conf = getCountryConfig(country);
      if (!conf) return;
      setManualOverride(conf.code);
      if (typeof window !== "undefined") {
        window.localStorage.setItem(STORAGE_KEY, conf.code);
      }
      if (isAuthenticated && updateProfile) {
        await updateProfile({
          preferred_country: conf.code,
          preferred_currency: conf.currency,
        });
      }
    },
    [isAuthenticated, updateProfile]
  );

  const activeCountries = useMemo(() => {
    const codeSet = new Set(activeCountryCodes);
    return allCountries.filter((c) => codeSet.has(c.code));
  }, [activeCountryCodes, allCountries]);

  const selectedConfig = useMemo(
    () =>
      preferredCountry
        ? allCountries.find((c) => c.code === preferredCountry.toUpperCase()) ||
          getCountryConfig(preferredCountry)
        : null,
    [preferredCountry, allCountries]
  );

  return (
    <MarketContext.Provider
      value={{
        allCountries,
        activeCountries,
        preferredCountry,
        selectedConfig,
        ipSuggestedCountry,
        detectionSource,
        marketSource,
        exchangeRates,
        isLoaded,
        setPreferredCountry,
        refreshMarkets,
      }}
    >
      {children}
    </MarketContext.Provider>
  );
}

export function useMarket(): MarketContextType {
  const ctx = useContext(MarketContext);
  if (!ctx) {
    throw new Error("useMarket must be used within a MarketProvider");
  }
  return ctx;
}

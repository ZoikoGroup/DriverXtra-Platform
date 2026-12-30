"use client";

import React, { useState, useEffect, useCallback, useRef } from "react";
import Image from "next/image";
import {
  api,
  resolveMediaUrl,
  MarketplaceVehicleListing,
  MarketplacePartListing,
  VehicleMake,
  VehicleModel,
  PartCategory,
  CataloguePartOffer,
  GarageVehicle,
  PartBrowseFacets,
  PlatformProductReview,
  ProductRatingSummary,
  SellerReputationSummary,
  ReviewReportReason,
  SponsoredFeedItem,
  SponsoredItemListing,
} from "@/lib/api/client";
import { useAuth } from "@/lib/prototype-auth/auth-context";
import { useMarket } from "@/context/MarketContext";
import {
  formatBuyerCountryName,
  formatBuyerMonetaryAmount,
  formatBuyerOdometer,
  getCurrencyPrefixSymbol,
  getEffectiveListingPresentmentDisplay,
  getEffectivePartPresentmentDisplay,
  getPartTaxDisplay,
  getRegionalPhonePlaceholder,
  resolveBuyerRegionContext,
} from "@/lib/buyer-currency";
import {
  Search,
  Car,
  Wrench,
  Filter,
  CheckCircle2,
  ShieldCheck,
  Eye,
  X,
  Gauge,
  Fuel,
  MapPin,
  PackageCheck,
  Tag,
  Clock,
  AlertTriangle,
  XCircle,
  Info,
  HelpCircle,
  ChevronLeft,
  ChevronRight,
  SlidersHorizontal,
  RotateCcw,
  Heart,
  ImageIcon,
  Building2,
  MessageSquare,
  Send,
  ShoppingCart,
  Star,
  ThumbsUp,
  Flag,
  Megaphone,
} from "lucide-react";
import { useCart } from "@/context/CartContext";

function getOrCreateSessionId(): string {
  if (typeof window === "undefined") return "server-session";
  let sId = window.sessionStorage.getItem("dx_ad_session_id");
  if (!sId) {
    sId = "sess_" + Math.random().toString(36).substring(2, 15) + Date.now().toString(36);
    window.sessionStorage.setItem("dx_ad_session_id", sId);
  }
  return sId;
}

function SponsoredListingCard({
  item,
  onInspect,
}: {
  item: SponsoredFeedItem;
  onInspect: (listing: SponsoredItemListing) => void;
}) {
  const cardRef = useRef<HTMLDivElement>(null);
  const impressionSent = useRef(false);

  useEffect(() => {
    if (!cardRef.current || impressionSent.current) return;
    const observer = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting && entry.intersectionRatio >= 0.5 && !impressionSent.current) {
            impressionSent.current = true;
            const sessionId = getOrCreateSessionId();
            api.marketplace.trackAdvertisingImpression(item.sponsored_listing_id, sessionId).catch(console.error);
          }
        });
      },
      { threshold: 0.5 }
    );
    observer.observe(cardRef.current);
    return () => observer.disconnect();
  }, [item.sponsored_listing_id]);

  const handleClick = () => {
    const sessionId = getOrCreateSessionId();
    api.marketplace.trackAdvertisingClick(item.sponsored_listing_id, sessionId).catch(console.error);
    onInspect(item.listing);
  };

  const listing = item.listing || {};
  const isVehicle = item.target_type === "VEHICLES";
  const title =
    listing.title ||
    (isVehicle ? `${listing.make || ""} ${listing.model || ""}`.trim() : listing.part?.name) ||
    "Featured Listing";
  const pres = listing.presentment;
  const presVal = pres?.presentment_total_price || pres?.presentment_price;
  const usePresentment = Boolean(
    pres &&
      presVal &&
      pres.presentment_currency &&
      (isVehicle || pres.cross_border_purchasable)
  );
  const price = usePresentment && pres
    ? formatBuyerMonetaryAmount(presVal!, pres.presentment_currency, {
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    })
    : listing.price
      ? formatBuyerMonetaryAmount(listing.price, listing.currency, {
        minimumFractionDigits: 0,
        maximumFractionDigits: 2,
      })
      : "Price On Request";
  const imgUrl = typeof listing.primary_image_url === "string" ? resolveMediaUrl(listing.primary_image_url) : null;

  return (
    <div
      ref={cardRef}
      onClick={handleClick}
      className="group relative bg-slate-900 border-2 border-amber-400/60 rounded-3xl overflow-hidden shadow-lg hover:shadow-amber-400/10 hover:border-amber-400 transition-all cursor-pointer flex flex-col justify-between"
    >
      <div>
        <div className="relative h-44 bg-slate-950 flex items-center justify-center overflow-hidden">
          {imgUrl ? (
            <Image
              src={imgUrl}
              alt={title}
              fill
              sizes="(max-width: 768px) 100vw, 50vw"
              className="object-cover group-hover:scale-105 transition-transform duration-300"
            />
          ) : (
            <div className="flex flex-col items-center justify-center text-slate-600 gap-1">
              {isVehicle ? <Car className="w-10 h-10" /> : <Wrench className="w-10 h-10" />}
              <span className="text-[10px] text-slate-500">Sponsored Dealership Listing</span>
            </div>
          )}

          <div className="absolute top-3 left-3 flex items-center gap-1.5 px-3 py-1 rounded-full bg-amber-400 text-slate-950 text-xs font-black shadow-md">
            <Megaphone className="w-3.5 h-3.5" />
            <span>SPONSORED</span>
          </div>

          <div className="absolute bottom-3 right-3 px-3 py-1 rounded-xl bg-slate-950/90 text-amber-300 font-black text-sm border border-amber-400/30">
            {price}
          </div>
        </div>

        <div className="p-4 space-y-2">
          <div className="flex items-center justify-between text-[11px] text-amber-400/90 font-semibold">
            <span>
              {isVehicle
                ? `${listing.year || 2024} • ${listing.mileage
                  ? formatBuyerOdometer(listing.mileage, listing.odometer_unit, listing.country)
                  : "Low Mileage"
                }`
                : String(listing.part_category || "OEM Part")}
            </span>
            <span className="text-slate-400">
              {String(listing.seller_name || listing.organisation_name || "Verified Dealer")}
            </span>
          </div>
          <h4 className="text-sm font-bold text-white group-hover:text-amber-300 transition-colors line-clamp-1">
            {title}
          </h4>
        </div>
      </div>

      <div className="p-4 pt-0">
        <button
          type="button"
          onClick={(e) => {
            e.stopPropagation();
            handleClick();
          }}
          className="w-full py-2 bg-amber-400 hover:bg-amber-300 text-slate-950 text-xs font-black rounded-xl transition-all flex items-center justify-center gap-1.5 shadow"
        >
          <Eye className="w-3.5 h-3.5" />
          <span>Inspect Sponsored Listing</span>
        </button>
      </div>
    </div>
  );
}

interface MarketplaceBrowseViewProps {
  initialVehicleId?: string;
  initialPartId?: string;
}

export default function MarketplaceBrowseView({
  initialVehicleId,
  initialPartId,
}: MarketplaceBrowseViewProps = {}) {
  const { user } = useAuth();
  const { preferredCountry, selectedConfig } = useMarket();
  const { addItem, getItemQuantity, isItemInCart } = useCart();
  const [cartFeedback, setCartFeedback] = useState<{ id: string; message: string; success: boolean } | null>(null);
  const [activeTab, setActiveTab] = useState<"vehicles" | "parts">("vehicles");
  const [marketScope, setMarketScope] = useState<"all" | "local">("all");

  // Garage Vehicles State (Phase 3 Part C)
  const [garageVehicles, setGarageVehicles] = useState<GarageVehicle[]>([]);
  const [selectedVehicleId, setSelectedVehicleId] = useState<string>("");

  // Vehicles state
  const [vehicles, setVehicles] = useState<MarketplaceVehicleListing[]>([]);
  const [vehiclesLoading, setVehiclesLoading] = useState(false);

  // Sponsored listings state (Phase 7.2)
  const [sponsoredItems, setSponsoredItems] = useState<SponsoredFeedItem[]>([]);

  useEffect(() => {
    let ignore = false;
    async function loadSponsoredFeed() {
      try {
        const type = activeTab === "vehicles" ? "VEHICLES" : "SPARE_PARTS";
        const buyerRegion = resolveBuyerRegionContext(user);
        let regionCountry = preferredCountry || buyerRegion.countryCode;
        if (!regionCountry && !buyerRegion.isAmbiguous && user) {
          try {
            const addresses = await api.users.addresses.list();
            const preferred =
              addresses?.find((a) => a.is_default && a.country) ||
              addresses?.find((a) => Boolean(a.country));
            if (preferred?.country) {
              regionCountry = resolveBuyerRegionContext(null, preferred.country).countryCode;
            }
          } catch {
            // Non-blocking fallback when addresses fail to load
          }
        }
        const feed = await api.marketplace.getSponsoredFeed(type, regionCountry, 2);
        if (!ignore) {
          setSponsoredItems(feed || []);
        }
      } catch (err) {
        console.error("Failed to load sponsored feed", err);
      }
    }
    loadSponsoredFeed();
    return () => {
      ignore = true;
    };
  }, [activeTab, user, preferredCountry]);
  const [vehicleSearch, setVehicleSearch] = useState("");
  const [selectedMake, setSelectedMake] = useState("");
  const [selectedModel, setSelectedModel] = useState("");
  const [fuelType, setFuelType] = useState("");
  const [transmission, setTransmission] = useState("");
  const [maxVehiclePrice, setMaxVehiclePrice] = useState("");
  const [selectedVehicle, setSelectedVehicle] = useState<MarketplaceVehicleListing | null>(null);
  const [selectedVehicleImageIdx, setSelectedVehicleImageIdx] = useState<number>(0);
  const [selectedPartImageIdx, setSelectedPartImageIdx] = useState<number>(0);

  // Vehicle Enquiry Modal State
  const [enquiryVehicle, setEnquiryVehicle] = useState<MarketplaceVehicleListing | null>(null);
  const [enquiryMessage, setEnquiryMessage] = useState<string>("");
  const [enquiryBuyerPhone, setEnquiryBuyerPhone] = useState<string>("");
  const [enquirySubmitting, setEnquirySubmitting] = useState<boolean>(false);
  const [enquirySuccess, setEnquirySuccess] = useState<string | null>(null);
  const [enquiryError, setEnquiryError] = useState<string | null>(null);

  // Vehicle Purchase Offer Modal State
  const [offerVehicle, setOfferVehicle] = useState<MarketplaceVehicleListing | null>(null);
  const [offeredPrice, setOfferedPrice] = useState<string>("");
  const [handoverPreference, setHandoverPreference] = useState<"COLLECTION" | "DELIVERY">("COLLECTION");
  const [offerNotes, setOfferNotes] = useState<string>("");
  const [offerSubmitting, setOfferSubmitting] = useState<boolean>(false);
  const [offerSuccess, setOfferSuccess] = useState<string | null>(null);
  const [offerError, setOfferError] = useState<string | null>(null);

  // Favourites state
  const [favouriteVehicleIds, setFavouriteVehicleIds] = useState<Set<string>>(new Set());
  const [favouritePartIds, setFavouritePartIds] = useState<Set<string>>(new Set());
  const [favouriteLoading, setFavouriteLoading] = useState<Record<string, boolean>>({});
  const [favouritePartLoading, setFavouritePartLoading] = useState<Record<string, boolean>>({});
  const [favouriteError, setFavouriteError] = useState<string | null>(null);

  // Parts state (Phase 3 Part D)
  const [parts, setParts] = useState<MarketplacePartListing[]>([]);
  const [partsLoading, setPartsLoading] = useState(false);
  const [partsError, setPartsError] = useState<string | null>(null);
  const [partSearch, setPartSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [partBrand, setPartBrand] = useState("");
  const [partMpn, setPartMpn] = useState("");
  const [selectedCategory, setSelectedCategory] = useState("");
  const [maxPartPrice, setMaxPartPrice] = useState("");
  const [conditionFilter, setConditionFilter] = useState<string>("");
  const [inStockOnly, setInStockOnly] = useState<boolean>(false);
  const [fitsOnly, setFitsOnly] = useState<boolean>(false);
  const [sortOption, setSortOption] = useState<"newest" | "relevance" | "price_asc" | "price_desc">("newest");
  const [currentPage, setCurrentPage] = useState<number>(1);
  const [pageSize, setPageSize] = useState<number>(20);
  const [totalCount, setTotalCount] = useState<number>(0);
  const [facets, setFacets] = useState<PartBrowseFacets | null>(null);
  const [selectedPart, setSelectedPart] = useState<MarketplacePartListing | null>(null);
  const [catalogueOffers, setCatalogueOffers] = useState<CataloguePartOffer[]>([]);
  const [offersLoading, setOffersLoading] = useState(false);

  // Reviews & Seller Reputation State (Task 4)
  const [partReviews, setPartReviews] = useState<PlatformProductReview[]>([]);
  const [partRatingSummary, setPartRatingSummary] = useState<ProductRatingSummary | null>(null);
  const [partReviewsLoading, setPartReviewsLoading] = useState(false);
  const [partReviewRatingFilter, setPartReviewRatingFilter] = useState<number | null>(null);
  const [sellerReputation, setSellerReputation] = useState<SellerReputationSummary | null>(null);
  const [sellerReputationLoading, setSellerReputationLoading] = useState(false);
  const [votingHelpfulId, setVotingHelpfulId] = useState<string | null>(null);

  // Report Review State
  const [reportingReview, setReportingReview] = useState<PlatformProductReview | null>(null);
  const [reportReason, setReportReason] = useState<ReviewReportReason>("SPAM");
  const [reportDetails, setReportDetails] = useState("");
  const [reportSubmitting, setReportSubmitting] = useState(false);
  const [reportSuccess, setReportSuccess] = useState<string | null>(null);
  const [reportError, setReportError] = useState<string | null>(null);

  // Reference data
  const [makes, setMakes] = useState<VehicleMake[]>([]);
  const [models, setModels] = useState<VehicleModel[]>([]);
  const [categories, setCategories] = useState<PartCategory[]>([]);

  // Load makes and categories on mount
  useEffect(() => {
    api.catalogue.getMakes().then(setMakes).catch(console.error);
    api.catalogue.getCategories().then(setCategories).catch(console.error);
  }, []);

  // Handle external navigation (from Global Search) to a specific vehicle
  useEffect(() => {
    if (!initialVehicleId) return;
    api.marketplace
      .getVehicle(initialVehicleId, preferredCountry ? { presentment_country: preferredCountry } : undefined)
      .then((v) => {
        setActiveTab("vehicles");
        setSelectedVehicle(v);
        setSelectedVehicleImageIdx(0);
      })
      .catch(console.error);
  }, [initialVehicleId, preferredCountry]);

  // Reviews and Seller Reputation Loaders (Task 4)
  const loadPartReviewsAndReputation = useCallback(async (partId: string, sellerId?: string | number | { id: string }) => {
    setPartReviewsLoading(true);
    try {
      // Single call to getPartReviews returns both results and aggregated rating summary
      const reviewsRes = await api.marketplace.getPartReviews(partId);
      setPartReviews(reviewsRes?.results || []);
      setPartRatingSummary(reviewsRes?.summary || null);
    } catch (err) {
      console.error("Failed to load part reviews", err);
      setPartReviews([]);
      setPartRatingSummary(null);
    } finally {
      setPartReviewsLoading(false);
    }

    const resolvedSellerId =
      typeof sellerId === "object" && sellerId !== null && "id" in sellerId
        ? String((sellerId as { id: string }).id)
        : sellerId
          ? String(sellerId)
          : "";

    if (resolvedSellerId) {
      setSellerReputationLoading(true);
      try {
        const rep = await api.marketplace.getSellerReputation(resolvedSellerId);
        setSellerReputation(rep);
      } catch (err) {
        console.error("Failed to load seller reputation", err);
        setSellerReputation(null);
      } finally {
        setSellerReputationLoading(false);
      }
    } else {
      setSellerReputation(null);
    }
  }, []);

  // Handle external navigation (from Global Search) to a specific spare part
  useEffect(() => {
    if (!initialPartId) return;
    api.marketplace
      .getPart(
        initialPartId,
        preferredCountry ? { presentment_country: preferredCountry } : undefined
      )
      .then((p) => {
        setActiveTab("parts");
        setSelectedPart(p);
        setSelectedPartImageIdx(0);
        setPartReviewRatingFilter(null);
        loadPartReviewsAndReputation(p.id, p.seller_id || p.seller);
      })
      .catch(console.error);
  }, [initialPartId, preferredCountry, loadPartReviewsAndReputation]);

  const handleOpenEnquiryModal = (vehicle: MarketplaceVehicleListing) => {
    setEnquiryVehicle(vehicle);
    setEnquiryMessage(
      "Hello, I am interested in your listed vehicle. Could you please share more details about its condition, availability and final price?"
    );
    setEnquiryBuyerPhone(user?.phone_number || "");
    setEnquirySuccess(null);
    setEnquiryError(null);
  };

  const handleSendEnquiry = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!enquiryVehicle) return;
    if (!user) {
      setEnquiryError("Please log in to your DriverXtra account to send an enquiry to the seller.");
      return;
    }
    if (enquiryMessage.trim().length < 10) {
      setEnquiryError("Enquiry message must be at least 10 characters long.");
      return;
    }

    setEnquirySubmitting(true);
    setEnquiryError(null);
    try {
      const result = await api.marketplace.enquireVehicle(enquiryVehicle.id, {
        message: enquiryMessage.trim(),
        buyer_phone: enquiryBuyerPhone.trim(),
      });
      setEnquirySuccess(
        `Your enquiry has been sent directly to ${enquiryVehicle.seller_info?.name || enquiryVehicle.seller_name || "the seller"
        }! Reference: #${result.id.slice(0, 8)}`
      );
    } catch (err: unknown) {
      const error = err as {
        details?: { detail?: unknown };
        message?: string;
      };

      const msg =
        error.details?.detail ??
        error.message ??
        "Failed to submit enquiry. Please try again.";

      setEnquiryError(
        typeof msg === "string" ? msg : JSON.stringify(msg)
      );
    } finally {
      setEnquirySubmitting(false);
    }
  };

  const handleOpenOfferModal = (vehicle: MarketplaceVehicleListing) => {
    setOfferVehicle(vehicle);
    setOfferedPrice(String(vehicle.price || ""));
    setHandoverPreference("COLLECTION");
    setOfferNotes("");
    setOfferSuccess(null);
    setOfferError(null);
  };

  const handleSendOffer = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!offerVehicle) return;
    if (!user) {
      setOfferError("Please log in to your DriverXtra account to submit a purchase offer.");
      return;
    }
    const num = parseFloat(offeredPrice);
    if (isNaN(num) || num <= 0) {
      setOfferError("Please enter a valid purchase offer price greater than zero.");
      return;
    }

    setOfferSubmitting(true);
    setOfferError(null);
    try {
      const res = await api.marketplace.submitVehicleOffer(offerVehicle.id, {
        offered_price: num,
        handover_preference: handoverPreference,
        notes: offerNotes.trim(),
      });
      setOfferSuccess(
        `Your purchase offer of ${formatBuyerMonetaryAmount(
          res.proposals[0]?.offered_price || num,
          res.currency || offerVehicle.currency,
          { minimumFractionDigits: 0, maximumFractionDigits: 2 }
        )} has been sent to ${offerVehicle.seller_info?.name || offerVehicle.seller_name || "the dealer"
        }. You can view the negotiation and counteroffers in My Orders.`
      );
    } catch (err: unknown) {
      const error = err as {
        details?: { detail?: unknown };
        message?: string;
      };
      const msg =
        error.details?.detail ??
        error.message ??
        "Failed to submit purchase offer. Please try again.";
      setOfferError(typeof msg === "string" ? msg : JSON.stringify(msg));
    } finally {
      setOfferSubmitting(false);
    }
  };

  const handleAddToCart = (partListing: MarketplacePartListing, e?: React.MouseEvent) => {
    if (e) e.stopPropagation();
    if (partListing.stock_quantity <= 0 || partListing.availability === "OUT_OF_STOCK") {
      return;
    }
    const result = addItem(
      {
        listing_id: partListing.id,
        listing_type: "part",
        title: partListing.name,
        brand: partListing.brand,
        mpn: partListing.mpn,
        image_url: partListing.primary_image_url || null,
        condition: partListing.condition,
        price: Number(partListing.price),
        currency: partListing.currency || "",
        presentment: partListing.presentment ?? null,
        gst_rate:
          partListing.gst_rate !== undefined && partListing.gst_rate !== null
            ? Number(partListing.gst_rate)
            : undefined,
        stock_quantity: partListing.stock_quantity,
        seller_id: partListing.seller || "seller",
        seller_name: partListing.seller_name || "Verified Seller",
        organisation_name: partListing.organisation_name || null,
      },
      1
    );

    setCartFeedback({ id: partListing.id, message: result.message, success: result.success });
    setTimeout(() => setCartFeedback(null), 3000);
  };

  const handleAddOfferToCart = (offer: CataloguePartOffer, e?: React.MouseEvent) => {
    if (e) e.stopPropagation();
    if (offer.stock_quantity <= 0 || offer.availability === "OUT_OF_STOCK") {
      return;
    }
    const result = addItem(
      {
        listing_id: offer.id,
        listing_type: "part",
        title: selectedPart?.name || "Spare Part",
        brand: selectedPart?.brand || "Verified Brand",
        mpn: selectedPart?.mpn || "",
        image_url: offer.primary_image_url || selectedPart?.primary_image_url || null,
        condition: offer.condition,
        price: Number(offer.price),
        currency: offer.currency || "",
        presentment: offer.presentment ?? null,
        gst_rate:
          offer.gst_rate !== undefined && offer.gst_rate !== null
            ? Number(offer.gst_rate)
            : undefined,
        stock_quantity: offer.stock_quantity,
        seller_id: offer.seller_name || "seller",
        seller_name: offer.seller_name || "Verified Seller",
        organisation_name: offer.organisation_name || null,
      },
      1
    );

    setCartFeedback({ id: offer.id, message: result.message, success: result.success });
    setTimeout(() => setCartFeedback(null), 3000);
  };

  // Update models when make changes
  useEffect(() => {
    if (!selectedMake) return;
    let ignore = false;
    api.catalogue.getModels(selectedMake).then((res) => {
      if (!ignore) setModels(res);
    }).catch(console.error);
    return () => {
      ignore = true;
    };
  }, [selectedMake]);

  // Fetch approved vehicles
  const fetchVehicles = useCallback(async () => {
    setVehiclesLoading(true);
    try {
      const params: Record<string, string> = {};
      if (vehicleSearch) params.search = vehicleSearch;
      if (selectedMake) params.make_id = selectedMake;
      if (selectedModel) params.model_id = selectedModel;
      if (fuelType) params.fuel_type = fuelType;
      if (transmission) params.transmission = transmission;
      if (maxVehiclePrice) params.price_max = maxVehiclePrice;
      if (preferredCountry) params.presentment_country = preferredCountry;
      if (preferredCountry && marketScope === "local") params.country = preferredCountry;

      const data = await api.marketplace.browseVehicles(params);
      setVehicles(data);
    } catch (err) {
      console.error("Failed to load approved vehicles", err);
    } finally {
      setVehiclesLoading(false);
    }
  }, [vehicleSearch, selectedMake, selectedModel, fuelType, transmission, maxVehiclePrice, preferredCountry, marketScope]);

  // Load buyer garage vehicles when logged in (Phase 3 Part C)
  useEffect(() => {
    if (!user) return;
    let ignore = false;
    api.garage
      .listVehicles()
      .then((res) => {
        if (ignore) return;
        const active = (res || []).filter((v) => !v.is_archived);
        setGarageVehicles(active);
        // Default to primary vehicle or first active vehicle
        const primary = active.find((v) => v.is_primary) || active[0];
        if (primary) {
          setSelectedVehicleId(primary.id);
        }
      })
      .catch((err) => {
        console.error("Failed to load user garage vehicles for fitment", err);
      });
    return () => {
      ignore = true;
    };
  }, [user]);

  // Load buyer favourites when user is logged in
  useEffect(() => {
    if (!user) {
      return;
    }
    let ignore = false;
    api.marketplace
      .listFavourites()
      .then((favs) => {
        if (!ignore) {
          setFavouriteVehicleIds(new Set(favs.map((f) => f.vehicle_id)));
        }
      })
      .catch((err: unknown) => {
        console.error("Failed to load buyer vehicle favourites", err);
      });

    api.marketplace
      .listPartFavourites()
      .then((favs) => {
        if (!ignore) {
          setFavouritePartIds(new Set(favs.map((f) => f.part_id)));
        }
      })
      .catch((err: unknown) => {
        console.error("Failed to load buyer spare part favourites", err);
      });

    return () => {
      ignore = true;
    };
  }, [user]);

  const handleToggleFavourite = async (e: React.MouseEvent, vehicleId: string) => {
    e.stopPropagation();
    if (!user) return;
    if (favouriteLoading[vehicleId]) return;

    setFavouriteLoading((prev) => ({ ...prev, [vehicleId]: true }));
    setFavouriteError(null);
    const isFav = favouriteVehicleIds.has(vehicleId);

    try {
      if (isFav) {
        await api.marketplace.removeFavourite(vehicleId);
        setFavouriteVehicleIds((prev) => {
          const next = new Set(prev);
          next.delete(vehicleId);
          return next;
        });
      } else {
        await api.marketplace.addFavourite(vehicleId);
        setFavouriteVehicleIds((prev) => {
          const next = new Set(prev);
          next.add(vehicleId);
          return next;
        });
      }
    } catch (err: unknown) {
      console.error("Failed to toggle favourite vehicle", err);
      const msg = err instanceof Error ? err.message : "Failed to update favourite vehicle.";
      setFavouriteError(msg);
    } finally {
      setFavouriteLoading((prev) => ({ ...prev, [vehicleId]: false }));
    }
  };

  const handleTogglePartFavourite = async (e: React.MouseEvent, partId: string) => {
    e.stopPropagation();
    if (!user) return;
    if (favouritePartLoading[partId]) return;

    setFavouritePartLoading((prev) => ({ ...prev, [partId]: true }));
    setFavouriteError(null);
    const isFav = favouritePartIds.has(partId);

    try {
      if (isFav) {
        await api.marketplace.removePartFavourite(partId);
        setFavouritePartIds((prev) => {
          const next = new Set(prev);
          next.delete(partId);
          return next;
        });
      } else {
        await api.marketplace.addPartFavourite(partId);
        setFavouritePartIds((prev) => {
          const next = new Set(prev);
          next.add(partId);
          return next;
        });
      }
    } catch (err: unknown) {
      console.error("Failed to toggle spare part favourite", err);
      const msg = err instanceof Error ? err.message : "Failed to update favourite spare part.";
      setFavouriteError(msg);
    } finally {
      setFavouritePartLoading((prev) => ({ ...prev, [partId]: false }));
    }
  };

  // Selected garage vehicle info
  const selectedGarageVehicle = garageVehicles.find((v) => v.id === selectedVehicleId) || null;
  const isVehicleUnlinked = Boolean(selectedGarageVehicle && !selectedGarageVehicle.vehicle_variant);
  const effectiveFitsOnly = Boolean(user && selectedVehicleId && !isVehicleUnlinked && fitsOnly);

  // Debounce search input (300ms)
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(partSearch);
    }, 300);
    return () => clearTimeout(timer);
  }, [partSearch]);

  // Load parts whenever filters or pagination change (Phase 3 Part D)
  useEffect(() => {
    if (activeTab !== "parts") return;
    let ignore = false;

    const loadParts = async () => {
      try {
        const params: Record<string, string | number | boolean> = {
          page: currentPage,
          page_size: pageSize,
          sort: sortOption,
          include_facets: true,
        };
        if (preferredCountry) {
          params.presentment_country = preferredCountry;
          if (marketScope === "local") {
            params.country = preferredCountry;
          }
        }
        if (debouncedSearch) params.search = debouncedSearch;
        if (partBrand) params.brand = partBrand;
        if (partMpn) params.mpn = partMpn;
        if (selectedCategory) params.category_id = selectedCategory;
        if (maxPartPrice) params.price_max = maxPartPrice;
        if (conditionFilter) params.condition = conditionFilter;
        if (inStockOnly) params.in_stock = true;
        if (selectedVehicleId) {
          params.fits_vehicle = selectedVehicleId;
          if (effectiveFitsOnly) {
            params.fits_only = true;
          }
        }

        const res = await api.marketplace.browsePartsPaginated(params);
        if (!ignore) {
          setParts(res.results || []);
          setTotalCount(res.count || 0);
          if (res.facets) {
            setFacets(res.facets);
          }
          setPartsError(null);
        }
      } catch (err: unknown) {
        if (!ignore) {
          console.error("Failed to load approved parts", err);
          const msg =
            err instanceof Error
              ? err.message
              : "Failed to load parts. Please verify your search and filter parameters.";
          setPartsError(msg);
          setParts([]);
          setTotalCount(0);
        }
      } finally {
        if (!ignore) {
          setPartsLoading(false);
        }
      }
    };

    loadParts();
    return () => {
      ignore = true;
    };
  }, [
    activeTab,
    debouncedSearch,
    partBrand,
    partMpn,
    selectedCategory,
    maxPartPrice,
    conditionFilter,
    inStockOnly,
    selectedVehicleId,
    effectiveFitsOnly,
    sortOption,
    currentPage,
    pageSize,
    preferredCountry,
    marketScope,
  ]);

  useEffect(() => {
    let ignore = false;
    const loadVehicles = async () => {
      try {
        if (activeTab === "vehicles") {
          const params: Record<string, string> = {};
          if (vehicleSearch) params.search = vehicleSearch;
          if (selectedMake) params.make_id = selectedMake;
          if (selectedModel) params.model_id = selectedModel;
          if (fuelType) params.fuel_type = fuelType;
          if (transmission) params.transmission = transmission;
          if (maxVehiclePrice) params.price_max = maxVehiclePrice;
          if (preferredCountry && marketScope === "local") params.country = preferredCountry;

          const data = await api.marketplace.browseVehicles(params);
          if (!ignore) setVehicles(data);
        }
      } catch (err) {
        if (!ignore) console.error("Failed to load browse vehicles", err);
      }
    };
    loadVehicles();
    return () => {
      ignore = true;
    };
  }, [
    activeTab,
    vehicleSearch,
    selectedMake,
    selectedModel,
    fuelType,
    transmission,
    maxVehiclePrice,
    preferredCountry,
    marketScope,
  ]);

  const handleRatingFilterChange = (star: number | null) => {
    setPartReviewRatingFilter(star);
    if (selectedPart) {
      setPartReviewsLoading(true);
      api.marketplace
        .getPartReviews(selectedPart.id, star ? { rating: star } : undefined)
        .then((res) => setPartReviews(res?.results || []))
        .catch((err) => console.error("Error filtering reviews", err))
        .finally(() => setPartReviewsLoading(false));
    }
  };

  const handleVoteHelpful = async (reviewId: string) => {
    if (!user) {
      alert("Please log in to vote on reviews.");
      return;
    }
    setVotingHelpfulId(reviewId);
    try {
      const res = await api.marketplace.voteReviewHelpful(reviewId);
      setPartReviews((prev) =>
        prev.map((r) =>
          r.id === reviewId
            ? { ...r, helpful_count: res.helpful_count, has_voted_helpful: res.has_voted }
            : r
        )
      );
    } catch (err) {
      console.error("Failed to vote helpful", err);
    } finally {
      setVotingHelpfulId(null);
    }
  };

  const handleOpenReportModal = (review: PlatformProductReview) => {
    setReportingReview(review);
    setReportReason("SPAM");
    setReportDetails("");
    setReportSuccess(null);
    setReportError(null);
  };

  const handleSubmitReport = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!reportingReview) return;
    if (!user) {
      setReportError("Please log in to report a review.");
      return;
    }
    setReportSubmitting(true);
    setReportError(null);
    try {
      await api.marketplace.reportReview(reportingReview.id, {
        reason: reportReason,
        details: reportDetails,
      });
      setReportSuccess("Thank you. Your report has been submitted to platform administrators.");
      setTimeout(() => {
        setReportingReview(null);
        setReportSuccess(null);
      }, 1800);
    } catch (err: unknown) {
      const e = err as Error;
      setReportError(e?.message || "Failed to submit report. Please try again.");
    } finally {
      setReportSubmitting(false);
    }
  };

  // Open part inspector & load other offers for linked catalogue part (Phase 3 Part B)
  const handleSelectPart = (part: MarketplacePartListing) => {
    setSelectedPart(part);
    setSelectedPartImageIdx(0);
    setPartReviewRatingFilter(null);
    loadPartReviewsAndReputation(part.id, part.seller_id || part.seller);
    if (selectedVehicleId || preferredCountry) {
      const detailParams: Record<string, string> = {};
      if (selectedVehicleId) detailParams.fits_vehicle = selectedVehicleId;
      if (preferredCountry) detailParams.presentment_country = preferredCountry;
      api.marketplace
        .getPart(part.id, detailParams)
        .then((detailed) => {
          setSelectedPart(detailed);
        })
        .catch(console.error);
    }
    if (part.catalogue_part) {
      setOffersLoading(true);
      api.marketplace
        .getCataloguePartOffers(
          part.catalogue_part,
          preferredCountry ? { presentment_country: preferredCountry } : undefined
        )
        .then(setCatalogueOffers)
        .catch((err) => {
          console.error("Failed to load catalogue part offers", err);
          setCatalogueOffers([]);
        })
        .finally(() => setOffersLoading(false));
    } else {
      setCatalogueOffers([]);
    }
  };

  // Render buyer fitment badge (Phase 3 Part C)
  const renderFitmentBadge = (fitment?: { status: string; qualifications: string; source: string }) => {
    if (!fitment) return null;
    switch (fitment.status) {
      case "VERIFIED":
        return (
          <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-emerald-100 text-emerald-800 border border-emerald-300">
            <CheckCircle2 className="w-3.5 h-3.5 text-emerald-600" />
            <span>Verified fit</span>
          </span>
        );
      case "CONDITIONAL":
        return (
          <span
            className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-amber-100 text-amber-800 border border-amber-300"
            title={fitment.qualifications || "Fits with conditions"}
          >
            <AlertTriangle className="w-3.5 h-3.5 text-amber-600" />
            <span>Fits with conditions</span>
            {fitment.qualifications && (
              <span className="text-[10px] font-normal italic opacity-90 truncate max-w-xs">
                ({fitment.qualifications})
              </span>
            )}
          </span>
        );
      case "SELLER_CLAIMED":
        return (
          <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-sky-100 text-sky-800 border border-sky-300">
            <Info className="w-3.5 h-3.5 text-sky-600" />
            <span>Seller says it fits (not verified)</span>
          </span>
        );
      case "CONFLICT":
        return (
          <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-rose-100 text-rose-800 border border-rose-300">
            <XCircle className="w-3.5 h-3.5 text-rose-600" />
            <span>Does not fit</span>
          </span>
        );
      case "UNKNOWN":
      default:
        return (
          <span
            className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-bold bg-slate-100 text-slate-700 border border-slate-300"
            title={fitment.qualifications || "Fitment unknown"}
          >
            <HelpCircle className="w-3.5 h-3.5 text-slate-500" />
            <span>Fitment unknown</span>
            {fitment.qualifications && fitment.qualifications !== "none" && (
              <span className="text-[10px] font-normal italic opacity-80">
                ({fitment.qualifications})
              </span>
            )}
          </span>
        );
    }
  };

  return (
    <div className="p-6 max-w-7xl mx-auto space-y-6">
      {/* Header Banner */}
      <div className="bg-slate-900 border border-slate-800 rounded-3xl p-6 text-white flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div className="flex items-center gap-2 mb-1">
            <span className="px-2.5 py-0.5 rounded-full bg-amber-500/10 text-amber-400 text-xs font-bold uppercase tracking-wider border border-amber-500/20">
              Verified Marketplace
            </span>
            <span className="text-xs text-slate-400">Buyer Browsing Experience</span>
          </div>
          <h2 className="text-2xl font-black text-white">Automotive Marketplace & Spare Parts</h2>
          <p className="text-xs text-slate-300 mt-1 max-w-xl">
            Browse confirmed vehicles for sale and verified OEM-compatible spare parts from authorized UK dealerships and accredited sellers.
          </p>
        </div>

        {/* Tab Switcher & Market Presentation Scope */}
        <div className="flex flex-col sm:flex-row sm:items-center gap-3 self-start md:self-auto">
          {selectedConfig && (
            <div className="flex items-center gap-1.5 bg-slate-950/80 border border-slate-800 rounded-2xl p-1 text-[11px]">
              <span className="px-2.5 py-1 text-slate-300 font-semibold flex items-center gap-1.5">
                <span>{selectedConfig.flag}</span>
                <span>{selectedConfig.currency}</span>
              </span>
              <button
                type="button"
                onClick={() => {
                  setMarketScope("all");
                  setCurrentPage(1);
                }}
                className={`px-2.5 py-1 rounded-xl font-bold transition-colors ${marketScope === "all"
                  ? "bg-amber-500 text-slate-950"
                  : "text-slate-400 hover:text-white"
                  }`}
              >
                All Markets
              </button>
              <button
                type="button"
                onClick={() => {
                  setMarketScope("local");
                  setCurrentPage(1);
                }}
                className={`px-2.5 py-1 rounded-xl font-bold transition-colors ${marketScope === "local"
                  ? "bg-amber-500 text-slate-950"
                  : "text-slate-400 hover:text-white"
                  }`}
              >
                {selectedConfig.code} Only
              </button>
            </div>
          )}
          <div className="flex p-1 bg-slate-950/80 rounded-2xl border border-slate-800">
            <button
              onClick={() => setActiveTab("vehicles")}
              className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-bold transition-all ${activeTab === "vehicles"
                ? "bg-amber-500 text-slate-950 shadow-md"
                : "text-slate-400 hover:text-white"
                }`}
            >
              <Car className="w-4 h-4" />
              <span>Vehicles for Sale ({vehicles.length})</span>
            </button>
            <button
              onClick={() => setActiveTab("parts")}
              className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-bold transition-all ${activeTab === "parts"
                ? "bg-amber-500 text-slate-950 shadow-md"
                : "text-slate-400 hover:text-white"
                }`}
            >
              <Wrench className="w-4 h-4" />
              <span>Spare Parts ({totalCount > 0 ? totalCount : parts.length})</span>
            </button>
          </div>
        </div>
      </div>

      {/* =========================================================================
          TAB 1: VEHICLES BROWSE & SEARCH
      ========================================================================= */}
      {activeTab === "vehicles" && (
        <div className="space-y-6">
          {/* Filter Bar */}
          <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm space-y-3">
            <div className="flex flex-col md:flex-row items-center gap-3">
              <div className="relative flex-1 w-full">
                <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  placeholder="Search by make, model, trim or keyword..."
                  value={vehicleSearch}
                  onChange={(e) => setVehicleSearch(e.target.value)}
                  className="w-full pl-9 pr-4 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500"
                />
              </div>

              <select
                value={selectedMake}
                onChange={(e) => {
                  setSelectedMake(e.target.value);
                  setSelectedModel("");
                  setModels([]);
                }}
                className="w-full md:w-44 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500"
              >
                <option value="">All Makes</option>
                {makes.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>

              <select
                value={selectedModel}
                onChange={(e) => setSelectedModel(e.target.value)}
                disabled={!selectedMake}
                className="w-full md:w-44 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500 disabled:opacity-50"
              >
                <option value="">All Models</option>
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>

              <select
                value={fuelType}
                onChange={(e) => setFuelType(e.target.value)}
                className="w-full md:w-36 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500"
              >
                <option value="">Any Fuel</option>
                <option value="PETROL">Petrol</option>
                <option value="DIESEL">Diesel</option>
                <option value="HYBRID">Hybrid</option>
                <option value="EV">Electric</option>
              </select>

              <select
                value={transmission}
                onChange={(e) => setTransmission(e.target.value)}
                className="w-full md:w-36 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500"
              >
                <option value="">Any Gearbox</option>
                <option value="AUTOMATIC">Automatic</option>
                <option value="MANUAL">Manual</option>
                <option value="DUAL_CLUTCH">Dual Clutch</option>
              </select>

              <input
                type="number"
                placeholder="Max Price"
                value={maxVehiclePrice}
                onChange={(e) => setMaxVehiclePrice(e.target.value)}
                className="w-full md:w-32 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500"
              />

              <button
                onClick={fetchVehicles}
                className="w-full md:w-auto px-4 py-2 bg-slate-900 text-white text-xs font-bold rounded-xl hover:bg-slate-800 transition-colors flex items-center justify-center gap-1.5"
              >
                <Filter className="w-3.5 h-3.5 text-amber-400" />
                <span>Filter</span>
              </button>
            </div>
          </div>

          {/* Vehicle Grid */}
          {favouriteError && (
            <div className="p-3 bg-rose-50 border border-rose-200 rounded-2xl text-xs text-rose-800 flex items-center justify-between">
              <span>{favouriteError}</span>
              <button
                type="button"
                onClick={() => setFavouriteError(null)}
                className="text-rose-500 hover:text-rose-700"
                aria-label="Dismiss favourite error message"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
          )}

          {vehiclesLoading ? (
            <div className="py-20 text-center">
              <div className="w-8 h-8 border-2 border-amber-500 border-t-transparent rounded-full animate-spin mx-auto mb-2" />
              <p className="text-xs text-slate-500 font-medium">Scanning approved vehicle marketplace...</p>
            </div>
          ) : vehicles.length === 0 ? (
            <div className="bg-white rounded-3xl p-12 text-center border border-slate-200">
              <Car className="w-12 h-12 text-slate-300 mx-auto mb-3" />
              <h3 className="text-base font-bold text-slate-900">No Approved Vehicles Match Your Filters</h3>
              <p className="text-xs text-slate-500 mt-1 max-w-sm mx-auto">
                Try widening your price range, clearing specific filters, or checking back soon as verified sellers list new stock.
              </p>
              <button
                onClick={() => {
                  setVehicleSearch("");
                  setSelectedMake("");
                  setSelectedModel("");
                  setFuelType("");
                  setTransmission("");
                  setMaxVehiclePrice("");
                }}
                className="mt-4 px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-800 text-xs font-bold rounded-xl transition-colors"
              >
                Reset All Filters
              </button>
            </div>
          ) : (
            <>
              {sponsoredItems.length > 0 && activeTab === "vehicles" && (
                <div className="mb-6 p-4 rounded-3xl bg-slate-900 border border-amber-400/30 shadow-lg">
                  <div className="flex items-center gap-2 mb-3">
                    <span className="w-2 h-2 rounded-full bg-amber-400 animate-ping" />
                    <span className="text-xs font-bold text-amber-400 uppercase tracking-wider">
                      Featured & Sponsored Placements
                    </span>
                    <span className="text-[10px] text-slate-400">• Verified Dealership Inventory</span>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {sponsoredItems.map((sItem) => (
                      <SponsoredListingCard
                        key={sItem.sponsored_listing_id}
                        item={sItem}
                        onInspect={(l) => {
                          setSelectedVehicle(l as unknown as MarketplaceVehicleListing);
                          setSelectedVehicleImageIdx(0);
                        }}
                      />
                    ))}
                  </div>
                </div>
              )}
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
                {vehicles.map((v) => (
                  <div
                    key={v.id}
                    className="bg-white rounded-3xl border border-slate-200 overflow-hidden shadow-sm hover:shadow-md transition-all flex flex-col justify-between"
                  >
                    <div>
                      {/* Image / Header Banner */}
                      <div className="relative h-44 bg-slate-950 flex items-center justify-center overflow-hidden">
                        {v.primary_image_url ? (
                          <Image
                            src={resolveMediaUrl(v.primary_image_url)}
                            alt={v.title}
                            fill
                            sizes="(max-width: 768px) 100vw, 33vw"
                            className="object-cover"
                            onError={(e) => {
                              e.currentTarget.style.display = "none";
                              const fb = e.currentTarget.parentElement?.querySelector(".vehicle-card-fallback");
                              if (fb) (fb as HTMLElement).style.display = "flex";
                            }}
                          />
                        ) : null}
                        <div
                          className={`vehicle-card-fallback text-center p-4 items-center justify-center flex-col ${v.primary_image_url ? "hidden" : "flex"
                            }`}
                        >
                          <Car className="w-12 h-12 text-slate-700 mx-auto mb-1" />
                          <span className="text-[10px] text-slate-500 font-medium">Verified Dealer Vehicle</span>
                        </div>
                        <div className="absolute top-3 left-3 flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-slate-900/80 backdrop-blur-md text-[10px] font-bold text-emerald-400 border border-emerald-500/20">
                          <CheckCircle2 className="w-3 h-3" />
                          <span>Verified Approved</span>
                        </div>
                        {/* Heart Favourite Button */}
                        {user && (
                          <button
                            type="button"
                            onClick={(e) => handleToggleFavourite(e, v.id)}
                            disabled={favouriteLoading[v.id]}
                            aria-label={
                              favouriteVehicleIds.has(v.id)
                                ? `Remove ${v.title} from favourites`
                                : `Save ${v.title} to favourites`
                            }
                            className={`absolute top-3 right-3 p-2 rounded-full backdrop-blur-md transition-all shadow-md focus:outline-none focus:ring-2 focus:ring-amber-400 ${favouriteVehicleIds.has(v.id)
                              ? "bg-rose-500/95 text-white hover:bg-rose-600 border border-rose-400"
                              : "bg-slate-900/80 text-slate-300 hover:text-rose-400 hover:bg-slate-900 border border-slate-700/60"
                          } ${favouriteLoading[v.id] ? "opacity-60 cursor-not-allowed" : ""}`}
                        >
                          {favouriteLoading[v.id] ? (
                            <div className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
                          ) : (
                            <Heart
                              className={`w-3.5 h-3.5 transition-transform ${
                                favouriteVehicleIds.has(v.id) ? "fill-current text-white scale-110" : ""
                              }`}
                            />
                          )}
                        </button>
                      )}
                      {(() => {
                        const vEff = getEffectiveListingPresentmentDisplay(v);
                        return (
                          <div className="absolute bottom-3 right-3 px-2.5 py-1 rounded-xl bg-slate-950/90 text-white font-black text-sm text-right leading-tight">
                            <div>{vEff.primaryFormatted}</div>
                            {vEff.isConvertedPresentment && vEff.sourceCurrency && (
                              <span className="text-[9px] text-amber-300 font-medium block">
                                Lists in {vEff.sourceCurrency} ({vEff.sourceFormatted})
                              </span>
                            )}
                          </div>
                        );
                      })()}
                      </div>

                      {/* Content */}
                      <div className="p-5 space-y-3">
                        <div>
                          <div className="text-[11px] font-bold text-amber-600 uppercase tracking-wider">
                            {v.year} · {v.make_name} {v.model_name}
                          </div>
                          <h4 className="text-sm font-black text-slate-900 line-clamp-1">{v.title}</h4>
                        </div>

                        <div className="grid grid-cols-3 gap-2 py-2 border-y border-slate-100 text-[11px]">
                          <div className="flex items-center gap-1 text-slate-600">
                            <Gauge className="w-3.5 h-3.5 text-slate-400" />
                            <span>{v.mileage ? formatBuyerOdometer(v.mileage, v.odometer_unit, v.country) : "N/A"}</span>
                          </div>
                          <div className="flex items-center gap-1 text-slate-600">
                            <Fuel className="w-3.5 h-3.5 text-slate-400" />
                            <span className="capitalize">{v.fuel_type?.toLowerCase() || "Petrol"}</span>
                          </div>
                          <div className="flex items-center gap-1 text-slate-600">
                            <MapPin className="w-3.5 h-3.5 text-slate-400" />
                            <span className="truncate">{v.location_city || formatBuyerCountryName(v.country)}</span>
                          </div>
                        </div>

                        {/* Privacy & Seller Tag */}
                        <div className="flex items-center justify-between text-[11px] text-slate-500">
                          <span className="flex items-center gap-1 truncate">
                            Seller:{" "}
                            <strong className="text-slate-800 truncate">
                              {v.seller_info?.name || v.organisation_name || v.seller_name || "Verified Trader"}
                            </strong>
                            {v.seller_info?.is_verified && (
                              <span title="Verified Seller" className="inline-flex">
                                <CheckCircle2 className="w-3.5 h-3.5 text-emerald-500 flex-shrink-0" />
                              </span>
                            )}
                          </span>
                          <span className="font-mono text-[10px] bg-slate-100 px-1.5 py-0.5 rounded text-slate-600 flex-shrink-0">
                            VIN: {v.masked_vin || "***********Verified"}
                          </span>
                        </div>
                      </div>
                    </div>

                    {/* Actions */}
                    <div className="p-5 pt-0 grid grid-cols-2 gap-2">
                      <button
                        onClick={() => {
                          setSelectedVehicle(v);
                          setSelectedVehicleImageIdx(0);
                        }}
                        className="py-2.5 bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold rounded-xl transition-colors flex items-center justify-center gap-1.5"
                      >
                        <Eye className="w-3.5 h-3.5 text-amber-400" />
                        <span>Inspect</span>
                      </button>
                      <button
                        onClick={() => handleOpenEnquiryModal(v)}
                        className="py-2.5 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black rounded-xl transition-colors flex items-center justify-center gap-1.5 shadow-sm"
                      >
                        <MessageSquare className="w-3.5 h-3.5" />
                        <span>Contact</span>
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}

      {/* =========================================================================
          TAB 2: SPARE PARTS BROWSE & SEARCH
      ========================================================================= */}
      {activeTab === "parts" && (
        <div className="space-y-6">
          {/* Buyer Vehicle Fitment Selector (Phase 3 Part C) & Fits-Only Toggle (Phase 3 Part D) */}
          {user && (
            <div className="bg-slate-900 border border-slate-800 rounded-2xl p-4 text-white space-y-3">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <div className="w-8 h-8 rounded-xl bg-amber-500/20 border border-amber-500/30 flex items-center justify-center text-amber-400 shrink-0">
                    <Car className="w-4 h-4" />
                  </div>
                  <div>
                    <span className="text-xs font-bold text-white block">Vehicle Fitment Verification</span>
                    <span className="text-[11px] text-slate-400">
                      Select a vehicle from your garage to evaluate part compatibility.
                    </span>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2.5">
                  <select
                    value={selectedVehicleId}
                    onChange={(e) => setSelectedVehicleId(e.target.value)}
                    className="px-3 py-2 text-xs bg-slate-950 border border-slate-700 text-white rounded-xl focus:outline-none focus:border-amber-500 max-w-xs"
                  >
                    <option value="">None (Browse all parts unannotated)</option>
                    {garageVehicles.map((v) => (
                      <option key={v.id} value={v.id}>
                        {v.year} {v.make} {v.model} {v.trim || ""} {v.registration_plate ? `(${v.registration_plate})` : ""}{v.is_primary ? " ★ Primary" : ""}
                      </option>
                    ))}
                  </select>

                  {/* "Only parts that fit my vehicle" Toggle (Phase 3 Part D) */}
                  <label
                    className={`flex items-center gap-2 px-3 py-2 rounded-xl border text-xs select-none transition-all ${fitsOnly
                      ? "bg-amber-500/20 border-amber-500 text-amber-300 font-bold"
                      : "bg-slate-950/80 border-slate-700 text-slate-300 hover:border-slate-500"
                      } ${!selectedVehicleId || isVehicleUnlinked ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
                    title={
                      !selectedVehicleId
                        ? "Select a vehicle from your garage to filter by fitment"
                        : isVehicleUnlinked
                          ? "Link this vehicle to the catalogue to check fitment (this vehicle does not have a catalogue variant assigned)."
                          : "Filter results to only parts that fit this vehicle"
                    }
                  >
                    <input
                      type="checkbox"
                      id="fits-only-toggle"
                      disabled={!selectedVehicleId || isVehicleUnlinked}
                      checked={fitsOnly}
                      onChange={(e) => setFitsOnly(e.target.checked)}
                      className="w-3.5 h-3.5 rounded text-amber-500 focus:ring-amber-400 bg-slate-900 border-slate-600"
                    />
                    <span>Only parts that fit my vehicle</span>
                  </label>

                  {selectedVehicleId && (
                    <button
                      onClick={() => {
                        setSelectedVehicleId("");
                        setFitsOnly(false);
                      }}
                      className="px-2.5 py-2 text-xs text-slate-400 hover:text-white bg-slate-800 hover:bg-slate-700 rounded-xl transition-colors"
                      title="Clear vehicle filter"
                    >
                      Clear
                    </button>
                  )}
                </div>
              </div>

              {/* Notice when selected garage vehicle has no linked variant */}
              {isVehicleUnlinked && (
                <div className="p-3 bg-amber-500/10 border border-amber-500/20 rounded-xl text-xs text-amber-300 flex items-center gap-2">
                  <AlertTriangle className="w-4 h-4 text-amber-400 shrink-0" />
                  <span>Link this vehicle to the catalogue to check fitment (this vehicle does not have a catalogue variant assigned).</span>
                </div>
              )}
            </div>
          )}

          {/* Part Filter Bar */}
          <div className="bg-white p-4 rounded-2xl border border-slate-200 shadow-sm space-y-3">
            <div className="flex flex-col md:flex-row items-center gap-3">
              <div className="relative flex-1 w-full">
                <Search className="w-4 h-4 absolute left-3 top-1/2 -translate-y-1/2 text-slate-400" />
                <input
                  type="text"
                  placeholder="Search part name, MPN, OEM number, or keywords..."
                  value={partSearch}
                  onChange={(e) => setPartSearch(e.target.value)}
                  className="w-full pl-9 pr-8 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:ring-2 focus:ring-amber-500/20 focus:border-amber-500"
                />
                {partSearch && (
                  <button
                    onClick={() => setPartSearch("")}
                    className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                )}
              </div>

              <select
                value={selectedCategory}
                onChange={(e) => setSelectedCategory(e.target.value)}
                className="w-full md:w-44 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500"
              >
                <option value="">All Categories</option>
                {categories.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>

              {/* Deterministic Sort Dropdown */}
              <select
                value={sortOption}
                onChange={(e) => {
                  setSortOption(e.target.value as "newest" | "relevance" | "price_asc" | "price_desc");
                  setCurrentPage(1);
                }}
                className="w-full md:w-44 px-3 py-2 text-xs bg-slate-50 border border-slate-200 rounded-xl focus:outline-none focus:border-amber-500 font-medium text-slate-800"
              >
                <option value="newest">Sort: Newest First</option>
                <option value="relevance">Sort: Relevance</option>
                <option value="price_asc">Sort: Price: Low to High</option>
                <option value="price_desc">Sort: Price: High to Low</option>
              </select>

              <button
                onClick={() => {
                  setPartSearch("");
                  setPartBrand("");
                  setPartMpn("");
                  setSelectedCategory("");
                  setMaxPartPrice("");
                  setConditionFilter("");
                  setInStockOnly(false);
                  setFitsOnly(false);
                  setSortOption("newest");
                }}
                className="w-full md:w-auto px-3 py-2 text-xs text-slate-600 hover:text-slate-900 bg-slate-100 hover:bg-slate-200 rounded-xl transition-colors flex items-center justify-center gap-1.5 font-medium"
                title="Reset all filters"
              >
                <RotateCcw className="w-3.5 h-3.5" />
                <span>Reset</span>
              </button>
            </div>

            {/* Quick Secondary Filters: Condition, In-Stock, Brand, Price */}
            <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-slate-100 text-xs">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-slate-400 font-medium text-[11px] mr-1">Condition:</span>
                {[
                  { label: "All", value: "" },
                  { label: "New", value: "NEW" },
                  { label: "Used", value: "USED" },
                  { label: "Refurbished", value: "REFURBISHED" },
                ].map((c) => (
                  <button
                    key={c.value}
                    onClick={() => setConditionFilter(c.value)}
                    className={`px-2.5 py-1 rounded-lg text-xs font-semibold transition-all ${conditionFilter === c.value
                      ? "bg-slate-900 text-white shadow-sm"
                      : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                      }`}
                  >
                    {c.label}
                  </button>
                ))}

                <label className="flex items-center gap-1.5 ml-3 cursor-pointer select-none text-slate-700 font-medium">
                  <input
                    type="checkbox"
                    checked={inStockOnly}
                    onChange={(e) => setInStockOnly(e.target.checked)}
                    className="w-3.5 h-3.5 rounded text-amber-500 focus:ring-amber-400"
                  />
                  <span>In Stock Only</span>
                </label>
              </div>

              <div className="flex items-center gap-2">
                <input
                  type="text"
                  placeholder="Filter Brand"
                  value={partBrand}
                  onChange={(e) => setPartBrand(e.target.value)}
                  className="w-28 px-2.5 py-1 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:border-amber-500"
                />
                <input
                  type="number"
                  placeholder="Max Price"
                  value={maxPartPrice}
                  onChange={(e) => setMaxPartPrice(e.target.value)}
                  className="w-20 px-2.5 py-1 text-xs bg-slate-50 border border-slate-200 rounded-lg focus:outline-none focus:border-amber-500"
                />
              </div>
            </div>
          </div>

          {/* Main Layout: Facet Sidebar + Results Content Area */}
          <div className="flex flex-col lg:flex-row gap-6 items-start">
            {/* Facet Sidebar (Phase 3 Part D) */}
            <aside className="w-full lg:w-64 shrink-0 bg-white rounded-2xl border border-slate-200 p-4 shadow-sm space-y-5">
              <div className="flex items-center justify-between pb-3 border-b border-slate-100">
                <div className="flex items-center gap-2">
                  <SlidersHorizontal className="w-4 h-4 text-amber-500" />
                  <span className="text-xs font-bold text-slate-900 uppercase tracking-wider">Filter Facets</span>
                </div>
                {(selectedCategory || partBrand || conditionFilter || inStockOnly || fitsOnly) && (
                  <button
                    onClick={() => {
                      setSelectedCategory("");
                      setPartBrand("");
                      setConditionFilter("");
                      setInStockOnly(false);
                      setFitsOnly(false);
                    }}
                    className="text-[11px] text-amber-600 hover:text-amber-700 font-semibold"
                  >
                    Clear All
                  </button>
                )}
              </div>

              {/* Categories Facet */}
              <div className="space-y-2">
                <span className="text-[11px] font-bold text-slate-400 uppercase tracking-wider block">Category</span>
                <div className="space-y-1 max-h-48 overflow-y-auto pr-1">
                  {facets?.categories && facets.categories.length > 0 ? (
                    facets.categories.map((cat) => {
                      const isSelected = selectedCategory === cat.id;
                      return (
                        <button
                          key={cat.id}
                          onClick={() => setSelectedCategory(isSelected ? "" : cat.id)}
                          className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-xl text-xs transition-colors text-left ${isSelected
                            ? "bg-amber-500/10 text-amber-900 font-bold border border-amber-300"
                            : "text-slate-600 hover:bg-slate-50"
                            }`}
                        >
                          <span className="truncate mr-2">{cat.name}</span>
                          <span className={`text-[10px] px-1.5 py-0.5 rounded-full ${isSelected ? "bg-amber-500 text-slate-950 font-bold" : "bg-slate-100 text-slate-500"
                            }`}>
                            {cat.count}
                          </span>
                        </button>
                      );
                    })
                  ) : (
                    <span className="text-xs text-slate-400 italic">No category facets</span>
                  )}
                </div>
              </div>

              {/* Brands Facet */}
              <div className="space-y-2 pt-3 border-t border-slate-100">
                <span className="text-[11px] font-bold text-slate-400 uppercase tracking-wider block">Brand</span>
                <div className="space-y-1 max-h-48 overflow-y-auto pr-1">
                  {(() => {
                    const brandList: { brand: string; count: number }[] = Array.isArray(facets?.brands)
                      ? (facets.brands as unknown[]).flatMap((item) => {
                        if (item && typeof item === "object") {
                          const b = item as Record<string, unknown>;
                          if ("brand" in b && b.brand) {
                            return [{ brand: String(b.brand), count: Number(b.count || 0) }];
                          }
                        }
                        return [];
                      })
                      : facets?.brands && typeof facets.brands === "object"
                        ? Object.entries(facets.brands).flatMap(([brandKey, val]) => {
                          if (val && typeof val === "object" && val !== null) {
                            const valObj = val as Record<string, unknown>;
                            const bName = typeof valObj.brand === "string" ? valObj.brand : brandKey;
                            const bCount = Number(valObj.count || 0);
                            return [{ brand: bName, count: bCount }];
                          }
                          return [{ brand: brandKey, count: Number(val || 0) }];
                        })
                        : [];

                    if (brandList.length === 0) {
                      return <span className="text-xs text-slate-400 italic">No brand facets</span>;
                    }

                    return brandList.map(({ brand: brandName, count }) => {
                      const isSelected = partBrand.toLowerCase() === brandName.toLowerCase();
                      return (
                        <button
                          key={brandName}
                          onClick={() => {
                            setPartBrand(isSelected ? "" : brandName);
                            setCurrentPage(1);
                          }}
                          className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-xl text-xs transition-colors text-left ${isSelected
                            ? "bg-amber-500/10 text-amber-900 font-bold border border-amber-300"
                            : "text-slate-600 hover:bg-slate-50"
                            }`}
                        >
                          <span className="truncate mr-2">{brandName}</span>
                          <span
                            className={`text-[10px] px-1.5 py-0.5 rounded-full ${isSelected
                              ? "bg-amber-500 text-slate-950 font-bold"
                              : "bg-slate-100 text-slate-500"
                              }`}
                          >
                            {count}
                          </span>
                        </button>
                      );
                    });
                  })()}
                </div>
              </div>

              {/* Condition Facet */}
              <div className="space-y-2 pt-3 border-t border-slate-100">
                <span className="text-[11px] font-bold text-slate-400 uppercase tracking-wider block">Condition</span>
                <div className="space-y-1">
                  {(() => {
                    const conditionList: { condition: string; count: number }[] = Array.isArray(facets?.conditions)
                      ? (facets.conditions as unknown[]).flatMap((item) => {
                        if (item && typeof item === "object") {
                          const c = item as Record<string, unknown>;
                          if ("condition" in c && c.condition) {
                            return [{ condition: String(c.condition), count: Number(c.count || 0) }];
                          }
                        }
                        return [];
                      })
                      : facets?.conditions && typeof facets.conditions === "object"
                        ? Object.entries(facets.conditions).flatMap(([condKey, val]) => {
                          if (val && typeof val === "object" && val !== null) {
                            const valObj = val as Record<string, unknown>;
                            const cName = typeof valObj.condition === "string" ? valObj.condition : condKey;
                            const cCount = Number(valObj.count || 0);
                            return [{ condition: cName, count: cCount }];
                          }
                          return [{ condition: condKey, count: Number(val || 0) }];
                        })
                        : [];

                    if (conditionList.length === 0) {
                      return <span className="text-xs text-slate-400 italic">No condition facets</span>;
                    }

                    return conditionList.map(({ condition: condName, count }) => {
                      const isSelected = conditionFilter.toUpperCase() === condName.toUpperCase();
                      return (
                        <button
                          key={condName}
                          onClick={() => {
                            setConditionFilter(isSelected ? "" : condName);
                            setCurrentPage(1);
                          }}
                          className={`w-full flex items-center justify-between px-2.5 py-1.5 rounded-xl text-xs transition-colors text-left ${isSelected
                            ? "bg-amber-500/10 text-amber-900 font-bold border border-amber-300"
                            : "text-slate-600 hover:bg-slate-50"
                            }`}
                        >
                          <span className="capitalize">{condName.toLowerCase()}</span>
                          <span
                            className={`text-[10px] px-1.5 py-0.5 rounded-full ${isSelected
                              ? "bg-amber-500 text-slate-950 font-bold"
                              : "bg-slate-100 text-slate-500"
                              }`}
                          >
                            {count}
                          </span>
                        </button>
                      );
                    });
                  })()}
                </div>
              </div>
            </aside>

            {/* Results Grid & Pagination Area */}
            <div className="flex-1 w-full space-y-4">
              {/* Backend Error Banner */}
              {partsError && (
                <div className="p-4 bg-rose-50 border border-rose-200 rounded-2xl flex items-start gap-3 text-rose-800 text-xs shadow-sm">
                  <AlertTriangle className="w-5 h-5 text-rose-600 shrink-0 mt-0.5" />
                  <div className="space-y-1">
                    <div className="font-bold">Error loading spare parts</div>
                    <div>{partsError}</div>
                  </div>
                </div>
              )}

              {/* Results Header / Active Filters Summary */}
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2 px-1">
                <div className="text-xs text-slate-500">
                  Showing <strong className="text-slate-900">{parts.length}</strong> of{" "}
                  <strong className="text-slate-900">{totalCount}</strong> spare parts
                  {debouncedSearch && <span> for &ldquo;{debouncedSearch}&rdquo;</span>}
                </div>

                {/* Page Size Selector */}
                <div className="flex items-center gap-2 text-xs text-slate-500 self-end sm:self-auto">
                  <span>Show:</span>
                  <select
                    value={pageSize}
                    onChange={(e) => setPageSize(Number(e.target.value))}
                    className="px-2 py-1 text-xs bg-white border border-slate-200 rounded-lg focus:outline-none focus:border-amber-500 text-slate-700 font-medium"
                  >
                    <option value={10}>10 per page</option>
                    <option value={20}>20 per page</option>
                    <option value={50}>50 per page</option>
                  </select>
                </div>
              </div>

              {/* Active Filter Badges */}
              {(selectedCategory || partBrand || conditionFilter || inStockOnly || fitsOnly) && (
                <div className="flex flex-wrap items-center gap-1.5 px-1">
                  {selectedCategory && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] bg-slate-100 text-slate-700 border border-slate-200">
                      <span>Category: {categories.find((c) => c.id === selectedCategory)?.name || selectedCategory}</span>
                      <button onClick={() => setSelectedCategory("")} className="hover:text-rose-600">
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  )}
                  {partBrand && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] bg-slate-100 text-slate-700 border border-slate-200">
                      <span>Brand: {partBrand}</span>
                      <button onClick={() => setPartBrand("")} className="hover:text-rose-600">
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  )}
                  {conditionFilter && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] bg-slate-100 text-slate-700 border border-slate-200">
                      <span>Condition: {conditionFilter}</span>
                      <button onClick={() => setConditionFilter("")} className="hover:text-rose-600">
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  )}
                  {inStockOnly && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] bg-emerald-50 text-emerald-800 border border-emerald-200">
                      <span>In Stock Only</span>
                      <button onClick={() => setInStockOnly(false)} className="hover:text-rose-600">
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  )}
                  {fitsOnly && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[11px] bg-amber-50 text-amber-800 border border-amber-300">
                      <span>Fits My Vehicle Only</span>
                      <button onClick={() => setFitsOnly(false)} className="hover:text-rose-600">
                        <X className="w-3 h-3" />
                      </button>
                    </span>
                  )}
                </div>
              )}

              {/* Parts Grid or Loading/Empty */}
              {partsLoading ? (
                <div className="py-20 text-center bg-white rounded-3xl border border-slate-200">
                  <div className="w-8 h-8 border-2 border-amber-500 border-t-transparent rounded-full animate-spin mx-auto mb-2" />
                  <p className="text-xs text-slate-500 font-medium">Loading confirmed spare parts catalog...</p>
                </div>
              ) : parts.length === 0 ? (
                <div className="bg-white rounded-3xl p-12 text-center border border-slate-200">
                  <Wrench className="w-12 h-12 text-slate-300 mx-auto mb-3" />
                  <h3 className="text-base font-bold text-slate-900">No parts match your filters</h3>
                  <p className="text-xs text-slate-500 mt-1 max-w-sm mx-auto">
                    Try broadening your search term, clearing facet filters, or disabling the fitment filter.
                  </p>
                  <button
                    onClick={() => {
                      setPartSearch("");
                      setPartBrand("");
                      setPartMpn("");
                      setSelectedCategory("");
                      setMaxPartPrice("");
                      setConditionFilter("");
                      setInStockOnly(false);
                      setFitsOnly(false);
                    }}
                    className="mt-4 px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-800 text-xs font-bold rounded-xl transition-colors"
                  >
                    Reset Filters
                  </button>
                </div>
              ) : (
                <>
                  {sponsoredItems.length > 0 && activeTab === "parts" && (
                    <div className="mb-6 p-4 rounded-3xl bg-slate-900 border border-amber-400/30 shadow-lg">
                      <div className="flex items-center gap-2 mb-3">
                        <span className="w-2 h-2 rounded-full bg-amber-400 animate-ping" />
                        <span className="text-xs font-bold text-amber-400 uppercase tracking-wider">
                          Featured & Sponsored Placements
                        </span>
                        <span className="text-[10px] text-slate-400">• Verified Supplier Inventory</span>
                      </div>
                      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                        {sponsoredItems.map((sItem) => (
                          <SponsoredListingCard
                            key={sItem.sponsored_listing_id}
                            item={sItem}
                            onInspect={(l) => {
                              setSelectedPart(l as unknown as MarketplacePartListing);
                              setSelectedPartImageIdx(0);
                            }}
                          />
                        ))}
                      </div>
                    </div>
                  )}
                  <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-2 xl:grid-cols-3 gap-5">
                    {parts.map((p) => (
                      <div
                        key={p.id}
                        className={`bg-white rounded-3xl border border-slate-200 overflow-hidden shadow-sm hover:shadow-md transition-all flex flex-col justify-between ${p.stock_quantity === 0 || p.availability === "OUT_OF_STOCK" ? "opacity-85" : ""
                          }`}
                      >
                        <div>
                          {/* Image / Header Banner */}
                          <div className="relative h-44 bg-slate-950 flex items-center justify-center overflow-hidden">
                            {p.primary_image_url ? (
                              <Image
                                src={resolveMediaUrl(p.primary_image_url)}
                                alt={p.name}
                                fill
                                sizes="(max-width: 768px) 100vw, 33vw"
                                className="object-cover"
                                onError={(e) => {
                                  e.currentTarget.style.display = "none";
                                  const fb = e.currentTarget.parentElement?.querySelector(".part-card-fallback");
                                  if (fb) (fb as HTMLElement).style.display = "flex";
                                }}
                              />
                            ) : null}
                            <div
                              className={`part-card-fallback text-center p-4 items-center justify-center flex-col ${p.primary_image_url ? "hidden" : "flex"
                                }`}
                            >
                              <Wrench className="w-12 h-12 text-slate-700 mx-auto mb-1" />
                              <span className="text-[10px] text-slate-500 font-medium">Verified Spare Part</span>
                            </div>

                            <div className="absolute top-3 left-3 flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-slate-900/80 backdrop-blur-md text-[10px] font-bold text-amber-400 border border-amber-500/20">
                              <Tag className="w-3 h-3" />
                              <span>{p.brand}</span>
                            </div>

                            {/* Heart Favourite Button */}
                            {user && (
                              <button
                                type="button"
                                onClick={(e) => handleTogglePartFavourite(e, p.id)}
                                disabled={favouritePartLoading[p.id]}
                                aria-label={
                                  favouritePartIds.has(p.id)
                                    ? `Remove ${p.name} from favourites`
                                    : `Save ${p.name} to favourites`
                                }
                                className={`absolute top-3 right-3 p-2 rounded-full backdrop-blur-md transition-all shadow-md focus:outline-hidden focus:ring-2 focus:ring-amber-400 ${favouritePartIds.has(p.id)
                                  ? "bg-rose-500/95 text-white hover:bg-rose-600 border border-rose-400"
                                  : "bg-slate-900/80 text-slate-300 hover:text-rose-400 hover:bg-slate-900 border border-slate-700/60"
                                  } ${favouritePartLoading[p.id] ? "opacity-60 cursor-not-allowed" : ""}`}
                              >
                                {favouritePartLoading[p.id] ? (
                                  <div className="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin" />
                                ) : (
                                  <Heart
                                    className={`w-3.5 h-3.5 transition-transform ${favouritePartIds.has(p.id) ? "fill-current text-white scale-110" : ""
                                      }`}
                                  />
                                )}
                              </button>
                            )}
                            {(() => {
                              const eff = getEffectivePartPresentmentDisplay(p);
                              return (
                                <div className="absolute bottom-3 right-3 px-2.5 py-1 rounded-xl bg-slate-950/90 text-white font-black text-sm text-right leading-tight">
                                  <div>{eff.headlineTotalFormatted}</div>
                                  <span className="text-[9px] text-amber-400 font-medium block">{eff.headlineSubtext}</span>
                                </div>
                              );
                            })()}
                          </div>

                          <div className="p-5 space-y-3">
                            <div className="flex items-center justify-between gap-2">
                              <div>
                                {p.fitment && renderFitmentBadge(p.fitment)}
                              </div>
                              <div>
                                {p.availability === "OUT_OF_STOCK" || p.stock_quantity === 0 ? (
                                  <span className="px-2 py-0.5 rounded-full bg-rose-50 text-rose-700 text-[10px] font-bold border border-rose-200 flex items-center gap-1">
                                    <X className="w-3 h-3" />
                                    <span>Out of Stock</span>
                                  </span>
                                ) : p.availability === "LOW_STOCK" || p.stock_quantity <= (p.low_stock_threshold ?? 3) ? (
                                  <span className="px-2 py-0.5 rounded-full bg-amber-50 text-amber-700 text-[10px] font-bold border border-amber-200 flex items-center gap-1">
                                    <PackageCheck className="w-3 h-3" />
                                    <span>Low Stock ({p.stock_quantity} left)</span>
                                  </span>
                                ) : (
                                  <span className="px-2 py-0.5 rounded-full bg-emerald-50 text-emerald-700 text-[10px] font-bold border border-emerald-200 flex items-center gap-1">
                                    <CheckCircle2 className="w-3 h-3" />
                                    <span>In Stock ({p.stock_quantity})</span>
                                  </span>
                                )}
                              </div>
                            </div>

                            <div>
                              <h4 className="text-sm font-black text-slate-950 line-clamp-1">{p.name}</h4>
                              <p className="text-[11px] text-slate-500 font-mono mt-0.5">MPN: {p.mpn}</p>
                              {/* Rating & Seller Reputation summary (Task 4) */}
                              <div className="flex items-center justify-between text-xs pt-1.5 border-t border-slate-100">
                                <div className="flex items-center gap-1.5">
                                  {p.rating && p.rating > 0 ? (
                                    <>
                                      <div className="flex items-center text-amber-500">
                                        <Star className="w-3.5 h-3.5 fill-amber-400 text-amber-400" />
                                        <span className="ml-1 font-bold text-slate-900 text-xs">
                                          {Number(p.rating).toFixed(1)}
                                        </span>
                                      </div>
                                      <span className="text-slate-400 text-[11px]">
                                        ({p.review_count ?? 0})
                                      </span>
                                    </>
                                  ) : (
                                    <span className="text-[11px] text-slate-400 font-medium">No reviews yet</span>
                                  )}
                                </div>
                                {p.seller_rating !== undefined && p.seller_rating !== null && Number(p.seller_rating) > 0 && (
                                  <span className="text-[10px] font-semibold text-slate-600 bg-slate-100 px-2 py-0.5 rounded-md border border-slate-200">
                                    Seller: {Number(p.seller_rating).toFixed(1)} ★
                                  </span>
                                )}
                              </div>
                            </div>

                            <div className="p-3 bg-slate-50 rounded-2xl border border-slate-100 text-xs space-y-1">
                              <div className="flex items-center justify-between text-slate-600">
                                <span>Category:</span>
                                <strong className="text-slate-900">{p.category_name || "General"}</strong>
                              </div>
                              <div className="flex items-center justify-between text-slate-600">
                                <span>Condition:</span>
                                <strong className="text-slate-900">{p.condition}</strong>
                              </div>
                              {p.compatible_variants && p.compatible_variants.length > 0 && (
                                <div className="flex items-center justify-between text-slate-600">
                                  <span>Verified Fitments:</span>
                                  <span className="text-emerald-700 font-bold">
                                    {p.compatible_variants.length} Variant(s)
                                  </span>
                                </div>
                              )}
                            </div>

                          {(() => {
                            const eff = getEffectivePartPresentmentDisplay(p);
                            const pTax = eff.base;
                            return (
                              <div className="pt-2 border-t border-slate-100 space-y-1">
                                <div className="flex items-baseline justify-between text-xs text-slate-600">
                                  <span>Part price:</span>
                                  <div className="flex items-baseline gap-1.5">
                                    {!eff.isConvertedPresentment && pTax.compareAtFormatted && (
                                      <span className="text-xs text-slate-400 line-through">
                                        {pTax.compareAtFormatted}
                                      </span>
                                    )}
                                    <span className="font-semibold text-slate-800">
                                      {eff.headlinePriceFormatted}
                                    </span>
                                  </div>
                                  {pTax.isIndianGst && p.hsn_code && (
                                    <div className="text-[10px] text-slate-500 flex items-center justify-between pt-0.5">
                                      <span>HSN {p.hsn_code}</span>
                                      {p.is_tax_verified ? (
                                        <span className="text-emerald-700 font-medium">✓ Statutory Rate</span>
                                      ) : (
                                        <span className="text-amber-700 font-medium">⚠️ Pending Verification</span>
                                      )}
                                    </div>
                                  )}
                                  {pTax.isUkVat && (
                                    <div className="text-[10px] text-slate-500 pt-0.5">
                                      <span>{pTax.taxInfo.summary}</span>
                                    </div>
                                  )}
                                </div>
                                {(eff.isConvertedPresentment ? eff.headlineTaxAmountFormatted : pTax.taxAmountFormatted) !== null && (
                                  <div className="flex items-baseline justify-between text-xs text-slate-600">
                                    <span>{pTax.taxInfo.label} ({pTax.taxInfo.rateLabel}):</span>
                                    <span className="font-semibold text-slate-800">
                                      {eff.isConvertedPresentment ? eff.headlineTaxAmountFormatted : pTax.taxAmountFormatted}
                                    </span>
                                  </div>
                                )}
                                <div className="flex items-baseline justify-between text-sm font-black text-slate-950 pt-0.5 border-t border-dashed border-slate-200">
                                  <span>Total ({eff.headlineSubtext}):</span>
                                  <span className="text-base text-slate-950 font-black">
                                    {eff.headlineTotalFormatted}
                                  </span>
                                </div>
                                {eff.isConvertedPresentment && eff.sourceCurrency && (
                                  <div className="text-[10px] text-slate-500 flex items-center justify-between pt-0.5">
                                    <span>Seller lists in {eff.sourceCurrency} ({eff.sourceTotalFormatted})</span>
                                  </div>
                                )}
                                {pTax.isIndianGst && p.hsn_code && (
                                  <div className="text-[10px] text-slate-500 flex items-center justify-between pt-0.5">
                                    <span>HSN {p.hsn_code}</span>
                                    {p.is_tax_verified ? (
                                      <span className="text-emerald-700 font-medium">✓ Statutory Rate</span>
                                    ) : (
                                      <span className="text-amber-700 font-medium">⚠️ Pending Verification</span>
                                    )}
                                  </div>
                                )}
                                {pTax.isUkVat && (
                                  <div className="text-[10px] text-slate-500 pt-0.5">
                                    <span>{pTax.taxInfo.summary}</span>
                                  </div>
                                )}
                              </div>
                            );
                          })()}
                          </div>
                        </div>

                        <div className="p-5 pt-0 space-y-2">
                          <button
                            onClick={() => handleSelectPart(p)}
                            className="w-full py-2.5 bg-slate-900 hover:bg-slate-800 text-white text-xs font-bold rounded-xl transition-colors flex items-center justify-center gap-1.5"
                          >
                            <Eye className="w-3.5 h-3.5 text-amber-400" />
                            <span>View Specifications & Fitment</span>
                          </button>
                          <button
                            onClick={(e) => handleAddToCart(p, e)}
                            disabled={p.stock_quantity === 0 || p.availability === "OUT_OF_STOCK"}
                            className={`w-full py-2.5 text-xs font-bold rounded-xl transition-all flex items-center justify-center gap-1.5 ${p.stock_quantity === 0 || p.availability === "OUT_OF_STOCK"
                              ? "bg-slate-100 text-slate-400 border border-slate-200 cursor-not-allowed"
                              : cartFeedback?.id === p.id
                                ? cartFeedback.success
                                  ? "bg-emerald-600 text-white shadow-sm"
                                  : "bg-rose-600 text-white shadow-sm"
                                : isItemInCart(p.id)
                                  ? "bg-amber-400 hover:bg-amber-300 text-slate-950 font-black border border-amber-500 shadow-sm"
                                  : "bg-amber-500 hover:bg-amber-400 text-slate-950 shadow-sm"
                              }`}
                          >
                            <ShoppingCart className="w-3.5 h-3.5" />
                            <span>
                              {p.stock_quantity === 0 || p.availability === "OUT_OF_STOCK"
                                ? "Out of Stock · Unavailable to Purchase"
                                : cartFeedback?.id === p.id
                                  ? cartFeedback.success
                                    ? "✓ Added to Basket"
                                    : cartFeedback.message
                                  : isItemInCart(p.id)
                                    ? `In Basket (${getItemQuantity(p.id)}) · Add Another`
                                    : "Add to Basket"}
                            </span>
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>

                  {/* Pagination Controls (Phase 3 Part D) */}
                  <div className="bg-white rounded-2xl border border-slate-200 p-4 flex flex-col sm:flex-row items-center justify-between gap-3 shadow-sm">
                    <div className="text-xs text-slate-500">
                      Page <strong className="text-slate-800">{currentPage}</strong> of{" "}
                      <strong className="text-slate-800">{Math.max(1, Math.ceil(totalCount / pageSize))}</strong> (
                      {totalCount} total listings)
                    </div>

                    <div className="flex items-center gap-1.5">
                      <button
                        disabled={currentPage <= 1}
                        onClick={() => setCurrentPage((prev) => Math.max(1, prev - 1))}
                        className={`px-3 py-1.5 rounded-xl text-xs font-bold transition-all flex items-center gap-1 border ${currentPage <= 1
                          ? "bg-slate-100 text-slate-400 border-slate-200 cursor-not-allowed"
                          : "bg-white hover:bg-slate-50 text-slate-700 border-slate-300 shadow-sm"
                          }`}
                      >
                        <ChevronLeft className="w-3.5 h-3.5" />
                        <span>Previous</span>
                      </button>

                      {/* Page Numbers */}
                      {Array.from({ length: Math.min(5, Math.max(1, Math.ceil(totalCount / pageSize))) }, (_, i) => {
                        const pageNum = i + 1;
                        return (
                          <button
                            key={pageNum}
                            onClick={() => setCurrentPage(pageNum)}
                            className={`w-8 h-8 rounded-xl text-xs font-bold transition-all ${currentPage === pageNum
                              ? "bg-amber-500 text-slate-950 shadow-sm"
                              : "bg-white hover:bg-slate-50 text-slate-700 border border-slate-200"
                              }`}
                          >
                            {pageNum}
                          </button>
                        );
                      })}

                      <button
                        disabled={currentPage >= Math.max(1, Math.ceil(totalCount / pageSize))}
                        onClick={() =>
                          setCurrentPage((prev) =>
                            Math.min(Math.max(1, Math.ceil(totalCount / pageSize)), prev + 1)
                          )
                        }
                        className={`px-3 py-1.5 rounded-xl text-xs font-bold transition-all flex items-center gap-1 border ${currentPage >= Math.max(1, Math.ceil(totalCount / pageSize))
                          ? "bg-slate-100 text-slate-400 border-slate-200 cursor-not-allowed"
                          : "bg-white hover:bg-slate-50 text-slate-700 border-slate-300 shadow-sm"
                          }`}
                      >
                        <span>Next</span>
                        <ChevronRight className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* =========================================================================
          MODAL: VEHICLE DETAIL INSPECTOR
      ========================================================================= */}
      {selectedVehicle && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-3xl max-w-2xl w-full p-6 shadow-2xl max-h-[90vh] overflow-y-auto space-y-5">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div>
                <span className="text-[10px] font-bold text-emerald-600 uppercase tracking-wider bg-emerald-50 px-2 py-0.5 rounded-full border border-emerald-200">
                  Approved Marketplace Vehicle
                </span>
                <h3 className="text-lg font-black text-slate-900 mt-1">{selectedVehicle.title}</h3>
              </div>
              <div className="flex items-center gap-2">
                {user && (
                  <button
                    type="button"
                    onClick={(e) => handleToggleFavourite(e, selectedVehicle.id)}
                    disabled={favouriteLoading[selectedVehicle.id]}
                    aria-label={
                      favouriteVehicleIds.has(selectedVehicle.id)
                        ? `Remove ${selectedVehicle.title} from favourites`
                        : `Save ${selectedVehicle.title} to favourites`
                    }
                    className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold border transition-colors ${favouriteVehicleIds.has(selectedVehicle.id)
                      ? "bg-rose-50 border-rose-200 text-rose-600 hover:bg-rose-100"
                      : "bg-slate-100 border-slate-200 text-slate-700 hover:bg-slate-200"
                      } ${favouriteLoading[selectedVehicle.id] ? "opacity-60 cursor-not-allowed" : ""}`}
                  >
                    {favouriteLoading[selectedVehicle.id] ? (
                      <div className="w-3.5 h-3.5 border-2 border-current border-t-transparent rounded-full animate-spin" />
                    ) : (
                      <Heart
                        className={`w-3.5 h-3.5 ${favouriteVehicleIds.has(selectedVehicle.id) ? "fill-current text-rose-600" : ""
                          }`}
                      />
                    )}
                    <span>
                      {favouriteVehicleIds.has(selectedVehicle.id) ? "Saved in Favourites" : "Save to Favourites"}
                    </span>
                  </button>
                )}
                <button
                  onClick={() => setSelectedVehicle(null)}
                  className="p-1.5 text-slate-400 hover:text-slate-700 rounded-lg hover:bg-slate-100"
                >
                  <X className="w-5 h-5" />
                </button>
              </div>
            </div>

            {(() => {
              const gallery = [selectedVehicle.primary_image_url, ...(selectedVehicle.images || [])]
                .filter((url, idx, arr): url is string => Boolean(url && url.trim()) && arr.indexOf(url) === idx);
              const activeIdx = Math.min(selectedVehicleImageIdx, Math.max(0, gallery.length - 1));
              const activeImage = gallery[activeIdx];

              if (gallery.length === 0) {
                return (
                  <div className="rounded-2xl h-52 bg-slate-950 flex flex-col items-center justify-center text-slate-500">
                    <Car className="w-12 h-12 text-slate-700 mb-2" />
                    <span className="text-xs">No photos provided for this vehicle</span>
                  </div>
                );
              }

              return (
                <div className="space-y-3">
                  <div className="relative rounded-2xl overflow-hidden h-72 bg-slate-950 flex items-center justify-center">
                    <Image
                      key={activeImage}
                      src={resolveMediaUrl(activeImage)}
                      alt={`${selectedVehicle.title} - photo ${activeIdx + 1}`}
                      fill
                      sizes="(max-width: 768px) 100vw, 50vw"
                      className="object-cover"
                      onLoad={(e) => {
                        e.currentTarget.style.display = "block";
                        const fb = e.currentTarget.parentElement?.querySelector(".gallery-vehicle-fallback");
                        if (fb) (fb as HTMLElement).style.display = "none";
                      }}
                      onError={(e) => {
                        e.currentTarget.style.display = "none";
                        const fb = e.currentTarget.parentElement?.querySelector(".gallery-vehicle-fallback");
                        if (fb) (fb as HTMLElement).style.display = "flex";
                      }}
                    />
                    <div className="gallery-vehicle-fallback hidden flex-col items-center justify-center text-slate-500 p-6 text-center">
                      <ImageIcon className="w-12 h-12 text-slate-700 mb-2" />
                      <span className="text-xs font-semibold text-slate-400">Photo could not be loaded</span>
                      <span className="text-[10px] text-slate-600 mt-1 max-w-xs break-all">{activeImage}</span>
                    </div>

                    {gallery.length > 1 && (
                      <>
                        <button
                          type="button"
                          onClick={() => setSelectedVehicleImageIdx((prev) => (prev > 0 ? prev - 1 : gallery.length - 1))}
                          className="absolute left-3 top-1/2 -translate-y-1/2 p-2 rounded-full bg-slate-900/80 hover:bg-slate-900 text-white backdrop-blur-md transition-all shadow-md"
                          aria-label="Previous photo"
                        >
                          <ChevronLeft className="w-4 h-4" />
                        </button>
                        <button
                          type="button"
                          onClick={() => setSelectedVehicleImageIdx((prev) => (prev < gallery.length - 1 ? prev + 1 : 0))}
                          className="absolute right-3 top-1/2 -translate-y-1/2 p-2 rounded-full bg-slate-900/80 hover:bg-slate-900 text-white backdrop-blur-md transition-all shadow-md"
                          aria-label="Next photo"
                        >
                          <ChevronRight className="w-4 h-4" />
                        </button>
                        <div className="absolute bottom-3 right-3 px-2.5 py-1 rounded-lg bg-slate-950/80 backdrop-blur-md text-white text-[10px] font-bold">
                          {activeIdx + 1} / {gallery.length} Photos
                        </div>
                      </>
                    )}
                  </div>

                  {gallery.length > 1 && (
                    <div className="flex items-center gap-2 overflow-x-auto pb-1">
                      {gallery.map((url, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setSelectedVehicleImageIdx(idx)}
                          className={`relative flex-shrink-0 w-16 h-16 rounded-xl overflow-hidden border-2 transition-all ${idx === activeIdx
                            ? "border-amber-400 ring-2 ring-amber-400/40"
                            : "border-slate-200 hover:border-slate-400 opacity-70 hover:opacity-100"
                            }`}
                        >
                          <div className="absolute inset-0 bg-slate-100 flex items-center justify-center">
                            <Car className="w-6 h-6 text-slate-400" />
                          </div>
                          <Image
                            src={resolveMediaUrl(url)}
                            alt={`Thumbnail ${idx + 1}`}
                            fill
                            sizes="64px"
                            className="object-cover"
                            onError={(e) => {
                              (e.target as HTMLElement).style.display = "none";
                            }}
                          />
                          {idx === 0 && (
                            <span className="absolute bottom-0 inset-x-0 bg-slate-900/80 text-[8px] font-bold text-amber-400 text-center py-0.5 z-10">
                              Main
                            </span>
                          )}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })()}

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
              <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                <span className="text-[10px] text-slate-500">Asking Price</span>
                {(() => {
                  const vEff = getEffectiveListingPresentmentDisplay(selectedVehicle);
                  return (
                    <>
                      <p className="font-black text-sm text-slate-950 mt-0.5">
                        {vEff.primaryFormatted}
                      </p>
                      {vEff.isConvertedPresentment && vEff.secondaryOriginNote && (
                        <span className="text-[10px] text-slate-500 block mt-0.5">
                          {vEff.secondaryOriginNote}
                        </span>
                      )}
                    </>
                  );
                })()}
              </div>
              <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                <span className="text-[10px] text-slate-500">Year / Plate</span>
                <p className="font-bold text-slate-900 mt-0.5">{selectedVehicle.year}</p>
              </div>
              <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                <span className="text-[10px] text-slate-500">Mileage</span>
                <p className="font-bold text-slate-900 mt-0.5">
                  {formatBuyerOdometer(
                    selectedVehicle.mileage,
                    selectedVehicle.odometer_unit,
                    selectedVehicle.country
                  )}
                </p>
              </div>
              <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                <span className="text-[10px] text-slate-500">Transmission</span>
                <p className="font-bold text-slate-900 mt-0.5">{selectedVehicle.transmission}</p>
              </div>
            </div>

            {/* Privacy notice for identifiers */}
            <div className="p-3.5 bg-slate-50 rounded-2xl border border-slate-200 text-xs space-y-1.5">
              <div className="flex items-center gap-1.5 font-bold text-slate-800">
                <ShieldCheck className="w-4 h-4 text-emerald-600" />
                <span>Protected Identifiers (Privacy & Security Standard)</span>
              </div>
              <div className="flex flex-wrap gap-4 text-slate-600 text-[11px]">
                <span>Masked VIN: <strong className="font-mono">{selectedVehicle.masked_vin}</strong></span>
                <span>Registration: <strong className="font-mono">{selectedVehicle.masked_registration}</strong></span>
                <span>Location: <strong>{selectedVehicle.location_city || "United Kingdom"}</strong></span>
              </div>
            </div>

            {selectedVehicle.description && (
              <div className="space-y-1 text-xs">
                <h5 className="font-bold text-slate-800">Seller Description</h5>
                <p className="text-slate-600 whitespace-pre-line leading-relaxed bg-slate-50 p-3.5 rounded-2xl border border-slate-100">
                  {selectedVehicle.description}
                </p>
              </div>
            )}

            {/* Seller Information & Authorized Direct Contact */}
            <div className="p-4 bg-slate-900 text-white rounded-2xl space-y-3 shadow-md border border-slate-800">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Building2 className="w-4 h-4 text-amber-400" />
                  <h5 className="font-bold text-sm text-white">Seller Information</h5>
                </div>
                <div className="flex items-center gap-1.5">
                  {selectedVehicle.availability_status === "RESERVED" && (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[10px] font-bold bg-amber-500/20 text-amber-400 border border-amber-500/30">
                      <Clock className="w-3 h-3 text-amber-400" />
                      Reserved
                    </span>
                  )}
                  {selectedVehicle.seller_info?.is_verified ? (
                    <span className="inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-[10px] font-bold bg-emerald-500/20 text-emerald-400 border border-emerald-500/30">
                      <CheckCircle2 className="w-3 h-3 text-emerald-400" />
                      Verified Seller
                    </span>
                  ) : (
                    <span className="text-[10px] text-slate-400 bg-slate-800 px-2 py-0.5 rounded-full border border-slate-700">
                      Standard Seller
                    </span>
                  )}
                </div>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
                <div>
                  <span className="text-[10px] text-slate-400 block">Seller / Dealership Name</span>
                  <span className="font-bold text-slate-100 text-sm">
                    {selectedVehicle.seller_info?.name || selectedVehicle.organisation_name || selectedVehicle.seller_name || "Private Seller"}
                  </span>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 block">Seller Classification</span>
                  <span className="font-medium text-slate-200">
                    {selectedVehicle.seller_info?.seller_type === "DEALERSHIP" ? "Automotive Dealership" : "Individual Seller"}
                  </span>
                </div>
                <div>
                  <span className="text-[10px] text-slate-400 block">Location</span>
                  <span className="font-medium text-slate-200 flex items-center gap-1">
                    <MapPin className="w-3 h-3 text-slate-400" />
                    {selectedVehicle.seller_info?.location_city || selectedVehicle.location_city || "Location available upon enquiry"}
                  </span>
                </div>
              </div>

              {/* Vehicle Communication & Offer Actions */}
              <div className="pt-2 border-t border-slate-800 flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => {
                    const target = selectedVehicle;
                    setSelectedVehicle(null);
                    handleOpenEnquiryModal(target);
                  }}
                  className="flex-1 min-w-[130px] py-2.5 px-3 bg-slate-800 hover:bg-slate-700 text-white rounded-xl text-xs font-bold flex items-center justify-center gap-1.5 transition-colors border border-slate-700"
                >
                  <MessageSquare className="w-3.5 h-3.5 text-amber-400" />
                  <span>Contact Seller</span>
                </button>

                {selectedVehicle.availability_status === "RESERVED" ? (
                  <div className="flex-1 min-w-[140px] py-2.5 px-3 bg-slate-800/80 text-amber-400 rounded-xl text-xs font-bold flex items-center justify-center gap-1.5 border border-amber-500/30">
                    <Clock className="w-3.5 h-3.5" />
                    <span>Reserved</span>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => {
                      const target = selectedVehicle;
                      setSelectedVehicle(null);
                      handleOpenOfferModal(target);
                    }}
                    className="flex-1 min-w-[140px] py-2.5 px-3 bg-amber-500 hover:bg-amber-400 text-slate-950 rounded-xl text-xs font-black flex items-center justify-center gap-1.5 transition-colors shadow-sm"
                  >
                    <Tag className="w-3.5 h-3.5 text-slate-950" />
                    <span>Make an Offer</span>
                  </button>
                )}
              </div>
            </div>

            <div className="pt-2 flex items-center justify-end border-t border-slate-100">
              <button
                onClick={() => setSelectedVehicle(null)}
                className="px-5 py-2.5 bg-slate-900 text-white text-xs font-bold rounded-xl hover:bg-slate-800"
              >
                Close Inspector
              </button>
            </div>
          </div>
        </div>
      )}

      {/* =========================================================================
          MODAL: PART DETAIL INSPECTOR
      ========================================================================= */}
      {selectedPart && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-3xl max-w-2xl w-full p-6 shadow-2xl max-h-[90vh] overflow-y-auto space-y-5">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div>
                <span className="text-[10px] font-bold text-emerald-600 uppercase tracking-wider bg-emerald-50 px-2 py-0.5 rounded-full border border-emerald-200">
                  Confirmed Spare Part
                </span>
                <h3 className="text-lg font-black text-slate-900 mt-1">{selectedPart.name}</h3>
                <p className="text-xs text-slate-500 font-mono">
                  {selectedPart.brand} · MPN: {selectedPart.mpn}
                </p>
              </div>
              <div className="flex items-center gap-2">
                {user && (
                  <button
                    type="button"
                    onClick={(e) => handleTogglePartFavourite(e, selectedPart.id)}
                    disabled={favouritePartLoading[selectedPart.id]}
                    aria-label={
                      favouritePartIds.has(selectedPart.id)
                        ? `Remove ${selectedPart.name} from favourites`
                        : `Save ${selectedPart.name} to favourites`
                    }
                    className={`flex items-center gap-1.5 px-3 py-1.5 rounded-xl text-xs font-bold border transition-colors ${favouritePartIds.has(selectedPart.id)
                      ? "bg-rose-50 border-rose-200 text-rose-600 hover:bg-rose-100"
                      : "bg-slate-100 border-slate-200 text-slate-700 hover:bg-slate-200"
                      } ${favouritePartLoading[selectedPart.id] ? "opacity-60 cursor-not-allowed" : ""}`}
                  >
                    {favouritePartLoading[selectedPart.id] ? (
                      <div className="w-3.5 h-3.5 border-2 border-current border-t-transparent rounded-full animate-spin" />
                    ) : (
                      <Heart
                        className={`w-3.5 h-3.5 ${favouritePartIds.has(selectedPart.id) ? "fill-current text-rose-600" : ""
                          }`}
                      />
                    )}
                    <span>
                      {favouritePartIds.has(selectedPart.id) ? "Saved in Favourites" : "Save to Favourites"}
                    </span>
                  </button>
                )}
                <button
                  onClick={() => setSelectedPart(null)}
                  className="p-1.5 text-slate-400 hover:text-slate-700 rounded-lg hover:bg-slate-100"
                >
                  <X className="w-5 h-5" />
                </button>
              </div>
            </div>

            {/* Multi-image gallery for spare part */}
            {(() => {
              const gallery = [selectedPart.primary_image_url, ...(selectedPart.images || [])]
                .filter((url, idx, arr): url is string => Boolean(url && url.trim()) && arr.indexOf(url) === idx);
              const activeIdx = Math.min(selectedPartImageIdx, Math.max(0, gallery.length - 1));
              const activeImage = gallery[activeIdx];

              if (gallery.length === 0) {
                return (
                  <div className="rounded-2xl h-48 bg-slate-950 flex flex-col items-center justify-center text-slate-500">
                    <Wrench className="w-12 h-12 text-slate-700 mb-2" />
                    <span className="text-xs">No photos provided for this spare part</span>
                  </div>
                );
              }

              return (
                <div className="space-y-3">
                  <div className="relative rounded-2xl overflow-hidden h-64 bg-slate-950 flex items-center justify-center">
                    <Image
                      key={activeImage}
                      src={resolveMediaUrl(activeImage)}
                      alt={`${selectedPart.name} - photo ${activeIdx + 1}`}
                      fill
                      sizes="(max-width: 768px) 100vw, 50vw"
                      className="object-cover"
                      onLoad={(e) => {
                        e.currentTarget.style.display = "block";
                        const fb = e.currentTarget.parentElement?.querySelector(".gallery-part-fallback");
                        if (fb) (fb as HTMLElement).style.display = "none";
                      }}
                      onError={(e) => {
                        e.currentTarget.style.display = "none";
                        const fb = e.currentTarget.parentElement?.querySelector(".gallery-part-fallback");
                        if (fb) (fb as HTMLElement).style.display = "flex";
                      }}
                    />
                    <div className="gallery-part-fallback hidden flex-col items-center justify-center text-slate-500 p-6 text-center">
                      <ImageIcon className="w-12 h-12 text-slate-700 mb-2" />
                      <span className="text-xs font-semibold text-slate-400">Photo could not be loaded</span>
                      <span className="text-[10px] text-slate-600 mt-1 max-w-xs break-all">{activeImage}</span>
                    </div>

                    {gallery.length > 1 && (
                      <>
                        <button
                          type="button"
                          onClick={() => setSelectedPartImageIdx((prev) => (prev > 0 ? prev - 1 : gallery.length - 1))}
                          className="absolute left-3 top-1/2 -translate-y-1/2 p-2 rounded-full bg-slate-900/80 hover:bg-slate-900 text-white backdrop-blur-md transition-all shadow-md"
                          aria-label="Previous photo"
                        >
                          <ChevronLeft className="w-4 h-4" />
                        </button>
                        <button
                          type="button"
                          onClick={() => setSelectedPartImageIdx((prev) => (prev < gallery.length - 1 ? prev + 1 : 0))}
                          className="absolute right-3 top-1/2 -translate-y-1/2 p-2 rounded-full bg-slate-900/80 hover:bg-slate-900 text-white backdrop-blur-md transition-all shadow-md"
                          aria-label="Next photo"
                        >
                          <ChevronRight className="w-4 h-4" />
                        </button>
                        <div className="absolute bottom-3 right-3 px-2.5 py-1 rounded-lg bg-slate-950/80 backdrop-blur-md text-white text-[10px] font-bold">
                          {activeIdx + 1} / {gallery.length} Photos
                        </div>
                      </>
                    )}
                  </div>

                  {gallery.length > 1 && (
                    <div className="flex items-center gap-2 overflow-x-auto pb-1">
                      {gallery.map((url, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setSelectedPartImageIdx(idx)}
                          className={`relative flex-shrink-0 w-16 h-16 rounded-xl overflow-hidden border-2 transition-all ${idx === activeIdx
                            ? "border-amber-400 ring-2 ring-amber-400/40"
                            : "border-slate-200 hover:border-slate-400 opacity-70 hover:opacity-100"
                            }`}
                        >
                          <div className="absolute inset-0 bg-slate-100 flex items-center justify-center">
                            <Wrench className="w-5 h-5 text-slate-400" />
                          </div>
                          <Image
                            src={resolveMediaUrl(url)}
                            alt={`Thumbnail ${idx + 1}`}
                            fill
                            sizes="64px"
                            className="object-cover"
                            onError={(e) => {
                              (e.target as HTMLElement).style.display = "none";
                            }}
                          />
                          {idx === 0 && (
                            <span className="absolute bottom-0 inset-x-0 bg-slate-900/80 text-[8px] font-bold text-amber-400 text-center py-0.5 z-10">
                              Main
                            </span>
                          )}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })()}

            {(() => {
              const sEff = getEffectivePartPresentmentDisplay(selectedPart);
              const sTax = sEff.base;
              return (
                <>
                  {sEff.isConvertedPresentment && sEff.sourceCurrency && (
                    <div className="p-3 bg-amber-50 border border-amber-200 rounded-xl flex flex-wrap items-center justify-between gap-2 text-xs text-amber-950">
                      <span className="font-bold">
                        Showing local market price ({sEff.headlineCurrency}):{" "}
                        <span className="text-sm font-black">{sEff.headlineTotalFormatted}</span>
                      </span>
                      <span className="text-[11px] text-amber-800">
                        Seller lists in {sEff.sourceCurrency}: {sEff.sourceTotalFormatted} • Indicative conversion — final total &amp; tax verified at delivery
                      </span>
                    </div>
                  )}
                  <div className="grid grid-cols-3 gap-3 text-xs">
                    <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                      <span className="text-[10px] text-slate-500">
                        Part Price ({sTax.hasBackendTax ? `excl. ${sTax.taxInfo.label}` : "Base"})
                      </span>
                      <div className="flex items-baseline gap-1.5 mt-0.5">
                        {!sEff.isConvertedPresentment && sTax.compareAtFormatted && (
                          <span className="text-xs text-slate-400 line-through">
                            {sTax.compareAtFormatted}
                          </span>
                        )}
                        <p className="font-black text-base text-slate-950">
                          {sEff.headlinePriceFormatted}
                        </p>
                      </div>
                      {sEff.isConvertedPresentment && sEff.sourceCurrency && (
                        <span className="text-[10px] text-slate-500 block mt-0.5">
                          Lists at {sEff.sourceBaseFormatted}
                        </span>
                      )}
                    </div>
                    <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                      <span className="text-[10px] text-slate-500">Stock Availability</span>
                      <p
                        className={`font-bold mt-0.5 ${selectedPart.stock_quantity === 0 || selectedPart.availability === "OUT_OF_STOCK"
                          ? "text-rose-600"
                          : selectedPart.stock_quantity <= (selectedPart.low_stock_threshold ?? 3)
                            ? "text-amber-600"
                            : "text-emerald-700"
                          }`}
                      >
                        {selectedPart.stock_quantity === 0 || selectedPart.availability === "OUT_OF_STOCK"
                          ? "Out of Stock (Unavailable)"
                          : `${selectedPart.stock_quantity} Units Available`}
                      </p>
                    </div>
                    <div className="p-3 bg-slate-50 rounded-xl border border-slate-100">
                      <span className="text-[10px] text-slate-500">Condition</span>
                      <p className="font-bold text-slate-900 mt-0.5">{selectedPart.condition}</p>
                    </div>
                  </div>

                  {/* Statutory Tax Breakdown Panel */}
                  <div className="p-4 bg-gradient-to-br from-slate-900 to-slate-950 text-white rounded-2xl border border-slate-800 space-y-3 shadow-lg">
                    <div className="flex items-center justify-between flex-wrap gap-2">
                      <div className="flex items-center gap-2">
                        <span className="px-2 py-0.5 rounded-full bg-amber-500/20 text-amber-400 text-[10px] font-bold border border-amber-500/30">
                          {sTax.isUkVat
                            ? "UK VAT Breakdown (HMRC VATA 1994)"
                            : sTax.isIndianGst
                              ? "GST Tax Breakdown (Indian CBIC Standard)"
                              : "Tax Breakdown"}
                        </span>
                        {sTax.isIndianGst && selectedPart.hsn_code && (
                          <span className="text-[11px] text-slate-300 font-mono">
                            HSN: <strong className="text-white">{selectedPart.hsn_code}</strong>
                          </span>
                        )}
                      </div>
                      {sTax.isIndianGst && (
                        selectedPart.is_tax_verified ? (
                          <span className="inline-flex items-center gap-1 text-[10px] font-bold text-emerald-400 bg-emerald-950/60 px-2 py-0.5 rounded-full border border-emerald-500/30">
                            <CheckCircle2 className="w-3 h-3" />
                            Statutory Rate Verified
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-[10px] font-bold text-amber-400 bg-amber-950/60 px-2 py-0.5 rounded-full border border-amber-500/30">
                            <AlertTriangle className="w-3 h-3" />
                            Pending Tax Verification
                          </span>
                        )
                      )}
                      {sTax.isUkVat && (
                        <span className="text-[10px] text-slate-300 font-medium">
                          {sTax.taxInfo.summary}
                        </span>
                      )}
                    </div>

                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-1">
                      <div className="p-3 bg-slate-800/60 rounded-xl border border-slate-700/50">
                        <span className="text-[10px] text-slate-400 block">
                          Part Price (before {sTax.taxInfo.label})
                        </span>
                        <span className="text-base font-bold text-slate-100 font-mono">
                          {sEff.headlinePriceFormatted}
                        </span>
                      </div>
                      <div className="p-3 bg-slate-800/60 rounded-xl border border-slate-700/50">
                        <span className="text-[10px] text-slate-400 block">
                          Applicable {sTax.taxInfo.label} ({sTax.taxInfo.rateLabel})
                        </span>
                        <span className="text-base font-bold text-amber-400 font-mono">
                          {(sEff.isConvertedPresentment ? sEff.headlineTaxAmountFormatted : sTax.taxAmountFormatted) ?? "Calculated at checkout"}
                        </span>
                      </div>
                      <div className="p-3 bg-amber-500/10 rounded-xl border border-amber-500/30">
                        <span className="text-[10px] text-amber-300 block font-medium">
                          Total ({sEff.headlineSubtext})
                        </span>
                        <span className="text-lg font-black text-amber-400 font-mono">
                          {sEff.headlineTotalFormatted}
                        </span>
                      </div>
                    </div>

                    {sTax.isIndianGst && selectedPart.tax_breakdown && (
                      <div className="pt-2 border-t border-slate-800/80 flex flex-wrap items-center justify-between text-[11px] text-slate-400">
                        <div className="flex items-center gap-3">
                          <span>CGST: <strong className="text-slate-200">{sTax.cgstFormatted}</strong></span>
                          <span>SGST: <strong className="text-slate-200">{sTax.sgstFormatted}</strong></span>
                          <span>IGST: <strong className="text-slate-200">{sTax.igstFormatted}</strong></span>
                        </div>
                        <span className="text-[10px] text-slate-500 italic">
                          {selectedPart.tax_breakdown.is_interstate ? "Inter-state supply (IGST)" : "Intra-state supply (CGST + SGST)"}
                        </span>
                      </div>
                    )}
                  </div>
                </>
              );
            })()}

            {/* Buyer Vehicle Fitment Verification (Phase 3 Part C) */}
            {selectedGarageVehicle && (
              <div className="p-4 bg-slate-50 rounded-2xl border border-slate-200 space-y-2 text-xs">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <Car className="w-4 h-4 text-amber-600" />
                    <span className="font-bold text-slate-900">
                      Evaluated for: {selectedGarageVehicle.year} {selectedGarageVehicle.make} {selectedGarageVehicle.model} {selectedGarageVehicle.trim || ""}
                      {selectedGarageVehicle.registration_plate ? ` (${selectedGarageVehicle.registration_plate})` : ""}
                    </span>
                  </div>
                  {renderFitmentBadge(selectedPart.fitment)}
                </div>

                {isVehicleUnlinked ? (
                  <div className="p-2.5 bg-amber-50 border border-amber-200 rounded-xl text-amber-900 flex items-center gap-2">
                    <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0" />
                    <span>Link this vehicle to the catalogue to check fitment</span>
                  </div>
                ) : (
                  selectedPart.fitment?.qualifications && selectedPart.fitment.qualifications !== "none" && (
                    <div className="p-2.5 bg-amber-50/70 border border-amber-200 rounded-xl text-[11px] text-amber-900">
                      <span className="font-bold block mb-0.5">Fitment Conditions / Catalogue Notes:</span>
                      <span>{selectedPart.fitment.qualifications}</span>
                    </div>
                  )
                )}
              </div>
            )}

            {selectedPart.oem_numbers && selectedPart.oem_numbers.length > 0 && (
              <div className="space-y-1 text-xs">
                <h5 className="font-bold text-slate-800">OEM Cross-Reference Numbers</h5>
                <div className="flex flex-wrap gap-2">
                  {selectedPart.oem_numbers.map((oem, idx) => (
                    <span
                      key={idx}
                      className="px-2.5 py-1 bg-slate-100 text-slate-700 font-mono text-[11px] rounded-lg border border-slate-200"
                    >
                      {oem}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* Other Offers Section (Phase 3 Part B) */}
            {selectedPart.catalogue_part && (
              <div className="space-y-2 text-xs">
                <div className="flex items-center justify-between">
                  <h5 className="font-bold text-slate-800 flex items-center gap-1.5">
                    <Tag className="w-4 h-4 text-amber-500" />
                    <span>Other Offers for this Part</span>
                  </h5>
                  {offersLoading && (
                    <span className="text-[10px] text-slate-400">Checking catalogue offers...</span>
                  )}
                </div>

                {offersLoading ? (
                  <div className="p-4 text-center text-slate-400 text-xs">
                    Loading competitive seller offers...
                  </div>
                ) : catalogueOffers.filter((o) => o.id !== selectedPart.id).length === 0 ? (
                  <div className="p-3 bg-slate-50 rounded-2xl border border-slate-100 text-slate-500 text-[11px] italic">
                    No other verified seller offers currently available for this catalogue part.
                  </div>
                ) : (
                  <div className="space-y-2">
                    {catalogueOffers
                      .filter((o) => o.id !== selectedPart.id)
                      .map((offer) => (
                        <div
                          key={offer.id}
                          className="p-3 bg-slate-50 hover:bg-slate-100/80 rounded-2xl border border-slate-200 flex flex-col sm:flex-row sm:items-center justify-between gap-3 transition-colors"
                        >
                          <div className="space-y-0.5">
                            <div className="flex items-center gap-2">
                              <span className="font-bold text-slate-900 text-xs">
                                {offer.organisation_name || offer.seller_name}
                              </span>
                              <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-slate-200 text-slate-700">
                                {offer.condition}
                              </span>
                              {offer.availability === "OUT_OF_STOCK" || offer.stock_quantity === 0 ? (
                                <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-rose-50 text-rose-700 border border-rose-200">
                                  Out of Stock (Unavailable)
                                </span>
                              ) : (
                                <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-emerald-50 text-emerald-700 border border-emerald-200">
                                  In Stock
                                </span>
                              )}
                            </div>
                            <p className="text-[11px] text-slate-500">
                              Seller: {offer.seller_name} {offer.organisation_name ? `(${offer.organisation_name})` : ""}
                            </p>
                          </div>

                          {(() => {
                            const oEff = getEffectivePartPresentmentDisplay(offer);
                            const oTax = getPartTaxDisplay(offer);
                            return (
                              <div className="text-right flex sm:flex-col items-center sm:items-end justify-between sm:justify-center">
                                <div className="flex flex-col items-end">
                                  <div className="flex items-baseline gap-1.5">
                                    {!oEff.isConvertedPresentment && oTax.compareAtFormatted && (
                                      <span className="text-xs text-slate-400 line-through font-mono">
                                        {oTax.compareAtFormatted}
                                      </span>
                                    )}
                                    <span className="text-sm font-black text-slate-950 font-mono">
                                      {oEff.headlinePriceFormatted}
                                    </span>
                                  </div>
                                  {(oEff.isConvertedPresentment ? oEff.headlineTaxAmountFormatted : oTax.taxAmountFormatted) !== null && (
                                    <span className="text-[10px] text-slate-500 font-mono">
                                      + {oTax.taxInfo.rateLabel} {oTax.taxInfo.label} = {oEff.headlineTotalFormatted}
                                    </span>
                                  )}
                                  {oEff.isConvertedPresentment && oEff.sourceCurrency && (
                                    <span className="text-[10px] text-slate-400 font-mono">
                                      Lists in {oEff.sourceCurrency} ({oEff.sourceTotalFormatted})
                                    </span>
                                  )}
                                </div>
                                {offer.availability === "OUT_OF_STOCK" || offer.stock_quantity === 0 ? (
                                  <span className="text-[10px] text-rose-600 font-bold mt-0.5">
                                    Unavailable
                                  </span>
                                ) : (
                                  <button
                                    type="button"
                                    onClick={(e) => handleAddOfferToCart(offer, e)}
                                    className="mt-1 px-3 py-1 bg-amber-500 hover:bg-amber-400 text-slate-950 font-bold text-[11px] rounded-lg transition-colors flex items-center gap-1 shadow-2xs"
                                  >
                                    <ShoppingCart className="w-3 h-3" />
                                    <span>
                                      {cartFeedback?.id === offer.id
                                        ? cartFeedback.success
                                          ? "✓ Added"
                                          : cartFeedback.message
                                        : isItemInCart(offer.id)
                                          ? `In Basket (${getItemQuantity(offer.id)})`
                                          : "Add Offer"}
                                    </span>
                                  </button>
                                )}
                              </div>
                            );
                          })()}
                        </div>
                      ))}
                  </div>
                )}
              </div>
            )}

            {/* Fitment Evidence Confirmation */}
            <div className="space-y-2 text-xs">
              <h5 className="font-bold text-slate-800 flex items-center gap-1.5">
                <PackageCheck className="w-4 h-4 text-emerald-600" />
                <span>Verified Vehicle Compatibility</span>
              </h5>
              {selectedPart.compatible_variants && selectedPart.compatible_variants.length > 0 ? (
                <div className="p-3 bg-emerald-50/50 rounded-2xl border border-emerald-100 space-y-1.5">
                  {selectedPart.compatible_variants.map((v) => (
                    <div
                      key={v.id}
                      className="flex items-center justify-between text-[11px] text-slate-700"
                    >
                      <span>
                        {v.year} {v.make_name} {v.model_name} {v.name} ({v.engine_code || v.fuel_type})
                      </span>
                      <span className="font-bold text-emerald-700">Confirmed Fit</span>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-slate-500 text-[11px] italic">
                  Universal application or manual fitment verification required.
                </p>
              )}
            </div>

            {selectedPart.description && (
              <div className="space-y-1 text-xs">
                <h5 className="font-bold text-slate-800">Technical Description</h5>
                <p className="text-slate-600 leading-relaxed bg-slate-50 p-3.5 rounded-2xl border border-slate-100">
                  {selectedPart.description}
                </p>
              </div>
            )}

            {/* Seller Reputation & Performance Card (Task 4) */}
            <div className="p-4 bg-slate-50 rounded-2xl border border-slate-200 space-y-3">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <div className="w-8 h-8 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-center justify-center text-amber-600 font-bold text-xs">
                    ★
                  </div>
                  <div>
                    <h5 className="font-bold text-slate-900 text-xs">Seller Reputation & Performance</h5>
                    <p className="text-[11px] text-slate-500">
                      Sold by <span className="font-semibold text-slate-800">{sellerReputation?.seller_name || selectedPart.seller_name || "Verified Merchant"}</span>
                    </p>
                  </div>
                </div>
                {sellerReputation && (
                  <div className="flex items-center gap-1.5 bg-amber-50 border border-amber-200 px-2.5 py-1 rounded-xl">
                    <Star className="w-4 h-4 fill-amber-400 text-amber-400" />
                    <span className="text-xs font-black text-amber-900">
                      {Number(sellerReputation.average_rating || 0).toFixed(1)} / 5.0
                    </span>
                  </div>
                )}
              </div>

              {sellerReputationLoading ? (
                <div className="py-2 text-center text-xs text-slate-400">Loading seller metrics...</div>
              ) : sellerReputation ? (
                <div className="grid grid-cols-3 gap-2 pt-2 border-t border-slate-200/60 text-center">
                  <div className="p-2 bg-white rounded-xl border border-slate-100">
                    <div className="text-[10px] text-slate-500">Reviews</div>
                    <div className="text-xs font-bold text-slate-900">{sellerReputation.review_count}</div>
                  </div>
                  <div className="p-2 bg-white rounded-xl border border-slate-100">
                    <div className="text-[10px] text-slate-500">Positive Feedback</div>
                    <div className="text-xs font-bold text-emerald-600">{sellerReputation.positive_feedback_rate}%</div>
                  </div>
                  <div className="p-2 bg-white rounded-xl border border-slate-100">
                    <div className="text-[10px] text-slate-500">Response Rate</div>
                    <div className="text-xs font-bold text-slate-900">{sellerReputation.response_rate}%</div>
                  </div>
                </div>
              ) : (
                <div className="text-[11px] text-slate-500 italic">Seller has no public ratings yet.</div>
              )}
            </div>

            {/* Product Ratings & Verified Purchaser Reviews (Task 4) */}
            <div className="space-y-3 pt-2 border-t border-slate-200">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <h5 className="font-bold text-slate-900 text-sm">Customer Reviews & Ratings</h5>
                  {partRatingSummary && partRatingSummary.review_count > 0 && (
                    <span className="text-xs text-slate-500 font-medium">
                      ({partRatingSummary.review_count} {partRatingSummary.review_count === 1 ? "review" : "reviews"})
                    </span>
                  )}
                </div>
                {partRatingSummary && partRatingSummary.review_count > 0 && (
                  <div className="flex items-center gap-1.5">
                    <div className="flex items-center">
                      {[1, 2, 3, 4, 5].map((star) => (
                        <Star
                          key={star}
                          className={`w-3.5 h-3.5 ${star <= Math.round(partRatingSummary.average_rating)
                            ? "fill-amber-400 text-amber-400"
                            : "text-slate-300"
                            }`}
                        />
                      ))}
                    </div>
                    <span className="text-xs font-black text-slate-800">
                      {Number(partRatingSummary.average_rating).toFixed(1)} out of 5
                    </span>
                  </div>
                )}
              </div>

              {/* Rating Breakdown & Filter Bars */}
              {partRatingSummary && partRatingSummary.review_count > 0 && (
                <div className="p-3 bg-slate-50 rounded-2xl border border-slate-100 space-y-1.5">
                  <div className="flex items-center justify-between text-[11px] text-slate-500 pb-1">
                    <span>Rating Breakdown</span>
                    {partReviewRatingFilter && (
                      <button
                        onClick={() => handleRatingFilterChange(null)}
                        className="text-amber-600 hover:text-amber-700 font-bold underline"
                      >
                        Clear Filter (Show All)
                      </button>
                    )}
                  </div>
                  {[5, 4, 3, 2, 1].map((star) => {
                    const count = partRatingSummary.distribution?.[star as 1 | 2 | 3 | 4 | 5] || 0;
                    const pct =
                      partRatingSummary.review_count > 0
                        ? Math.round((count / partRatingSummary.review_count) * 100)
                        : 0;
                    const isSelected = partReviewRatingFilter === star;

                    return (
                      <button
                        key={star}
                        type="button"
                        onClick={() => handleRatingFilterChange(isSelected ? null : star)}
                        className={`w-full flex items-center gap-2 text-xs py-0.5 px-1.5 rounded-lg transition-colors text-left ${isSelected ? "bg-amber-100/80 font-bold" : "hover:bg-slate-100"
                          }`}
                      >
                        <span className="w-12 text-[11px] text-slate-600 font-medium flex items-center gap-1">
                          {star} <Star className="w-2.5 h-2.5 fill-amber-400 text-amber-400 inline" />
                        </span>
                        <div className="flex-1 h-2 bg-slate-200 rounded-full overflow-hidden">
                          <div
                            className="h-full bg-amber-400 rounded-full transition-all duration-300"
                            style={{ width: `${pct}%` }}
                          />
                        </div>
                        <span className="w-10 text-[10px] text-slate-500 text-right">
                          {count} ({pct}%)
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}

              {/* Reviews List */}
              <div className="space-y-3 pt-1">
                {partReviewsLoading ? (
                  <div className="py-6 text-center text-xs text-slate-400">Loading customer reviews...</div>
                ) : partReviews.length === 0 ? (
                  <div className="p-4 bg-slate-50 rounded-2xl border border-slate-100 text-center space-y-1">
                    <p className="text-xs font-semibold text-slate-700">No customer reviews yet</p>
                    <p className="text-[11px] text-slate-500">
                      {partReviewRatingFilter
                        ? `No ${partReviewRatingFilter}-star reviews found. Try viewing all reviews.`
                        : "Only eligible verified purchasers can submit reviews after completing their order."}
                    </p>
                  </div>
                ) : (
                  partReviews.map((review) => (
                    <div
                      key={review.id}
                      className="p-3.5 bg-white rounded-2xl border border-slate-200/80 space-y-2 shadow-xs"
                    >
                      {/* Review Header */}
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="flex items-center gap-2">
                            <span className="text-xs font-bold text-slate-900">
                              {review.user_full_name || "Verified Buyer"}
                            </span>
                            {review.is_verified_purchase && (
                              <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-emerald-100 text-emerald-800 border border-emerald-200">
                                <CheckCircle2 className="w-2.5 h-2.5 text-emerald-600" />
                                <span>Verified Purchase</span>
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2 mt-1">
                            <div className="flex items-center text-amber-400">
                              {[1, 2, 3, 4, 5].map((s) => (
                                <Star
                                  key={s}
                                  className={`w-3 h-3 ${s <= review.rating ? "fill-amber-400 text-amber-400" : "text-slate-300"
                                    }`}
                                />
                              ))}
                            </div>
                            <span className="text-[11px] text-slate-400">
                              {new Date(review.created_at).toLocaleDateString()}
                            </span>
                          </div>
                        </div>

                        {/* Report Button */}
                        <button
                          type="button"
                          onClick={() => handleOpenReportModal(review)}
                          title="Report inappropriate review"
                          className="text-slate-400 hover:text-rose-600 transition-colors p-1"
                        >
                          <Flag className="w-3.5 h-3.5" />
                        </button>
                      </div>

                      {/* Headline & Comment */}
                      {review.headline && (
                        <h6 className="text-xs font-bold text-slate-900">{review.headline}</h6>
                      )}
                      <p className="text-xs text-slate-600 leading-relaxed whitespace-pre-line">
                        {review.comment}
                      </p>

                      {/* Merchant / Seller Reply */}
                      {review.seller_reply && (
                        <div className="mt-2 p-2.5 bg-slate-50 rounded-xl border border-slate-200/60 text-xs space-y-1">
                          <div className="flex items-center justify-between text-[11px]">
                            <span className="font-bold text-slate-800 flex items-center gap-1">
                              <span className="w-1.5 h-1.5 rounded-full bg-amber-500" />
                              Response from Seller ({review.seller_name || "Merchant"}):
                            </span>
                            {review.seller_reply_at && (
                              <span className="text-slate-400 text-[10px]">
                                {new Date(review.seller_reply_at).toLocaleDateString()}
                              </span>
                            )}
                          </div>
                          <p className="text-slate-600 italic text-[11px]">{review.seller_reply}</p>
                        </div>
                      )}

                      {/* Helpful Voting */}
                      <div className="pt-1.5 flex items-center justify-between text-[11px] text-slate-500 border-t border-slate-100">
                        <span>Was this review helpful?</span>
                        <button
                          type="button"
                          disabled={votingHelpfulId === review.id}
                          onClick={() => handleVoteHelpful(review.id)}
                          className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-lg text-xs font-semibold transition-colors ${review.has_voted_helpful
                            ? "bg-amber-100 text-amber-900 border border-amber-300"
                            : "bg-slate-100 text-slate-700 hover:bg-slate-200"
                            }`}
                        >
                          <ThumbsUp
                            className={`w-3 h-3 ${review.has_voted_helpful ? "fill-amber-600 text-amber-600" : ""
                              }`}
                          />
                          <span>{review.helpful_count || 0}</span>
                        </button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>

            <div className="pt-2 flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={() => handleAddToCart(selectedPart)}
                disabled={selectedPart.stock_quantity === 0 || selectedPart.availability === "OUT_OF_STOCK"}
                className={`px-5 py-2.5 text-xs font-bold rounded-xl transition-all flex items-center gap-1.5 ${selectedPart.stock_quantity === 0 || selectedPart.availability === "OUT_OF_STOCK"
                  ? "bg-slate-100 text-slate-400 border border-slate-200 cursor-not-allowed"
                  : cartFeedback?.id === selectedPart.id
                    ? "bg-emerald-600 text-white shadow-sm"
                    : isItemInCart(selectedPart.id)
                      ? "bg-amber-400 hover:bg-amber-300 text-slate-950 font-black border border-amber-500 shadow-sm"
                      : "bg-amber-500 hover:bg-amber-400 text-slate-950 shadow-sm"
                  }`}
              >
                <ShoppingCart className="w-3.5 h-3.5" />
                <span>
                  {selectedPart.stock_quantity === 0 || selectedPart.availability === "OUT_OF_STOCK"
                    ? "Out of Stock · Unavailable"
                    : cartFeedback?.id === selectedPart.id
                      ? "✓ Added to Basket"
                      : isItemInCart(selectedPart.id)
                        ? `In Basket (${getItemQuantity(selectedPart.id)}) · Add Another`
                        : "Add to Basket"}
                </span>
              </button>
              <button
                onClick={() => setSelectedPart(null)}
                className="px-5 py-2.5 bg-slate-900 text-white text-xs font-bold rounded-xl hover:bg-slate-800"
              >
                Close Inspector
              </button>
            </div>
          </div>
        </div>
      )}

      {/* =========================================================================
          MODAL: COMMUNITY REVIEW REPORTING (Task 4)
      ========================================================================= */}
      {reportingReview && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-3xl max-w-md w-full p-6 shadow-2xl space-y-4">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div className="flex items-center gap-2">
                <div className="w-8 h-8 rounded-xl bg-rose-50 border border-rose-200 flex items-center justify-center text-rose-600">
                  <Flag className="w-4 h-4" />
                </div>
                <div>
                  <h3 className="text-base font-black text-slate-900">Report Review</h3>
                  <p className="text-xs text-slate-500">Flag policy violations for moderation</p>
                </div>
              </div>
              <button
                onClick={() => setReportingReview(null)}
                className="text-slate-400 hover:text-slate-600"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {reportSuccess ? (
              <div className="p-4 bg-emerald-50 text-emerald-800 rounded-2xl text-xs font-semibold border border-emerald-200 text-center">
                {reportSuccess}
              </div>
            ) : (
              <form onSubmit={handleSubmitReport} className="space-y-4 text-xs">
                {reportError && (
                  <div className="p-3 bg-rose-50 text-rose-800 rounded-xl border border-rose-200">
                    {reportError}
                  </div>
                )}

                <div className="space-y-1">
                  <label className="font-bold text-slate-700">Reason for Reporting</label>
                  <select
                    value={reportReason}
                    onChange={(e) => setReportReason(e.target.value as ReviewReportReason)}
                    className="w-full p-2.5 rounded-xl border border-slate-200 bg-white text-xs font-medium focus:ring-2 focus:ring-amber-500 focus:outline-none"
                  >
                    <option value="SPAM">Spam or Advertising</option>
                    <option value="OFFENSIVE">Offensive, Abusive, or Hate Speech</option>
                    <option value="MISLEADING">Misleading or False Information</option>
                    <option value="INAPPROPRIATE">Inappropriate Content</option>
                    <option value="OTHER">Other Issue</option>
                  </select>
                </div>

                <div className="space-y-1">
                  <label className="font-bold text-slate-700">Additional Details</label>
                  <textarea
                    rows={3}
                    value={reportDetails}
                    onChange={(e) => setReportDetails(e.target.value)}
                    placeholder="Explain why this review violates platform community guidelines..."
                    className="w-full p-2.5 rounded-xl border border-slate-200 bg-white text-xs placeholder:text-slate-400 focus:ring-2 focus:ring-amber-500 focus:outline-none"
                  />
                </div>

                <div className="flex items-center justify-end gap-2 pt-2">
                  <button
                    type="button"
                    onClick={() => setReportingReview(null)}
                    className="px-4 py-2 bg-slate-100 hover:bg-slate-200 text-slate-700 font-bold rounded-xl transition-colors"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={reportSubmitting}
                    className="px-4 py-2 bg-rose-600 hover:bg-rose-500 text-white font-bold rounded-xl transition-colors flex items-center gap-1.5"
                  >
                    <Flag className="w-3.5 h-3.5" />
                    <span>{reportSubmitting ? "Submitting..." : "Submit Report"}</span>
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}

      {/* =========================================================================
          MODAL: DIRECT BUYER-SELLER VEHICLE ENQUIRY
      ========================================================================= */}
      {enquiryVehicle && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-3xl max-w-lg w-full p-6 shadow-2xl max-h-[90vh] overflow-y-auto space-y-4">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div className="flex items-center gap-2">
                <div className="w-8 h-8 rounded-xl bg-amber-50 border border-amber-200 flex items-center justify-center text-amber-600">
                  <MessageSquare className="w-4 h-4" />
                </div>
                <div>
                  <h3 className="text-base font-black text-slate-900">Contact Seller</h3>
                  <p className="text-xs text-slate-500">Direct Vehicle Purchase Enquiry</p>
                </div>
              </div>
              <button
                onClick={() => setEnquiryVehicle(null)}
                className="p-1.5 text-slate-400 hover:text-slate-700 rounded-lg hover:bg-slate-100"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Vehicle Summary Card */}
            <div className="p-3 bg-slate-50 rounded-2xl border border-slate-200 flex items-center gap-3">
              <div className="w-14 h-14 rounded-xl bg-slate-200 overflow-hidden relative flex-shrink-0 border border-slate-200 flex items-center justify-center">
                <Car className="w-6 h-6 text-slate-400" />
                {Boolean(enquiryVehicle.primary_image_url) && (
                  <Image
                    src={resolveMediaUrl(enquiryVehicle.primary_image_url)}
                    alt={enquiryVehicle.title}
                    fill
                    sizes="56px"
                    className="object-cover"
                    onError={(e) => {
                      (e.target as HTMLElement).style.display = "none";
                    }}
                  />
                )}
              </div>
              <div className="min-w-0 flex-1">
                <h4 className="text-xs font-black text-slate-900 truncate">{enquiryVehicle.title}</h4>
                <div className="text-[11px] text-slate-500">
                  {(() => {
                    const vEff = getEffectiveListingPresentmentDisplay(enquiryVehicle);
                    return (
                      <span>
                        {vEff.primaryFormatted}
                        {vEff.isConvertedPresentment && ` (${vEff.sourceFormatted})`}
                      </span>
                    );
                  })()}
                  <span className="mx-1.5">·</span>
                  <span>{enquiryVehicle.year}</span>
                  <span className="mx-1.5">·</span>
                  <span>{enquiryVehicle.location_city || formatBuyerCountryName(enquiryVehicle.country)}</span>
                </div>
                <div className="text-[10px] text-slate-600 mt-0.5 flex items-center gap-1">
                  <span>
                    Seller: <strong>{enquiryVehicle.seller_info?.name || enquiryVehicle.seller_name || "Verified Trader"}</strong>
                  </span>
                  {enquiryVehicle.seller_info?.is_verified && (
                    <CheckCircle2 className="w-3 h-3 text-emerald-500 inline" />
                  )}
                </div>
              </div>
            </div>

            {/* Success State */}
            {enquirySuccess ? (
              <div className="p-4 bg-emerald-50 border border-emerald-200 rounded-2xl text-emerald-900 text-xs space-y-2">
                <div className="flex items-center gap-2 font-bold text-emerald-800">
                  <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                  <span>Enquiry Sent Successfully</span>
                </div>
                <p className="text-emerald-700 leading-relaxed">{enquirySuccess}</p>
                <div className="pt-2 flex justify-end">
                  <button
                    type="button"
                    onClick={() => setEnquiryVehicle(null)}
                    className="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-bold rounded-xl text-xs"
                  >
                    Done
                  </button>
                </div>
              </div>
            ) : (
              <form onSubmit={handleSendEnquiry} className="space-y-4">
                {enquiryError && (
                  <div className="p-3 bg-rose-50 border border-rose-200 rounded-xl text-rose-700 text-xs flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 text-rose-500 flex-shrink-0 mt-0.5" />
                    <span>{enquiryError}</span>
                  </div>
                )}

                {!user && (
                  <div className="p-3 bg-amber-50 border border-amber-200 rounded-xl text-amber-800 text-xs flex items-center gap-2">
                    <Info className="w-4 h-4 text-amber-600 flex-shrink-0" />
                    <span>You must be signed in to submit an enquiry to vehicle sellers.</span>
                  </div>
                )}

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Your Enquiry Message <span className="text-rose-500">*</span>
                  </label>
                  <textarea
                    rows={4}
                    value={enquiryMessage}
                    onChange={(e) => setEnquiryMessage(e.target.value)}
                    placeholder="Describe your questions about condition, availability, or pricing..."
                    className="w-full px-3.5 py-2.5 bg-slate-50 border border-slate-200 rounded-xl text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-amber-400 focus:bg-white resize-none"
                    required
                  />
                  <span className="text-[10px] text-slate-400 block mt-1">
                    Prefilled with recommended buyer questions. Feel free to customize before sending.
                  </span>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Your Contact Phone Number <span className="text-slate-400 font-normal">(Optional Callback)</span>
                  </label>
                  <input
                    type="tel"
                    value={enquiryBuyerPhone}
                    onChange={(e) => setEnquiryBuyerPhone(e.target.value)}
                    placeholder={getRegionalPhonePlaceholder(enquiryVehicle.currency, enquiryVehicle.country)}
                    className="w-full px-3.5 py-2.5 bg-slate-50 border border-slate-200 rounded-xl text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-amber-400 focus:bg-white"
                  />
                  <span className="text-[10px] text-slate-400 block mt-1">
                    Shared privately with the seller for this enquiry only. Never displayed publicly.
                  </span>
                </div>

                <div className="p-3 bg-slate-50 rounded-xl border border-slate-200 text-[11px] text-slate-600 flex items-center gap-2">
                  <ShieldCheck className="w-4 h-4 text-emerald-600 flex-shrink-0" />
                  <span>
                    Your identity is verified via your DriverXtra account. Sensitive credentials are never exposed.
                  </span>
                </div>

                <div className="pt-2 flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setEnquiryVehicle(null)}
                    className="px-4 py-2.5 text-xs font-bold text-slate-600 hover:text-slate-900 rounded-xl"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={enquirySubmitting || !user}
                    className="px-5 py-2.5 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black rounded-xl transition-all flex items-center gap-1.5 shadow-sm disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {enquirySubmitting ? (
                      <>
                        <div className="w-3.5 h-3.5 border-2 border-slate-950 border-t-transparent rounded-full animate-spin" />
                        <span>Sending...</span>
                      </>
                    ) : (
                      <>
                        <Send className="w-3.5 h-3.5" />
                        <span>Send Enquiry</span>
                      </>
                    )}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}

      {/* =========================================================================
          MODAL: MAKE A PURCHASE OFFER (DIRECT VEHICLE NEGOTIATION)
      ========================================================================= */}
      {offerVehicle && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="bg-white rounded-3xl max-w-lg w-full p-6 shadow-2xl max-h-[90vh] overflow-y-auto space-y-4">
            <div className="flex items-center justify-between pb-3 border-b border-slate-100">
              <div className="flex items-center gap-2">
                <div className="w-8 h-8 rounded-xl bg-amber-50 border border-amber-200 flex items-center justify-center text-amber-600">
                  <Tag className="w-4 h-4" />
                </div>
                <div>
                  <h3 className="text-base font-black text-slate-900">Make an Offer</h3>
                  <p className="text-xs text-slate-500">Formal Vehicle Purchase Negotiation</p>
                </div>
              </div>
              <button
                onClick={() => setOfferVehicle(null)}
                className="p-1.5 text-slate-400 hover:text-slate-700 rounded-lg hover:bg-slate-100"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {/* Vehicle Summary Card */}
            <div className="p-3 bg-slate-50 rounded-2xl border border-slate-200 flex items-center gap-3">
              <div className="w-14 h-14 rounded-xl bg-slate-200 overflow-hidden relative flex-shrink-0 border border-slate-200 flex items-center justify-center">
                <Car className="w-6 h-6 text-slate-400" />
                {Boolean(offerVehicle.primary_image_url) && (
                  <Image
                    src={resolveMediaUrl(offerVehicle.primary_image_url)}
                    alt={offerVehicle.title}
                    fill
                    sizes="56px"
                    className="object-cover"
                    onError={(e) => {
                      (e.target as HTMLElement).style.display = "none";
                    }}
                  />
                )}
              </div>
              <div className="min-w-0 flex-1">
                <h4 className="text-xs font-black text-slate-900 truncate">{offerVehicle.title}</h4>
                <div className="text-[11px] text-slate-500">
                  {(() => {
                    const vEff = getEffectiveListingPresentmentDisplay(offerVehicle);
                    return (
                      <span>
                        Listed: {vEff.primaryFormatted}
                        {vEff.isConvertedPresentment && ` (${vEff.sourceFormatted})`}
                      </span>
                    );
                  })()}
                  <span className="mx-1.5">·</span>
                  <span>{offerVehicle.year}</span>
                  <span className="mx-1.5">·</span>
                  <span>{offerVehicle.location_city || formatBuyerCountryName(offerVehicle.country)}</span>
                </div>
                <div className="text-[10px] text-slate-600 mt-0.5 flex items-center gap-1">
                  <span>
                    Seller: <strong>{offerVehicle.seller_info?.name || offerVehicle.seller_name || "Verified Dealer"}</strong>
                  </span>
                  {offerVehicle.seller_info?.is_verified && (
                    <CheckCircle2 className="w-3 h-3 text-emerald-500 inline" />
                  )}
                </div>
              </div>
            </div>

            {offerSuccess ? (
              <div className="p-4 bg-emerald-50 border border-emerald-200 rounded-2xl text-emerald-900 text-xs space-y-2">
                <div className="flex items-center gap-2 font-bold text-emerald-800">
                  <CheckCircle2 className="w-4 h-4 text-emerald-600" />
                  <span>Offer Submitted Successfully</span>
                </div>
                <p className="text-emerald-700 leading-relaxed">{offerSuccess}</p>
                <div className="pt-2 flex justify-end">
                  <button
                    type="button"
                    onClick={() => setOfferVehicle(null)}
                    className="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white font-bold rounded-xl text-xs"
                  >
                    Done
                  </button>
                </div>
              </div>
            ) : (
              <form onSubmit={handleSendOffer} className="space-y-4">
                {offerError && (
                  <div className="p-3 bg-rose-50 border border-rose-200 rounded-xl text-rose-700 text-xs flex items-start gap-2">
                    <AlertTriangle className="w-4 h-4 text-rose-500 flex-shrink-0 mt-0.5" />
                    <span>{offerError}</span>
                  </div>
                )}

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Your Proposed Price{offerVehicle.currency ? ` (${offerVehicle.currency})` : ""} <span className="text-rose-500">*</span>
                  </label>
                  <div className="relative">
                    {getCurrencyPrefixSymbol(offerVehicle.currency) && (
                      <span className="absolute left-3.5 top-2.5 text-xs font-bold text-slate-500">
                        {getCurrencyPrefixSymbol(offerVehicle.currency)}
                      </span>
                    )}
                    <input
                      type="number"
                      step="1"
                      min="1"
                      value={offeredPrice}
                      onChange={(e) => setOfferedPrice(e.target.value)}
                      placeholder={String(offerVehicle.price)}
                      className={`w-full ${getCurrencyPrefixSymbol(offerVehicle.currency) ? "pl-8" : "pl-3.5"} pr-3.5 py-2.5 bg-slate-50 border border-slate-200 rounded-xl text-xs text-slate-800 font-bold focus:outline-none focus:ring-2 focus:ring-amber-400 focus:bg-white`}
                      required
                    />
                  </div>
                  <span className="text-[10px] text-slate-400 block mt-1">
                    Asking price:{" "}
                    {formatBuyerMonetaryAmount(offerVehicle.price, offerVehicle.currency, {
                      minimumFractionDigits: 0,
                      maximumFractionDigits: 2,
                    })}
                    . Offers are subject to dealer acceptance.
                  </span>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Handover Preference
                  </label>
                  <div className="grid grid-cols-2 gap-2">
                    <button
                      type="button"
                      onClick={() => setHandoverPreference("COLLECTION")}
                      className={`p-2.5 rounded-xl border text-xs font-bold text-left transition-all ${handoverPreference === "COLLECTION"
                        ? "bg-amber-500/10 border-amber-500 text-slate-900"
                        : "bg-slate-50 border-slate-200 text-slate-600 hover:bg-slate-100"
                        }`}
                    >
                      Dealership Collection
                    </button>
                    <button
                      type="button"
                      onClick={() => setHandoverPreference("DELIVERY")}
                      className={`p-2.5 rounded-xl border text-xs font-bold text-left transition-all ${handoverPreference === "DELIVERY"
                        ? "bg-amber-500/10 border-amber-500 text-slate-900"
                        : "bg-slate-50 border-slate-200 text-slate-600 hover:bg-slate-100"
                        }`}
                    >
                      Dealer Delivery
                    </button>
                  </div>
                </div>

                <div>
                  <label className="block text-xs font-bold text-slate-700 mb-1">
                    Terms & Notes <span className="text-slate-400 font-normal">(Optional)</span>
                  </label>
                  <textarea
                    rows={3}
                    value={offerNotes}
                    onChange={(e) => setOfferNotes(e.target.value)}
                    placeholder="E.g. Cash buyer ready to complete purchase; subject to mechanical inspection..."
                    className="w-full px-3.5 py-2.5 bg-slate-50 border border-slate-200 rounded-xl text-xs text-slate-800 focus:outline-none focus:ring-2 focus:ring-amber-400 focus:bg-white resize-none"
                  />
                </div>

                <div className="p-3 bg-slate-50 rounded-xl border border-slate-200 text-[11px] text-slate-600 flex items-center gap-2">
                  <ShieldCheck className="w-4 h-4 text-emerald-600 flex-shrink-0" />
                  <span>
                    When your offer is accepted, the vehicle is atomically reserved and a 5-business-day offline payment window begins directly between you and the dealer. DriverXtra does not collect or hold vehicle purchase funds.
                  </span>
                </div>

                <div className="pt-2 flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setOfferVehicle(null)}
                    className="px-4 py-2.5 text-xs font-bold text-slate-600 hover:text-slate-900 rounded-xl"
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    disabled={offerSubmitting || !user}
                    className="px-5 py-2.5 bg-amber-500 hover:bg-amber-400 text-slate-950 text-xs font-black rounded-xl transition-all flex items-center gap-1.5 shadow-sm disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    {offerSubmitting ? (
                      <>
                        <div className="w-3.5 h-3.5 border-2 border-slate-950 border-t-transparent rounded-full animate-spin" />
                        <span>Submitting...</span>
                      </>
                    ) : (
                      <>
                        <Tag className="w-3.5 h-3.5" />
                        <span>Submit Purchase Offer</span>
                      </>
                    )}
                  </button>
                </div>
              </form>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

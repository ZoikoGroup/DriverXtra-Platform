import os
import datetime
import uuid
import logging
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from rest_framework import generics, permissions, status, views

User = get_user_model()

logger = logging.getLogger(__name__)
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from rest_framework.response import Response
from rest_framework.exceptions import (
    PermissionDenied,
    ValidationError as DRFValidationError,
    NotAuthenticated,
    NotFound,
)
from django.http import Http404, FileResponse
from django.db import models, transaction
from django.db.models import (
    Q, F, Count, Case, When, Value, IntegerField, TextField, Exists, OuterRef,
)
from django.db.models.functions import Cast
from django.utils import timezone
from django.core.exceptions import (
    ValidationError,
    ValidationError as DjangoValidationError,
    PermissionDenied as DjangoPermissionDenied,
)
from rest_framework.pagination import PageNumberPagination
from common.permissions import IsPlatformStaff, HasPermission, HasAnyPermission
from platform_core.regional import (
    get_default_currency_for_country,
    is_supported_country,
    normalize_country_code,
)
from platform_core.audit.writer import record_audit_entry, record_denied_audit_entry
from apps.catalogue.models import Part, PartCompatibility, FitmentTypeChoices
from apps.garage.models import GarageVehicle
from apps.marketplace.fitment import (
    get_conflicting_variants,
    batch_evaluate_listings_fitment,
    evaluate_listing_single_variant,
)
from apps.marketplace.models import (
    VehicleListing,
    SparePartListing,
    ListingStatusChoices,
    StockMovementReasonChoices,
    PartConditionChoices,
    BuyerFavouriteVehicle,
    BuyerFavouritePart,
    VehicleEnquiry,
    VehicleEnquiryStatusChoices,
    Order,
    OrderItem,
    OrderStatusChoices,
    PaymentMethodChoices,
    PaymentStatusChoices,
    CODCollectionStatusChoices,
    PaymentTransaction,
    PaymentWebhookEvent,
    Shipment,
    ShipmentItem,
    TrackingEvent,
    CarrierChoices,
    ShipmentStatusChoices,
    VehiclePurchaseOffer,
    VehicleOfferProposal,
    VehicleOfferAction,
    VehicleOrder,
    VehicleOfferStatusChoices,
    VehicleOrderStatusChoices,
    VehicleListingAvailabilityChoices,
    VehicleHandoverTypeChoices,
    VehiclePaymentReport,
    VehiclePaymentVerificationEvent,
    VehiclePaymentReportStatusChoices,
    VehiclePaymentEscalationLevelChoices,
    VehiclePaymentVerificationEventTypeChoices,
    VehiclePurchaseDocument,
    VehicleDocumentReviewEvent,
    VehicleDocumentCategoryChoices,
    VehicleDocumentStatusChoices,
)
from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
from apps.marketplace.serializers import (
    VehicleListingSellerSerializer,
    SparePartListingSellerSerializer,
    VehicleListingPublicSerializer,
    SparePartListingPublicSerializer,
    CataloguePartOfferSerializer,
    PriceChangeSerializer,
    AdminPartListingReviewSerializer,
    ListingReviewSerializer,
    StockMovementSerializer,
    StockAdjustmentSerializer,
    BuyerFavouriteVehicleSerializer,
    BuyerFavouritePartSerializer,
    VehicleEnquiryCreateSerializer,
    VehicleEnquirySellerSerializer,
    VehicleEnquiryBuyerSerializer,
    VehicleEnquiryStatusUpdateSerializer,
    OrderSerializer,
    SellerOrderSerializer,
    CheckoutPayloadSerializer,
    PaymentVerifyPayloadSerializer,
    CODCollectionUpdateSerializer,
    ShipmentSerializer,
    ShipmentCreatePayloadSerializer,
    ShipmentStatusUpdatePayloadSerializer,
    TrackingEventCreatePayloadSerializer,
    TrackingEventSerializer,
    VehiclePurchaseOfferSerializer,
    VehicleOfferProposalSerializer,
    VehicleOfferActionSerializer,
    VehicleOfferSubmitSerializer,
    VehicleOfferCounterSerializer,
    VehicleOrderSerializer,
    VehiclePaymentReportSerializer,
    VehiclePaymentReportSubmitSerializer,
    VehiclePaymentVerificationActionSerializer,
    VehiclePaymentVerificationEventSerializer,
    VehiclePurchaseDocumentSerializer,
    VehiclePurchaseDocumentUploadSerializer,
    VehiclePurchaseDocumentVerificationSerializer,
)
from apps.marketplace.vehicle_documents_service import (
    submit_vehicle_order_document,
    verify_vehicle_document,
    get_vehicle_order_document_readiness,
    get_document_for_download,
    can_user_access_order,
)
from apps.marketplace.services import adjust_stock, change_price
from apps.marketplace.payments import PaymentService
from apps.marketplace.logistics import ShipmentService, get_available_carriers_for_country
from apps.marketplace.vehicle_offers_service import (
    submit_vehicle_offer,
    counter_vehicle_offer,
    reject_vehicle_offer,
    withdraw_vehicle_offer,
    accept_vehicle_offer_and_reserve,
    report_vehicle_order_payment,
    confirm_vehicle_order_payment,
    reject_vehicle_order_payment,
    flag_vehicle_order_payment,
    VehicleAlreadyReservedError,
)



def _is_marketplace_effective_admin(user) -> bool:
    return bool(user and user.is_authenticated and getattr(user, 'is_effective_admin', False))


def _can_review_marketplace_listings(user) -> bool:
    if _is_marketplace_effective_admin(user):
        return True
    return bool(
        user
        and user.is_authenticated
        and getattr(user, 'is_platform_staff', False)
        and hasattr(user, 'has_permission')
        and user.has_permission('listing.review')
    )


def _can_view_order_monitoring(user) -> bool:
    if _is_marketplace_effective_admin(user):
        return True
    return bool(
        user
        and user.is_authenticated
        and getattr(user, 'is_platform_staff', False)
        and hasattr(user, 'has_permission')
        and user.has_permission('order.view')
    )


class IsSellerOrStaff(permissions.BasePermission):
    """Permits access to authenticated users with SELLER, WORKSHOP, or authorized moderation/admin roles.
    For safe methods (GET, HEAD, OPTIONS), only platform admins and staff with 'listing.review'
    may inspect cross-seller inventory and bulk upload queues.
    For write operations (POST, PUT, PATCH, DELETE), users must legitimately possess the
    operational SELLER or WORKSHOP role.
    """
    message = "You must hold the SELLER or WORKSHOP operational role to submit or modify listings."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            is_admin = getattr(user, 'is_effective_admin', False)
            can_review = hasattr(user, 'has_permission') and user.has_permission('listing.review')
            return (
                is_admin
                or can_review
                or user.has_role('SELLER')
                or user.has_role('WORKSHOP')
            )
        # Creating or mutating seller listings requires operational SELLER or WORKSHOP role
        return user.has_role('SELLER') or user.has_role('WORKSHOP')


class IsBuyer(permissions.BasePermission):
    """Allows access to authenticated users holding the BUYER role (or platform admins)."""
    message = "You must have a Buyer account to access favourite vehicles."

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return (
            user.is_superuser
            or user.has_role('ADMIN')
            or user.has_role('MARKETPLACE_ADMIN')
            or user.has_role('BUYER')
        )



# =====================================================================
# 1. Buyer Browse & Search APIs (Approved, Active Inventory Only)
# =====================================================================

def _apply_public_market_filters(
    queryset,
    params,
    *,
    country_lookup: str = 'organisation__country',
    currency_field: str = 'currency',
):
    """Apply optional market country and currency filters without inventing defaults."""
    from platform_core.regional import get_supported_country_codes, get_supported_currencies

    raw_country = (params.get('country') or '').strip()
    raw_currency = (params.get('currency') or '').strip()

    normalized_country = None
    if raw_country:
        normalized_country = normalize_country_code(raw_country)
        if not is_supported_country(normalized_country):
            supported_markets = ', '.join(get_supported_country_codes()) or 'none'
            raise DRFValidationError({
                'country': f"Unsupported market country '{raw_country}'. Supported markets are {supported_markets}."
            })

    normalized_currency = None
    if raw_currency:
        normalized_currency = raw_currency.upper()
        supported_currencies = get_supported_currencies()
        if normalized_currency not in supported_currencies:
            raise DRFValidationError({
                'currency': f"Unsupported currency '{raw_currency}'. Supported currencies are {', '.join(supported_currencies)}."
            })

    if normalized_country and normalized_currency:
        expected_currency = get_default_currency_for_country(normalized_country)
        if normalized_currency != expected_currency:
            raise DRFValidationError({
                'currency': (
                    f"Currency '{normalized_currency}' does not match market country "
                    f"'{normalized_country}' ({expected_currency})."
                )
            })

    if normalized_country:
        expected_currency = get_default_currency_for_country(normalized_country)
        queryset = queryset.filter(
            Q(**{country_lookup: normalized_country})
            | Q(**{f'{country_lookup}__isnull': True, currency_field: expected_currency})
        )

    if normalized_currency:
        queryset = queryset.filter(**{currency_field: normalized_currency})

    return queryset


def _resolve_presentment_country_param(request) -> str | None:
    """Validates optional ?presentment_country= query param against active CountryGate markets."""
    from platform_core.regional import get_supported_country_codes

    raw_pres = (request.query_params.get('presentment_country') or '').strip()
    if not raw_pres:
        return None
    norm = normalize_country_code(raw_pres)
    if not is_supported_country(norm):
        supported = ', '.join(get_supported_country_codes()) or 'none'
        raise DRFValidationError({
            'presentment_country': (
                f"Unsupported market country '{raw_pres}' for presentment pricing. "
                f"Supported markets are {supported}."
            )
        })
    return norm


class MarketplaceVehicleListView(generics.ListAPIView):
    """Public / Buyer endpoint to search and browse approved vehicles for sale.

    GET /api/v1/marketplace/browse/vehicles/
    """
    permission_classes = [permissions.AllowAny]
    serializer_class = VehicleListingPublicSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        presentment_country = _resolve_presentment_country_param(self.request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        return ctx

    def get_queryset(self):
        queryset = VehicleListing.objects.filter(
            status=ListingStatusChoices.APPROVED,
            is_active=True,
        ).select_related('make', 'model', 'variant', 'seller', 'organisation')

        params = self.request.query_params

        make = params.get('make') or params.get('make_id')
        if make:
            queryset = queryset.filter(Q(make__name__iexact=make) | Q(make_id=make))

        model = params.get('model') or params.get('model_id')
        if model:
            queryset = queryset.filter(Q(model__name__iexact=model) | Q(model_id=model))

        year = params.get('year')
        if year:
            queryset = queryset.filter(year=year)
        year_min = params.get('year_min')
        if year_min:
            queryset = queryset.filter(year__gte=year_min)
        year_max = params.get('year_max')
        if year_max:
            queryset = queryset.filter(year__lte=year_max)

        fuel_type = params.get('fuel_type')
        if fuel_type:
            queryset = queryset.filter(fuel_type__iexact=fuel_type)

        transmission = params.get('transmission')
        if transmission:
            queryset = queryset.filter(transmission__iexact=transmission)

        price_min = params.get('price_min')
        if price_min:
            queryset = queryset.filter(price__gte=price_min)
        price_max = params.get('price_max')
        if price_max:
            queryset = queryset.filter(price__lte=price_max)

        queryset = _apply_public_market_filters(queryset, params)

        location = params.get('location')
        if location:
            queryset = queryset.filter(
                Q(location_city__icontains=location) | Q(location_postcode__icontains=location)
            )

        search = (params.get('search') or '').strip()
        if search:
            queryset = queryset.filter(
                Q(title__icontains=search)
                | Q(make__name__icontains=search)
                | Q(model__name__icontains=search)
                | Q(description__icontains=search)
                | Q(registration_number__icontains=search)
                | Q(vin__icontains=search)
            )

        sort = (params.get('sort') or '').strip().lower()
        if sort == 'price_asc':
            return queryset.order_by('price', '-created_at', 'id')
        if sort == 'price_desc':
            return queryset.order_by('-price', '-created_at', 'id')
        if sort == 'relevance' and search:
            relevance_score = Case(
                When(vin__iexact=search, then=Value(100)),
                When(registration_number__iexact=search, then=Value(95)),
                When(title__icontains=search, then=Value(40)),
                When(make__name__icontains=search, then=Value(25)),
                When(model__name__icontains=search, then=Value(25)),
                When(description__icontains=search, then=Value(10)),
                default=Value(0),
                output_field=IntegerField(),
            )
            return queryset.annotate(relevance_score=relevance_score).order_by('-relevance_score', '-created_at', 'id')

        return queryset.order_by('-created_at', 'id')


class MarketplaceVehicleDetailView(generics.RetrieveAPIView):
    """Public / Buyer endpoint to view full details of an approved vehicle for sale.

    GET /api/v1/marketplace/browse/vehicles/<id>/
    """
    permission_classes = [permissions.AllowAny]
    serializer_class = VehicleListingPublicSerializer
    lookup_field = 'id'

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        presentment_country = _resolve_presentment_country_param(self.request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        return ctx

    def get_queryset(self):
        return VehicleListing.objects.filter(
            status=ListingStatusChoices.APPROVED,
            is_active=True,
        ).select_related('make', 'model', 'variant', 'seller', 'organisation')


class MarketplacePartPagination(PageNumberPagination):
    """Custom pagination for spare parts browse supporting page_size up to 50."""
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 50

    def get_page_size(self, request):
        if self.page_size_query_param:
            val = request.query_params.get(self.page_size_query_param)
            if val is not None:
                try:
                    val_int = int(val)
                except (ValueError, TypeError):
                    raise DRFValidationError({"page_size": "Page size must be a positive integer."})
                if val_int < 1:
                    raise DRFValidationError({"page_size": "Page size must be a positive integer."})
                if val_int > self.max_page_size:
                    return self.max_page_size
                return val_int
        return self.page_size


class MarketplacePartListView(generics.ListAPIView):
    """Public / Buyer endpoint to search and browse approved spare parts for sale.

    GET /api/v1/marketplace/browse/parts/
    Optional ?fits_vehicle=<garage_vehicle_id> annotates results with fitment evaluation.
    Optional ?fits_only=true filters to only verified/conditional fitments.
    Optional ?sort=newest|price_asc|price_desc|relevance (default: newest).
    Optional ?condition=NEW,USED,REFURBISHED.
    Optional ?in_stock=true|false.
    Optional ?include_facets=true.
    Optional ?page=<int>&page_size=<int>.
    """
    permission_classes = [permissions.AllowAny]
    serializer_class = SparePartListingPublicSerializer
    pagination_class = MarketplacePartPagination

    def get_queryset(self):
        from django.db.models import Avg, Prefetch, Subquery
        from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices

        queryset = SparePartListing.objects.filter(
            status=ListingStatusChoices.APPROVED,
            is_active=True,
        ).select_related(
            'category',
            'seller',
            'organisation',
            'organisation__workshop_profile',
            'catalogue_part',
        ).prefetch_related(
            'compatible_variants',
            Prefetch(
                'seller__seller_applications',
                queryset=SellerApplication.objects.filter(
                    status=SellerApplicationStatusChoices.APPROVED
                ).order_by('-created_at'),
                to_attr='_prefetched_approved_seller_apps',
            ),
        )

        # Precompute approved review statistics to avoid per-listing queries.
        from apps.marketplace.models import (
            ProductReview, SellerReview, ReviewStatusChoices,
        )

        product_avg = (
            ProductReview.objects.filter(
                listing_id=OuterRef('pk'),
                status=ReviewStatusChoices.APPROVED,
            )
            .order_by()
            .values('listing_id')
            .annotate(value=Avg('rating'))
            .values('value')[:1]
        )
        product_count = (
            ProductReview.objects.filter(
                listing_id=OuterRef('pk'),
                status=ReviewStatusChoices.APPROVED,
            )
            .order_by()
            .values('listing_id')
            .annotate(value=Count('id'))
            .values('value')[:1]
        )
        seller_avg = (
            SellerReview.objects.filter(
                seller_id=OuterRef('seller_id'),
                status=ReviewStatusChoices.APPROVED,
            )
            .order_by()
            .values('seller_id')
            .annotate(value=Avg('rating'))
            .values('value')[:1]
        )

        queryset = queryset.annotate(
            approved_avg_rating=Subquery(product_avg),
            approved_review_count=Subquery(product_count),
            approved_seller_avg_rating=Subquery(seller_avg),
        )

        params = self.request.query_params

        # 1. Category filter
        category = params.get('category') or params.get('category_id')
        category_slug = params.get('category_slug')
        if category:
            queryset = queryset.filter(Q(category_id=category) | Q(category__parent_id=category))
        elif category_slug:
            queryset = queryset.filter(
                Q(category__slug=category_slug) | Q(category__parent__slug=category_slug)
            )

        # 2. Brand filter
        brand = params.get('brand')
        if brand:
            queryset = queryset.filter(brand__iexact=brand)

        # 3. MPN filter
        mpn = params.get('mpn')
        if mpn:
            queryset = queryset.filter(mpn__icontains=mpn)

        # 4. Price filters
        price_min = params.get('price_min')
        if price_min:
            queryset = queryset.filter(price__gte=price_min)
        price_max = params.get('price_max')
        if price_max:
            queryset = queryset.filter(price__lte=price_max)

        queryset = _apply_public_market_filters(queryset, params)

        # 5. Variant ID filter
        variant_id = params.get('variant_id') or params.get('vehicle_variant_id')
        if variant_id:
            queryset = queryset.filter(compatible_variants__id=variant_id)

        # 6. Condition filter (Part D: accepts comma-separated multiple, validates choices)
        condition_param = params.get('condition')
        if condition_param:
            valid_conditions = set(PartConditionChoices.values)
            raw_conds = [c.strip().upper() for c in condition_param.split(',') if c.strip()]
            if not raw_conds or any(c not in valid_conditions for c in raw_conds):
                valid_str = ', '.join(sorted(valid_conditions))
                raise DRFValidationError({"condition": f"Invalid condition choice. Must be one of: {valid_str}."})
            queryset = queryset.filter(condition__in=raw_conds)

        # 7. In-Stock filter (Part D: true/false boolean string, true filters stock_quantity > 0)
        in_stock_param = params.get('in_stock')
        if in_stock_param is not None:
            val = in_stock_param.strip().lower()
            if val in ('true', '1'):
                queryset = queryset.filter(stock_quantity__gt=0)
            elif val in ('false', '0'):
                pass
            else:
                raise DRFValidationError({"in_stock": "Invalid in_stock value. Must be 'true' or 'false'."})

        # 8. Sort parameter validation
        sort = params.get('sort', 'newest')
        if sort not in ('newest', 'price_asc', 'price_desc', 'relevance'):
            raise DRFValidationError({"sort": f"Invalid sort option '{sort}'. Must be one of: newest, price_asc, price_desc, relevance."})

        # 9. fits_vehicle and fits_only handling
        fits_vehicle = params.get('fits_vehicle')
        fits_only_param = params.get('fits_only')
        fits_only = False
        if fits_only_param is not None:
            val = fits_only_param.strip().lower()
            if val in ('true', '1'):
                fits_only = True
                if not fits_vehicle:
                    raise DRFValidationError({"fits_only": "fits_only filter requires fits_vehicle parameter."})
            elif val in ('false', '0'):
                fits_only = False
            else:
                raise DRFValidationError({"fits_only": "Invalid fits_only value. Must be 'true' or 'false'."})

        target_variant = None
        no_variant = False
        if fits_vehicle:
            user = self.request.user
            if not (user and user.is_authenticated):
                raise NotAuthenticated("Authentication credentials were not provided.")
            try:
                v_uuid = uuid.UUID(str(fits_vehicle))
            except (ValueError, AttributeError, TypeError):
                raise DRFValidationError({"fits_vehicle": "Invalid vehicle UUID format."})

            garage_vehicle = GarageVehicle.objects.filter(
                id=v_uuid,
                user=user,
                is_archived=False,
            ).select_related('vehicle_variant').first()
            if not garage_vehicle:
                raise NotFound("Garage vehicle not found.")

            if garage_vehicle.vehicle_variant:
                target_variant = garage_vehicle.vehicle_variant
            else:
                no_variant = True

            self._cached_fits_vehicle = fits_vehicle
            self._cached_target_variant = target_variant
            self._cached_no_variant = no_variant

            if fits_only:
                if no_variant or target_variant is None:
                    queryset = queryset.none()
                else:
                    compat_match = PartCompatibility.objects.filter(
                        part_id=OuterRef('catalogue_part_id'),
                        vehicle_variant_id=target_variant.id,
                        fitment_type__in=[FitmentTypeChoices.CONFIRMED_FIT, FitmentTypeChoices.CONDITIONAL_FIT],
                    )
                    any_compat = PartCompatibility.objects.filter(
                        part_id=OuterRef('catalogue_part_id'),
                        vehicle_variant_id=target_variant.id,
                    )
                    fits_predicate = Q(catalogue_part__isnull=False) & (
                        Q(Exists(compat_match)) |
                        (Q(catalogue_part__is_universal=True) & ~Q(Exists(any_compat)))
                    )
                    queryset = queryset.filter(fits_predicate)

        # 10. Search & Relevance
        search = params.get('search', '').strip()
        queryset = queryset.annotate(oem_text=Cast('oem_numbers', output_field=TextField()))

        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(brand__icontains=search)
                | Q(mpn__icontains=search)
                | Q(description__icontains=search)
                | Q(oem_text__icontains=search)
            )

        if sort == 'relevance':
            if search:
                # Portable relevance ranking weights:
                # 1. Exact MPN match: 100 points
                # 2. Exact OEM cross reference match: 90 points
                # 3. MPN prefix match (starts with search query): 60 points
                # 4. Brand exact match: 40 points
                # 5. Name contains: 25 points
                # 6. Brand contains: 15 points
                # 7. Description contains: 5 points
                relevance_score = Case(
                    When(mpn__iexact=search, then=Value(100)),
                    When(oem_text__icontains=search, then=Value(90)),
                    When(mpn__istartswith=search, then=Value(60)),
                    When(brand__iexact=search, then=Value(40)),
                    When(name__icontains=search, then=Value(25)),
                    When(brand__icontains=search, then=Value(15)),
                    When(description__icontains=search, then=Value(5)),
                    default=Value(0),
                    output_field=IntegerField(),
                )
                queryset = queryset.annotate(relevance_score=relevance_score).order_by('-relevance_score', '-created_at', 'id')
            else:
                queryset = queryset.order_by('-created_at', 'id')
        elif sort == 'price_asc':
            queryset = queryset.order_by('price', '-created_at', 'id')
        elif sort == 'price_desc':
            queryset = queryset.order_by('-price', '-created_at', 'id')
        else:  # newest
            queryset = queryset.order_by('-created_at', 'id')

        return queryset.distinct()

    def _compute_facets(self, queryset):
        base_qs = queryset.order_by()
        brands = list(
            base_qs.values('brand')
            .annotate(count=Count('id', distinct=True))
            .order_by('-count', 'brand')
        )
        categories = [
            {
                'id': str(c['category__id']),
                'name': c['category__name'],
                'slug': c['category__slug'],
                'count': c['count'],
            }
            for c in base_qs.values('category__id', 'category__name', 'category__slug')
            .annotate(count=Count('id', distinct=True))
            .order_by('-count', 'category__name')
            if c['category__id'] is not None
        ]
        conditions = list(
            base_qs.values('condition')
            .annotate(count=Count('id', distinct=True))
            .order_by('-count', 'condition')
        )
        return {
            'brands': brands,
            'categories': categories,
            'conditions': conditions,
        }

    def list(self, request, *args, **kwargs):
        presentment_country = _resolve_presentment_country_param(request)
        queryset = self.filter_queryset(self.get_queryset())

        # Compute facets over full filtered queryset before pagination if requested
        facets_data = None
        include_facets = request.query_params.get('include_facets', '').strip().lower()
        if include_facets in ('true', '1'):
            facets_data = self._compute_facets(queryset)

        page = self.paginate_queryset(queryset)
        listings_to_evaluate = page if page is not None else list(queryset)

        fits_vehicle = getattr(self, '_cached_fits_vehicle', None)
        target_variant = getattr(self, '_cached_target_variant', None)
        no_variant = getattr(self, '_cached_no_variant', False)

        if fits_vehicle and target_variant and listings_to_evaluate:
            eval_map = batch_evaluate_listings_fitment(listings_to_evaluate, target_variant)
            for listing in listings_to_evaluate:
                listing._annotated_fitment = eval_map.get(listing.id)

        serializer_context = self.get_serializer_context()
        if presentment_country:
            serializer_context['presentment_country'] = presentment_country
        if fits_vehicle:
            serializer_context['fits_vehicle'] = True
            serializer_context['fits_vehicle_variant'] = target_variant
            serializer_context['fits_vehicle_no_variant'] = no_variant

        if self.request.user and self.request.user.is_authenticated:
            from apps.marketplace.b2b_pricing_service import DealerPricingService
            eligibility = DealerPricingService.evaluate_dealer_eligibility(user=self.request.user)
            serializer_context['_dealer_eligibility'] = eligibility
            is_eligible, _, org, profile, tier = eligibility
            if is_eligible:
                serializer_context['_dealer_rules_pool'] = DealerPricingService.get_rules_for_entity(
                    organisation=org,
                    tier=tier,
                )

        if page is not None:
            serializer = self.get_serializer(page, many=True, context=serializer_context)
            response = self.get_paginated_response(serializer.data)
            if facets_data is not None:
                response.data['facets'] = facets_data
            return response

        serializer = self.get_serializer(queryset, many=True, context=serializer_context)
        response_data = {'results': serializer.data}
        if facets_data is not None:
            response_data['facets'] = facets_data
        return Response(response_data)


class MarketplacePartDetailView(generics.RetrieveAPIView):
    """Public / Buyer endpoint to view full details of an approved spare part for sale.

    GET /api/v1/marketplace/browse/parts/<id>/
    Optional ?fits_vehicle=<garage_vehicle_id> annotates response with fitment evaluation.
    """
    permission_classes = [permissions.AllowAny]
    serializer_class = SparePartListingPublicSerializer
    lookup_field = 'id'

    def get_queryset(self):
        from django.db.models import Prefetch
        from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices

        return SparePartListing.objects.filter(
            status=ListingStatusChoices.APPROVED,
            is_active=True,
        ).select_related(
            'category',
            'seller',
            'organisation',
            'organisation__workshop_profile',
            'catalogue_part',
        ).prefetch_related(
            'compatible_variants',
            Prefetch(
                'seller__seller_applications',
                queryset=SellerApplication.objects.filter(
                    status=SellerApplicationStatusChoices.APPROVED
                ).order_by('-created_at'),
                to_attr='_prefetched_approved_seller_apps',
            ),
        )

    def retrieve(self, request, *args, **kwargs):
        presentment_country = _resolve_presentment_country_param(request)
        fits_vehicle = request.query_params.get('fits_vehicle')
        target_variant = None
        no_variant = False

        if fits_vehicle:
            if not (request.user and request.user.is_authenticated):
                raise NotAuthenticated("Authentication credentials were not provided.")
            try:
                v_uuid = uuid.UUID(str(fits_vehicle))
            except (ValueError, AttributeError, TypeError):
                raise DRFValidationError({"fits_vehicle": "Invalid vehicle UUID format."})

            garage_vehicle = GarageVehicle.objects.filter(
                id=v_uuid,
                user=request.user,
                is_archived=False,
            ).select_related('vehicle_variant').first()
            if not garage_vehicle:
                raise NotFound("Garage vehicle not found.")

            if garage_vehicle.vehicle_variant:
                target_variant = garage_vehicle.vehicle_variant
            else:
                no_variant = True

        instance = self.get_object()
        serializer_context = self.get_serializer_context()
        if presentment_country:
            serializer_context['presentment_country'] = presentment_country
        if fits_vehicle:
            serializer_context['fits_vehicle'] = True
            serializer_context['fits_vehicle_variant'] = target_variant
            serializer_context['fits_vehicle_no_variant'] = no_variant

        if self.request.user and self.request.user.is_authenticated:
            from apps.marketplace.b2b_pricing_service import DealerPricingService
            eligibility = DealerPricingService.evaluate_dealer_eligibility(user=self.request.user)
            serializer_context['_dealer_eligibility'] = eligibility
            is_eligible, _, org, profile, tier = eligibility
            if is_eligible:
                serializer_context['_dealer_rules_pool'] = DealerPricingService.get_rules_for_entity(
                    organisation=org,
                    tier=tier,
                )

        serializer = self.get_serializer(instance, context=serializer_context)
        return Response(serializer.data)


class CataloguePartOffersView(generics.ListAPIView):
    """Public endpoint to list approved marketplace offers for a specific canonical catalogue part.

    GET /api/v1/marketplace/browse/parts/catalogue/<catalogue_part_id>/offers/
    """
    permission_classes = [permissions.AllowAny]
    serializer_class = CataloguePartOfferSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        presentment_country = _resolve_presentment_country_param(self.request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        return ctx

    def get_queryset(self):
        catalogue_part_id = self.kwargs.get('catalogue_part_id')
        part = Part.objects.filter(id=catalogue_part_id, is_active=True).first()
        if not part:
            raise Http404("Catalogue part not found or inactive.")

        return SparePartListing.objects.filter(
            catalogue_part=part,
            status=ListingStatusChoices.APPROVED,
            is_active=True,
        ).select_related('seller', 'organisation').order_by('price', '-created_at')


# =====================================================================
# 2. Seller Inventory Management APIs (Add, List, Edit, Resubmit)
# =====================================================================

class SellerVehicleListCreateView(generics.ListCreateAPIView):
    """Seller endpoint to view own submitted vehicles or submit a new vehicle for approval.

    GET /api/v1/marketplace/vehicles/
    POST /api/v1/marketplace/vehicles/
    """
    permission_classes = [IsSellerOrStaff]
    serializer_class = VehicleListingSellerSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = VehicleListing.objects.filter(is_active=True).select_related(
            'make', 'model', 'variant', 'seller', 'organisation'
        )
        if not _can_review_marketplace_listings(user):
            # Restrict to listings owned by user or their active organisation
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())

        return queryset

    def perform_create(self, serializer):
        user = self.request.user
        if not (user.has_role('SELLER') or user.has_role('WORKSHOP')):
            raise PermissionDenied("You must hold the SELLER or WORKSHOP operational role to submit vehicle listings.")
        org = serializer.validated_data.get('organisation')
        if org:
            if not _is_marketplace_effective_admin(user):
                member_role = org.get_member_role(user)
                if member_role not in ('OWNER', 'ADMIN'):
                    raise PermissionDenied("Only organisation OWNER or ADMIN may create listings for this organisation.")

        # Default to PENDING_APPROVAL unless explicitly requested as DRAFT
        initial_status = ListingStatusChoices.PENDING_APPROVAL
        if self.request.data.get('status') == ListingStatusChoices.DRAFT:
            initial_status = ListingStatusChoices.DRAFT

        serializer.save(
            seller=user,
            status=initial_status,
            submitted_at=timezone.now(),
        )


class SellerVehicleDetailUpdateView(generics.RetrieveUpdateAPIView):
    """Seller endpoint to retrieve or update their vehicle submission.

    GET /api/v1/marketplace/vehicles/<id>/
    PATCH /api/v1/marketplace/vehicles/<id>/
    """
    permission_classes = [IsSellerOrStaff]
    serializer_class = VehicleListingSellerSerializer
    lookup_field = 'id'
    http_method_names = ['get', 'patch', 'head', 'options']

    def get_queryset(self):
        user = self.request.user
        queryset = VehicleListing.objects.filter(is_active=True).select_related(
            'make', 'model', 'variant', 'seller', 'organisation'
        )
        if not _can_review_marketplace_listings(user):
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()
        return queryset

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if request.method in ('PATCH', 'PUT'):
            user = request.user
            if not _is_marketplace_effective_admin(user):
                if obj.organisation:
                    member_role = obj.organisation.get_member_role(user)
                    if member_role not in ('OWNER', 'ADMIN'):
                        raise PermissionDenied("Only organisation OWNER or ADMIN may edit listings for this organisation.")
                elif obj.seller != user:
                    raise PermissionDenied("You can only edit your own listings.")

    def perform_update(self, serializer):
        instance = serializer.instance
        update_data = {}
        req_status = self.request.data.get('status')
        if req_status == ListingStatusChoices.PENDING_APPROVAL and instance.status in (
            ListingStatusChoices.DRAFT,
            ListingStatusChoices.REJECTED,
            ListingStatusChoices.CHANGES_REQUESTED,
        ):
            update_data['status'] = ListingStatusChoices.PENDING_APPROVAL
            update_data['submitted_at'] = timezone.now()
            update_data['rejection_reason'] = ""
        elif instance.status in (ListingStatusChoices.REJECTED, ListingStatusChoices.CHANGES_REQUESTED):
            update_data['status'] = ListingStatusChoices.PENDING_APPROVAL
            update_data['submitted_at'] = timezone.now()
            update_data['rejection_reason'] = ""
        elif instance.status == ListingStatusChoices.APPROVED:
            material_fields = {
                'price', 'description', 'make', 'make_id', 'model', 'model_id',
                'variant', 'variant_id', 'images', 'primary_image_url', 'vin', 'mileage'
            }
            has_material_change = False
            for field in material_fields:
                if field in serializer.validated_data:
                    current_val = getattr(instance, field, None)
                    new_val = serializer.validated_data[field]
                    if current_val != new_val:
                        has_material_change = True
                        break
                elif field in self.request.data:
                    has_material_change = True
                    break

            if has_material_change:
                update_data['status'] = ListingStatusChoices.PENDING_APPROVAL
                update_data['submitted_at'] = timezone.now()
                update_data['rejection_reason'] = ""

        serializer.save(**update_data)


class SellerVehicleResubmitView(views.APIView):
    """Seller endpoint to submit or resubmit a draft/rejected vehicle submission for review.

    POST /api/v1/marketplace/vehicles/<id>/resubmit/
    POST /api/v1/marketplace/vehicles/<id>/submit/
    """
    permission_classes = [IsSellerOrStaff]

    def post(self, request, id):
        user = request.user
        listing = VehicleListing.objects.filter(id=id, is_active=True).first()
        if not listing:
            return Response({"error": "Vehicle listing not found."}, status=status.HTTP_404_NOT_FOUND)

        is_admin = _is_marketplace_effective_admin(user)
        is_seller = listing.seller == user
        is_org_admin = False
        if listing.organisation:
            is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')

        if not (is_admin or is_seller or is_org_admin):
            raise PermissionDenied("You are not authorized to submit this vehicle. Only the listing seller or organisation OWNER/ADMIN may resubmit.")

        if listing.status == ListingStatusChoices.APPROVED:
            return Response(
                {"error": "This listing is already approved."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if listing.status == ListingStatusChoices.PENDING_APPROVAL:
            return Response(
                {"error": "This listing is already pending approval."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        was_draft = listing.status == ListingStatusChoices.DRAFT
        listing.status = ListingStatusChoices.PENDING_APPROVAL
        listing.submitted_at = timezone.now()
        listing.rejection_reason = ""
        listing.save()

        serializer = VehicleListingSellerSerializer(listing, context={'request': request})
        action_msg = "Vehicle listing submitted for approval." if was_draft else "Vehicle listing resubmitted for approval."
        return Response(
            {
                "status": "success",
                "message": action_msg,
                "listing": serializer.data,
            },
            status=status.HTTP_200_OK,
        )


class SellerPartListCreateView(generics.ListCreateAPIView):
    """Seller endpoint to view own submitted spare parts or submit a new spare part for approval.

    GET /api/v1/marketplace/parts/
    POST /api/v1/marketplace/parts/
    """
    permission_classes = [IsSellerOrStaff]
    serializer_class = SparePartListingSellerSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = SparePartListing.objects.filter(is_active=True).select_related(
            'category', 'seller', 'organisation'
        ).prefetch_related('compatible_variants')
        if not _can_review_marketplace_listings(user):
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())

        return queryset

    def perform_create(self, serializer):
        user = self.request.user
        if not (user.has_role('SELLER') or user.has_role('WORKSHOP')):
            raise PermissionDenied("You must hold the SELLER or WORKSHOP operational role to submit vehicle listings.")
        org = serializer.validated_data.get('organisation')
        if org:
            if not _is_marketplace_effective_admin(user):
                member_role = org.get_member_role(user)
                if member_role not in ('OWNER', 'ADMIN'):
                    raise PermissionDenied("Only organisation OWNER or ADMIN may create listings for this organisation.")

        initial_status = ListingStatusChoices.PENDING_APPROVAL
        if self.request.data.get('status') == ListingStatusChoices.DRAFT:
            initial_status = ListingStatusChoices.DRAFT

        # Submission gate: non-draft creation cannot enter PENDING_APPROVAL with CONFLICT
        if initial_status != ListingStatusChoices.DRAFT:
            cat_part = serializer.validated_data.get('catalogue_part')
            variants = serializer.validated_data.get('compatible_variants', [])
            conflicts = get_conflicting_variants(cat_part, variants)
            if conflicts:
                corr_id = getattr(self.request, 'correlation_id', '')
                record_denied_audit_entry(
                    action="listing:submit",
                    resource_type="SparePartListing",
                    resource_id="",
                    reason_code="FITMENT_CONFLICT",
                    correlation_id=corr_id,
                    actor_id=user.id,
                    metadata={
                        "conflicting_variant_ids": [c["variant_id"] for c in conflicts],
                    },
                )
                raise DRFValidationError({
                    "compatible_variants": "Listing contains compatible variants that conflict with catalogue records (DOES_NOT_FIT).",
                    "conflicts": conflicts,
                })

        requested_stock = serializer.validated_data.get('stock_quantity', 1)

        with transaction.atomic():
            instance = serializer.save(
                seller=user,
                status=initial_status,
                stock_quantity=0,
                submitted_at=timezone.now(),
            )
            if requested_stock > 0:
                adjust_stock(
                    listing=instance,
                    delta=requested_stock,
                    reason=StockMovementReasonChoices.INITIAL,
                    actor=user,
                    note="Initial stock on listing creation",
                )


class SellerPartDetailUpdateView(generics.RetrieveUpdateAPIView):
    """Seller endpoint to retrieve or update their spare part submission.

    GET /api/v1/marketplace/parts/<id>/
    PATCH /api/v1/marketplace/parts/<id>/
    """
    permission_classes = [IsSellerOrStaff]
    serializer_class = SparePartListingSellerSerializer
    lookup_field = 'id'
    http_method_names = ['get', 'patch', 'head', 'options']

    def patch(self, request, *args, **kwargs):
        if 'stock_quantity' in request.data:
            raise DRFValidationError({
                "stock_quantity": "Direct modification of stock_quantity via update is disabled. Use POST /api/v1/marketplace/parts/<id>/stock/ to adjust stock."
            })
        return super().patch(request, *args, **kwargs)

    def get_queryset(self):
        user = self.request.user
        queryset = SparePartListing.objects.filter(is_active=True).select_related(
            'category', 'seller', 'organisation'
        ).prefetch_related('compatible_variants')
        if not _can_review_marketplace_listings(user):
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()
        return queryset

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        if request.method in ('PATCH', 'PUT'):
            user = request.user
            if not _is_marketplace_effective_admin(user):
                if obj.organisation:
                    member_role = obj.organisation.get_member_role(user)
                    if member_role not in ('OWNER', 'ADMIN'):
                        raise PermissionDenied("Only organisation OWNER or ADMIN may edit listings for this organisation.")
                elif obj.seller != user:
                    raise PermissionDenied("You can only edit your own listings.")

    def perform_update(self, serializer):
        instance = serializer.instance
        update_data = {}
        req_status = self.request.data.get('status')
        if req_status == ListingStatusChoices.PENDING_APPROVAL and instance.status in (
            ListingStatusChoices.DRAFT,
            ListingStatusChoices.REJECTED,
            ListingStatusChoices.CHANGES_REQUESTED,
        ):
            update_data['status'] = ListingStatusChoices.PENDING_APPROVAL
            update_data['submitted_at'] = timezone.now()
            update_data['rejection_reason'] = ""
        elif instance.status in (ListingStatusChoices.REJECTED, ListingStatusChoices.CHANGES_REQUESTED):
            update_data['status'] = ListingStatusChoices.PENDING_APPROVAL
            update_data['submitted_at'] = timezone.now()
            update_data['rejection_reason'] = ""
        elif instance.status == ListingStatusChoices.APPROVED:
            material_fields = {
                'price', 'compare_at_price', 'catalogue_part', 'description', 'name', 'brand', 'mpn', 'oem_numbers',
                'category', 'category_id', 'images', 'primary_image_url',
                'condition', 'compatible_variants'
            }
            has_material_change = False
            for field in material_fields:
                if field in serializer.validated_data:
                    current_val = getattr(instance, field, None)
                    new_val = serializer.validated_data[field]
                    if current_val != new_val:
                        has_material_change = True
                        break
                elif field in self.request.data:
                    has_material_change = True
                    break

            if has_material_change:
                update_data['status'] = ListingStatusChoices.PENDING_APPROVAL
                update_data['submitted_at'] = timezone.now()
                update_data['rejection_reason'] = ""

        # Gate on updates moving to PENDING_APPROVAL
        if update_data.get('status') == ListingStatusChoices.PENDING_APPROVAL:
            target_cat_part = serializer.validated_data.get('catalogue_part', instance.catalogue_part)
            target_variants = serializer.validated_data.get(
                'compatible_variants',
                list(instance.compatible_variants.all())
            )
            conflicts = get_conflicting_variants(target_cat_part, target_variants)
            if conflicts:
                corr_id = getattr(self.request, 'correlation_id', '')
                record_denied_audit_entry(
                    action="listing:submit",
                    resource_type="SparePartListing",
                    resource_id=str(instance.id),
                    reason_code="FITMENT_CONFLICT",
                    correlation_id=corr_id,
                    actor_id=self.request.user.id,
                    metadata={
                        "listing_id": str(instance.id),
                        "conflicting_variant_ids": [c["variant_id"] for c in conflicts],
                    },
                )
                raise DRFValidationError({
                    "compatible_variants": "Listing contains compatible variants that conflict with catalogue records (DOES_NOT_FIT).",
                    "conflicts": conflicts,
                })

        serializer.save(**update_data)


class SellerPartResubmitView(views.APIView):
    """Seller endpoint to submit or resubmit a draft/rejected spare part submission.

    POST /api/v1/marketplace/parts/<id>/resubmit/
    POST /api/v1/marketplace/parts/<id>/submit/
    """
    permission_classes = [IsSellerOrStaff]

    def post(self, request, id):
        user = request.user
        listing = SparePartListing.objects.filter(id=id, is_active=True).first()
        if not listing:
            return Response({"error": "Part listing not found."}, status=status.HTTP_404_NOT_FOUND)

        is_admin = _is_marketplace_effective_admin(user)
        is_seller = listing.seller == user
        is_org_admin = False
        if listing.organisation:
            is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')

        if not (is_admin or is_seller or is_org_admin):
            raise PermissionDenied("You are not authorized to resubmit this spare part. Only the listing seller or organisation OWNER/ADMIN may resubmit.")

        if listing.status == ListingStatusChoices.APPROVED:
            return Response(
                {"error": "This listing is already approved."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if listing.status == ListingStatusChoices.PENDING_APPROVAL:
            return Response(
                {"error": "This listing is already pending approval."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Submission gate: cannot enter PENDING_APPROVAL with CONFLICT
        conflicts = get_conflicting_variants(listing.catalogue_part, listing.compatible_variants.all())
        if conflicts:
            corr_id = getattr(request, 'correlation_id', '')
            record_denied_audit_entry(
                action="listing:submit",
                resource_type="SparePartListing",
                resource_id=str(listing.id),
                reason_code="FITMENT_CONFLICT",
                correlation_id=corr_id,
                actor_id=user.id,
                metadata={
                    "listing_id": str(listing.id),
                    "conflicting_variant_ids": [c["variant_id"] for c in conflicts],
                },
            )
            return Response(
                {
                    "status": "error",
                    "code": 400,
                    "message": "Listing cannot be submitted because it contains compatible variants that conflict with canonical catalogue records (DOES_NOT_FIT).",
                    "details": {
                        "compatible_variants": "Listing contains compatible variants that conflict with catalogue records.",
                        "conflicts": conflicts,
                    },
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        was_draft = listing.status == ListingStatusChoices.DRAFT
        listing.status = ListingStatusChoices.PENDING_APPROVAL
        listing.submitted_at = timezone.now()
        listing.rejection_reason = ""
        listing.save()

        serializer = SparePartListingSellerSerializer(listing, context={'request': request})
        action_msg = "Spare part listing submitted for approval." if was_draft else "Spare part listing resubmitted for approval."
        return Response(
            {
                "status": "success",
                "message": action_msg,
                "listing": serializer.data,
            },
            status=status.HTTP_200_OK,
        )


class PartStockAdjustmentView(views.APIView):
    """Seller endpoint to record manual stock adjustments on a spare part listing.

    POST /api/v1/marketplace/parts/<id>/stock/
    Payload: { delta: int, reason: 'ADJUSTMENT' | 'CORRECTION', note?: str }
    """
    permission_classes = [IsSellerOrStaff]

    def post(self, request, id):
        user = request.user
        listing = SparePartListing.objects.filter(id=id, is_active=True).first()
        if not listing:
            return Response({"error": "Part listing not found."}, status=status.HTTP_404_NOT_FOUND)

        is_admin = _is_marketplace_effective_admin(user)
        is_seller = listing.seller == user
        is_org_admin = False
        if listing.organisation:
            is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')

        if not (is_admin or is_seller or is_org_admin):
            if listing.organisation:
                raise PermissionDenied("Only organisation OWNER or ADMIN may adjust stock for this organisation.")
            raise PermissionDenied("You can only adjust stock for your own listings.")

        serializer = StockAdjustmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        delta = serializer.validated_data['delta']
        reason = serializer.validated_data['reason']
        note = serializer.validated_data.get('note', '')

        try:
            movement = adjust_stock(
                listing=listing,
                delta=delta,
                reason=reason,
                actor=user,
                note=note,
            )
        except DjangoValidationError as exc:
            msg = exc.messages[0] if hasattr(exc, 'messages') and exc.messages else str(exc)
            raise DRFValidationError({"stock_quantity": msg})

        return Response(
            {
                "status": "success",
                "message": "Stock adjusted successfully.",
                "movement": StockMovementSerializer(movement).data,
                "listing": SparePartListingSellerSerializer(listing, context={'request': request}).data,
            },
            status=status.HTTP_200_OK,
        )


class PartStockHistoryView(views.APIView):
    """Seller endpoint to view stock movement audit history for a spare part listing.

    GET /api/v1/marketplace/parts/<id>/stock-history/
    """
    permission_classes = [IsSellerOrStaff]

    def get(self, request, id):
        user = request.user
        listing = SparePartListing.objects.filter(id=id, is_active=True).first()
        if not listing:
            return Response({"error": "Part listing not found."}, status=status.HTTP_404_NOT_FOUND)

        is_admin = _can_review_marketplace_listings(user)
        is_seller = listing.seller == user
        is_org_admin = False
        if listing.organisation:
            is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')

        if not (is_admin or is_seller or is_org_admin):
            if listing.organisation:
                raise PermissionDenied("Only organisation OWNER or ADMIN may view stock history for this organisation.")
            raise PermissionDenied("You can only view stock history for your own listings.")

        movements = listing.stock_movements.all().select_related('actor').order_by('-created_at')
        serializer = StockMovementSerializer(movements, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class PartPriceHistoryView(views.APIView):
    """Seller endpoint to view price modification audit history for a spare part listing.

    GET /api/v1/marketplace/parts/<id>/price-history/
    """
    permission_classes = [IsSellerOrStaff]

    def get(self, request, id):
        user = request.user
        listing = SparePartListing.objects.filter(id=id, is_active=True).first()
        if not listing:
            return Response({"error": "Part listing not found."}, status=status.HTTP_404_NOT_FOUND)

        is_admin = _can_review_marketplace_listings(user)
        is_seller = listing.seller == user
        is_org_admin = False
        if listing.organisation:
            is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')

        if not (is_admin or is_seller or is_org_admin):
            if listing.organisation:
                raise PermissionDenied("Only organisation OWNER or ADMIN may view price history for this organisation.")
            raise PermissionDenied("You can only view price history for your own listings.")

        price_changes = listing.price_changes.all().select_related('actor', 'listing').order_by('-created_at')
        serializer = PriceChangeSerializer(price_changes, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class LowStockPartListView(generics.ListAPIView):
    """Seller endpoint to view spare part inventory at or below low stock threshold.

    GET /api/v1/marketplace/parts/low-stock/
    """
    permission_classes = [IsSellerOrStaff]
    serializer_class = SparePartListingSellerSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = SparePartListing.objects.filter(
            is_active=True,
            stock_quantity__lte=F('low_stock_threshold'),
        ).select_related('category', 'seller', 'organisation').prefetch_related('compatible_variants')

        if not _can_review_marketplace_listings(user):
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())

        return queryset


# =====================================================================
# 3. Admin Moderation & Approval Queues
# =====================================================================

class AdminVehicleListingListView(generics.ListAPIView):
    """Admin endpoint to inspect all submitted vehicle listings in the review queue.

    GET /api/v1/marketplace/admin/vehicles/?status=PENDING_APPROVAL
    """
    permission_classes = [IsPlatformStaff, HasPermission('listing.review')]
    serializer_class = VehicleListingSellerSerializer

    def get_queryset(self):
        queryset = VehicleListing.objects.all().select_related(
            'make', 'model', 'variant', 'seller', 'organisation', 'reviewed_by'
        )
        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())
        return queryset


class AdminVehicleListingDetailView(generics.RetrieveAPIView):
    """Admin endpoint to inspect full details of any vehicle listing in the review queue.

    GET /api/v1/marketplace/admin/vehicles/<id>/
    """
    permission_classes = [IsPlatformStaff, HasPermission('listing.review')]
    serializer_class = VehicleListingSellerSerializer
    lookup_field = 'id'
    queryset = VehicleListing.objects.all().select_related(
        'make', 'model', 'variant', 'seller', 'organisation', 'reviewed_by'
    )


class AdminVehicleListingReviewView(views.APIView):
    """Admin endpoint to approve, reject, or request changes on a vehicle listing.

    POST /api/v1/marketplace/admin/vehicles/<id>/review/
    """
    permission_classes = [IsPlatformStaff, HasPermission('listing.review')]

    def post(self, request, id):
        listing = VehicleListing.objects.filter(id=id).first()
        if not listing:
            return Response({"error": "Vehicle listing not found."}, status=status.HTTP_404_NOT_FOUND)

        # Self-approval protection: Admins cannot approve their own inventory submissions
        if listing.seller == request.user and not request.user.is_superuser:
            return Response(
                {"error": "Self-approval violation: You cannot review or approve your own vehicle listing."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ListingReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data['action']
        rejection_reason = serializer.validated_data.get('rejection_reason', '')
        admin_notes = serializer.validated_data.get('admin_notes', '')

        if action == 'APPROVE':
            listing.status = ListingStatusChoices.APPROVED
            listing.rejection_reason = ""
        elif action == 'REJECT':
            listing.status = ListingStatusChoices.REJECTED
            listing.rejection_reason = rejection_reason
        elif action == 'REQUEST_CHANGES':
            listing.status = ListingStatusChoices.CHANGES_REQUESTED
            listing.rejection_reason = rejection_reason

        listing.reviewed_by = request.user
        listing.reviewed_at = timezone.now()
        if admin_notes:
            listing.admin_notes = admin_notes
        listing.save()

        corr_id = getattr(request, 'correlation_id', '')
        event_type_map = {
            'APPROVE': 'listing.approved',
            'REJECT': 'listing.rejected',
            'REQUEST_CHANGES': 'listing.changes_requested',
        }
        action_map = {
            'APPROVE': 'listing:approve',
            'REJECT': 'listing:reject',
            'REQUEST_CHANGES': 'listing:request_changes',
        }
        record_audit_entry(
            event_type=event_type_map.get(action, 'listing.reviewed'),
            action=action_map.get(action, 'listing:review'),
            resource_type='VehicleListing',
            resource_id=str(listing.id),
            actor_id=request.user.id,
            correlation_id=corr_id,
            metadata={
                'title': listing.title,
                'seller_id': str(listing.seller_id),
                'action': action,
                'reason': rejection_reason,
            },
        )

        detail_serializer = VehicleListingSellerSerializer(listing, context={'request': request})
        return Response(
            {
                "status": "success",
                "message": f"Vehicle listing {action.lower()}d successfully.",
                "listing": detail_serializer.data,
            },
            status=status.HTTP_200_OK,
        )


class AdminPartListingListView(generics.ListAPIView):
    """Admin endpoint to inspect all submitted spare part listings in the review queue.

    GET /api/v1/marketplace/admin/parts/?status=PENDING_APPROVAL
    """
    permission_classes = [IsPlatformStaff, HasPermission('listing.review')]
    serializer_class = AdminPartListingReviewSerializer

    def get_queryset(self):
        queryset = SparePartListing.objects.all().select_related(
            'category', 'seller', 'organisation', 'reviewed_by', 'catalogue_part'
        ).prefetch_related('compatible_variants')
        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())
        return queryset


class AdminPartListingDetailView(generics.RetrieveAPIView):
    """Admin endpoint to inspect full details of any spare part listing in the review queue.

    GET /api/v1/marketplace/admin/parts/<id>/
    """
    permission_classes = [IsPlatformStaff, HasPermission('listing.review')]
    serializer_class = AdminPartListingReviewSerializer
    lookup_field = 'id'
    queryset = SparePartListing.objects.all().select_related(
        'category', 'seller', 'organisation', 'reviewed_by', 'catalogue_part'
    ).prefetch_related('compatible_variants')


class AdminPartListingReviewView(views.APIView):
    """Admin endpoint to approve, reject, or request changes on a spare part listing.

    POST /api/v1/marketplace/admin/parts/<id>/review/
    """
    permission_classes = [IsPlatformStaff, HasPermission('listing.review')]

    def post(self, request, id):
        listing = SparePartListing.objects.filter(id=id).first()
        if not listing:
            return Response({"error": "Spare part listing not found."}, status=status.HTTP_404_NOT_FOUND)

        # Self-approval protection
        if listing.seller == request.user and not request.user.is_superuser:
            return Response(
                {"error": "Self-approval violation: You cannot review or approve your own spare part listing."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = ListingReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        action = serializer.validated_data['action']
        rejection_reason = serializer.validated_data.get('rejection_reason', '')
        admin_notes = serializer.validated_data.get('admin_notes', '')

        if action == 'APPROVE':
            conflicts = get_conflicting_variants(listing.catalogue_part, listing.compatible_variants.all())
            if conflicts:
                return Response(
                    {
                        "status": "error",
                        "code": 400,
                        "message": "Cannot approve listing with conflicting fitment records.",
                        "details": {
                            "compatible_variants": "Listing contains compatible variants that conflict with catalogue records (DOES_NOT_FIT).",
                            "conflicts": conflicts,
                        },
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            listing.status = ListingStatusChoices.APPROVED
            listing.rejection_reason = ""
        elif action == 'REJECT':
            listing.status = ListingStatusChoices.REJECTED
            listing.rejection_reason = rejection_reason
        elif action == 'REQUEST_CHANGES':
            listing.status = ListingStatusChoices.CHANGES_REQUESTED
            listing.rejection_reason = rejection_reason

        listing.reviewed_by = request.user
        listing.reviewed_at = timezone.now()
        if admin_notes:
            listing.admin_notes = admin_notes
        listing.save()

        corr_id = getattr(request, 'correlation_id', '')
        event_type_map = {
            'APPROVE': 'listing.approved',
            'REJECT': 'listing.rejected',
            'REQUEST_CHANGES': 'listing.changes_requested',
        }
        action_map = {
            'APPROVE': 'listing:approve',
            'REJECT': 'listing:reject',
            'REQUEST_CHANGES': 'listing:request_changes',
        }
        record_audit_entry(
            event_type=event_type_map.get(action, 'listing.reviewed'),
            action=action_map.get(action, 'listing:review'),
            resource_type='SparePartListing',
            resource_id=str(listing.id),
            actor_id=request.user.id,
            correlation_id=corr_id,
            metadata={
                'title': listing.name,
                'seller_id': str(listing.seller_id),
                'action': action,
                'reason': rejection_reason,
            },
        )

        detail_serializer = AdminPartListingReviewSerializer(listing, context={'request': request})
        return Response(
            {
                "status": "success",
                "message": f"Spare part listing {action.lower()}d successfully.",
                "listing": detail_serializer.data,
            },
            status=status.HTTP_200_OK,
        )


# =====================================================================
# 4. Buyer Favourites APIs
# =====================================================================

class BuyerFavouriteVehicleListCreateView(generics.ListCreateAPIView):
    """List or add approved vehicles to the authenticated buyer's favourites list.

    GET /api/v1/marketplace/favourites/
    POST /api/v1/marketplace/favourites/
    """
    permission_classes = [permissions.IsAuthenticated, IsBuyer]
    serializer_class = BuyerFavouriteVehicleSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        presentment_country = _resolve_presentment_country_param(self.request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        return ctx

    def get_queryset(self):
        # Strict user isolation: Buyer only views their own favourites
        # select_related prevents N+1 queries when loading nested vehicle details
        return BuyerFavouriteVehicle.objects.filter(
            user=self.request.user,
        ).select_related(
            'vehicle',
            'vehicle__make',
            'vehicle__model',
            'vehicle__variant',
            'vehicle__seller',
            'vehicle__organisation',
        )

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        vehicle = serializer.validated_data['vehicle']

        # Determine ownership strictly from authenticated user, never from client input.
        # Idempotent addition: prevents duplicate database records upon repeated requests.
        favourite, created = BuyerFavouriteVehicle.objects.get_or_create(
            user=request.user,
            vehicle=vehicle,
        )
        out_serializer = self.get_serializer(favourite)
        status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(out_serializer.data, status=status_code)


class BuyerFavouriteVehicleDetailView(views.APIView):
    """Retrieve or remove a vehicle from the authenticated buyer's favourites.

    GET /api/v1/marketplace/favourites/<id>/
    DELETE /api/v1/marketplace/favourites/<id>/
    Supports looking up either by favourite record ID or by vehicle ID.
    """
    permission_classes = [permissions.IsAuthenticated, IsBuyer]

    def get(self, request, id):
        fav = BuyerFavouriteVehicle.objects.filter(user=request.user).filter(
            Q(id=id) | Q(vehicle_id=id)
        ).select_related(
            'vehicle',
            'vehicle__make',
            'vehicle__model',
            'vehicle__variant',
            'vehicle__seller',
            'vehicle__organisation',
        ).first()

        if not fav:
            raise Http404("Favourite vehicle not found.")

        ctx = {'request': request}
        presentment_country = _resolve_presentment_country_param(request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        serializer = BuyerFavouriteVehicleSerializer(fav, context=ctx)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def delete(self, request, id):
        fav = BuyerFavouriteVehicle.objects.filter(user=request.user).filter(
            Q(id=id) | Q(vehicle_id=id)
        ).first()

        if fav:
            fav.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        # Object-level isolation check:
        # If this favourite exists but belongs to another buyer, return 404 (prevent access/deletion)
        other_fav = BuyerFavouriteVehicle.objects.filter(
            Q(id=id) | Q(vehicle_id=id)
        ).exclude(user=request.user).first()

        if other_fav:
            return Response(
                {"detail": "Favourite vehicle not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Safe repeated removal: if already removed, return 204 No Content
        return Response(status=status.HTTP_204_NO_CONTENT)


class BuyerFavouritePartListCreateView(generics.ListCreateAPIView):
    """List or add approved spare parts to the authenticated buyer's favourites list.

    GET /api/v1/marketplace/favourites/parts/
    POST /api/v1/marketplace/favourites/parts/
    """
    permission_classes = [permissions.IsAuthenticated, IsBuyer]
    serializer_class = BuyerFavouritePartSerializer

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        presentment_country = _resolve_presentment_country_param(self.request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        return ctx

    def get_queryset(self):
        from django.db.models import Prefetch
        from apps.onboarding.models import SellerApplication, SellerApplicationStatusChoices

        # Strict user isolation: Buyer only views their own favourites
        # select_related + prefetch_related prevents N+1 queries when loading nested spare part details
        return BuyerFavouritePart.objects.filter(
            user=self.request.user,
        ).select_related(
            'part',
            'part__category',
            'part__seller',
            'part__organisation',
            'part__organisation__workshop_profile',
        ).prefetch_related(
            'part__compatible_variants',
            Prefetch(
                'part__seller__seller_applications',
                queryset=SellerApplication.objects.filter(
                    status=SellerApplicationStatusChoices.APPROVED
                ).order_by('-created_at'),
                to_attr='_prefetched_approved_seller_apps',
            ),
        ).order_by('-created_at')

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        part = serializer.validated_data['part']

        # Determine ownership strictly from authenticated user, never from client input.
        # Idempotent addition: prevents duplicate database records upon repeated requests.
        favourite, created = BuyerFavouritePart.objects.get_or_create(
            user=request.user,
            part=part,
        )
        out_serializer = self.get_serializer(favourite)
        status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(out_serializer.data, status=status_code)


class BuyerFavouritePartDetailView(views.APIView):
    """Retrieve or remove a spare part from the authenticated buyer's favourites.

    GET /api/v1/marketplace/favourites/parts/<id>/
    DELETE /api/v1/marketplace/favourites/parts/<id>/
    Supports looking up either by favourite record ID or by part ID.
    """
    permission_classes = [permissions.IsAuthenticated, IsBuyer]

    def get(self, request, id):
        fav = BuyerFavouritePart.objects.filter(user=request.user).filter(
            Q(id=id) | Q(part_id=id)
        ).select_related(
            'part',
            'part__category',
            'part__seller',
            'part__organisation',
        ).first()

        if not fav:
            raise Http404("Favourite part not found.")

        ctx = {'request': request}
        presentment_country = _resolve_presentment_country_param(request)
        if presentment_country:
            ctx['presentment_country'] = presentment_country
        serializer = BuyerFavouritePartSerializer(fav, context=ctx)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def delete(self, request, id):
        fav = BuyerFavouritePart.objects.filter(user=request.user).filter(
            Q(id=id) | Q(part_id=id)
        ).first()

        if fav:
            fav.delete()
            return Response(status=status.HTTP_204_NO_CONTENT)

        # Object-level isolation check:
        # If this favourite exists but belongs to another buyer, return 404 (prevent access/deletion)
        other_fav = BuyerFavouritePart.objects.filter(
            Q(id=id) | Q(part_id=id)
        ).exclude(user=request.user).first()

        if other_fav:
            return Response(
                {"detail": "Favourite part not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Safe repeated removal: if already removed, return 204 No Content
        return Response(status=status.HTTP_204_NO_CONTENT)


class MarketplaceImageUploadView(views.APIView):
    """Secure endpoint for uploading listing and catalogue photos from a seller's computer.

    POST /api/v1/marketplace/upload-image/
    DELETE /api/v1/marketplace/upload-image/
    """
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    permission_classes = [IsSellerOrStaff]

    def post(self, request, *args, **kwargs):
        # 1. Gather files from multipart request
        files = request.FILES.getlist('files')
        if not files:
            files = request.FILES.getlist('file')

        if not files:
            raise DRFValidationError({"file": "No image file provided. Please attach an image under 'file' or 'files'."})

        # 2. Check listing ownership & photo limit if listing_id is supplied
        listing_type = request.data.get('listing_type', '').lower().strip()
        listing_id = request.data.get('listing_id', '').strip()

        if listing_id:
            user = request.user
            is_admin = _is_marketplace_effective_admin(user)

            if listing_type == 'vehicle':
                listing = VehicleListing.objects.filter(id=listing_id, is_active=True).first()
                if not listing:
                    raise NotFound("Vehicle listing not found.")
                is_owner = listing.seller_id == user.id
                is_org_admin = False
                if listing.organisation_id:
                    is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')
                if not (is_admin or is_owner or is_org_admin):
                    raise PermissionDenied("You do not have permission to upload photos for this listing.")
                existing_count = len(listing.images or [])
                if existing_count + len(files) > 10:
                    raise DRFValidationError({"file": f"Listing already has {existing_count} photos. Adding {len(files)} would exceed the maximum limit of 10 photos."})
            elif listing_type == 'part':
                listing = SparePartListing.objects.filter(id=listing_id, is_active=True).first()
                if not listing:
                    raise NotFound("Spare part listing not found.")
                is_owner = listing.seller_id == user.id
                is_org_admin = False
                if listing.organisation_id:
                    is_org_admin = listing.organisation.get_member_role(user) in ('OWNER', 'ADMIN')
                if not (is_admin or is_owner or is_org_admin):
                    raise PermissionDenied("You do not have permission to upload photos for this listing.")
                existing_count = len(listing.images or [])
                if existing_count + len(files) > 10:
                    raise DRFValidationError({"file": f"Listing already has {existing_count} photos. Adding {len(files)} would exceed the maximum limit of 10 photos."})
        else:
            if len(files) > 10:
                raise DRFValidationError({"file": f"Cannot upload more than 10 images at once. Provided: {len(files)}."})

        # 3. Validate each file (size, extension, and binary magic bytes)
        max_size = getattr(settings, 'MAX_UPLOAD_SIZE_BYTES', 5 * 1024 * 1024)
        allowed_extensions = {'.jpg', '.jpeg', '.png', '.webp'}
        validated_files = []

        for f in files:
            if f.size > max_size:
                raise DRFValidationError({"file": f"File '{f.name}' exceeds the maximum allowed size of {max_size // (1024 * 1024)}MB."})

            ext = os.path.splitext(f.name)[1].lower()
            if ext not in allowed_extensions:
                raise DRFValidationError({"file": f"File '{f.name}' has an unsupported extension '{ext}'. Allowed formats are JPEG, PNG, and WebP."})

            # Inspect magic bytes to prevent spoofed/malicious file uploads
            pos = f.tell() if hasattr(f, 'tell') else 0
            header = f.read(32)
            if hasattr(f, 'seek'):
                f.seek(pos)

            is_jpeg = header.startswith(b'\xff\xd8\xff')
            is_png = header.startswith(b'\x89PNG\r\n\x1a\n')
            is_webp = len(header) >= 12 and header.startswith(b'RIFF') and header[8:12] == b'WEBP'

            if not (is_jpeg or is_png or is_webp):
                raise DRFValidationError({"file": f"File '{f.name}' contains invalid or corrupted image data. Allowed types are genuine JPEG, PNG, and WebP images."})

            canonical_ext = '.jpg' if is_jpeg else ('.png' if is_png else '.webp')
            validated_files.append((f, canonical_ext))

        # 4. Save validated files to default storage under safe unique names
        category = listing_type if listing_type in ('vehicle', 'part', 'catalogue') else 'marketplace'
        year_month = timezone.now().strftime("%Y/%m")
        uploaded_results = []

        for f, canonical_ext in validated_files:
            unique_id = uuid.uuid4().hex
            storage_path = f"uploads/{category}s/{year_month}/{unique_id}{canonical_ext}"
            saved_name = default_storage.save(storage_path, f)
            storage_url = default_storage.url(saved_name)
            absolute_url = request.build_absolute_uri(storage_url)

            uploaded_results.append({
                "id": unique_id,
                "url": storage_url,
                "absolute_url": absolute_url,
                "relative_url": storage_url,
                "filename": f.name,
                "size": f.size,
                "content_type": f"image/{canonical_ext.lstrip('.')}",
            })

        # 5. Build structured response
        if len(uploaded_results) == 1:
            first = uploaded_results[0]
            response_data = {
                "status": "success",
                "id": first["id"],
                "url": first["url"],
                "absolute_url": first["absolute_url"],
                "relative_url": first["relative_url"],
                "filename": first["filename"],
                "size": first["size"],
                "content_type": first["content_type"],
                "images": uploaded_results,
            }
        else:
            response_data = {
                "status": "success",
                "count": len(uploaded_results),
                "images": uploaded_results,
            }

        return Response(response_data, status=status.HTTP_201_CREATED)

    def delete(self, request, *args, **kwargs):
        url = request.data.get('url') or request.query_params.get('url', '')
        if not url:
            return Response({"error": "Missing 'url' parameter for deletion."}, status=status.HTTP_400_BAD_REQUEST)

        # Security check: forbid directory traversal
        if ".." in url:
            return Response({"error": "Invalid file path."}, status=status.HTTP_400_BAD_REQUEST)

        clean_path = url
        if "/media/" in clean_path:
            clean_path = clean_path.split("/media/", 1)[1]
        elif clean_path.startswith("/"):
            clean_path = clean_path.lstrip("/")

        if not clean_path.startswith("uploads/"):
            return Response({"error": "Only uploaded marketplace images may be deleted."}, status=status.HTTP_400_BAD_REQUEST)

        if default_storage.exists(clean_path):
            default_storage.delete(clean_path)

        return Response({"status": "success", "message": "Image deleted successfully."}, status=status.HTTP_200_OK)


class GSTOptionsView(views.APIView):
    """Public / Seller endpoint returning official automotive HSN classifications and valid GST rates."""
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        from apps.marketplace.tax import get_all_hsn_options
        options = get_all_hsn_options()
        return Response({
            "status": "success",
            "count": len(options),
            "hsn_options": options,
            "standard_slabs": ["5.00", "12.00", "18.00", "28.00"],
        }, status=status.HTTP_200_OK)


class OrderCheckoutView(views.APIView):
    """Recalculates GST strictly on the backend and creates an immutable purchase order.

    POST /api/v1/marketplace/orders/checkout/
    Payload: {
        items: [{ listing_id: UUID, quantity: int }],
        place_of_supply?: str (e.g. "MH", "KA", "DL"),
        currency?: str (default "INR"),
        preview_only?: bool (if true, calculates and returns breakdown without persisting order)
    }
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        import re
        from apps.marketplace.serializers import CheckoutPayloadSerializer, OrderSerializer
        from apps.marketplace.models import Order, OrderItem, OrderStatusChoices
        from apps.marketplace.tax import calculate_gst_breakdown, quantize_currency
        from decimal import Decimal
        from django.db import IntegrityError

        serializer = CheckoutPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        items_data = data['items']
        place_of_supply = data.get('place_of_supply', '').strip()
        currency = data.get('currency', 'INR').strip().upper()
        preview_only = bool(request.data.get('preview_only', False)) or ('calculate' in request.path)

        if not items_data:
            return Response({"error": "At least one item is required for checkout."}, status=status.HTTP_400_BAD_REQUEST)

        buyer = request.user

        # Auto-expire stale abandoned online orders to release held stock
        try:
            PaymentService.expire_stale_pending_orders()
        except Exception as exc:
            logger.warning("Could not auto-expire stale orders: %s", str(exc))

        # 1. Idempotency Guard (early replay check)
        idempotency_key = (
            request.headers.get('Idempotency-Key')
            or request.headers.get('X-Idempotency-Key')
            or data.get('idempotency_key', '')
        ).strip()

        if not preview_only and idempotency_key:
            existing_order = Order.objects.filter(buyer=buyer, idempotency_key=idempotency_key).first()
            if existing_order:
                payment_session = None
                if existing_order.payment_method == PaymentMethodChoices.ONLINE and existing_order.payment_status != PaymentStatusChoices.PAID:
                    try:
                        return_url = data.get('return_url') or request.data.get('return_url')
                        cancel_url = data.get('cancel_url') or request.data.get('cancel_url')
                        payment_session = PaymentService.create_payment_session(
                            existing_order,
                            return_url=return_url,
                            cancel_url=cancel_url,
                        )
                    except Exception as exc:
                        logger.warning("Could not create payment session during idempotency replay: %s", str(exc))
                        payment_session = {"error": str(exc), "is_available": False}
                return Response(
                    {
                        "status": "success",
                        "message": "Order already processed (idempotent replay).",
                        "replayed": True,
                        "order": OrderSerializer(existing_order).data,
                        "payment_session": payment_session,
                    },
                    status=status.HTTP_200_OK,
                )

        # 2. Consolidate requested quantities across duplicate listing items
        consolidated_items = {}
        for item in items_data:
            lid = item['listing_id']
            qty = item['quantity']
            if qty <= 0:
                return Response(
                    {"error": f"Quantity must be at least 1."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            consolidated_items[lid] = consolidated_items.get(lid, 0) + qty

        # Early check: ensure all requested items exist as SparePartListing (returns 404 if missing or vehicle)
        for listing_id in consolidated_items.keys():
            if not SparePartListing.objects.filter(id=listing_id, is_active=True).exists():
                return Response(
                    {"error": f"Spare part listing with ID {listing_id} not found or inactive."},
                    status=status.HTTP_404_NOT_FOUND,
                )

        from apps.marketplace.pricing import (
            PriceCalculationError,
            normalize_destination_country,
            get_required_currency_for_country,
            resolve_authoritative_unit_price,
            calculate_item_tax_breakdown,
        )

        # Shipping & Contact fields (resolve from buyer-owned DeliveryAddress when shipping_address_id is provided)
        from apps.identity.models import DeliveryAddress
        shipping_address_id = data.get('shipping_address_id')
        selected_address = None
        if shipping_address_id:
            selected_address = DeliveryAddress.objects.filter(
                id=shipping_address_id,
                user=buyer,
            ).first()
            if not selected_address:
                return Response(
                    {
                        "status": "error",
                        "code": "DELIVERY_ADDRESS_NOT_FOUND",
                        "error": "Selected delivery address was not found.",
                    },
                    status=status.HTTP_404_NOT_FOUND,
                )
            shipping_name = selected_address.recipient_name.strip()
            shipping_phone = selected_address.phone_number.strip()
            shipping_address_line1 = selected_address.address_line1.strip()
            shipping_address_line2 = selected_address.address_line2.strip()
            shipping_city = selected_address.city.strip()
            shipping_state = selected_address.state.strip() or place_of_supply
            place_of_supply = selected_address.state.strip() or place_of_supply
            shipping_postal_code = selected_address.postal_code.strip()
            shipping_country_input = (selected_address.country or selected_address.country_code).strip()
        else:
            shipping_name = data.get('shipping_name', '').strip()
            shipping_phone = data.get('shipping_phone', '').strip()
            shipping_address_line1 = data.get('shipping_address_line1', '').strip()
            shipping_address_line2 = data.get('shipping_address_line2', '').strip()
            shipping_city = data.get('shipping_city', '').strip()
            shipping_state = data.get('shipping_state', '').strip() or place_of_supply
            shipping_postal_code = data.get('shipping_postal_code', '').strip()
            shipping_country_input = data.get('shipping_country', '').strip() or request.data.get('shipping_country', '').strip()
        payment_method = data.get('payment_method', PaymentMethodChoices.ONLINE)

        # Destination Country & Required Currency Resolution
        explicit_currency = (data.get('currency', '') or request.data.get('currency', '')).strip().upper()
        # ENG-03: an explicit delivery country is required for preview and order creation. There is no
        # implicit India/UK fallback; this check runs before any order, payment record or stock change.
        if not shipping_country_input:
            return Response(
                {
                    "status": "error",
                    "code": "DELIVERY_COUNTRY_REQUIRED",
                    "error": "A delivery country is required.",
                    "field_errors": {"shipping_country": "A delivery country is required."},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        shipping_country_raw = shipping_country_input

        try:
            country_code, canonical_country = normalize_destination_country(shipping_country_raw)
        except PriceCalculationError as e:
            return Response(
                {
                    "status": "error",
                    "code": "UNSUPPORTED_CHECKOUT_COUNTRY",
                    "error": str(e),
                    "field_errors": {"shipping_country": str(e)},
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        shipping_country = canonical_country
        required_currency = get_required_currency_for_country(country_code)

        if explicit_currency and explicit_currency != required_currency:
            if country_code == 'GB':
                return Response(
                    {"error": f"{explicit_currency} currency cannot be used for delivery to the United Kingdom. UK orders must use GBP."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            elif country_code == 'IN':
                return Response(
                    {"error": f"{explicit_currency} currency cannot be used for delivery to India. India orders must use INR."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            else:
                return Response(
                    {"error": f"{explicit_currency} currency cannot be used for delivery to {canonical_country}. {canonical_country} orders must use {required_currency}."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

        currency = required_currency

        # Resolve B2B Dealer Eligibility
        from apps.marketplace.b2b_pricing_service import DealerPricingService
        b2b_org_id = data.get('organisation_id') or request.data.get('organisation_id')
        is_dealer_eligible, dealer_ineligibility_reason, dealer_org, dealer_profile, dealer_tier = (
            DealerPricingService.evaluate_dealer_eligibility(
                user=buyer,
                organisation_id=b2b_org_id,
            )
        )

        if b2b_org_id and not is_dealer_eligible:
            return Response(
                {
                    "status": "error",
                    "code": "DEALER_ORGANISATION_UNAUTHORIZED",
                    "error": dealer_ineligibility_reason or "You are not authorized to purchase on behalf of this organisation.",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            with transaction.atomic():
                calculated_items = []
                subtotal_taxable = Decimal('0.00')
                cgst_total = Decimal('0.00')
                sgst_total = Decimal('0.00')
                igst_total = Decimal('0.00')
                tax_total = Decimal('0.00')
                grand_total = Decimal('0.00')
                total_dealer_discount = Decimal('0.00')

                from platform_core.regional.specs import get_country_spec

                spec_for_pos = get_country_spec(country_code)
                effective_place_of_supply = shipping_state or place_of_supply or spec_for_pos.default_jurisdiction

                for listing_id, qty in consolidated_items.items():
                    if preview_only:
                        listing = SparePartListing.objects.filter(id=listing_id, is_active=True).first()
                    else:
                        listing = SparePartListing.objects.select_for_update().filter(id=listing_id, is_active=True).first()

                    if not listing:
                        return Response(
                            {"error": f"Spare part listing with ID {listing_id} not found or inactive."},
                            status=status.HTTP_404_NOT_FOUND,
                        )

                    if listing.status != ListingStatusChoices.APPROVED:
                        return Response(
                            {"error": f"Part '{listing.name}' ({listing.mpn}) is not available for purchase (status: {listing.status})."},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    if listing.stock_quantity < qty:
                        return Response(
                            {
                                "error": f"Insufficient stock for '{listing.name}'. Available: {listing.stock_quantity}, requested: {qty}."
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    # Authoritative server-side pricing and cross-currency conversion
                    try:
                        base_unit_price, orig_currency, is_converted = resolve_authoritative_unit_price(
                            listing=listing,
                            destination_currency=currency,
                            destination_country=shipping_country,
                        )
                    except PriceCalculationError as e:
                        return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

                    # B2B Dealer Pricing & Volume Discounts evaluation
                    dealer_pricing_calc = DealerPricingService.calculate_item_price(
                        listing=listing,
                        quantity=qty,
                        user=buyer,
                        organisation_id=dealer_org.id if dealer_org else b2b_org_id,
                        destination_currency=currency,
                        destination_country=shipping_country,
                    )

                    if not dealer_pricing_calc["moq_satisfied"]:
                        return Response(
                            {
                                "status": "error",
                                "code": "MINIMUM_ORDER_QUANTITY_NOT_MET",
                                "error": f"Minimum order quantity for '{listing.name}' is {dealer_pricing_calc['minimum_order_quantity']} (requested: {qty}).",
                                "minimum_order_quantity": dealer_pricing_calc['minimum_order_quantity'],
                                "requested_quantity": qty,
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                    retail_unit_price = dealer_pricing_calc["retail_unit_price"]
                    effective_unit_price = dealer_pricing_calc["dealer_unit_price"]
                    discount_amount_per_unit = dealer_pricing_calc["discount_amount_per_unit"]
                    total_item_discount = dealer_pricing_calc["total_discount_amount"]
                    pricing_tier_code = dealer_pricing_calc["applied_tier"] or ""

                    pricing_rule_snapshot = {
                        "rule_id": dealer_pricing_calc["applied_rule_id"],
                        "rule_name": dealer_pricing_calc["applied_rule_name"],
                        "precedence_level": dealer_pricing_calc["precedence_level"],
                        "discount_percentage": str(dealer_pricing_calc["discount_percentage"]),
                        "discount_amount_per_unit": str(discount_amount_per_unit),
                        "retail_unit_price": str(retail_unit_price),
                        "dealer_unit_price": str(effective_unit_price),
                        "tier_code": pricing_tier_code,
                    } if dealer_pricing_calc["is_dealer_pricing_applied"] else {}

                    total_dealer_discount += total_item_discount
                    unit_price = effective_unit_price

                    seller_state = ""
                    if listing.organisation and listing.organisation.jurisdiction:
                        seller_state = listing.organisation.jurisdiction

                    tax_calc = calculate_item_tax_breakdown(
                        unit_price=unit_price,
                        quantity=qty,
                        listing=listing,
                        country_code=country_code,
                        place_of_supply=place_of_supply,
                        seller_state=seller_state,
                        shipping_state=shipping_state,
                        shipping_city=shipping_city,
                    )

                    line_taxable = tax_calc["taxable_amount"]
                    line_gst = tax_calc["tax_amount"]
                    line_cgst = tax_calc["cgst_amount"]
                    line_sgst = tax_calc["sgst_amount"]
                    line_igst = tax_calc["igst_amount"]
                    line_total = tax_calc["total_amount"]
                    effective_place_of_supply = tax_calc["effective_place_of_supply"]
                    gst_rate = tax_calc["gst_rate"]

                    subtotal_taxable += line_taxable
                    cgst_total += line_cgst
                    sgst_total += line_sgst
                    igst_total += line_igst
                    tax_total += line_gst
                    grand_total += line_total

                    calculated_items.append({
                        "listing": listing,
                        "seller_id": str(listing.seller_id) if getattr(listing, 'seller_id', None) else None,
                        "item_type": "PART",
                        "title": listing.name,
                        "brand": listing.brand,
                        "mpn": listing.mpn,
                        "hsn_code": listing.hsn_code,
                        "gst_rate": gst_rate,
                        "is_tax_verified": listing.is_tax_verified,
                        "unit_price": unit_price,
                        "base_unit_price": base_unit_price,
                        "orig_currency": orig_currency,
                        "is_converted": is_converted,
                        "source_price": listing.price,
                        "retail_unit_price": retail_unit_price,
                        "discount_amount": discount_amount_per_unit,
                        "pricing_tier": pricing_tier_code,
                        "pricing_rule_snapshot": pricing_rule_snapshot,
                        "quantity": qty,
                        "taxable_amount": line_taxable,
                        "cgst_amount": line_cgst,
                        "sgst_amount": line_sgst,
                        "igst_amount": line_igst,
                        "tax_amount": line_gst,
                        "total_amount": line_total,
                        "tax_calc": tax_calc,
                    })

                available_payment_methods = PaymentService.get_available_payment_methods(
                    country=shipping_country,
                    currency=currency,
                    amount=grand_total,
                    user=buyer,
                    organisation_id=b2b_org_id or (str(dealer_org.id) if dealer_org else None),
                )

                # Authoritative statutory order-level tax engine determination & immutable snapshot
                from platform_core.tax.models_data import TaxTransactionContext, TaxLineInput
                from platform_core.tax.engine import TaxEngineService
                from platform_core.tax.choices import DocumentType, TaxScheme, TaxType
                from platform_core.tax.supplier_resolver import resolve_marketplace_supplier_tax_context

                # Check if order contains items from multiple distinct sellers with differing tax profiles
                distinct_seller_contexts = {
                    (
                        ci["seller_id"],
                        ci["tax_calc"]["context"].supplier_jurisdiction,
                        ci["tax_calc"]["context"].supplier_registration_state,
                        ci["tax_calc"]["context"].can_collect_tax,
                    )
                    for ci in calculated_items
                }
                is_multi_seller = len(distinct_seller_contexts) > 1

                if not is_multi_seller and calculated_items:
                    # Single seller order: compute transaction tax using seller's authoritative context
                    primary_context = calculated_items[0]["tax_calc"]["context"]
                    order_tax_lines = [
                        TaxLineInput(
                            line_id=str(ci["listing"].id),
                            item_type=ci["item_type"],
                            description=ci["title"],
                            taxable_amount=ci["taxable_amount"],
                            classification_code=ci["hsn_code"] or None,
                            candidate_rate=ci["gst_rate"],
                        )
                        for ci in calculated_items
                    ]
                    order_tax_res = TaxEngineService.calculate_transaction_tax(
                        context=primary_context,
                        lines=order_tax_lines,
                    )
                    order_tax_breakdown = order_tax_res.to_snapshot()
                else:
                    # Multi-seller order: aggregate individual line determinations into composite order breakdown
                    any_blocked = any(ci["tax_calc"]["document_type"] == DocumentType.BLOCKED.value for ci in calculated_items)
                    all_bos = all(ci["tax_calc"]["document_type"] == DocumentType.BILL_OF_SUPPLY.value for ci in calculated_items)
                    all_ci = all(ci["tax_calc"]["document_type"] == DocumentType.COMMERCIAL_INVOICE.value for ci in calculated_items)

                    if any_blocked:
                        overall_doc = DocumentType.BLOCKED.value
                    elif all_bos:
                        overall_doc = DocumentType.BILL_OF_SUPPLY.value
                    elif all_ci:
                        overall_doc = DocumentType.COMMERCIAL_INVOICE.value
                    else:
                        overall_doc = DocumentType.TAX_INVOICE.value

                    any_review = any(ci["tax_calc"]["requires_tax_review"] for ci in calculated_items)
                    review_reasons = list(filter(None, [ci["tax_calc"]["review_reason"] for ci in calculated_items]))

                    effective_rate = (
                        quantize_currency((tax_total / subtotal_taxable) * Decimal('100.00'))
                        if subtotal_taxable > Decimal('0.00')
                        else Decimal('0.00')
                    )

                    all_lines_snapshots = []
                    for ci in calculated_items:
                        line_snap = ci["tax_calc"]["snapshot"]["lines"][0] if ci["tax_calc"]["snapshot"].get("lines") else {}
                        line_snap["seller_id"] = ci["seller_id"]
                        line_snap["seller_jurisdiction"] = ci["tax_calc"]["context"].supplier_jurisdiction
                        line_snap["seller_registration_state"] = ci["tax_calc"]["context"].supplier_registration_state.value
                        line_snap["can_collect_tax"] = ci["tax_calc"]["context"].can_collect_tax
                        all_lines_snapshots.append(line_snap)

                    from platform_core.regional.specs import get_country_spec

                    resolved_tax_scheme = get_country_spec(country_code).tax_config.tax_scheme.value
                    order_tax_breakdown = {
                        "document_type": overall_doc,
                        "tax_scheme": resolved_tax_scheme,
                        "tax_type": "MULTI_SELLER",
                        "place_of_supply": effective_place_of_supply,
                        "legal_place_of_supply_basis": "Multi-seller transaction with line-level statutory supplier attribution",
                        "supplier_jurisdiction": "MULTI",
                        "supplier_registration_state": "MULTI_SELLER",
                        "can_collect_tax": all(ci["tax_calc"]["context"].can_collect_tax for ci in calculated_items),
                        "currency": currency,
                        "taxable_amount": str(subtotal_taxable),
                        "effective_tax_rate": str(effective_rate),
                        "tax_amount": str(tax_total),
                        "total_amount": str(grand_total),
                        "requires_tax_review": any_review,
                        "review_reason": "; ".join(review_reasons),
                        "is_multi_seller": True,
                        "components": {
                            "cgst_rate": str(effective_rate / Decimal('2.00')) if cgst_total > Decimal('0.00') else "0.00",
                            "cgst_amount": str(cgst_total),
                            "sgst_rate": str(effective_rate / Decimal('2.00')) if sgst_total > Decimal('0.00') else "0.00",
                            "sgst_amount": str(sgst_total),
                            "igst_rate": str(effective_rate) if igst_total > Decimal('0.00') else "0.00",
                            "igst_amount": str(igst_total),
                            "vat_rate": str(effective_rate) if country_code == "GB" else "0.00",
                            "vat_amount": str(tax_total) if country_code == "GB" else "0.00",
                        },
                        "lines": all_lines_snapshots,
                    }

                if preview_only:
                    return Response({
                        "status": "success",
                        "preview": True,
                        "currency": currency,
                        "country": country_code,
                        "place_of_supply": effective_place_of_supply,
                        "seller_state": seller_state,
                        "subtotal_taxable_amount": str(subtotal_taxable),
                        "cgst_amount": str(cgst_total),
                        "sgst_amount": str(sgst_total),
                        "igst_amount": str(igst_total),
                        "total_tax_amount": str(tax_total),
                        "total_amount": str(grand_total),
                        "is_dealer_order": is_dealer_eligible and total_dealer_discount > Decimal('0.00'),
                        "dealer_tier": dealer_tier.code if dealer_tier else None,
                        "total_discount_amount": str(total_dealer_discount),
                        "tax_breakdown": order_tax_breakdown,
                        "available_payment_methods": available_payment_methods,
                        "has_fx_conversion": any(ci["is_converted"] for ci in calculated_items),
                        "items": [
                            {
                                "listing_id": str(ci["listing"].id),
                                "title": ci["title"],
                                "brand": ci["brand"],
                                "mpn": ci["mpn"],
                                "hsn_code": ci["hsn_code"],
                                "gst_rate": str(ci["gst_rate"]),
                                "unit_price": str(ci["unit_price"]),
                                "source_price": str(ci["source_price"]),
                                "source_currency": ci["orig_currency"],
                                "is_converted": ci["is_converted"],
                                "retail_unit_price": str(ci.get("retail_unit_price", ci["unit_price"])),
                                "discount_amount": str(ci.get("discount_amount", Decimal('0.00'))),
                                "pricing_tier": ci.get("pricing_tier", ""),
                                "is_discount_applied": ci.get("discount_amount", Decimal('0.00')) > Decimal('0.00'),
                                "quantity": ci["quantity"],
                                "taxable_amount": str(ci["taxable_amount"]),
                                "cgst_amount": str(ci["cgst_amount"]),
                                "sgst_amount": str(ci["sgst_amount"]),
                                "igst_amount": str(ci["igst_amount"]),
                                "tax_amount": str(ci["tax_amount"]),
                                "total_amount": str(ci["total_amount"]),
                            }
                            for ci in calculated_items
                        ],
                    }, status=status.HTTP_200_OK)

                # 4. Shipping & Contact Validation (required when placing orders)
                shipping_errors = {}
                if not shipping_name:
                    shipping_errors['shipping_name'] = 'Full name is required for delivery.'
                if not shipping_phone:
                    shipping_errors['shipping_phone'] = 'Contact phone number is required.'
                elif len(re.sub(r'[^0-9+]', '', shipping_phone)) < 7:
                    shipping_errors['shipping_phone'] = 'A valid phone number is required.'
                if not shipping_address_line1:
                    shipping_errors['shipping_address_line1'] = 'Shipping address line 1 is required.'
                if not shipping_city:
                    shipping_errors['shipping_city'] = 'City is required.'
                if not shipping_postal_code:
                    shipping_errors['shipping_postal_code'] = 'Postal / PIN code is required.'

                if shipping_errors:
                    return Response(
                        {
                            "status": "error",
                            "error": "Missing or invalid required shipping and contact details.",
                            "field_errors": shipping_errors,
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                # COD Eligibility Check
                if payment_method == PaymentMethodChoices.COD:
                    is_eligible, reason = PaymentService.check_cod_eligibility(
                        country=shipping_country,
                        currency=currency,
                        amount=grand_total,
                    )
                    if not is_eligible:
                        return Response(
                            {"error": f"Cash on Delivery is not available: {reason}"},
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                # Trade Credit Eligibility & Availability Check
                credit_account = None
                if payment_method == PaymentMethodChoices.TRADE_CREDIT:
                    from apps.marketplace.trade_credit_service import TradeCreditService
                    target_org_id = b2b_org_id or (str(dealer_org.id) if dealer_org else None)
                    is_credit_eligible, credit_reason, credit_account = TradeCreditService.check_trade_credit_eligibility(
                        user=buyer,
                        organisation_id=target_org_id,
                        amount=grand_total,
                        currency=currency,
                    )
                    if not is_credit_eligible:
                        return Response(
                            {
                                "status": "error",
                                "code": "INSUFFICIENT_TRADE_CREDIT",
                                "error": f"Trade credit payment is not available: {credit_reason}",
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )

                # ENG-01 fail-closed guard: never create an order (or reserve stock) for an online payment
                # that cannot be taken for this destination and currency.
                if payment_method == PaymentMethodChoices.ONLINE:
                    online_option = next(
                        (m for m in available_payment_methods if m.get("code") == PaymentMethodChoices.ONLINE),
                        None,
                    )
                    if not online_option or not online_option.get("is_available"):
                        return Response(
                            {
                                "status": "error",
                                "code": "PAYMENT_METHOD_UNAVAILABLE",
                                "reason_code": (online_option or {}).get("reason_code"),
                                "error": f"Online payment is not available: {(online_option or {}).get('reason') or 'no online payment provider for this order.'}",
                                "available_payment_methods": available_payment_methods,
                            },
                            status=status.HTTP_400_BAD_REQUEST,
                        )


                # 5. Authoritative Price / Tax Change Guard
                from platform_core.regional.money import get_currency_exponent, quantize_for_currency, to_minor_units

                expected_total = data.get('expected_total_amount')
                if expected_total is not None:
                    normalized_expected_total = quantize_for_currency(Decimal(str(expected_total)), currency)
                    normalized_grand_total = quantize_for_currency(grand_total, currency)
                    if normalized_expected_total != normalized_grand_total:
                        return Response(
                            {
                                "status": "price_changed",
                                "code": "PRICE_CHANGED",
                                "error": f"The order total has changed from {normalized_expected_total} to {normalized_grand_total} due to updated listing prices or tax rates. Please review and confirm the updated total before proceeding.",
                                "reviewed_total_amount": str(normalized_expected_total),
                                "updated_total_amount": str(normalized_grand_total),
                                "subtotal_taxable_amount": str(subtotal_taxable),
                                "total_tax_amount": str(tax_total),
                                "currency": currency,
                            },
                            status=status.HTTP_409_CONFLICT,
                        )

                # 6. Order Creation
                order_number = f"DX-ORD-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
                cod_status = (
                    CODCollectionStatusChoices.PENDING
                    if payment_method == PaymentMethodChoices.COD
                    else CODCollectionStatusChoices.NOT_APPLICABLE
                )
                initial_order_status = (
                    OrderStatusChoices.CONFIRMED
                    if payment_method == PaymentMethodChoices.TRADE_CREDIT
                    else OrderStatusChoices.PENDING_CONFIRMATION
                )
                initial_payment_status = (
                    PaymentStatusChoices.PAID
                    if payment_method == PaymentMethodChoices.TRADE_CREDIT
                    else PaymentStatusChoices.PENDING
                )

                resolved_exp = get_currency_exponent(currency)
                resolved_tax_scheme = order_tax_breakdown.get("tax_scheme", "")
                tax_lines_snap = list(order_tax_breakdown.get("lines") or [])
                online_opt = next((m for m in available_payment_methods if m.get("code") == PaymentMethodChoices.ONLINE), None)
                resolved_provider = (
                    (online_opt or {}).get("provider", "")
                    if payment_method == PaymentMethodChoices.ONLINE
                    else payment_method
                )
                converted_items = [
                    {
                        "listing_id": str(ci["listing"].id),
                        "source_currency": ci["orig_currency"],
                        "source_price": str(ci["source_price"]),
                        "resolved_unit_price": str(ci["base_unit_price"]),
                    }
                    for ci in calculated_items
                    if ci.get("is_converted")
                ]
                fx_rate_snapshot = (
                    {
                        "target_currency": currency,
                        "country_code": country_code,
                        "items": converted_items,
                    }
                    if converted_items
                    else {}
                )
                order = Order.objects.create(
                    buyer=buyer,
                    order_number=order_number,
                    idempotency_key=idempotency_key or None,
                    status=initial_order_status,
                    payment_method=payment_method,
                    payment_status=initial_payment_status,
                    paid_at=timezone.now() if payment_method == PaymentMethodChoices.TRADE_CREDIT else None,
                    payment_reference=f"TC-{order_number}" if payment_method == PaymentMethodChoices.TRADE_CREDIT else "",
                    cod_collection_status=cod_status,
                    currency=currency,
                    currency_minor_exponent=resolved_exp,
                    country_code=country_code,
                    payment_provider=resolved_provider,
                    place_of_supply=effective_place_of_supply,
                    seller_state=seller_state,
                    shipping_name=shipping_name,
                    shipping_phone=shipping_phone,
                    shipping_address_line1=shipping_address_line1,
                    shipping_address_line2=shipping_address_line2,
                    shipping_city=shipping_city,
                    shipping_state=shipping_state,
                    shipping_postal_code=shipping_postal_code,
                    shipping_country=shipping_country,
                    subtotal_taxable_amount=subtotal_taxable,
                    cgst_amount=cgst_total,
                    sgst_amount=sgst_total,
                    igst_amount=igst_total,
                    total_tax_amount=tax_total,
                    total_amount=grand_total,
                    subtotal_taxable_minor=to_minor_units(subtotal_taxable, currency),
                    total_tax_minor=to_minor_units(tax_total, currency),
                    total_amount_minor=to_minor_units(grand_total, currency),
                    total_discount_minor=to_minor_units(total_dealer_discount, currency),
                    tax_scheme=resolved_tax_scheme,
                    tax_lines_snapshot=tax_lines_snap,
                    organisation=dealer_org if is_dealer_eligible else None,
                    is_dealer_order=is_dealer_eligible and total_dealer_discount > Decimal('0.00'),
                    total_discount_amount=total_dealer_discount,
                    fx_rate_snapshot=fx_rate_snapshot,
                    tax_breakdown=order_tax_breakdown,
                )

                for ci in calculated_items:
                    OrderItem.objects.create(
                        order=order,
                        listing=ci["listing"],
                        item_type=ci["item_type"],
                        title=ci["title"],
                        brand=ci["brand"],
                        mpn=ci["mpn"],
                        hsn_code=ci["hsn_code"],
                        gst_rate=ci["gst_rate"],
                        is_tax_verified=ci["is_tax_verified"],
                        unit_price=ci["unit_price"],
                        retail_unit_price=ci.get("retail_unit_price", ci["unit_price"]),
                        discount_amount=ci.get("discount_amount", Decimal('0.00')),
                        pricing_tier=ci.get("pricing_tier", ""),
                        pricing_rule_snapshot=ci.get("pricing_rule_snapshot", {}),
                        quantity=ci["quantity"],
                        taxable_amount=ci["taxable_amount"],
                        cgst_amount=ci["cgst_amount"],
                        sgst_amount=ci["sgst_amount"],
                        igst_amount=ci["igst_amount"],
                        tax_amount=ci["tax_amount"],
                        total_amount=ci["total_amount"],
                        unit_price_minor=to_minor_units(ci["unit_price"], currency),
                        taxable_minor=to_minor_units(ci["taxable_amount"], currency),
                        tax_minor=to_minor_units(ci["tax_amount"], currency),
                        total_minor=to_minor_units(ci["total_amount"], currency),
                    )
                    adjust_stock(
                        listing=ci["listing"],
                        delta=-ci["quantity"],
                        reason=StockMovementReasonChoices.SALE,
                        actor=buyer,
                        note=f"Customer order {order_number}",
                    )

                record_audit_entry(
                    event_type="marketplace.order.created",
                    action="marketplace:order.create",
                    resource_type="Order",
                    resource_id=str(order.id),
                    actor_id=buyer.id,
                    metadata={
                        "order_number": order.order_number,
                        "total_amount": str(order.total_amount),
                        "currency": order.currency,
                        "payment_method": order.payment_method,
                        "item_count": len(calculated_items),
                    },
                )

                # Consume trade credit & issue B2B invoice if checked out with trade credit
                if payment_method == PaymentMethodChoices.TRADE_CREDIT and credit_account:
                    from apps.marketplace.trade_credit_service import TradeCreditService
                    TradeCreditService.reserve_and_consume_credit_for_order(
                        account=credit_account,
                        order=order,
                        actor=buyer,
                    )

                # Save manual shipping address to buyer's address book ONLY when explicitly requested
                # and only after order validation & creation succeed (never during preview_only).
                saved_address = None
                if not preview_only and selected_address is None and bool(data.get('save_address', False)):
                    from apps.identity.address_service import save_or_reuse_checkout_address
                    saved_address = save_or_reuse_checkout_address(
                        user=buyer,
                        address_data={
                            'label': data.get('address_label') or 'HOME',
                            'custom_label': data.get('custom_address_label') or '',
                            'recipient_name': shipping_name,
                            'phone_number': shipping_phone,
                            'address_line1': shipping_address_line1,
                            'address_line2': shipping_address_line2,
                            'city': shipping_city,
                            'state': shipping_state or effective_place_of_supply,
                            'postal_code': shipping_postal_code,
                            'country': shipping_country,
                            'country_code': country_code,
                        },
                    )

                payment_session = None
                try:
                    return_url = data.get('return_url') or request.data.get('return_url')
                    cancel_url = data.get('cancel_url') or request.data.get('cancel_url')
                    payment_session = PaymentService.create_payment_session(
                        order,
                        return_url=return_url,
                        cancel_url=cancel_url,
                    )
                except Exception as exc:
                    logger.warning("Could not initialize payment session for order %s: %s", order.order_number, str(exc))
                    payment_session = {
                        "error": str(exc),
                        "is_available": False,
                    }

                return Response(
                    {
                        "status": "success",
                        "message": (
                            "Order created and confirmed successfully using approved B2B Trade Credit."
                            if payment_method == PaymentMethodChoices.TRADE_CREDIT
                            else (
                                "Order created successfully. Awaiting payment/confirmation."
                                if payment_method == PaymentMethodChoices.ONLINE
                                else "Order created successfully with Cash on Delivery."
                            )
                        ),
                        "order": OrderSerializer(order).data,
                        "payment_session": payment_session,
                        "saved_address_id": str(saved_address.id) if saved_address else None,
                    },
                    status=status.HTTP_201_CREATED,
                )
        except IntegrityError:
            if idempotency_key:
                existing_order = Order.objects.filter(buyer=buyer, idempotency_key=idempotency_key).first()
                if existing_order:
                    payment_session = None
                    if existing_order.payment_method == PaymentMethodChoices.ONLINE and existing_order.payment_status != PaymentStatusChoices.PAID:
                        try:
                            payment_session = PaymentService.create_payment_session(existing_order)
                        except Exception as exc:
                            payment_session = {"error": str(exc), "is_available": False}
                    return Response(
                        {
                            "status": "success",
                            "message": "Order already processed (idempotent replay).",
                            "replayed": True,
                            "order": OrderSerializer(existing_order).data,
                            "payment_session": payment_session,
                        },
                        status=status.HTTP_200_OK,
                    )
            raise


class BuyerOrderListView(generics.ListAPIView):
    """Lists past orders placed by the authenticated buyer."""
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        from apps.marketplace.serializers import OrderSerializer
        return OrderSerializer

    def get_queryset(self):
        from apps.marketplace.models import Order
        try:
            PaymentService.expire_stale_pending_orders()
        except Exception as exc:
            logger.warning("Could not auto-expire stale orders on order list: %s", str(exc))
        return Order.objects.filter(buyer=self.request.user).prefetch_related('items__listing__seller').order_by('-created_at')


class BuyerOrderDetailView(views.APIView):
    """Retrieves detail of an order by UUID or order_number for the authenticated buyer."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        import uuid
        from apps.marketplace.models import Order
        from apps.marketplace.serializers import OrderSerializer

        is_uuid = False
        try:
            uuid.UUID(str(identifier))
            is_uuid = True
        except (ValueError, AttributeError):
            is_uuid = False

        if is_uuid:
            order = Order.objects.filter(id=identifier, buyer=request.user).prefetch_related('items__listing__seller').first()
        else:
            order = Order.objects.filter(order_number=identifier, buyer=request.user).prefetch_related('items__listing__seller').first()

        if not order:
            return Response({"error": "Order not found."}, status=status.HTTP_404_NOT_FOUND)

        return Response(OrderSerializer(order).data, status=status.HTTP_200_OK)


class BuyerOrderCancelView(views.APIView):
    """Allows an authenticated buyer to cancel an order still in PENDING_CONFIRMATION status."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        import uuid
        from apps.marketplace.models import Order, OrderStatusChoices, StockMovementReasonChoices
        from apps.marketplace.serializers import OrderSerializer
        from apps.marketplace.services import adjust_stock
        from platform_core.audit.writer import record_audit_entry

        is_uuid = False
        try:
            uuid.UUID(str(identifier))
            is_uuid = True
        except (ValueError, AttributeError):
            is_uuid = False

        if is_uuid:
            order = Order.objects.filter(id=identifier, buyer=request.user).prefetch_related('items__listing').first()
        else:
            order = Order.objects.filter(order_number=identifier, buyer=request.user).prefetch_related('items__listing').first()

        if not order:
            return Response({"error": "Order not found or not owned by you."}, status=status.HTTP_404_NOT_FOUND)

        if order.status != OrderStatusChoices.PENDING_CONFIRMATION:
            return Response(
                {
                    "error": f"Cannot cancel order with status '{order.status}'. Only orders with status 'PENDING_CONFIRMATION' can be cancelled by the buyer."
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        with transaction.atomic():
            order.status = OrderStatusChoices.CANCELLED
            order.save(update_fields=['status', 'updated_at'])

            # Restock inventory items
            for item in order.items.all():
                if item.listing:
                    adjust_stock(
                        listing=item.listing,
                        delta=item.quantity,
                        reason=StockMovementReasonChoices.RETURN,
                        actor=request.user,
                        note=f"Buyer cancellation for order {order.order_number}",
                    )

            # Release trade credit if applicable
            if order.payment_method == PaymentMethodChoices.TRADE_CREDIT:
                from apps.marketplace.trade_credit_service import TradeCreditService
                TradeCreditService.release_credit_for_cancelled_order(order, actor=request.user, reason="Cancelled by buyer")

            record_audit_entry(
                event_type="marketplace.order.buyer_cancelled",
                action="marketplace:order.cancel",
                resource_type="Order",
                resource_id=str(order.id),
                actor_id=request.user.id,
                metadata={
                    "order_number": order.order_number,
                    "previous_status": OrderStatusChoices.PENDING_CONFIRMATION,
                    "new_status": OrderStatusChoices.CANCELLED,
                },
            )

        return Response(
            {
                "status": "success",
                "message": f"Order {order.order_number} has been cancelled successfully and inventory returned.",
                "order": OrderSerializer(order).data,
            },
            status=status.HTTP_200_OK,
        )


class SellerOrderListView(generics.ListAPIView):
    """
    Lists orders containing items owned by the authenticated seller (or seller's organisations).
    Enforces multi-seller isolation by returning SellerOrderSerializer.
    GET /api/v1/marketplace/seller/orders/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get_serializer_class(self):
        from apps.marketplace.serializers import SellerOrderSerializer
        return SellerOrderSerializer

    def get_queryset(self):
        from apps.marketplace.models import Order
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        from django.db.models import Q

        user = self.request.user
        # Admin and staff users do not have access to seller customer orders dashboard unless acting as seller
        if (user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF')))) and not (hasattr(user, 'has_role') and user.has_role('SELLER')):
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied(
                "Admin users cannot access seller customer orders. Order confirmation and fulfillment must be managed by Sellers."
            )

        org_ids = OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True)

        qs = Order.objects.filter(
            Q(items__listing__seller=user) | Q(items__listing__organisation_id__in=org_ids)
        ).distinct()

        status_param = self.request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            qs = qs.filter(status=status_param.upper())

        search_param = self.request.query_params.get('search')
        if search_param:
            qs = qs.filter(
                Q(order_number__icontains=search_param)
                | Q(buyer__email__icontains=search_param)
                | Q(shipping_name__icontains=search_param)
            )

        return qs.select_related('buyer').prefetch_related(
            'items__listing__seller', 'items__listing__organisation'
        ).order_by('-created_at')


class SellerOrderDetailView(views.APIView):
    """
    Retrieves isolated order details for the authenticated seller.
    Only the items and financials belonging to the seller are returned.
    GET /api/v1/marketplace/seller/orders/<str:identifier>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        import uuid
        from apps.marketplace.models import Order
        from apps.marketplace.serializers import SellerOrderSerializer
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        from django.db.models import Q

        is_uuid = False
        try:
            uuid.UUID(str(identifier))
            is_uuid = True
        except (ValueError, AttributeError):
            is_uuid = False

        user = request.user
        if (user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF')))) and not (hasattr(user, 'has_role') and user.has_role('SELLER')):
            return Response(
                {"error": "Admin users cannot access seller customer orders. Order confirmation and fulfillment must be managed by Sellers."},
                status=status.HTTP_403_FORBIDDEN,
            )

        query_filter = Q(id=identifier) if is_uuid else Q(order_number=identifier)

        org_ids = OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True)

        query_filter &= (Q(items__listing__seller=user) | Q(items__listing__organisation_id__in=org_ids))

        order = Order.objects.filter(query_filter).select_related('buyer').prefetch_related(
            'items__listing__seller', 'items__listing__organisation'
        ).distinct().first()

        if not order:
            return Response(
                {"error": "Order not found or you are not authorized to view this order."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = SellerOrderSerializer(order, context={'request': request})
        return Response(serializer.data, status=status.HTTP_200_OK)


class SellerOrderStatusUpdateView(views.APIView):
    """
    Updates the status of an order containing the seller's items.
    Enforces valid status transitions and role authorization.
    Restocks inventory on transition to CANCELLED.
    PATCH /api/v1/marketplace/seller/orders/<str:identifier>/status/
    """
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, identifier):
        return self._update_status(request, identifier)

    def post(self, request, identifier):
        return self._update_status(request, identifier)

    def _update_status(self, request, identifier):
        import uuid
        from apps.marketplace.models import Order, OrderStatusChoices, StockMovementReasonChoices
        from apps.marketplace.serializers import (
            SellerOrderSerializer,
            OrderStatusUpdateSerializer,
            VALID_ORDER_STATUS_TRANSITIONS,
        )
        from apps.marketplace.services import adjust_stock
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        from platform_core.audit.writer import record_audit_entry
        from django.db.models import Q

        is_uuid = False
        try:
            uuid.UUID(str(identifier))
            is_uuid = True
        except (ValueError, AttributeError):
            is_uuid = False

        user = request.user
        # Prevent Admin and Staff users from performing seller order fulfillment actions
        if user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF'))):
            return Response(
                {"error": "Admin users cannot perform seller order fulfillment actions. Order confirmation and fulfillment must be managed by Sellers."},
                status=status.HTTP_403_FORBIDDEN,
            )

        query_filter = Q(id=identifier) if is_uuid else Q(order_number=identifier)

        org_ids = OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True)

        query_filter &= (Q(items__listing__seller=user) | Q(items__listing__organisation_id__in=org_ids))

        order = Order.objects.filter(query_filter).select_related('buyer').prefetch_related(
            'items__listing__seller', 'items__listing__organisation'
        ).distinct().first()

        if not order:
            return Response(
                {"error": "Order not found or you are not authorized to update this order."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # ENG-05a: a seller may not change the order-level status of a shared (multi-seller) order, because
        # that would act on other sellers' items (e.g. cancel and restock them). Shared orders progress
        # through per-seller shipments, which already synchronize the order status.
        from apps.marketplace.returns.service import order_item_ids_outside_seller
        if order_item_ids_outside_seller(user, order):
            return Response(
                {
                    "status": "error",
                    "code": "MULTI_SELLER_ORDER_STATUS_LOCKED",
                    "error": (
                        "This order contains items from other sellers. Its status is updated automatically "
                        "from each seller's shipments and cannot be changed by one seller."
                    ),
                },
                status=status.HTTP_409_CONFLICT,
            )

        serializer = OrderStatusUpdateSerializer(data=request.data, context={'order': order})
        serializer.is_valid(raise_exception=True)

        new_status = serializer.validated_data['status']
        old_status = order.status
        notes = serializer.validated_data.get('notes', '')

        if new_status == old_status:
            return Response(
                {
                    "status": "success",
                    "message": f"Order status is already '{new_status}'.",
                    "order": SellerOrderSerializer(order, context={'request': request}).data,
                },
                status=status.HTTP_200_OK,
            )

        with transaction.atomic():
            order.status = new_status
            order.save(update_fields=['status', 'updated_at'])

            # If cancelled, restock inventory items
            if new_status == OrderStatusChoices.CANCELLED and old_status != OrderStatusChoices.CANCELLED:
                for item in order.items.all():
                    if item.listing:
                        adjust_stock(
                            listing=item.listing,
                            delta=item.quantity,
                            reason=StockMovementReasonChoices.RETURN,
                            actor=request.user,
                            note=f"Seller order cancellation for order {order.order_number}" + (f": {notes}" if notes else ""),
                        )

            record_audit_entry(
                event_type="marketplace.order.status_updated",
                action="marketplace:order.update_status",
                resource_type="Order",
                resource_id=str(order.id),
                actor_id=request.user.id,
                metadata={
                    "order_number": order.order_number,
                    "previous_status": old_status,
                    "new_status": new_status,
                    "notes": notes,
                },
            )

        return Response(
            {
                "status": "success",
                "message": f"Order {order.order_number} status updated to {new_status}.",
                "order": SellerOrderSerializer(order, context={'request': request}).data,
            },
            status=status.HTTP_200_OK,
        )


# =====================================================================
# 11. Vehicle Enquiry APIs (Direct Buyer–Seller Connection)
# =====================================================================

class VehicleEnquiryCreateView(views.APIView):
    """
    Submits a direct buyer enquiry for an approved vehicle listing.
    POST /api/v1/marketplace/vehicles/<uuid:id>/enquire/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        try:
            listing = VehicleListing.objects.select_related('seller', 'organisation').get(pk=id)
        except VehicleListing.DoesNotExist:
            return Response({"detail": "Vehicle listing not found."}, status=status.HTTP_404_NOT_FOUND)

        if listing.status != ListingStatusChoices.APPROVED or not listing.is_active:
            return Response(
                {"detail": "Enquiries can only be submitted for active, approved vehicle listings."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if listing.seller_id == request.user.id:
            return Response(
                {"detail": "You cannot submit an enquiry on your own vehicle listing."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if listing.organisation and listing.organisation.is_member(request.user):
            return Response(
                {"detail": "You cannot submit an enquiry on a vehicle listing owned by your organisation."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Anti-spam global rate limit: max 10 enquiries per hour per user
        hourly_count = VehicleEnquiry.objects.filter(
            buyer=request.user,
            created_at__gte=timezone.now() - timezone.timedelta(hours=1),
        ).count()
        if hourly_count >= 10:
            return Response(
                {"detail": "You have reached the maximum hourly limit for vehicle enquiries. Please try again later."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Anti-spam & duplicate protection: 60s cooldown for same vehicle
        recent = VehicleEnquiry.objects.filter(
            buyer=request.user,
            listing=listing,
            created_at__gte=timezone.now() - timezone.timedelta(seconds=60),
        ).exists()
        if recent:
            return Response(
                {"detail": "You recently submitted an enquiry for this vehicle. Please wait a moment before sending another."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        serializer = VehicleEnquiryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        enquiry = VehicleEnquiry.objects.create(
            listing=listing,
            buyer=request.user,
            seller=listing.seller,
            organisation=listing.organisation,
            message=serializer.validated_data['message'],
            buyer_phone=serializer.validated_data.get('buyer_phone', ''),
        )

        record_audit_entry(
            event_type="marketplace.vehicle_enquiry.created",
            action="marketplace:enquiry.create",
            resource_type="VehicleEnquiry",
            resource_id=str(enquiry.id),
            actor_id=request.user.id,
            operating_org_id=listing.organisation_id,
            metadata={
                "enquiry_id": str(enquiry.id),
                "listing_id": str(listing.id),
                "seller_id": str(listing.seller_id),
                "buyer_email": request.user.email,
            },
        )

        return Response(VehicleEnquiryBuyerSerializer(enquiry).data, status=status.HTTP_201_CREATED)


class SellerVehicleEnquiryListView(generics.ListAPIView):
    """
    Allows a seller to view enquiries submitted for their vehicle listings.
    GET /api/v1/marketplace/seller/enquiries/
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = VehicleEnquirySellerSerializer

    def get_queryset(self):
        user = self.request.user
        org_ids = OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True)

        queryset = VehicleEnquiry.objects.filter(
            Q(seller=user) | Q(organisation_id__in=org_ids)
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation'
        ).distinct()

        status_param = self.request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            queryset = queryset.filter(status=status_param.upper())

        listing_id = self.request.query_params.get('listing_id')
        if listing_id:
            queryset = queryset.filter(listing_id=listing_id)

        return queryset


class SellerVehicleEnquiryDetailView(views.APIView):
    """
    Allows an authorized seller to view or update status/notes of an enquiry.
    GET, PATCH /api/v1/marketplace/seller/enquiries/<uuid:id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def _get_enquiry(self, user, enquiry_id):
        org_ids = OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True)

        try:
            return VehicleEnquiry.objects.select_related(
                'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation'
            ).get(
                Q(pk=enquiry_id) & (Q(seller=user) | Q(organisation_id__in=org_ids))
            )
        except VehicleEnquiry.DoesNotExist:
            raise Http404("Enquiry not found or you are not authorized to view it.")

    def get(self, request, id):
        enquiry = self._get_enquiry(request.user, id)
        return Response(VehicleEnquirySellerSerializer(enquiry).data)

    def patch(self, request, id):
        enquiry = self._get_enquiry(request.user, id)
        serializer = VehicleEnquiryStatusUpdateSerializer(data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)

        new_status = serializer.validated_data.get('status')
        new_notes = serializer.validated_data.get('seller_notes')
        new_reply = serializer.validated_data.get('seller_reply')

        update_fields = ['updated_at']
        if new_status:
            enquiry.status = new_status
            update_fields.append('status')
            if new_status == VehicleEnquiryStatusChoices.RESPONDED and not enquiry.responded_at:
                enquiry.responded_at = timezone.now()
                update_fields.append('responded_at')

        if new_notes is not None:
            enquiry.seller_notes = new_notes
            update_fields.append('seller_notes')

        if new_reply is not None:
            enquiry.seller_reply = new_reply
            update_fields.append('seller_reply')
            if new_reply.strip():
                now = timezone.now()
                enquiry.replied_at = now
                update_fields.append('replied_at')
                # If currently NEW and no status was explicitly given, automatically advance to RESPONDED
                if enquiry.status == VehicleEnquiryStatusChoices.NEW and not new_status:
                    enquiry.status = VehicleEnquiryStatusChoices.RESPONDED
                    if 'status' not in update_fields:
                        update_fields.append('status')
                if not enquiry.responded_at:
                    enquiry.responded_at = now
                    if 'responded_at' not in update_fields:
                        update_fields.append('responded_at')

        enquiry.save(update_fields=update_fields)

        record_audit_entry(
            event_type="marketplace.vehicle_enquiry.updated",
            action="marketplace:enquiry.update",
            resource_type="VehicleEnquiry",
            resource_id=str(enquiry.id),
            actor_id=request.user.id,
            operating_org_id=enquiry.organisation_id,
            metadata={
                "enquiry_id": str(enquiry.id),
                "status": enquiry.status,
                "has_reply": bool(enquiry.seller_reply),
            },
        )

        return Response(VehicleEnquirySellerSerializer(enquiry).data)


class BuyerVehicleEnquiryListView(generics.ListAPIView):
    """
    Allows an authenticated buyer to view all enquiries they have sent.
    GET /api/v1/marketplace/buyer/enquiries/
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = VehicleEnquiryBuyerSerializer

    def get_queryset(self):
        return VehicleEnquiry.objects.filter(
            buyer=self.request.user
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'seller', 'organisation'
        )


# ============================================================================
# Phase 5: Payment Gateway, Webhooks, and Cash on Delivery (COD) Endpoints
# ============================================================================

def _resolve_order_by_identifier(identifier: str):
    """Helper to resolve an Order by UUID or order_number."""
    import uuid
    from apps.marketplace.models import Order
    try:
        uuid.UUID(str(identifier))
        return Order.objects.filter(id=identifier).first()
    except (ValueError, AttributeError):
        return Order.objects.filter(order_number=identifier).first()


def _is_vehicle_order_identifier(identifier: str) -> bool:
    """Helper to detect if an identifier belongs to a vehicle purchase order."""
    import uuid
    from apps.marketplace.models import VehicleOrder
    ident_str = str(identifier).strip()
    if ident_str.upper().startswith('VO-'):
        return True
    try:
        val = uuid.UUID(ident_str)
        return VehicleOrder.objects.filter(id=val).exists()
    except (ValueError, AttributeError):
        return VehicleOrder.objects.filter(order_number__iexact=ident_str).exists()


class AvailablePaymentMethodsView(views.APIView):
    """
    Returns available payment options (Online Razorpay/Stripe, Cash on Delivery)
    based on country, currency, and cart/order amount.
    GET /api/v1/marketplace/orders/payment-methods/
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        from decimal import Decimal
        from apps.marketplace.pricing import PriceCalculationError, get_required_currency_for_country

        # ENG-01: no implicit default country. Without a country every method is reported unavailable
        # (reason_code MARKET_NOT_SPECIFIED) instead of silently assuming India.
        country = request.query_params.get('country', '').strip()
        default_curr = ''
        if country:
            try:
                default_curr = get_required_currency_for_country(country)
            except PriceCalculationError:
                default_curr = ''
        currency = (request.query_params.get('currency', '') or default_curr).strip().upper()
        amount_str = request.query_params.get('amount', '0.00').strip()
        try:
            amount = Decimal(amount_str)
        except Exception:
            amount = Decimal('0.00')

        methods = PaymentService.get_available_payment_methods(
            country=country or None,
            currency=currency,
            amount=amount,
            user=request.user,
            organisation_id=request.query_params.get('organisation_id'),
        )
        return Response({
            "status": "success",
            "country": PaymentService.normalize_country_code(country) if country else None,
            "currency": currency or None,
            "amount": str(amount),
            "payment_methods": methods,
        }, status=status.HTTP_200_OK)


class OrderPaymentSessionCreateView(views.APIView):
    """
    Creates or retrieves an authoritative online payment session (Razorpay Order / Stripe PaymentIntent)
    for an existing order.
    POST /api/v1/marketplace/orders/<identifier>/payment/create/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        # Access check: Buyer or Effective Admin
        if order.buyer_id != request.user.id and not _is_marketplace_effective_admin(request.user):
            return Response({"error": "You do not have permission to pay for this order."}, status=status.HTTP_403_FORBIDDEN)

        if order.payment_status == PaymentStatusChoices.PAID:
            return Response({
                "status": "already_paid",
                "message": "Order is already paid.",
                "payment_status": order.payment_status,
                "payment_reference": order.payment_reference,
            }, status=status.HTTP_200_OK)

        if order.status == OrderStatusChoices.CANCELLED:
            return Response({"error": "Cannot initialize payment for a cancelled order."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            return_url = request.data.get('return_url')
            cancel_url = request.data.get('cancel_url')
            session_data = PaymentService.create_payment_session(
                order,
                return_url=return_url,
                cancel_url=cancel_url,
            )
            return Response({
                "status": "success",
                "order_number": order.order_number,
                "payment_session": session_data,
            }, status=status.HTTP_200_OK)
        except ValueError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        except RuntimeError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except Exception as exc:
            return Response({"error": f"Failed to initialize payment session: {str(exc)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class OrderPaymentVerifyView(views.APIView):
    """
    Cryptographically verifies client payment confirmation (Razorpay signature / Stripe confirmation).
    Never marks order as paid without server-authoritative verification.
    POST /api/v1/marketplace/orders/<identifier>/payment/verify/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_marketplace_effective_admin(request.user):
            return Response({"error": "You do not have permission to verify payment for this order."}, status=status.HTTP_403_FORBIDDEN)

        serializer = PaymentVerifyPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        is_valid, ref_or_err, extra = PaymentService.verify_payment(
            order=order,
            payload=serializer.validated_data,
            actor=request.user,
        )

        if is_valid:
            return Response({
                "status": "success",
                "message": "Payment successfully verified and confirmed.",
                "payment_reference": ref_or_err,
                "payment_status": order.payment_status,
                "order": OrderSerializer(order).data,
                "extra": extra,
            }, status=status.HTTP_200_OK)
        else:
            safe_extra = {
                k: v
                for k, v in (extra or {}).items()
                if k not in ("generated_signature", "provided_signature")
            }
            return Response({
                "status": "failed",
                "error": ref_or_err,
                "payment_status": order.payment_status,
                "extra": safe_extra,
            }, status=status.HTTP_400_BAD_REQUEST)


class OrderPaymentSimulateTestView(views.APIView):
    """
    Clearly isolated server-side test payment execution for development and staging environments.
    Enforces that test-mode cannot be enabled via client flags in production.
    POST /api/v1/marketplace/orders/<identifier>/payment/simulate/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        import hmac
        import hashlib

        # 1. Strict Server Environment Guard: strictly disabled in production
        is_test_env = getattr(settings, 'PAYMENT_TEST_MODE', False) and (
            getattr(settings, 'DEBUG', False) or getattr(settings, 'IS_TESTING', False)
        )
        if not is_test_env:
            return Response(
                {"error": "Simulated test-mode payments are strictly disabled in production environments."},
                status=status.HTTP_403_FORBIDDEN,
            )

        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        # Access check: Buyer or Effective Admin
        if order.buyer_id != request.user.id and not _is_marketplace_effective_admin(request.user):
            return Response({"error": "You do not have permission to pay for this order."}, status=status.HTTP_403_FORBIDDEN)

        if order.payment_method == PaymentMethodChoices.COD:
            return Response({"error": "Cannot simulate online payment for a Cash on Delivery order."}, status=status.HTTP_400_BAD_REQUEST)

        if order.payment_status == PaymentStatusChoices.PAID:
            return Response({
                "status": "success",
                "message": "Order is already marked as paid.",
                "already_paid": True,
                "order": OrderSerializer(order).data,
            }, status=status.HTTP_200_OK)

        # 2. Ensure payment session exists
        if not order.payment_reference:
            PaymentService.create_payment_session(order)
            order.refresh_from_db()

        # 3. Server-authoritative test verification based on order provider
        provider = PaymentService.get_provider_for_order(order)
        if provider.provider_name == 'STRIPE':
            verify_payload = {
                "payment_intent_id": order.payment_reference,
            }
        else:  # RAZORPAY
            sim_payment_id = f"pay_sim_{uuid.uuid4().hex[:14]}"
            msg = f"{order.payment_reference}|{sim_payment_id}".encode('utf-8')
            valid_sig = hmac.new(
                provider.key_secret.encode('utf-8'),
                msg,
                hashlib.sha256,
            ).hexdigest()
            verify_payload = {
                "razorpay_order_id": order.payment_reference,
                "razorpay_payment_id": sim_payment_id,
                "razorpay_signature": valid_sig,
            }

        is_valid, ref_or_err, extra = PaymentService.verify_payment(
            order=order,
            payload=verify_payload,
            actor=request.user,
        )

        if is_valid:
            order.refresh_from_db()
            return Response({
                "status": "success",
                "message": "Simulated payment successfully verified and confirmed in test mode.",
                "payment_reference": ref_or_err,
                "payment_status": order.payment_status,
                "order": OrderSerializer(order).data,
                "extra": extra,
            }, status=status.HTTP_200_OK)
        else:
            safe_extra = {
                k: v
                for k, v in (extra or {}).items()
                if k not in ("generated_signature", "provided_signature")
            }
            return Response({
                "status": "failed",
                "error": ref_or_err,
                "payment_status": order.payment_status,
                "extra": safe_extra,
            }, status=status.HTTP_400_BAD_REQUEST)





class OrderPaymentFailedView(views.APIView):
    """
    Records a client-side payment failure reported by gateway callback (e.g. Razorpay modal failure).
    POST /api/v1/marketplace/orders/<identifier>/payment/failed/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_marketplace_effective_admin(request.user):
            return Response({"error": "You do not have permission to report payment failure for this order."}, status=status.HTTP_403_FORBIDDEN)

        reason = str(request.data.get('reason') or request.data.get('error_description') or 'Payment failed or declined').strip()
        payment_id = str(request.data.get('payment_id') or request.data.get('razorpay_payment_id') or '').strip()

        success, message, extra = PaymentService.record_payment_failure(
            order=order,
            actor=request.user,
            reason=reason,
            provider_transaction_id=payment_id,
            extra_details=request.data,
        )

        if success:
            order.refresh_from_db()
            return Response({
                "status": "success",
                "message": message,
                "payment_status": order.payment_status,
                "order": OrderSerializer(order).data,
                "extra": extra,
            }, status=status.HTTP_200_OK)
        else:
            return Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)

class OrderPaymentCancelView(views.APIView):
    """
    Cancels an unpaid online order, halts payment collection, and restores
    held items back to seller stock immediately.
    POST /api/v1/marketplace/orders/<identifier>/payment/cancel/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        from apps.marketplace.serializers import OrderSerializer
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_marketplace_effective_admin(request.user):
            return Response({"error": "You do not have permission to cancel payment for this order."}, status=status.HTTP_403_FORBIDDEN)

        reason = str(request.data.get('reason', 'Payment cancelled by buyer')).strip()
        success, message, extra = PaymentService.cancel_unpaid_order(
            order=order,
            actor=request.user,
            reason=reason,
        )

        if success:
            order.refresh_from_db()
            return Response({
                "status": "success",
                "message": message,
                "order": OrderSerializer(order).data,
                "extra": extra,
            }, status=status.HTTP_200_OK)
        else:
            return Response({
                "status": "failed",
                "error": message,
            }, status=status.HTTP_400_BAD_REQUEST)

class PaymentWebhookView(views.APIView):
    """
    Ingests and validates webhooks from payment gateways (Razorpay / Stripe)
    with signature verification, duplicate-event defense, and idempotent processing.
    POST /api/v1/marketplace/payments/webhook/<provider>/
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request, provider):
        headers = {}
        for key, value in request.META.items():
            if key.startswith('HTTP_'):
                header_name = key[5:].replace('_', '-').lower()
                headers[header_name] = value
            elif key in ('CONTENT_TYPE', 'CONTENT_LENGTH'):
                headers[key.replace('_', '-').lower()] = value

        success, status_code, response_data = PaymentService.process_webhook(
            provider_name=provider,
            request_body=request.body,
            headers=headers,
        )
        return Response(response_data, status=status_code)


class OrderCODCollectionUpdateView(views.APIView):
    """
    Updates the Cash on Delivery collection status.
    Strictly restricted to authorized operations staff, delivery agents, or admin roles.
    POST /api/v1/marketplace/orders/<identifier>/cod-collection/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = CODCollectionUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        target_status = serializer.validated_data['cod_collection_status']
        notes = serializer.validated_data.get('notes', '')

        success, message, extra = PaymentService.update_cod_collection(
            order=order,
            actor=request.user,
            target_status=target_status,
            notes=notes,
        )

        if not success:
            status_code = status.HTTP_403_FORBIDDEN if "Permission denied" in message else status.HTTP_400_BAD_REQUEST
            return Response({"error": message}, status=status_code)

        return Response({
            "status": "success",
            "message": message,
            "order": OrderSerializer(order).data,
            "details": extra,
        }, status=status.HTTP_200_OK)


class OrderPaymentDetailView(views.APIView):
    """
    Returns payment status, payment method, COD collection details,
    and the transaction audit ledger for an order.
    Access restricted to the order buyer, seller of items in the order, or staff.
    GET /api/v1/marketplace/orders/<identifier>/payment/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        user = request.user
        is_staff = _can_view_order_monitoring(user)
        is_buyer = (order.buyer_id == user.id)
        is_seller = OrderItem.objects.filter(order=order, listing__seller=user).exists()

        if not (is_staff or is_buyer or is_seller):
            return Response({"error": "You do not have permission to view payment details for this order."}, status=status.HTTP_403_FORBIDDEN)

        if order.payment_method == PaymentMethodChoices.ONLINE and order.payment_status == PaymentStatusChoices.PENDING:
            expiry_minutes = getattr(settings, 'PAYMENT_EXPIRY_MINUTES', 30)
            if order.created_at and order.created_at < timezone.now() - datetime.timedelta(minutes=expiry_minutes):
                PaymentService.cancel_unpaid_order(order, reason=f"Order payment window ({expiry_minutes} mins) expired.")
                order.refresh_from_db()

        transactions = PaymentTransaction.objects.filter(order=order).order_by('-created_at')
        tx_data = [
            {
                "id": str(tx.id),
                "transaction_type": tx.transaction_type,
                "provider": tx.provider,
                "amount": str(tx.amount),
                "currency": tx.currency,
                "status": tx.status,
                "provider_transaction_id": tx.provider_transaction_id,
                "provider_order_id": tx.provider_order_id,
                "error_message": tx.error_message,
                "created_at": tx.created_at.isoformat(),
            }
            for tx in transactions
        ]

        return Response({
            "order_number": order.order_number,
            "currency": order.currency,
            "total_amount": str(order.total_amount),
            "payment_method": order.payment_method,
            "payment_status": order.payment_status,
            "payment_reference": order.payment_reference,
            "paid_at": order.paid_at.isoformat() if order.paid_at else None,
            "cod_collection_status": order.cod_collection_status,
            "cod_collected_at": order.cod_collected_at.isoformat() if order.cod_collected_at else None,
            "cod_collected_by": order.cod_collected_by.email if order.cod_collected_by else None,
            "cod_collection_notes": order.cod_collection_notes,
            "transactions": tx_data,
        }, status=status.HTTP_200_OK)


# =============================================================================
# Phase 5 Task 2: Shipping, Logistics and Order Tracking Endpoints
# =============================================================================

def _resolve_shipment_by_identifier(identifier: str):
    """Helper to resolve a Shipment by UUID or shipment_number."""
    import uuid
    from apps.marketplace.models import Shipment
    try:
        uuid.UUID(str(identifier))
        return Shipment.objects.filter(id=identifier).select_related('order', 'seller', 'organisation').first()
    except (ValueError, AttributeError):
        return Shipment.objects.filter(shipment_number=identifier).select_related('order', 'seller', 'organisation').first()


def _is_seller_authorized_for_order(user, order) -> bool:
    """Checks if the user is a seller owning items in the order."""
    from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
    org_ids = set(OrganisationMembership.objects.filter(
        user=user,
        is_active=True,
        role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
    ).values_list('organisation_id', flat=True))

    return order.items.filter(
        models.Q(listing__seller=user) | models.Q(listing__organisation_id__in=org_ids)
    ).exists()


def _is_seller_authorized_for_shipment(user, shipment) -> bool:
    """Checks if the user is the seller who owns the shipment."""
    if shipment.seller_id == user.id:
        return True
    if shipment.organisation_id:
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        return OrganisationMembership.objects.filter(
            user=user,
            organisation_id=shipment.organisation_id,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).exists()
    return False


class SellerOrderShipmentListCreateView(views.APIView):
    """
    POST: Creates a fulfillment shipment for the seller's items in an order.
    GET: Lists shipments for this order owned by the seller.
    POST /api/v1/marketplace/seller/orders/<identifier>/shipments/
    GET  /api/v1/marketplace/seller/orders/<identifier>/shipments/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_order(request.user, order):
            return Response({"error": "You do not have permission to view shipments for this order."}, status=status.HTTP_403_FORBIDDEN)

        user = request.user
        if (user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF')))) and not (hasattr(user, 'has_role') and user.has_role('SELLER')):
            return Response(
                {"error": "Admin users cannot access seller order fulfillment."},
                status=status.HTTP_403_FORBIDDEN,
            )

        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        org_ids = set(OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True))

        shipments = order.shipments.filter(
            models.Q(seller=user) | models.Q(organisation_id__in=org_ids)
        ).prefetch_related('items__order_item', 'tracking_events').distinct()

        serializer = ShipmentSerializer(shipments, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request, identifier):
        if request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF'))):
            return Response(
                {"error": "Admin users cannot perform seller shipment fulfillment actions. Fulfillment must be managed by Sellers."},
                status=status.HTTP_403_FORBIDDEN,
            )

        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_order(request.user, order):
            return Response({"error": "You do not have permission to create shipments for this order."}, status=status.HTTP_403_FORBIDDEN)

        serializer = ShipmentCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            shipment = ShipmentService.create_seller_shipment(
                order=order,
                seller=request.user,
                items_payload=data['items'],
                carrier=data.get('carrier', CarrierChoices.OTHER),
                carrier_name=data.get('carrier_name', ''),
                tracking_number=data.get('tracking_number', ''),
                tracking_url=data.get('tracking_url', ''),
                estimated_delivery_at=data.get('estimated_delivery_at'),
                delivery_notes=data.get('delivery_notes', ''),
                dispatch_immediately=data.get('dispatch_immediately', False),
                actor=request.user,
            )
            return Response(
                {
                    "status": "success",
                    "message": f"Shipment {shipment.shipment_number} created successfully.",
                    "shipment": ShipmentSerializer(shipment).data,
                },
                status=status.HTTP_201_CREATED,
            )
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class SellerShipmentDetailView(views.APIView):
    """
    Retrieves full details and tracking timeline for a specific shipment.
    GET /api/v1/marketplace/seller/shipments/<identifier>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        shipment = _resolve_shipment_by_identifier(identifier)
        if not shipment:
            return Response({"error": f"Shipment '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_shipment(request.user, shipment):
            return Response({"error": "You do not have permission to view this shipment."}, status=status.HTTP_403_FORBIDDEN)

        serializer = ShipmentSerializer(shipment)
        return Response(serializer.data, status=status.HTTP_200_OK)


class SellerShipmentStatusUpdateView(views.APIView):
    """
    Updates the lifecycle status of a shipment (e.g. DISPATCHED, IN_TRANSIT, DELIVERED).
    PATCH /api/v1/marketplace/seller/shipments/<identifier>/status/
    """
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, identifier):
        if request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF'))):
            return Response(
                {"error": "Admin users cannot perform seller shipment fulfillment actions. Fulfillment must be managed by Sellers."},
                status=status.HTTP_403_FORBIDDEN,
            )

        shipment = _resolve_shipment_by_identifier(identifier)
        if not shipment:
            return Response({"error": f"Shipment '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_shipment(request.user, shipment):
            return Response({"error": "You do not have permission to update this shipment."}, status=status.HTTP_403_FORBIDDEN)

        serializer = ShipmentStatusUpdatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated_shipment = ShipmentService.update_shipment_status(
                shipment=shipment,
                new_status=data['status'],
                location=data.get('location', ''),
                description=data.get('description', ''),
                carrier_reference=data.get('carrier_reference', ''),
                actor=request.user,
            )
            return Response(
                {
                    "status": "success",
                    "message": f"Shipment {updated_shipment.shipment_number} status updated to '{updated_shipment.status}'.",
                    "shipment": ShipmentSerializer(updated_shipment).data,
                },
                status=status.HTTP_200_OK,
            )
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class SellerShipmentTrackingEventCreateView(views.APIView):
    """
    Appends an operational or carrier checkpoint tracking event to a shipment.
    POST /api/v1/marketplace/seller/shipments/<identifier>/events/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        if request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF'))):
            return Response(
                {"error": "Admin users cannot record seller shipment tracking events. Fulfillment must be managed by Sellers."},
                status=status.HTTP_403_FORBIDDEN,
            )

        shipment = _resolve_shipment_by_identifier(identifier)
        if not shipment:
            return Response({"error": f"Shipment '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_shipment(request.user, shipment):
            return Response({"error": "You do not have permission to update tracking for this shipment."}, status=status.HTTP_403_FORBIDDEN)

        serializer = TrackingEventCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        event = ShipmentService.add_tracking_event(
            shipment=shipment,
            status=data.get('status') or shipment.status,
            description=data['description'],
            location=data.get('location', ''),
            event_timestamp=data.get('event_timestamp'),
            external_checkpoint_id=data.get('external_checkpoint_id', ''),
            actor=request.user,
        )

        return Response(
            {
                "status": "success",
                "message": "Tracking event recorded successfully.",
                "event": TrackingEventSerializer(event).data,
                "shipment": ShipmentSerializer(shipment).data,
            },
            status=status.HTTP_201_CREATED,
        )


class BuyerOrderShipmentListView(views.APIView):
    """
    Lists all shipments and delivery tracking timelines for an order owned by the authenticated buyer.
    GET /api/v1/marketplace/buyer/orders/<identifier>/shipments/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        # Buyer ownership check (or authorized order monitoring staff/admin)
        if order.buyer_id != request.user.id and not _can_view_order_monitoring(request.user):
            return Response({"error": "You do not have permission to view shipments for this order."}, status=status.HTTP_403_FORBIDDEN)

        shipments = order.shipments.all().prefetch_related('items__order_item', 'tracking_events')
        serializer = ShipmentSerializer(shipments, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class ShipmentTrackingLookupView(views.APIView):
    """
    Direct tracking lookup by tracking number or shipment reference number.
    Access is open to the buyer of the order, seller of the shipment, or staff.
    GET /api/v1/marketplace/shipments/track/<tracking_number>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, tracking_number):
        from apps.marketplace.models import Shipment
        shipment = Shipment.objects.filter(
            models.Q(tracking_number=tracking_number) | models.Q(shipment_number=tracking_number)
        ).select_related('order', 'seller', 'organisation').prefetch_related('items__order_item', 'tracking_events').first()

        if not shipment:
            return Response({"error": f"No shipment found with tracking reference '{tracking_number}'."}, status=status.HTTP_404_NOT_FOUND)

        user = request.user
        is_staff = _can_view_order_monitoring(user)
        is_buyer = shipment.order.buyer_id == user.id
        is_seller = _is_seller_authorized_for_shipment(user, shipment)

        if not (is_staff or is_buyer or is_seller):
            return Response({"error": "You do not have permission to view this tracking information."}, status=status.HTTP_403_FORBIDDEN)

        serializer = ShipmentSerializer(shipment)
        return Response(serializer.data, status=status.HTTP_200_OK)


class AvailableCarriersView(views.APIView):
    """
    Returns supported logistics carriers appropriate for the order's destination country.
    GET /api/v1/marketplace/logistics/carriers/?country=India
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        country = request.query_params.get('country', '').strip()
        from apps.marketplace.pricing import PriceCalculationError, normalize_destination_country
        if not country:
            return Response(
                {"error": "A delivery country is required.", "code": "DELIVERY_COUNTRY_REQUIRED"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            country_iso, _ = normalize_destination_country(country)
        except PriceCalculationError as exc:
            return Response(
                {"error": str(exc), "code": "UNSUPPORTED_DELIVERY_COUNTRY"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        carriers = get_available_carriers_for_country(country_iso)
        return Response({
            "country": country_iso,
            "count": len(carriers),
            "carriers": carriers,
        }, status=status.HTTP_200_OK)


# =============================================================================
# Phase 5 Task 3: Returns, Refunds & Dispute Management API Views
# =============================================================================

from apps.marketplace.models import (
    ReturnRequest,
    ReturnRequestTypeChoices,
    ReturnRequestStatusChoices,
    ReturnReasonChoices,
    Refund,
    RefundStatusChoices,
    RefundMethodChoices,
    Dispute,
    DisputeEvent,
    DisputeCategoryChoices,
    DisputeStatusChoices,
    DisputePriorityChoices,
    DisputeResolutionChoices,
    DisputeEventTypeChoices,
)
from apps.marketplace.returns.service import (
    ReturnService,
    RefundService,
    DisputeService,
    _is_staff_or_admin,
    _has_permission,
    _is_seller_authorized_for_order,
    _is_seller_authorized_for_return,
)
from apps.marketplace.serializers import (
    ReturnRequestSerializer,
    ReturnRequestCreatePayloadSerializer,
    ReturnRequestReviewPayloadSerializer,
    RefundSerializer,
    RefundCreatePayloadSerializer,
    SellerRecordRefundPayloadSerializer,
    SellerRequestPlatformRefundPayloadSerializer,
    DisputeSerializer,
    DisputeEventSerializer,
    DisputeCreatePayloadSerializer,
    DisputeStatusUpdatePayloadSerializer,
    DisputeMessagePayloadSerializer,
)


def _resolve_return_by_identifier(identifier: str):
    """Helper to resolve a ReturnRequest by UUID or request_number."""
    import uuid
    from apps.marketplace.models import ReturnRequest
    try:
        uuid.UUID(str(identifier))
        return ReturnRequest.objects.filter(id=identifier).select_related('order', 'order_item', 'buyer', 'seller', 'reviewed_by').first()
    except (ValueError, AttributeError):
        return ReturnRequest.objects.filter(request_number=identifier).select_related('order', 'order_item', 'buyer', 'seller', 'reviewed_by').first()


def _resolve_dispute_by_identifier(identifier: str):
    """Helper to resolve a Dispute by UUID or dispute_number."""
    import uuid
    from apps.marketplace.models import Dispute
    try:
        uuid.UUID(str(identifier))
        return Dispute.objects.filter(id=identifier).select_related('order', 'buyer', 'seller', 'resolved_by').first()
    except (ValueError, AttributeError):
        return Dispute.objects.filter(dispute_number=identifier).select_related('order', 'buyer', 'seller', 'resolved_by').first()


def _resolve_refund_by_identifier(identifier: str):
    """Helper to resolve a Refund by UUID or refund_number."""
    import uuid
    from apps.marketplace.models import Refund
    try:
        uuid.UUID(str(identifier))
        return Refund.objects.filter(id=identifier).select_related('order', 'return_request', 'dispute', 'created_by', 'approved_by').first()
    except (ValueError, AttributeError):
        return Refund.objects.filter(refund_number=identifier).select_related('order', 'return_request', 'dispute', 'created_by', 'approved_by').first()


class BuyerOrderReturnEligibilityView(views.APIView):
    """
    GET /api/v1/marketplace/buyer/orders/<identifier>/return-eligibility/
    Evaluates cancellation and return eligibility for an order and its items.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "You do not have permission to inspect this order."}, status=status.HTTP_403_FORBIDDEN)

        can_cancel, cancel_reason, cancel_amount = ReturnService.get_cancellation_eligibility(order, request.user)
        can_return, return_reason, return_amount = ReturnService.get_return_eligibility(order, request.user)

        items_eligibility = []
        for item in order.items.all():
            i_can_cancel, i_cancel_reason, i_cancel_amt = ReturnService.get_cancellation_eligibility(order, request.user, order_item=item)
            i_can_return, i_return_reason, i_return_amt = ReturnService.get_return_eligibility(order, request.user, order_item=item)
            items_eligibility.append({
                "order_item_id": str(item.id),
                "title": item.title,
                "quantity": item.quantity,
                "total_amount": str(item.total_amount),
                "cancellation": {
                    "eligible": i_can_cancel,
                    "reason": i_cancel_reason,
                    "estimated_refund": str(i_cancel_amt),
                },
                "return": {
                    "eligible": i_can_return,
                    "reason": i_return_reason,
                    "estimated_refund": str(i_return_amt),
                },
            })

        return Response({
            "order_number": order.order_number,
            "currency": order.currency,
            "order_total": str(order.total_amount),
            "order_status": order.status,
            "payment_status": order.payment_status,
            "order_cancellation": {
                "eligible": can_cancel,
                "reason": cancel_reason,
                "estimated_refund": str(cancel_amount),
            },
            "order_return": {
                "eligible": can_return,
                "reason": return_reason,
                "estimated_refund": str(return_amount),
            },
            "items": items_eligibility,
        }, status=status.HTTP_200_OK)


class BuyerOrderReturnRequestCreateView(views.APIView):
    """
    POST /api/v1/marketplace/buyer/orders/<identifier>/returns/
    Creates a cancellation or return request for the order or a specific item.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "You can only create return/cancellation requests for your own orders."}, status=status.HTTP_403_FORBIDDEN)

        serializer = ReturnRequestCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        order_item = None
        item_id = data.get('order_item_id')
        if item_id:
            order_item = order.items.filter(id=item_id).first()
            if not order_item:
                return Response({"error": f"Item '{item_id}' not found in order {order.order_number}."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            req = ReturnService.create_return_request(
                order=order,
                buyer=request.user,
                request_type=data.get('request_type', ReturnRequestTypeChoices.RETURN),
                reason=data['reason'],
                description=data['description'],
                evidence_urls=data.get('evidence_urls', []),
                order_item=order_item,
                requested_quantity=data.get('requested_quantity', 1),
                actor=request.user,
            )
            return Response({
                "status": "success",
                "message": f"{req.get_request_type_display()} request {req.request_number} submitted successfully.",
                "return_request": ReturnRequestSerializer(req).data,
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class BuyerReturnRequestListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/buyer/returns/
    Lists all return and cancellation requests created by the buyer.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ReturnRequestSerializer

    def get_queryset(self):
        qs = ReturnRequest.objects.filter(buyer=self.request.user).select_related('order', 'order_item', 'buyer', 'seller', 'reviewed_by')
        req_type = self.request.query_params.get('type')
        if req_type:
            qs = qs.filter(request_type=req_type.strip().upper())
        st = self.request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        return qs


class BuyerReturnRequestDetailView(views.APIView):
    """
    GET /api/v1/marketplace/buyer/returns/<identifier>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        req = _resolve_return_by_identifier(identifier)
        if not req or req.buyer_id != request.user.id:
            return Response({"error": "Return request not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(ReturnRequestSerializer(req).data, status=status.HTTP_200_OK)


class BuyerReturnRequestCancelView(views.APIView):
    """
    POST /api/v1/marketplace/buyer/returns/<identifier>/cancel/
    Allows buyer to withdraw their pending return request.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        req = _resolve_return_by_identifier(identifier)
        if not req or req.buyer_id != request.user.id:
            return Response({"error": "Return request not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            updated = ReturnService.cancel_return_request_by_buyer(req, request.user)
            return Response({
                "status": "success",
                "message": f"Request {updated.request_number} has been cancelled.",
                "return_request": ReturnRequestSerializer(updated).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class SellerReturnRequestListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/seller/returns/
    Lists returns relating to the authenticated seller or seller's organisation.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ReturnRequestSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        if (user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF')))) and not (hasattr(user, 'has_role') and user.has_role('SELLER')):
            raise PermissionDenied("Admin users do not have access to the seller return list.")

        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        org_ids = set(OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True))

        qs = ReturnRequest.objects.filter(
            models.Q(seller=user) | models.Q(order_item__listing__organisation_id__in=org_ids)
        ).distinct()

        st = self.request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        req_type = self.request.query_params.get('type')
        if req_type:
            qs = qs.filter(request_type=req_type.strip().upper())
        return qs.select_related('order', 'order_item', 'buyer', 'seller', 'reviewed_by')


class SellerReturnRequestDetailView(views.APIView):
    """
    GET /api/v1/marketplace/seller/returns/<identifier>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        req = _resolve_return_by_identifier(identifier)
        if not req:
            return Response({"error": "Return request not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_return(request.user, req):
            return Response({"error": "You do not have permission to view this return request."}, status=status.HTTP_403_FORBIDDEN)

        return Response(ReturnRequestSerializer(req).data, status=status.HTTP_200_OK)


class SellerReturnRequestReviewView(views.APIView):
    """
    POST /api/v1/marketplace/seller/returns/<identifier>/review/
    Seller approves or rejects a return request.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        if (request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF')))) and not (hasattr(request.user, 'has_role') and request.user.has_role('SELLER')):
            return Response({"error": "Admin users do not have access to seller return fulfillment actions."}, status=status.HTTP_403_FORBIDDEN)

        req = _resolve_return_by_identifier(identifier)
        if not req:
            return Response({"error": "Return request not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReturnRequestReviewPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = ReturnService.review_return_request(
                return_request=req,
                actor=request.user,
                action=data['action'],
                seller_notes=data.get('seller_notes', ''),
                rejection_reason=data.get('rejection_reason', ''),
            )
            return Response({
                "status": "success",
                "message": f"Request {updated.request_number} has been {updated.status.lower()}.",
                "return_request": ReturnRequestSerializer(updated).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class SellerReturnRequestCompleteView(views.APIView):
    """
    POST /api/v1/marketplace/seller/returns/<identifier>/complete/
    Confirms physical receipt of returned item and restocks inventory.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        if (request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF')))) and not (hasattr(request.user, 'has_role') and request.user.has_role('SELLER')):
            return Response({"error": "Admin users do not have access to seller return fulfillment actions."}, status=status.HTTP_403_FORBIDDEN)

        req = _resolve_return_by_identifier(identifier)
        if not req:
            return Response({"error": "Return request not found."}, status=status.HTTP_404_NOT_FOUND)

        notes = request.data.get('notes', '')
        try:
            completed = ReturnService.complete_return_request(
                return_request=req,
                actor=request.user,
                notes=notes,
            )
            return Response({
                "status": "success",
                "message": f"Return {completed.request_number} completed and items restocked successfully.",
                "return_request": ReturnRequestSerializer(completed).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class BuyerOrderDisputeCreateView(views.APIView):
    """
    POST /api/v1/marketplace/buyer/orders/<identifier>/disputes/
    Buyer opens a commercial dispute for an order.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _has_permission(request.user, 'dispute.manage'):
            return Response({"error": "You can only raise disputes for your own orders."}, status=status.HTTP_403_FORBIDDEN)

        serializer = DisputeCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            dispute = DisputeService.create_dispute(
                order=order,
                buyer=request.user,
                category=data['category'],
                description=data['description'],
                evidence_urls=data.get('evidence_urls', []),
                priority=data.get('priority', DisputePriorityChoices.MEDIUM),
            )
            return Response({
                "status": "success",
                "message": f"Dispute {dispute.dispute_number} created successfully.",
                "dispute": DisputeSerializer(dispute).data,
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class BuyerDisputeListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/buyer/disputes/
    Lists disputes raised by the buyer.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DisputeSerializer

    def get_queryset(self):
        return Dispute.objects.filter(buyer=self.request.user).select_related('order', 'buyer', 'seller', 'resolved_by').prefetch_related('events__actor')


class SellerDisputeListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/seller/disputes/
    Lists disputes involving the seller's items/orders.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = DisputeSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        if (user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF')))) and not (hasattr(user, 'has_role') and user.has_role('SELLER')):
            raise PermissionDenied("Admin users do not have access to seller operational dispute workflows.")

        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        org_ids = set(OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True))

        return Dispute.objects.filter(
            models.Q(seller=user) | models.Q(order__items__listing__organisation_id__in=org_ids)
        ).distinct().select_related('order', 'buyer', 'seller', 'resolved_by').prefetch_related('events__actor')


class DisputeDetailView(views.APIView):
    """
    GET /api/v1/marketplace/disputes/<identifier>/
    Accessible to buyer, seller, or staff.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        dispute = _resolve_dispute_by_identifier(identifier)
        if not dispute:
            return Response({"error": "Dispute not found."}, status=status.HTTP_404_NOT_FOUND)

        is_buyer = dispute.buyer_id == request.user.id
        is_seller = dispute.seller_id == request.user.id or _is_seller_authorized_for_order(request.user, dispute.order, allow_staff=False)
        # Staff read access: 'dispute.manage', or 'order.refund' (read-only; refunds may reference disputes).
        is_staff = _has_permission(request.user, 'dispute.manage') or _has_permission(request.user, 'order.refund')

        if not (is_buyer or is_seller or is_staff):
            return Response({"error": "You do not have permission to view this dispute."}, status=status.HTTP_403_FORBIDDEN)

        return Response(DisputeSerializer(dispute).data, status=status.HTTP_200_OK)


class DisputeMessageCreateView(views.APIView):
    """
    POST /api/v1/marketplace/disputes/<identifier>/messages/
    Allows buyer, seller, or staff to post messages and evidence to the dispute thread.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        dispute = _resolve_dispute_by_identifier(identifier)
        if not dispute:
            return Response({"error": "Dispute not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = DisputeMessagePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            evt = DisputeService.add_dispute_message(
                dispute=dispute,
                actor=request.user,
                message=data['message'],
                attachments=data.get('attachments', []),
            )
            return Response({
                "status": "success",
                "message": "Message posted successfully.",
                "event": DisputeEventSerializer(evt).data,
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            return Response({"error": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_403_FORBIDDEN if "Permission" in str(e) else status.HTTP_400_BAD_REQUEST)


class OrderRefundSummaryView(views.APIView):
    """
    GET /api/v1/marketplace/orders/<identifier>/refund-summary/
    Calculates current refundable balance, paid amount, and existing refunds.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        if _is_vehicle_order_identifier(identifier):
            return Response({
                "error": "Vehicle orders use offline direct payment between buyer and dealer and are not eligible for platform payment gateway refunds.",
                "is_vehicle_order": True,
            }, status=status.HTTP_400_BAD_REQUEST)

        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        is_authorized = (
            order.buyer_id == request.user.id
            or _is_seller_authorized_for_order(request.user, order, allow_staff=False)
            or _has_permission(request.user, 'order.refund')
        )
        if not is_authorized:
            return Response({"error": "Permission denied to inspect refund summary."}, status=status.HTTP_403_FORBIDDEN)

        summary = RefundService.get_order_refund_summary(order)
        summary["refunds"] = RefundSerializer(order.refunds.all().order_by('-created_at'), many=True).data
        # G17a: chargeback state is internal; expose it to refund/finance staff only (buyer/seller notice deferred).
        if _has_permission(request.user, 'order.refund') or _has_permission(request.user, 'finance.payout'):
            from apps.marketplace.payments import chargebacks
            disputes = chargebacks.dispute_states(order)
            blocking = [d for d in disputes if d["blocks_refunds"]]
            summary["chargebacks"] = disputes
            summary["chargeback_refund_block_code"] = (
                ("CHARGEBACK_LOST" if any(d["state"] == chargebacks.STATE_LOST for d in blocking)
                 else "CHARGEBACK_OPEN") if blocking else None
            )
        return Response(summary, status=status.HTTP_200_OK)


def _refund_error_body(exc, msg):
    """400 body for refund actions: existing message, plus a machine-readable code when the service set one
    (e.g. G17a CHARGEBACK_OPEN / CHARGEBACK_LOST, ENG-05a seller-share codes). Additive only."""
    body = {"error": msg}
    if getattr(exc, 'code', None):
        body["code"] = exc.code
    return body


class AdminOrderRefundCreateView(views.APIView):
    """
    POST /api/v1/marketplace/admin/orders/<identifier>/refund/
    Staff or Admin issues a refund for an order.
    Requires 'order.refund' or 'finance.payout' permission.
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('order.refund', 'finance.payout')]

    def post(self, request, identifier):
        if _is_vehicle_order_identifier(identifier):
            return Response({
                "error": "Vehicle orders use offline direct payment between buyer and dealer and are not eligible for platform payment gateway refunds.",
                "is_vehicle_order": True,
            }, status=status.HTTP_400_BAD_REQUEST)

        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = RefundCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        return_request = None
        if data.get('return_request_id'):
            return_request = _resolve_return_by_identifier(data['return_request_id'])
            if return_request and return_request.order_id != order.id:
                return_request = None

        dispute = None
        if data.get('dispute_id'):
            dispute = _resolve_dispute_by_identifier(data['dispute_id'])
            if dispute and dispute.order_id != order.id:
                dispute = None

        try:
            refund = RefundService.create_refund(
                order=order,
                amount=data['amount'],
                reason=data['reason'],
                actor=request.user,
                return_request=return_request,
                dispute=dispute,
                refund_method=data.get('refund_method'),
                notes=data.get('notes', ''),
                auto_process=data.get('auto_process', False),
            )
            return Response({
                "status": "success",
                "message": f"Refund {refund.refund_number} ({refund.currency} {refund.amount}) created successfully.",
                "refund": RefundSerializer(refund).data,
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response(_refund_error_body(e, msg), status=status.HTTP_400_BAD_REQUEST)


class AdminRefundListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/admin/refunds/
    Lists all platform refunds for operations staff with refund/payout permissions.
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('order.refund', 'finance.payout')]
    serializer_class = RefundSerializer

    def get_queryset(self):
        user = self.request.user
        if not (_has_permission(user, 'order.refund') or _has_permission(user, 'finance.payout')):
            raise PermissionDenied("You do not have permission to view platform refunds.")
        qs = Refund.objects.all().select_related('order', 'return_request', 'dispute', 'created_by', 'approved_by')
        st = self.request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        return qs


class AdminRefundProcessView(views.APIView):
    """
    POST /api/v1/marketplace/admin/refunds/<identifier>/process/
    Marks a pending or manual refund as processed/settled.
    Requires 'order.refund' or 'finance.payout' permission.
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('order.refund', 'finance.payout')]

    def post(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        gateway_reference = request.data.get('gateway_reference', '')
        notes = request.data.get('notes', '')

        try:
            processed = RefundService.process_refund(
                refund=refund,
                actor=request.user,
                gateway_reference=gateway_reference,
                notes=notes,
            )
            return Response({
                "status": "success",
                "message": f"Refund {processed.refund_number} marked as {processed.status}.",
                "refund": RefundSerializer(processed).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response(_refund_error_body(e, msg), status=status.HTTP_400_BAD_REQUEST)


class AdminRefundApproveView(views.APIView):
    """
    POST /api/v1/marketplace/admin/refunds/<identifier>/approve/
    Staff or Admin approves a pending refund and triggers gateway refund dispatch or manual settlement.
    Requires 'order.refund' or 'finance.payout' permission.
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('order.refund', 'finance.payout')]

    def post(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        notes = request.data.get('notes', '')
        try:
            approved = RefundService.approve_refund(
                refund=refund,
                actor=request.user,
                notes=notes,
            )
            return Response({
                "status": "success",
                "message": f"Refund {approved.refund_number} approved and status updated to {approved.status}.",
                "refund": RefundSerializer(approved).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response(_refund_error_body(e, msg), status=status.HTTP_400_BAD_REQUEST)


class AdminRefundRejectView(views.APIView):
    """
    POST /api/v1/marketplace/admin/refunds/<identifier>/reject/
    Staff or Admin rejects a refund request, recording cancellation and failure reason.
    Requires 'order.refund' or 'finance.payout' permission.
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('order.refund', 'finance.payout')]

    def post(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        reason = request.data.get('reason', '')
        if not reason:
            return Response({"error": "A rejection reason is required."}, status=status.HTTP_400_BAD_REQUEST)

        try:
            rejected = RefundService.reject_refund(
                refund=refund,
                actor=request.user,
                reason=reason,
            )
            return Response({
                "status": "success",
                "message": f"Refund {rejected.refund_number} rejected.",
                "refund": RefundSerializer(rejected).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class AdminRefundDispatchView(views.APIView):
    """
    POST /api/v1/marketplace/admin/refunds/<identifier>/dispatch/
    Dispatches an approved refund to the payment gateway (Razorpay/Stripe).
    Strictly requires 'finance.payout' permission.
    """
    permission_classes = [IsPlatformStaff, HasPermission('finance.payout')]

    def post(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            dispatched = RefundService.dispatch_gateway_refund(
                refund=refund,
                actor=request.user,
            )
            return Response({
                "status": "success",
                "message": f"Gateway refund {dispatched.gateway_refund_id} dispatched successfully.",
                "refund": RefundSerializer(dispatched).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response(_refund_error_body(e, msg), status=status.HTTP_400_BAD_REQUEST)


class AdminRefundReconcileView(views.APIView):
    """
    POST /api/v1/marketplace/admin/refunds/<identifier>/reconcile/
    Staff or Admin queries the payment gateway to reconcile an ambiguous (PROCESSING_UNKNOWN) refund.
    Requires 'finance.payout' permission.
    """
    permission_classes = [IsPlatformStaff, HasPermission('finance.payout')]

    def post(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            manual_resolution = request.data.get('manual_resolution')
            reason = request.data.get('reason', '')
            evidence = request.data.get('evidence')
            gateway_reference = request.data.get('gateway_reference')
            ticket_reference = request.data.get('ticket_reference')
            if manual_resolution:
                reconciled = RefundService.manual_resolve_unknown_refund(
                    refund=refund,
                    actor=request.user,
                    resolution=manual_resolution,
                    reason=reason,
                    evidence=evidence,
                    gateway_reference=gateway_reference,
                    ticket_reference=ticket_reference,
                )
                return Response({
                    "status": "success",
                    "outcome": f"MANUAL_{reconciled.status}",
                    "message": f"Refund {reconciled.refund_number} manually resolved to {reconciled.status}.",
                    "refund": RefundSerializer(reconciled).data,
                }, status=status.HTTP_200_OK)

            reconciled, outcome = RefundService.reconcile_refund(
                refund=refund,
                actor=request.user,
            )
            return Response({
                "status": "success",
                "outcome": outcome,
                "message": f"Refund {reconciled.refund_number} reconciliation outcome: {outcome} (current status: {reconciled.status}).",
                "refund": RefundSerializer(reconciled).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)



class BuyerRefundListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/buyer/refunds/
    Lists all refunds for orders placed by the authenticated buyer.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = RefundSerializer

    def get_queryset(self):
        user = self.request.user
        qs = Refund.objects.filter(order__buyer=user).select_related('order', 'return_request', 'dispute', 'created_by', 'approved_by')
        st = self.request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        return qs


class BuyerRefundDetailView(views.APIView):
    """
    GET /api/v1/marketplace/buyer/refunds/<identifier>/
    Retrieves detail of a refund for an order placed by the authenticated buyer.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        if refund.order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "Permission denied to view this refund."}, status=status.HTTP_403_FORBIDDEN)

        return Response(RefundSerializer(refund).data, status=status.HTTP_200_OK)


class BuyerRefundConfirmReceiptView(views.APIView):
    """
    POST /api/v1/marketplace/buyer/refunds/<identifier>/confirm-receipt/
    Allows the ordering buyer to confirm receipt of directly settled refund funds (e.g. UTR / bank transfer).
    Transitions the refund from PROCESSING to SUCCEEDED and completes the linked return request.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        if refund.order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "Permission denied: Only the ordering buyer can confirm receipt of this refund."}, status=status.HTTP_403_FORBIDDEN)

        try:
            confirmed_refund = RefundService.confirm_refund_receipt(refund, request.user)
            return Response(
                {
                    "status": "success",
                    "message": "Refund receipt confirmed successfully.",
                    "refund": RefundSerializer(confirmed_refund).data,
                },
                status=status.HTTP_200_OK,
            )
        except DjangoValidationError as exc:
            return Response({"error": str(exc)}, status=status.HTTP_400_BAD_REQUEST)


class SellerRefundListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/seller/refunds/
    Lists refunds associated with items/orders sold by the authenticated seller or seller's organisation.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = RefundSerializer

    def get_queryset(self):
        from rest_framework.exceptions import PermissionDenied
        user = self.request.user
        if (user.is_staff or user.is_superuser or (hasattr(user, 'has_role') and (user.has_role('ADMIN') or user.has_role('STAFF')))) and not (hasattr(user, 'has_role') and user.has_role('SELLER')):
            raise PermissionDenied("Admin users do not have access to the seller refund list.")

        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        org_ids = set(OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True))

        qs = Refund.objects.filter(
            models.Q(order__items__listing__seller=user) |
            models.Q(order__items__listing__organisation_id__in=org_ids)
        ).distinct().select_related('order', 'return_request', 'dispute', 'created_by', 'approved_by')

        st = self.request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        return qs


class SellerRefundDetailView(views.APIView):
    """
    GET /api/v1/marketplace/seller/refunds/<identifier>/
    Retrieves detail of a refund for an order sold by the authenticated seller.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        refund = _resolve_refund_by_identifier(identifier)
        if not refund:
            return Response({"error": "Refund not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_order(request.user, refund.order):
            return Response({"error": "Permission denied to view this refund."}, status=status.HTTP_403_FORBIDDEN)

        return Response(RefundSerializer(refund).data, status=status.HTTP_200_OK)


class SellerOrderRecordRefundView(views.APIView):
    """
    POST /api/v1/marketplace/seller/orders/<identifier>/record-refund/
    Seller records a direct settlement refund (e.g. UTR / bank wire or cash) with evidence.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        if (request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF')))) and not (hasattr(request.user, 'has_role') and request.user.has_role('SELLER')):
            return Response({"error": "Admin users do not have access to seller operational refund actions."}, status=status.HTTP_403_FORBIDDEN)

        if _is_vehicle_order_identifier(identifier):
            return Response({
                "error": "Vehicle orders use offline direct payment between buyer and dealer and are not eligible for marketplace refunds.",
                "is_vehicle_order": True,
            }, status=status.HTTP_400_BAD_REQUEST)

        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_order(request.user, order):
            return Response({"error": "You are not authorized to record refunds for this order."}, status=status.HTTP_403_FORBIDDEN)

        serializer = SellerRecordRefundPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        return_request = None
        if data.get('return_request_id'):
            return_request = _resolve_return_by_identifier(data['return_request_id'])
            if return_request and return_request.order_id != order.id:
                return_request = None

        try:
            refund = RefundService.record_seller_direct_refund(
                order=order,
                amount=data['amount'],
                actor=request.user,
                transaction_reference=data['transaction_reference'],
                reason=data.get('reason', ''),
                refund_method=data.get('refund_method', RefundMethodChoices.BANK_TRANSFER),
                evidence_url=data.get('evidence_url', ''),
                return_request=return_request,
                notes=data.get('notes', ''),
            )
            return Response({
                "status": "success",
                "message": f"Direct refund {refund.refund_number} recorded successfully.",
                "refund": RefundSerializer(refund).data,
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            body = {"error": msg}
            if getattr(e, 'code', None):
                body["code"] = e.code
            return Response(body, status=status.HTTP_400_BAD_REQUEST)


class SellerOrderRequestPlatformRefundView(views.APIView):
    """
    POST /api/v1/marketplace/seller/orders/<identifier>/request-platform-refund/
    Seller requests platform gateway refund for an approved return on an online-paid order.
    The refund is created with status PENDING for finance authorization and gateway dispatch.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        if (request.user.is_staff or request.user.is_superuser or (hasattr(request.user, 'has_role') and (request.user.has_role('ADMIN') or request.user.has_role('STAFF')))) and not (hasattr(request.user, 'has_role') and request.user.has_role('SELLER')):
            return Response({"error": "Admin users do not have access to seller operational refund actions."}, status=status.HTTP_403_FORBIDDEN)

        if _is_vehicle_order_identifier(identifier):
            return Response({
                "error": "Vehicle orders use offline direct payment between buyer and dealer and are not eligible for marketplace refunds.",
                "is_vehicle_order": True,
            }, status=status.HTTP_400_BAD_REQUEST)

        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if not _is_seller_authorized_for_order(request.user, order):
            return Response({"error": "You are not authorized to request refunds for this order."}, status=status.HTTP_403_FORBIDDEN)

        serializer = SellerRequestPlatformRefundPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        return_request = None
        if data.get('return_request_id'):
            return_request = _resolve_return_by_identifier(data['return_request_id'])
            if return_request and return_request.order_id != order.id:
                return_request = None

        try:
            refund = RefundService.create_refund(
                order=order,
                amount=data['amount'],
                reason=data['reason'],
                actor=request.user,
                return_request=return_request,
                refund_method=RefundMethodChoices.ORIGINAL_PAYMENT,
                notes=data.get('notes', ''),
                auto_process=False,
                enforce_seller_share=True,  # ENG-05a: seller-initiated request limited to own share
            )
            return Response({
                "status": "success",
                "message": f"Platform refund request {refund.refund_number} queued for Finance approval.",
                "refund": RefundSerializer(refund).data,
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            body = {"error": msg}
            if getattr(e, 'code', None):
                body["code"] = e.code
            return Response(body, status=status.HTTP_400_BAD_REQUEST)


class AdminDisputeListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/admin/disputes/
    Lists all commercial disputes for adjudication by staff with 'dispute.manage'.
    """
    permission_classes = [IsPlatformStaff, HasPermission('dispute.manage')]
    serializer_class = DisputeSerializer

    def get_queryset(self):
        user = self.request.user
        if not _has_permission(user, 'dispute.manage'):
            raise PermissionDenied("You do not have permission to review disputes.")
        qs = Dispute.objects.all().select_related('order', 'buyer', 'seller', 'resolved_by').prefetch_related('events__actor')
        st = self.request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        cat = self.request.query_params.get('category')
        if cat:
            qs = qs.filter(category=cat.strip().upper())
        return qs


class AdminDisputeStatusUpdateView(views.APIView):
    """
    POST /api/v1/marketplace/admin/disputes/<identifier>/status/
    Adjudicates a dispute, changes its status, and records official decisions.
    Requires 'dispute.manage' permission.
    """
    permission_classes = [IsPlatformStaff, HasPermission('dispute.manage')]

    def post(self, request, identifier):
        dispute = _resolve_dispute_by_identifier(identifier)
        if not dispute:
            return Response({"error": "Dispute not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = DisputeStatusUpdatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = DisputeService.update_dispute_status(
                dispute=dispute,
                actor=request.user,
                new_status=data['status'],
                resolution=data.get('resolution', ''),
                resolution_notes=data.get('resolution_notes', ''),
            )
            return Response({
                "status": "success",
                "message": f"Dispute {updated.dispute_number} updated to {updated.status}.",
                "dispute": DisputeSerializer(updated).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


# =============================================================================
# Phase 5 Task 4: Reviews, Ratings & Seller Reputation API Views
# =============================================================================

from apps.marketplace.models import (
    ProductReview,
    SellerReview,
    ReviewReport,
    ReviewStatusChoices,
    ReviewReportReasonChoices,
    ReviewReportStatusChoices,
    ReviewReportActionChoices,
)
from apps.marketplace.reviews import (
    ReviewEligibilityService,
    ReputationService,
    ReviewWorkflowService,
    _is_staff_or_admin,
    _can_moderate_reviews,
    _is_seller_authorized_for_review,
)
from apps.marketplace.serializers import (
    ProductReviewSerializer,
    ProductReviewCreatePayloadSerializer,
    ProductReviewUpdatePayloadSerializer,
    SellerReviewSerializer,
    SellerReviewCreatePayloadSerializer,
    ReviewSellerReplyPayloadSerializer,
    ReviewReportSerializer,
    ReviewReportCreatePayloadSerializer,
    ReviewReportResolvePayloadSerializer,
    ReviewModerationPayloadSerializer,
)


class BuyerOrderReviewEligibilityView(views.APIView):
    """
    GET /api/v1/marketplace/buyer/orders/<identifier>/review-eligibility/
    Evaluates review eligibility for all items in an order.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "You do not have permission to inspect this order."}, status=status.HTTP_403_FORBIDDEN)

        eligibility_data = ReviewEligibilityService.get_order_review_eligibility(order, request.user)
        return Response(eligibility_data, status=status.HTTP_200_OK)


class BuyerOrderReviewCreateView(views.APIView):
    """
    POST /api/v1/marketplace/buyer/orders/<identifier>/reviews/
    Submits a product review (and optional seller rating) for an eligible purchase.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, identifier):
        order = _resolve_order_by_identifier(identifier)
        if not order:
            return Response({"error": f"Order '{identifier}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "You can only review purchases from your own orders."}, status=status.HTTP_403_FORBIDDEN)

        serializer = ProductReviewCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        order_item_id = data['order_item_id']
        order_item = order.items.filter(id=order_item_id).first()
        if not order_item:
            return Response({"error": f"Order item '{order_item_id}' not found in order '{order.order_number}'."}, status=status.HTTP_404_NOT_FOUND)

        try:
            review = ReviewWorkflowService.create_product_review(
                buyer=request.user,
                order=order,
                order_item=order_item,
                rating=data['rating'],
                comment=data['comment'],
                title=data.get('title', ''),
                seller_rating=data.get('seller_rating'),
                seller_comment=data.get('seller_comment', ''),
                actor=request.user,
            )
            return Response(ProductReviewSerializer(review).data, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class ProductReviewListCreateView(views.APIView):
    """
    GET /api/v1/marketplace/reviews/
    POST /api/v1/marketplace/reviews/
    Lists reviews or creates a review from direct payload.
    """
    def get_permissions(self):
        if self.request.method == 'POST':
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def get(self, request):
        qs = ProductReview.objects.select_related('order', 'order_item', 'listing', 'buyer', 'seller', 'organisation').all()

        # Public browsing only sees approved reviews; moderators may filter by status
        if not request.user.is_authenticated or not _can_moderate_reviews(request.user):
            qs = qs.filter(status=ReviewStatusChoices.APPROVED)
        else:
            status_param = request.query_params.get('status')
            if status_param and status_param != 'ALL':
                qs = qs.filter(status=status_param.strip().upper())

        listing_id = request.query_params.get('listing') or request.query_params.get('listing_id')
        if listing_id:
            qs = qs.filter(listing_id=listing_id)

        seller_id = request.query_params.get('seller') or request.query_params.get('seller_id')
        if seller_id:
            qs = qs.filter(seller_id=seller_id)

        buyer_id = request.query_params.get('buyer') or request.query_params.get('buyer_id')
        if buyer_id:
            if buyer_id == 'me' and request.user.is_authenticated:
                qs = qs.filter(buyer=request.user)
            else:
                qs = qs.filter(buyer_id=buyer_id)

        rating_param = request.query_params.get('rating')
        if rating_param:
            try:
                qs = qs.filter(rating=int(rating_param))
            except ValueError:
                pass

        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(qs, request)
        serializer = ProductReviewSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        serializer = ProductReviewCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        order_item_id = data['order_item_id']
        order_item = OrderItem.objects.select_related('order', 'listing', 'listing__seller').filter(id=order_item_id).first()
        if not order_item:
            return Response({"error": f"Order item '{order_item_id}' not found."}, status=status.HTTP_404_NOT_FOUND)

        order = order_item.order
        try:
            review = ReviewWorkflowService.create_product_review(
                buyer=request.user,
                order=order,
                order_item=order_item,
                rating=data['rating'],
                comment=data['comment'],
                title=data.get('title', ''),
                seller_rating=data.get('seller_rating'),
                seller_comment=data.get('seller_comment', ''),
                actor=request.user,
            )
            return Response(ProductReviewSerializer(review).data, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class ProductReviewDetailUpdateDeleteView(views.APIView):
    """
    GET /api/v1/marketplace/reviews/<uuid:id>/
    PATCH /api/v1/marketplace/reviews/<uuid:id>/
    DELETE /api/v1/marketplace/reviews/<uuid:id>/
    Retrieves, edits, or deletes an individual product review.
    """
    def get_permissions(self):
        if self.request.method in ('PATCH', 'DELETE'):
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def get(self, request, id):
        review = ProductReview.objects.select_related('order', 'order_item', 'listing', 'buyer', 'seller').filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        # Non-approved reviews visible only to author or staff/admin
        if review.status != ReviewStatusChoices.APPROVED:
            if not request.user.is_authenticated or (request.user.id != review.buyer_id and not _can_moderate_reviews(request.user)):
                return Response({"error": "Review not found or not published."}, status=status.HTTP_404_NOT_FOUND)

        return Response(ProductReviewSerializer(review).data, status=status.HTTP_200_OK)

    def patch(self, request, id):
        review = ProductReview.objects.filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ProductReviewUpdatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = ReviewWorkflowService.update_product_review(
                review=review,
                user=request.user,
                rating=data.get('rating'),
                title=data.get('title'),
                comment=data.get('comment'),
            )
            return Response(ProductReviewSerializer(updated).data, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)

    def delete(self, request, id):
        review = ProductReview.objects.filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        try:
            ReviewWorkflowService.delete_product_review(review, request.user)
            return Response({"message": "Review deleted successfully."}, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            return Response({"error": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_403_FORBIDDEN)


class ProductReviewSellerReplyView(views.APIView):
    """
    POST /api/v1/marketplace/reviews/<uuid:id>/reply/
    Allows the merchant to post a public response to a product review.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        review = ProductReview.objects.filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReviewSellerReplyPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated = ReviewWorkflowService.add_seller_reply(review, request.user, serializer.validated_data['reply'])
            return Response(ProductReviewSerializer(updated).data, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            return Response({"error": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_403_FORBIDDEN)


class ProductReviewReportView(views.APIView):
    """
    POST /api/v1/marketplace/reviews/<uuid:id>/report/
    Flags an inappropriate review for admin moderation.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        review = ProductReview.objects.filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReviewReportCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            report = ReviewWorkflowService.report_review(
                user=request.user,
                review=review,
                reason=serializer.validated_data['reason'],
                details=serializer.validated_data.get('details', ''),
            )
            return Response({
                "message": "Review reported successfully. Our moderation team will investigate.",
                "report_id": str(report.id),
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class ProductReviewHelpfulVoteView(views.APIView):
    """
    POST /api/v1/marketplace/reviews/<uuid:id>/helpful/
    Toggles a helpful vote on a product review.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        review = ProductReview.objects.filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        has_voted, total_votes = ReviewWorkflowService.vote_helpful(request.user, review)
        return Response({
            "has_voted": has_voted,
            "helpful_votes": total_votes,
        }, status=status.HTTP_200_OK)


class BuyerReviewsListView(views.APIView):
    """
    GET /api/v1/marketplace/buyer/reviews/
    Lists reviews submitted by the current authenticated buyer.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        qs = ProductReview.objects.filter(buyer=request.user).select_related('order', 'order_item', 'listing', 'seller', 'organisation').order_by('-created_at')
        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(qs, request)
        serializer = ProductReviewSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class MarketplacePartReviewsView(views.APIView):
    """
    GET /api/v1/marketplace/browse/parts/<uuid:id>/reviews/
    Public listing reviews view returning paginated approved reviews and aggregated rating summary.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        part = SparePartListing.objects.filter(id=id).first()
        if not part:
            return Response({"error": "Spare part listing not found."}, status=status.HTTP_404_NOT_FOUND)

        summary = ReputationService.get_product_rating_summary(part)

        qs = ProductReview.objects.filter(
            listing=part,
            status=ReviewStatusChoices.APPROVED,
        ).select_related('buyer', 'seller', 'seller_replied_by').order_by('-created_at')

        rating_filter = request.query_params.get('rating')
        if rating_filter:
            try:
                qs = qs.filter(rating=int(rating_filter))
            except ValueError:
                pass

        paginator = PageNumberPagination()
        paginator.page_size = int(request.query_params.get('page_size', 10))
        page = paginator.paginate_queryset(qs, request)
        serialized_reviews = ProductReviewSerializer(page, many=True).data

        response_data = paginator.get_paginated_response(serialized_reviews).data
        response_data['summary'] = summary
        return Response(response_data, status=status.HTTP_200_OK)


class SellerReputationView(views.APIView):
    """
    GET /api/v1/marketplace/sellers/<uuid:id>/reputation/
    Public seller reputation summary.
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, id):
        seller = User.objects.filter(id=id).first()
        if not seller:
            return Response({"error": "Seller not found."}, status=status.HTTP_404_NOT_FOUND)

        summary = ReputationService.get_seller_reputation_summary(seller)
        return Response(summary, status=status.HTTP_200_OK)


class SellerReviewsListView(views.APIView):
    """
    GET /api/v1/marketplace/seller/reviews/
    Lists reviews received on the authenticated seller's inventory and orders.
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        user_org_ids = list(OrganisationMembership.objects.filter(
            user=user,
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
        ).values_list('organisation_id', flat=True))

        qs = ProductReview.objects.filter(
            models.Q(seller=user) | models.Q(organisation_id__in=user_org_ids)
        ).select_related('order', 'order_item', 'listing', 'buyer', 'organisation').order_by('-created_at')

        # Filters
        st = request.query_params.get('status')
        if st and st != 'ALL':
            qs = qs.filter(status=st.strip().upper())

        rating_param = request.query_params.get('rating')
        if rating_param:
            try:
                qs = qs.filter(rating=int(rating_param))
            except ValueError:
                pass

        has_reply = request.query_params.get('has_reply')
        if has_reply is not None:
            if has_reply.lower() in ('true', '1'):
                qs = qs.exclude(seller_reply='')
            elif has_reply.lower() in ('false', '0'):
                qs = qs.filter(seller_reply='')

        reputation = ReputationService.get_seller_reputation_summary(user)

        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(qs, request)
        serialized_reviews = ProductReviewSerializer(page, many=True).data

        response_data = paginator.get_paginated_response(serialized_reviews).data
        response_data['reputation'] = reputation
        return Response(response_data, status=status.HTTP_200_OK)


class SellerRatingListCreateView(views.APIView):
    """
    GET /api/v1/marketplace/seller-ratings/
    POST /api/v1/marketplace/seller-ratings/
    List seller reviews or submit a seller rating directly.
    """
    def get_permissions(self):
        if self.request.method == 'POST':
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def get(self, request):
        qs = SellerReview.objects.select_related('order', 'buyer', 'seller', 'organisation').all()
        seller_id = request.query_params.get('seller') or request.query_params.get('seller_id')
        if seller_id:
            qs = qs.filter(seller_id=seller_id)

        buyer_id = request.query_params.get('buyer') or request.query_params.get('buyer_id')
        if buyer_id:
            if buyer_id == 'me' and request.user.is_authenticated:
                qs = qs.filter(buyer=request.user)
            else:
                qs = qs.filter(buyer_id=buyer_id)

        if not request.user.is_authenticated or not _can_moderate_reviews(request.user):
            qs = qs.filter(status=ReviewStatusChoices.APPROVED)

        paginator = PageNumberPagination()
        paginator.page_size = 20
        page = paginator.paginate_queryset(qs, request)
        serializer = SellerReviewSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        serializer = SellerReviewCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        order = _resolve_order_by_identifier(data['order_id'])
        if not order:
            return Response({"error": f"Order '{data['order_id']}' not found."}, status=status.HTTP_404_NOT_FOUND)

        if order.buyer_id != request.user.id and not _is_staff_or_admin(request.user):
            return Response({"error": "You can only rate sellers for your own purchases."}, status=status.HTTP_403_FORBIDDEN)

        if order.status == OrderStatusChoices.CANCELLED:
            return Response({"error": "Cannot submit rating for a cancelled order."}, status=status.HTTP_400_BAD_REQUEST)

        seller = User.objects.filter(id=data['seller_id']).first()
        if not seller:
            return Response({"error": f"Seller '{data['seller_id']}' not found."}, status=status.HTTP_404_NOT_FOUND)

        # Check duplicate
        if SellerReview.objects.filter(order=order, seller=seller).exists():
            return Response({"error": "You have already submitted a rating for this seller on this order."}, status=status.HTTP_400_BAD_REQUEST)

        seller_review = SellerReview.objects.create(
            order=order,
            buyer=request.user,
            seller=seller,
            rating=data['rating'],
            communication_rating=data.get('communication_rating'),
            delivery_rating=data.get('delivery_rating'),
            item_description_rating=data.get('item_description_rating'),
            comment=data.get('comment', '').strip(),
            status=ReviewStatusChoices.APPROVED,
            is_verified_purchase=True,
        )

        record_audit_entry(
            event_type="marketplace.seller_review.created",
            action="marketplace:seller_review.create",
            resource_type="SellerReview",
            resource_id=str(seller_review.id),
            actor_id=request.user.id,
            metadata={
                "order_id": str(order.id),
                "seller_id": str(seller.id),
                "rating": data['rating'],
            },
        )

        return Response(SellerReviewSerializer(seller_review).data, status=status.HTTP_201_CREATED)


class SellerRatingDetailView(views.APIView):
    """
    GET /api/v1/marketplace/seller-ratings/<uuid:id>/
    PATCH /api/v1/marketplace/seller-ratings/<uuid:id>/
    DELETE /api/v1/marketplace/seller-ratings/<uuid:id>/
    """
    def get_permissions(self):
        if self.request.method in ('PATCH', 'DELETE'):
            return [permissions.IsAuthenticated()]
        return [permissions.AllowAny()]

    def get(self, request, id):
        sr = SellerReview.objects.select_related('order', 'buyer', 'seller').filter(id=id).first()
        if not sr:
            return Response({"error": "Seller rating not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(SellerReviewSerializer(sr).data, status=status.HTTP_200_OK)

    def patch(self, request, id):
        sr = SellerReview.objects.filter(id=id).first()
        if not sr:
            return Response({"error": "Seller rating not found."}, status=status.HTTP_404_NOT_FOUND)

        if sr.buyer_id != request.user.id and not _can_moderate_reviews(request.user):
            return Response({"error": "You are not authorized to edit this rating."}, status=status.HTTP_403_FORBIDDEN)

        rating = request.data.get('rating')
        if rating is not None:
            try:
                rating_int = int(rating)
                if not (1 <= rating_int <= 5):
                    return Response({"error": "Rating must be between 1 and 5."}, status=status.HTTP_400_BAD_REQUEST)
                sr.rating = rating_int
            except (ValueError, TypeError):
                return Response({"error": "Rating must be an integer."}, status=status.HTTP_400_BAD_REQUEST)

        if 'comment' in request.data:
            sr.comment = str(request.data['comment']).strip()

        sr.save(update_fields=['rating', 'comment', 'updated_at'])
        return Response(SellerReviewSerializer(sr).data, status=status.HTTP_200_OK)

    def delete(self, request, id):
        sr = SellerReview.objects.filter(id=id).first()
        if not sr:
            return Response({"error": "Seller rating not found."}, status=status.HTTP_404_NOT_FOUND)

        if sr.buyer_id != request.user.id and not _can_moderate_reviews(request.user):
            return Response({"error": "You are not authorized to delete this rating."}, status=status.HTTP_403_FORBIDDEN)

        sr.delete()
        return Response({"message": "Seller rating deleted successfully."}, status=status.HTTP_200_OK)


class SellerRatingReplyView(views.APIView):
    """
    POST /api/v1/marketplace/seller-ratings/<uuid:id>/reply/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        sr = SellerReview.objects.filter(id=id).first()
        if not sr:
            return Response({"error": "Seller review not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReviewSellerReplyPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated = ReviewWorkflowService.add_seller_reply(sr, request.user, serializer.validated_data['reply'])
            return Response(SellerReviewSerializer(updated).data, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            return Response({"error": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_403_FORBIDDEN)


class SellerRatingReportView(views.APIView):
    """
    POST /api/v1/marketplace/seller-ratings/<uuid:id>/report/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        sr = SellerReview.objects.filter(id=id).first()
        if not sr:
            return Response({"error": "Seller review not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReviewReportCreatePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            report = ReviewWorkflowService.report_review(
                user=request.user,
                review=sr,
                reason=serializer.validated_data['reason'],
                details=serializer.validated_data.get('details', ''),
            )
            return Response({
                "message": "Seller review reported successfully.",
                "report_id": str(report.id),
            }, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class AdminReviewListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/admin/reviews/
    Administrator / staff queue to inspect product reviews for moderation.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ProductReviewSerializer

    def get_queryset(self):
        if not _can_moderate_reviews(self.request.user):
            raise PermissionDenied("Administrative moderation privileges required.")

        qs = ProductReview.objects.select_related(
            'order', 'order_item', 'listing', 'buyer', 'seller', 'organisation'
        ).all().order_by('-created_at')

        st = self.request.query_params.get('status')
        if st and st != 'ALL':
            qs = qs.filter(status=st.strip().upper())

        search = self.request.query_params.get('search')
        if search:
            qs = qs.filter(
                models.Q(title__icontains=search)
                | models.Q(comment__icontains=search)
                | models.Q(listing__name__icontains=search)
                | models.Q(buyer__email__icontains=search)
                | models.Q(seller__email__icontains=search)
            )

        rating_param = self.request.query_params.get('rating')
        if rating_param:
            try:
                qs = qs.filter(rating=int(rating_param))
            except ValueError:
                pass

        return qs


class AdminReviewModerationView(views.APIView):
    """
    POST /api/v1/marketplace/admin/reviews/<uuid:id>/moderate/
    Moderates a review: APPROVE, FLAG, HIDE, or DELETE.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        if not _can_moderate_reviews(request.user):
            return Response({"error": "Staff or administrator role required for moderation."}, status=status.HTTP_403_FORBIDDEN)

        review = ProductReview.objects.filter(id=id).first()
        if not review:
            return Response({"error": "Review not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReviewModerationPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = ReviewWorkflowService.moderate_review(
                review=review,
                admin_user=request.user,
                action=data['action'],
                admin_notes=data.get('admin_notes', ''),
            )
            if updated is None:
                return Response({"message": "Review deleted successfully by administrator."}, status=status.HTTP_200_OK)
            return Response({
                "message": f"Review {updated.id} status updated to {updated.status}.",
                "review": ProductReviewSerializer(updated).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)


class AdminReviewReportListView(generics.ListAPIView):
    """
    GET /api/v1/marketplace/admin/review-reports/
    Administrator queue of community/seller review reports.
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = ReviewReportSerializer

    def get_queryset(self):
        if not _can_moderate_reviews(self.request.user):
            raise PermissionDenied("Administrative moderation privileges required.")

        qs = ReviewReport.objects.select_related(
            'product_review', 'seller_review', 'reporter', 'resolved_by'
        ).all().order_by('-created_at')

        st = self.request.query_params.get('status')
        if st and st != 'ALL':
            qs = qs.filter(status=st.strip().upper())

        return qs


class AdminReviewReportResolveView(views.APIView):
    """
    POST /api/v1/marketplace/admin/review-reports/<uuid:id>/resolve/
    Resolves a review report: DISMISS, HIDE_REVIEW, or DELETE_REVIEW.
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        if not _can_moderate_reviews(request.user):
            return Response({"error": "Staff or administrator role required to resolve reports."}, status=status.HTTP_403_FORBIDDEN)

        report = ReviewReport.objects.filter(id=id).first()
        if not report:
            return Response({"error": "Review report not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = ReviewReportResolvePayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            resolved = ReviewWorkflowService.resolve_report(
                report=report,
                admin_user=request.user,
                action=data['action'],
                admin_notes=data.get('admin_notes', ''),
            )
            return Response({
                "message": f"Report {resolved.id} resolved with action '{resolved.action_taken}'.",
                "report": ReviewReportSerializer(resolved).data,
            }, status=status.HTTP_200_OK)
        except DjangoValidationError as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            if "permission denied" in msg.lower():
                return Response({"detail": msg}, status=status.HTTP_403_FORBIDDEN)
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)

# =============================================================================
# 15. Vehicle Purchase Offers & Order Placement APIs
# =============================================================================

class BuyerVehicleOfferListCreateView(views.APIView):
    """
    Submits a new vehicle purchase offer, or lists offers submitted by the current buyer.
    POST /api/v1/marketplace/vehicles/<uuid:id>/offers/ (submit offer)
    GET /api/v1/marketplace/buyer/vehicle-offers/ (list buyer offers)
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id=None):
        if not id:
            return Response({"detail": "Vehicle listing ID is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            listing = VehicleListing.objects.select_related('seller', 'organisation').get(pk=id)
        except VehicleListing.DoesNotExist:
            return Response({"detail": "Vehicle listing not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = VehicleOfferSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            offer = submit_vehicle_offer(
                buyer=request.user,
                listing=listing,
                offered_price=data['offered_price'],
                handover_preference=data.get('handover_preference', VehicleHandoverTypeChoices.COLLECTION),
                notes=data.get('notes', ''),
            )
            return Response(VehiclePurchaseOfferSerializer(offer).data, status=status.HTTP_201_CREATED)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def get(self, request):
        offers = VehiclePurchaseOffer.objects.filter(
            buyer=request.user
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation'
        ).prefetch_related('proposals', 'actions').order_by('-created_at')

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            offers = offers.filter(status=status_param.upper())

        listing_id = request.query_params.get('listing_id')
        if listing_id:
            offers = offers.filter(listing_id=listing_id)

        return Response(VehiclePurchaseOfferSerializer(offers, many=True).data)


class BuyerVehicleOfferDetailView(views.APIView):
    """
    Retrieves full detail and negotiation history of an offer submitted by the current buyer.
    GET /api/v1/marketplace/buyer/vehicle-offers/<uuid:id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        offer = VehiclePurchaseOffer.objects.filter(
            id=id, buyer=request.user
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation'
        ).prefetch_related('proposals', 'actions').first()

        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)

        return Response(VehiclePurchaseOfferSerializer(offer).data)


class BuyerVehicleOfferAcceptView(views.APIView):
    """
    Buyer accepts a dealer's counteroffer, creating a dedicated VehicleOrder and reserving the vehicle.
    POST /api/v1/marketplace/buyer/vehicle-offers/<uuid:id>/accept/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        handover_address = request.data.get('handover_address', {})
        try:
            order = accept_vehicle_offer_and_reserve(
                actor=request.user,
                offer_id=id,
                handover_address=handover_address,
            )
            return Response(VehicleOrderSerializer(order).data, status=status.HTTP_201_CREATED)
        except VehicleAlreadyReservedError as e:
            return Response({"detail": str(e), "code": "VEHICLE_ALREADY_RESERVED"}, status=status.HTTP_409_CONFLICT)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class BuyerVehicleOfferRejectView(views.APIView):
    """
    Buyer rejects a dealer's counteroffer.
    POST /api/v1/marketplace/buyer/vehicle-offers/<uuid:id>/reject/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        offer = VehiclePurchaseOffer.objects.filter(id=id, buyer=request.user).first()
        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)
        reason = request.data.get('reason', '')
        try:
            rejected = reject_vehicle_offer(actor=request.user, offer=offer, reason=reason)
            return Response(VehiclePurchaseOfferSerializer(rejected).data)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class BuyerVehicleOfferCounterView(views.APIView):
    """
    Buyer counters a dealer's counteroffer.
    POST /api/v1/marketplace/buyer/vehicle-offers/<uuid:id>/counter/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        offer = VehiclePurchaseOffer.objects.filter(id=id, buyer=request.user).first()
        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)
        serializer = VehicleOfferCounterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            countered = counter_vehicle_offer(
                actor=request.user,
                offer=offer,
                counter_price=data['counter_price'],
                handover_preference=data.get('handover_preference'),
                notes=data.get('notes', ''),
            )
            return Response(VehiclePurchaseOfferSerializer(countered).data)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class BuyerVehicleOfferWithdrawView(views.APIView):
    """
    Buyer withdraws their pending purchase offer.
    POST /api/v1/marketplace/buyer/vehicle-offers/<uuid:id>/withdraw/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        offer = VehiclePurchaseOffer.objects.filter(id=id, buyer=request.user).first()
        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)
        reason = request.data.get('reason', '')
        try:
            withdrawn = withdraw_vehicle_offer(actor=request.user, offer=offer, reason=reason)
            return Response(VehiclePurchaseOfferSerializer(withdrawn).data)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class BuyerVehicleOrderListView(views.APIView):
    """
    Lists dedicated VehicleOrder records for the current buyer.
    GET /api/v1/marketplace/buyer/vehicle-orders/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        orders = VehicleOrder.objects.filter(
            buyer=request.user
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation', 'accepted_offer'
        ).order_by('-created_at')

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            orders = orders.filter(status=status_param.upper())

        return Response(VehicleOrderSerializer(orders, many=True).data)


class BuyerVehicleOrderDetailView(views.APIView):
    """
    Retrieves full details of a vehicle order for the buyer.
    GET /api/v1/marketplace/buyer/vehicle-orders/<uuid:id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        order = VehicleOrder.objects.filter(
            id=id, buyer=request.user
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation', 'accepted_offer'
        ).first()

        if not order:
            return Response({"detail": "Vehicle order not found."}, status=status.HTTP_404_NOT_FOUND)

        return Response(VehicleOrderSerializer(order).data)


# -----------------------------------------------------------------------------
# Dealer / Seller Vehicle Offer and Order APIs
# -----------------------------------------------------------------------------

def _get_seller_org_ids(user):
    return OrganisationMembership.objects.filter(
        user=user,
        is_active=True,
        role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
    ).values_list('organisation_id', flat=True)


class SellerVehicleOfferListView(views.APIView):
    """
    Lists incoming vehicle purchase offers for the seller's or dealership's listings.
    GET /api/v1/marketplace/seller/vehicle-offers/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        org_ids = _get_seller_org_ids(user)

        offers = VehiclePurchaseOffer.objects.filter(
            Q(seller=user) | Q(organisation_id__in=org_ids)
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation'
        ).prefetch_related('proposals', 'actions').distinct().order_by('-created_at')

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            offers = offers.filter(status=status_param.upper())

        listing_id = request.query_params.get('listing_id')
        if listing_id:
            offers = offers.filter(listing_id=listing_id)

        return Response(VehiclePurchaseOfferSerializer(offers, many=True).data)


class SellerVehicleOfferDetailView(views.APIView):
    """
    Retrieves detail of an incoming vehicle offer for the seller.
    GET /api/v1/marketplace/seller/vehicle-offers/<uuid:id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        user = request.user
        org_ids = _get_seller_org_ids(user)

        offer = VehiclePurchaseOffer.objects.filter(
            Q(id=id) & (Q(seller=user) | Q(organisation_id__in=org_ids))
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation'
        ).prefetch_related('proposals', 'actions').first()

        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)

        return Response(VehiclePurchaseOfferSerializer(offer).data)


class SellerVehicleOfferAcceptView(views.APIView):
    """
    Seller accepts a buyer's offer, reserving the vehicle and generating a VehicleOrder.
    POST /api/v1/marketplace/seller/vehicle-offers/<uuid:id>/accept/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        try:
            order = accept_vehicle_offer_and_reserve(actor=request.user, offer_id=id)
            return Response(VehicleOrderSerializer(order).data, status=status.HTTP_201_CREATED)
        except VehicleAlreadyReservedError as e:
            return Response({"detail": str(e), "code": "VEHICLE_ALREADY_RESERVED"}, status=status.HTTP_409_CONFLICT)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class SellerVehicleOfferRejectView(views.APIView):
    """
    Seller rejects a buyer's vehicle purchase offer.
    POST /api/v1/marketplace/seller/vehicle-offers/<uuid:id>/reject/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        user = request.user
        org_ids = _get_seller_org_ids(user)

        offer = VehiclePurchaseOffer.objects.filter(
            Q(id=id) & (Q(seller=user) | Q(organisation_id__in=org_ids))
        ).first()

        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)

        reason = request.data.get('reason', '')
        try:
            rejected = reject_vehicle_offer(actor=request.user, offer=offer, reason=reason)
            return Response(VehiclePurchaseOfferSerializer(rejected).data)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class SellerVehicleOfferCounterView(views.APIView):
    """
    Seller counters a buyer's offer with a new proposed price.
    POST /api/v1/marketplace/seller/vehicle-offers/<uuid:id>/counter/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        user = request.user
        org_ids = _get_seller_org_ids(user)

        offer = VehiclePurchaseOffer.objects.filter(
            Q(id=id) & (Q(seller=user) | Q(organisation_id__in=org_ids))
        ).first()

        if not offer:
            return Response({"detail": "Vehicle purchase offer not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = VehicleOfferCounterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            countered = counter_vehicle_offer(
                actor=request.user,
                offer=offer,
                counter_price=data['counter_price'],
                handover_preference=data.get('handover_preference'),
                notes=data.get('notes', ''),
            )
            return Response(VehiclePurchaseOfferSerializer(countered).data)
        except DjangoValidationError as e:
            return Response({"detail": e.message if hasattr(e, 'message') else str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except PermissionDenied as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)


class SellerVehicleOrderListView(views.APIView):
    """
    Lists dedicated VehicleOrder records for listings owned by the seller or dealership.
    GET /api/v1/marketplace/seller/vehicle-orders/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        org_ids = _get_seller_org_ids(user)

        orders = VehicleOrder.objects.filter(
            Q(seller=user) | Q(organisation_id__in=org_ids)
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation', 'accepted_offer'
        ).distinct().order_by('-created_at')

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            orders = orders.filter(status=status_param.upper())

        return Response(VehicleOrderSerializer(orders, many=True).data)


class SellerVehicleOrderDetailView(views.APIView):
    """
    Retrieves full details of a vehicle order for the seller.
    GET /api/v1/marketplace/seller/vehicle-orders/<uuid:id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        user = request.user
        org_ids = _get_seller_org_ids(user)

        order = VehicleOrder.objects.filter(
            Q(id=id) & (Q(seller=user) | Q(organisation_id__in=org_ids))
        ).select_related(
            'listing', 'listing__make', 'listing__model', 'buyer', 'seller', 'organisation', 'accepted_offer'
        ).first()

        if not order:
            return Response({"detail": "Vehicle order not found."}, status=status.HTTP_404_NOT_FOUND)

        return Response(VehicleOrderSerializer(order).data)
# =============================================================================
# 16. Vehicle Offline Payment Reporting & Dealer Verification APIs (Phase 2)
# =============================================================================

class BuyerVehicleOrderReportPaymentView(views.APIView):
    """
    Buyer reports offline direct payment transfer for their vehicle order.
    POST /api/v1/marketplace/buyer/vehicle-orders/<uuid:id>/report-payment/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        serializer = VehiclePaymentReportSubmitSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        data = serializer.validated_data
        try:
            report = report_vehicle_order_payment(
                actor=request.user,
                order_id=str(id),
                amount_paid=data['amount_paid'],
                currency=data['currency'],
                payment_reference=data['payment_reference'],
                paid_at=data['paid_at'],
                payment_notes=data.get('payment_notes', ''),
            )
            return Response(VehiclePaymentReportSerializer(report).data, status=status.HTTP_201_CREATED)
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class BuyerVehicleOrderPaymentReportsView(views.APIView):
    """
    Lists payment reports and verification audit events for a buyer's vehicle order.
    GET /api/v1/marketplace/buyer/vehicle-orders/<uuid:id>/payment-reports/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        order = VehicleOrder.objects.filter(id=id, buyer=request.user).first()
        if not order:
            return Response({"detail": "Vehicle order not found."}, status=status.HTTP_404_NOT_FOUND)

        reports = VehiclePaymentReport.objects.filter(order=order).select_related(
            'submitted_by', 'verified_by', 'order'
        ).prefetch_related('verification_events__actor').order_by('-created_at')

        return Response(VehiclePaymentReportSerializer(reports, many=True).data)


class SellerVehicleOrderPaymentReportsView(views.APIView):
    """
    Lists payment reports and verification audit events for a seller's vehicle order.
    GET /api/v1/marketplace/seller/vehicle-orders/<uuid:id>/payment-reports/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        org_ids = _get_seller_org_ids(request.user)
        order = VehicleOrder.objects.filter(
            Q(id=id) & (Q(seller=request.user) | Q(organisation_id__in=org_ids))
        ).first()
        if not order:
            return Response({"detail": "Vehicle order not found."}, status=status.HTTP_404_NOT_FOUND)

        reports = VehiclePaymentReport.objects.filter(order=order).select_related(
            'submitted_by', 'verified_by', 'order'
        ).prefetch_related('verification_events__actor').order_by('-created_at')

        return Response(VehiclePaymentReportSerializer(reports, many=True).data)


class SellerVehicleOrderConfirmPaymentView(views.APIView):
    """
    Dealer confirms offline payment has arrived in their bank account.
    POST /api/v1/marketplace/seller/vehicle-orders/<uuid:id>/confirm-payment/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        serializer = VehiclePaymentVerificationActionSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        notes = serializer.validated_data.get('notes', '')
        try:
            report = confirm_vehicle_order_payment(
                actor=request.user,
                order_id=str(id),
                notes=notes,
            )
            return Response(VehiclePaymentReportSerializer(report).data, status=status.HTTP_200_OK)
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class SellerVehicleOrderRejectPaymentView(views.APIView):
    """
    Dealer rejects payment report because offline funds were not received.
    POST /api/v1/marketplace/seller/vehicle-orders/<uuid:id>/reject-payment/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        serializer = VehiclePaymentVerificationActionSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        reason = serializer.validated_data.get('reason', '') or serializer.validated_data.get('notes', '')
        if not reason or len(reason.strip()) < 5:
            return Response(
                {"detail": "A clear explanation (minimum 5 characters) is required when rejecting a payment report."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            report = reject_vehicle_order_payment(
                actor=request.user,
                order_id=str(id),
                reason=reason.strip(),
            )
            return Response(VehiclePaymentReportSerializer(report).data, status=status.HTTP_200_OK)
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class SellerVehicleOrderFlagPaymentView(views.APIView):
    """
    Dealer flags a payment report with a discrepancy (e.g. transfer reference unclear).
    POST /api/v1/marketplace/seller/vehicle-orders/<uuid:id>/flag-payment/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        serializer = VehiclePaymentVerificationActionSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        reason = serializer.validated_data.get('reason', '') or serializer.validated_data.get('notes', '')
        if not reason or len(reason.strip()) < 5:
            return Response(
                {"detail": "A clear explanation (minimum 5 characters) is required when flagging a payment discrepancy."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            report = flag_vehicle_order_payment(
                actor=request.user,
                order_id=str(id),
                reason=reason.strip(),
            )
            return Response(VehiclePaymentReportSerializer(report).data, status=status.HTTP_200_OK)
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class VehicleOrderDocumentListView(views.APIView):
    """
    Lists compliance and transaction documents for a VehicleOrder,
    including the real-time document readiness summary.
    GET /api/v1/marketplace/vehicle-orders/<uuid:id>/documents/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        try:
            order = VehicleOrder.objects.select_related(
                'listing', 'buyer', 'seller', 'organisation'
            ).get(id=id)
        except VehicleOrder.DoesNotExist:
            return Response({"detail": "Vehicle order not found."}, status=status.HTTP_404_NOT_FOUND)

        if not can_user_access_order(request.user, order):
            return Response(
                {"detail": "You do not have permission to view documents for this vehicle order."},
                status=status.HTTP_403_FORBIDDEN,
            )

        include_all = request.query_params.get('include_all', 'false').lower() in ('true', '1', 'yes')
        doc_qs = order.documents.select_related('submitted_by', 'verified_by').prefetch_related('review_events__actor')
        if not include_all:
            doc_qs = doc_qs.filter(is_latest=True)

        documents = doc_qs.order_by('category', '-version_number')
        readiness = get_vehicle_order_document_readiness(order)

        return Response({
            "order_id": str(order.id),
            "order_number": order.order_number,
            "order_status": order.status,
            "readiness": readiness,
            "documents": VehiclePurchaseDocumentSerializer(documents, many=True).data,
        })


class VehicleOrderDocumentUploadView(views.APIView):
    """
    Uploads a vehicle transaction document (buyer or dealer compliance).
    Enforces content validation, file limits, and append-only versioning.
    POST /api/v1/marketplace/vehicle-orders/<uuid:id>/documents/upload/
    """
    permission_classes = [permissions.IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, id):
        serializer = VehiclePurchaseDocumentUploadSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        category = serializer.validated_data['category']
        file_obj = serializer.validated_data['file']
        document_expiry_date = serializer.validated_data.get('document_expiry_date')
        notes = serializer.validated_data.get('notes', '')

        try:
            doc = submit_vehicle_order_document(
                order_id=str(id),
                user=request.user,
                category=category,
                file_obj=file_obj,
                document_expiry_date=document_expiry_date,
                notes=notes,
            )
            return Response(
                VehiclePurchaseDocumentSerializer(doc).data,
                status=status.HTTP_201_CREATED,
            )
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class VehicleOrderDocumentVerifyView(views.APIView):
    """
    Verifies (approves or rejects) a pending vehicle purchase document.
    Enforces non-empty rejection reason and prevents self-verification.
    POST /api/v1/marketplace/vehicle-orders/<uuid:id>/documents/<uuid:doc_id>/verify/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id, doc_id):
        serializer = VehiclePurchaseDocumentVerificationSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        action = serializer.validated_data['action']
        rejection_reason = serializer.validated_data.get('rejection_reason', '')
        notes = serializer.validated_data.get('notes', '')

        try:
            doc = verify_vehicle_document(
                document_id=str(doc_id),
                reviewer=request.user,
                approved=(action == 'APPROVE'),
                rejection_reason=rejection_reason,
                notes=notes,
            )
            return Response(
                VehiclePurchaseDocumentSerializer(doc).data,
                status=status.HTTP_200_OK,
            )
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class VehicleOrderDocumentDownloadView(views.APIView):
    """
    Secure access-controlled streaming download for vehicle purchase documents.
    Prevents public unauthenticated access and streams private files safely.
    GET /api/v1/marketplace/vehicle-orders/<uuid:id>/documents/<uuid:doc_id>/download/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id, doc_id):
        try:
            doc, file_stream = get_document_for_download(str(doc_id), request.user)
            if str(doc.order_id) != str(id):
                return Response(
                    {"detail": "Document does not belong to the specified order."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            response = FileResponse(file_stream, content_type=doc.mime_type)
            safe_filename = doc.original_filename.replace('"', '')
            response['Content-Disposition'] = f'attachment; filename="{safe_filename}"'
            return response
        except (PermissionDenied, DjangoPermissionDenied) as e:
            return Response({"detail": str(e)}, status=status.HTTP_403_FORBIDDEN)
        except (DRFValidationError, DjangoValidationError) as e:
            msg = e.message if hasattr(e, 'message') else str(e)
            return Response({"detail": msg}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({"detail": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# =====================================================================
# Phase 7.1: Dealer Bulk Upload APIs
# =====================================================================

from django.http import HttpResponse
from apps.marketplace.models import (
    BulkUploadJob,
    BulkUploadRowError,
    BulkUploadImageError,
    BulkUploadTypeChoices,
    BulkUploadStatusChoices,
    BulkUploadDuplicatePolicy,
    BulkUploadImageStatusChoices,
)
from apps.marketplace.serializers import (
    BulkUploadJobSerializer,
    BulkUploadSubmitSerializer,
    BulkUploadRowErrorSerializer,
    BulkUploadImageErrorSerializer,
)
from apps.marketplace.tasks import (
    dispatch_bulk_upload_job,
    dispatch_bulk_upload_retry,
)
from apps.marketplace.bulk_upload_service import (
    generate_csv_template,
    generate_error_csv,
    generate_image_error_csv,
)


class BulkUploadPagination(PageNumberPagination):
    """Custom pagination for bulk upload job listing."""
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class BulkUploadRowErrorPagination(PageNumberPagination):
    """Custom pagination for bulk upload row errors."""
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200


class BulkUploadListCreateView(generics.ListCreateAPIView):
    """Seller and Dealership endpoint to list bulk upload jobs or submit a new CSV import job.

    GET /api/v1/marketplace/bulk-upload/
    POST /api/v1/marketplace/bulk-upload/
    """
    permission_classes = [IsSellerOrStaff]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    pagination_class = BulkUploadPagination

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return BulkUploadSubmitSerializer
        return BulkUploadJobSerializer

    def get_queryset(self):
        user = self.request.user
        queryset = BulkUploadJob.objects.select_related('seller', 'organisation')

        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        upload_type = self.request.query_params.get('upload_type')
        if upload_type:
            queryset = queryset.filter(upload_type=upload_type.upper())

        status_param = self.request.query_params.get('status')
        if status_param:
            queryset = queryset.filter(status=status_param.upper())

        return queryset.order_by('-created_at')

    def create(self, request, *args, **kwargs):
        user = request.user
        if not (user.has_role('SELLER') or user.has_role('WORKSHOP')):
            raise PermissionDenied("You must hold the SELLER or WORKSHOP operational role to submit bulk uploads.")

        serializer = BulkUploadSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        organisation = data.get('organisation')
        if not organisation:
            membership = user.organisation_memberships.filter(is_active=True).select_related('organisation').first()
            if membership:
                organisation = membership.organisation

        if organisation and not getattr(user, 'is_effective_admin', False):
            member_role = organisation.get_member_role(user)
            if member_role not in ('OWNER', 'ADMIN'):
                raise PermissionDenied("Only organisation OWNER or ADMIN may create bulk uploads for this organisation.")

        uploaded_file = data['file']
        image_archive = data.get('image_archive')
        upload_type = data['upload_type']
        duplicate_policy = data.get('duplicate_policy', BulkUploadDuplicatePolicy.SKIP.value)

        with transaction.atomic():
            job = BulkUploadJob.objects.create(
                seller=user,
                organisation=organisation,
                upload_type=upload_type,
                duplicate_policy=duplicate_policy,
                file=uploaded_file,
                filename=uploaded_file.name,
                file_size_bytes=uploaded_file.size,
                image_archive=image_archive,
                image_archive_size_bytes=image_archive.size if image_archive else 0,
                image_status=BulkUploadImageStatusChoices.PENDING if image_archive else BulkUploadImageStatusChoices.NONE,
                status=BulkUploadStatusChoices.PENDING,
            )

            submit_audit = record_audit_entry(
                event_type="bulk_upload.submitted",
                action="bulk_upload:submit",
                resource_type="BulkUploadJob",
                resource_id=str(job.id),
                actor_id=user.id,
                operating_org_id=organisation.id if organisation else None,
                metadata={
                    "upload_type": upload_type,
                    "filename": uploaded_file.name,
                    "file_size": uploaded_file.size,
                    "has_image_archive": bool(image_archive),
                    "image_archive_name": image_archive.name if image_archive else None,
                    "organisation_id": str(organisation.id) if organisation else None,
                    "duplicate_policy": duplicate_policy,
                },
            )
            try:
                from apps.notifications.services import create_notification

                create_notification(
                    recipient=user,
                    audit_entry=submit_audit,
                    title=f"Bulk Upload Submitted ({job.get_upload_type_display()})",
                    message=f"Bulk upload '{uploaded_file.name}' has been queued for processing.",
                    link=f"/platform?tab=seller_inventory&subtab=bulk_upload&job_id={job.id}",
                    resource_type="BulkUploadJob",
                    resource_id=str(job.id),
                    event_type="marketplace.bulk_upload.submitted",
                )
            except Exception as notify_exc:
                logger.warning("Could not dispatch bulk upload submit notification for job %s: %s", job.id, notify_exc)

        # Dispatch Celery task reliably on transaction commit
        dispatch_bulk_upload_job(job.id)

        output_serializer = BulkUploadJobSerializer(job)
        return Response(output_serializer.data, status=status.HTTP_201_CREATED)


class BulkUploadDetailView(generics.RetrieveAPIView):
    """Retrieve detailed status, counts, and progress for a bulk upload job.

    GET /api/v1/marketplace/bulk-upload/<id>/
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = BulkUploadJobSerializer
    lookup_field = 'id'

    def get_queryset(self):
        user = self.request.user
        queryset = BulkUploadJob.objects.select_related('seller', 'organisation')
        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            queryset = queryset.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()
        return queryset


class BulkUploadErrorListView(generics.ListAPIView):
    """Paginated list of row-level errors for a bulk upload job.

    GET /api/v1/marketplace/bulk-upload/<id>/errors/
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = BulkUploadRowErrorSerializer
    pagination_class = BulkUploadRowErrorPagination

    def get_queryset(self):
        job_id = self.kwargs.get('id')
        user = self.request.user

        job_qs = BulkUploadJob.objects.filter(id=job_id)
        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            job_qs = job_qs.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        job = job_qs.first()
        if not job:
            raise Http404("Bulk upload job not found.")

        queryset = BulkUploadRowError.objects.filter(job=job).order_by('row_number', 'id')

        is_resolved = self.request.query_params.get('is_resolved')
        if is_resolved is not None:
            val = is_resolved.strip().lower()
            if val in ('true', '1'):
                queryset = queryset.filter(is_resolved=True)
            elif val in ('false', '0'):
                queryset = queryset.filter(is_resolved=False)

        return queryset


class BulkUploadErrorExportView(views.APIView):
    """Download CSV file of all failed rows with error descriptions and formula sanitization.

    GET /api/v1/marketplace/bulk-upload/<id>/export-errors/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        user = request.user
        job_qs = BulkUploadJob.objects.filter(id=id)
        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            job_qs = job_qs.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        job = job_qs.first()
        if not job:
            raise Http404("Bulk upload job not found.")

        csv_content = generate_error_csv(job)
        response = HttpResponse(csv_content, content_type='text/csv; charset=utf-8')
        filename = f"bulk_upload_errors_{job.id}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class BulkUploadImageErrorPagination(PageNumberPagination):
    """Custom pagination for bulk upload image errors."""
    page_size = 50
    page_size_query_param = 'page_size'
    max_page_size = 200


class BulkUploadImageErrorListView(generics.ListAPIView):
    """Paginated list of image-specific errors for a bulk upload job.

    GET /api/v1/marketplace/bulk-upload/<id>/image-errors/
    """
    permission_classes = [permissions.IsAuthenticated]
    serializer_class = BulkUploadImageErrorSerializer
    pagination_class = BulkUploadImageErrorPagination

    def get_queryset(self):
        job_id = self.kwargs.get('id')
        user = self.request.user

        job_qs = BulkUploadJob.objects.filter(id=job_id)
        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            job_qs = job_qs.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        job = job_qs.first()
        if not job:
            raise Http404("Bulk upload job not found.")

        queryset = BulkUploadImageError.objects.filter(job=job).order_by('created_at', 'id')

        error_code = self.request.query_params.get('error_code')
        if error_code:
            queryset = queryset.filter(error_code__iexact=error_code.strip())

        return queryset


class BulkUploadImageErrorExportView(views.APIView):
    """Download CSV file of all image processing errors.

    GET /api/v1/marketplace/bulk-upload/<id>/export-image-errors/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        user = request.user
        job_qs = BulkUploadJob.objects.filter(id=id)
        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            job_qs = job_qs.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        job = job_qs.first()
        if not job:
            raise Http404("Bulk upload job not found.")

        csv_content = generate_image_error_csv(job)
        response = HttpResponse(csv_content, content_type='text/csv; charset=utf-8')
        filename = f"bulk_upload_image_errors_{job.id}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class BulkUploadRetryView(views.APIView):
    """Retries unresolved failed rows from a previous bulk upload job.

    POST /api/v1/marketplace/bulk-upload/<id>/retry/
    """
    permission_classes = [IsSellerOrStaff]

    def post(self, request, id):
        user = request.user
        job_qs = BulkUploadJob.objects.filter(id=id)
        can_oversight = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('listing.review')
        )
        if not can_oversight:
            job_qs = job_qs.filter(
                Q(seller=user) | Q(organisation__memberships__user=user, organisation__memberships__is_active=True)
            ).distinct()

        job = job_qs.first()
        if not job:
            raise Http404("Bulk upload job not found.")

        if job.organisation and not getattr(user, 'is_effective_admin', False):
            member_role = job.organisation.get_member_role(user)
            if member_role not in ('OWNER', 'ADMIN'):
                raise PermissionDenied("Only organisation OWNER or ADMIN may retry bulk upload jobs.")

        if job.status in (BulkUploadStatusChoices.PARSING, BulkUploadStatusChoices.PROCESSING):
            return Response(
                {"detail": f"Job is currently in progress ({job.status}) and cannot be retried."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        unresolved_count = job.row_errors.filter(is_resolved=False).count()
        if unresolved_count == 0:
            return Response(
                {"detail": "No unresolved errors found to retry for this job."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        dispatch_bulk_upload_retry(job.id)

        record_audit_entry(
            event_type="bulk_upload.retry_dispatched",
            action="bulk_upload:retry",
            resource_type="BulkUploadJob",
            resource_id=str(job.id),
            actor_id=user.id,
            operating_org_id=job.organisation_id if job.organisation else None,
            metadata={
                "unresolved_errors": unresolved_count,
            },
        )

        return Response(
            {
                "detail": f"Retry dispatched for {unresolved_count} unresolved row(s).",
                "job_id": str(job.id),
                "unresolved_errors": unresolved_count,
            },
            status=status.HTTP_200_OK,
        )


class BulkUploadTemplateDownloadView(views.APIView):
    """Download sample CSV template for vehicles or spare parts bulk import.

    GET /api/v1/marketplace/bulk-upload/templates/<upload_type>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, upload_type):
        ut = upload_type.strip().lower()
        if ut in ('vehicles', 'vehicle', 'v'):
            target_type = BulkUploadTypeChoices.VEHICLES
            filename = "vehicles_template.csv"
        elif ut in ('spare_parts', 'spare-parts', 'spareparts', 'parts', 'part', 'sp'):
            target_type = BulkUploadTypeChoices.SPARE_PARTS
            filename = "spare_parts_template.csv"
        else:
            return Response(
                {
                    "detail": f"Invalid upload type '{upload_type}'. Must be 'vehicles' or 'spare_parts'.",
                    "valid_types": ["vehicles", "spare_parts"],
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        country_code = None
        requested_country = request.query_params.get('country')
        requested_org_id = request.query_params.get('organisation_id')
        if requested_org_id:
            org_qs = Organisation.objects.filter(id=requested_org_id, is_active=True)
            if not _is_marketplace_effective_admin(request.user):
                org_qs = org_qs.filter(memberships__user=request.user, memberships__is_active=True)
            org_obj = org_qs.first()
            if org_obj:
                country_code = org_obj.country
        if not country_code and requested_country:
            country_code = requested_country
        if not country_code:
            membership = (
                OrganisationMembership.objects.filter(user=request.user, is_active=True)
                .select_related('organisation')
                .order_by('-created_at')
                .first()
            )
            if membership and membership.organisation:
                country_code = membership.organisation.country

        csv_content = generate_csv_template(target_type, country_code=country_code)
        response = HttpResponse(csv_content, content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


# ==============================================================================
# PHASE 7.2: SPONSORED LISTINGS & ADVERTISING VIEWS
# ==============================================================================

import datetime
from django.shortcuts import get_object_or_404
from rest_framework import exceptions

from apps.organisations.models import Organisation, OrganisationMembership
from apps.marketplace.models import (
    AdvertisingCampaign,
    SponsoredListing,
    CampaignPayment,
    CampaignImpression,
    CampaignClick,
    CampaignDailyMetric,
    CampaignStatusChoices,
    CampaignPaymentStatusChoices,
    CampaignTypeChoices,
    PaymentWebhookEvent,
)
from apps.marketplace.serializers import (
    AdvertisingCampaignSerializer,
    AdvertisingCampaignCreateSerializer,
    AdvertisingCampaignUpdateSerializer,
    CampaignPricingQuoteRequestSerializer,
    CampaignReviewSerializer,
    TrackImpressionSerializer,
    TrackClickSerializer,
    SponsoredListingSummarySerializer,
)
from apps.marketplace.advertising_service import AdvertisingCampaignService
from apps.marketplace.advertising_pricing import calculate_campaign_pricing
from apps.marketplace.payments.stripe_provider import StripePaymentProvider
from apps.marketplace.payments.razorpay_provider import RazorpayPaymentProvider


def _can_access_platform_campaigns(user, allow_reviewer: bool = False) -> bool:
    if _is_marketplace_effective_admin(user):
        return True
    if not (user and user.is_authenticated and getattr(user, 'is_platform_staff', False) and hasattr(user, 'has_permission')):
        return False
    if user.has_permission('advertising.manage'):
        return True
    return bool(allow_reviewer and user.has_permission('advertising.review'))


def _get_seller_campaign_or_403(user, campaign_id, allow_reviewer: bool = False):
    """Retrieves an AdvertisingCampaign ensuring the user is the owner, org admin, or authorized advertising staff."""
    campaign = get_object_or_404(AdvertisingCampaign, id=campaign_id)
    if _can_access_platform_campaigns(user, allow_reviewer=allow_reviewer):
        return campaign
    if campaign.seller_id == user.id:
        return campaign
    if campaign.organisation_id:
        is_member = OrganisationMembership.objects.filter(
            organisation_id=campaign.organisation_id,
            user=user,
            is_active=True,
        ).exists()
        if is_member:
            return campaign
    raise exceptions.PermissionDenied("You do not have permission to access this advertising campaign.")


class AdvertisingCampaignListCreateView(views.APIView):
    """
    List seller advertising campaigns or create a new campaign.
    GET /api/v1/marketplace/advertising/campaigns/
    POST /api/v1/marketplace/advertising/campaigns/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = AdvertisingCampaign.objects.select_related('seller', 'organisation', 'approved_by').prefetch_related('sponsored_listings', 'payments')

        # Authorized advertising staff/admin can inspect all
        if _can_access_platform_campaigns(user, allow_reviewer=True) and request.query_params.get('all') == 'true':
            pass
        else:
            # User's own campaigns OR campaigns for organizations they belong to
            user_org_ids = list(OrganisationMembership.objects.filter(
                user=user,
                is_active=True,
            ).values_list('organisation_id', flat=True))
            qs = qs.filter(
                models.Q(seller=user) | models.Q(organisation_id__in=user_org_ids)
            )

        # Filters
        status_param = request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param.strip().upper())

        campaign_type = request.query_params.get('campaign_type')
        if campaign_type:
            qs = qs.filter(campaign_type=campaign_type.strip().upper())

        org_id = request.query_params.get('organisation')
        if org_id:
            qs = qs.filter(organisation_id=org_id)

        campaigns = qs.order_by('-created_at')
        serializer = AdvertisingCampaignSerializer(campaigns, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = AdvertisingCampaignCreateSerializer(data=request.data, context={'request': request})
        serializer.is_valid(raise_exception=True)
        validated = serializer.validated_data

        try:
            campaign = AdvertisingCampaignService.create_campaign(
                seller=request.user,
                title=validated['title'],
                campaign_type=validated['campaign_type'],
                currency=validated['currency'],
                target_country=validated['target_country'],
                package_code=validated.get('package_code', 'CUSTOM'),
                duration_days=validated.get('duration_days'),
                start_date=validated.get('start_date'),
                organisation=validated.get('organisation'),
                description=validated.get('description', ''),
            )

            # Attach listings
            AdvertisingCampaignService.attach_listings(
                campaign=campaign,
                listing_ids=validated['listing_ids'],
                user=request.user,
            )

            # If submit_for_review flag is set in query or body
            submit_now = request.data.get('submit_for_review') is True or request.query_params.get('submit') == 'true'
            if submit_now:
                campaign = AdvertisingCampaignService.submit_campaign(campaign, request.user)

            return Response(
                AdvertisingCampaignSerializer(campaign).data,
                status=status.HTTP_201_CREATED,
            )
        except (ValidationError, exceptions.ValidationError) as e:
            detail = e.message_dict if hasattr(e, 'message_dict') else (e.messages if hasattr(e, 'messages') else str(e))
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


class AdvertisingCampaignDetailUpdateView(views.APIView):
    """
    Retrieve, update or delete a specific advertising campaign.
    GET /api/v1/marketplace/advertising/campaigns/<uuid:id>/
    PATCH /api/v1/marketplace/advertising/campaigns/<uuid:id>/
    DELETE /api/v1/marketplace/advertising/campaigns/<uuid:id>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id, allow_reviewer=True)
        return Response(AdvertisingCampaignSerializer(campaign).data, status=status.HTTP_200_OK)

    def patch(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        if campaign.status != CampaignStatusChoices.DRAFT:
            return Response(
                {"detail": f"Only campaigns in DRAFT status can be modified. Current status: '{campaign.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = AdvertisingCampaignUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        update_fields = []
        if 'title' in data:
            campaign.title = data['title']
            update_fields.append('title')
        if 'description' in data:
            campaign.description = data['description']
            update_fields.append('description')
        if 'start_date' in data:
            campaign.start_date = data['start_date']
            # Recompute end_date
            campaign.end_date = campaign.start_date + datetime.timedelta(days=campaign.duration_days)
            update_fields.extend(['start_date', 'end_date'])

        if 'package_code' in data or 'duration_days' in data:
            from platform_core.regional.specs import resolve_currency_to_default_country

            pkg_code = data.get('package_code', campaign.package_code)
            dur = data.get('duration_days', campaign.duration_days)
            resolved_country = (
                getattr(getattr(campaign, 'organisation', None), 'country', None)
                or resolve_currency_to_default_country(campaign.currency)
            )
            quote = calculate_campaign_pricing(
                currency=campaign.currency,
                package_code=pkg_code,
                custom_duration_days=dur if pkg_code == 'CUSTOM' else None,
                target_country=resolved_country,
            )
            campaign.package_code = pkg_code
            campaign.duration_days = quote['duration_days']
            campaign.total_budget_minor = quote['total_amount_minor']
            campaign.net_amount_minor = quote['net_amount_minor']
            campaign.tax_amount_minor = quote['tax_amount_minor']
            campaign.tax_rate_percent = quote['tax_rate_percent']
            campaign.daily_rate_minor = quote['daily_rate_minor']
            campaign.end_date = campaign.start_date + datetime.timedelta(days=campaign.duration_days)
            update_fields.extend([
                'package_code', 'duration_days', 'total_budget_minor', 'net_amount_minor',
                'tax_amount_minor', 'tax_rate_percent', 'daily_rate_minor', 'end_date'
            ])

        if update_fields:
            campaign.updated_at = timezone.now()
            update_fields.append('updated_at')
            campaign.save(update_fields=update_fields)

        if 'listing_ids' in data:
            AdvertisingCampaignService.attach_listings(
                campaign=campaign,
                listing_ids=data['listing_ids'],
                user=request.user,
            )

        return Response(AdvertisingCampaignSerializer(campaign).data, status=status.HTTP_200_OK)

    def delete(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        if campaign.status != CampaignStatusChoices.DRAFT:
            return Response(
                {"detail": f"Only campaigns in DRAFT status can be deleted. Current status: '{campaign.status}'."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        campaign.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class AdvertisingCampaignSubmitView(views.APIView):
    """
    Submits a DRAFT campaign for staff review.
    POST /api/v1/marketplace/advertising/campaigns/<uuid:id>/submit/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        try:
            campaign = AdvertisingCampaignService.submit_campaign(campaign, request.user)
            return Response(
                {
                    "detail": "Campaign submitted for review successfully.",
                    "campaign": AdvertisingCampaignSerializer(campaign).data,
                },
                status=status.HTTP_200_OK,
            )
        except (ValidationError, exceptions.ValidationError) as e:
            detail = e.message_dict if hasattr(e, 'message_dict') else (e.messages if hasattr(e, 'messages') else str(e))
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


class AdvertisingCampaignPaymentSessionView(views.APIView):
    """
    Retrieves, initiates, or confirms a payment session via Stripe or Razorpay
    for an APPROVED or PAYMENT_PENDING campaign.
    GET /api/v1/marketplace/advertising/campaigns/<uuid:id>/payment-session/
    POST /api/v1/marketplace/advertising/campaigns/<uuid:id>/payment-session/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        """
        Safely retrieves or resumes an active payment session for an APPROVED or PAYMENT_PENDING campaign.
        """
        campaign = _get_seller_campaign_or_403(request.user, id)
        if campaign.payment_status == CampaignPaymentStatusChoices.PAID:
            return Response(
                {
                    "detail": "Campaign has already been paid for.",
                    "status": campaign.status,
                    "payment_status": campaign.payment_status,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        if campaign.status not in (CampaignStatusChoices.APPROVED, CampaignStatusChoices.PAYMENT_PENDING):
            return Response(
                {
                    "detail": f"Campaign does not require payment (status: '{campaign.status}').",
                    "status": campaign.status,
                    "payment_status": campaign.payment_status,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return_url = request.query_params.get('return_url')
        cancel_url = request.query_params.get('cancel_url')

        try:
            session_result = AdvertisingCampaignService.create_payment_session(
                campaign=campaign,
                return_url=return_url,
                cancel_url=cancel_url,
            )
            return Response(session_result, status=status.HTTP_200_OK)
        except (ValidationError, exceptions.ValidationError, ValueError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    def post(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        action = request.data.get('action')

        if action == 'confirm':
            # Authoritative client confirmation verification
            if campaign.payment_status == CampaignPaymentStatusChoices.PAID:
                return Response(
                    {
                        "detail": "Campaign has already been paid for.",
                        "campaign": AdvertisingCampaignSerializer(campaign).data,
                    },
                    status=status.HTTP_200_OK,
                )

            from apps.marketplace.advertising_service import AdvertisingOrderAdapter
            from apps.marketplace.advertising_pricing import (
                get_advertising_country_readiness,
                is_live_advertising_charge_authorized,
            )
            from apps.marketplace.payments.service import PaymentService
            from platform_core.regional.money import is_valid_iso_currency_code
            from platform_core.regional.specs import is_country_gate_enabled, resolve_currency_to_default_country

            order_adapter = AdvertisingOrderAdapter(campaign)
            curr_clean = (campaign.currency or '').strip().upper()
            if not is_valid_iso_currency_code(curr_clean):
                return Response({"detail": f"Unsupported currency: '{campaign.currency}'"}, status=status.HTTP_400_BAD_REQUEST)
            org_country = (
                getattr(getattr(campaign, 'organisation', None), 'country', None)
                or resolve_currency_to_default_country(curr_clean)
            )
            if not org_country:
                return Response({"detail": "Authoritative market country could not be determined for this campaign."}, status=status.HTTP_400_BAD_REQUEST)

            gate_ok, gate_reason = is_country_gate_enabled(
                org_country,
                vertical='ADVERTISING',
                capability='BINDING_QUOTE',
                currency=curr_clean,
            )
            if not gate_ok:
                return Response({"detail": gate_reason or f"Advertising payments are not enabled in '{org_country}'."}, status=status.HTTP_400_BAD_REQUEST)

            adv_readiness = get_advertising_country_readiness(org_country)
            if not adv_readiness.get('advertising_ready'):
                reasons = adv_readiness.get('blocking_reasons') or [f"Advertising is blocked in '{org_country}'."]
                return Response({"detail": reasons[0]}, status=status.HTTP_400_BAD_REQUEST)

            provider = PaymentService.get_provider_for_currency_and_country(curr_clean, org_country)
            if not provider.supports_currency(curr_clean):
                return Response({"detail": f"Unsupported currency: '{campaign.currency}'"}, status=status.HTTP_400_BAD_REQUEST)
            eligibility_err = PaymentService.check_country_payment_eligibility(org_country, curr_clean, provider)
            if eligibility_err:
                return Response({"detail": eligibility_err[1]}, status=status.HTTP_400_BAD_REQUEST)

            is_live = not getattr(provider, 'test_mode', True)
            if is_live and not is_live_advertising_charge_authorized():
                return Response(
                    {"detail": "Live commercial advertising payments are disabled pending formal tax and compliance signoff."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            payload = request.data.get('payload') or request.data
            is_valid, ref_or_err, extra = provider.verify_payment(order_adapter, payload)
            if not is_valid:
                return Response({"detail": ref_or_err or "Payment verification failed."}, status=status.HTTP_400_BAD_REQUEST)

            payment = AdvertisingCampaignService.record_successful_payment(
                campaign_id=campaign.id,
                provider=provider.provider_name,
                gateway_reference=extra.get('session_id') or extra.get('razorpay_order_id') or extra.get('order_id') or ref_or_err,
                gateway_payment_id=ref_or_err,
                amount_minor=campaign.total_budget_minor,
                currency=campaign.currency,
                raw_response=extra,
                is_live=is_live,
            )
            campaign.refresh_from_db()
            return Response(
                {
                    "detail": "Payment confirmed successfully.",
                    "payment_id": str(payment.id),
                    "campaign": AdvertisingCampaignSerializer(campaign).data,
                },
                status=status.HTTP_200_OK,
            )

        return_url = request.data.get('return_url')
        cancel_url = request.data.get('cancel_url')

        try:
            session_result = AdvertisingCampaignService.create_payment_session(
                campaign=campaign,
                return_url=return_url,
                cancel_url=cancel_url,
            )
            return Response(session_result, status=status.HTTP_200_OK)
        except (ValidationError, exceptions.ValidationError, ValueError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdvertisingCampaignPauseView(views.APIView):
    """
    Seller pauses an ACTIVE campaign.
    POST /api/v1/marketplace/advertising/campaigns/<uuid:id>/pause/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        try:
            campaign = AdvertisingCampaignService.pause_campaign(campaign, request.user)
            return Response(AdvertisingCampaignSerializer(campaign).data, status=status.HTTP_200_OK)
        except (ValidationError, exceptions.ValidationError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdvertisingCampaignResumeView(views.APIView):
    """
    Seller resumes a PAUSED campaign.
    POST /api/v1/marketplace/advertising/campaigns/<uuid:id>/resume/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        try:
            campaign = AdvertisingCampaignService.resume_campaign(campaign, request.user)
            return Response(AdvertisingCampaignSerializer(campaign).data, status=status.HTTP_200_OK)
        except (ValidationError, exceptions.ValidationError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdvertisingCampaignCancelView(views.APIView):
    """
    Seller cancels a campaign and triggers a whole-day pro-rata refund.
    POST /api/v1/marketplace/advertising/campaigns/<uuid:id>/cancel/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id)
        reason = request.data.get('reason', 'Cancelled by seller')
        try:
            campaign, refund_minor = AdvertisingCampaignService.cancel_campaign(
                campaign=campaign,
                actor=request.user,
                reason=reason,
            )
            return Response(
                {
                    "detail": "Campaign cancelled successfully.",
                    "refund_amount_minor": refund_minor,
                    "campaign": AdvertisingCampaignSerializer(campaign).data,
                },
                status=status.HTTP_200_OK,
            )
        except (ValidationError, exceptions.ValidationError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdvertisingCampaignAnalyticsView(views.APIView):
    """
    Performance analytics for an advertising campaign.
    GET /api/v1/marketplace/advertising/campaigns/<uuid:id>/analytics/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, id):
        campaign = _get_seller_campaign_or_403(request.user, id, allow_reviewer=True)

        daily_metrics = CampaignDailyMetric.objects.filter(campaign=campaign).order_by('date')
        daily_data = []
        for dm in daily_metrics:
            impr = getattr(dm, 'impressions', 0) or 0
            clk = getattr(dm, 'clicks', 0) or 0
            spnd = getattr(dm, 'spend_minor', 0) or 0
            ctr = round((clk / impr) * 100.0, 2) if impr > 0 else 0.0
            daily_data.append({
                "date": str(dm.date),
                "impressions": impr,
                "clicks": clk,
                "ctr_pct": ctr,
                "spend_minor": spnd,
            })

        listings_metrics = []
        for sl in campaign.sponsored_listings.all():
            title = ""
            if sl.target_type == CampaignTypeChoices.VEHICLES and sl.vehicle_listing:
                title = getattr(sl.vehicle_listing, 'title', '') or ''
            elif sl.target_type == CampaignTypeChoices.SPARE_PARTS and sl.part_listing:
                title = getattr(sl.part_listing, 'title', None) or getattr(sl.part_listing, 'name', '') or ''

            impr = getattr(sl, 'impressions_count', None)
            if impr is None and hasattr(sl, 'impressions'):
                impr = sl.impressions.count()
            impr = impr or 0

            clk = getattr(sl, 'clicks_count', None)
            if clk is None and hasattr(sl, 'clicks'):
                clk = sl.clicks.count()
            clk = clk or 0

            ctr = round((clk / impr) * 100.0, 2) if impr > 0 else 0.0

            listings_metrics.append({
                "sponsored_listing_id": str(sl.id),
                "listing_id": str(sl.vehicle_listing_id or sl.part_listing_id),
                "target_type": sl.target_type,
                "title": title,
                "impressions": impr,
                "clicks": clk,
                "ctr_pct": ctr,
                "is_active": sl.is_active,
            })

        total_impressions = getattr(campaign, 'impressions_count', None)
        if total_impressions is None and hasattr(campaign, 'impressions'):
            total_impressions = campaign.impressions.count()
        total_impressions = total_impressions or 0

        total_clicks = getattr(campaign, 'clicks_count', None)
        if total_clicks is None and hasattr(campaign, 'clicks'):
            total_clicks = campaign.clicks.count()
        total_clicks = total_clicks or 0

        campaign_ctr = round((total_clicks / total_impressions) * 100.0, 2) if total_impressions > 0 else 0.0

        return Response(
            {
                "campaign_id": str(campaign.id),
                "title": campaign.title,
                "status": campaign.status,
                "currency": campaign.currency,
                "total_budget_minor": campaign.total_budget_minor or 0,
                "spent_amount_minor": campaign.spent_amount_minor or 0,
                "total_impressions": total_impressions,
                "total_clicks": total_clicks,
                "click_through_rate_pct": campaign_ctr,
                "daily_metrics": daily_data,
                "listings_metrics": listings_metrics,
            },
            status=status.HTTP_200_OK,
        )


class CampaignPricingQuoteView(views.APIView):
    """
    Calculates dynamic advertising campaign pricing quote with tax breakdown.
    POST /api/v1/marketplace/advertising/pricing-quote/
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = CampaignPricingQuoteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            quote = calculate_campaign_pricing(
                currency=data['currency'],
                package_code=data.get('package_code', 'CUSTOM'),
                custom_duration_days=data.get('duration_days'),
                target_country=data.get('target_country'),
            )
            return Response(quote, status=status.HTTP_200_OK)
        except (ValueError, ValidationError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class SponsoredFeedView(views.APIView):
    """
    Public API returning eligible sponsored listings to display at the top of marketplace results.
    GET /api/v1/marketplace/advertising/sponsored-feed/
    Query params: type (VEHICLES | SPARE_PARTS), country (GB | IN, optional for authenticated users), limit (default 2)
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request):
        campaign_type = request.query_params.get('type', 'VEHICLES').strip().upper()
        raw_country = request.query_params.get('country')
        presentment_country = _resolve_presentment_country_param(request)
        try:
            country = AdvertisingCampaignService.resolve_sponsored_feed_country(
                user=getattr(request, 'user', None),
                explicit_country=raw_country,
            )
        except ValidationError as exc:
            err_msg = exc.message_dict.get('country', str(exc)) if hasattr(exc, 'message_dict') else str(exc)
            if isinstance(err_msg, list):
                err_msg = err_msg[0]
            return Response(
                {"error": err_msg, "code": "UNSUPPORTED_COUNTRY"},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            limit = min(10, max(1, int(request.query_params.get('limit', 2))))
        except ValueError:
            limit = 2

        if not country:
            return Response([], status=status.HTTP_200_OK)

        sponsored_listings = AdvertisingCampaignService.get_sponsored_feed(
            campaign_type=campaign_type,
            target_country=country,
            limit=limit,
        )

        results = []
        for sl in sponsored_listings:
            item_data = {
                "sponsored_listing_id": str(sl.id),
                "campaign_id": str(sl.campaign_id),
                "target_type": sl.target_type,
                "is_sponsored": True,
                "badge_label": "Sponsored",
            }

            if sl.target_type == CampaignTypeChoices.VEHICLES and sl.vehicle_listing:
                veh_ctx = {'presentment_country': presentment_country} if presentment_country else {}
                item_data["listing"] = VehicleListingPublicSerializer(sl.vehicle_listing, context=veh_ctx).data
            elif sl.target_type == CampaignTypeChoices.SPARE_PARTS and sl.part_listing:
                part_ctx = {'presentment_country': presentment_country} if presentment_country else {}
                item_data["listing"] = SparePartListingPublicSerializer(sl.part_listing, context=part_ctx).data
            else:
                continue

            results.append(item_data)

        return Response(results, status=status.HTTP_200_OK)


class TrackImpressionView(views.APIView):
    """
    Public tracking endpoint for sponsored listing impression with session de-duplication.
    POST /api/v1/marketplace/advertising/track-impression/
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = TrackImpressionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ip_addr = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', '')).split(',')[0].strip()
        user_agent = data.get('user_agent') or request.META.get('HTTP_USER_AGENT', '')

        try:
            impression, created = AdvertisingCampaignService.record_impression(
                sponsored_listing_id=data['sponsored_listing_id'],
                session_id=data['session_id'],
                ip_address=ip_addr,
                referrer=data.get('referrer', ''),
                user_agent=user_agent,
            )
            return Response({"recorded": True, "duplicate": not created}, status=status.HTTP_200_OK)
        except ValidationError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class TrackClickView(views.APIView):
    """
    Public tracking endpoint for sponsored listing click with session de-duplication.
    POST /api/v1/marketplace/advertising/track-click/
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = TrackClickSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        ip_addr = request.META.get('HTTP_X_FORWARDED_FOR', request.META.get('REMOTE_ADDR', '')).split(',')[0].strip()

        try:
            click, created = AdvertisingCampaignService.record_click(
                sponsored_listing_id=data['sponsored_listing_id'],
                session_id=data['session_id'],
                ip_address=ip_addr,
                destination_url=data.get('destination_url', ''),
            )
            return Response({"recorded": True, "duplicate": not created}, status=status.HTTP_200_OK)
        except ValidationError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdminAdvertisingCampaignListView(views.APIView):
    """
    Admin endpoint to view and filter all advertising campaigns across the platform.
    GET /api/v1/marketplace/advertising/admin/campaigns/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('advertising.review', 'advertising.manage')]

    def get(self, request):
        qs = AdvertisingCampaign.objects.select_related('seller', 'organisation', 'approved_by').prefetch_related('sponsored_listings', 'payments')

        status_param = request.query_params.get('status')
        if status_param:
            qs = qs.filter(status=status_param.strip().upper())

        campaign_type = request.query_params.get('campaign_type')
        if campaign_type:
            qs = qs.filter(campaign_type=campaign_type.strip().upper())

        country = request.query_params.get('country')
        if country:
            qs = qs.filter(target_country=country.strip().upper())

        search = request.query_params.get('search')
        if search:
            qs = qs.filter(
                models.Q(title__icontains=search)
                | models.Q(seller__email__icontains=search)
                | models.Q(organisation__name__icontains=search)
            )

        campaigns = qs.order_by('-created_at')
        return Response(AdvertisingCampaignSerializer(campaigns, many=True).data, status=status.HTTP_200_OK)


class AdminAdvertisingCampaignDetailView(views.APIView):
    """
    Admin endpoint to inspect a specific advertising campaign in full detail.
    GET /api/v1/marketplace/advertising/admin/campaigns/<uuid:id>/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('advertising.review', 'advertising.manage')]

    def get(self, request, id):
        campaign = get_object_or_404(
            AdvertisingCampaign.objects.select_related('seller', 'organisation', 'approved_by').prefetch_related('sponsored_listings', 'payments'),
            id=id,
        )
        return Response(AdvertisingCampaignSerializer(campaign).data, status=status.HTTP_200_OK)


class AdminAdvertisingCampaignReviewView(views.APIView):
    """
    Admin endpoint to approve or reject an advertising campaign.
    POST /api/v1/marketplace/advertising/admin/campaigns/<uuid:id>/review/
    """
    permission_classes = [IsPlatformStaff, HasPermission('advertising.review')]

    def post(self, request, id):
        campaign = get_object_or_404(AdvertisingCampaign, id=id)
        serializer = CampaignReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            if data['action'] == 'APPROVE':
                campaign = AdvertisingCampaignService.approve_campaign(
                    campaign=campaign,
                    staff_user=request.user,
                    approval_notes=data.get('notes', ''),
                )
                msg = "Campaign approved successfully."
            else:
                campaign = AdvertisingCampaignService.reject_campaign(
                    campaign=campaign,
                    staff_user=request.user,
                    rejection_reason=data['rejection_reason'],
                )
                msg = "Campaign rejected."

            return Response(
                {
                    "detail": msg,
                    "campaign": AdvertisingCampaignSerializer(campaign).data,
                },
                status=status.HTTP_200_OK,
            )
        except (ValidationError, exceptions.ValidationError) as e:
            detail = e.message_dict if hasattr(e, 'message_dict') else (e.messages if hasattr(e, 'messages') else str(e))
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


class AdminAdvertisingCampaignPauseView(views.APIView):
    """
    Admin force-pauses an active advertising campaign for policy or compliance reasons.
    POST /api/v1/marketplace/advertising/admin/campaigns/<uuid:id>/pause/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('advertising.review', 'advertising.manage')]

    def post(self, request, id):
        campaign = get_object_or_404(AdvertisingCampaign, id=id)
        try:
            campaign = AdvertisingCampaignService.pause_campaign(campaign, request.user)
            return Response(AdvertisingCampaignSerializer(campaign).data, status=status.HTTP_200_OK)
        except (ValidationError, exceptions.ValidationError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdminAdvertisingCampaignTerminateView(views.APIView):
    """
    Admin force-terminates an advertising campaign and triggers appropriate refund.
    POST /api/v1/marketplace/advertising/admin/campaigns/<uuid:id>/terminate/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('advertising.review', 'advertising.manage')]

    def post(self, request, id):
        campaign = get_object_or_404(AdvertisingCampaign, id=id)
        reason = request.data.get('reason', 'Administrative termination')
        try:
            campaign, refund_minor = AdvertisingCampaignService.cancel_campaign(
                campaign=campaign,
                actor=request.user,
                reason=reason,
            )
            return Response(
                {
                    "detail": "Campaign terminated by platform administration.",
                    "refund_amount_minor": refund_minor,
                    "campaign": AdvertisingCampaignSerializer(campaign).data,
                },
                status=status.HTTP_200_OK,
            )
        except (ValidationError, exceptions.ValidationError) as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)


class AdminAdvertisingOverviewView(views.APIView):
    """
    Admin dashboard metrics for sponsored listings and advertising revenue.
    GET /api/v1/marketplace/advertising/admin/overview/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('advertising.review', 'advertising.manage')]

    def get(self, request):
        total_campaigns = AdvertisingCampaign.objects.count()
        active_campaigns = AdvertisingCampaign.objects.filter(status=CampaignStatusChoices.ACTIVE).count()
        pending_approval = AdvertisingCampaign.objects.filter(status=CampaignStatusChoices.PENDING_APPROVAL).count()
        scheduled_campaigns = AdvertisingCampaign.objects.filter(status=CampaignStatusChoices.SCHEDULED).count()

        paid_campaigns = AdvertisingCampaign.objects.filter(
            payment_status=CampaignPaymentStatusChoices.PAID,
        )
        total_revenue_minor = paid_campaigns.aggregate(total=models.Sum('total_budget_minor'))['total'] or 0
        revenue_by_currency_rows = (
            paid_campaigns.values('currency')
            .annotate(total_minor=models.Sum('total_budget_minor'))
            .order_by('currency')
        )
        revenue_by_currency = {
            str(row['currency']).upper(): int(row['total_minor'] or 0)
            for row in revenue_by_currency_rows
            if row.get('currency')
        }

        total_impressions = AdvertisingCampaign.objects.aggregate(total=models.Sum('impressions_count'))['total'] or 0
        total_clicks = AdvertisingCampaign.objects.aggregate(total=models.Sum('clicks_count'))['total'] or 0

        overall_ctr = round((total_clicks / total_impressions) * 100, 2) if total_impressions > 0 else 0.0

        return Response(
            {
                "total_campaigns": total_campaigns,
                "active_campaigns": active_campaigns,
                "pending_approval": pending_approval,
                "scheduled_campaigns": scheduled_campaigns,
                "total_revenue_minor": total_revenue_minor,
                "revenue_by_currency": revenue_by_currency,
                "total_impressions": total_impressions,
                "total_clicks": total_clicks,
                "overall_ctr_percent": overall_ctr,
            },
            status=status.HTTP_200_OK,
        )


class AdvertisingPaymentWebhookView(views.APIView):
    """
    Authoritative webhook endpoint for Stripe / Razorpay advertising campaign payments.
    POST /api/v1/marketplace/advertising/webhook/<provider>/
    """
    permission_classes = [permissions.AllowAny]

    def post(self, request, provider):
        provider_name = provider.strip().upper()
        headers = {}
        for key, value in request.META.items():
            if key.startswith('HTTP_'):
                headers[key[5:].replace('_', '-').lower()] = value
            elif key in ('CONTENT_TYPE', 'CONTENT_LENGTH'):
                headers[key.replace('_', '-').lower()] = value

        if provider_name == 'STRIPE':
            gateway_provider = StripePaymentProvider()
        elif provider_name == 'RAZORPAY':
            gateway_provider = RazorpayPaymentProvider()
        else:
            return Response({"error": f"Unsupported provider '{provider}'"}, status=status.HTTP_400_BAD_REQUEST)

        is_valid, event_id, event_type, payload = gateway_provider.verify_webhook(request.body, headers)
        if not is_valid:
            return Response(payload, status=status.HTTP_400_BAD_REQUEST)

        # Check live advertising mode
        from apps.marketplace.advertising_pricing import is_live_advertising_charge_authorized
        is_live = False
        if provider_name == 'STRIPE':
            is_live = (
                payload.get('livemode') is True
                or payload.get('data', {}).get('object', {}).get('livemode') is True
                or not getattr(gateway_provider, 'test_mode', True)
            )
        elif provider_name == 'RAZORPAY':
            is_live = not getattr(gateway_provider, 'test_mode', True)

        # Webhook idempotency
        existing_event = PaymentWebhookEvent.objects.filter(provider=provider_name, event_id=event_id).first()
        if existing_event and existing_event.processed:
            return Response(
                {"status": "already_processed", "event_id": event_id},
                status=status.HTTP_200_OK,
            )

        # Extract campaign reference and details
        campaign_id = None
        gateway_payment_id = ""
        gateway_order_id = ""
        amount_minor = 0
        currency = ""

        if provider_name == 'STRIPE':
            data_obj = payload.get('data', {}).get('object', {})
            metadata = data_obj.get('metadata', {}) or {}
            raw_campaign_ref = (
                metadata.get('campaign_id')
                or metadata.get('order_id')
                or data_obj.get('client_reference_id')
            )
            campaign_id = None
            if raw_campaign_ref:
                try:
                    campaign_id = str(uuid.UUID(str(raw_campaign_ref)))
                except (ValueError, TypeError):
                    matched_campaign = AdvertisingCampaign.objects.filter(
                        payment_reference=str(raw_campaign_ref)
                    ).first()
                    if matched_campaign:
                        campaign_id = str(matched_campaign.id)
            obj_id = str(data_obj.get('id', '') or '')
            if obj_id.startswith('cs_'):
                gateway_order_id = obj_id
            gateway_payment_id = data_obj.get('payment_intent') or obj_id
            raw_amt = data_obj.get('amount_total') if data_obj.get('amount_total') is not None else data_obj.get('amount', 0)
            amount_minor = int(raw_amt or 0)
            currency = str(data_obj.get('currency') or '').strip().upper()

            if event_type == 'charge.refunded':
                campaign = AdvertisingCampaign.objects.filter(id=campaign_id).first() if campaign_id else None
                payment = None
                if not campaign and gateway_payment_id:
                    payment = CampaignPayment.objects.filter(
                        models.Q(gateway_payment_id=gateway_payment_id) | models.Q(gateway_reference=gateway_payment_id)
                    ).first()
                    if payment:
                        campaign = payment.campaign

                if not campaign and not payment:
                    PaymentWebhookEvent.objects.update_or_create(
                        provider=provider_name,
                        event_id=event_id,
                        defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                    )
                    logger.warning("Unmatched Stripe charge.refunded event %s recorded for reconciliation.", event_id)
                    return Response({"status": "unmatched_recorded", "event_id": event_id}, status=status.HTTP_200_OK)

                refunds_list = data_obj.get('refunds', {}).get('data', [])
                cumulative_refunded = int(data_obj.get('amount_refunded', 0))

                if refunds_list:
                    for rfnd_item in refunds_list:
                        rfnd_id = rfnd_item.get('id', '')
                        rfnd_amt = int(rfnd_item.get('amount', 0))
                        rfnd_meta = rfnd_item.get('metadata', {}) or {}
                        op_hint = rfnd_meta.get('operation_id')
                        AdvertisingCampaignService.reconcile_refund_from_webhook(
                            campaign=campaign,
                            payment=payment,
                            gateway_refund_id=rfnd_id,
                            refund_amount_minor=rfnd_amt,
                            raw_payload=rfnd_item,
                            operation_id_hint=op_hint,
                            event_id=event_id,
                        )
                else:
                    AdvertisingCampaignService.reconcile_refund_from_webhook(
                        campaign=campaign,
                        payment=payment,
                        gateway_refund_id="",
                        refund_amount_minor=0,
                        cumulative_amount_refunded_minor=cumulative_refunded,
                        raw_payload=payload,
                        event_id=event_id,
                    )

                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response(
                    {"status": "refund_reconciled", "campaign_id": str(campaign.id) if campaign else None},
                    status=status.HTTP_200_OK,
                )

            # Dispute or failure / expiration / processing events
            if event_type in (
                'charge.dispute.created',
                'payment_intent.payment_failed',
                'charge.failed',
                'checkout.session.async_payment_failed',
                'checkout.session.expired',
                'payment_intent.processing',
            ):
                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response({"status": "event_recorded", "event_type": event_type}, status=status.HTTP_200_OK)

            # Only process successful charges
            if event_type not in (
                'payment_intent.succeeded',
                'charge.succeeded',
                'checkout.session.completed',
                'checkout.session.async_payment_succeeded',
            ):
                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response({"status": "ignored", "event_type": event_type}, status=status.HTTP_200_OK)

            if event_type in ('checkout.session.completed', 'checkout.session.async_payment_succeeded') and str(data_obj.get('payment_status') or '').strip().lower() != 'paid':
                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response(
                    {
                        "status": "ignored",
                        "event_type": event_type,
                        "reason": "checkout_session_not_paid",
                    },
                    status=status.HTTP_200_OK,
                )

        elif provider_name == 'RAZORPAY':
            if event_type in ('refund.processed', 'payment.refunded'):
                entity = payload.get('payload', {}).get('refund', {}).get('entity', {}) or payload.get('payload', {}).get('payment', {}).get('entity', {})
                notes = entity.get('notes', {}) or {}
                campaign_id = notes.get('campaign_id')
                gateway_refund_id = entity.get('id', '')
                gateway_payment_id = entity.get('payment_id', '')
                amount_refunded = int(entity.get('amount', 0))
                op_hint = notes.get('operation_id')

                campaign = AdvertisingCampaign.objects.filter(id=campaign_id).first() if campaign_id else None
                payment = None
                if not campaign and gateway_payment_id:
                    payment = CampaignPayment.objects.filter(
                        models.Q(gateway_payment_id=gateway_payment_id) | models.Q(gateway_reference=gateway_payment_id)
                    ).first()
                    if payment:
                        campaign = payment.campaign

                if not campaign and not payment:
                    PaymentWebhookEvent.objects.update_or_create(
                        provider=provider_name,
                        event_id=event_id,
                        defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                    )
                    logger.warning("Unmatched Razorpay refund event %s recorded for reconciliation.", event_id)
                    return Response({"status": "unmatched_recorded", "event_id": event_id}, status=status.HTTP_200_OK)

                AdvertisingCampaignService.reconcile_refund_from_webhook(
                    campaign=campaign,
                    payment=payment,
                    gateway_refund_id=gateway_refund_id,
                    refund_amount_minor=amount_refunded,
                    raw_payload=payload,
                    operation_id_hint=op_hint,
                    event_id=event_id,
                )

                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response(
                    {"status": "refund_reconciled", "campaign_id": str(campaign.id) if campaign else None},
                    status=status.HTTP_200_OK,
                )

            # Failure / dispute events
            if event_type in ('payment.failed', 'refund.failed'):
                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response({"status": "event_recorded", "event_type": event_type}, status=status.HTTP_200_OK)

            entity = payload.get('payload', {}).get('payment', {}).get('entity', {})
            notes = entity.get('notes', {}) or {}
            campaign_id = notes.get('campaign_id')
            gateway_payment_id = entity.get('id', '')
            gateway_order_id = entity.get('order_id', '')
            amount_minor = int(entity.get('amount', 0))
            currency = str(entity.get('currency') or '').strip().upper()

            if event_type not in ('payment.captured', 'order.paid'):
                PaymentWebhookEvent.objects.update_or_create(
                    provider=provider_name,
                    event_id=event_id,
                    defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
                )
                return Response({"status": "ignored", "event_type": event_type}, status=status.HTTP_200_OK)

        if not campaign_id:
            # Not an advertising campaign webhook event
            PaymentWebhookEvent.objects.update_or_create(
                provider=provider_name,
                event_id=event_id,
                defaults={"event_type": event_type, "payload": payload, "processed": True, "order_id": None},
            )
            return Response({"status": "not_advertising_event"}, status=status.HTTP_200_OK)

        from platform_core.regional.money import is_valid_iso_currency_code

        if not currency:
            return Response(
                {"error": "Payment currency is required in advertising webhook payload."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not is_valid_iso_currency_code(currency):
            return Response(
                {"error": f"Unsupported payment currency '{currency}' in advertising webhook payload."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            payment = AdvertisingCampaignService.record_successful_payment(
                campaign_id=campaign_id,
                provider=provider_name,
                gateway_reference=gateway_order_id or gateway_payment_id,
                gateway_payment_id=gateway_payment_id,
                amount_minor=amount_minor,
                currency=currency,
                raw_response=payload,
                idempotency_key=event_id,
                is_live=is_live,
            )

            # Record event as processed
            PaymentWebhookEvent.objects.update_or_create(
                provider=provider_name,
                event_id=event_id,
                defaults={
                    "event_type": event_type,
                    "payload": payload,
                    "processed": True,
                    "order_id": None,
                },
            )

            resp_status = (
                "payment_recorded_activation_held"
                if (is_live and not is_live_advertising_charge_authorized())
                else "success"
            )

            return Response(
                {
                    "status": resp_status,
                    "campaign_id": campaign_id,
                    "payment_id": str(payment.id),
                },
                status=status.HTTP_200_OK,
            )
        except Exception as e:
            logger.error("Error processing advertising webhook for campaign %s: %s", campaign_id, str(e), exc_info=True)
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)


import logging
from decimal import Decimal
from typing import Dict, Any, Optional, List, Tuple
from django.db import transaction, models
from django.core.exceptions import (
    ValidationError as DjangoValidationError,
    PermissionDenied as DjangoPermissionDenied,
)
from rest_framework import status, views, generics, permissions
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError, PermissionDenied, NotFound

from common.permissions import IsPlatformStaff, HasAnyPermission
from apps.identity.models import User, RoleChoices
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
)
from apps.marketplace.models import (
    SparePartListing,
    VehicleListing,
    DealerTier,
    DealerOrganisationProfile,
    DealerOrganisationStatusChoices,
    DealerPricingRule,
    DealerPricingRuleTypeChoices,
    DealerCreditAccount,
    CreditLedgerEntry,
    B2BInvoice,
    InvoicePayment,
)
from apps.marketplace.b2b_pricing_service import (
    DealerPricingService,
    DealerEligibilityError,
    MinimumOrderQuantityError,
)
from apps.marketplace.trade_credit_service import TradeCreditService
from apps.marketplace.b2b_serializers import (
    DealerTierSerializer,
    DealerOrganisationProfileSerializer,
    DealerPricingRuleSerializer,
    AssignDealerTierSerializer,
    DealerApplicationSubmitSerializer,
    DealerApplicationReviewSerializer,
    B2BQuoteRequestSerializer,
    PurchaseOrderItemSerializer,
    PurchaseOrderListSerializer,
    PurchaseOrderDetailSerializer,
    PurchaseOrderCreateSerializer,
    PurchaseOrderItemAddSerializer,
    PurchaseOrderItemUpdateSerializer,
    PurchaseOrderApproveSerializer,
    PurchaseOrderRejectSerializer,
    PurchaseOrderCancelSerializer,
    PurchaseOrderConvertSerializer,
    DealerCreditAccountSerializer,
    CreditLimitRequestSerializer,
    CreditLimitApprovalSerializer,
    CreditLimitRejectionSerializer,
    CreditLedgerEntrySerializer,
    InvoicePaymentSerializer,
    RecordInvoicePaymentSerializer,
    B2BInvoiceListSerializer,
    B2BInvoiceDetailSerializer,
)
from apps.marketplace.models import (
    SparePartListing,
    VehicleListing,
    DealerTier,
    DealerOrganisationProfile,
    DealerOrganisationStatusChoices,
    DealerPricingRule,
    DealerPricingRuleTypeChoices,
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderStatusChoices,
    PurchaseOrderItemTypeChoices,
)
from apps.marketplace.purchase_order_service import PurchaseOrderService
from django.http import HttpResponse
from rest_framework.pagination import PageNumberPagination


logger = logging.getLogger(__name__)


class IsStaffOrPricingAdmin(permissions.BasePermission):
    """Allows access only to effective platform admins or staff with commercial.manage permission."""

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        is_admin = getattr(user, 'is_effective_admin', False)
        return bool(
            is_admin
            or (hasattr(user, 'has_permission') and user.has_permission('commercial.manage'))
        )


class DealerTierListCreateView(views.APIView):
    """
    List dealer tiers or create a new tier.
    GET: Authenticated users can list active tiers.
    POST: Administrative staff can configure new tiers.
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsStaffOrPricingAdmin()]
        return [permissions.IsAuthenticated()]

    def get(self, request):
        tiers = DealerTier.objects.all().order_by('-priority', 'code')
        serializer = DealerTierSerializer(tiers, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = DealerTierSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        tier = serializer.save(
            created_by=request.user,
            updated_by=request.user,
        )
        return Response(DealerTierSerializer(tier).data, status=status.HTTP_201_CREATED)


class DealerPricingRuleListCreateView(views.APIView):
    """
    List pricing rules or create a new rule.
    GET: Staff see all rules; dealers see rules applicable to their organisation.
    POST: Staff create pricing rules.
    """

    def get_permissions(self):
        if self.request.method == 'POST':
            return [IsStaffOrPricingAdmin()]
        return [permissions.IsAuthenticated()]

    def get(self, request):
        user = request.user
        is_admin = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('commercial.manage')
        )

        queryset = DealerPricingRule.objects.all().select_related(
            'organisation', 'dealer_tier', 'part_listing', 'vehicle_listing', 'category'
        )

        if not is_admin:
            # Dealer user: filter to rules matching their organisation or tier
            is_eligible, _, org, profile, tier = DealerPricingService.evaluate_dealer_eligibility(user=user)
            if not is_eligible or not org:
                return Response([], status=status.HTTP_200_OK)

            q_filter = models.Q(organisation=org)
            if tier:
                q_filter |= models.Q(dealer_tier=tier)
            q_filter |= models.Q(organisation__isnull=True, dealer_tier__isnull=True)
            queryset = queryset.filter(q_filter, is_active=True)
        else:
            # Staff filters
            org_id = request.query_params.get('organisation_id')
            tier_id = request.query_params.get('tier_id')
            active_param = request.query_params.get('is_active')
            part_id = request.query_params.get('part_listing_id')

            if org_id:
                queryset = queryset.filter(organisation_id=org_id)
            if tier_id:
                queryset = queryset.filter(dealer_tier_id=tier_id)
            if active_param is not None:
                is_act = active_param.lower() in ('true', '1')
                queryset = queryset.filter(is_active=is_act)
            if part_id:
                queryset = queryset.filter(part_listing_id=part_id)

        serializer = DealerPricingRuleSerializer(queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = DealerPricingRuleSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        rule = DealerPricingService.create_pricing_rule(
            data=serializer.validated_data,
            actor=request.user,
        )
        return Response(DealerPricingRuleSerializer(rule).data, status=status.HTTP_201_CREATED)


class DealerPricingRuleDetailView(views.APIView):
    """
    Retrieve, update, or deactivate a pricing rule.
    GET: Authenticated dealers / staff.
    PATCH/DELETE: Administrative staff only.
    """

    def get_permissions(self):
        if self.request.method in ('PATCH', 'DELETE'):
            return [IsStaffOrPricingAdmin()]
        return [permissions.IsAuthenticated()]

    def get_object(self, pk):
        rule = DealerPricingRule.objects.filter(pk=pk).select_related(
            'organisation', 'dealer_tier', 'part_listing', 'vehicle_listing', 'category'
        ).first()
        if not rule:
            raise NotFound("Dealer pricing rule not found.")
        return rule

    def get(self, request, pk):
        rule = self.get_object(pk)
        user = request.user
        is_admin = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('commercial.manage')
        )
        if not is_admin:
            is_eligible, _, org, profile, tier = DealerPricingService.evaluate_dealer_eligibility(user=user)
            if not is_eligible or not org:
                raise PermissionDenied("You do not have permission to view this pricing rule.")
            if rule.organisation and rule.organisation_id != org.id:
                raise PermissionDenied("You do not have permission to view another organisation's pricing rule.")
            if rule.dealer_tier and (not tier or rule.dealer_tier_id != tier.id):
                raise PermissionDenied("You do not have permission to view this tier's pricing rule.")
        return Response(DealerPricingRuleSerializer(rule).data, status=status.HTTP_200_OK)

    def patch(self, request, pk):
        rule = self.get_object(pk)
        serializer = DealerPricingRuleSerializer(rule, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        updated_rule = DealerPricingService.update_pricing_rule(
            rule=rule,
            data=serializer.validated_data,
            actor=request.user,
        )
        return Response(DealerPricingRuleSerializer(updated_rule).data, status=status.HTTP_200_OK)

    def delete(self, request, pk):
        rule = self.get_object(pk)
        DealerPricingService.update_pricing_rule(
            rule=rule,
            data={'is_active': False},
            actor=request.user,
        )
        return Response({"status": "success", "message": "Rule successfully deactivated."}, status=status.HTTP_200_OK)


class DealerEligibilityStatusView(views.APIView):
    """
    Returns the requesting user's B2B dealer standing, tier, and discount privileges.
    GET /api/v1/marketplace/b2b/dealer-status/
    Optional ?organisation_id=<uuid>
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        org_id = request.query_params.get('organisation_id')
        is_eligible, reason, org, profile, tier = DealerPricingService.evaluate_dealer_eligibility(
            user=request.user,
            organisation_id=org_id,
        )

        return Response({
            "is_eligible": is_eligible,
            "ineligibility_reason": reason,
            "organisation": {
                "id": str(org.id) if org else None,
                "name": org.name if org else None,
                "type": org.type if org else None,
                "country": org.country if org else None,
                "is_active": org.is_active if org else False,
            } if org else None,
            "profile": {
                "is_verified_dealer": profile.is_verified_dealer if profile else False,
                "status": profile.status if profile else None,
                "custom_discount_cap": str(profile.custom_discount_cap) if profile and profile.custom_discount_cap else None,
                "notes": profile.notes if profile else "",
            } if profile else None,
            "tier": {
                "id": str(tier.id) if tier else None,
                "code": tier.code if tier else None,
                "name": tier.name if tier else None,
                "default_discount_percentage": str(tier.default_discount_percentage) if tier else "0.00",
                "priority": tier.priority if tier else 0,
            } if tier else None,
        }, status=status.HTTP_200_OK)


class DealerOrganisationTierAssignView(views.APIView):
    """
    Assigns or updates the dealer tier and status for an organisation.
    POST /api/v1/marketplace/b2b/organisations/<id>/tier/
    Administrative staff only.
    """
    permission_classes = [IsStaffOrPricingAdmin]

    def post(self, request, pk):
        org = Organisation.objects.filter(pk=pk).first()
        if not org:
            return Response({"error": f"Organisation '{pk}' not found."}, status=status.HTTP_404_NOT_FOUND)

        serializer = AssignDealerTierSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        profile = DealerPricingService.assign_dealer_tier(
            organisation=org,
            tier_code=data['tier_code'],
            actor=request.user,
            notes=data.get('notes', ''),
            status=data.get('status', 'ACTIVE'),
            is_verified=data.get('is_verified', True),
            custom_discount_cap=data.get('custom_discount_cap'),
        )

        return Response(DealerOrganisationProfileSerializer(profile).data, status=status.HTTP_200_OK)


class B2BPriceQuoteView(views.APIView):
    """
    Calculates verified B2B dealer price quotes for a list of items and quantities.
    POST /api/v1/marketplace/b2b/quote/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        serializer = B2BQuoteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        items_input = data['items']
        org_id = data.get('organisation_id')
        currency = data.get('currency')
        shipping_country = data.get('shipping_country')

        # Check eligibility
        is_eligible, reason, org, profile, tier = DealerPricingService.evaluate_dealer_eligibility(
            user=request.user,
            organisation_id=org_id,
        )

        calculated_items = []
        retail_subtotal = Decimal('0.00')
        dealer_subtotal = Decimal('0.00')
        total_discount_savings = Decimal('0.00')
        moq_errors = []

        for item_data in items_input:
            listing_id = item_data['listing_id']
            qty = item_data['quantity']

            listing = SparePartListing.objects.filter(id=listing_id, is_active=True).first()
            if not listing:
                listing = VehicleListing.objects.filter(id=listing_id, is_active=True).first()

            if not listing:
                return Response(
                    {"error": f"Listing '{listing_id}' not found or inactive."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            pricing = DealerPricingService.calculate_item_price(
                listing=listing,
                quantity=qty,
                user=request.user,
                organisation_id=org_id,
                destination_currency=currency,
                destination_country=shipping_country,
            )

            line_retail_subtotal = pricing['retail_unit_price'] * qty
            line_dealer_subtotal = pricing['dealer_unit_price'] * qty
            retail_subtotal += line_retail_subtotal
            dealer_subtotal += line_dealer_subtotal
            total_discount_savings += pricing['total_discount_amount']

            if not pricing['moq_satisfied']:
                moq_errors.append(
                    f"Item '{getattr(listing, 'name', getattr(listing, 'title', ''))}' requires a minimum quantity of {pricing['minimum_order_quantity']} (requested: {qty})."
                )

            calculated_items.append({
                "listing_id": str(listing.id),
                "title": getattr(listing, 'name', getattr(listing, 'title', '')),
                "quantity": qty,
                "retail_unit_price": str(pricing['retail_unit_price']),
                "dealer_unit_price": str(pricing['dealer_unit_price']),
                "discount_amount_per_unit": str(pricing['discount_amount_per_unit']),
                "total_discount_amount": str(pricing['total_discount_amount']),
                "discount_percentage": str(pricing['discount_percentage']),
                "is_dealer_pricing_applied": pricing['is_dealer_pricing_applied'],
                "applied_tier": pricing['applied_tier'],
                "applied_rule_id": pricing['applied_rule_id'],
                "applied_rule_name": pricing['applied_rule_name'],
                "precedence_level": pricing['precedence_level'],
                "minimum_order_quantity": pricing['minimum_order_quantity'],
                "moq_satisfied": pricing['moq_satisfied'],
                "currency": pricing['currency'],
            })

        return Response({
            "is_dealer_eligible": is_eligible,
            "ineligibility_reason": reason,
            "applied_tier": tier.code if tier else None,
            "applied_tier_name": tier.name if tier else None,
            "organisation_id": str(org.id) if org else None,
            "organisation_name": org.name if org else None,
            "retail_subtotal": str(retail_subtotal),
            "dealer_subtotal": str(dealer_subtotal),
            "total_discount_savings": str(total_discount_savings),
            "currency": calculated_items[0]["currency"] if calculated_items else (currency or "GBP"),
            "items": calculated_items,
            "has_moq_violations": len(moq_errors) > 0,
            "moq_errors": moq_errors,
        }, status=status.HTTP_200_OK)


class ListingVolumeDiscountsView(views.APIView):
    """
    Returns configured quantity breaks and volume discount rate cards for a listing.
    GET /api/v1/marketplace/b2b/listings/<id>/volume-discounts/
    """
    permission_classes = [permissions.AllowAny]

    def get(self, request, pk):
        listing = SparePartListing.objects.filter(pk=pk).first()
        if not listing:
            listing = VehicleListing.objects.filter(pk=pk).first()
        if not listing:
            return Response({"error": "Listing not found."}, status=status.HTTP_404_NOT_FOUND)

        org_id = request.query_params.get('organisation_id')
        currency = request.query_params.get('currency')
        country = request.query_params.get('country')

        schedule = DealerPricingService.get_listing_volume_discount_schedule(
            listing=listing,
            user=request.user if request.user and request.user.is_authenticated else None,
            organisation_id=org_id,
            destination_currency=currency,
            destination_country=country,
        )

        return Response({
            "listing_id": str(listing.id),
            "title": getattr(listing, 'name', getattr(listing, 'title', '')),
            "volume_discount_schedule": schedule,
        }, status=status.HTTP_200_OK)


class DealerApplicationSubmitView(views.APIView):
    """
    Submit or list dealer verification applications.
    POST: Organisation OWNER or ADMIN submits dealer verification request.
    GET: Current user's organisation applications (or staff view).
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        is_admin = getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission')
            and (user.has_permission('commercial.manage') or user.has_permission('seller.verify'))
        )
        if is_admin:
            status_param = request.query_params.get('status')
            queryset = DealerOrganisationProfile.objects.all().select_related('organisation', 'tier', 'verified_by')
            if status_param and status_param.upper() != 'ALL':
                queryset = queryset.filter(status=status_param.upper())
            serializer = DealerOrganisationProfileSerializer(queryset, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)

        # Non-staff: return applications for organisations the user belongs to
        user_org_ids = user.organisation_memberships.filter(
            is_active=True,
            role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN, OrganisationRoleChoices.MEMBER],
        ).values_list('organisation_id', flat=True)

        profiles = DealerOrganisationProfile.objects.filter(
            organisation_id__in=user_org_ids
        ).select_related('organisation', 'tier', 'verified_by')
        serializer = DealerOrganisationProfileSerializer(profiles, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = DealerApplicationSubmitSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        org_id = data.get('organisation_id')
        target_org = None
        if org_id:
            target_org = Organisation.objects.filter(pk=org_id, is_active=True).first()
            if not target_org:
                return Response(
                    {"error": f"Organisation '{org_id}' not found or inactive."},
                    status=status.HTTP_404_NOT_FOUND,
                )
        else:
            # Resolve primary organisation of user
            membership = request.user.organisation_memberships.filter(
                is_active=True,
                role__in=[OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN],
            ).select_related('organisation').first()
            if membership:
                target_org = membership.organisation

        if not target_org:
            return Response(
                {"error": "No eligible active organisation specified or found for this account."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            profile = DealerPricingService.request_dealer_verification(
                organisation=target_org,
                applicant=request.user,
                business_data=data,
            )
        except DjangoValidationError as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(
            DealerOrganisationProfileSerializer(profile).data,
            status=status.HTTP_201_CREATED,
        )


class DealerApplicationMeView(views.APIView):
    """
    Returns the current user's organisation's dealer verification status and application detail.
    GET /api/v1/marketplace/b2b/applications/me/
    Optional ?organisation_id=<uuid>
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        org_id = request.query_params.get('organisation_id')
        user = request.user
        target_org = None

        if org_id:
            target_org = Organisation.objects.filter(pk=org_id).first()
            if not target_org:
                return Response({"error": "Organisation not found."}, status=status.HTTP_404_NOT_FOUND)
            is_b2b_admin = getattr(user, 'is_effective_admin', False) or (
                hasattr(user, 'has_permission')
                and (user.has_permission('commercial.manage') or user.has_permission('seller.verify'))
            )
            if not (is_b2b_admin or target_org.is_member(user)):
                raise PermissionDenied("You do not have access to view this organisation's application.")
        else:
            membership = user.organisation_memberships.filter(is_active=True).select_related('organisation').first()
            if membership:
                target_org = membership.organisation

        if not target_org:
            return Response({
                "has_application": False,
                "application": None,
                "message": "No organisation associated with your account.",
            }, status=status.HTTP_200_OK)

        profile = getattr(target_org, 'dealer_profile', None)
        if not profile:
            profile = DealerOrganisationProfile.objects.filter(organisation=target_org).select_related('tier', 'verified_by').first()

        if not profile:
            return Response({
                "has_application": False,
                "organisation_id": str(target_org.id),
                "organisation_name": target_org.name,
                "application": None,
            }, status=status.HTTP_200_OK)

        return Response({
            "has_application": True,
            "organisation_id": str(target_org.id),
            "organisation_name": target_org.name,
            "application": DealerOrganisationProfileSerializer(profile).data,
        }, status=status.HTTP_200_OK)


class AdminDealerApplicationListView(views.APIView):
    """
    Platform admin list of dealer verification applications.
    GET /api/v1/marketplace/b2b/admin/applications/
    Filters: ?status=PENDING, ?search=
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('commercial.manage', 'seller.verify')]

    def get(self, request):
        status_param = request.query_params.get('status', 'PENDING')
        search_query = request.query_params.get('search', '').strip()

        queryset = DealerOrganisationProfile.objects.all().select_related(
            'organisation', 'tier', 'verified_by'
        ).order_by('-updated_at')

        if status_param and status_param.upper() != 'ALL':
            queryset = queryset.filter(status=status_param.upper())

        if search_query:
            queryset = queryset.filter(
                models.Q(organisation__name__icontains=search_query) |
                models.Q(organisation__slug__icontains=search_query)
            )

        serializer = DealerOrganisationProfileSerializer(queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class AdminDealerApplicationDetailView(views.APIView):
    """
    Platform admin view of specific dealer application.
    GET /api/v1/marketplace/b2b/admin/applications/<uuid:pk>/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('commercial.manage', 'seller.verify')]

    def get(self, request, pk):
        profile = DealerOrganisationProfile.objects.filter(pk=pk).select_related(
            'organisation', 'tier', 'verified_by'
        ).first()
        if not profile:
            # Also support querying by organisation_id
            profile = DealerOrganisationProfile.objects.filter(organisation_id=pk).select_related(
                'organisation', 'tier', 'verified_by'
            ).first()

        if not profile:
            raise NotFound("Dealer application profile not found.")

        return Response(DealerOrganisationProfileSerializer(profile).data, status=status.HTTP_200_OK)


class AdminDealerApplicationReviewView(views.APIView):
    """
    Platform admin endpoint to approve or reject a dealer application.
    POST /api/v1/marketplace/b2b/admin/applications/<uuid:pk>/review/
    """
    permission_classes = [IsPlatformStaff, HasAnyPermission('commercial.manage', 'seller.verify')]

    def post(self, request, pk):
        profile = DealerOrganisationProfile.objects.filter(pk=pk).select_related(
            'organisation', 'tier'
        ).first()
        if not profile:
            profile = DealerOrganisationProfile.objects.filter(organisation_id=pk).select_related(
                'organisation', 'tier'
            ).first()

        if not profile:
            raise NotFound("Dealer application profile not found.")

        serializer = DealerApplicationReviewSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            reviewed_profile = DealerPricingService.review_dealer_application(
                profile=profile,
                reviewer=request.user,
                action=data['action'],
                rejection_reason=data.get('rejection_reason', ''),
                tier_code=data.get('tier_code', 'STANDARD'),
                admin_notes=data.get('admin_notes', ''),
                custom_discount_cap=data.get('custom_discount_cap'),
            )
        except DjangoValidationError as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(
            DealerOrganisationProfileSerializer(reviewed_profile).data,
            status=status.HTTP_200_OK,
        )


# =============================================================================
# Phase 7: B2B Purchase Order (PO) Views
# =============================================================================

class PurchaseOrderPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


class PurchaseOrderListCreateView(views.APIView):
    """
    List and create B2B Purchase Orders for verified dealer organisations.
    GET  /api/v1/marketplace/b2b/purchase-orders/
    POST /api/v1/marketplace/b2b/purchase-orders/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = PurchaseOrder.objects.select_related('organisation', 'created_by', 'order').prefetch_related('items')

        # Multi-tenant isolation: Effective platform admin can view all, otherwise scoped to user's organisations
        is_platform_admin = getattr(user, 'is_effective_admin', False)
        if not is_platform_admin:
            user_org_ids = list(
                OrganisationMembership.objects.filter(
                    user=user,
                    is_active=True,
                ).values_list('organisation_id', flat=True)
            )
            qs = qs.filter(organisation_id__in=user_org_ids)

        # Filters
        org_id = request.query_params.get('organisation_id')
        if org_id:
            qs = qs.filter(organisation_id=org_id)

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            qs = qs.filter(status=status_param.upper())

        search = request.query_params.get('search')
        if search:
            qs = qs.filter(
                models.Q(po_number__icontains=search)
                | models.Q(organisation__name__icontains=search)
                | models.Q(notes__icontains=search)
            )

        paginator = PurchaseOrderPagination()
        page = paginator.paginate_queryset(qs.order_by('-created_at'), request)
        serializer = PurchaseOrderListSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def post(self, request):
        serializer = PurchaseOrderCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        org_id = data.get('organisation_id')
        target_org = None
        if org_id:
            target_org = Organisation.objects.filter(id=org_id, is_active=True).first()
            if not target_org:
                raise NotFound(f"Organisation '{org_id}' not found.")
        else:
            # Resolve user's active dealer organisation
            active_m = OrganisationMembership.objects.filter(
                user=request.user,
                is_active=True,
                organisation__is_active=True,
            ).select_related('organisation')
            for m in active_m:
                if m.organisation.type == 'DEALER_GROUP' or hasattr(m.organisation, 'dealer_profile'):
                    target_org = m.organisation
                    break
            if not target_org and active_m.exists():
                target_org = active_m.first().organisation

        if not target_org:
            raise ValidationError("No active dealer organisation found for this user.")

        try:
            po = PurchaseOrderService.create_purchase_order(
                user=request.user,
                organisation=target_org,
                notes=data.get('notes', ''),
                currency=data.get('currency'),
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(PurchaseOrderDetailSerializer(po).data, status=status.HTTP_201_CREATED)


class PurchaseOrderDetailView(views.APIView):
    """
    Retrieve, update notes, or delete a B2B Purchase Order.
    GET    /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/
    PATCH  /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/
    DELETE /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def _get_po(self, pk, user):
        po = PurchaseOrder.objects.filter(pk=pk).select_related(
            'organisation', 'created_by', 'approved_by', 'rejected_by', 'order'
        ).prefetch_related('items__part_listing', 'items__vehicle_listing').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        is_platform_admin = getattr(user, 'is_effective_admin', False)
        if not is_platform_admin:
            is_member = po.organisation.memberships.filter(user=user, is_active=True).exists()
            if not is_member:
                raise PermissionDenied("You do not have permission to view or manage this purchase order.")
        return po

    def get(self, request, pk):
        po = self._get_po(pk, request.user)
        return Response(PurchaseOrderDetailSerializer(po).data, status=status.HTTP_200_OK)

    def patch(self, request, pk):
        po = self._get_po(pk, request.user)
        if po.status != PurchaseOrderStatusChoices.DRAFT:
            return Response(
                {"error": f"Cannot update Purchase Order with status '{po.status}'. Only DRAFT POs can be edited."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        notes = request.data.get('notes')
        if notes is not None:
            po.notes = notes
            po.save(update_fields=['notes', 'updated_at'])

        return Response(PurchaseOrderDetailSerializer(po).data, status=status.HTTP_200_OK)

    def delete(self, request, pk):
        po = self._get_po(pk, request.user)
        if po.status != PurchaseOrderStatusChoices.DRAFT:
            return Response(
                {"error": f"Cannot delete Purchase Order with status '{po.status}'. Only DRAFT POs can be deleted."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        po.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)


class PurchaseOrderItemAddView(views.APIView):
    """
    Add or update an item in a DRAFT Purchase Order.
    POST /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/items/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        serializer = PurchaseOrderItemAddSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        listing_id = data['listing_id']
        item_type = data['item_type']
        quantity = data['quantity']

        part_listing = None
        vehicle_listing = None

        if item_type == PurchaseOrderItemTypeChoices.PART:
            part_listing = SparePartListing.objects.filter(id=listing_id).first()
            if not part_listing:
                raise NotFound(f"Spare part listing '{listing_id}' not found.")
        else:
            vehicle_listing = VehicleListing.objects.filter(id=listing_id).first()
            if not vehicle_listing:
                raise NotFound(f"Vehicle listing '{listing_id}' not found.")

        try:
            item = PurchaseOrderService.add_or_update_item(
                po=po,
                user=request.user,
                quantity=quantity,
                part_listing=part_listing,
                vehicle_listing=vehicle_listing,
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        po.refresh_from_db()
        return Response(PurchaseOrderDetailSerializer(po).data, status=status.HTTP_201_CREATED)


class PurchaseOrderItemDetailView(views.APIView):
    """
    Update item quantity or remove line item from DRAFT Purchase Order.
    PATCH  /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/items/<uuid:item_pk>/
    DELETE /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/items/<uuid:item_pk>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def patch(self, request, pk, item_pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        item = po.items.filter(pk=item_pk).first()
        if not item:
            raise NotFound("Line item not found in this purchase order.")

        serializer = PurchaseOrderItemUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        new_quantity = serializer.validated_data['quantity']

        try:
            PurchaseOrderService.add_or_update_item(
                po=po,
                user=request.user,
                quantity=new_quantity,
                part_listing=item.part_listing,
                vehicle_listing=item.vehicle_listing,
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        po.refresh_from_db()
        return Response(PurchaseOrderDetailSerializer(po).data, status=status.HTTP_200_OK)

    def delete(self, request, pk, item_pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        try:
            PurchaseOrderService.remove_item(po=po, item_id=item_pk, user=request.user)
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        po.refresh_from_db()
        return Response(PurchaseOrderDetailSerializer(po).data, status=status.HTTP_200_OK)


class PurchaseOrderSubmitView(views.APIView):
    """
    Submit a DRAFT Purchase Order for managerial approval.
    POST /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/submit/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        try:
            submitted_po = PurchaseOrderService.submit_purchase_order(po, request.user)
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(PurchaseOrderDetailSerializer(submitted_po).data, status=status.HTTP_200_OK)


class PurchaseOrderApproveView(views.APIView):
    """
    Approve a SUBMITTED Purchase Order.
    Enforces Maker-Checker: the creator cannot approve their own PO.
    POST /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/approve/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation', 'created_by').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        serializer = PurchaseOrderApproveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        notes = serializer.validated_data.get('notes', '')

        try:
            approved_po = PurchaseOrderService.approve_purchase_order(
                po=po,
                approver=request.user,
                notes=notes,
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(PurchaseOrderDetailSerializer(approved_po).data, status=status.HTTP_200_OK)


class PurchaseOrderRejectView(views.APIView):
    """
    Reject a SUBMITTED Purchase Order.
    Rejection reason is strictly required.
    POST /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/reject/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation', 'created_by').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        serializer = PurchaseOrderRejectSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data['reason']

        try:
            rejected_po = PurchaseOrderService.reject_purchase_order(
                po=po,
                approver=request.user,
                reason=reason,
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(PurchaseOrderDetailSerializer(rejected_po).data, status=status.HTTP_200_OK)


class PurchaseOrderCancelView(views.APIView):
    """
    Cancel a DRAFT or SUBMITTED Purchase Order.
    POST /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/cancel/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        serializer = PurchaseOrderCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data.get('reason', '')

        try:
            cancelled_po = PurchaseOrderService.cancel_purchase_order(
                po=po,
                user=request.user,
                reason=reason,
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        return Response(PurchaseOrderDetailSerializer(cancelled_po).data, status=status.HTTP_200_OK)


class PurchaseOrderConvertToOrderView(views.APIView):
    """
    Convert an APPROVED Purchase Order into a confirmed marketplace order.
    POST /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/convert-to-order/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related('organisation', 'created_by').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        serializer = PurchaseOrderConvertSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            order = PurchaseOrderService.convert_po_to_marketplace_order(
                po=po,
                user=request.user,
                shipping_details=serializer.validated_data,
            )
        except (DjangoValidationError, ValidationError) as exc:
            msg = exc.message_dict if hasattr(exc, 'message_dict') else (exc.messages[0] if hasattr(exc, 'messages') else str(exc))
            return Response({"error": msg}, status=status.HTTP_400_BAD_REQUEST)
        except (PermissionDenied, DjangoPermissionDenied) as exc:
            return Response({"error": str(exc)}, status=status.HTTP_403_FORBIDDEN)

        po.refresh_from_db()
        return Response(
            {
                "purchase_order": PurchaseOrderDetailSerializer(po).data,
                "order_id": str(order.id),
                "order_number": order.order_number,
                "total_amount": str(order.total_amount),
            },
            status=status.HTTP_200_OK,
        )


class PurchaseOrderPDFView(views.APIView):
    """
    Download a high-resolution professional Purchase Order PDF document.
    GET /api/v1/marketplace/b2b/purchase-orders/<uuid:pk>/pdf/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        po = PurchaseOrder.objects.filter(pk=pk).select_related(
            'organisation', 'created_by', 'approved_by', 'rejected_by', 'order'
        ).prefetch_related('items').first()
        if not po:
            raise NotFound("Purchase Order not found.")

        # Multi-tenant isolation
        is_platform_admin = getattr(request.user, 'is_effective_admin', False)
        if not is_platform_admin:
            is_member = po.organisation.memberships.filter(user=request.user, is_active=True).exists()
            if not is_member:
                raise PermissionDenied("You do not have permission to download this purchase order PDF.")

        try:
            pdf_bytes = PurchaseOrderService.generate_purchase_order_pdf(po)
        except Exception as exc:
            logger.exception(f"Error generating PO PDF for {po.po_number}: {exc}")
            return Response({"error": "Failed to generate Purchase Order PDF."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{po.po_number}.pdf"'
        return response


# -----------------------------------------------------------------------------
# Phase 7: B2B Trade Credit, Credit Limits, Invoicing and AR Views
# -----------------------------------------------------------------------------

def is_finance_or_admin(user: Any) -> bool:
    if not user or not user.is_authenticated:
        return False
    if getattr(user, 'is_effective_admin', False):
        return True
    if not getattr(user, 'is_platform_staff', False):
        return False
    return bool(hasattr(user, 'has_permission') and user.has_permission('finance.payout'))


def resolve_dealer_org_for_user(user: Any, requested_org_id: Optional[str] = None) -> DealerOrganisationProfile:
    """Finds verified DealerOrganisationProfile for the user with multi-tenant validation."""
    if requested_org_id:
        dealer_org = DealerOrganisationProfile.objects.filter(
            models.Q(id=requested_org_id) | models.Q(organisation_id=requested_org_id)
        ).select_related('organisation').first()
        if not dealer_org:
            raise NotFound("Dealer organisation not found.")
        if not is_finance_or_admin(user):
            is_member = OrganisationMembership.objects.filter(
                user=user,
                organisation=dealer_org.organisation,
                is_active=True,
            ).exists()
            if not is_member:
                raise PermissionDenied("You do not belong to this dealer organisation.")
        return dealer_org

    membership = OrganisationMembership.objects.filter(
        user=user,
        is_active=True,
        organisation__dealer_profile__status=DealerOrganisationStatusChoices.ACTIVE,
    ).select_related('organisation__dealer_profile').first()

    if not membership:
        raise ValidationError("No verified dealer organisation found for your user account.")
    return membership.organisation.dealer_profile


class DealerTradeCreditAccountView(views.APIView):
    """
    Get credit account details or submit a credit limit request.
    GET  /api/v1/marketplace/b2b/trade-credit/account/
    POST /api/v1/marketplace/b2b/trade-credit/request/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        dealer_org = resolve_dealer_org_for_user(request.user, request.query_params.get('organisation_id'))
        account = TradeCreditService.get_or_create_credit_account(dealer_org)
        serializer = DealerCreditAccountSerializer(account)
        return Response({
            "status": "success",
            "credit_account": serializer.data,
        }, status=status.HTTP_200_OK)

    def post(self, request):
        dealer_org = resolve_dealer_org_for_user(request.user, request.data.get('organisation_id'))
        serializer = CreditLimitRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            account = TradeCreditService.request_credit_limit(
                dealer_org=dealer_org,
                requested_limit=serializer.validated_data['requested_credit_limit'],
                requested_terms=serializer.validated_data['requested_payment_terms'],
                reason=serializer.validated_data['request_reason'],
                requester=request.user,
            )
        except DjangoValidationError as exc:
            return Response({"error": exc.messages if hasattr(exc, 'messages') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "status": "success",
            "message": "Trade credit limit request submitted successfully for Maker-Checker review.",
            "credit_account": DealerCreditAccountSerializer(account).data,
        }, status=status.HTTP_200_OK)


class DealerCreditLedgerListView(views.APIView):
    """
    Paginated audit ledger of all credit limit and balance changes for a dealer.
    GET /api/v1/marketplace/b2b/trade-credit/ledger/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        dealer_org = resolve_dealer_org_for_user(request.user, request.query_params.get('organisation_id'))
        account = DealerCreditAccount.objects.filter(dealer_organisation=dealer_org).first()
        if not account:
            return Response({
                "status": "success",
                "count": 0,
                "results": [],
            }, status=status.HTTP_200_OK)

        qs = CreditLedgerEntry.objects.filter(credit_account=account).select_related('order', 'invoice', 'actor').order_by('-created_at')

        entry_type = request.query_params.get('entry_type')
        if entry_type and entry_type.upper() != 'ALL':
            qs = qs.filter(entry_type=entry_type.upper())

        paginator = PurchaseOrderPagination()
        page = paginator.paginate_queryset(qs, request)
        serializer = CreditLedgerEntrySerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class DealerInvoiceListView(views.APIView):
    """
    List B2B Invoices for a dealer organisation.
    GET /api/v1/marketplace/b2b/invoices/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = B2BInvoice.objects.select_related('dealer_organisation', 'order', 'purchase_order', 'credit_account').order_by('-invoice_date')

        if not is_finance_or_admin(user):
            user_org_ids = list(
                OrganisationMembership.objects.filter(user=user, is_active=True).values_list('organisation_id', flat=True)
            )
            qs = qs.filter(dealer_organisation__organisation_id__in=user_org_ids)

        org_id = request.query_params.get('organisation_id')
        if org_id:
            qs = qs.filter(
                models.Q(dealer_organisation_id=org_id) | models.Q(dealer_organisation__organisation_id=org_id)
            )

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            qs = qs.filter(status=status_param.upper())

        search = request.query_params.get('search')
        if search:
            qs = qs.filter(
                models.Q(invoice_number__icontains=search)
                | models.Q(order__order_number__icontains=search)
                | models.Q(purchase_order__po_number__icontains=search)
                | models.Q(billing_name__icontains=search)
            )

        paginator = PurchaseOrderPagination()
        page = paginator.paginate_queryset(qs, request)
        serializer = B2BInvoiceListSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class DealerInvoiceDetailView(views.APIView):
    """
    Retrieve single B2B Invoice details including payments and itemized breakdown.
    GET /api/v1/marketplace/b2b/invoices/<uuid:pk>/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        invoice = B2BInvoice.objects.filter(pk=pk).select_related(
            'dealer_organisation', 'order', 'purchase_order', 'credit_account'
        ).prefetch_related('payments__recorded_by').first()

        if not invoice:
            raise NotFound("Invoice not found.")

        if not is_finance_or_admin(request.user):
            is_member = invoice.dealer_organisation.organisation.memberships.filter(
                user=request.user, is_active=True
            ).exists()
            if not is_member:
                raise PermissionDenied("You do not have access to this invoice.")

        serializer = B2BInvoiceDetailSerializer(invoice)
        return Response({
            "status": "success",
            "invoice": serializer.data,
        }, status=status.HTTP_200_OK)


class DealerInvoicePDFView(views.APIView):
    """
    Download branded B2B Invoice PDF document.
    GET /api/v1/marketplace/b2b/invoices/<uuid:pk>/pdf/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        from django.http import HttpResponse

        invoice = B2BInvoice.objects.filter(pk=pk).select_related(
            'dealer_organisation', 'order', 'purchase_order', 'credit_account'
        ).first()

        if not invoice:
            raise NotFound("Invoice not found.")

        if not is_finance_or_admin(request.user):
            is_member = invoice.dealer_organisation.organisation.memberships.filter(
                user=request.user, is_active=True
            ).exists()
            if not is_member:
                raise PermissionDenied("You do not have permission to download this invoice PDF.")

        try:
            pdf_bytes = TradeCreditService.generate_invoice_pdf(invoice)
        except Exception as exc:
            logger.exception(f"Error generating invoice PDF for {invoice.invoice_number}: {exc}")
            return Response({"error": "Failed to generate Invoice PDF."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        response = HttpResponse(pdf_bytes, content_type='application/pdf')
        response['Content-Disposition'] = f'attachment; filename="{invoice.invoice_number}.pdf"'
        return response


class FinanceAccountsReceivableOverviewView(views.APIView):
    """
    Executive and Finance overview of platform-wide Accounts Receivable and credit utilization.
    GET /api/v1/marketplace/b2b/finance/receivables/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can access Accounts Receivable analytics.")

        org_id = request.query_params.get('organisation_id')
        metrics = TradeCreditService.get_accounts_receivable_metrics(dealer_org_id=org_id)
        return Response({
            "status": "success",
            "receivables": metrics,
        }, status=status.HTTP_200_OK)


class FinanceCreditAccountListView(views.APIView):
    """
    List all dealer credit accounts across the marketplace.
    GET /api/v1/marketplace/b2b/finance/credit-accounts/
    """
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can view credit accounts.")

        qs = DealerCreditAccount.objects.select_related(
            'dealer_organisation', 'approved_by', 'rejected_by'
        ).order_by('-created_at')

        status_param = request.query_params.get('status')
        if status_param and status_param.upper() != 'ALL':
            qs = qs.filter(status=status_param.upper())

        terms = request.query_params.get('payment_terms')
        if terms and terms.upper() != 'ALL':
            qs = qs.filter(payment_terms=terms.upper())

        search = request.query_params.get('search')
        if search:
            qs = qs.filter(
                models.Q(account_number__icontains=search)
                | models.Q(dealer_organisation__organisation__name__icontains=search)
            )

        paginator = PurchaseOrderPagination()
        page = paginator.paginate_queryset(qs, request)
        serializer = DealerCreditAccountSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


class FinanceCreditLimitApproveView(views.APIView):
    """
    Approve dealer trade credit limit request with Maker-Checker enforcement.
    POST /api/v1/marketplace/b2b/finance/credit-accounts/<uuid:pk>/approve/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can approve credit requests.")

        account = DealerCreditAccount.objects.filter(pk=pk).select_related('dealer_organisation', 'approval_request').first()
        if not account:
            raise NotFound("Credit account not found.")

        serializer = CreditLimitApprovalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated_account = TradeCreditService.approve_credit_limit(
                account=account,
                approved_limit=serializer.validated_data['approved_credit_limit'],
                approved_terms=serializer.validated_data['approved_payment_terms'],
                approver=request.user,
                notes=serializer.validated_data.get('notes', ''),
            )
        except DjangoValidationError as exc:
            return Response({"error": exc.messages if hasattr(exc, 'messages') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "status": "success",
            "message": f"Credit account {updated_account.account_number} approved successfully with limit {updated_account.credit_limit} {updated_account.currency}.",
            "credit_account": DealerCreditAccountSerializer(updated_account).data,
        }, status=status.HTTP_200_OK)


class FinanceCreditLimitRejectView(views.APIView):
    """
    Reject dealer trade credit limit request with mandatory rejection reason.
    POST /api/v1/marketplace/b2b/finance/credit-accounts/<uuid:pk>/reject/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can reject credit requests.")

        account = DealerCreditAccount.objects.filter(pk=pk).select_related('dealer_organisation', 'approval_request').first()
        if not account:
            raise NotFound("Credit account not found.")

        serializer = CreditLimitRejectionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated_account = TradeCreditService.reject_credit_limit(
                account=account,
                rejection_reason=serializer.validated_data['rejection_reason'],
                rejecter=request.user,
            )
        except DjangoValidationError as exc:
            return Response({"error": exc.messages if hasattr(exc, 'messages') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "status": "success",
            "message": f"Credit request for {updated_account.account_number} was rejected.",
            "credit_account": DealerCreditAccountSerializer(updated_account).data,
        }, status=status.HTTP_200_OK)


class FinanceCreditAccountSuspendView(views.APIView):
    """
    Suspend dealer trade credit account.
    POST /api/v1/marketplace/b2b/finance/credit-accounts/<uuid:pk>/suspend/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can suspend credit accounts.")

        account = DealerCreditAccount.objects.filter(pk=pk).select_related('dealer_organisation').first()
        if not account:
            raise NotFound("Credit account not found.")

        reason = request.data.get('reason', 'Suspended by Finance Officer')
        updated_account = TradeCreditService.suspend_credit_account(account, actor=request.user, reason=reason)

        return Response({
            "status": "success",
            "message": f"Credit account {updated_account.account_number} has been suspended.",
            "credit_account": DealerCreditAccountSerializer(updated_account).data,
        }, status=status.HTTP_200_OK)


class FinanceCreditAccountReactivateView(views.APIView):
    """
    Reactivate suspended dealer trade credit account.
    POST /api/v1/marketplace/b2b/finance/credit-accounts/<uuid:pk>/reactivate/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can reactivate credit accounts.")

        account = DealerCreditAccount.objects.filter(pk=pk).select_related('dealer_organisation').first()
        if not account:
            raise NotFound("Credit account not found.")

        reason = request.data.get('reason', 'Reactivated by Finance Officer')
        try:
            updated_account = TradeCreditService.reactivate_credit_account(account, actor=request.user, reason=reason)
        except DjangoValidationError as exc:
            return Response({"error": exc.messages if hasattr(exc, 'messages') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "status": "success",
            "message": f"Credit account {updated_account.account_number} has been reactivated.",
            "credit_account": DealerCreditAccountSerializer(updated_account).data,
        }, status=status.HTTP_200_OK)


class FinanceInvoicePaymentRecordView(views.APIView):
    """
    Record full or partial invoice payment and reconcile trade credit.
    POST /api/v1/marketplace/b2b/finance/invoices/<uuid:pk>/record-payment/
    """
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, pk):
        if not is_finance_or_admin(request.user):
            raise PermissionDenied("Only Finance Officers and Administrators can record invoice payments.")

        invoice = B2BInvoice.objects.filter(pk=pk).select_related('credit_account', 'dealer_organisation').first()
        if not invoice:
            raise NotFound("Invoice not found.")

        serializer = RecordInvoicePaymentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            updated_invoice, payment = TradeCreditService.record_invoice_payment(
                invoice=invoice,
                amount=serializer.validated_data['amount'],
                payment_method=serializer.validated_data.get('payment_method', 'BANK_TRANSFER'),
                payment_reference=serializer.validated_data['payment_reference'],
                actor=request.user,
                notes=serializer.validated_data.get('notes', ''),
            )
        except DjangoValidationError as exc:
            return Response({"error": exc.messages if hasattr(exc, 'messages') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        return Response({
            "status": "success",
            "message": f"Payment of {payment.amount} {payment.currency} recorded successfully.",
            "invoice": B2BInvoiceDetailSerializer(updated_invoice).data,
            "payment": InvoicePaymentSerializer(payment).data,
        }, status=status.HTTP_201_CREATED)

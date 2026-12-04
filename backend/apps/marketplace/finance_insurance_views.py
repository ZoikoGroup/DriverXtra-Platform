"""Views for Phase 7 Finance & Insurance Partner Referral and Enquiry System.

Includes buyer-facing enquiry submission, list, detail, and cancellation views,
along with staff-facing partner management, enquiry assignment, referral dispatch,
and status update workflows.
"""

import logging
from django.core.exceptions import ValidationError
from django.db.models import Prefetch, Q
from rest_framework import generics, permissions, status, views
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from common.permissions import IsPlatformStaff, HasPermission, HasAnyPermission, IsNotFIPartnerSession
from apps.marketplace.models import (
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    FinanceInsurancePartner,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
    VehicleListing,
)
from apps.marketplace.finance_insurance_service import FinanceInsuranceService
from apps.marketplace.finance_insurance_serializers import (
    EnquiryAssignPartnerSerializer,
    EnquiryCancelSerializer,
    EnquiryStatusUpdateSerializer,
    FinanceInsurancePartnerSerializer,
    VehicleFinanceEnquiryBuyerSerializer,
    VehicleFinanceEnquiryCreateSerializer,
    VehicleFinanceEnquiryStaffSerializer,
    VehicleInsuranceEnquiryBuyerSerializer,
    VehicleInsuranceEnquiryCreateSerializer,
    VehicleInsuranceEnquiryStaffSerializer,
)

logger = logging.getLogger(__name__)


class StandardResultsSetPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


def _format_validation_error_response(exc: ValidationError) -> Response:
    """Convert Django ValidationError into structured, human-readable DRF 400 JSON."""
    if hasattr(exc, 'message_dict'):
        field_errors = {
            k: (v if isinstance(v, list) else [str(v)])
            for k, v in exc.message_dict.items()
        }
        flat_messages = [str(m) for msgs in field_errors.values() for m in msgs]
        detail_msg = ' '.join(flat_messages) if flat_messages else 'Validation failed.'
        payload = {'detail': detail_msg, **field_errors}
        return Response(payload, status=status.HTTP_400_BAD_REQUEST)

    messages = [str(m) for m in exc.messages] if hasattr(exc, 'messages') else [str(exc)]
    detail_msg = ' '.join(messages) if messages else 'Validation failed.'
    return Response({'detail': detail_msg}, status=status.HTTP_400_BAD_REQUEST)


# =============================================================================
# Buyer Views
# =============================================================================

class BuyerFinanceEnquiryListCreateView(generics.ListCreateAPIView):
    """List buyer's submitted finance enquiries or submit a new one."""
    permission_classes = [permissions.IsAuthenticated, IsNotFIPartnerSession]
    pagination_class = StandardResultsSetPagination

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return VehicleFinanceEnquiryCreateSerializer
        return VehicleFinanceEnquiryBuyerSerializer

    def get_queryset(self):
        qs = VehicleFinanceEnquiry.objects.filter(buyer=self.request.user).select_related(
            'listing', 'listing__make', 'assigned_partner'
        ).order_by('-created_at')

        status_param = self.request.query_params.get('status')
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)

        return qs

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            listing = VehicleListing.objects.get(id=data['listing_id'])
        except VehicleListing.DoesNotExist:
            return Response(
                {'detail': 'Vehicle listing not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            enquiry = FinanceInsuranceService.create_finance_enquiry(
                buyer=request.user,
                listing=listing,
                requested_loan_amount=data['requested_loan_amount'],
                loan_tenure_months=data['loan_tenure_months'],
                down_payment_amount=data['down_payment_amount'],
                currency=data.get('currency', ''),
                employment_status=data.get('employment_status', ''),
                annual_income_range=data.get('annual_income_range', ''),
                buyer_notes=data.get('buyer_notes', ''),
                buyer_phone=data.get('buyer_phone', ''),
                share_contact_with_partner=data.get('share_contact_with_partner', False),
            )
        except ValidationError as e:
            return _format_validation_error_response(e)

        read_serializer = VehicleFinanceEnquiryBuyerSerializer(enquiry)
        return Response(read_serializer.data, status=status.HTTP_201_CREATED)


class BuyerFinanceEnquiryDetailView(generics.RetrieveAPIView):
    """Retrieve details of a buyer's finance enquiry or cancel it."""
    permission_classes = [permissions.IsAuthenticated, IsNotFIPartnerSession]
    serializer_class = VehicleFinanceEnquiryBuyerSerializer

    def get_queryset(self):
        return VehicleFinanceEnquiry.objects.filter(buyer=self.request.user).select_related(
            'listing', 'listing__make', 'assigned_partner'
        )


class BuyerFinanceEnquiryCancelView(views.APIView):
    """Cancel a buyer's open finance enquiry."""
    permission_classes = [permissions.IsAuthenticated, IsNotFIPartnerSession]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleFinanceEnquiry.objects.get(id=pk, buyer=request.user)
        except VehicleFinanceEnquiry.DoesNotExist:
            return Response({'detail': 'Finance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = EnquiryCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            cancelled = FinanceInsuranceService.cancel_enquiry(
                enquiry=enquiry,
                actor=request.user,
                reason=serializer.validated_data.get('reason', ''),
            )
        except ValidationError as e:
            return Response(
                {'detail': e.messages if hasattr(e, 'messages') else str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'status': 'cancelled',
                'message': 'Finance enquiry cancelled successfully.',
                'enquiry': VehicleFinanceEnquiryBuyerSerializer(cancelled).data,
            },
            status=status.HTTP_200_OK,
        )


class BuyerInsuranceEnquiryListCreateView(generics.ListCreateAPIView):
    """List buyer's submitted insurance quote enquiries or submit a new one."""
    permission_classes = [permissions.IsAuthenticated, IsNotFIPartnerSession]
    pagination_class = StandardResultsSetPagination

    def get_serializer_class(self):
        if self.request.method == 'POST':
            return VehicleInsuranceEnquiryCreateSerializer
        return VehicleInsuranceEnquiryBuyerSerializer

    def get_queryset(self):
        qs = VehicleInsuranceEnquiry.objects.filter(buyer=self.request.user).select_related(
            'listing', 'listing__make', 'assigned_partner'
        ).order_by('-created_at')

        status_param = self.request.query_params.get('status')
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)

        return qs

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            listing = VehicleListing.objects.get(id=data['listing_id'])
        except VehicleListing.DoesNotExist:
            return Response(
                {'detail': 'Vehicle listing not found.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            enquiry = FinanceInsuranceService.create_insurance_enquiry(
                buyer=request.user,
                listing=listing,
                insurance_type=data.get('insurance_type'),
                vehicle_usage=data.get('vehicle_usage'),
                estimated_annual_mileage=data.get('estimated_annual_mileage', 10000),
                coverage_start_date=data.get('coverage_start_date'),
                driver_license_years=data.get('driver_license_years', 5),
                no_claims_bonus_years=data.get('no_claims_bonus_years', 3),
                buyer_notes=data.get('buyer_notes', ''),
                buyer_phone=data.get('buyer_phone', ''),
                share_contact_with_partner=data.get('share_contact_with_partner', False),
            )
        except ValidationError as e:
            return Response(
                {'detail': e.messages if hasattr(e, 'messages') else str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        read_serializer = VehicleInsuranceEnquiryBuyerSerializer(enquiry)
        return Response(read_serializer.data, status=status.HTTP_201_CREATED)


class BuyerInsuranceEnquiryDetailView(generics.RetrieveAPIView):
    """Retrieve details of a buyer's insurance enquiry."""
    permission_classes = [permissions.IsAuthenticated, IsNotFIPartnerSession]
    serializer_class = VehicleInsuranceEnquiryBuyerSerializer

    def get_queryset(self):
        return VehicleInsuranceEnquiry.objects.filter(buyer=self.request.user).select_related(
            'listing', 'listing__make', 'assigned_partner'
        )


class BuyerInsuranceEnquiryCancelView(views.APIView):
    """Cancel a buyer's open insurance enquiry."""
    permission_classes = [permissions.IsAuthenticated, IsNotFIPartnerSession]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleInsuranceEnquiry.objects.get(id=pk, buyer=request.user)
        except VehicleInsuranceEnquiry.DoesNotExist:
            return Response({'detail': 'Insurance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = EnquiryCancelSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            cancelled = FinanceInsuranceService.cancel_enquiry(
                enquiry=enquiry,
                actor=request.user,
                reason=serializer.validated_data.get('reason', ''),
            )
        except ValidationError as e:
            return Response(
                {'detail': e.messages if hasattr(e, 'messages') else str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'status': 'cancelled',
                'message': 'Insurance enquiry cancelled successfully.',
                'enquiry': VehicleInsuranceEnquiryBuyerSerializer(cancelled).data,
            },
            status=status.HTTP_200_OK,
        )


# =============================================================================
# Staff & Admin Partner Directory Views
# =============================================================================

class StaffFinanceInsuranceMetricsView(views.APIView):
    """High-level metrics for the Finance & Insurance Control Plane."""
    permission_classes = [
        IsPlatformStaff,
        HasAnyPermission(
            'fi.finance_enquiry.manage',
            'fi.insurance_enquiry.manage',
            'fi.partner.manage',
        ),
    ]

    def get(self, request, *args, **kwargs):
        metrics = FinanceInsuranceService.get_overview_metrics()
        return Response(metrics, status=status.HTTP_200_OK)


class FinanceInsurancePartnerListCreateView(generics.ListCreateAPIView):
    """List or create referral partners (Staff/Admin with F&I partner/dispatch permissions)."""
    serializer_class = FinanceInsurancePartnerSerializer
    pagination_class = StandardResultsSetPagination

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [IsPlatformStaff(), HasAnyPermission('fi.partner.manage', 'fi.referral.dispatch')()]
        return [IsPlatformStaff(), HasPermission('fi.partner.manage')()]

    def get_queryset(self):
        qs = FinanceInsurancePartner.objects.all().order_by('name')

        partner_type = self.request.query_params.get('partner_type')
        if partner_type and partner_type != 'ALL':
            qs = qs.filter(partner_type=partner_type)

        is_active = self.request.query_params.get('is_active')
        if is_active is not None and is_active != '':
            qs = qs.filter(is_active=is_active.lower() == 'true')

        search = self.request.query_params.get('search')
        if search:
            qs = qs.filter(
                Q(name__icontains=search) |
                Q(contact_name__icontains=search) |
                Q(contact_email__icontains=search)
            )

        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user)


class FinanceInsurancePartnerDetailView(generics.RetrieveUpdateDestroyAPIView):
    """Retrieve, update, or soft-delete a partner profile."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]
    serializer_class = FinanceInsurancePartnerSerializer
    queryset = FinanceInsurancePartner.objects.all()


class FinanceInsurancePartnerToggleStatusView(views.APIView):
    """Enable or disable a partner. Disabled partners cannot receive new referrals."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def post(self, request, pk, *args, **kwargs):
        try:
            partner = FinanceInsurancePartner.objects.get(id=pk)
        except FinanceInsurancePartner.DoesNotExist:
            return Response({'detail': 'Partner not found.'}, status=status.HTTP_404_NOT_FOUND)

        is_active = request.data.get('is_active')
        if is_active is None:
            is_active = not partner.is_active
        else:
            is_active = bool(is_active)

        reason = request.data.get('reason', '')

        updated = FinanceInsuranceService.toggle_partner_status(
            partner=partner,
            is_active=is_active,
            actor=request.user,
            reason=reason,
        )

        return Response(
            {
                'status': 'updated',
                'message': f"Partner '{partner.name}' is now {'Active' if updated.is_active else 'Disabled'}.",
                'partner': FinanceInsurancePartnerSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


# =============================================================================
# Staff & Admin Enquiry Assignment & Referral Views
# =============================================================================

class StaffFinanceEnquiryListView(generics.ListAPIView):
    """List all finance enquiries with comprehensive administrative filters."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.finance_enquiry.manage')]
    serializer_class = VehicleFinanceEnquiryStaffSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        activities_prefetch = Prefetch(
            'activities',
            queryset=EnquiryReferralActivity.objects.select_related('actor', 'partner').order_by('-created_at'),
        )
        qs = VehicleFinanceEnquiry.objects.select_related(
            'buyer', 'listing', 'listing__make', 'assigned_partner', 'assigned_by'
        ).prefetch_related(activities_prefetch).order_by('-created_at')

        status_param = self.request.query_params.get('status')
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)

        partner_id = self.request.query_params.get('partner_id')
        if partner_id:
            qs = qs.filter(assigned_partner_id=partner_id)

        search = self.request.query_params.get('search')
        if search:
            qs = qs.filter(
                Q(enquiry_number__icontains=search) |
                Q(buyer__email__icontains=search) |
                Q(listing__title__icontains=search)
            )

        return qs


class StaffFinanceEnquiryDetailView(generics.RetrieveAPIView):
    """Retrieve full details, activity logs, and internal notes of a finance enquiry."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.finance_enquiry.manage')]
    serializer_class = VehicleFinanceEnquiryStaffSerializer
    queryset = VehicleFinanceEnquiry.objects.select_related(
        'buyer', 'listing', 'listing__make', 'assigned_partner', 'assigned_by'
    ).prefetch_related(
        Prefetch(
            'activities',
            queryset=EnquiryReferralActivity.objects.select_related('actor', 'partner').order_by('-created_at'),
        )
    )


class StaffFinanceEnquiryEligiblePartnersView(views.APIView):
    """List active, category/country/product-compatible partners for a finance enquiry."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.finance_enquiry.manage'),
        HasPermission('fi.referral.dispatch'),
    ]

    def get(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleFinanceEnquiry.objects.select_related('listing', 'listing__organisation').get(id=pk)
        except VehicleFinanceEnquiry.DoesNotExist:
            return Response({'detail': 'Finance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        eligible = FinanceInsuranceService.get_eligible_partners_for_enquiry(enquiry)
        return Response(
            {
                'count': len(eligible),
                'country': FinanceInsuranceService.resolve_enquiry_country(enquiry),
                'results': FinanceInsurancePartnerSerializer(eligible, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffFinanceEnquiryAssignView(views.APIView):
    """Assign or reassign an enquiry to a certified partner."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.finance_enquiry.manage'),
        HasPermission('fi.referral.dispatch'),
    ]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleFinanceEnquiry.objects.get(id=pk)
        except VehicleFinanceEnquiry.DoesNotExist:
            return Response({'detail': 'Finance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = EnquiryAssignPartnerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            partner = FinanceInsurancePartner.objects.get(id=serializer.validated_data['partner_id'])
        except FinanceInsurancePartner.DoesNotExist:
            return Response({'detail': 'Selected partner does not exist.'}, status=status.HTTP_404_NOT_FOUND)

        try:
            updated = FinanceInsuranceService.assign_partner(
                enquiry=enquiry,
                partner=partner,
                staff_user=request.user,
                notes=serializer.validated_data.get('notes', ''),
            )
        except ValidationError as e:
            return _format_validation_error_response(e)

        return Response(
            {
                'status': 'assigned',
                'message': f"Enquiry successfully assigned to {partner.name}.",
                'enquiry': VehicleFinanceEnquiryStaffSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffFinanceEnquiryReferView(views.APIView):
    """Dispatch/refer an enquiry to its assigned partner."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.finance_enquiry.manage'),
        HasPermission('fi.referral.dispatch'),
    ]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleFinanceEnquiry.objects.get(id=pk)
        except VehicleFinanceEnquiry.DoesNotExist:
            return Response({'detail': 'Finance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        notes = request.data.get('notes', '')

        try:
            updated = FinanceInsuranceService.refer_to_partner(
                enquiry=enquiry,
                staff_user=request.user,
                notes=notes,
            )
        except ValidationError as e:
            return _format_validation_error_response(e)

        return Response(
            {
                'status': 'referred',
                'message': f"Enquiry referred to partner {updated.assigned_partner.name}.",
                'enquiry': VehicleFinanceEnquiryStaffSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffFinanceEnquiryStatusUpdateView(views.APIView):
    """Update status, record partner decision, or append follow-up notes."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.finance_enquiry.manage'),
        HasPermission('fi.quote.record'),
    ]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleFinanceEnquiry.objects.get(id=pk)
        except VehicleFinanceEnquiry.DoesNotExist:
            return Response({'detail': 'Finance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = EnquiryStatusUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = FinanceInsuranceService.update_enquiry_status(
                enquiry=enquiry,
                new_status=data['new_status'],
                staff_user=request.user,
                partner_quote_details=data.get('partner_quote_details'),
                staff_internal_notes=data.get('staff_internal_notes', ''),
                buyer_visible_remarks=data.get('buyer_visible_remarks', ''),
            )
        except ValidationError as e:
            return Response(
                {'detail': e.messages if hasattr(e, 'messages') else str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'status': 'updated',
                'message': f"Enquiry status updated to {updated.get_status_display()}.",
                'enquiry': VehicleFinanceEnquiryStaffSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


# -----------------------------------------------------------------------------
# Staff Insurance Enquiry Views
# -----------------------------------------------------------------------------

class StaffInsuranceEnquiryListView(generics.ListAPIView):
    """List all insurance enquiries with administrative filters."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.insurance_enquiry.manage')]
    serializer_class = VehicleInsuranceEnquiryStaffSerializer
    pagination_class = StandardResultsSetPagination

    def get_queryset(self):
        activities_prefetch = Prefetch(
            'activities',
            queryset=EnquiryReferralActivity.objects.select_related('actor', 'partner').order_by('-created_at'),
        )
        qs = VehicleInsuranceEnquiry.objects.select_related(
            'buyer', 'listing', 'listing__make', 'assigned_partner', 'assigned_by'
        ).prefetch_related(activities_prefetch).order_by('-created_at')

        status_param = self.request.query_params.get('status')
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)

        partner_id = self.request.query_params.get('partner_id')
        if partner_id:
            qs = qs.filter(assigned_partner_id=partner_id)

        search = self.request.query_params.get('search')
        if search:
            qs = qs.filter(
                Q(enquiry_number__icontains=search) |
                Q(buyer__email__icontains=search) |
                Q(listing__title__icontains=search)
            )

        return qs


class StaffInsuranceEnquiryDetailView(generics.RetrieveAPIView):
    """Retrieve full details, activity logs, and internal notes of an insurance enquiry."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.insurance_enquiry.manage')]
    serializer_class = VehicleInsuranceEnquiryStaffSerializer
    queryset = VehicleInsuranceEnquiry.objects.select_related(
        'buyer', 'listing', 'listing__make', 'assigned_partner', 'assigned_by'
    ).prefetch_related(
        Prefetch(
            'activities',
            queryset=EnquiryReferralActivity.objects.select_related('actor', 'partner').order_by('-created_at'),
        )
    )


class StaffInsuranceEnquiryEligiblePartnersView(views.APIView):
    """List active, category/country/product-compatible partners for an insurance enquiry."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.insurance_enquiry.manage'),
        HasPermission('fi.referral.dispatch'),
    ]

    def get(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleInsuranceEnquiry.objects.select_related('listing', 'listing__organisation').get(id=pk)
        except VehicleInsuranceEnquiry.DoesNotExist:
            return Response({'detail': 'Insurance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        eligible = FinanceInsuranceService.get_eligible_partners_for_enquiry(enquiry)
        return Response(
            {
                'count': len(eligible),
                'country': FinanceInsuranceService.resolve_enquiry_country(enquiry),
                'insurance_type': enquiry.insurance_type,
                'results': FinanceInsurancePartnerSerializer(eligible, many=True).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffInsuranceEnquiryAssignView(views.APIView):
    """Assign or reassign an insurance enquiry to a certified partner."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.insurance_enquiry.manage'),
        HasPermission('fi.referral.dispatch'),
    ]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleInsuranceEnquiry.objects.get(id=pk)
        except VehicleInsuranceEnquiry.DoesNotExist:
            return Response({'detail': 'Insurance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = EnquiryAssignPartnerSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            partner = FinanceInsurancePartner.objects.get(id=serializer.validated_data['partner_id'])
        except FinanceInsurancePartner.DoesNotExist:
            return Response({'detail': 'Selected partner does not exist.'}, status=status.HTTP_404_NOT_FOUND)

        try:
            updated = FinanceInsuranceService.assign_partner(
                enquiry=enquiry,
                partner=partner,
                staff_user=request.user,
                notes=serializer.validated_data.get('notes', ''),
            )
        except ValidationError as e:
            return _format_validation_error_response(e)

        return Response(
            {
                'status': 'assigned',
                'message': f"Insurance enquiry successfully assigned to {partner.name}.",
                'enquiry': VehicleInsuranceEnquiryStaffSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffInsuranceEnquiryReferView(views.APIView):
    """Dispatch/refer an insurance enquiry to its assigned partner."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.insurance_enquiry.manage'),
        HasPermission('fi.referral.dispatch'),
    ]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleInsuranceEnquiry.objects.get(id=pk)
        except VehicleInsuranceEnquiry.DoesNotExist:
            return Response({'detail': 'Insurance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        notes = request.data.get('notes', '')

        try:
            updated = FinanceInsuranceService.refer_to_partner(
                enquiry=enquiry,
                staff_user=request.user,
                notes=notes,
            )
        except ValidationError as e:
            return _format_validation_error_response(e)

        return Response(
            {
                'status': 'referred',
                'message': f"Insurance enquiry referred to partner {updated.assigned_partner.name}.",
                'enquiry': VehicleInsuranceEnquiryStaffSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffInsuranceEnquiryStatusUpdateView(views.APIView):
    """Update status, record partner decision, or append follow-up notes."""
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.insurance_enquiry.manage'),
        HasPermission('fi.quote.record'),
    ]

    def post(self, request, pk, *args, **kwargs):
        try:
            enquiry = VehicleInsuranceEnquiry.objects.get(id=pk)
        except VehicleInsuranceEnquiry.DoesNotExist:
            return Response({'detail': 'Insurance enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = EnquiryStatusUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            updated = FinanceInsuranceService.update_enquiry_status(
                enquiry=enquiry,
                new_status=data['new_status'],
                staff_user=request.user,
                partner_quote_details=data.get('partner_quote_details'),
                staff_internal_notes=data.get('staff_internal_notes', ''),
                buyer_visible_remarks=data.get('buyer_visible_remarks', ''),
            )
        except ValidationError as e:
            return Response(
                {'detail': e.messages if hasattr(e, 'messages') else str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(
            {
                'status': 'updated',
                'message': f"Insurance enquiry status updated to {updated.get_status_display()}.",
                'enquiry': VehicleInsuranceEnquiryStaffSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )

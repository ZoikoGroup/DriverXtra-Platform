"""Views for Phase 4 External Finance & Insurance Partner Portal, Onboarding, and Quote Review."""

from django.core.exceptions import ValidationError
from django.db.models import Q
from rest_framework import generics, permissions, status, views
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from apps.identity.models import User
from apps.identity.throttling import AuthRateThrottle
from apps.marketplace.finance_insurance_serializers import FinanceInsurancePartnerSerializer
from apps.marketplace.finance_insurance_views import _format_validation_error_response
from apps.marketplace.models import (
    FinanceInsurancePartner,
    PartnerApplication,
    PartnerApplicationStatusChoices,
    PartnerInviteToken,
    PartnerQuoteReviewStatusChoices,
    PartnerQuoteSubmission,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
)
from apps.marketplace.partner_portal_serializers import (
    PartnerAcceptInviteSerializer,
    PartnerApplicationCreateSerializer,
    PartnerApplicationSerializer,
    PartnerInviteCreateSerializer,
    PartnerInviteRecordSerializer,
    PartnerPortalProfileSerializer,
    PartnerQuoteCreateSerializer,
    PartnerQuoteSubmissionSerializer,
    PartnerTeamMemberSerializer,
    serialize_partner_enquiry,
)
from apps.marketplace.partner_portal_service import PartnerPortalService
from apps.organisations.models import OrganisationMembership
from common.permissions import (
    HasAnyPermission,
    HasPermission,
    IsApprovedFIPartner,
    IsFIPartnerOrgAdmin,
    IsPlatformStaff,
)


class PartnerPortalPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = 'page_size'
    max_page_size = 100


def _resolve_partner_enquiry(partner: FinanceInsurancePartner, enquiry_type: str, pk):
    norm_type = (enquiry_type or '').strip().upper()
    if norm_type == 'FINANCE':
        return PartnerPortalService.get_partner_finance_queryset(partner).filter(id=pk).first(), 'FINANCE'
    if norm_type == 'INSURANCE':
        return PartnerPortalService.get_partner_insurance_queryset(partner).filter(id=pk).first(), 'INSURANCE'
    return None, None


# =============================================================================
# 1. Public / Applicant Onboarding & Invitation Acceptance
# =============================================================================

class PartnerApplicationListCreateView(views.APIView):
    """Submit a partner onboarding application or inspect the applicant's own submissions."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        apps = PartnerApplication.objects.filter(applicant_user=request.user).select_related(
            'applicant_user', 'reviewed_by', 'created_partner'
        ).order_by('-created_at')
        return Response({'results': PartnerApplicationSerializer(apps, many=True).data}, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = PartnerApplicationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            app = PartnerPortalService.submit_partner_application(
                applicant_user=request.user,
                data=serializer.validated_data,
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response(
            {
                'status': 'submitted',
                'message': 'Partner onboarding application submitted for staff compliance review.',
                'application': PartnerApplicationSerializer(app).data,
            },
            status=status.HTTP_201_CREATED,
        )


class PartnerAcceptInviteView(views.APIView):
    """Accept a cryptographically signed F&I partner invitation token."""
    permission_classes = [permissions.AllowAny]
    throttle_classes = [AuthRateThrottle]

    def post(self, request):
        serializer = PartnerAcceptInviteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        acting_user = request.user if (request.user and request.user.is_authenticated) else None

        try:
            user, partner = PartnerPortalService.accept_partner_invitation(
                raw_token=data['token'],
                new_password=data.get('new_password', ''),
                current_password=data.get('current_password', ''),
                first_name=data.get('first_name', ''),
                last_name=data.get('last_name', ''),
                acting_user=acting_user,
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        return Response(
            {
                'status': 'accepted',
                'message': f"Invitation accepted for partner {partner.name}. You may now sign in to the F&I Partner Portal.",
                'email': user.email,
                'partner_id': str(partner.id),
                'partner_name': partner.name,
            },
            status=status.HTTP_200_OK,
        )


# =============================================================================
# 2. Staff Governance APIs (Partner Applications, Invites, Access & Quote Review)
# =============================================================================

class StaffPartnerApplicationListView(generics.ListAPIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]
    serializer_class = PartnerApplicationSerializer
    pagination_class = PartnerPortalPagination

    def get_queryset(self):
        qs = PartnerApplication.objects.select_related(
            'applicant_user', 'reviewed_by', 'created_partner'
        ).order_by('-created_at')
        status_param = self.request.query_params.get('status')
        if status_param and status_param != 'ALL':
            qs = qs.filter(status=status_param)
        return qs


class StaffPartnerApplicationDetailView(generics.RetrieveAPIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]
    serializer_class = PartnerApplicationSerializer
    queryset = PartnerApplication.objects.select_related('applicant_user', 'reviewed_by', 'created_partner')


class StaffPartnerApplicationApproveView(views.APIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def post(self, request, pk):
        app = PartnerApplication.objects.select_related('applicant_user').filter(id=pk).first()
        if not app:
            return Response({'detail': 'Partner application not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            sla_hours = int(request.data.get('sla_response_hours') or 48)
        except (TypeError, ValueError):
            return Response({'detail': 'Invalid SLA response hours.'}, status=status.HTTP_400_BAD_REQUEST)
        enable_portal = bool(request.data.get('enable_portal', True))
        review_notes = request.data.get('review_notes', '')

        try:
            updated = PartnerPortalService.approve_partner_application(
                application=app,
                staff_user=request.user,
                review_notes=review_notes,
                sla_response_hours=sla_hours,
                enable_portal=enable_portal,
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        payload = {
            'status': 'approved',
            'message': f"Partner application '{updated.company_name}' approved and provisioned.",
            'application': PartnerApplicationSerializer(updated).data,
        }
        if updated.created_partner:
            payload['partner'] = FinanceInsurancePartnerSerializer(updated.created_partner).data
        return Response(payload, status=status.HTTP_200_OK)


class StaffPartnerApplicationRejectView(views.APIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def post(self, request, pk):
        app = PartnerApplication.objects.select_related('applicant_user').filter(id=pk).first()
        if not app:
            return Response({'detail': 'Partner application not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            updated = PartnerPortalService.reject_partner_application(
                application=app,
                staff_user=request.user,
                review_notes=request.data.get('review_notes', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        return Response(
            {
                'status': 'rejected',
                'message': f"Partner application '{updated.company_name}' rejected.",
                'application': PartnerApplicationSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffPartnerInviteListCreateView(views.APIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def get(self, request, pk):
        partner = FinanceInsurancePartner.objects.filter(id=pk).first()
        if not partner:
            return Response({'detail': 'Partner not found.'}, status=status.HTTP_404_NOT_FOUND)
        invites = PartnerInviteToken.objects.filter(partner=partner).select_related('partner', 'invited_by').order_by('-created_at')
        return Response({'results': PartnerInviteRecordSerializer(invites, many=True).data}, status=status.HTTP_200_OK)

    def post(self, request, pk):
        partner = FinanceInsurancePartner.objects.filter(id=pk).first()
        if not partner:
            return Response({'detail': 'Partner not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = PartnerInviteCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        try:
            invite, raw_token = PartnerPortalService.create_partner_invitation(
                partner=partner,
                invited_email=data['invited_email'],
                intended_org_role=data['intended_org_role'],
                actor_user=request.user,
                allow_owner_role=True,
                enable_portal_on_staff_invite=bool(data.get('enable_portal', False)),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        from django.conf import settings
        email_sent = getattr(invite, '_email_sent', True)
        email_error = getattr(invite, '_email_error', '')
        payload = {
            'status': 'invited' if email_sent else 'invited_email_failed',
            'email_sent': email_sent,
            'message': (
                f"Portal invitation emailed to {invite.invited_email}."
                if email_sent
                else f"Invitation record created for {invite.invited_email}, but email delivery failed ({email_error})."
            ),
            'invitation': PartnerInviteRecordSerializer(invite).data,
        }
        if not email_sent:
            payload['email_error'] = email_error
        if getattr(settings, 'DEBUG', False):
            payload['invite_token'] = raw_token
        return Response(payload, status=status.HTTP_201_CREATED)


class StaffPartnerInviteRevokeView(views.APIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def post(self, request, invite_id):
        invite = PartnerInviteToken.objects.select_related('partner').filter(id=invite_id).first()
        if not invite:
            return Response({'detail': 'Invitation not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            revoked = PartnerPortalService.revoke_partner_invitation(invite=invite, actor_user=request.user)
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response(
            {
                'status': 'revoked',
                'message': 'Partner invitation revoked.',
                'invitation': PartnerInviteRecordSerializer(revoked).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffPartnerPortalControlView(views.APIView):
    """Suspend, reactivate, enable/disable portal access for a FinanceInsurancePartner."""
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def post(self, request, pk):
        partner = FinanceInsurancePartner.objects.select_related('organisation').filter(id=pk).first()
        if not partner:
            return Response({'detail': 'Partner not found.'}, status=status.HTTP_404_NOT_FOUND)

        action = (request.data.get('action') or '').strip().lower()
        reason = request.data.get('reason', '')

        try:
            if action == 'suspend':
                updated = PartnerPortalService.set_partner_suspension(
                    partner=partner, suspend=True, actor_user=request.user, reason=reason
                )
            elif action == 'reactivate':
                enable_portal = request.data.get('portal_enabled')
                updated = PartnerPortalService.set_partner_suspension(
                    partner=partner,
                    suspend=False,
                    actor_user=request.user,
                    reason=reason,
                    portal_enabled=bool(enable_portal) if enable_portal is not None else None,
                )
            elif action in ('enable_portal', 'disable_portal'):
                if action == 'enable_portal':
                    PartnerPortalService.ensure_partner_organisation(partner, actor_user=request.user)
                    if not partner.is_active or partner.approval_status != 'APPROVED':
                        raise ValidationError("Partner must be active and approved before enabling portal access.")
                    partner.portal_enabled = True
                else:
                    partner.portal_enabled = False
                partner.save(update_fields=['portal_enabled', 'updated_at'])
                updated = partner
            else:
                return Response(
                    {'detail': "Action must be 'suspend', 'reactivate', 'enable_portal', or 'disable_portal'."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        return Response(
            {
                'status': 'updated',
                'partner': FinanceInsurancePartnerSerializer(updated).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffPartnerMembersListView(views.APIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def get(self, request, pk):
        partner = FinanceInsurancePartner.objects.select_related('organisation').filter(id=pk).first()
        if not partner:
            return Response({'detail': 'Partner not found.'}, status=status.HTTP_404_NOT_FOUND)
        if not partner.organisation_id:
            return Response({'results': []}, status=status.HTTP_200_OK)
        members = OrganisationMembership.objects.filter(
            organisation=partner.organisation, is_active=True
        ).select_related('user').order_by('-joined_at')
        return Response({'results': PartnerTeamMemberSerializer(members, many=True).data}, status=status.HTTP_200_OK)


class StaffPartnerMemberRevokeView(views.APIView):
    permission_classes = [IsPlatformStaff, HasPermission('fi.partner.manage')]

    def post(self, request, pk, user_id):
        partner = FinanceInsurancePartner.objects.select_related('organisation').filter(id=pk).first()
        if not partner:
            return Response({'detail': 'Partner not found.'}, status=status.HTTP_404_NOT_FOUND)
        target_user = User.objects.filter(id=user_id).first()
        if not target_user:
            return Response({'detail': 'Member user not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            PartnerPortalService.revoke_partner_membership(
                partner=partner,
                target_user=target_user,
                actor_user=request.user,
                reason=request.data.get('reason', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response({'status': 'revoked', 'message': 'Partner member access revoked and sessions invalidated.'}, status=status.HTTP_200_OK)


class StaffPartnerQuoteListView(generics.ListAPIView):
    """List submitted partner quotes scoped strictly to the staff user's F&I enquiry permissions."""
    permission_classes = [
        IsPlatformStaff,
        HasAnyPermission('fi.finance_enquiry.manage', 'fi.insurance_enquiry.manage', 'fi.quote.record'),
    ]
    serializer_class = PartnerQuoteSubmissionSerializer
    pagination_class = PartnerPortalPagination

    def get_queryset(self):
        user = self.request.user
        qs = PartnerQuoteSubmission.objects.select_related(
            'partner', 'finance_enquiry', 'insurance_enquiry', 'submitted_by', 'reviewed_by'
        ).order_by('-created_at')

        is_admin = getattr(user, 'is_effective_admin', False)
        can_fin = is_admin or user.has_permission('fi.finance_enquiry.manage')
        can_ins = is_admin or user.has_permission('fi.insurance_enquiry.manage')
        if not (can_fin and can_ins):
            if can_fin:
                qs = qs.filter(finance_enquiry__isnull=False)
            elif can_ins:
                qs = qs.filter(insurance_enquiry__isnull=False)
            else:
                return qs.none()

        review_status = self.request.query_params.get('review_status')
        if review_status and review_status != 'ALL':
            qs = qs.filter(review_status=review_status)

        enquiry_type = self.request.query_params.get('enquiry_type', '').upper()
        if enquiry_type == 'FINANCE':
            qs = qs.filter(finance_enquiry__isnull=False)
        elif enquiry_type == 'INSURANCE':
            qs = qs.filter(insurance_enquiry__isnull=False)

        return qs


class StaffPartnerQuoteDetailView(views.APIView):
    permission_classes = [
        IsPlatformStaff,
        HasAnyPermission('fi.finance_enquiry.manage', 'fi.insurance_enquiry.manage'),
    ]

    def get(self, request, pk):
        quote = PartnerQuoteSubmission.objects.select_related(
            'partner', 'finance_enquiry', 'insurance_enquiry', 'submitted_by', 'reviewed_by'
        ).filter(id=pk).first()
        if not quote:
            return Response({'detail': 'Quote submission not found.'}, status=status.HTTP_404_NOT_FOUND)
        req_perm = 'fi.finance_enquiry.manage' if quote.finance_enquiry_id else 'fi.insurance_enquiry.manage'
        if not (getattr(request.user, 'is_effective_admin', False) or request.user.has_permission(req_perm)):
            return Response({'detail': 'You do not have permission to inspect this quote submission.'}, status=status.HTTP_403_FORBIDDEN)
        return Response(PartnerQuoteSubmissionSerializer(quote).data, status=status.HTTP_200_OK)


class StaffPartnerQuoteApproveView(views.APIView):
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.quote.record'),
        HasAnyPermission('fi.finance_enquiry.manage', 'fi.insurance_enquiry.manage'),
    ]

    def post(self, request, pk):
        quote = PartnerQuoteSubmission.objects.select_related('partner', 'finance_enquiry', 'insurance_enquiry').filter(id=pk).first()
        if not quote:
            return Response({'detail': 'Quote submission not found.'}, status=status.HTTP_404_NOT_FOUND)
        req_perm = 'fi.finance_enquiry.manage' if quote.finance_enquiry_id else 'fi.insurance_enquiry.manage'
        if not (getattr(request.user, 'is_effective_admin', False) or request.user.has_permission(req_perm)):
            return Response({'detail': 'Insufficient enquiry permission to approve this quote.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            approved = PartnerPortalService.approve_quote_submission(
                quote=quote,
                staff_user=request.user,
                review_notes=request.data.get('review_notes', ''),
                buyer_visible_remarks=request.data.get('buyer_visible_remarks', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        return Response(
            {
                'status': 'approved',
                'message': f"Quote v{approved.version} approved and published to buyer.",
                'quote': PartnerQuoteSubmissionSerializer(approved).data,
            },
            status=status.HTTP_200_OK,
        )


class StaffPartnerQuoteRejectView(views.APIView):
    permission_classes = [
        IsPlatformStaff,
        HasPermission('fi.quote.record'),
        HasAnyPermission('fi.finance_enquiry.manage', 'fi.insurance_enquiry.manage'),
    ]

    def post(self, request, pk):
        quote = PartnerQuoteSubmission.objects.select_related('partner', 'finance_enquiry', 'insurance_enquiry').filter(id=pk).first()
        if not quote:
            return Response({'detail': 'Quote submission not found.'}, status=status.HTTP_404_NOT_FOUND)
        req_perm = 'fi.finance_enquiry.manage' if quote.finance_enquiry_id else 'fi.insurance_enquiry.manage'
        if not (getattr(request.user, 'is_effective_admin', False) or request.user.has_permission(req_perm)):
            return Response({'detail': 'Insufficient enquiry permission to reject this quote.'}, status=status.HTTP_403_FORBIDDEN)

        try:
            rejected = PartnerPortalService.reject_quote_submission(
                quote=quote,
                staff_user=request.user,
                review_notes=request.data.get('review_notes', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        return Response(
            {
                'status': 'rejected',
                'message': f"Quote v{rejected.version} rejected.",
                'quote': PartnerQuoteSubmissionSerializer(rejected).data,
            },
            status=status.HTTP_200_OK,
        )


# =============================================================================
# 3. External Partner Portal APIs (Strict ORM Tenant Scoping via IsApprovedFIPartner)
# =============================================================================

class PartnerDashboardView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def get(self, request):
        metrics = PartnerPortalService.get_partner_dashboard_metrics(request.fi_partner)
        metrics['org_role'] = request.fi_partner_org_role
        return Response(metrics, status=status.HTTP_200_OK)


class PartnerEnquiryListView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def get(self, request):
        partner = request.fi_partner
        enquiry_type = (request.query_params.get('enquiry_type') or 'ALL').strip().upper()
        status_param = (request.query_params.get('status') or 'ALL').strip().upper()
        search = (request.query_params.get('search') or '').strip()

        results = []
        if enquiry_type in ('ALL', 'FINANCE'):
            fin_qs = PartnerPortalService.get_partner_finance_queryset(partner)
            if status_param != 'ALL':
                fin_qs = fin_qs.filter(status=status_param)
            if search:
                fin_qs = fin_qs.filter(Q(enquiry_number__icontains=search) | Q(listing__title__icontains=search))
            results.extend(serialize_partner_enquiry(e, partner=partner) for e in fin_qs)

        if enquiry_type in ('ALL', 'INSURANCE'):
            ins_qs = PartnerPortalService.get_partner_insurance_queryset(partner)
            if status_param != 'ALL':
                ins_qs = ins_qs.filter(status=status_param)
            if search:
                ins_qs = ins_qs.filter(Q(enquiry_number__icontains=search) | Q(listing__title__icontains=search))
            results.extend(serialize_partner_enquiry(e, partner=partner) for e in ins_qs)

        results.sort(key=lambda item: item.get('referred_at') or item['created_at'], reverse=True)
        return Response({'count': len(results), 'results': results}, status=status.HTTP_200_OK)


class PartnerEnquiryDetailView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def get(self, request, enquiry_type, pk):
        enquiry, _ = _resolve_partner_enquiry(request.fi_partner, enquiry_type, pk)
        if not enquiry:
            return Response({'detail': 'Referral enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)
        return Response(serialize_partner_enquiry(enquiry, partner=request.fi_partner, include_detail=True), status=status.HTTP_200_OK)


class PartnerEnquiryAcceptView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def post(self, request, enquiry_type, pk):
        enquiry, _ = _resolve_partner_enquiry(request.fi_partner, enquiry_type, pk)
        if not enquiry:
            return Response({'detail': 'Referral enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            updated = PartnerPortalService.partner_accept_referral(
                enquiry=enquiry,
                partner=request.fi_partner,
                actor_user=request.user,
                notes=request.data.get('notes', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response(
            {
                'status': 'accepted',
                'enquiry': serialize_partner_enquiry(updated, partner=request.fi_partner, include_detail=True),
            },
            status=status.HTTP_200_OK,
        )


class PartnerEnquiryDeclineView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def post(self, request, enquiry_type, pk):
        enquiry, _ = _resolve_partner_enquiry(request.fi_partner, enquiry_type, pk)
        if not enquiry:
            return Response({'detail': 'Referral enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            updated = PartnerPortalService.partner_decline_referral(
                enquiry=enquiry,
                partner=request.fi_partner,
                actor_user=request.user,
                reason=request.data.get('reason', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response(
            {
                'status': 'declined',
                'enquiry': serialize_partner_enquiry(updated, partner=request.fi_partner, include_detail=True),
            },
            status=status.HTTP_200_OK,
        )


class PartnerEnquiryStatusUpdateView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def post(self, request, enquiry_type, pk):
        enquiry, _ = _resolve_partner_enquiry(request.fi_partner, enquiry_type, pk)
        if not enquiry:
            return Response({'detail': 'Referral enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            updated = PartnerPortalService.partner_update_status(
                enquiry=enquiry,
                partner=request.fi_partner,
                actor_user=request.user,
                new_status=request.data.get('new_status', 'IN_PROGRESS'),
                notes=request.data.get('notes', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response(
            {
                'status': 'updated',
                'enquiry': serialize_partner_enquiry(updated, partner=request.fi_partner, include_detail=True),
            },
            status=status.HTTP_200_OK,
        )


class PartnerEnquiryQuoteSubmitView(views.APIView):
    permission_classes = [IsApprovedFIPartner]

    def post(self, request, enquiry_type, pk):
        enquiry, norm_type = _resolve_partner_enquiry(request.fi_partner, enquiry_type, pk)
        if not enquiry:
            return Response({'detail': 'Referral enquiry not found.'}, status=status.HTTP_404_NOT_FOUND)

        serializer = PartnerQuoteCreateSerializer(
            data=request.data,
            context={'enquiry_type': norm_type},
        )
        serializer.is_valid(raise_exception=True)

        try:
            quote = PartnerPortalService.submit_partner_quote(
                enquiry=enquiry,
                partner=request.fi_partner,
                actor_user=request.user,
                quote_data=serializer.validated_data,
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        return Response(
            {
                'status': 'pending_review',
                'message': f"Quote v{quote.version} submitted and awaiting staff review before buyer publication.",
                'quote': PartnerQuoteSubmissionSerializer(quote).data,
            },
            status=status.HTTP_201_CREATED,
        )


class PartnerQuoteHistoryView(generics.ListAPIView):
    permission_classes = [IsApprovedFIPartner]
    serializer_class = PartnerQuoteSubmissionSerializer
    pagination_class = PartnerPortalPagination

    def get_queryset(self):
        qs = PartnerQuoteSubmission.objects.filter(partner=self.request.fi_partner).select_related(
            'partner', 'finance_enquiry', 'insurance_enquiry', 'submitted_by', 'reviewed_by'
        ).order_by('-created_at')
        review_status = self.request.query_params.get('review_status')
        if review_status and review_status != 'ALL':
            qs = qs.filter(review_status=review_status)
        return qs


class PartnerProfileView(generics.RetrieveUpdateAPIView):
    serializer_class = PartnerPortalProfileSerializer
    http_method_names = ['get', 'patch', 'head', 'options']

    def get_permissions(self):
        if self.request.method in permissions.SAFE_METHODS:
            return [IsApprovedFIPartner()]
        return [IsFIPartnerOrgAdmin()]

    def get_object(self):
        return self.request.fi_partner


class PartnerTeamView(views.APIView):
    permission_classes = [IsFIPartnerOrgAdmin]

    def get(self, request):
        partner = request.fi_partner
        members = OrganisationMembership.objects.filter(
            organisation=partner.organisation, is_active=True
        ).select_related('user').order_by('-joined_at')
        invites = PartnerInviteToken.objects.filter(partner=partner).select_related('partner', 'invited_by').order_by('-created_at')
        return Response(
            {
                'members': PartnerTeamMemberSerializer(members, many=True).data,
                'invites': PartnerInviteRecordSerializer(invites, many=True).data,
            },
            status=status.HTTP_200_OK,
        )

    def post(self, request):
        serializer = PartnerInviteCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        try:
            invite, raw_token = PartnerPortalService.create_partner_invitation(
                partner=request.fi_partner,
                invited_email=data['invited_email'],
                intended_org_role=data['intended_org_role'],
                actor_user=request.user,
                allow_owner_role=False,
                enable_portal_on_staff_invite=False,
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)

        from django.conf import settings
        email_sent = getattr(invite, '_email_sent', True)
        email_error = getattr(invite, '_email_error', '')
        payload = {
            'status': 'invited' if email_sent else 'invited_email_failed',
            'email_sent': email_sent,
            'message': (
                f"Team invitation emailed to {invite.invited_email}."
                if email_sent
                else f"Team invitation record created for {invite.invited_email}, but email delivery failed ({email_error})."
            ),
            'invitation': PartnerInviteRecordSerializer(invite).data,
        }
        if not email_sent:
            payload['email_error'] = email_error
        if getattr(settings, 'DEBUG', False):
            payload['invite_token'] = raw_token
        return Response(payload, status=status.HTTP_201_CREATED)


class PartnerTeamMemberRevokeView(views.APIView):
    permission_classes = [IsFIPartnerOrgAdmin]

    def post(self, request, user_id):
        partner = request.fi_partner
        # Ensure target user belongs to THIS partner's organisation
        target_membership = OrganisationMembership.objects.filter(
            organisation=partner.organisation,
            user_id=user_id,
            is_active=True,
        ).select_related('user').first()
        if not target_membership:
            return Response({'detail': 'Team member not found in your partner organisation.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            PartnerPortalService.revoke_partner_membership(
                partner=partner,
                target_user=target_membership.user,
                actor_user=request.user,
                reason=request.data.get('reason', ''),
            )
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response({'status': 'revoked', 'message': 'Partner team member removed and sessions revoked.'}, status=status.HTTP_200_OK)


class PartnerTeamInviteRevokeView(views.APIView):
    permission_classes = [IsFIPartnerOrgAdmin]

    def post(self, request, invite_id):
        invite = PartnerInviteToken.objects.select_related('partner').filter(
            id=invite_id, partner=request.fi_partner
        ).first()
        if not invite:
            return Response({'detail': 'Invitation not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            revoked = PartnerPortalService.revoke_partner_invitation(invite=invite, actor_user=request.user)
        except ValidationError as exc:
            return _format_validation_error_response(exc)
        return Response(
            {'status': 'revoked', 'invitation': PartnerInviteRecordSerializer(revoked).data},
            status=status.HTTP_200_OK,
        )

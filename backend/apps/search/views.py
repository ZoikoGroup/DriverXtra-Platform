"""API Views for DX-SRCH-001 Search Hierarchy, Sourcing, Recruitment, Agreements, Referrals & Commissions."""

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import permissions, status, views
from rest_framework.response import Response

from common.permissions import IsMarketplaceAdmin, IsPlatformStaff

from .api_serializers import (
    CommissionLedgerSerializer,
    ConsentReceiptCreateSerializer,
    DiscoveryCandidateContactSerializer,
    DiscoveryCandidateSerializer,
    DiscoveryRunRequestSerializer,
    PartnerAgreementSerializer,
    PartnerOfferIngestSerializer,
    PartnerTransactionEventPayloadSerializer,
    ReferralIntentCreateSerializer,
    SourceAccessPolicySerializer,
    SourcingRequestCreateSerializer,
)
from .cache import bump_search_rights_version, purge_expired_candidates_and_cache
from .commission_service import ConsentAndReferralService, PartnerEventAndCommissionService
from .discovery_service import SourcingOrchestratorService
from .models import (
    CommissionLedger,
    ConsentReceipt,
    DiscoveryCandidate,
    PartnerAgreement,
    PartnerAgreementStatusChoices,
    PartnerOfferRef,
    ReferralAttribution,
    SourceAccessPolicy,
    SourcingRequest,
    SuppressionReasonChoices,
)
from .observability import get_search_observability_snapshot, record_metric
from .partner_service import PartnerAgreementService, PartnerOfferService, PartnerRecruitmentService
from .serializers import SearchQueryRequestSerializer
from .services import execute_internal_search
from .throttling import SearchAnonRateThrottle, SearchUserRateThrottle


class SearchQueryView(views.APIView):
    """POST /api/search/v1/query — Unified internal-first search behind SEARCH_V1_ENABLED."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [SearchAnonRateThrottle, SearchUserRateThrottle]

    def post(self, request):
        if not getattr(settings, 'SEARCH_V1_ENABLED', False):
            return Response(
                {
                    'status': 'error',
                    'code': 'SEARCH_V1_DISABLED',
                    'message': 'Unified search v1 is currently disabled.',
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        serializer = SearchQueryRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        payload = execute_internal_search(
            validated_data=serializer.validated_data,
            user=request.user,
        )
        http_status = status.HTTP_202_ACCEPTED if payload.get('stage') == 'EXTERNAL_PENDING' else status.HTTP_200_OK
        return Response(payload, status=http_status)


class SourcingRequestCreateView(views.APIView):
    """POST /api/search/v1/sourcing-requests — Idempotent async sourcing request."""

    permission_classes = [permissions.AllowAny]
    throttle_classes = [SearchAnonRateThrottle, SearchUserRateThrottle]

    def post(self, request):
        if not getattr(settings, 'SEARCH_V1_ENABLED', False):
            return Response(
                {'status': 'error', 'code': 'SEARCH_V1_DISABLED', 'message': 'Search v1 is disabled.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        serializer = SourcingRequestCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        try:
            anon_ref = str(
                request.headers.get('X-Sourcing-Token')
                or (request.data.get('anonymous_ref') if isinstance(request.data, dict) else '')
                or ''
            ).strip()
            sr = SourcingOrchestratorService.create_sourcing_request(
                user=request.user,
                anonymous_ref=anon_ref,
                search_id=d.get('search_id', ''),
                query=d['query'],
                category=d.get('category', 'ALL'),
                market_country=d.get('market_id', ''),
                location_scope=d.get('location_scope') or {},
                filters=d.get('filters') or {},
                customer_consent_external_sourcing=d.get('customer_consent_external_sourcing', False),
                idempotency_key=d.get('idempotency_key', ''),
            )
        except DjangoValidationError as exc:
            return Response({'detail': exc.message if hasattr(exc, 'message') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)

        resp_status = status.HTTP_202_ACCEPTED if sr.status == 'EXTERNAL_PENDING' else status.HTTP_200_OK
        return Response(
            SourcingOrchestratorService.get_customer_safe_status(
                sr,
                access_token=getattr(sr, '_plain_access_token', None),
            ),
            status=resp_status,
        )


class SourcingRequestDetailView(views.APIView):
    """GET /api/search/v1/sourcing-requests/<request_id>/ — Customer-safe redacted progress."""

    permission_classes = [permissions.AllowAny]

    def get(self, request, request_id):
        sr = SourcingRequest.objects.filter(request_id=request_id).first()
        if not sr:
            return Response({'detail': 'Sourcing request not found.'}, status=status.HTTP_404_NOT_FOUND)
        token = str(
            request.headers.get('X-Sourcing-Token')
            or request.query_params.get('access_token')
            or ''
        ).strip()
        if not SourcingOrchestratorService.verify_sourcing_access(sr, user=request.user, access_token=token):
            return Response({'detail': 'Not authorized to view this sourcing request.'}, status=status.HTTP_403_FORBIDDEN)
        return Response(SourcingOrchestratorService.get_customer_safe_status(sr), status=status.HTTP_200_OK)


class SourcingRequestOptOutView(views.APIView):
    """POST /api/search/v1/sourcing-requests/<request_id>/opt-out/ (OPS-04)."""

    permission_classes = [permissions.AllowAny]

    def post(self, request, request_id):
        sr = SourcingRequest.objects.filter(request_id=request_id).first()
        if not sr:
            return Response({'detail': 'Sourcing request not found.'}, status=status.HTTP_404_NOT_FOUND)
        token = str(
            request.headers.get('X-Sourcing-Token')
            or request.query_params.get('access_token')
            or (request.data.get('access_token') if isinstance(request.data, dict) else '')
            or ''
        ).strip()
        if not SourcingOrchestratorService.verify_sourcing_access(sr, user=request.user, access_token=token):
            return Response({'detail': 'Not authorized.'}, status=status.HTTP_403_FORBIDDEN)
        updated = SourcingOrchestratorService.opt_out_sourcing_request(sr, actor=request.user)
        return Response(SourcingOrchestratorService.get_customer_safe_status(updated), status=status.HTTP_200_OK)


class DiscoveryRunInternalView(views.APIView):
    """POST /api/search/v1/discovery-runs — Internal staff/service policy-checked discovery job."""

    permission_classes = [IsPlatformStaff]

    def post(self, request):
        serializer = DiscoveryRunRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        sr = SourcingRequest.objects.filter(request_id=d['sourcing_request_id']).first()
        if not sr:
            return Response({'detail': 'Sourcing request not found.'}, status=status.HTTP_404_NOT_FOUND)
        res = SourcingOrchestratorService.execute_discovery_run(
            sourcing_request=sr,
            candidate_targets=d['targets'],
            actor=request.user,
        )
        return Response(
            {
                'status': res['status'],
                'reason': res.get('reason'),
                'sourcing_request_status': res.get('sourcing_request_status'),
                'candidates_created': [c.candidate_id for c in res.get('created_candidates', [])],
                'denied': res.get('denied', []),
                'degraded_sources': res.get('degraded_sources', []),
            },
            status=status.HTTP_200_OK,
        )


class SourceAccessPolicyListCreateView(views.APIView):
    permission_classes = [IsPlatformStaff]

    def get(self, request):
        qs = SourceAccessPolicy.objects.all().order_by('host')
        return Response(SourceAccessPolicySerializer(qs, many=True).data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = SourceAccessPolicySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            policy = serializer.save(approved_by=request.user if serializer.validated_data.get('is_active') else None)
        except DjangoValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(SourceAccessPolicySerializer(policy).data, status=status.HTTP_201_CREATED)


class SourceAccessPolicyKillSwitchView(views.APIView):
    """POST /api/search/v1/source-policies/<id>/kill-switch/ — Immediate source kill switch & cache purge (OPS-03)."""

    permission_classes = [IsPlatformStaff]

    def post(self, request, id):
        policy = SourceAccessPolicy.objects.filter(id=id).first()
        if not policy:
            return Response({'detail': 'SourceAccessPolicy not found.'}, status=status.HTTP_404_NOT_FOUND)
        engage = bool(request.data.get('engage', True))
        policy.kill_switch_engaged = engage
        policy.save()
        if engage:
            record_metric('rights_revocations')
        rights_ver = bump_search_rights_version()
        return Response(
            {'host': policy.host, 'kill_switch_engaged': policy.kill_switch_engaged, 'rights_version': rights_ver},
            status=status.HTTP_200_OK,
        )


class DiscoveryCandidateListView(views.APIView):
    """GET /api/partners/v1/discovery-candidates — Internal recruitment queue (no customer PII)."""

    permission_classes = [IsPlatformStaff]

    def get(self, request):
        qs = DiscoveryCandidate.objects.select_related('source_policy').order_by('-created_at')
        st = request.query_params.get('status')
        if st:
            qs = qs.filter(status=st.strip().upper())
        return Response(DiscoveryCandidateSerializer(qs[:100], many=True).data, status=status.HTTP_200_OK)


class DiscoveryCandidateQualifyView(views.APIView):
    permission_classes = [IsPlatformStaff]

    def post(self, request, id):
        cand = DiscoveryCandidate.objects.select_related('source_policy').filter(id=id).first()
        if not cand:
            return Response({'detail': 'DiscoveryCandidate not found.'}, status=status.HTTP_404_NOT_FOUND)
        approve = bool(request.data.get('approve', True))
        reason = str(request.data.get('reason', ''))
        try:
            updated = PartnerRecruitmentService.qualify_candidate(cand, actor=request.user, approve=approve, reason=reason)
        except DjangoValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(DiscoveryCandidateSerializer(updated).data, status=status.HTTP_200_OK)


class DiscoveryCandidateContactView(views.APIView):
    """POST /api/partners/v1/discovery-candidates/<id>/contact — Human-approved compliance-gated B2B outreach."""

    permission_classes = [IsPlatformStaff]

    def post(self, request, id):
        cand = DiscoveryCandidate.objects.select_related('source_policy').filter(id=id).first()
        if not cand:
            return Response({'detail': 'DiscoveryCandidate not found.'}, status=status.HTTP_404_NOT_FOUND)
        serializer = DiscoveryCandidateContactSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        try:
            attempt = PartnerRecruitmentService.authorize_and_contact_candidate(
                cand,
                actor=request.user,
                **d,
            )
        except DjangoValidationError as exc:
            return Response({'detail': exc.message if hasattr(exc, 'message') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(
            {
                'attempt_id': str(attempt.id),
                'candidate_id': cand.candidate_id,
                'status': attempt.status,
                'blocked_reason': attempt.blocked_reason or None,
            },
            status=status.HTTP_200_OK,
        )


class DiscoveryCandidateSuppressView(views.APIView):
    permission_classes = [IsPlatformStaff]

    def post(self, request, id):
        cand = DiscoveryCandidate.objects.filter(id=id).first()
        if not cand:
            return Response({'detail': 'DiscoveryCandidate not found.'}, status=status.HTTP_404_NOT_FOUND)
        entry = PartnerRecruitmentService.suppress(
            canonical_domain=cand.canonical_domain,
            reason=str(request.data.get('reason', SuppressionReasonChoices.OPT_OUT)).upper(),
            channel=str(request.data.get('channel', 'ALL')).upper(),
            candidate=cand,
            actor=request.user,
            notes=str(request.data.get('notes', '')),
        )
        return Response({'suppression_id': str(entry.id), 'status': cand.status}, status=status.HTTP_200_OK)


class PartnerAgreementListCreateView(views.APIView):
    permission_classes = [IsPlatformStaff]

    def get(self, request):
        qs = PartnerAgreement.objects.select_related('organisation').order_by('-created_at')
        return Response(PartnerAgreementSerializer(qs[:100], many=True).data, status=status.HTTP_200_OK)

    def post(self, request):
        serializer = PartnerAgreementSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            agreement = serializer.save()
        except DjangoValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PartnerAgreementSerializer(agreement).data, status=status.HTTP_201_CREATED)


class PartnerAgreementTransitionView(views.APIView):
    """POST /api/partners/v1/agreements/<id>/activate (or /transition/) — Enforces strict §09/CountryGate checks."""

    permission_classes = [IsMarketplaceAdmin]
    default_target_status: str = PartnerAgreementStatusChoices.ACTIVE

    def post(self, request, id):
        agreement = PartnerAgreement.objects.select_related('organisation').filter(id=id).first()
        if not agreement:
            return Response({'detail': 'PartnerAgreement not found.'}, status=status.HTTP_404_NOT_FOUND)
        to_status = str(request.data.get('to_status') or self.default_target_status).strip().upper()
        try:
            updated = PartnerAgreementService.transition(
                agreement,
                to_status,
                actor=request.user,
                signed_reference=str(request.data.get('signed_reference', '')),
                suspension_reason=str(request.data.get('suspension_reason', '')),
                kyb_verified=request.data.get('kyb_verified'),
            )
        except DjangoValidationError as exc:
            return Response({'detail': exc.message if hasattr(exc, 'message') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(PartnerAgreementSerializer(updated).data, status=status.HTTP_200_OK)


class PartnerOfferIngestView(views.APIView):
    permission_classes = [IsPlatformStaff]

    def post(self, request):
        serializer = PartnerOfferIngestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = dict(serializer.validated_data)
        agreement_id = d.pop('partner_agreement_id')
        agreement = PartnerAgreement.objects.select_related('organisation', 'source_policy').filter(id=agreement_id).first()
        if not agreement:
            return Response({'detail': 'PartnerAgreement not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            offer = PartnerOfferService.ingest_offer(agreement=agreement, offer_data=d, actor=request.user, publish=True)
        except DjangoValidationError as exc:
            return Response({'detail': exc.message if hasattr(exc, 'message') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'offer_id': str(offer.id), 'status': offer.status, 'display_fields': offer.display_fields}, status=status.HTTP_201_CREATED)


class PartnerOfferWithdrawView(views.APIView):
    permission_classes = [IsPlatformStaff]

    def post(self, request, id):
        offer = PartnerOfferRef.objects.filter(id=id).first()
        if not offer:
            return Response({'detail': 'PartnerOfferRef not found.'}, status=status.HTTP_404_NOT_FOUND)
        updated = PartnerOfferService.withdraw_offer(offer, actor=request.user, reason=str(request.data.get('reason', 'Withdrawn')))
        return Response({'offer_id': str(updated.id), 'status': updated.status}, status=status.HTTP_200_OK)


class ConsentReceiptCreateView(views.APIView):
    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = ConsentReceiptCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        sr = SourcingRequest.objects.filter(request_id=d['sourcing_request_id']).first() if d.get('sourcing_request_id') else None
        try:
            anon_consent_ref = str(
                request.headers.get('X-Consent-Token')
                or (request.data.get('anonymous_ref') if isinstance(request.data, dict) else '')
                or ''
            ).strip()
            receipt = ConsentAndReferralService.record_consent_receipt(
                user=request.user,
                anonymous_ref=anon_consent_ref,
                sourcing_request=sr,
                named_recipient_type=d['named_recipient_type'],
                named_recipient_id=d['named_recipient_id'],
                named_recipient_name=d['named_recipient_name'],
                information_categories=d['information_categories'],
                purpose=d['purpose'],
                commercial_relationship=d['commercial_relationship'],
                policy_version=d['policy_version'],
                granted=d['granted'],
            )
        except DjangoValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        resp_body = {'consent_receipt_id': str(receipt.id), 'granted': receipt.granted, 'receipt_hash': receipt.receipt_hash}
        plain_anon_tok = getattr(receipt, '_plain_anonymous_token', None)
        if plain_anon_tok:
            resp_body['anonymous_token'] = plain_anon_tok
        return Response(resp_body, status=status.HTTP_201_CREATED)


class ConsentReceiptWithdrawView(views.APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, id):
        receipt = ConsentReceipt.objects.filter(id=id).first()
        if not receipt:
            return Response({'detail': 'ConsentReceipt not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            updated = ConsentAndReferralService.withdraw_consent(receipt, actor=request.user, reason=str(request.data.get('reason', '')))
        except DjangoValidationError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_403_FORBIDDEN)
        return Response({'consent_receipt_id': str(updated.id), 'granted': updated.granted, 'withdrawn_at': updated.withdrawn_at}, status=status.HTTP_200_OK)


class ReferralIntentCreateView(views.APIView):
    """POST /api/referrals/v1/intents — Signed consented referral creation."""

    permission_classes = [permissions.AllowAny]

    def post(self, request):
        serializer = ReferralIntentCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        agreement = PartnerAgreement.objects.select_related('organisation').filter(id=d['partner_agreement_id']).first()
        if not agreement:
            return Response({'detail': 'PartnerAgreement not found.'}, status=status.HTTP_404_NOT_FOUND)
        offer = PartnerOfferRef.objects.filter(id=d['partner_offer_id']).first() if d.get('partner_offer_id') else None
        consent = ConsentReceipt.objects.filter(id=d['consent_receipt_id']).first() if d.get('consent_receipt_id') else None
        anon_consent_ref = str(
            request.headers.get('X-Consent-Token')
            or (request.data.get('anonymous_ref') if isinstance(request.data, dict) else '')
            or ''
        ).strip()
        try:
            att = ConsentAndReferralService.create_referral_intent(
                partner_agreement=agreement,
                transaction_mode=d['transaction_mode'],
                market_country=d['market_country'],
                user=request.user,
                anonymous_ref=anon_consent_ref,
                search_id=d.get('search_id', ''),
                partner_offer=offer,
                consent_receipt=consent,
                lead_payload_summary=d.get('lead_payload_summary') or {},
                click_fingerprint=d.get('click_fingerprint', ''),
            )
        except DjangoValidationError as exc:
            msg = exc.message if hasattr(exc, 'message') else str(exc)
            lower_msg = msg.lower()
            err_status = (
                status.HTTP_403_FORBIDDEN
                if ('ownership' in lower_msg or 'different user' in lower_msg or 'consent token' in lower_msg)
                else status.HTTP_400_BAD_REQUEST
            )
            return Response({'detail': msg}, status=err_status)
        return Response(
            {
                'attribution_id': att.attribution_id,
                'hmac_signature': att.hmac_signature,
                'transaction_mode': att.transaction_mode,
                'lead_delivery_status': att.lead_delivery_status,
                'expires_at': att.expires_at,
            },
            status=status.HTTP_201_CREATED,
        )


class PartnerTransactionEventWebhookView(views.APIView):
    """POST /api/commerce/v1/partner-events — Authenticated HMAC-signed idempotent partner callback."""

    permission_classes = [permissions.AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = PartnerTransactionEventPayloadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        d = serializer.validated_data
        agreement = PartnerAgreement.objects.filter(id=d['partner_agreement_id']).first()
        if not agreement:
            return Response({'detail': 'PartnerAgreement not found.'}, status=status.HTTP_404_NOT_FOUND)
        sig = request.headers.get('X-DriverXtra-Signature', '') or request.META.get('HTTP_X_DRIVERXTRA_SIGNATURE', '')
        try:
            res = PartnerEventAndCommissionService.process_partner_event(
                agreement=agreement,
                raw_body=request.body,
                provided_signature=sig,
                payload=d,
            )
        except DjangoValidationError as exc:
            msg = exc.message if hasattr(exc, 'message') else str(exc)
            code = status.HTTP_401_UNAUTHORIZED if 'signature' in msg.lower() else status.HTTP_400_BAD_REQUEST
            return Response({'detail': msg}, status=code)

        ledger = res['ledger']
        return Response(
            {
                'idempotent_replay': res['idempotent_replay'],
                'event_id': res['event'].event_id,
                'ledger': CommissionLedgerSerializer(ledger).data if ledger else None,
            },
            status=status.HTTP_200_OK,
        )


class CommissionLedgerDetailView(views.APIView):
    """GET /api/finance/v1/commissions/<ledger_entry_id>/ — Finance ops / partner org authorized audit view."""

    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, ledger_entry_id):
        entry = CommissionLedger.objects.select_related('attribution', 'partner_agreement', 'partner_agreement__organisation').filter(
            ledger_entry_id=ledger_entry_id
        ).first()
        if not entry:
            return Response({'detail': 'CommissionLedger entry not found.'}, status=status.HTTP_404_NOT_FOUND)

        is_staff_or_admin = getattr(request.user, 'is_platform_staff', False) or getattr(request.user, 'is_effective_admin', False)
        if not is_staff_or_admin:
            is_partner_member = entry.partner_agreement.organisation.memberships.filter(
                user=request.user,
                is_active=True,
                role__in=('OWNER', 'ADMIN'),
            ).exists()
            if not is_partner_member:
                return Response({'detail': 'Not authorized to inspect this commission ledger entry.'}, status=status.HTTP_403_FORBIDDEN)

        return Response(CommissionLedgerSerializer(entry).data, status=status.HTTP_200_OK)


class CommissionLedgerTransitionView(views.APIView):
    permission_classes = [IsMarketplaceAdmin]

    def post(self, request, ledger_entry_id):
        entry = CommissionLedger.objects.filter(ledger_entry_id=ledger_entry_id).first()
        if not entry:
            return Response({'detail': 'CommissionLedger entry not found.'}, status=status.HTTP_404_NOT_FOUND)
        to_status = str(request.data.get('to_status', '')).strip().upper()
        try:
            updated = PartnerEventAndCommissionService.transition_ledger_status(
                entry,
                to_status=to_status,
                actor=request.user,
                psp_settlement_ref=str(request.data.get('psp_settlement_ref', '')),
                reason=str(request.data.get('reason', '')),
            )
        except DjangoValidationError as exc:
            return Response({'detail': exc.message if hasattr(exc, 'message') else str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(CommissionLedgerSerializer(updated).data, status=status.HTTP_200_OK)


class SearchObservabilityView(views.APIView):
    """GET /api/search/v1/observability/ — Internal operations metrics & purge maintenance."""

    permission_classes = [IsPlatformStaff]

    def get(self, request):
        return Response(get_search_observability_snapshot(), status=status.HTTP_200_OK)

    def post(self, request):
        return Response(purge_expired_candidates_and_cache(), status=status.HTTP_200_OK)


class SearchContractSchemaView(views.APIView):
    """GET /api/search/v1/schema/ — EV-02 machine-readable OpenAPI 3.1.1+ summary for DX-SRCH-001."""

    permission_classes = [permissions.AllowAny]

    def get(self, request):
        return Response(
            {
                'openapi': '3.1.1',
                'info': {'title': 'DriverXtra DX-SRCH-001 Unified Search & Partner Assurance API', 'version': '1.0.0'},
                'paths': {
                    '/api/search/v1/query': {'post': {'summary': 'H0->H1->H2->H3 internal-first search'}},
                    '/api/search/v1/sourcing-requests': {'post': {'summary': 'Create async sourcing request'}},
                    '/api/search/v1/sourcing-requests/{id}/': {'get': {'summary': 'Customer-safe sourcing status'}},
                    '/api/search/v1/discovery-runs': {'post': {'summary': 'Internal policy-bound discovery run'}},
                    '/api/partners/v1/discovery-candidates': {'get': {'summary': 'Internal candidate recruitment list'}},
                    '/api/partners/v1/discovery-candidates/{id}/contact': {'post': {'summary': 'Human-approved B2B contact'}},
                    '/api/partners/v1/agreements/{id}/activate': {'post': {'summary': 'CountryGate & KYB verified activation'}},
                    '/api/referrals/v1/intents': {'post': {'summary': 'Consented signed referral creation'}},
                    '/api/commerce/v1/partner-events': {'post': {'summary': 'Signed S2S partner transaction callback'}},
                    '/api/finance/v1/commissions/{id}/': {'get': {'summary': 'Commission ledger audit view'}},
                },
            },
            status=status.HTTP_200_OK,
        )

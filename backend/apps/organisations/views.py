from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied, NotFound
from django.shortcuts import get_object_or_404
from .models import Organisation, OrganisationMembership, OrganisationRoleChoices, OrganisationTypeChoices
from .serializers import (
    OrganisationSerializer,
    OrganisationMemberSerializer,
    AddMemberSerializer,
)
from apps.identity.models import User
from common.permissions import IsOrganisationMember, IsOrganisationAdminOrOwner
from platform_core.audit.writer import record_audit_entry


class OrganisationListCreateView(generics.ListCreateAPIView):
    """List organisations the current user belongs to, or create a new organisation.

    GET /api/v1/organisations/
    POST /api/v1/organisations/
    """
    permission_classes = [IsAuthenticated]
    serializer_class = OrganisationSerializer

    def get_queryset(self):
        user = self.request.user
        # Platform admins and verification staff (seller.verify) can view all active organisations
        if getattr(user, 'is_effective_admin', False) or (
            hasattr(user, 'has_permission') and user.has_permission('seller.verify')
        ):
            return Organisation.objects.filter(is_active=True)
        # Other users only see organisations they belong to
        return Organisation.objects.filter(
            memberships__user=user,
            memberships__is_active=True,
            is_active=True,
        ).distinct()


class OrganisationDetailView(generics.RetrieveUpdateAPIView):
    """Retrieve organisation details or update organisation settings.

    GET /api/v1/organisations/{id}/
    PATCH /api/v1/organisations/{id}/
    """
    permission_classes = [IsAuthenticated, IsOrganisationMember]
    serializer_class = OrganisationSerializer
    queryset = Organisation.objects.filter(is_active=True)
    lookup_field = 'id'

    def check_object_permissions(self, request, obj):
        super().check_object_permissions(request, obj)
        # Updating requires OWNER or ADMIN role, and partner orgs are staff-governed
        if request.method in ('PATCH', 'PUT'):
            is_admin = bool(getattr(request.user, 'is_effective_admin', False))
            if obj.type == OrganisationTypeChoices.FI_PARTNER and not is_admin:
                raise PermissionDenied(
                    "External F&I Partner organisations cannot be modified via generic organisation endpoints."
                )
            role = obj.get_member_role(request.user)
            if not (is_admin or role in ('OWNER', 'ADMIN')):
                raise PermissionDenied("Only organisation OWNER or ADMIN can modify organisation settings.")


class OrganisationMemberListCreateView(generics.GenericAPIView):
    """List members or add a new member to the organisation.

    GET /api/v1/organisations/{id}/members/
    POST /api/v1/organisations/{id}/members/
    """
    permission_classes = [IsAuthenticated]

    def get_organisation(self, org_id):
        try:
            return Organisation.objects.get(id=org_id, is_active=True)
        except (Organisation.DoesNotExist, ValueError):
            raise NotFound("Organisation not found.")

    def get(self, request, id):
        organisation = self.get_organisation(id)
        # Must be member or effective platform admin to view membership list
        is_admin = bool(getattr(request.user, 'is_effective_admin', False))
        if not (is_admin or organisation.is_member(request.user)):
            raise PermissionDenied("You do not have permission to view members of this organisation.")

        memberships = organisation.memberships.filter(is_active=True).select_related('user')
        serializer = OrganisationMemberSerializer(memberships, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def post(self, request, id):
        organisation = self.get_organisation(id)
        user_role = organisation.get_member_role(request.user)

        is_admin = bool(getattr(request.user, 'is_effective_admin', False))
        if organisation.type == OrganisationTypeChoices.FI_PARTNER and not is_admin:
            raise PermissionDenied(
                "Partner team memberships must be managed through the validated F&I Partner Portal invitation workflow."
            )

        # Enforce organisation-scoped permission: only OWNER or ADMIN can invite/add members
        if not (is_admin or user_role in ('OWNER', 'ADMIN')):
            raise PermissionDenied("Only organisation OWNER or ADMIN can add or invite members.")

        serializer = AddMemberSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        target_email = serializer.validated_data['email']
        role_to_assign = serializer.validated_data['role']
        target_user = User.objects.get(email=target_email)

        if organisation.type == 'FI_PARTNER' and not target_user.has_role('FI_PARTNER'):
            raise PermissionDenied(
                "Users cannot be added directly to an F&I Partner organisation without the FI_PARTNER role."
            )

        corr_id = getattr(request, 'correlation_id', '')
        membership = organisation.add_member(
            user=target_user,
            role=role_to_assign,
            actor_id=request.user.id,
        )
        record_audit_entry(
            event_type="org.member.added",
            action="org:member.add",
            resource_type="OrganisationMembership",
            resource_id=str(membership.id),
            actor_id=request.user.id,
            operating_org_id=organisation.id,
            correlation_id=corr_id,
            metadata={
                "organisation_id": str(organisation.id),
                "target_user_id": str(target_user.id),
                "target_email": target_email,
                "role": role_to_assign,
            },
        )
        response_serializer = OrganisationMemberSerializer(membership)

        return Response(
            {
                "status": "success",
                "message": f"User {target_email} added to organisation as {role_to_assign}.",
                "member": response_serializer.data,
            },
            status=status.HTTP_201_CREATED,
        )

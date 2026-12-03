from rest_framework import permissions


def _is_effective_admin(user) -> bool:
    if not (user and user.is_authenticated):
        return False
    if hasattr(user, 'is_effective_admin'):
        return bool(user.is_effective_admin)
    return bool(user.is_superuser or user.has_role('ADMIN') or user.has_role('MARKETPLACE_ADMIN'))


class IsMarketplaceAdmin(permissions.BasePermission):
    """Allows access only to Marketplace Administrators or Superusers operating in ADMIN context."""

    def has_permission(self, request, view):
        return _is_effective_admin(request.user)


class IsPlatformStaff(permissions.BasePermission):
    """Allows access to Platform Staff, Operations, and Marketplace Admins in staff/admin context."""

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        token_role = getattr(user, '_token_active_role', None)
        if token_role is not None:
            if token_role == 'ADMIN':
                return _is_effective_admin(user)
            if token_role == 'STAFF':
                return bool(user.is_staff or user.has_role('STAFF') or user.has_role('OPERATIONS'))
            return False
        return (
            user.is_staff
            or user.is_superuser
            or user.has_role('STAFF')
            or user.has_role('OPERATIONS')
            or user.has_role('ADMIN')
            or user.has_role('MARKETPLACE_ADMIN')
        )


class IsOrganisationMember(permissions.BasePermission):
    """Allows access to users who are active members of the target organisation,

    or to platform administrators.
    """

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not (user and user.is_authenticated):
            return False

        # Platform admins bypass organisation membership check
        if _is_effective_admin(user):
            return True

        # Check membership on organisation model
        if hasattr(obj, 'is_member'):
            return obj.is_member(user)
        # If object is membership itself
        if hasattr(obj, 'organisation'):
            return obj.organisation.is_member(user)

        return False


class IsOrganisationAdminOrOwner(permissions.BasePermission):
    """Allows management actions only to Organisation OWNER or ADMIN,

    or to platform administrators.
    """

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not (user and user.is_authenticated):
            return False

        # Platform admins bypass
        if _is_effective_admin(user):
            return True

        # Resolve organisation instance
        organisation = obj if hasattr(obj, 'get_member_role') else getattr(obj, 'organisation', None)
        if not organisation:
            return False

        role = organisation.get_member_role(user)
        return role in ('OWNER', 'ADMIN')


def HasPermission(permission_code: str):
    """DRF permission class factory requiring the user to hold the specified permission code.

    Platform administrators (ADMIN / Superuser) operating in ADMIN context bypass all checks.
    """
    class _HasPermission(permissions.BasePermission):
        message = f"You do not have the required '{permission_code}' permission."

        def has_permission(self, request, view):
            user = request.user
            if not (user and user.is_authenticated):
                return False
            if _is_effective_admin(user):
                return True
            if hasattr(user, 'has_permission'):
                return user.has_permission(permission_code)
            return False

    return _HasPermission


def HasAnyPermission(*permission_codes: str):
    """DRF permission class factory requiring the user to hold at least one of the specified permission codes.

    Platform administrators (ADMIN / Superuser) operating in ADMIN context bypass all checks.
    """
    class _HasAnyPermission(permissions.BasePermission):
        message = f"You do not have any of the required permissions: {', '.join(permission_codes)}."

        def has_permission(self, request, view):
            user = request.user
            if not (user and user.is_authenticated):
                return False
            if _is_effective_admin(user):
                return True
            if hasattr(user, 'has_permission'):
                return any(user.has_permission(code) for code in permission_codes)
            return False

    return _HasAnyPermission


def resolve_active_partner_context(user, partner_id: str | None = None):
    """Resolve the active approved F&I partner and org membership for an FI_PARTNER user."""
    if not (user and user.is_authenticated):
        return None, None
    if not user.has_role('FI_PARTNER'):
        return None, None

    token_role = getattr(user, '_token_active_role', None)
    if token_role is not None and token_role != 'FI_PARTNER':
        return None, None

    from apps.identity.authentication import is_account_usable
    if not is_account_usable(user):
        return None, None

    from apps.organisations.models import OrganisationMembership, OrganisationTypeChoices
    from apps.marketplace.models import FinanceInsurancePartner, PartnerApprovalStatusChoices

    memberships_qs = (
        OrganisationMembership.objects.select_related('organisation')
        .filter(
            user=user,
            is_active=True,
            organisation__is_active=True,
            organisation__type=OrganisationTypeChoices.FI_PARTNER,
        )
        .order_by('-joined_at')
    )

    for membership in memberships_qs:
        partner_qs = FinanceInsurancePartner.objects.select_related('organisation').filter(
            organisation=membership.organisation,
            is_active=True,
            approval_status=PartnerApprovalStatusChoices.APPROVED,
            portal_enabled=True,
        )
        if partner_id:
            partner_qs = partner_qs.filter(id=partner_id)
        partner = partner_qs.first()
        if partner is not None:
            return partner, membership

    return None, None


class IsApprovedFIPartner(permissions.BasePermission):
    """Allows access strictly to active, staff-approved, portal-enabled FI_PARTNER accounts."""

    message = "Approved Finance & Insurance partner portal access is required."

    def has_permission(self, request, view):
        requested_partner_id = request.headers.get('X-Partner-ID', '').strip() or None
        partner, membership = resolve_active_partner_context(
            request.user,
            partner_id=requested_partner_id,
        )
        if partner is None or membership is None:
            return False
        request.fi_partner = partner
        request.fi_organisation = partner.organisation
        request.fi_partner_membership = membership
        request.fi_partner_org_role = membership.role
        return True


class IsFIPartnerOrgAdmin(IsApprovedFIPartner):
    """Requires OWNER or ADMIN organisation membership inside an approved FI_PARTNER."""

    message = "Partner organisation OWNER or ADMIN privileges are required."

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        return getattr(request, 'fi_partner_org_role', None) in ('OWNER', 'ADMIN')


class IsNotFIPartnerSession(permissions.BasePermission):
    """Blocks active FI_PARTNER portal sessions and partner-only accounts from buyer-facing F&I routes."""

    message = "External F&I Partner accounts cannot access buyer enquiry workflows in partner mode."

    def has_permission(self, request, view):
        from apps.identity.models import RoleChoices

        user = getattr(request, 'user', None)
        if not user or not user.is_authenticated:
            return False
        active_role = getattr(user, '_token_active_role', None) or user.get_default_role()
        if active_role == RoleChoices.FI_PARTNER:
            return False
        return True

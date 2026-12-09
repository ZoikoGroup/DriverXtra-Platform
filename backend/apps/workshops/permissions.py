from rest_framework import permissions
from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices, OrganisationTypeChoices


WORKSHOP_MANAGER_ROLES = (
    OrganisationRoleChoices.OWNER,
    OrganisationRoleChoices.ADMIN,
)

WORKSHOP_OPERATIONAL_ROLES = (
    OrganisationRoleChoices.OWNER,
    OrganisationRoleChoices.ADMIN,
    OrganisationRoleChoices.TECHNICIAN,
)

WORKSHOP_READ_ROLES = (
    OrganisationRoleChoices.OWNER,
    OrganisationRoleChoices.ADMIN,
    OrganisationRoleChoices.TECHNICIAN,
    OrganisationRoleChoices.ANALYST,
)


def is_effective_platform_admin(user) -> bool:
    """True only when the user holds ADMIN/superuser and is operating in ADMIN context."""
    if not (user and user.is_authenticated):
        return False
    if hasattr(user, 'is_effective_admin'):
        return bool(user.is_effective_admin)
    return bool(
        user.is_superuser
        or user.has_role('ADMIN')
        or user.has_role('MARKETPLACE_ADMIN')
    )


def has_workshop_oversight(user) -> bool:
    """Platform cross-tenant workshop inspection requires effective ADMIN or 'workshop.oversight'."""
    if is_effective_platform_admin(user):
        return True
    if not (user and user.is_authenticated):
        return False
    if not getattr(user, 'is_platform_staff', False):
        return False
    return bool(hasattr(user, 'has_permission') and user.has_permission('workshop.oversight'))


def can_manage_workshop_tax(user) -> bool:
    """Tax collection authorization requires effective ADMIN or 'workshop.tax.manage'."""
    if is_effective_platform_admin(user):
        return True
    if not (user and user.is_authenticated):
        return False
    if not getattr(user, 'is_platform_staff', False):
        return False
    return bool(hasattr(user, 'has_permission') and user.has_permission('workshop.tax.manage'))


def is_platform_admin_or_staff(user) -> bool:
    """Platform workshop oversight/admin helper respecting RBAC permissions and active_role."""
    return has_workshop_oversight(user)


def can_moderate_reviews(user) -> bool:
    """Workshop review moderation requires the 'review.moderate' permission.

    Platform ADMIN / superusers in ADMIN context hold every permission.
    """
    if not (user and user.is_authenticated):
        return False
    if is_effective_platform_admin(user):
        return True
    if not getattr(user, 'is_platform_staff', False):
        return False
    return bool(hasattr(user, 'has_permission') and user.has_permission('review.moderate'))


def is_workshop_context_active(user) -> bool:
    """Enforces active_role isolation for dual-role users accessing workshop endpoints.

    Platform admins/oversight staff operating in ADMIN or permitted STAFF context are permitted.
    When authenticated with an explicit JWT active_role claim, non-oversight workshop users must
    be operating in WORKSHOP context (not downgraded to BUYER, SELLER, or FI_PARTNER).
    """
    if not (user and user.is_authenticated):
        return False
    if is_platform_admin_or_staff(user):
        return True
    token_role = getattr(user, '_token_active_role', None)
    if token_role is not None:
        return str(token_role).strip().upper() == 'WORKSHOP'
    return True


def get_workshop_org_role(user, workshop) -> str | None:
    """Returns the user's active OrganisationMembership role for a WORKSHOP org, or None."""
    if not (user and user.is_authenticated and workshop):
        return None
    if not is_workshop_context_active(user):
        return None
    org = getattr(workshop, 'organisation', None)
    if not org or not getattr(org, 'is_active', False):
        return None
    if getattr(org, 'type', None) != OrganisationTypeChoices.WORKSHOP:
        return None
    return (
        OrganisationMembership.objects.filter(
            organisation=org,
            user=user,
            is_active=True,
        )
        .values_list('role', flat=True)
        .first()
    )


def is_workshop_manager(user, workshop) -> bool:
    """True for Workshop OWNER / ADMIN in WORKSHOP context, or effective platform oversight/admin."""
    if is_platform_admin_or_staff(user):
        return True
    return get_workshop_org_role(user, workshop) in WORKSHOP_MANAGER_ROLES


def is_workshop_operational_user(user, workshop) -> bool:
    """True for Workshop OWNER, ADMIN, TECHNICIAN, or effective platform oversight/admin."""
    if is_platform_admin_or_staff(user):
        return True
    return get_workshop_org_role(user, workshop) in WORKSHOP_OPERATIONAL_ROLES


def is_workshop_assignable_technician(user, workshop) -> bool:
    """True only if user holds an active operational membership in this specific workshop organisation."""
    if not (user and getattr(user, 'is_authenticated', False) and workshop):
        return False
    org = getattr(workshop, 'organisation', None)
    if not org or not getattr(org, 'is_active', False):
        return False
    if getattr(org, 'type', None) != OrganisationTypeChoices.WORKSHOP:
        return False
    return org.memberships.filter(
        user_id=user.id,
        is_active=True,
        role__in=WORKSHOP_OPERATIONAL_ROLES,
    ).exists()


def is_workshop_assigned_technician(user, work_order) -> bool:
    """True only if user is an active workshop operational member assigned to the work order or one of its tasks."""
    if not (user and user.is_authenticated and work_order):
        return False
    workshop = getattr(work_order, 'workshop', None)
    if not workshop:
        return False
    role = get_workshop_org_role(user, workshop)
    if role not in WORKSHOP_OPERATIONAL_ROLES:
        return False
    if work_order.lead_technician_id == user.id:
        return True
    return work_order.tasks.filter(assigned_technician=user).exists()


def can_access_workshop_work_order(user, work_order) -> bool:
    """Managers/platform oversight access any workshop work order; technicians access only assigned jobs."""
    if not (user and user.is_authenticated and work_order):
        return False
    workshop = getattr(work_order, 'workshop', None)
    if is_workshop_manager(user, workshop):
        return True
    return is_workshop_assigned_technician(user, work_order)


def can_transition_work_order_status(user, work_order, current_status: str, new_status: str) -> bool:
    """Managers/platform oversight may authorize QC signoff, completion, rework, or cancellation.

    Assigned technicians may only advance active repair progress or submit work for QUALITY_CHECK.
    """
    if not (user and user.is_authenticated and work_order):
        return False
    workshop = getattr(work_order, 'workshop', None)
    if is_workshop_manager(user, workshop):
        return True
    if not is_workshop_assigned_technician(user, work_order):
        return False
    if current_status == 'ASSIGNED' and new_status == 'IN_PROGRESS':
        return True
    if current_status == 'IN_PROGRESS' and new_status in ('AWAITING_PARTS', 'QUALITY_CHECK'):
        return True
    if current_status == 'AWAITING_PARTS' and new_status == 'IN_PROGRESS':
        return True
    return False


def is_workshop_staff_or_admin(user, workshop) -> bool:
    if not (user and user.is_authenticated and workshop):
        return False
    if is_platform_admin_or_staff(user):
        return True
    return get_workshop_org_role(user, workshop) in WORKSHOP_OPERATIONAL_ROLES


class IsWorkshopOwnerOrAdmin(permissions.BasePermission):
    """
    Grants access only to users who are active OWNER or ADMIN members of
    the organisation owning the target workshop profile, or platform admins.
    """
    message = "You must be an Owner or Admin of this workshop to perform this action."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not (user and user.is_authenticated):
            return False

        if is_platform_admin_or_staff(user):
            return True

        workshop = None
        if hasattr(obj, 'organisation'):
            workshop = obj
        elif hasattr(obj, 'workshop'):
            workshop = obj.workshop
        elif hasattr(obj, 'booking') and hasattr(obj.booking, 'workshop'):
            workshop = obj.booking.workshop

        if not workshop:
            return False

        return get_workshop_org_role(user, workshop) in WORKSHOP_MANAGER_ROLES


class IsWorkshopStaffOrMember(permissions.BasePermission):
    """
    Grants access to any active member (Owner, Admin, Member, Technician)
    of the organisation owning the workshop, or platform staff.
    """
    message = "You must be an authorised staff member of this workshop to view this resource."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not (user and user.is_authenticated):
            return False

        if is_platform_admin_or_staff(user):
            return True

        organisation = None
        if hasattr(obj, 'organisation'):
            organisation = obj.organisation
        elif hasattr(obj, 'workshop') and hasattr(obj.workshop, 'organisation'):
            organisation = obj.workshop.organisation
        elif hasattr(obj, 'booking') and hasattr(obj.booking, 'workshop'):
            organisation = obj.booking.workshop.organisation

        if not organisation:
            return False

        return organisation.is_member(user)


class IsBookingBuyerOrWorkshopStaff(permissions.BasePermission):
    """
    Allows access if the user is either the buyer who placed the booking
    OR an active staff member of the workshop performing the service.
    """
    message = "You do not have permission to access this booking."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if not (user and user.is_authenticated):
            return False

        if is_platform_admin_or_staff(user):
            return True

        # Check if user is the booking buyer
        buyer = getattr(obj, 'buyer', None)
        if not buyer and hasattr(obj, 'booking'):
            buyer = getattr(obj.booking, 'buyer', None)
        if buyer and buyer.id == user.id:
            return True

        # Check if user is workshop staff
        organisation = None
        if hasattr(obj, 'workshop') and hasattr(obj.workshop, 'organisation'):
            organisation = obj.workshop.organisation
        elif hasattr(obj, 'booking') and hasattr(obj.booking, 'workshop'):
            organisation = obj.booking.workshop.organisation

        if organisation and organisation.is_member(user):
            return True

        return False


from rest_framework import permissions
from apps.organisations.models import OrganisationRoleChoices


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


def is_workshop_staff_or_admin(user, workshop) -> bool:
    if not (user and user.is_authenticated and workshop):
        return False
    if is_platform_admin_or_staff(user):
        return True
    org = getattr(workshop, 'organisation', None)
    if not org:
        return False
    return org.is_member(user)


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

        # Resolve organisation from object
        organisation = None
        if hasattr(obj, 'organisation'):
            organisation = obj.organisation
        elif hasattr(obj, 'workshop') and hasattr(obj.workshop, 'organisation'):
            organisation = obj.workshop.organisation
        elif hasattr(obj, 'booking') and hasattr(obj.booking, 'workshop'):
            organisation = obj.booking.workshop.organisation

        if not organisation:
            return False

        role = organisation.get_member_role(user)
        return role in (OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN)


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


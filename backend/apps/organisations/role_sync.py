from django.db.models import Q

from apps.identity.models import AccountStatusChoices, RoleChoices

WORKSHOP_OPERATIONAL_ORG_ROLES = ('OWNER', 'ADMIN', 'TECHNICIAN')


def is_eligible_workshop_role_user(user) -> bool:
    """
    Returns True iff ``user`` is active and holds at least one active operational
    membership (OWNER, ADMIN, TECHNICIAN) in an active WORKSHOP organisation whose
    WorkshopProfile is verified.
    """
    if not user or not getattr(user, 'pk', None):
        return False
    if not getattr(user, 'is_active', False) or getattr(user, 'status', None) != AccountStatusChoices.ACTIVE:
        return False

    from apps.organisations.models import OrganisationMembership, OrganisationTypeChoices

    return OrganisationMembership.objects.filter(
        user_id=user.pk,
        is_active=True,
        role__in=WORKSHOP_OPERATIONAL_ORG_ROLES,
        organisation__is_active=True,
        organisation__type=OrganisationTypeChoices.WORKSHOP,
        organisation__workshop_profile__is_verified=True,
    ).exists()


def _owns_verified_workshop_without_inactive_membership(user) -> bool:
    """
    Preserves WORKSHOP role for verified workshop creators when no OrganisationMembership
    row was created directly for them (unless explicitly deactivated in that org).
    """
    if not user or not getattr(user, 'pk', None):
        return False
    if not getattr(user, 'is_active', False) or getattr(user, 'status', None) != AccountStatusChoices.ACTIVE:
        return False

    from apps.organisations.models import OrganisationTypeChoices
    from apps.workshops.models import WorkshopProfile

    return (
        WorkshopProfile.objects.filter(
            organisation__created_by_id=user.pk,
            organisation__is_active=True,
            organisation__type=OrganisationTypeChoices.WORKSHOP,
            is_verified=True,
        )
        .exclude(
            organisation__memberships__user_id=user.pk,
            organisation__memberships__is_active=False,
        )
        .exists()
    )


def sync_workshop_role_for_user(
    user,
    *,
    actor_id=None,
    revoke_if_ineligible: bool = False,
) -> None:
    """
    Synchronizes ``RoleChoices.WORKSHOP`` for ``user`` based on active eligible
    operational Workshop organisation memberships without altering unrelated roles
    (such as SELLER or BUYER).
    """
    if not user or not getattr(user, 'pk', None):
        return

    if is_eligible_workshop_role_user(user):
        if not user.has_role(RoleChoices.WORKSHOP):
            user.add_role(RoleChoices.WORKSHOP, actor_id=actor_id)
        return

    if revoke_if_ineligible and user.has_role(RoleChoices.WORKSHOP):
        if not _owns_verified_workshop_without_inactive_membership(user):
            user.remove_role(RoleChoices.WORKSHOP, actor_id=actor_id)


def sync_workshop_roles_for_organisation(
    organisation,
    *,
    actor_id=None,
    revoke_if_ineligible: bool = False,
) -> None:
    """Synchronizes RoleChoices.WORKSHOP for operational/affected members of an organisation."""
    from apps.organisations.models import OrganisationMembership

    if not organisation or not getattr(organisation, 'pk', None):
        return

    memberships = (
        OrganisationMembership.objects.filter(organisation=organisation)
        .filter(Q(role__in=WORKSHOP_OPERATIONAL_ORG_ROLES) | Q(user__user_roles__role=RoleChoices.WORKSHOP))
        .select_related('user')
        .distinct()
    )
    for membership in memberships:
        sync_workshop_role_for_user(
            membership.user,
            actor_id=actor_id,
            revoke_if_ineligible=revoke_if_ineligible,
        )

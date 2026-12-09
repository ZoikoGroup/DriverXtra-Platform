from django.db.models.signals import post_delete, post_save, pre_save
from django.dispatch import receiver

from .models import Organisation, OrganisationMembership, OrganisationTypeChoices
from .role_sync import (
    WORKSHOP_OPERATIONAL_ORG_ROLES,
    sync_workshop_role_for_user,
    sync_workshop_roles_for_organisation,
)


@receiver(pre_save, sender=OrganisationMembership)
def _capture_previous_membership_state(sender, instance, **kwargs):
    if not instance.pk:
        instance._prev_is_active = None
        instance._prev_role = None
        return
    prev = (
        OrganisationMembership.objects.filter(pk=instance.pk)
        .values('is_active', 'role')
        .first()
    )
    instance._prev_is_active = prev['is_active'] if prev else None
    instance._prev_role = prev['role'] if prev else None


@receiver(post_save, sender=OrganisationMembership)
def _sync_workshop_role_on_membership_save(sender, instance, created, **kwargs):
    if not instance.organisation_id or instance.organisation.type != OrganisationTypeChoices.WORKSHOP:
        return

    actor_id = getattr(instance, '_sync_actor_id', None)
    was_operational_active = bool(
        not created
        and getattr(instance, '_prev_is_active', False)
        and getattr(instance, '_prev_role', None) in WORKSHOP_OPERATIONAL_ORG_ROLES
    )
    is_now_operational_active = bool(
        instance.is_active and instance.role in WORKSHOP_OPERATIONAL_ORG_ROLES
    )

    if is_now_operational_active:
        sync_workshop_role_for_user(instance.user, actor_id=actor_id, revoke_if_ineligible=False)
    elif was_operational_active:
        sync_workshop_role_for_user(instance.user, actor_id=actor_id, revoke_if_ineligible=True)


@receiver(post_delete, sender=OrganisationMembership)
def _sync_workshop_role_on_membership_delete(sender, instance, **kwargs):
    if not instance.organisation_id or instance.organisation.type != OrganisationTypeChoices.WORKSHOP:
        return
    if instance.role in WORKSHOP_OPERATIONAL_ORG_ROLES and instance.user_id:
        actor_id = getattr(instance, '_sync_actor_id', None)
        sync_workshop_role_for_user(instance.user, actor_id=actor_id, revoke_if_ineligible=True)


@receiver(pre_save, sender=Organisation)
def _capture_previous_organisation_state(sender, instance, **kwargs):
    if not instance.pk:
        instance._prev_is_active = None
        instance._prev_type = None
        return
    prev = (
        Organisation.objects.filter(pk=instance.pk)
        .values('is_active', 'type')
        .first()
    )
    instance._prev_is_active = prev['is_active'] if prev else None
    instance._prev_type = prev['type'] if prev else None


@receiver(post_save, sender=Organisation)
def _sync_workshop_role_on_organisation_save(sender, instance, created, **kwargs):
    prev_type = getattr(instance, '_prev_type', None)
    prev_is_active = getattr(instance, '_prev_is_active', None)

    if instance.type == OrganisationTypeChoices.WORKSHOP:
        if not instance.is_active and prev_is_active:
            sync_workshop_roles_for_organisation(instance, revoke_if_ineligible=True)
        elif instance.is_active and prev_is_active is False:
            sync_workshop_roles_for_organisation(instance, revoke_if_ineligible=False)
    elif prev_type == OrganisationTypeChoices.WORKSHOP:
        # Org type changed away from WORKSHOP; reconcile members who may lose eligibility
        sync_workshop_roles_for_organisation(instance, revoke_if_ineligible=True)

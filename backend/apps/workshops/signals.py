from django.db.models.signals import post_save, pre_save
from django.dispatch import receiver

from apps.organisations.role_sync import sync_workshop_roles_for_organisation
from apps.workshops.models import WorkshopProfile


@receiver(pre_save, sender=WorkshopProfile)
def _capture_previous_workshop_profile_verified(sender, instance, **kwargs):
    if not instance.pk:
        instance._prev_is_verified = None
        return
    instance._prev_is_verified = (
        WorkshopProfile.objects.filter(pk=instance.pk)
        .values_list('is_verified', flat=True)
        .first()
    )


@receiver(post_save, sender=WorkshopProfile)
def _sync_workshop_roles_when_profile_verified(sender, instance, created, **kwargs):
    prev_verified = getattr(instance, '_prev_is_verified', None)
    if instance.is_verified and (created or prev_verified is False) and instance.organisation_id:
        sync_workshop_roles_for_organisation(instance.organisation, revoke_if_ineligible=False)

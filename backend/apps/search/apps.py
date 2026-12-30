from django.apps import AppConfig


class SearchConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.search'
    verbose_name = 'Unified Internal-First Search Orchestration'

    def ready(self):
        from django.db.models.signals import post_delete, post_save
        from apps.commercial.models import CountryGate
        from apps.marketplace.models import SparePartListing, VehicleListing
        from apps.onboarding.models import SellerApplication
        from apps.workshops.models import WorkshopOperatingHours, WorkshopProfile, WorkshopService
        from .cache import bump_search_rights_version
        from . import observability  # noqa: F401 - register idempotent outbox consumers
        from .models import PartnerAgreement, PartnerOfferRef, SourceAccessPolicy

        def _invalidate_search_cache(**kwargs):
            bump_search_rights_version()

        for model_cls in (
            SparePartListing,
            VehicleListing,
            WorkshopProfile,
            WorkshopOperatingHours,
            WorkshopService,
            SellerApplication,
            CountryGate,
            PartnerOfferRef,
            PartnerAgreement,
            SourceAccessPolicy,
        ):
            post_save.connect(_invalidate_search_cache, sender=model_cls, dispatch_uid=f"search_inv_save_{model_cls.__name__}")
            post_delete.connect(_invalidate_search_cache, sender=model_cls, dispatch_uid=f"search_inv_del_{model_cls.__name__}")

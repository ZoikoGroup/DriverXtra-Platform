from django.apps import AppConfig


class WorkshopsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.workshops'
    verbose_name = 'Workshops & Services'

    def ready(self):
        import apps.workshops.signals  # noqa: F401


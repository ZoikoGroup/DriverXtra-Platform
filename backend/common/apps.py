from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'common'

    def ready(self):
        # Register email/SMTP system checks on startup.
        from common import email_config  # noqa: F401


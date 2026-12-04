"""Shared SMTP and email configuration validation for DriverXtra.

Validates mutually exclusive TLS/SSL settings across all backends and ensures
that selecting Django's SMTP backend enforces complete, non-placeholder SMTP
configuration both at startup (via Django system checks) and prior to sending.
"""

from django.conf import settings
from django.core import checks
from django.core.exceptions import ImproperlyConfigured

SMTP_BACKEND_PATH = "django.core.mail.backends.smtp.EmailBackend"

_PLACEHOLDER_HOSTS = {"", "smtp.example.com"}
_PLACEHOLDER_PASSWORDS = {
    "",
    "replace_with_rotated_password",
    "your-secure-smtp-password",
    "changeme",
}


class EmailConfigurationError(ImproperlyConfigured):
    """Raised when the active email backend is missing required SMTP settings."""


def get_smtp_configuration_errors(settings_obj=None) -> list[tuple[str, str]]:
    """Return a list of ``(error_id, message)`` pairs for invalid email settings.

    Never includes secret credential values in returned error messages.
    """
    cfg = settings_obj or settings
    errors: list[tuple[str, str]] = []

    use_tls = bool(getattr(cfg, "EMAIL_USE_TLS", False))
    use_ssl = bool(getattr(cfg, "EMAIL_USE_SSL", False))
    if use_tls and use_ssl:
        errors.append(
            ("email.E001", "EMAIL_USE_TLS and EMAIL_USE_SSL cannot both be True.")
        )

    backend = (getattr(cfg, "EMAIL_BACKEND", "") or "").strip()
    if backend != SMTP_BACKEND_PATH:
        return errors

    host = (getattr(cfg, "EMAIL_HOST", "") or "").strip()
    if host.lower() in _PLACEHOLDER_HOSTS:
        errors.append(
            ("email.E002", "EMAIL_HOST must be set to a valid SMTP host when using SMTP EmailBackend.")
        )

    port = getattr(cfg, "EMAIL_PORT", None)
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        port_int = 0
    if not (1 <= port_int <= 65535):
        errors.append(
            ("email.E003", "EMAIL_PORT must be a valid TCP port between 1 and 65535.")
        )
    elif port_int == 465 and not use_ssl:
        errors.append(
            ("email.E004", "EMAIL_PORT=465 requires EMAIL_USE_SSL=True (with EMAIL_USE_TLS=False).")
        )
    elif port_int == 587 and use_ssl:
        errors.append(
            ("email.E004", "EMAIL_PORT=587 requires EMAIL_USE_SSL=False (use EMAIL_USE_TLS=True for STARTTLS).")
        )

    host_user = (getattr(cfg, "EMAIL_HOST_USER", "") or "").strip()
    if not host_user:
        errors.append(
            ("email.E005", "EMAIL_HOST_USER must be configured when using SMTP EmailBackend.")
        )

    host_password = (getattr(cfg, "EMAIL_HOST_PASSWORD", "") or "").strip()
    if host_password.lower() in _PLACEHOLDER_PASSWORDS:
        errors.append(
            ("email.E006", "EMAIL_HOST_PASSWORD must be configured with a non-placeholder credential when using SMTP EmailBackend.")
        )

    default_from = (getattr(cfg, "DEFAULT_FROM_EMAIL", "") or "").strip()
    if "@" not in default_from:
        errors.append(
            ("email.E007", "DEFAULT_FROM_EMAIL must be a valid email sender address.")
        )

    server_email = (getattr(cfg, "SERVER_EMAIL", "") or "").strip()
    if "@" not in server_email:
        errors.append(
            ("email.E008", "SERVER_EMAIL must be a valid email sender address.")
        )

    timeout = getattr(cfg, "EMAIL_TIMEOUT", None)
    try:
        timeout_val = float(timeout)
    except (TypeError, ValueError):
        timeout_val = 0
    if timeout_val <= 0:
        errors.append(
            ("email.E009", "EMAIL_TIMEOUT must be a positive number of seconds.")
        )

    return errors


def ensure_email_delivery_configured(settings_obj=None) -> None:
    """Validate active email settings before dispatching outbound mail."""
    errors = get_smtp_configuration_errors(settings_obj=settings_obj)
    if errors:
        # Join sanitized messages; none ever include credential values.
        raise EmailConfigurationError("; ".join(msg for _, msg in errors))


@checks.register(checks.Tags.compatibility, checks.Tags.security)
def check_smtp_settings(app_configs, **kwargs):
    """Django system check validating SMTP / email settings."""
    return [
        checks.Error(msg, id=err_id)
        for err_id, msg in get_smtp_configuration_errors(settings)
    ]

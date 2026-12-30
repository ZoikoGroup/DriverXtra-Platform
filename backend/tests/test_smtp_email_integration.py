"""Regression tests for SMTP configuration, safe failure rollback, and email workflows."""

import logging
import re
import smtplib
from decimal import Decimal
from unittest import mock

import pytest
from django.core import checks, mail
from django.core.management import call_command
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.catalogue.models import VehicleMake, VehicleModel
from apps.identity.models import (
    AccountStatusChoices,
    EmailVerificationToken,
    PasswordResetToken,
    RoleChoices,
    StaffInviteToken,
    User,
)
from apps.identity.services import (
    create_and_send_email_verification,
    create_and_send_password_reset,
    hash_token,
)
from apps.marketplace.models import (
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    ListingStatusChoices,
    PartnerApprovalStatusChoices,
    VehicleListing,
)
from apps.notifications.models import EmailStatusChoices, Notification
from apps.organisations.models import (
    Organisation,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from common.email_config import (
    SMTP_BACKEND_PATH,
    EmailConfigurationError,
    ensure_email_delivery_configured,
    get_smtp_configuration_errors,
)
from platform_core.audit.models import AuditLog


def _auth_client(user: User) -> APIClient:
    client = APIClient()
    client.force_authenticate(user=user)
    return client


# ---------------------------------------------------------------------------
# 1. SMTP settings & Django system check validation
# ---------------------------------------------------------------------------


class TestSmtpConfigurationValidation:

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend",
        EMAIL_USE_TLS=False,
        EMAIL_USE_SSL=False,
    )
    def test_console_backend_default_has_no_smtp_errors(self):
        assert get_smtp_configuration_errors() == []
        ensure_email_delivery_configured()

    @override_settings(
        EMAIL_BACKEND=SMTP_BACKEND_PATH,
        EMAIL_HOST="smtpout.secureserver.net",
        EMAIL_PORT=465,
        EMAIL_USE_SSL=True,
        EMAIL_USE_TLS=False,
        EMAIL_HOST_USER="Info@driverxtra.com",
        EMAIL_HOST_PASSWORD="unit-test-nonempty-credential",
        EMAIL_TIMEOUT=20,
        DEFAULT_FROM_EMAIL="Info@driverxtra.com",
        SERVER_EMAIL="Info@driverxtra.com",
    )
    def test_valid_godaddy_ssl_465_config_passes_validation_and_system_check(self):
        assert get_smtp_configuration_errors() == []
        ensure_email_delivery_configured()
        email_errors = [err for err in checks.run_checks() if err.id and err.id.startswith("email.")]
        assert email_errors == []

    @override_settings(
        EMAIL_BACKEND=SMTP_BACKEND_PATH,
        EMAIL_HOST="smtpout.secureserver.net",
        EMAIL_PORT=465,
        EMAIL_USE_SSL=True,
        EMAIL_USE_TLS=True,
        EMAIL_HOST_USER="Info@driverxtra.com",
        EMAIL_HOST_PASSWORD="unit-test-nonempty-credential",
        DEFAULT_FROM_EMAIL="Info@driverxtra.com",
        SERVER_EMAIL="Info@driverxtra.com",
    )
    def test_simultaneous_tls_and_ssl_rejected(self):
        error_ids = {err_id for err_id, _ in get_smtp_configuration_errors()}
        assert "email.E001" in error_ids
        with pytest.raises(EmailConfigurationError):
            ensure_email_delivery_configured()

    @override_settings(
        EMAIL_BACKEND=SMTP_BACKEND_PATH,
        EMAIL_HOST="smtp.example.com",
        EMAIL_PORT=465,
        EMAIL_USE_SSL=False,
        EMAIL_USE_TLS=False,
        EMAIL_HOST_USER="",
        EMAIL_HOST_PASSWORD="REPLACE_WITH_ROTATED_PASSWORD",
        EMAIL_TIMEOUT=0,
        DEFAULT_FROM_EMAIL="",
        SERVER_EMAIL="",
    )
    def test_missing_or_placeholder_smtp_settings_fail_loudly_without_exposing_secrets(self):
        errors = get_smtp_configuration_errors()
        error_ids = {err_id for err_id, _ in errors}
        assert {"email.E002", "email.E004", "email.E005", "email.E006", "email.E007", "email.E008", "email.E009"} <= error_ids
        joined = " ".join(msg for _, msg in errors)
        assert "REPLACE_WITH_ROTATED_PASSWORD" not in joined

        check_ids = {err.id for err in checks.run_checks() if err.id and err.id.startswith("email.")}
        assert "email.E006" in check_ids

    def test_settings_defaults_include_server_email_and_timeout(self, settings):
        assert hasattr(settings, "SERVER_EMAIL")
        assert "@" in settings.SERVER_EMAIL
        assert int(settings.EMAIL_TIMEOUT) > 0


class TestEnvironmentLoadingAndPrecedence:

    def test_env_file_resolves_deterministically_under_backend_dir(self, settings):
        assert settings.BASE_DIR.name == "backend"
        assert settings.ENV_FILE == settings.BASE_DIR / ".env"

    def test_dotenv_loads_smtp_settings_with_bom_and_whitespace_safety(self, tmp_path, monkeypatch):
        from dotenv import load_dotenv
        from config import settings as project_settings

        fake_env = tmp_path / ".env"
        # Include UTF-8 BOM and trailing whitespace to ensure deterministic parsing.
        fake_env.write_text(
            "\ufeffEMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend  \n"
            "EMAIL_HOST= smtp.example.invalid \n"
            "EMAIL_PORT= 465 \n"
            "EMAIL_USE_SSL=True\n"
            "EMAIL_USE_TLS=False\n"
            "EMAIL_HOST_USER=test_sender@example.invalid \n"
            "EMAIL_HOST_PASSWORD=synthetic-test-only-credential\n"
            "EMAIL_TIMEOUT=20\n"
            "DEFAULT_FROM_EMAIL=test_sender@example.invalid\n"
            "SERVER_EMAIL=test_sender@example.invalid\n",
            encoding="utf-8",
        )

        for key in (
            "EMAIL_BACKEND",
            "EMAIL_HOST",
            "EMAIL_PORT",
            "EMAIL_USE_SSL",
            "EMAIL_USE_TLS",
            "EMAIL_HOST_USER",
            "EMAIL_HOST_PASSWORD",
            "EMAIL_TIMEOUT",
            "DEFAULT_FROM_EMAIL",
            "SERVER_EMAIL",
        ):
            monkeypatch.delenv(key, raising=False)

        assert load_dotenv(dotenv_path=fake_env, override=False, encoding="utf-8-sig") is True
        assert project_settings._env_str("EMAIL_BACKEND", "fallback") == SMTP_BACKEND_PATH
        assert project_settings._env_str("EMAIL_HOST", "localhost") == "smtp.example.invalid"
        assert project_settings._env_int("EMAIL_PORT", 25) == 465
        assert project_settings._env_bool("EMAIL_USE_SSL", False) is True
        assert project_settings._env_bool("EMAIL_USE_TLS", True) is False
        assert project_settings._env_str("EMAIL_HOST_USER", "") == "test_sender@example.invalid"
        assert project_settings._env_int("EMAIL_TIMEOUT", 10) == 20

    def test_empty_env_values_fall_back_safely_without_crashing(self, monkeypatch):
        from config import settings as project_settings

        monkeypatch.setenv("EMAIL_HOST", "   ")
        monkeypatch.setenv("EMAIL_PORT", "")
        monkeypatch.setenv("EMAIL_USE_SSL", "")
        assert project_settings._env_str("EMAIL_HOST", "localhost") == "localhost"
        assert project_settings._env_int("EMAIL_PORT", 25) == 25
        assert project_settings._env_bool("EMAIL_USE_SSL", False) is False

    def test_explicit_process_env_precedence_over_dotenv(self, tmp_path, monkeypatch):
        from dotenv import load_dotenv
        from config import settings as project_settings

        fake_env = tmp_path / ".env"
        fake_env.write_text(
            "EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend\n"
            "EMAIL_HOST=smtp.example.invalid\n",
            encoding="utf-8",
        )
        # Explicit deployment env var must win over .env file when override=False.
        monkeypatch.setenv("EMAIL_BACKEND", "django.core.mail.backends.console.EmailBackend")
        monkeypatch.delenv("EMAIL_HOST", raising=False)

        load_dotenv(dotenv_path=fake_env, override=False, encoding="utf-8-sig")
        assert project_settings._env_str("EMAIL_BACKEND", "") == "django.core.mail.backends.console.EmailBackend"
        assert project_settings._env_str("EMAIL_HOST", "localhost") == "smtp.example.invalid"

    def test_console_backend_remains_available_and_settings_load_from_root_and_backend_cwd(self):
        import json
        import os
        import subprocess
        import sys
        from django.conf import settings as active_settings

        backend_dir = active_settings.BASE_DIR
        repo_root = backend_dir.parent

        probe_code = (
            "import json; from config import settings; "
            "print(json.dumps({"
            "'env_file': str(settings.ENV_FILE), "
            "'backend': settings.EMAIL_BACKEND, "
            "'host': settings.EMAIL_HOST, "
            "'port': settings.EMAIL_PORT, "
            "'ssl': settings.EMAIL_USE_SSL, "
            "'tls': settings.EMAIL_USE_TLS"
            "}))"
        )

        # Clean child environment (strip any EMAIL_* vars so child reads backend/.env directly,
        # except verifying explicit console override in a second check).
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith("EMAIL_")}
        clean_env["PYTHONPATH"] = str(backend_dir)

        root_run = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(repo_root),
            env=clean_env,
            capture_output=True,
            text=True,
            check=True,
        )
        backend_run = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(backend_dir),
            env=clean_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(root_run.stdout) == json.loads(backend_run.stdout)

        console_env = dict(clean_env)
        console_env["EMAIL_BACKEND"] = "django.core.mail.backends.console.EmailBackend"
        console_run = subprocess.run(
            [sys.executable, "-c", probe_code],
            cwd=str(repo_root),
            env=console_env,
            capture_output=True,
            text=True,
            check=True,
        )
        assert json.loads(console_run.stdout)["backend"] == "django.core.mail.backends.console.EmailBackend"


# ---------------------------------------------------------------------------
# 2. Sender consistency & successful dispatch
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestSuccessfulDeliveryAndSenderAddress:

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        DEFAULT_FROM_EMAIL="Info@driverxtra.com",
        SERVER_EMAIL="Info@driverxtra.com",
    )
    def test_auth_and_staff_emails_use_company_sender(self, api_client, admin_auth_client):
        mail.outbox.clear()

        # 1. Registration verification email
        reg_resp = api_client.post(
            "/api/v1/auth/register/",
            {
                "email": "sender_check@example.co.uk",
                "password": "StrongPassword2026!",
                "first_name": "Sender",
                "last_name": "Check",
            },
            format="json",
        )
        assert reg_resp.status_code == status.HTTP_201_CREATED
        assert mail.outbox[-1].from_email == "Info@driverxtra.com"

        # 2. Password reset email
        reset_resp = api_client.post(
            "/api/v1/auth/password-reset/request/",
            {"email": "sender_check@example.co.uk"},
            format="json",
        )
        assert reset_resp.status_code == status.HTTP_200_OK
        assert mail.outbox[-1].from_email == "Info@driverxtra.com"

        # 3. Staff invite email
        invite_resp = admin_auth_client.post(
            "/api/v1/admin/staff/invite/",
            {
                "email": "staff_sender@driverxtra.com",
                "first_name": "Staff",
                "last_name": "Sender",
                "staff_role": "SUPPORT_AGENT",
                "department": "Support",
            },
            format="json",
        )
        assert invite_resp.status_code == status.HTTP_201_CREATED
        assert mail.outbox[-1].from_email == "Info@driverxtra.com"


# ---------------------------------------------------------------------------
# 3. Staff invitation & resend rollback + secret-safe logging
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestStaffInvitationAndResendRollback:

    def test_staff_invite_missing_smtp_credentials_rolls_back(self, admin_auth_client, settings):
        settings.EMAIL_BACKEND = SMTP_BACKEND_PATH
        settings.EMAIL_HOST = "smtpout.secureserver.net"
        settings.EMAIL_PORT = 465
        settings.EMAIL_USE_SSL = True
        settings.EMAIL_USE_TLS = False
        settings.EMAIL_HOST_USER = "Info@driverxtra.com"
        settings.EMAIL_HOST_PASSWORD = ""

        res = admin_auth_client.post(
            "/api/v1/admin/staff/invite/",
            {
                "email": "creds_missing@driverxtra.com",
                "first_name": "No",
                "last_name": "Creds",
                "staff_role": "SUPPORT_AGENT",
                "department": "Support",
            },
            format="json",
        )
        assert res.status_code == status.HTTP_400_BAD_REQUEST
        assert not User.objects.filter(email="creds_missing@driverxtra.com").exists()
        assert not StaffInviteToken.objects.filter(user__email="creds_missing@driverxtra.com").exists()

    def test_staff_invite_failure_does_not_log_sensitive_exception_text(self, admin_auth_client, caplog):
        secret_exc = smtplib.SMTPAuthenticationError(535, b"5.7.8 Auth fail pass=TopSecretSmtp99")
        with caplog.at_level(logging.ERROR):
            with mock.patch("django.core.mail.send_mail", side_effect=secret_exc):
                res = admin_auth_client.post(
                    "/api/v1/admin/staff/invite/",
                    {
                        "email": "noleak_staff@driverxtra.com",
                        "staff_role": "SUPPORT_AGENT",
                    },
                    format="json",
                )

        assert res.status_code == status.HTTP_400_BAD_REQUEST
        assert "TopSecretSmtp99" not in str(res.json())
        assert "TopSecretSmtp99" not in caplog.text
        denied = AuditLog.objects.filter(reason_code="EMAIL_DELIVERY_FAILED").order_by("-created_at").first()
        if denied is not None:
            assert "TopSecretSmtp99" not in str(denied.metadata)

    def test_staff_invitation_resend_rollback_preserves_original_token_on_failure(
        self, admin_auth_client, api_client, caplog
    ):
        mail.outbox.clear()
        invite_res = admin_auth_client.post(
            "/api/v1/admin/staff/invite/",
            {
                "email": "resend_rollback@driverxtra.com",
                "first_name": "Resend",
                "last_name": "Rollback",
                "staff_role": "SUPPORT_AGENT",
                "department": "Support",
            },
            format="json",
        )
        assert invite_res.status_code == status.HTTP_201_CREATED
        original_token = re.search(r"token=([a-zA-Z0-9_\-]+)", mail.outbox[-1].body).group(1)

        invite = StaffInviteToken.objects.get(user__email="resend_rollback@driverxtra.com")
        original_hash = invite.token_hash
        original_expiry = invite.expires_at

        secret_exc = smtplib.SMTPAuthenticationError(535, b"Auth failed secret=ShouldNeverLog123")
        with caplog.at_level(logging.ERROR):
            with mock.patch("django.core.mail.send_mail", side_effect=secret_exc):
                resend_res = admin_auth_client.post(f"/api/v1/admin/staff/invitations/{invite.id}/resend/")

        assert resend_res.status_code == status.HTTP_400_BAD_REQUEST
        assert "ShouldNeverLog123" not in caplog.text
        assert "ShouldNeverLog123" not in str(resend_res.json())

        invite.refresh_from_db()
        assert invite.token_hash == original_hash
        assert invite.expires_at == original_expiry

        # Original invite token from the first delivered email remains valid!
        accept_res = api_client.post(
            "/api/v1/auth/staff/set-password/",
            {"token": original_token, "new_password": "StrongStaffPassword123!"},
            format="json",
        )
        assert accept_res.status_code == status.HTTP_200_OK


# ---------------------------------------------------------------------------
# 4. Registration & verification resend SMTP failure handling
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestRegistrationAndVerificationFailures:

    def test_registration_rolls_back_user_and_token_on_smtp_failure_and_allows_retry(self, api_client, caplog):
        mail.outbox.clear()
        payload = {
            "email": "reg_rollback@example.co.uk",
            "password": "StrongPassword2026!",
            "first_name": "Reg",
            "last_name": "Rollback",
        }
        with caplog.at_level(logging.WARNING):
            with mock.patch(
                "apps.identity.services.send_mail",
                side_effect=smtplib.SMTPServerDisconnected("Relay down pass=HiddenPass"),
            ):
                resp = api_client.post("/api/v1/auth/register/", payload, format="json")

        assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert "HiddenPass" not in str(resp.json())
        assert "HiddenPass" not in caplog.text
        assert not User.objects.filter(email="reg_rollback@example.co.uk").exists()
        assert not EmailVerificationToken.objects.filter(user__email="reg_rollback@example.co.uk").exists()

        # Retrying once SMTP recovers succeeds cleanly with no duplicate user conflict.
        retry_resp = api_client.post("/api/v1/auth/register/", payload, format="json")
        assert retry_resp.status_code == status.HTTP_201_CREATED
        assert len(mail.outbox) == 1

    def test_registration_rejects_when_smtp_credentials_missing(self, api_client, settings):
        settings.EMAIL_BACKEND = SMTP_BACKEND_PATH
        settings.EMAIL_HOST = "smtpout.secureserver.net"
        settings.EMAIL_PORT = 465
        settings.EMAIL_USE_SSL = True
        settings.EMAIL_USE_TLS = False
        settings.EMAIL_HOST_USER = "Info@driverxtra.com"
        settings.EMAIL_HOST_PASSWORD = ""

        resp = api_client.post(
            "/api/v1/auth/register/",
            {
                "email": "reg_nocreds@example.co.uk",
                "password": "StrongPassword2026!",
                "first_name": "No",
                "last_name": "Creds",
            },
            format="json",
        )
        assert resp.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert not User.objects.filter(email="reg_nocreds@example.co.uk").exists()

    def test_resend_verification_missing_smtp_creds_returns_503_without_enumeration(
        self, api_client, buyer_user, settings
    ):
        buyer_user.is_email_verified = False
        buyer_user.save(update_fields=["is_email_verified"])

        settings.EMAIL_BACKEND = SMTP_BACKEND_PATH
        settings.EMAIL_HOST = "smtpout.secureserver.net"
        settings.EMAIL_PORT = 465
        settings.EMAIL_USE_SSL = True
        settings.EMAIL_USE_TLS = False
        settings.EMAIL_HOST_USER = "Info@driverxtra.com"
        settings.EMAIL_HOST_PASSWORD = ""

        r_existing = api_client.post("/api/v1/auth/resend-verification/", {"email": buyer_user.email}, format="json")
        r_missing = api_client.post("/api/v1/auth/resend-verification/", {"email": "nobody@example.com"}, format="json")
        assert r_existing.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert r_missing.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert r_existing.json() == r_missing.json()

    def test_resend_verification_smtp_failure_preserves_prior_token_and_enumeration_safety(
        self, api_client, buyer_user
    ):
        buyer_user.is_email_verified = False
        buyer_user.save(update_fields=["is_email_verified"])
        prior_token = create_and_send_email_verification(buyer_user)

        with mock.patch("apps.identity.services.send_mail", side_effect=smtplib.SMTPException("timeout")):
            r_existing = api_client.post("/api/v1/auth/resend-verification/", {"email": buyer_user.email}, format="json")
            r_missing = api_client.post("/api/v1/auth/resend-verification/", {"email": "nobody@example.com"}, format="json")

        assert r_existing.status_code == status.HTTP_200_OK
        assert r_missing.status_code == status.HTTP_200_OK
        assert r_existing.json() == r_missing.json()

        # Previously issued verification token must NOT have been invalidated by failed resend.
        verify_res = api_client.post("/api/v1/auth/verify-email/", {"token": prior_token}, format="json")
        assert verify_res.status_code == status.HTTP_200_OK


# ---------------------------------------------------------------------------
# 5. Password reset failure & enumeration safety
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPasswordResetFailuresAndEnumerationSafety:

    def test_password_reset_missing_smtp_credentials_returns_503_for_all_emails(
        self, api_client, buyer_user, settings
    ):
        settings.EMAIL_BACKEND = SMTP_BACKEND_PATH
        settings.EMAIL_HOST = "smtpout.secureserver.net"
        settings.EMAIL_PORT = 465
        settings.EMAIL_USE_SSL = True
        settings.EMAIL_USE_TLS = False
        settings.EMAIL_HOST_USER = "Info@driverxtra.com"
        settings.EMAIL_HOST_PASSWORD = ""

        r_existing = api_client.post("/api/v1/auth/password-reset/request/", {"email": buyer_user.email}, format="json")
        r_missing = api_client.post("/api/v1/auth/password-reset/request/", {"email": "ghost@example.com"}, format="json")
        assert r_existing.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert r_missing.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
        assert r_existing.json() == r_missing.json()

    def test_password_reset_smtp_failure_is_enumeration_safe_and_preserves_existing_token(
        self, api_client, buyer_user, caplog
    ):
        prior_reset_token = create_and_send_password_reset(buyer_user)
        prior_record = PasswordResetToken.objects.get(token_hash=hash_token(prior_reset_token))
        assert prior_record.consumed_at is None

        secret_exc = smtplib.SMTPAuthenticationError(535, b"auth error secret=MailPass987")
        with caplog.at_level(logging.WARNING):
            with mock.patch("apps.identity.services.send_mail", side_effect=secret_exc):
                r_existing = api_client.post(
                    "/api/v1/auth/password-reset/request/",
                    {"email": buyer_user.email},
                    format="json",
                )
                r_missing = api_client.post(
                    "/api/v1/auth/password-reset/request/",
                    {"email": "ghost@example.com"},
                    format="json",
                )

        assert r_existing.status_code == status.HTTP_200_OK
        assert r_missing.status_code == status.HTTP_200_OK
        assert r_existing.json() == r_missing.json()
        assert "MailPass987" not in str(r_existing.json())
        assert "MailPass987" not in caplog.text

        # Existing valid reset token must NOT be invalidated on failed resend.
        prior_record.refresh_from_db()
        assert prior_record.consumed_at is None
        confirm_res = api_client.post(
            "/api/v1/auth/password-reset/confirm/",
            {"token": prior_reset_token, "new_password": "RecoveredPassword2026!"},
            format="json",
        )
        assert confirm_res.status_code == status.HTTP_200_OK


# ---------------------------------------------------------------------------
# 6. F&I partner invitations (sender alignment & explicit missing-creds handling)
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestPartnerInvitationEmailIntegration:

    def test_partner_invite_sender_alignment_and_missing_smtp_credentials(
        self, admin_auth_client, settings, caplog
    ):
        partner_org = Organisation.objects.create(
            name="Apex Finance Org",
            type=OrganisationTypeChoices.FI_PARTNER,
            country="GB",
        )
        partner = FinanceInsurancePartner.objects.create(
            name="Apex Finance",
            partner_type=FinanceInsurancePartnerTypeChoices.FINANCE,
            organisation=partner_org,
            contact_name="Apex Contact",
            contact_email="contact@apex.test",
            supported_countries=["GB"],
            is_active=True,
            approval_status=PartnerApprovalStatusChoices.APPROVED,
            portal_enabled=True,
        )

        # 1. Sender defaults to Info@driverxtra.com if DEFAULT_FROM_EMAIL is absent
        mail.outbox.clear()
        del settings.DEFAULT_FROM_EMAIL
        r_ok = admin_auth_client.post(
            f"/api/v1/marketplace/admin/partners/{partner.id}/invites/",
            {"invited_email": "partner_ok@apex.test", "intended_org_role": OrganisationRoleChoices.ADMIN},
            format="json",
        )
        assert r_ok.status_code == status.HTTP_201_CREATED
        assert r_ok.data["email_sent"] is True
        assert mail.outbox[-1].from_email == "Info@driverxtra.com"

        # 2. Missing SMTP credentials fail explicitly without returning email_sent=True or logging raw token
        settings.EMAIL_BACKEND = SMTP_BACKEND_PATH
        settings.EMAIL_HOST = "smtpout.secureserver.net"
        settings.EMAIL_PORT = 465
        settings.EMAIL_USE_SSL = True
        settings.EMAIL_USE_TLS = False
        settings.EMAIL_HOST_USER = "Info@driverxtra.com"
        settings.EMAIL_HOST_PASSWORD = ""

        with caplog.at_level(logging.WARNING):
            r_fail = admin_auth_client.post(
                f"/api/v1/marketplace/admin/partners/{partner.id}/invites/",
                {"invited_email": "partner_nocreds@apex.test", "intended_org_role": OrganisationRoleChoices.MEMBER},
                format="json",
            )
        assert r_fail.status_code == status.HTTP_201_CREATED
        assert r_fail.data["email_sent"] is False
        assert r_fail.data["status"] == "invited_email_failed"
        assert r_fail.data["email_error"] == "EmailConfigurationError"
        assert "/partner-invite?token=" not in caplog.text


# ---------------------------------------------------------------------------
# 7. Notifications delivery & retry when SMTP config fails then recovers
# ---------------------------------------------------------------------------


@pytest.mark.django_db
class TestNotificationMissingSmtpConfigAndRetry:

    def test_notification_records_config_error_then_recovers_on_retry(
        self, admin_auth_client, seller_user, settings, django_capture_on_commit_callbacks
    ):
        make = VehicleMake.objects.create(name="Audi", country_of_origin="Germany")
        model = VehicleModel.objects.create(make=make, name="RS6", year_start=2022)
        listing = VehicleListing.objects.create(
            seller=seller_user,
            title="2023 Audi RS6 Avant",
            make=make,
            model=model,
            year=2023,
            price=Decimal('89000.00'),
            mileage=5000,
            status=ListingStatusChoices.PENDING_APPROVAL,
            is_active=True,
        )

        settings.NOTIFICATIONS_EMAIL_ENABLED = True
        settings.EMAIL_BACKEND = SMTP_BACKEND_PATH
        settings.EMAIL_HOST = "smtpout.secureserver.net"
        settings.EMAIL_PORT = 465
        settings.EMAIL_USE_SSL = True
        settings.EMAIL_USE_TLS = False
        settings.EMAIL_HOST_USER = "Info@driverxtra.com"
        settings.EMAIL_HOST_PASSWORD = ""

        with django_capture_on_commit_callbacks(execute=True):
            res = admin_auth_client.post(
                f"/api/v1/marketplace/admin/vehicles/{listing.id}/review/",
                {"action": "APPROVE"},
                format="json",
            )
        assert res.status_code == status.HTTP_200_OK

        notification = Notification.objects.get(recipient=seller_user)
        assert notification.email_status == EmailStatusChoices.FAILED
        assert notification.email_attempts == 1
        assert notification.email_error.startswith("EmailConfigurationError")

        # Recover backend & verify retry command sends once using company sender
        mail.outbox.clear()
        settings.EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
        settings.DEFAULT_FROM_EMAIL = "Info@driverxtra.com"
        call_command("retry_notification_emails")

        notification.refresh_from_db()
        assert notification.email_status == EmailStatusChoices.SENT
        assert notification.email_attempts == 2
        assert len(mail.outbox) == 1
        assert mail.outbox[0].from_email == "Info@driverxtra.com"

        # Running retry again must NOT duplicate the delivered notification email
        call_command("retry_notification_emails")
        assert len(mail.outbox) == 1

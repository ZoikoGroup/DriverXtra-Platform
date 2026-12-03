"""Phase 3 Staff MFA Hardening & Account Security Test Suite."""
import pyotp
import jwt
import pytest
from django.conf import settings
from django.core import signing
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APIClient

from apps.identity.models import (
    AccountStatusChoices,
    RoleChoices,
    StaffProfile,
    StaffRecoveryCode,
    StaffRole,
    User,
)
from platform_core.audit.models import AuditLog


PASSWORD = "StrongMfaPassword123!"


def _make_staff_user(email: str, *, staff_role_code: str = "VERIFICATION_OFFICER", is_admin: bool = False):
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Staff",
        last_name="Tester",
        is_staff=True,
        is_superuser=is_admin,
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    user.add_role(RoleChoices.ADMIN if is_admin else RoleChoices.STAFF)
    if is_admin:
        user.add_role(RoleChoices.STAFF)
    role_obj = StaffRole.objects.filter(code=staff_role_code).first()
    StaffProfile.objects.create(user=user, staff_role=role_obj, totp_enabled=False)
    return user


def _make_standard_user(email: str, role: str = RoleChoices.BUYER):
    user = User.objects.create_user(
        email=email,
        password=PASSWORD,
        first_name="Standard",
        last_name="User",
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
    )
    user.add_role(role)
    return user


def _enrol_via_login_flow(api_client: APIClient, email: str, password: str = PASSWORD):
    login_res = api_client.post("/api/v1/auth/login/", {"email": email, "password": password}, format="json")
    assert login_res.status_code == status.HTTP_200_OK
    login_data = login_res.json()
    assert login_data["mfa_required"] is True
    assert login_data["mfa_enrollment_required"] is True
    pre_auth = login_data["pre_auth_token"]

    enrol_res = api_client.post("/api/v1/auth/mfa/enrol/", {"pre_auth_token": pre_auth}, format="json")
    assert enrol_res.status_code == status.HTTP_200_OK
    secret = enrol_res.json()["secret"]
    assert enrol_res.json()["qr_code_uri"].startswith("otpauth://totp/")

    totp = pyotp.TOTP(secret)
    verify_res = api_client.post(
        "/api/v1/auth/mfa/verify/",
        {"pre_auth_token": pre_auth, "code": totp.now()},
        format="json",
    )
    assert verify_res.status_code == status.HTTP_200_OK
    body = verify_res.json()
    return body["tokens"], body["recovery_codes"], totp, pre_auth


@pytest.mark.django_db
class TestPhase3StaffMfaSecurity:

    def test_mfa_mandatory_enforced_defaults_to_false(self):
        assert settings.MFA_MANDATORY_ENFORCED is False

    @override_settings(MFA_MANDATORY_ENFORCED=True)
    def test_enrollment_recovery_codes_and_challenge_reuse_blocked(self):
        cache.clear()
        client = APIClient()
        staff = _make_staff_user("mfa.enroll@driverxtra.local")

        tokens, recovery_codes, totp, used_pre_auth = _enrol_via_login_flow(client, staff.email)

        staff.refresh_from_db()
        assert staff.has_mfa_enabled is True
        assert staff.staff_profile.totp_enrolled_at is not None
        assert len(recovery_codes) == 10
        assert len(set(recovery_codes)) == 10

        # Plaintext codes must never be stored in DB or audit log
        stored_hashes = list(StaffRecoveryCode.objects.filter(user=staff).values_list("code_hash", flat=True))
        assert len(stored_hashes) == 10
        for code in recovery_codes:
            assert code not in stored_hashes
        for entry in AuditLog.objects.filter(resource_id=str(staff.id)):
            meta_text = str(entry.metadata)
            assert staff.staff_profile.get_totp_secret() not in meta_text
            for code in recovery_codes:
                assert code not in meta_text

        # JWT carries verified MFA claim and 15-min lifetime
        access_payload = jwt.decode(tokens["access"], settings.SECRET_KEY, algorithms=["HS256"])
        assert access_payload.get("mfa") is True
        assert 890 <= (access_payload["exp"] - access_payload["iat"]) <= 910

        # Used enrollment pre_auth_token cannot be reused for enrol or verify
        re_enrol = client.post("/api/v1/auth/mfa/enrol/", {"pre_auth_token": used_pre_auth}, format="json")
        assert re_enrol.status_code == status.HTTP_400_BAD_REQUEST
        re_verify = client.post(
            "/api/v1/auth/mfa/verify/",
            {"pre_auth_token": used_pre_auth, "code": totp.now()},
            format="json",
        )
        assert re_verify.status_code == status.HTTP_400_BAD_REQUEST

    @override_settings(MFA_MANDATORY_ENFORCED=True)
    def test_authenticated_enrol_cannot_overwrite_active_mfa_and_rotation_requires_reauth(self):
        cache.clear()
        client = APIClient()
        staff = _make_staff_user("mfa.rotate@driverxtra.local")

        old_tokens, _, old_totp, _ = _enrol_via_login_flow(client, staff.email)
        staff.refresh_from_db()
        old_secret = staff.staff_profile.get_totp_secret()

        # Authenticated session without re-auth cannot overwrite active MFA
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_tokens['access']}")
        unconfirmed = client.post("/api/v1/auth/mfa/enrol/", {}, format="json")
        assert unconfirmed.status_code == status.HTTP_403_FORBIDDEN

        wrong_reauth = client.post("/api/v1/auth/mfa/enrol/", {"password": "WrongPassword!"}, format="json")
        assert wrong_reauth.status_code == status.HTTP_400_BAD_REQUEST

        staff.refresh_from_db()
        assert staff.has_mfa_enabled is True
        assert staff.staff_profile.get_totp_secret() == old_secret

        # Valid password stages pending secret without disabling current TOTP until verified
        stage_res = client.post("/api/v1/auth/mfa/enrol/", {"password": PASSWORD}, format="json")
        assert stage_res.status_code == status.HTTP_200_OK
        assert stage_res.json()["rotation_pending"] is True
        new_secret = stage_res.json()["secret"]
        assert new_secret != old_secret

        staff.refresh_from_db()
        assert staff.has_mfa_enabled is True
        assert staff.staff_profile.get_totp_secret() == old_secret
        assert staff.staff_profile.get_pending_totp_secret() == new_secret

        # Old TOTP code cannot activate pending rotation
        wrong_confirm = client.post("/api/v1/auth/mfa/verify/", {"code": old_totp.now()}, format="json")
        assert wrong_confirm.status_code == status.HTTP_400_BAD_REQUEST

        # Valid new TOTP promotes secret, revokes prior sessions, returns fresh tokens
        new_totp = pyotp.TOTP(new_secret)
        rotate_ok = client.post("/api/v1/auth/mfa/verify/", {"code": new_totp.now()}, format="json")
        assert rotate_ok.status_code == status.HTTP_200_OK
        new_tokens = rotate_ok.json()["tokens"]

        staff.refresh_from_db()
        assert staff.staff_profile.get_totp_secret() == new_secret
        assert staff.staff_profile.pending_totp_secret == ""
        assert staff.session_version >= 1

        # Old access and refresh tokens are rejected
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {old_tokens['access']}")
        assert client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED
        assert client.post("/api/v1/auth/token/refresh/", {"refresh": old_tokens["refresh"]}, format="json").status_code == status.HTTP_401_UNAUTHORIZED

        # Fresh rotated tokens work
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {new_tokens['access']}")
        assert client.get("/api/v1/users/me/").status_code == status.HTTP_200_OK

    @override_settings(MFA_MANDATORY_ENFORCED=True)
    def test_bruteforce_exhaustion_invalidates_pre_auth_challenge_and_throttles(self):
        cache.clear()
        client = APIClient()
        staff = _make_staff_user("mfa.brute@driverxtra.local")
        _, _, totp, _ = _enrol_via_login_flow(client, staff.email)

        login_res = client.post("/api/v1/auth/login/", {"email": staff.email, "password": PASSWORD}, format="json")
        pre_auth = login_res.json()["pre_auth_token"]
        bad_code = "000000" if totp.now() != "000000" else "999999"

        for idx in range(4):
            res = client.post("/api/v1/auth/mfa/verify/", {"pre_auth_token": pre_auth, "code": bad_code}, format="json")
            assert res.status_code == status.HTTP_400_BAD_REQUEST, f"attempt {idx}"
            assert res.json().get("code") != "MFA_CHALLENGE_EXHAUSTED"

        # 5th bad attempt exhausts the challenge
        res_5 = client.post("/api/v1/auth/mfa/verify/", {"pre_auth_token": pre_auth, "code": bad_code}, format="json")
        assert res_5.status_code == status.HTTP_400_BAD_REQUEST
        assert res_5.json().get("code") == "MFA_CHALLENGE_EXHAUSTED"

        # Even a valid TOTP code on the exhausted token is rejected
        res_6 = client.post("/api/v1/auth/mfa/verify/", {"pre_auth_token": pre_auth, "code": totp.now()}, format="json")
        assert res_6.status_code == status.HTTP_400_BAD_REQUEST

        # Verify dedicated MFA throttle enforces 5/minute limit when configured
        throttled_rates = dict(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], mfa_verify="5/minute")
        throttled_rf = dict(settings.REST_FRAMEWORK, DEFAULT_THROTTLE_RATES=throttled_rates)
        fresh_pre = client.post("/api/v1/auth/login/", {"email": staff.email, "password": PASSWORD}, format="json").json()["pre_auth_token"]
        with override_settings(REST_FRAMEWORK=throttled_rf):
            statuses = [
                client.post("/api/v1/auth/mfa/verify/", {"pre_auth_token": fresh_pre, "code": bad_code}, format="json").status_code
                for _ in range(6)
            ]
        assert 429 in statuses

    @override_settings(MFA_MANDATORY_ENFORCED=True)
    def test_recovery_code_single_use_and_regeneration_revokes_sessions(self):
        cache.clear()
        client = APIClient()
        staff = _make_staff_user("mfa.recovery@driverxtra.local")
        tokens_1, codes_1, totp, _ = _enrol_via_login_flow(client, staff.email)

        # Sign in using first recovery code
        login_res = client.post("/api/v1/auth/login/", {"email": staff.email, "password": PASSWORD}, format="json")
        pre_auth_1 = login_res.json()["pre_auth_token"]
        rec_login = client.post(
            "/api/v1/auth/mfa/verify/",
            {"pre_auth_token": pre_auth_1, "recovery_code": codes_1[0]},
            format="json",
        )
        assert rec_login.status_code == status.HTTP_200_OK
        assert rec_login.json()["user"]["mfa_recovery_codes_remaining"] == 9
        tokens_2 = rec_login.json()["tokens"]

        # Same recovery code cannot be reused
        login_res_2 = client.post("/api/v1/auth/login/", {"email": staff.email, "password": PASSWORD}, format="json")
        pre_auth_2 = login_res_2.json()["pre_auth_token"]
        reuse_res = client.post(
            "/api/v1/auth/mfa/verify/",
            {"pre_auth_token": pre_auth_2, "recovery_code": codes_1[0]},
            format="json",
        )
        assert reuse_res.status_code == status.HTTP_400_BAD_REQUEST

        # Regenerating recovery codes requires confirmation
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens_2['access']}")
        unconfirmed = client.post("/api/v1/auth/mfa/recovery-codes/regenerate/", {}, format="json")
        assert unconfirmed.status_code == status.HTTP_400_BAD_REQUEST

        regen_res = client.post(
            "/api/v1/auth/mfa/recovery-codes/regenerate/",
            {"code": totp.now()},
            format="json",
        )
        assert regen_res.status_code == status.HTTP_200_OK
        codes_2 = regen_res.json()["recovery_codes"]
        assert len(codes_2) == 10
        assert set(codes_1).isdisjoint(set(codes_2))

        # Previous access and refresh tokens revoked
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens_1['access']}")
        assert client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {tokens_2['access']}")
        assert client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED
        assert client.post("/api/v1/auth/token/refresh/", {"refresh": tokens_2["refresh"]}, format="json").status_code == status.HTTP_401_UNAUTHORIZED

        # Unused code from batch 1 is now invalid; code from batch 2 works
        client.credentials()
        pre_auth_3 = client.post("/api/v1/auth/login/", {"email": staff.email, "password": PASSWORD}, format="json").json()["pre_auth_token"]
        assert client.post(
            "/api/v1/auth/mfa/verify/",
            {"pre_auth_token": pre_auth_3, "recovery_code": codes_1[1]},
            format="json",
        ).status_code == status.HTTP_400_BAD_REQUEST
        assert client.post(
            "/api/v1/auth/mfa/verify/",
            {"pre_auth_token": pre_auth_3, "recovery_code": codes_2[0]},
            format="json",
        ).status_code == status.HTTP_200_OK

    def test_stale_non_mfa_tokens_rejected_when_enforced_while_buyer_session_preserved(self):
        cache.clear()
        client = APIClient()
        # Dual-role user (STAFF + BUYER) and pure staff user obtain tokens while enforcement is disabled
        dual_user = _make_staff_user("mfa.dual@driverxtra.local", staff_role_code="FINANCE_OFFICER")
        dual_user.add_role(RoleChoices.BUYER)

        pure_staff = _make_staff_user("mfa.stale@driverxtra.local", staff_role_code="FINANCE_OFFICER")

        dual_login = client.post("/api/v1/auth/login/", {"email": dual_user.email, "password": PASSWORD}, format="json").json()
        stale_staff_tokens = dual_login["tokens"]

        # Switch dual user into BUYER role while enforcement is disabled
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {stale_staff_tokens['access']}")
        buyer_switch = client.post(
            "/api/v1/auth/switch-role/",
            {"role": RoleChoices.BUYER},
            format="json",
        )
        assert buyer_switch.status_code == status.HTTP_200_OK
        buyer_tokens = buyer_switch.json()["tokens"]

        pure_tokens = client.post("/api/v1/auth/login/", {"email": pure_staff.email, "password": PASSWORD}, format="json").json()["tokens"]

        # Turn enforcement ON
        with override_settings(MFA_MANDATORY_ENFORCED=True):
            # 1. Stale STAFF access and refresh tokens rejected
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {pure_tokens['access']}")
            assert client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED
            assert client.post("/api/v1/auth/token/refresh/", {"refresh": pure_tokens["refresh"]}, format="json").status_code == status.HTTP_401_UNAUTHORIZED

            # 2. Dual user's active BUYER session still works & refreshes as BUYER
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {buyer_tokens['access']}")
            me_buyer = client.get("/api/v1/users/me/")
            assert me_buyer.status_code == status.HTTP_200_OK
            assert me_buyer.json()["active_role"] == "BUYER"

            buyer_refresh = client.post("/api/v1/auth/token/refresh/", {"refresh": buyer_tokens["refresh"]}, format="json")
            assert buyer_refresh.status_code == status.HTTP_200_OK
            refreshed_payload = jwt.decode(buyer_refresh.json()["access"], settings.SECRET_KEY, algorithms=["HS256"])
            assert refreshed_payload.get("active_role") == "BUYER"
            assert "mfa" not in refreshed_payload

            # 3. Dual user's non-MFA BUYER token CANNOT switch back to STAFF or ADMIN
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {buyer_refresh.json()['access']}")
            escalate_res = client.post("/api/v1/auth/switch-role/", {"role": RoleChoices.STAFF}, format="json")
            assert escalate_res.status_code == status.HTTP_403_FORBIDDEN

    def test_admin_mfa_reset_governance_revocation_and_last_admin_safeguard(self):
        cache.clear()
        client = APIClient()
        admin_1 = _make_staff_user("mfa.admin1@driverxtra.local", staff_role_code="VERIFICATION_OFFICER", is_admin=True)
        staff_target = _make_staff_user("mfa.target@driverxtra.local", staff_role_code="SUPPORT_AGENT")

        # Enrol staff target first under enforcement
        with override_settings(MFA_MANDATORY_ENFORCED=True):
            target_tokens, target_codes, _, _ = _enrol_via_login_flow(client, staff_target.email)

        # Admin_1 without MFA cannot reset anyone (even when enforcement is False)
        admin1_unverified_tokens = client.post(
            "/api/v1/auth/login/",
            {"email": admin_1.email, "password": PASSWORD},
            format="json",
        ).json()["tokens"]
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin1_unverified_tokens['access']}")
        assert client.post(f"/api/v1/admin/staff/{staff_target.id}/mfa/reset/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN

        # Non-admin staff with MFA cannot call admin MFA reset
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {target_tokens['access']}")
        assert client.post(f"/api/v1/admin/staff/{admin_1.id}/mfa/reset/", {}, format="json").status_code == status.HTTP_403_FORBIDDEN

        # Enrol admin_1 with MFA -> gets MFA-verified JWT
        client.credentials()
        with override_settings(MFA_MANDATORY_ENFORCED=True):
            admin1_tokens, _, _, _ = _enrol_via_login_flow(client, admin_1.email)

            client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin1_tokens['access']}")
            # Self-reset blocked
            self_reset = client.post(f"/api/v1/admin/staff/{admin_1.id}/mfa/reset/", {}, format="json")
            assert self_reset.status_code == status.HTTP_400_BAD_REQUEST

            # Reset target staff MFA
            reset_res = client.post(
                f"/api/v1/admin/staff/{staff_target.id}/mfa/reset/",
                {"reason": "Device replaced"},
                format="json",
            )
            assert reset_res.status_code == status.HTTP_200_OK
            assert reset_res.json()["staff_member"]["has_mfa_enabled"] is False

            # Target credentials & recovery codes cleared and existing sessions revoked
            staff_target.refresh_from_db()
            assert staff_target.has_mfa_enabled is False
            assert staff_target.staff_profile.totp_secret == ""
            assert StaffRecoveryCode.objects.filter(user=staff_target, used_at__isnull=True, revoked_at__isnull=True).count() == 0

            client.credentials(HTTP_AUTHORIZATION=f"Bearer {target_tokens['access']}")
            assert client.get("/api/v1/users/me/").status_code == status.HTTP_401_UNAUTHORIZED
            assert client.post("/api/v1/auth/token/refresh/", {"refresh": target_tokens["refresh"]}, format="json").status_code == status.HTTP_401_UNAUTHORIZED

            # Target next login requires fresh MFA enrollment
            client.credentials()
            next_login = client.post("/api/v1/auth/login/", {"email": staff_target.email, "password": PASSWORD}, format="json")
            assert next_login.status_code == status.HTTP_200_OK
            assert next_login.json()["mfa_enrollment_required"] is True

            # Audit entry recorded without leaking secrets/codes
            audit_qs = AuditLog.objects.filter(event_type="staff.mfa.reset", resource_id=str(staff_target.id))
            assert audit_qs.exists()
            assert target_codes[0] not in str(audit_qs.first().metadata)

        # Last-usable-admin safeguard + multi-admin reset
        client.credentials()
        with override_settings(MFA_MANDATORY_ENFORCED=True):
            admin_2 = _make_staff_user("mfa.admin2@driverxtra.local", staff_role_code="VERIFICATION_OFFICER", is_admin=True)
            _enrol_via_login_flow(client, admin_2.email)

            # While admin_1 and admin_2 are both active MFA admins, admin_1 can reset admin_2
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {admin1_tokens['access']}")
            multi_admin_reset = client.post(
                f"/api/v1/admin/staff/{admin_2.id}/mfa/reset/",
                {"reason": "Second admin hardware swap"},
                format="json",
            )
            assert multi_admin_reset.status_code == status.HTTP_200_OK

            # Re-enroll admin_2, then suspend admin_1 so admin_2 is the sole active usable admin
            client.credentials()
            _enrol_via_login_flow(client, admin_2.email)
            User.objects.filter(pk=admin_1.pk).update(is_active=False, status=AccountStatusChoices.SUSPENDED)

            helper_admin = _make_staff_user("mfa.helper@driverxtra.local", is_admin=True)
            _enrol_via_login_flow(client, helper_admin.email)
            helper_admin.refresh_from_db()
            _ = helper_admin.has_mfa_enabled  # cache enrolled profile before deactivating in DB
            User.objects.filter(pk=helper_admin.pk).update(is_active=False, status=AccountStatusChoices.SUSPENDED)

            client.force_authenticate(user=helper_admin)
            last_res = client.post(f"/api/v1/admin/staff/{admin_2.id}/mfa/reset/", {}, format="json")
            assert last_res.status_code == status.HTTP_400_BAD_REQUEST
            assert "last usable platform administrator" in last_res.json()["error"].lower()

    @override_settings(MFA_MANDATORY_ENFORCED=True)
    def test_standard_roles_unaffected_when_mandatory_mfa_enforced(self):
        cache.clear()
        client = APIClient()
        for role_code in (RoleChoices.BUYER, RoleChoices.SELLER, RoleChoices.WORKSHOP):
            std_user = _make_standard_user(f"std.{role_code.lower()}@driverxtra.local", role=role_code)
            res = client.post("/api/v1/auth/login/", {"email": std_user.email, "password": PASSWORD}, format="json")
            assert res.status_code == status.HTTP_200_OK
            data = res.json()
            assert data.get("mfa_required") is False
            assert "tokens" in data
            client.credentials(HTTP_AUTHORIZATION=f"Bearer {data['tokens']['access']}")
            assert client.get("/api/v1/users/me/").status_code == status.HTTP_200_OK
            assert client.post("/api/v1/auth/token/refresh/", {"refresh": data["tokens"]["refresh"]}, format="json").status_code == status.HTTP_200_OK

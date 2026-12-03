"""Account-status-aware JWT authentication and token refresh.

Enforces account status on every authenticated request and on every token refresh:
users whose status is SUSPENDED or DEACTIVATED (or whose ``is_active`` is False) are
rejected even if they still hold a previously issued access or refresh token.
PENDING accounts are not blocked here; login already requires an ACTIVE status.

Also re-applies the documented 15-minute access-token lifetime for staff and admin
accounts when an access token is obtained through token refresh (docs/auth-design.md §4).

Session-version revocation: every issued JWT carries the user's ``session_version`` as the
``sv`` claim. A database trigger increments the version whenever the account becomes unusable,
by any update path, so tokens issued before a suspension stay invalid after reactivation.
Tokens without ``sv`` (issued before migration 0011) are treated as version 0.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

STAFF_ACCESS_TOKEN_LIFETIME = timedelta(minutes=15)
MFA_VERIFIED_CLAIM = 'mfa'
MFA_REQUIRED_MESSAGE = "Two-factor authentication verification is required for staff and administrator sessions."


def _blocked_statuses():
    from apps.identity.models import AccountStatusChoices
    return (AccountStatusChoices.SUSPENDED, AccountStatusChoices.DEACTIVATED)


def is_account_usable(user) -> bool:
    """True if the account may authenticate (active flag set and not suspended/deactivated)."""
    if user is None or not getattr(user, 'is_active', False):
        return False
    return getattr(user, 'status', None) not in _blocked_statuses()


def account_unusable_message(user) -> str:
    status_value = (getattr(user, 'status', '') or 'inactive').lower()
    if getattr(user, 'is_active', True) is False and status_value == 'active':
        status_value = 'inactive'
    return f"Account is currently {status_value}. Please contact support."


SESSION_VERSION_CLAIM = 'sv'
SESSION_REVOKED_MESSAGE = "Session revoked. Please log in again."


def claimed_session_version(claims):
    """Session version carried by a token or signed payload; a missing claim means version 0.

    Returns None for a malformed value so that callers reject it.
    """
    value = claims.get(SESSION_VERSION_CLAIM, 0)
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def session_version_matches(user, claims) -> bool:
    """True if the token/payload session version equals the user's current session version."""
    claimed = claimed_session_version(claims)
    return claimed is not None and claimed == (getattr(user, 'session_version', 0) or 0)


def stamp_session_version(refresh, user):
    """Add the user's current session version to a refresh token.

    Call before deriving ``refresh.access_token`` so the access token copies the claim.
    """
    refresh[SESSION_VERSION_CLAIM] = user.session_version
    return refresh


def user_authentication_rule(user) -> bool:
    """SimpleJWT USER_AUTHENTICATION_RULE: applied on token refresh."""
    return is_account_usable(user)


def requires_short_lived_access(user, active_role=None) -> bool:
    """Same staff/admin condition used at login and MFA verification."""
    from apps.identity.models import RoleChoices
    is_staff_or_admin = (
        user.is_staff
        or user.is_superuser
        or user.has_role(RoleChoices.STAFF)
        or user.has_role(RoleChoices.ADMIN)
    )
    return bool(is_staff_or_admin or active_role in (RoleChoices.STAFF, RoleChoices.ADMIN))


def bind_token_active_role(user, claims):
    """Validate and bind any 'active_role' JWT claim onto ``user._token_active_role``.

    Raises AuthenticationFailed if the claim is non-empty and the user no longer
    holds that role, or is malformed. Returns the normalized role or None.
    """
    from apps.identity.models import RoleChoices

    claimed_role = claims.get('active_role') if hasattr(claims, 'get') else None
    if claimed_role is None:
        return None
    if not isinstance(claimed_role, str):
        raise AuthenticationFailed(SESSION_REVOKED_MESSAGE, code="session_revoked")
    if not claimed_role.strip():
        return None
    norm_role = RoleChoices.normalize_role(claimed_role)
    if not user.has_role(norm_role):
        raise AuthenticationFailed(SESSION_REVOKED_MESSAGE, code="session_revoked")
    user._token_active_role = norm_role
    return norm_role


def requires_mfa_for_token(user, active_role=None) -> bool:
    """True when an active token context requires MFA verification (STAFF or ADMIN)."""
    from apps.identity.models import RoleChoices

    if active_role is not None:
        return RoleChoices.normalize_role(active_role) in (RoleChoices.STAFF, RoleChoices.ADMIN)
    return bool(
        user.is_staff
        or user.is_superuser
        or user.has_role(RoleChoices.STAFF)
        or user.has_role(RoleChoices.ADMIN)
    )


def token_has_verified_mfa(user, claims) -> bool:
    """True if user currently has MFA enabled and token claims confirm MFA verification."""
    return bool(
        getattr(user, 'has_mfa_enabled', False)
        and claims is not None
        and hasattr(claims, 'get')
        and claims.get(MFA_VERIFIED_CLAIM) is True
    )


def revoke_user_sessions(user) -> int:
    """Atomically bumps session_version and blacklists all outstanding refresh tokens."""
    from rest_framework_simplejwt.token_blacklist.models import OutstandingToken, BlacklistedToken

    new_version = user.bump_session_version()
    for outstanding in OutstandingToken.objects.filter(user=user):
        BlacklistedToken.objects.get_or_create(token=outstanding)
    return new_version


def issue_jwt_pair_for_user(user, active_role=None, mfa_verified: bool = False) -> dict:
    """Issues an authoritative access/refresh JWT pair with session_version, role, and MFA claims."""
    from apps.identity.models import RoleChoices

    resolved_role = (
        RoleChoices.normalize_role(active_role)
        if active_role
        else user.get_default_role()
    )
    effective_mfa = bool(mfa_verified and getattr(user, 'has_mfa_enabled', False))

    refresh = RefreshToken.for_user(user)
    stamp_session_version(refresh, user)
    refresh['email'] = user.email
    refresh['roles'] = user.roles
    refresh['full_name'] = user.full_name
    refresh['active_role'] = resolved_role
    if effective_mfa:
        refresh[MFA_VERIFIED_CLAIM] = True

    access = refresh.access_token
    access['email'] = user.email
    access['roles'] = user.roles
    access['full_name'] = user.full_name
    access['active_role'] = resolved_role
    if effective_mfa:
        access[MFA_VERIFIED_CLAIM] = True

    if requires_short_lived_access(user, resolved_role):
        access.set_exp(lifetime=STAFF_ACCESS_TOKEN_LIFETIME)

    return {
        'active_role': resolved_role,
        'tokens': {
            'access': str(access),
            'refresh': str(refresh),
        },
    }


class StatusAwareJWTAuthentication(JWTAuthentication):
    """JWTAuthentication enforcing account usability, session_version, active_role, and staff MFA."""

    def get_user(self, validated_token):
        user = super().get_user(validated_token)
        if not is_account_usable(user):
            raise AuthenticationFailed(account_unusable_message(user), code="account_inactive")
        if not session_version_matches(user, validated_token):
            raise AuthenticationFailed(SESSION_REVOKED_MESSAGE, code="session_revoked")
        active_role = bind_token_active_role(user, validated_token)
        if getattr(settings, 'MFA_MANDATORY_ENFORCED', False) and requires_mfa_for_token(user, active_role):
            if not token_has_verified_mfa(user, validated_token):
                raise AuthenticationFailed(MFA_REQUIRED_MESSAGE, code="mfa_required")
        return user

from rest_framework.throttling import SimpleRateThrottle
from apps.identity.models import User, RoleChoices


class AuthRateThrottle(SimpleRateThrottle):
    """Scoped rate throttle applying stricter limits for staff and administrator logins."""
    scope = 'login'

    def get_cache_key(self, request, view):
        email = request.data.get('email', '').strip().lower()
        if email:
            user = User.objects.filter(email=email).first()
            if user and (user.is_staff or user.has_role(RoleChoices.ADMIN) or user.has_role(RoleChoices.STAFF)):
                self.scope = 'staff_login'
            else:
                self.scope = 'login'
        else:
            self.scope = 'login'

        ident = self.get_ident(request)
        return self.cache_format % {
            'scope': self.scope,
            'ident': f"{ident}:{email}" if email else ident,
        }


class PasswordResetRateThrottle(SimpleRateThrottle):
    """Scoped rate throttle applying stricter limits for staff and administrator password resets."""
    scope = 'password_reset'

    def get_cache_key(self, request, view):
        email = request.data.get('email', '').strip().lower()
        if email:
            user = User.objects.filter(email=email).first()
            if user and (user.is_staff or user.has_role(RoleChoices.ADMIN) or user.has_role(RoleChoices.STAFF)):
                self.scope = 'staff_password_reset'
            else:
                self.scope = 'password_reset'
        else:
            self.scope = 'password_reset'

        ident = self.get_ident(request)
        return self.cache_format % {
            'scope': self.scope,
            'ident': f"{ident}:{email}" if email else ident,
        }


class MFARateThrottle(SimpleRateThrottle):
    """Dedicated rate throttle for MFA enrollment, verification, rotation, and recovery actions."""
    scope = 'mfa_verify'

    def allow_request(self, request, view):
        self.scope = getattr(view, 'mfa_throttle_scope', 'mfa_verify')
        return super().allow_request(request, view)

    def get_rate(self):
        from django.conf import settings
        rates = settings.REST_FRAMEWORK.get('DEFAULT_THROTTLE_RATES', {})
        return rates.get(self.scope, '5/minute')

    def get_cache_key(self, request, view):
        self.scope = getattr(view, 'mfa_throttle_scope', 'mfa_verify')
        ident = self.get_ident(request)
        user_ident = None

        if getattr(request, 'user', None) and request.user.is_authenticated:
            user_ident = str(request.user.id)
        else:
            pre_auth_token = (
                request.data.get('pre_auth_token')
                or request.headers.get('X-MFA-Token', '')
            )
            if isinstance(pre_auth_token, str) and pre_auth_token.strip():
                from django.core import signing
                try:
                    payload = signing.loads(pre_auth_token.strip(), salt='driverxtra.mfa', max_age=300)
                    if payload.get('user_id'):
                        user_ident = str(payload['user_id'])
                except Exception:
                    user_ident = None

        key_ident = f"{user_ident}:{ident}" if user_ident else ident
        return self.cache_format % {
            'scope': self.scope,
            'ident': key_ident,
        }

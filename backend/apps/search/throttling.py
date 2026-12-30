from django.conf import settings
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from platform_core.regional.geo import _extract_client_ip


class SearchAnonRateThrottle(AnonRateThrottle):
    """Rate throttle scoped specifically to anonymous requests on POST /api/search/v1/query.

    Ignores spoofed X-Forwarded-For headers unless REMOTE_ADDR matches TRUSTED_PROXY_IPS/CIDRS.
    """

    scope = 'search_anon'

    def get_rate(self):
        rates = getattr(settings, 'REST_FRAMEWORK', {}).get('DEFAULT_THROTTLE_RATES', {})
        return rates.get(self.scope, '30/minute')

    def get_ident(self, request):
        ip = _extract_client_ip(request)
        if ip:
            return ip
        return request.META.get('REMOTE_ADDR') or 'unknown'


class SearchUserRateThrottle(UserRateThrottle):
    """Rate throttle scoped specifically to signed-in users on POST /api/search/v1/query."""

    scope = 'search_user'

    def get_rate(self):
        rates = getattr(settings, 'REST_FRAMEWORK', {}).get('DEFAULT_THROTTLE_RATES', {})
        return rates.get(self.scope, '120/minute')

    def get_cache_key(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return None
        return self.cache_format % {
            'scope': self.scope,
            'ident': request.user.pk,
        }

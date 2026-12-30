"""URL Configuration for DriverXtra backend."""

from django.contrib import admin
from django.urls import path, include
from common.views import HealthCheckView

urlpatterns = [
    # Administration
    path('admin/', admin.site.urls),

    # Health check
    path('api/health/', HealthCheckView.as_view(), name='health-check'),

    # Phase 1: Authentication, Users & RBAC
    path('api/v1/', include('apps.identity.urls')),

    # Phase 1: Organisations & Tenant Management
    path('api/v1/', include('apps.organisations.urls')),

    # Phase 2: Seller Onboarding & Verification
    path('api/v1/', include('apps.onboarding.urls')),

    # Phase 2: Vehicle & Parts Catalogue
    path('api/v1/', include('apps.catalogue.urls')),

    # Phase 2: Personal Vehicle Garage
    path('api/v1/', include('apps.garage.urls')),

    # Marketplace: Vehicle & Spare Parts Submissions, Approvals & Public Browse
    path('api/v1/marketplace/', include('apps.marketplace.urls')),

    # Notifications: in-app notifications generated from audit events
    path('api/v1/', include('apps.notifications.urls')),

    # Phase 6: Workshop Services, Bookings & Quotations
    path('api/v1/workshops/', include('apps.workshops.urls')),

    # Phase 4: Customer Support & Ticketing System
    path('api/v1/support/', include('apps.support.urls')),

    # Platform Core: Regional Configuration & Multi-Country Specifications
    path('api/v1/regions/', include('platform_core.regional.urls')),

    # R1 Commercial control plane: SKUs, country gates, role profiles, rates, quotes
    path('api/v1/', include('apps.commercial.urls')),

    # DX-SRCH-001: Unified search hierarchy, partner acquisition, referrals & commission assurance
    path('api/search/v1/', include('apps.search.urls')),
    path('api/partners/v1/', include('apps.search.partner_urls')),
    path('api/referrals/v1/', include('apps.search.referral_urls')),
    path('api/commerce/v1/', include('apps.search.commerce_urls')),
    path('api/finance/v1/', include('apps.search.finance_urls')),
]

# Serve media files in development / test environments
from django.conf import settings
from django.conf.urls.static import static

if settings.DEBUG or settings.IS_TESTING:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

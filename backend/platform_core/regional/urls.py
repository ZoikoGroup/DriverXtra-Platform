"""URL routing for platform regional configuration and IP detection."""

from django.urls import path
from .api import AdminRegionalReadinessView, RegionalConfigListView, RegionalDetectView

urlpatterns = [
    path('', RegionalConfigListView.as_view(), name='regional-config-list'),
    path('detect/', RegionalDetectView.as_view(), name='regional-config-detect'),
    path('admin/readiness/', AdminRegionalReadinessView.as_view(), name='regional-admin-readiness'),
]

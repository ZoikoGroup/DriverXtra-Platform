from django.urls import path, re_path

from .views import (
    DiscoveryRunInternalView,
    PartnerOfferIngestView,
    PartnerOfferWithdrawView,
    SearchContractSchemaView,
    SearchObservabilityView,
    SearchQueryView,
    SourceAccessPolicyKillSwitchView,
    SourceAccessPolicyListCreateView,
    SourcingRequestCreateView,
    SourcingRequestDetailView,
    SourcingRequestOptOutView,
)

urlpatterns = [
    re_path(r'^query/?$', SearchQueryView.as_view(), name='search-v1-query'),
    re_path(r'^sourcing-requests/?$', SourcingRequestCreateView.as_view(), name='search-v1-sourcing-create'),
    path('sourcing-requests/<str:request_id>/', SourcingRequestDetailView.as_view(), name='search-v1-sourcing-detail'),
    path('sourcing-requests/<str:request_id>/opt-out/', SourcingRequestOptOutView.as_view(), name='search-v1-sourcing-opt-out'),
    re_path(r'^discovery-runs/?$', DiscoveryRunInternalView.as_view(), name='search-v1-discovery-runs'),
    re_path(r'^source-policies/?$', SourceAccessPolicyListCreateView.as_view(), name='search-v1-source-policies'),
    path('source-policies/<uuid:id>/kill-switch/', SourceAccessPolicyKillSwitchView.as_view(), name='search-v1-source-kill-switch'),
    re_path(r'^partner-offers/ingest/?$', PartnerOfferIngestView.as_view(), name='search-v1-partner-offer-ingest'),
    path('partner-offers/<uuid:id>/withdraw/', PartnerOfferWithdrawView.as_view(), name='search-v1-partner-offer-withdraw'),
    re_path(r'^observability/?$', SearchObservabilityView.as_view(), name='search-v1-observability'),
    re_path(r'^schema/?$', SearchContractSchemaView.as_view(), name='search-v1-schema'),
]

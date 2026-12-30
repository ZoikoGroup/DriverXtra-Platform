from django.urls import path, re_path

from .views import (
    DiscoveryCandidateContactView,
    DiscoveryCandidateListView,
    DiscoveryCandidateQualifyView,
    DiscoveryCandidateSuppressView,
    PartnerAgreementListCreateView,
    PartnerAgreementTransitionView,
)

urlpatterns = [
    re_path(r'^discovery-candidates/?$', DiscoveryCandidateListView.as_view(), name='partners-v1-candidates'),
    re_path(r'^discovery-candidates/(?P<id>[0-9a-f-]+)/qualify/?$', DiscoveryCandidateQualifyView.as_view(), name='partners-v1-candidate-qualify'),
    re_path(r'^discovery-candidates/(?P<id>[0-9a-f-]+)/contact/?$', DiscoveryCandidateContactView.as_view(), name='partners-v1-candidate-contact'),
    re_path(r'^discovery-candidates/(?P<id>[0-9a-f-]+)/suppress/?$', DiscoveryCandidateSuppressView.as_view(), name='partners-v1-candidate-suppress'),
    re_path(r'^agreements/?$', PartnerAgreementListCreateView.as_view(), name='partners-v1-agreements'),
    re_path(r'^agreements/(?P<id>[0-9a-f-]+)/activate/?$', PartnerAgreementTransitionView.as_view(), name='partners-v1-agreement-activate'),
    re_path(r'^agreements/(?P<id>[0-9a-f-]+)/transition/?$', PartnerAgreementTransitionView.as_view(default_target_status=''), name='partners-v1-agreement-transition'),
]

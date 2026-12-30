from django.urls import re_path

from .views import (
    ConsentReceiptCreateView,
    ConsentReceiptWithdrawView,
    ReferralIntentCreateView,
)
from django.urls import path

urlpatterns = [
    re_path(r'^intents/?$', ReferralIntentCreateView.as_view(), name='referrals-v1-intents'),
    re_path(r'^consents/?$', ConsentReceiptCreateView.as_view(), name='referrals-v1-consents'),
    path('consents/<uuid:id>/withdraw/', ConsentReceiptWithdrawView.as_view(), name='referrals-v1-consent-withdraw'),
]

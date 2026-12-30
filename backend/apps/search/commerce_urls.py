from django.urls import re_path

from .views import PartnerTransactionEventWebhookView

urlpatterns = [
    re_path(r'^partner-events/?$', PartnerTransactionEventWebhookView.as_view(), name='commerce-v1-partner-events'),
]

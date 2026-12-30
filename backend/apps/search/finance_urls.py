from django.urls import path

from .views import CommissionLedgerDetailView, CommissionLedgerTransitionView

urlpatterns = [
    path('commissions/<str:ledger_entry_id>/', CommissionLedgerDetailView.as_view(), name='finance-v1-commission-detail'),
    path('commissions/<str:ledger_entry_id>/transition/', CommissionLedgerTransitionView.as_view(), name='finance-v1-commission-transition'),
]

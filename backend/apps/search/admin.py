from django.contrib import admin

from .models import (
    CommissionLedger,
    ConsentReceipt,
    DiscoveryCandidate,
    OutreachAttemptLog,
    OutreachSuppressionEntry,
    PartnerAgreement,
    PartnerOfferRef,
    PartnerTransactionEvent,
    ReferralAttribution,
    SearchIntentLog,
    SourceAccessPolicy,
    SourcingRequest,
)


@admin.register(SearchIntentLog)
class SearchIntentLogAdmin(admin.ModelAdmin):
    list_display = ('search_id', 'category', 'origin_market', 'coverage_status', 'policy_version', 'created_at')
    list_filter = ('category', 'origin_market', 'coverage_status')
    readonly_fields = ('search_id', 'created_at')


@admin.register(SourceAccessPolicy)
class SourceAccessPolicyAdmin(admin.ModelAdmin):
    list_display = ('host', 'source_class', 'access_method', 'is_active', 'kill_switch_engaged', 'expiry_at')
    list_filter = ('source_class', 'is_active', 'kill_switch_engaged')


@admin.register(PartnerAgreement)
class PartnerAgreementAdmin(admin.ModelAdmin):
    list_display = ('agreement_code', 'legal_entity_name', 'status', 'transaction_model', 'agreed_rate_bps', 'kyb_verified')
    list_filter = ('status', 'transaction_model', 'kyb_verified')


@admin.register(PartnerOfferRef)
class PartnerOfferRefAdmin(admin.ModelAdmin):
    list_display = ('external_offer_id', 'title', 'market_country', 'currency', 'status', 'rights_version')
    list_filter = ('market_country', 'status')


@admin.register(SourcingRequest)
class SourcingRequestAdmin(admin.ModelAdmin):
    list_display = ('request_id', 'category', 'market_country', 'status', 'opted_out', 'expires_at')
    list_filter = ('status', 'market_country', 'opted_out')


@admin.register(DiscoveryCandidate)
class DiscoveryCandidateAdmin(admin.ModelAdmin):
    list_display = ('candidate_id', 'normalized_name', 'canonical_domain', 'market_country', 'status')
    list_filter = ('status', 'market_country')


@admin.register(OutreachSuppressionEntry)
class OutreachSuppressionEntryAdmin(admin.ModelAdmin):
    list_display = ('canonical_domain', 'channel', 'reason', 'is_active', 'created_at')
    list_filter = ('reason', 'is_active', 'channel')


admin.site.register(OutreachAttemptLog)
admin.site.register(ConsentReceipt)
admin.site.register(ReferralAttribution)
admin.site.register(PartnerTransactionEvent)
admin.site.register(CommissionLedger)

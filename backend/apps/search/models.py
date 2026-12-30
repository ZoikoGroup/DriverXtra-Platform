"""Persistent orchestration, source-access, partner recruitment, consent, referral & commission models (DX-SRCH-001).

These models extend existing Catalogue, Marketplace, Workshops, Organisations, Onboarding,
Commercial, Audit, and Outbox systems without duplicating product/user/payment records.
"""

import hashlib
import hmac
import ipaddress
import re
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import models
from django.utils import timezone

from common.models import BaseUUIDModel


_IPV4_OR_HOST_RE = re.compile(r'^[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?)+$')


def normalize_domain(raw_host: str) -> str:
    host = (raw_host or '').strip().lower()
    if host.startswith(('http://', 'https://')):
        from urllib.parse import urlparse
        host = (urlparse(host).hostname or '').strip().lower()
    if ':' in host and not host.startswith('['):
        host = host.split(':', 1)[0]
    if host.startswith('www.'):
        host = host[4:]
    return host.rstrip('.')


class SearchRetentionClassChoices(models.TextChoices):
    SHORT = 'SHORT_7D', 'Short-term query analytics (7 days)'
    STANDARD = 'STANDARD_30D', 'Standard search history (30 days)'
    EXTENDED_AUDIT = 'EXTENDED_365D', 'Contract/consent audit retention (365 days)'


class SearchIntentLog(BaseUUIDModel):
    """Logical contract §10 SearchIntent + SearchCoverage snapshot (never stores unconsented raw PII)."""

    search_id = models.CharField(max_length=64, unique=True, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='search_intents',
    )
    anonymous_ref = models.CharField(max_length=128, blank=True, default='', db_index=True)
    raw_query = models.CharField(max_length=255)
    query_normalized = models.JSONField(default=dict, blank=True)
    intent_type = models.CharField(max_length=40, default='DISCOVERY_QUERY')
    category = models.CharField(max_length=40, default='ALL', db_index=True)
    locale = models.CharField(max_length=20, blank=True, default='')
    origin_market = models.CharField(max_length=10, blank=True, default='', db_index=True)
    destination_market = models.CharField(max_length=10, blank=True, default='')
    geo_scope = models.JSONField(default=dict, blank=True, help_text="Coarse geohash, city, postcode prefix, radius_km.")
    vehicle_fitment_key = models.CharField(max_length=128, blank=True, default='')
    filters = models.JSONField(default=dict, blank=True)
    policy_version = models.CharField(max_length=50, default='DX-SRCH-POL-1')
    threshold_version = models.CharField(max_length=50, default='DX-SRCH-COV-1')
    coverage_status = models.CharField(max_length=20, default='INSUFFICIENT', db_index=True)
    coverage_snapshot = models.JSONField(default=dict, blank=True)
    external_allowed = models.BooleanField(default=False)
    retention_class = models.CharField(
        max_length=20,
        choices=SearchRetentionClassChoices.choices,
        default=SearchRetentionClassChoices.STANDARD,
    )
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['origin_market', 'category', 'created_at']),
            models.Index(fields=['coverage_status', 'created_at']),
        ]

    def save(self, *args, **kwargs):
        if not self.expires_at:
            days = 7 if self.retention_class == SearchRetentionClassChoices.SHORT else (
                365 if self.retention_class == SearchRetentionClassChoices.EXTENDED_AUDIT else 30
            )
            self.expires_at = timezone.now() + timedelta(days=days)
        super().save(*args, **kwargs)


class SourceClassChoices(models.TextChoices):
    CONTRACTED_FEED = 'A_CONTRACTED_FEED', 'Class A: Contracted Supplier / Distributor Feed'
    LICENSED_API = 'B_LICENSED_API', 'Class B: Licensed Search / Discovery API'
    AUTHORIZED_CRAWL = 'C_AUTHORIZED_CRAWL', 'Class C: Open Public Website (Authorized Crawler)'


class SourceAccessMethodChoices(models.TextChoices):
    VENDOR_API = 'VENDOR_API', 'Signed Vendor API'
    SFTP_EDI = 'SFTP_EDI', 'SFTP / EDI Feed'
    WEBHOOK = 'WEBHOOK', 'Supplier Webhook'
    LICENSED_SEARCH_API = 'LICENSED_SEARCH_API', 'Provider-Approved Search API'
    CRAWLER = 'CRAWLER', 'Allowlisted Polite Crawler'


class SourceAccessPolicy(BaseUUIDModel):
    """§05.1 & §10 SourceAccessPolicy enforcing robots, terms, legal review, SSRF allowlist & kill switches."""

    name = models.CharField(max_length=200)
    host = models.CharField(max_length=255, unique=True, db_index=True)
    source_class = models.CharField(max_length=30, choices=SourceClassChoices.choices)
    access_method = models.CharField(max_length=30, choices=SourceAccessMethodChoices.choices)
    allowed_path_patterns = models.JSONField(default=list, blank=True)
    disallowed_path_patterns = models.JSONField(default=list, blank=True)
    allowable_purposes = models.JSONField(default=list, blank=True)
    fields_allowed = models.JSONField(default=list, blank=True)
    reuse_rights = models.JSONField(
        default=dict,
        blank=True,
        help_text="e.g. {'allow_images': False, 'metadata_only': True, 'allow_external_links': True}",
    )
    robots_snapshot = models.JSONField(default=dict, blank=True)
    robots_checked_at = models.DateTimeField(null=True, blank=True)
    user_agent = models.CharField(max_length=150, default='DriverXtraDiscoveryBot/1.0 (+https://driverxtra.com/bot)')
    legal_owner = models.CharField(max_length=150, blank=True, default='')
    source_terms_version = models.CharField(max_length=100, blank=True, default='')
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='approved_source_policies',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=False, db_index=True)
    kill_switch_engaged = models.BooleanField(default=False, db_index=True)
    crawl_budget_per_hour = models.PositiveIntegerField(default=30)
    min_delay_seconds = models.PositiveIntegerField(default=5)
    retention_days = models.PositiveIntegerField(default=30)
    expiry_at = models.DateTimeField(null=True, blank=True, db_index=True)
    audit_hash = models.CharField(max_length=64, blank=True, default='')

    class Meta:
        ordering = ['host']
        indexes = [
            models.Index(fields=['source_class', 'is_active', 'kill_switch_engaged']),
        ]

    def clean(self):
        super().clean()
        self.host = normalize_domain(self.host)
        if not self.host:
            raise DjangoValidationError({'host': 'SourceAccessPolicy host is required.'})
        try:
            ipaddress.ip_address(self.host.strip('[]'))
            raise DjangoValidationError({'host': 'Raw IP addresses are forbidden in SourceAccessPolicy hostnames.'})
        except ValueError:
            pass
        if self.host in ('localhost', 'localhost.localdomain') or self.host.endswith(('.local', '.internal', '.localhost')):
            raise DjangoValidationError({'host': 'Internal or loopback hostnames are forbidden.'})
        if not _IPV4_OR_HOST_RE.match(self.host):
            raise DjangoValidationError({'host': f"Invalid domain host '{self.host}'."})
        if self.is_active and (not self.source_terms_version or not self.legal_owner):
            raise DjangoValidationError(
                {'is_active': 'Cannot activate SourceAccessPolicy without legal_owner and source_terms_version.'}
            )
        if self.source_class == SourceClassChoices.AUTHORIZED_CRAWL and self.is_active and not self.approved_by_id:
            raise DjangoValidationError(
                {'is_active': 'Class C crawl policies require explicit approved_by reviewer.'}
            )

    def compute_audit_hash(self) -> str:
        raw = f"{self.host}|{self.source_class}|{self.access_method}|{self.source_terms_version}|{self.legal_owner}|{self.is_active}|{self.kill_switch_engaged}"
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def is_usable(self, at_time=None) -> bool:
        now = at_time or timezone.now()
        if not self.is_active or self.kill_switch_engaged:
            return False
        if self.expiry_at and self.expiry_at <= now:
            return False
        if self.source_class == SourceClassChoices.AUTHORIZED_CRAWL and not getattr(settings, 'SEARCH_PUBLIC_CRAWL_ENABLED', False):
            return False
        return True

    def save(self, *args, **kwargs):
        self.clean()
        self.audit_hash = self.compute_audit_hash()
        super().save(*args, **kwargs)


class PartnerAgreementStatusChoices(models.TextChoices):
    DRAFT = 'DRAFT', 'Draft'
    LEGAL_REVIEW = 'LEGAL_REVIEW', 'Legal Review'
    SIGNED = 'SIGNED', 'Signed'
    KYB_VERIFIED = 'KYB_VERIFIED', 'KYB Verified'
    MARKET_ENABLED = 'MARKET_ENABLED', 'Market Enabled'
    ACTIVE = 'ACTIVE', 'Active'
    SUSPENDED = 'SUSPENDED', 'Suspended'
    EXPIRED = 'EXPIRED', 'Expired'
    TERMINATED = 'TERMINATED', 'Terminated'


PARTNER_AGREEMENT_TRANSITIONS = {
    PartnerAgreementStatusChoices.DRAFT: {
        PartnerAgreementStatusChoices.LEGAL_REVIEW,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.LEGAL_REVIEW: {
        PartnerAgreementStatusChoices.SIGNED,
        PartnerAgreementStatusChoices.DRAFT,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.SIGNED: {
        PartnerAgreementStatusChoices.KYB_VERIFIED,
        PartnerAgreementStatusChoices.SUSPENDED,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.KYB_VERIFIED: {
        PartnerAgreementStatusChoices.MARKET_ENABLED,
        PartnerAgreementStatusChoices.SUSPENDED,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.MARKET_ENABLED: {
        PartnerAgreementStatusChoices.ACTIVE,
        PartnerAgreementStatusChoices.SUSPENDED,
        PartnerAgreementStatusChoices.EXPIRED,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.ACTIVE: {
        PartnerAgreementStatusChoices.SUSPENDED,
        PartnerAgreementStatusChoices.EXPIRED,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.SUSPENDED: {
        PartnerAgreementStatusChoices.ACTIVE,
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.EXPIRED: {
        PartnerAgreementStatusChoices.TERMINATED,
    },
    PartnerAgreementStatusChoices.TERMINATED: set(),
}


class TransactionModeChoices(models.TextChoices):
    T1_NATIVE_ORDER = 'T1', 'T1: Native DriverXtra marketplace order'
    T2_PARTNER_HOSTED = 'T2', 'T2: Partner-hosted embedded handoff'
    T3_AFFILIATE_REFERRAL = 'T3', 'T3: Affiliate / signed referral'
    T4_MANUAL_INQUIRY = 'T4', 'T4: Manual sourced inquiry'
    T5_DISCOVERY_ONLY = 'T5', 'T5: Discovery-only external reference'


class EconomicTriggerChoices(models.TextChoices):
    NONE = 'NONE', 'No commercial fee / discovery only'
    QUALIFIED_LEAD = 'QUALIFIED_LEAD', 'Pay per qualified consented lead'
    VERIFIED_BOOKING = 'VERIFIED_BOOKING', 'Verified booking'
    FULFILLED_ORDER = 'FULFILLED_ORDER', 'Fulfilled order'
    NET_COMPLETED_SALE = 'NET_COMPLETED_SALE', 'Net completed sale'


class PartnerAgreement(BaseUUIDModel):
    """§06.3 & §09 PartnerAgreement linking Organisation / SellerApplication / F&I Partner with strict activation gates."""

    agreement_code = models.CharField(max_length=64, unique=True, db_index=True)
    agreement_version = models.CharField(max_length=32, default='1.0')
    organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.PROTECT,
        related_name='search_partner_agreements',
    )
    seller_application = models.ForeignKey(
        'onboarding.SellerApplication',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partner_agreements',
    )
    fi_partner = models.ForeignKey(
        'marketplace.FinanceInsurancePartner',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partner_agreements',
    )
    source_policy = models.ForeignKey(
        SourceAccessPolicy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partner_agreements',
    )
    status = models.CharField(
        max_length=25,
        choices=PartnerAgreementStatusChoices.choices,
        default=PartnerAgreementStatusChoices.DRAFT,
        db_index=True,
    )
    transaction_model = models.CharField(
        max_length=10,
        choices=TransactionModeChoices.choices,
        default=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
    )
    legal_entity_name = models.CharField(max_length=255)
    merchant_of_record = models.CharField(max_length=100, default='PARTNER')
    refund_owner = models.CharField(max_length=100, default='PARTNER')
    jurisdiction = models.CharField(max_length=50, blank=True, default='')
    permitted_markets = models.JSONField(default=list, blank=True)
    permitted_categories = models.JSONField(default=list, blank=True)
    permitted_fields = models.JSONField(default=list, blank=True)
    allow_images = models.BooleanField(default=False)
    economic_trigger = models.CharField(
        max_length=30,
        choices=EconomicTriggerChoices.choices,
        default=EconomicTriggerChoices.NONE,
    )
    agreed_rate_bps = models.PositiveIntegerField(default=0, help_text="Contracted rate in basis points (0..10000); never invented.")
    approved_fixed_fee_minor = models.PositiveBigIntegerField(default=0)
    currency = models.CharField(max_length=10, default='')
    eligible_base_rules = models.JSONField(
        default=dict,
        blank=True,
        help_text="Explicit contract exclusions: {'exclude_taxes': True, 'exclude_delivery': True, 'exclude_discounts': True}",
    )
    attribution_window_days = models.PositiveIntegerField(default=30)
    sla_config = models.JSONField(default=dict, blank=True)
    signed_reference = models.CharField(max_length=255, blank=True, default='')
    signed_at = models.DateTimeField(null=True, blank=True)
    legal_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='legal_reviewed_partner_agreements',
    )
    legal_reviewed_at = models.DateTimeField(null=True, blank=True)
    activated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='activated_partner_agreements',
    )
    activated_at = models.DateTimeField(null=True, blank=True)
    kyb_verified = models.BooleanField(default=False)
    webhook_shared_secret_hash = models.CharField(
        max_length=128,
        blank=True,
        default='',
        help_text="HMAC-SHA256 verification key or vault reference key for partner callbacks.",
    )
    callback_hmac_secret = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text="Per-agreement callback secret (kept write-only in serializers).",
    )
    effective_from = models.DateTimeField(null=True, blank=True)
    effective_to = models.DateTimeField(null=True, blank=True)
    rights_version = models.PositiveIntegerField(default=1)
    suspension_reason = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['organisation', 'status']),
            models.Index(fields=['status', 'effective_to']),
        ]

    def clean(self):
        super().clean()
        if self.agreed_rate_bps > 10000:
            raise DjangoValidationError({'agreed_rate_bps': 'Rate cannot exceed 10000 bps (100%).'})
        if self.status == PartnerAgreementStatusChoices.ACTIVE:
            if not self.signed_reference or not self.kyb_verified:
                raise DjangoValidationError({'status': 'ACTIVE PartnerAgreement requires signed_reference and kyb_verified=True.'})
            if not self.permitted_markets or not self.permitted_categories:
                raise DjangoValidationError({'status': 'ACTIVE PartnerAgreement requires explicit permitted_markets and permitted_categories.'})

    def has_active_rights(self, *, market: str = '', category: str = '', at_time=None) -> bool:
        now = at_time or timezone.now()
        if self.status != PartnerAgreementStatusChoices.ACTIVE:
            return False
        if not self.organisation.is_active:
            return False
        if self.effective_from and self.effective_from > now:
            return False
        if self.effective_to and self.effective_to <= now:
            return False
        if market and market.upper() not in [str(m).upper() for m in (self.permitted_markets or [])]:
            return False
        if category and category.upper() != 'ALL' and category.upper() not in [str(c).upper() for c in (self.permitted_categories or [])]:
            return False
        return True


class PartnerOfferStatusChoices(models.TextChoices):
    INGESTED = 'INGESTED', 'Ingested'
    RIGHTS_CHECKED = 'RIGHTS_CHECKED', 'Rights Checked'
    ELIGIBLE = 'ELIGIBLE', 'Eligible'
    PUBLISHED = 'PUBLISHED', 'Published'
    RESERVED = 'RESERVED', 'Reserved'
    COMMITTED = 'COMMITTED', 'Committed'
    WITHDRAWN = 'WITHDRAWN', 'Withdrawn'


PARTNER_OFFER_TRANSITIONS = {
    PartnerOfferStatusChoices.INGESTED: {PartnerOfferStatusChoices.RIGHTS_CHECKED, PartnerOfferStatusChoices.WITHDRAWN},
    PartnerOfferStatusChoices.RIGHTS_CHECKED: {PartnerOfferStatusChoices.ELIGIBLE, PartnerOfferStatusChoices.WITHDRAWN},
    PartnerOfferStatusChoices.ELIGIBLE: {PartnerOfferStatusChoices.PUBLISHED, PartnerOfferStatusChoices.WITHDRAWN},
    PartnerOfferStatusChoices.PUBLISHED: {PartnerOfferStatusChoices.RESERVED, PartnerOfferStatusChoices.COMMITTED, PartnerOfferStatusChoices.WITHDRAWN},
    PartnerOfferStatusChoices.RESERVED: {PartnerOfferStatusChoices.COMMITTED, PartnerOfferStatusChoices.PUBLISHED, PartnerOfferStatusChoices.WITHDRAWN},
    PartnerOfferStatusChoices.COMMITTED: {PartnerOfferStatusChoices.WITHDRAWN},
    PartnerOfferStatusChoices.WITHDRAWN: set(),
}


class PartnerOfferRef(BaseUUIDModel):
    """H2 Contracted Partner Supply offer linked to an active PartnerAgreement & SourceAccessPolicy."""

    partner_agreement = models.ForeignKey(
        PartnerAgreement,
        on_delete=models.CASCADE,
        related_name='offers',
    )
    organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.CASCADE,
        related_name='partner_offers',
    )
    source_policy = models.ForeignKey(
        SourceAccessPolicy,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partner_offers',
    )
    external_offer_id = models.CharField(max_length=128)
    category = models.CharField(max_length=40, db_index=True)
    title = models.CharField(max_length=255)
    brand = models.CharField(max_length=100, blank=True, default='')
    mpn = models.CharField(max_length=100, blank=True, default='', db_index=True)
    oem_numbers = models.JSONField(default=list, blank=True)
    vin_masked = models.CharField(max_length=32, blank=True, default='')
    catalogue_part = models.ForeignKey(
        'catalogue.Part',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='partner_offers',
    )
    market_country = models.CharField(max_length=10, db_index=True)
    currency = models.CharField(max_length=10)
    price_minor = models.BigIntegerField(null=True, blank=True)
    stock_quantity = models.PositiveIntegerField(default=0)
    availability_status = models.CharField(max_length=30, default='UNKNOWN')
    transaction_mode = models.CharField(
        max_length=10,
        choices=TransactionModeChoices.choices,
        default=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
    )
    external_checkout_url = models.URLField(max_length=500, blank=True, default='')
    city = models.CharField(max_length=100, blank=True, default='')
    display_fields = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20,
        choices=PartnerOfferStatusChoices.choices,
        default=PartnerOfferStatusChoices.INGESTED,
        db_index=True,
    )
    rights_version = models.PositiveIntegerField(default=1)
    inventory_observed_at = models.DateTimeField(default=timezone.now)
    valid_until = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ['-inventory_observed_at']
        constraints = [
            models.UniqueConstraint(fields=['partner_agreement', 'external_offer_id'], name='unique_partner_offer_per_agreement'),
        ]
        indexes = [
            models.Index(fields=['market_country', 'category', 'status']),
            models.Index(fields=['partner_agreement', 'status']),
        ]


class SourcingRequestStatusChoices(models.TextChoices):
    CREATED = 'CREATED', 'Created'
    INTERNAL_SEARCHED = 'INTERNAL_SEARCHED', 'Internal Searched'
    EXTERNAL_PENDING = 'EXTERNAL_PENDING', 'External Pending'
    CANDIDATES_FOUND = 'CANDIDATES_FOUND', 'Candidates Found'
    OUTREACH_PENDING = 'OUTREACH_PENDING', 'Outreach Pending'
    PARTNER_PENDING = 'PARTNER_PENDING', 'Partner Pending'
    FULFILLED = 'FULFILLED', 'Fulfilled'
    EXPIRED = 'EXPIRED', 'Expired'
    FAILED = 'FAILED', 'Failed'


SOURCING_REQUEST_TRANSITIONS = {
    SourcingRequestStatusChoices.CREATED: {
        SourcingRequestStatusChoices.INTERNAL_SEARCHED,
        SourcingRequestStatusChoices.FAILED,
        SourcingRequestStatusChoices.EXPIRED,
    },
    SourcingRequestStatusChoices.INTERNAL_SEARCHED: {
        SourcingRequestStatusChoices.EXTERNAL_PENDING,
        SourcingRequestStatusChoices.FAILED,
        SourcingRequestStatusChoices.EXPIRED,
    },
    SourcingRequestStatusChoices.EXTERNAL_PENDING: {
        SourcingRequestStatusChoices.CANDIDATES_FOUND,
        SourcingRequestStatusChoices.FAILED,
        SourcingRequestStatusChoices.EXPIRED,
    },
    SourcingRequestStatusChoices.CANDIDATES_FOUND: {
        SourcingRequestStatusChoices.OUTREACH_PENDING,
        SourcingRequestStatusChoices.PARTNER_PENDING,
        SourcingRequestStatusChoices.EXPIRED,
        SourcingRequestStatusChoices.FAILED,
    },
    SourcingRequestStatusChoices.OUTREACH_PENDING: {
        SourcingRequestStatusChoices.PARTNER_PENDING,
        SourcingRequestStatusChoices.EXPIRED,
        SourcingRequestStatusChoices.FAILED,
    },
    SourcingRequestStatusChoices.PARTNER_PENDING: {
        SourcingRequestStatusChoices.FULFILLED,
        SourcingRequestStatusChoices.EXPIRED,
        SourcingRequestStatusChoices.FAILED,
    },
    SourcingRequestStatusChoices.FULFILLED: set(),
    SourcingRequestStatusChoices.EXPIRED: set(),
    SourcingRequestStatusChoices.FAILED: set(),
}


class SourcingRequest(BaseUUIDModel):
    """H3 Bounded asynchronous sourcing request created after measured shortfall (§05.2, §09, §10)."""

    request_id = models.CharField(max_length=64, unique=True, db_index=True)
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sourcing_requests',
    )
    anonymous_ref = models.CharField(max_length=128, blank=True, default='')
    search_intent = models.ForeignKey(
        SearchIntentLog,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sourcing_requests',
    )
    query = models.CharField(max_length=255)
    category = models.CharField(max_length=40, default='ALL')
    market_country = models.CharField(max_length=10, blank=True, default='', db_index=True)
    currency = models.CharField(max_length=10, blank=True, default='')
    location_scope = models.JSONField(default=dict, blank=True)
    filters = models.JSONField(default=dict, blank=True)
    customer_consent_external_sourcing = models.BooleanField(default=False)
    opted_out = models.BooleanField(default=False, db_index=True)
    opted_out_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(
        max_length=25,
        choices=SourcingRequestStatusChoices.choices,
        default=SourcingRequestStatusChoices.CREATED,
        db_index=True,
    )
    retry_after_seconds = models.PositiveIntegerField(default=30)
    budget_max_sources = models.PositiveIntegerField(default=3)
    sources_queried_count = models.PositiveIntegerField(default=0)
    degraded_sources = models.JSONField(default=list, blank=True)
    blocked_reason = models.CharField(max_length=120, blank=True, default='')
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'market_country', 'expires_at']),
        ]


class DiscoveryCandidateStatusChoices(models.TextChoices):
    DISCOVERED = 'DISCOVERED', 'Discovered'
    SOURCE_CHECKED = 'SOURCE_CHECKED', 'Source Checked'
    QUALIFIED = 'QUALIFIED', 'Qualified'
    APPROVED_TO_CONTACT = 'APPROVED_TO_CONTACT', 'Approved to Contact'
    CONTACTED = 'CONTACTED', 'Contacted'
    RESPONDED = 'RESPONDED', 'Responded'
    CONVERTED = 'CONVERTED', 'Converted'
    REJECTED = 'REJECTED', 'Rejected'
    SUPPRESSED = 'SUPPRESSED', 'Suppressed (Do Not Contact)'


DISCOVERY_CANDIDATE_TRANSITIONS = {
    DiscoveryCandidateStatusChoices.DISCOVERED: {
        DiscoveryCandidateStatusChoices.SOURCE_CHECKED,
        DiscoveryCandidateStatusChoices.REJECTED,
        DiscoveryCandidateStatusChoices.SUPPRESSED,
    },
    DiscoveryCandidateStatusChoices.SOURCE_CHECKED: {
        DiscoveryCandidateStatusChoices.QUALIFIED,
        DiscoveryCandidateStatusChoices.REJECTED,
        DiscoveryCandidateStatusChoices.SUPPRESSED,
    },
    DiscoveryCandidateStatusChoices.QUALIFIED: {
        DiscoveryCandidateStatusChoices.APPROVED_TO_CONTACT,
        DiscoveryCandidateStatusChoices.REJECTED,
        DiscoveryCandidateStatusChoices.SUPPRESSED,
    },
    DiscoveryCandidateStatusChoices.APPROVED_TO_CONTACT: {
        DiscoveryCandidateStatusChoices.CONTACTED,
        DiscoveryCandidateStatusChoices.SUPPRESSED,
        DiscoveryCandidateStatusChoices.REJECTED,
    },
    DiscoveryCandidateStatusChoices.CONTACTED: {
        DiscoveryCandidateStatusChoices.RESPONDED,
        DiscoveryCandidateStatusChoices.SUPPRESSED,
        DiscoveryCandidateStatusChoices.REJECTED,
    },
    DiscoveryCandidateStatusChoices.RESPONDED: {
        DiscoveryCandidateStatusChoices.CONVERTED,
        DiscoveryCandidateStatusChoices.REJECTED,
        DiscoveryCandidateStatusChoices.SUPPRESSED,
    },
    DiscoveryCandidateStatusChoices.CONVERTED: set(),
    DiscoveryCandidateStatusChoices.REJECTED: {DiscoveryCandidateStatusChoices.SUPPRESSED},
    DiscoveryCandidateStatusChoices.SUPPRESSED: set(),
}


class RecipientTypeChoices(models.TextChoices):
    CORPORATE_SUBSCRIBER = 'CORPORATE_SUBSCRIBER', 'Corporate Subscriber'
    SOLE_TRADER_PARTNERSHIP = 'SOLE_TRADER_PARTNERSHIP', 'Sole Trader / Unincorporated Partnership'
    INDIVIDUAL = 'INDIVIDUAL', 'Private Individual'
    UNKNOWN = 'UNKNOWN', 'Unknown Entity Type'


class DiscoveryCandidate(BaseUUIDModel):
    """H3/H4 internal B2B sourcing lead only — NEVER automatically published as a customer listing."""

    candidate_id = models.CharField(max_length=64, unique=True, db_index=True)
    sourcing_request = models.ForeignKey(
        SourcingRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='candidates',
    )
    source_policy = models.ForeignKey(
        SourceAccessPolicy,
        on_delete=models.PROTECT,
        related_name='candidates',
    )
    matched_organisation = models.ForeignKey(
        'organisations.Organisation',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='discovery_candidates',
    )
    canonical_domain = models.CharField(max_length=255, db_index=True)
    external_url = models.URLField(max_length=500)
    normalized_name = models.CharField(max_length=255)
    business_type = models.CharField(max_length=60, blank=True, default='')
    category = models.CharField(max_length=40, default='ALL', db_index=True)
    market_country = models.CharField(max_length=10, db_index=True)
    city = models.CharField(max_length=100, blank=True, default='')
    observed_summary = models.JSONField(default=dict, blank=True, help_text="Minimal candidate metadata only (never scraped photos).")
    contact_channel = models.CharField(max_length=255, blank=True, default='')
    contact_type = models.CharField(max_length=30, default='NONE')
    recipient_type = models.CharField(
        max_length=30,
        choices=RecipientTypeChoices.choices,
        default=RecipientTypeChoices.UNKNOWN,
    )
    provenance_hash = models.CharField(max_length=64, blank=True, default='')
    content_sanitized = models.BooleanField(default=True)
    sanitization_flags = models.JSONField(default=list, blank=True)
    outreach_eligibility = models.CharField(max_length=40, default='PENDING_REVIEW')
    status = models.CharField(
        max_length=25,
        choices=DiscoveryCandidateStatusChoices.choices,
        default=DiscoveryCandidateStatusChoices.DISCOVERED,
        db_index=True,
    )
    human_approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_discovery_candidates',
    )
    human_approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.TextField(blank=True, default='')
    last_contacted_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['canonical_domain', 'market_country'],
                name='unique_discovery_candidate_domain_market',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'market_country']),
        ]


class SuppressionReasonChoices(models.TextChoices):
    OPT_OUT = 'OPT_OUT', 'Recipient opted out (DO_NOT_CONTACT)'
    REJECTED = 'REJECTED', 'Candidate rejected partnership'
    BLACKLISTED = 'BLACKLISTED', 'Domain blacklisted / abusive'
    PROHIBITED_MARKET = 'PROHIBITED_MARKET', 'Marketing prohibited without prior consent'


class OutreachSuppressionEntry(BaseUUIDModel):
    """Cross-channel DO_NOT_CONTACT ledger (§06.2, PART-05)."""

    canonical_domain = models.CharField(max_length=255, db_index=True)
    contact_identifier_hash = models.CharField(max_length=64, blank=True, default='', db_index=True)
    channel = models.CharField(max_length=20, default='ALL', help_text="ALL or specific channel; ALL blocks channel shifting.")
    reason = models.CharField(max_length=30, choices=SuppressionReasonChoices.choices, default=SuppressionReasonChoices.OPT_OUT)
    source_candidate = models.ForeignKey(
        DiscoveryCandidate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='suppression_entries',
    )
    suppressed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    notes = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True, db_index=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['canonical_domain', 'is_active']),
            models.Index(fields=['contact_identifier_hash', 'is_active']),
        ]

    @staticmethod
    def hash_contact(value: str) -> str:
        clean = (value or '').strip().lower()
        return hashlib.sha256(clean.encode('utf-8')).hexdigest() if clean else ''


class OutreachAttemptLog(BaseUUIDModel):
    """Immutable log of authorized B2B 1-to-1 invitations and non-binding proposals (§06.2)."""

    candidate = models.ForeignKey(DiscoveryCandidate, on_delete=models.CASCADE, related_name='outreach_attempts')
    channel = models.CharField(max_length=30)
    template_version = models.CharField(max_length=50, default='DX-B2B-INVITE-v1')
    locale = models.CharField(max_length=20, default='en-GB')
    recipient_type = models.CharField(max_length=30, choices=RecipientTypeChoices.choices)
    legal_basis = models.CharField(max_length=120)
    sender_identity = models.CharField(max_length=255)
    includes_opt_out_mechanism = models.BooleanField(default=True)
    customer_data_disclosed = models.BooleanField(default=False)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='approved_outreach_attempts')
    status = models.CharField(max_length=40, default='RECORDED_DISPATCH_DISABLED')
    nonbinding_proposal_summary = models.TextField(blank=True, default='')
    blocked_reason = models.CharField(max_length=255, blank=True, default='')


class ConsentReceipt(BaseUUIDModel):
    """Customer-authorized partner introduction consent & withdrawal receipt (§07.1, Part 6)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='search_consent_receipts',
    )
    anonymous_ref = models.CharField(max_length=128, blank=True, default='')
    sourcing_request = models.ForeignKey(
        SourcingRequest,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='consent_receipts',
    )
    named_recipient_type = models.CharField(max_length=40)
    named_recipient_id = models.CharField(max_length=128)
    named_recipient_name = models.CharField(max_length=255)
    information_categories = models.JSONField(default=list)
    purpose = models.CharField(max_length=255)
    commercial_relationship = models.CharField(max_length=255)
    policy_version = models.CharField(max_length=50, default='DX-SRCH-POL-1')
    withdrawal_options = models.CharField(max_length=255, default='Revocable anytime via DriverXtra privacy/referral settings')
    granted = models.BooleanField(default=True)
    withdrawn_at = models.DateTimeField(null=True, blank=True)
    withdrawal_reason = models.TextField(blank=True, default='')
    receipt_hash = models.CharField(max_length=64, blank=True, default='')

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.receipt_hash:
            raw = f"{self.user_id}|{self.anonymous_ref}|{self.named_recipient_type}|{self.named_recipient_id}|{self.purpose}|{self.policy_version}|{self.granted}"
            self.receipt_hash = hashlib.sha256(raw.encode('utf-8')).hexdigest()
        super().save(*args, **kwargs)


class LeadDeliveryStatusChoices(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    ACCEPTED = 'ACCEPTED', 'Accepted (queued at gateway)'
    DELIVERED = 'DELIVERED', 'Delivered (confirmed receipt by partner)'
    REJECTED = 'REJECTED', 'Rejected'
    UNKNOWN = 'UNKNOWN', 'Unknown'


class ReferralAttributionStatusChoices(models.TextChoices):
    ACTIVE = 'ACTIVE', 'Active'
    EXPIRED = 'EXPIRED', 'Expired'
    CONVERTED = 'CONVERTED', 'Converted'
    INVALIDATED_DUPLICATE = 'INVALIDATED_DUPLICATE', 'Invalidated (Duplicate / Fraud)'
    REVOKED = 'REVOKED', 'Consent Withdrawn'


class ReferralAttribution(BaseUUIDModel):
    """Signed referral/handoff attribution (§07, §08, §10)."""

    attribution_id = models.CharField(max_length=64, unique=True, db_index=True)
    hmac_signature = models.CharField(max_length=128)
    search_intent = models.ForeignKey(
        SearchIntentLog,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referral_attributions',
    )
    partner_agreement = models.ForeignKey(
        PartnerAgreement,
        on_delete=models.PROTECT,
        related_name='referral_attributions',
    )
    partner_offer = models.ForeignKey(
        PartnerOfferRef,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referral_attributions',
    )
    discovery_candidate = models.ForeignKey(
        DiscoveryCandidate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referral_attributions',
    )
    market_country = models.CharField(max_length=10, db_index=True)
    transaction_mode = models.CharField(max_length=10, choices=TransactionModeChoices.choices)
    contract_version = models.CharField(max_length=32)
    consent_receipt = models.ForeignKey(
        ConsentReceipt,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='referral_attributions',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='referral_attributions',
    )
    anonymous_ref = models.CharField(max_length=128, blank=True, default='')
    lead_payload_summary = models.JSONField(default=dict, blank=True, help_text="Minimum authorized fields only.")
    lead_delivery_status = models.CharField(
        max_length=20,
        choices=LeadDeliveryStatusChoices.choices,
        default=LeadDeliveryStatusChoices.PENDING,
    )
    status = models.CharField(
        max_length=30,
        choices=ReferralAttributionStatusChoices.choices,
        default=ReferralAttributionStatusChoices.ACTIVE,
        db_index=True,
    )
    click_fingerprint_hash = models.CharField(max_length=64, blank=True, default='', db_index=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['partner_agreement', 'click_fingerprint_hash']),
        ]

    @staticmethod
    def compute_signature(*, attribution_id: str, partner_agreement_id: str, contract_version: str, market_country: str) -> str:
        msg = f"{attribution_id}|{partner_agreement_id}|{contract_version}|{market_country}".encode('utf-8')
        secret = str(getattr(settings, 'SECRET_KEY', 'fallback-signing-key')).encode('utf-8')
        return hmac.new(secret, msg, hashlib.sha256).hexdigest()


class PartnerCallbackEventTypeChoices(models.TextChoices):
    ORDER_CONFIRMED = 'ORDER_CONFIRMED', 'Order Confirmed'
    BOOKING_REQUESTED = 'BOOKING_REQUESTED', 'Booking Requested'
    BOOKING_ACCEPTED = 'BOOKING_ACCEPTED', 'Booking Accepted'
    PAYMENT_AUTHORIZED = 'PAYMENT_AUTHORIZED', 'Payment Authorized (not captured)'
    PAYMENT_CAPTURED = 'PAYMENT_CAPTURED', 'Payment Captured'
    ORDER_FULFILLED = 'ORDER_FULFILLED', 'Order Fulfilled / Completed'
    ORDER_CANCELLED = 'ORDER_CANCELLED', 'Order Cancelled'
    ORDER_REFUNDED = 'ORDER_REFUNDED', 'Order Refunded'
    CHARGEBACK = 'CHARGEBACK', 'Payment Chargeback'


class EvidenceTypeChoices(models.TextChoices):
    PSP_EVENT = 'PSP_EVENT', 'Authoritative PSP Confirmation'
    SIGNED_WEBHOOK = 'SIGNED_WEBHOOK', 'Authenticated Partner Server Callback'
    MANUAL_SCREENSHOT = 'MANUAL_SCREENSHOT', 'Unverified Payment Screenshot (Rejected)'


class PartnerTransactionEvent(BaseUUIDModel):
    """Idempotent, replay-protected S2S partner transaction callback (§08.2, §11 partner-events)."""

    event_id = models.CharField(max_length=64, unique=True, db_index=True)
    partner_agreement = models.ForeignKey(
        PartnerAgreement,
        on_delete=models.PROTECT,
        related_name='transaction_events',
    )
    attribution = models.ForeignKey(
        ReferralAttribution,
        on_delete=models.PROTECT,
        related_name='transaction_events',
    )
    partner_order_id = models.CharField(max_length=128, db_index=True)
    idempotency_key = models.CharField(max_length=128)
    event_type = models.CharField(max_length=30, choices=PartnerCallbackEventTypeChoices.choices)
    evidence_type = models.CharField(max_length=30, choices=EvidenceTypeChoices.choices)
    gross_amount_minor = models.BigIntegerField(default=0)
    tax_amount_minor = models.BigIntegerField(default=0)
    delivery_amount_minor = models.BigIntegerField(default=0)
    discount_amount_minor = models.BigIntegerField(default=0)
    refund_amount_minor = models.BigIntegerField(default=0)
    chargeback_amount_minor = models.BigIntegerField(default=0)
    currency = models.CharField(max_length=10)
    signature_verified = models.BooleanField(default=False)
    source_trusted = models.BooleanField(default=False)
    occurred_at = models.DateTimeField()
    raw_payload_hash = models.CharField(max_length=64)
    processing_status = models.CharField(max_length=30, default='ACCEPTED')
    rejection_reason = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(fields=['partner_agreement', 'idempotency_key'], name='unique_partner_callback_idempotency'),
        ]
        indexes = [
            models.Index(fields=['partner_order_id', 'event_type']),
        ]


class CommissionStatusChoices(models.TextChoices):
    NOT_ELIGIBLE = 'NOT_ELIGIBLE', 'Not Eligible'
    ATTRIBUTED = 'ATTRIBUTED', 'Attributed'
    PROVISIONALLY_EARNED = 'PROVISIONALLY_EARNED', 'Provisionally Earned'
    EARNED = 'EARNED', 'Earned'
    INVOICED = 'INVOICED', 'Invoiced'
    PAYABLE = 'PAYABLE', 'Payable'
    PAID = 'PAID', 'Paid'
    ON_HOLD = 'ON_HOLD', 'On Hold'
    DISPUTED = 'DISPUTED', 'Disputed'
    ADJUSTED = 'ADJUSTED', 'Adjusted'
    REVERSED = 'REVERSED', 'Reversed'


COMMISSION_LEDGER_TRANSITIONS = {
    CommissionStatusChoices.NOT_ELIGIBLE: {CommissionStatusChoices.ATTRIBUTED},
    CommissionStatusChoices.ATTRIBUTED: {
        CommissionStatusChoices.PROVISIONALLY_EARNED,
        CommissionStatusChoices.REVERSED,
        CommissionStatusChoices.ON_HOLD,
        CommissionStatusChoices.NOT_ELIGIBLE,
    },
    CommissionStatusChoices.PROVISIONALLY_EARNED: {
        CommissionStatusChoices.EARNED,
        CommissionStatusChoices.REVERSED,
        CommissionStatusChoices.ADJUSTED,
        CommissionStatusChoices.ON_HOLD,
        CommissionStatusChoices.DISPUTED,
    },
    CommissionStatusChoices.EARNED: {
        CommissionStatusChoices.INVOICED,
        CommissionStatusChoices.PAYABLE,
        CommissionStatusChoices.ADJUSTED,
        CommissionStatusChoices.REVERSED,
        CommissionStatusChoices.DISPUTED,
        CommissionStatusChoices.ON_HOLD,
    },
    CommissionStatusChoices.ON_HOLD: {
        CommissionStatusChoices.PROVISIONALLY_EARNED,
        CommissionStatusChoices.EARNED,
        CommissionStatusChoices.REVERSED,
        CommissionStatusChoices.DISPUTED,
    },
    CommissionStatusChoices.DISPUTED: {
        CommissionStatusChoices.EARNED,
        CommissionStatusChoices.ADJUSTED,
        CommissionStatusChoices.REVERSED,
    },
    CommissionStatusChoices.INVOICED: {
        CommissionStatusChoices.PAYABLE,
        CommissionStatusChoices.DISPUTED,
        CommissionStatusChoices.ADJUSTED,
        CommissionStatusChoices.REVERSED,
    },
    CommissionStatusChoices.PAYABLE: {
        CommissionStatusChoices.PAID,
        CommissionStatusChoices.ADJUSTED,
        CommissionStatusChoices.REVERSED,
        CommissionStatusChoices.ON_HOLD,
    },
    CommissionStatusChoices.PAID: {
        CommissionStatusChoices.ADJUSTED,
        CommissionStatusChoices.REVERSED,
    },
    CommissionStatusChoices.ADJUSTED: {CommissionStatusChoices.PAYABLE, CommissionStatusChoices.REVERSED},
    CommissionStatusChoices.REVERSED: set(),
}


class CommissionLedger(BaseUUIDModel):
    """§08 & §10 Commission ledger entry using minor-unit integer arithmetic and immutable audit hashes."""

    ledger_entry_id = models.CharField(max_length=64, unique=True, db_index=True)
    attribution = models.ForeignKey(
        ReferralAttribution,
        on_delete=models.PROTECT,
        related_name='commission_entries',
    )
    partner_agreement = models.ForeignKey(
        PartnerAgreement,
        on_delete=models.PROTECT,
        related_name='commission_entries',
    )
    partner_event = models.ForeignKey(
        PartnerTransactionEvent,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='commission_entries',
    )
    parent_entry = models.ForeignKey(
        'self',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='adjustment_entries',
    )
    partner_order_id = models.CharField(max_length=128, blank=True, default='', db_index=True)
    status = models.CharField(
        max_length=25,
        choices=CommissionStatusChoices.choices,
        default=CommissionStatusChoices.NOT_ELIGIBLE,
        db_index=True,
    )
    currency = models.CharField(max_length=10)
    gross_amount_minor = models.BigIntegerField(default=0)
    eligible_base_minor = models.BigIntegerField(default=0)
    agreed_rate_bps = models.PositiveIntegerField(default=0)
    approved_fixed_fee_minor = models.BigIntegerField(default=0)
    adjustments_minor = models.BigIntegerField(default=0)
    commission_due_minor = models.BigIntegerField(default=0)
    fx_source_currency = models.CharField(max_length=10, blank=True, default='')
    fx_target_currency = models.CharField(max_length=10, blank=True, default='')
    fx_applied_rate = models.DecimalField(max_digits=18, decimal_places=8, null=True, blank=True)
    rate_plan_version = models.CharField(max_length=32, default='1.0')
    psp_settlement_ref = models.CharField(max_length=128, blank=True, default='')
    hold_until = models.DateTimeField(null=True, blank=True)
    reversal_reason = models.TextField(blank=True, default='')
    event_hash = models.CharField(max_length=64, blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['partner_agreement', 'status']),
            models.Index(fields=['partner_order_id', 'status']),
        ]

    def compute_event_hash(self) -> str:
        raw = (
            f"{self.ledger_entry_id}|{self.attribution_id}|{self.partner_agreement_id}|"
            f"{self.partner_order_id}|{self.status}|{self.currency}|{self.eligible_base_minor}|"
            f"{self.agreed_rate_bps}|{self.approved_fixed_fee_minor}|{self.adjustments_minor}|"
            f"{self.commission_due_minor}|{self.reversal_reason}"
        )
        return hashlib.sha256(raw.encode('utf-8')).hexdigest()

    def save(self, *args, **kwargs):
        self.event_hash = self.compute_event_hash()
        super().save(*args, **kwargs)

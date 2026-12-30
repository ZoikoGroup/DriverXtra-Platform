"""H2 Partner Offers, H4 Discovery Candidate Recruitment & Suppression, H5 Agreement Activation."""

import re
from typing import Any, Dict, Iterable, List, Optional

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from platform_core.audit.writer import record_audit_entry, record_denied_audit_entry
from platform_core.regional.specs import (
    BASELINE_ACTIVE_COUNTRIES,
    get_global_country_config,
    is_supported_country,
    normalize_global_country_code,
)
from platform_core.regional.money import is_valid_iso_currency_code

from .cache import bump_search_rights_version
from .models import (
    DISCOVERY_CANDIDATE_TRANSITIONS,
    PARTNER_AGREEMENT_TRANSITIONS,
    PARTNER_OFFER_TRANSITIONS,
    DiscoveryCandidate,
    DiscoveryCandidateStatusChoices,
    OutreachAttemptLog,
    OutreachSuppressionEntry,
    PartnerAgreement,
    PartnerAgreementStatusChoices,
    PartnerOfferRef,
    PartnerOfferStatusChoices,
    RecipientTypeChoices,
    SuppressionReasonChoices,
    normalize_domain,
)
from .observability import emit_search_outbox_event, record_metric


_ALLOWED_STANDARD_FIELDS = frozenset({'title', 'brand', 'mpn', 'oem_numbers', 'price_minor', 'currency', 'availability_status', 'city', 'source_url'})
_UNLICENSED_IMAGE_KEYS = frozenset({'image_url', 'images', 'primary_image_url', 'photos', 'photo', 'thumbnail', 'thumbnails'})


def _strip_unlicensed_images(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: _strip_unlicensed_images(v)
            for k, v in value.items()
            if str(k).strip().lower() not in _UNLICENSED_IMAGE_KEYS
        }
    if isinstance(value, list):
        return [_strip_unlicensed_images(v) for v in value]
    return value


class PartnerAgreementService:
    """Enforces DX-SRCH-001 §06.3, §09 & Part 14 governance on PartnerAgreement lifecycle."""

    @classmethod
    @transaction.atomic
    def transition(
        cls,
        agreement: PartnerAgreement,
        to_status: str,
        *,
        actor,
        signed_reference: str = '',
        suspension_reason: str = '',
        kyb_verified: Optional[bool] = None,
    ) -> PartnerAgreement:
        locked = PartnerAgreement.objects.select_for_update().get(pk=agreement.pk)
        allowed = PARTNER_AGREEMENT_TRANSITIONS.get(locked.status, set())
        if to_status not in allowed:
            raise DjangoValidationError(
                f"Invalid PartnerAgreement transition {locked.status} -> {to_status}."
            )

        now = timezone.now()
        if to_status == PartnerAgreementStatusChoices.LEGAL_REVIEW:
            locked.legal_reviewed_by = actor
            locked.legal_reviewed_at = now
        elif to_status == PartnerAgreementStatusChoices.SIGNED:
            ref = (signed_reference or locked.signed_reference or '').strip()
            if not ref:
                raise DjangoValidationError("signed_reference is required before marking agreement SIGNED.")
            locked.signed_reference = ref
            locked.signed_at = now
        elif to_status == PartnerAgreementStatusChoices.KYB_VERIFIED:
            if kyb_verified is False:
                raise DjangoValidationError("kyb_verified cannot be False for KYB_VERIFIED transition.")
            if not locked.organisation.is_active:
                raise DjangoValidationError("Linked organisation must be active for KYB verification.")
            locked.kyb_verified = True
        elif to_status == PartnerAgreementStatusChoices.MARKET_ENABLED:
            cls._assert_markets_authorized(locked)
        elif to_status == PartnerAgreementStatusChoices.ACTIVE:
            cls._assert_ready_for_activation(locked, now=now)
            locked.activated_by = actor
            locked.activated_at = now
            locked.rights_version += 1
        elif to_status in (
            PartnerAgreementStatusChoices.SUSPENDED,
            PartnerAgreementStatusChoices.EXPIRED,
            PartnerAgreementStatusChoices.TERMINATED,
        ):
            locked.suspension_reason = suspension_reason or locked.suspension_reason
            locked.rights_version += 1

        prev = locked.status
        locked.status = to_status
        locked.save()

        # Immediately revoke offers & invalidate search cache on suspension/expiry/termination (PUB-07)
        if to_status in (
            PartnerAgreementStatusChoices.SUSPENDED,
            PartnerAgreementStatusChoices.EXPIRED,
            PartnerAgreementStatusChoices.TERMINATED,
        ):
            withdrawn_cnt = PartnerOfferRef.objects.filter(
                partner_agreement=locked,
            ).exclude(
                status=PartnerOfferStatusChoices.WITHDRAWN
            ).update(status=PartnerOfferStatusChoices.WITHDRAWN, rights_version=locked.rights_version)
            bump_search_rights_version()
            record_metric('rights_revocations')
            emit_search_outbox_event(
                'partner.rights_revoked',
                aggregate_type='PartnerAgreement',
                aggregate_id=locked.id,
                market_id=','.join(locked.permitted_markets or []),
                organisation_id=str(locked.organisation_id),
                payload={
                    'agreement_code': locked.agreement_code,
                    'previous_status': prev,
                    'new_status': to_status,
                    'withdrawn_offers_count': withdrawn_cnt,
                    'reason': locked.suspension_reason,
                },
                idempotency_key=f"partner.rights_revoked:{locked.id}:v{locked.rights_version}",
                actor_id=getattr(actor, 'id', None),
            )
        elif to_status == PartnerAgreementStatusChoices.ACTIVE:
            bump_search_rights_version()
            emit_search_outbox_event(
                'partner.agreement_activated',
                aggregate_type='PartnerAgreement',
                aggregate_id=locked.id,
                market_id=','.join(locked.permitted_markets or []),
                organisation_id=str(locked.organisation_id),
                payload={
                    'agreement_code': locked.agreement_code,
                    'agreement_version': locked.agreement_version,
                    'transaction_model': locked.transaction_model,
                    'permitted_markets': locked.permitted_markets,
                    'permitted_categories': locked.permitted_categories,
                },
                idempotency_key=f"partner.agreement_activated:{locked.id}:v{locked.rights_version}",
                actor_id=getattr(actor, 'id', None),
            )

        record_audit_entry(
            event_type='search.partner_agreement.transitioned',
            action='search:partner_agreement.transition',
            resource_type='PartnerAgreement',
            resource_id=str(locked.id),
            actor_id=getattr(actor, 'id', None),
            operating_org_id=locked.organisation_id,
            metadata={'from': prev, 'to': to_status, 'rights_version': locked.rights_version},
        )
        return locked

    @staticmethod
    def _assert_markets_authorized(agreement: PartnerAgreement) -> None:
        from apps.commercial.models import CountryGate, GateCapabilityChoices, GateStatusChoices

        markets = [normalize_global_country_code(str(m)) for m in (agreement.permitted_markets or []) if str(m).strip()]
        if not markets:
            raise DjangoValidationError("At least one permitted_market is required.")
        for country in markets:
            if not country or not is_supported_country(country):
                raise DjangoValidationError(
                    f"Market '{country}' is not enabled; cannot activate PartnerAgreement across closed/disabled markets."
                )
            spec = get_global_country_config(country)
            if not spec:
                raise DjangoValidationError(f"Unknown market country '{country}'.")
            if agreement.currency and agreement.currency.upper() != spec.default_currency.value:
                raise DjangoValidationError(
                    f"Agreement currency '{agreement.currency}' conflicts with market '{country}' default currency '{spec.default_currency.value}'."
                )
            # Regulated verticals (Finance & Insurance) require explicit CountryGate check
            if any(str(c).upper() == 'FINANCE_INSURANCE' for c in (agreement.permitted_categories or [])):
                if country not in BASELINE_ACTIVE_COUNTRIES:
                    has_gate = CountryGate.objects.filter(
                        country_code=country,
                        capability=GateCapabilityChoices.REGULATED_REFERRAL,
                        status=GateStatusChoices.ENABLED,
                    ).exists()
                    if not has_gate:
                        raise DjangoValidationError(
                            f"Regulated finance/insurance referral not authorized for market '{country}'."
                        )

    @classmethod
    def _assert_ready_for_activation(cls, agreement: PartnerAgreement, *, now) -> None:
        if not agreement.legal_reviewed_by_id or not agreement.legal_reviewed_at:
            raise DjangoValidationError("Legal review sign-off is required before PartnerAgreement activation.")
        if not agreement.signed_reference or not agreement.signed_at:
            raise DjangoValidationError("Signed agreement reference is required before activation.")
        if not agreement.kyb_verified or not agreement.organisation.is_active:
            raise DjangoValidationError("KYB verification and active organisation are required before activation.")
        if agreement.effective_to and agreement.effective_to <= now:
            raise DjangoValidationError("Cannot activate an already expired PartnerAgreement.")
        if not agreement.permitted_fields:
            raise DjangoValidationError("permitted_fields whitelist must be specified in PartnerAgreement.")
        if agreement.currency and not is_valid_iso_currency_code(agreement.currency):
            raise DjangoValidationError(f"Invalid agreement currency '{agreement.currency}'.")
        cls._assert_markets_authorized(agreement)


class PartnerOfferService:
    """Ingests, rights-filters, publishes, revalidates, and withdraws H2 PartnerOfferRef entries (PUB-01..07)."""

    @classmethod
    @transaction.atomic
    def ingest_offer(
        cls,
        *,
        agreement: PartnerAgreement,
        offer_data: dict,
        actor=None,
        publish: bool = True,
    ) -> PartnerOfferRef:
        if not agreement.has_active_rights(
            market=offer_data.get('market_country', ''),
            category=offer_data.get('category', ''),
        ):
            raise DjangoValidationError("PartnerAgreement does not hold active rights for this market/category.")

        if agreement.source_policy and not agreement.source_policy.is_usable():
            raise DjangoValidationError("Linked SourceAccessPolicy is inactive or kill-switched.")

        ext_id = str(offer_data.get('external_offer_id') or '').strip()
        if not ext_id:
            raise DjangoValidationError("external_offer_id is required.")

        # Enforce permitted_fields and allow_images whitelist (PUB-01)
        permitted_set = {str(f).strip() for f in (agreement.permitted_fields or []) if str(f).strip()}
        raw_display = dict(offer_data.get('display_fields') or {})
        filtered_display: Dict[str, Any] = {}
        for k, v in raw_display.items():
            if str(k).strip().lower() in _UNLICENSED_IMAGE_KEYS and not agreement.allow_images:
                continue
            if not permitted_set or k in permitted_set:
                filtered_display[k] = _strip_unlicensed_images(v) if not agreement.allow_images else v

        allow_all = not bool(permitted_set)
        allowed_brand = str(offer_data.get('brand', ''))[:100] if (allow_all or 'brand' in permitted_set) else ''
        allowed_mpn = str(offer_data.get('mpn', ''))[:100] if (allow_all or 'mpn' in permitted_set) else ''
        allowed_oem = list(offer_data.get('oem_numbers') or []) if (allow_all or 'oem_numbers' in permitted_set) else []
        allowed_vin = str(offer_data.get('vin_masked', ''))[:32] if (allow_all or 'vin_masked' in permitted_set or 'masked_vin' in permitted_set) else ''
        allowed_city = str(offer_data.get('city', ''))[:100] if (allow_all or 'city' in permitted_set) else ''
        allowed_price = offer_data.get('price_minor') if (allow_all or 'price_minor' in permitted_set or 'price' in permitted_set) else None
        allowed_checkout_url = (
            str(offer_data.get('external_checkout_url', ''))[:500]
            if (allow_all or 'external_checkout_url' in permitted_set or 'checkout_url' in permitted_set)
            else ''
        )

        offer, _created = PartnerOfferRef.objects.update_or_create(
            partner_agreement=agreement,
            external_offer_id=ext_id,
            defaults={
                'organisation': agreement.organisation,
                'source_policy': agreement.source_policy,
                'category': str(offer_data.get('category', 'PARTS')).upper(),
                'title': str(offer_data.get('title', ''))[:255],
                'brand': allowed_brand,
                'mpn': allowed_mpn,
                'oem_numbers': allowed_oem,
                'vin_masked': allowed_vin,
                'market_country': normalize_global_country_code(str(offer_data.get('market_country', ''))) or '',
                'currency': str(offer_data.get('currency') or agreement.currency).upper(),
                'price_minor': allowed_price,
                'stock_quantity': max(0, int(offer_data.get('stock_quantity', 0))),
                'availability_status': str(offer_data.get('availability_status', 'IN_STOCK')).upper(),
                'transaction_mode': agreement.transaction_model,
                'external_checkout_url': allowed_checkout_url,
                'city': allowed_city,
                'display_fields': filtered_display,
                'status': PartnerOfferStatusChoices.RIGHTS_CHECKED,
                'rights_version': agreement.rights_version,
                'inventory_observed_at': offer_data.get('inventory_observed_at') or timezone.now(),
                'valid_until': offer_data.get('valid_until'),
            },
        )
        if publish:
            offer.status = PartnerOfferStatusChoices.PUBLISHED
            offer.save(update_fields=['status', 'updated_at'])
            bump_search_rights_version()
            emit_search_outbox_event(
                'partner.offer_published',
                aggregate_type='PartnerOfferRef',
                aggregate_id=offer.id,
                market_id=offer.market_country,
                organisation_id=str(offer.organisation_id),
                payload={'external_offer_id': offer.external_offer_id, 'rights_version': offer.rights_version},
                idempotency_key=f"partner.offer_published:{offer.id}:v{offer.rights_version}",
                actor_id=getattr(actor, 'id', None),
            )
        return offer

    @classmethod
    def revalidate_offer_for_checkout(cls, offer: PartnerOfferRef) -> Dict[str, Any]:
        """Live price/stock/rights revalidation immediately prior to reservation or checkout (PUB-06)."""
        now = timezone.now()
        if offer.status != PartnerOfferStatusChoices.PUBLISHED:
            return {'valid': False, 'reason': 'OFFER_NOT_PUBLISHED'}
        if offer.stock_quantity <= 0 or offer.availability_status in ('OUT_OF_STOCK', 'WITHDRAWN', 'UNAVAILABLE'):
            return {'valid': False, 'reason': 'OUT_OF_STOCK_OR_UNAVAILABLE'}
        if offer.valid_until and offer.valid_until <= now:
            return {'valid': False, 'reason': 'OFFER_EXPIRED'}
        if not offer.partner_agreement.has_active_rights(market=offer.market_country, category=offer.category, at_time=now):
            return {'valid': False, 'reason': 'AGREEMENT_RIGHTS_INACTIVE'}
        return {'valid': True, 'reason': 'VALID', 'price_minor': offer.price_minor, 'currency': offer.currency}

    @classmethod
    @transaction.atomic
    def withdraw_offer(cls, offer: PartnerOfferRef, *, actor=None, reason: str = 'Withdrawn') -> PartnerOfferRef:
        offer.status = PartnerOfferStatusChoices.WITHDRAWN
        offer.save(update_fields=['status', 'updated_at'])
        bump_search_rights_version()
        record_metric('rights_revocations')
        emit_search_outbox_event(
            'partner.offer_withdrawn',
            aggregate_type='PartnerOfferRef',
            aggregate_id=offer.id,
            market_id=offer.market_country,
            organisation_id=str(offer.organisation_id),
            payload={'external_offer_id': offer.external_offer_id, 'reason': reason},
            idempotency_key=f"partner.offer_withdrawn:{offer.id}:{offer.updated_at.timestamp()}",
            actor_id=getattr(actor, 'id', None),
        )
        return offer


class PartnerRecruitmentService:
    """Internal B2B DiscoveryCandidate qualification, suppression & lawful outreach gating (§06, PART-01..07)."""

    @staticmethod
    def is_suppressed(*, canonical_domain: str, contact_channel: str = '', channel: str = 'ALL') -> bool:
        now = timezone.now()
        norm_dom = normalize_domain(canonical_domain)
        contact_hash = OutreachSuppressionEntry.hash_contact(contact_channel)
        q = Q(canonical_domain=norm_dom)
        if contact_hash:
            q |= Q(contact_identifier_hash=contact_hash)
        qs = OutreachSuppressionEntry.objects.filter(
            is_active=True,
        ).filter(q).filter(
            Q(expires_at__isnull=True) | Q(expires_at__gt=now)
        )
        if channel and channel != 'ALL':
            qs = qs.filter(Q(channel='ALL') | Q(channel=channel.upper()))
        return qs.exists()

    @classmethod
    @transaction.atomic
    def suppress(
        cls,
        *,
        canonical_domain: str,
        reason: str = SuppressionReasonChoices.OPT_OUT,
        channel: str = 'ALL',
        contact_value: str = '',
        candidate: Optional[DiscoveryCandidate] = None,
        actor=None,
        notes: str = '',
    ) -> OutreachSuppressionEntry:
        norm_dom = normalize_domain(canonical_domain)
        ch = channel.upper() if channel else 'ALL'
        c_hash = OutreachSuppressionEntry.hash_contact(contact_value or (candidate.contact_channel if candidate else ''))
        entry = OutreachSuppressionEntry.objects.create(
            canonical_domain=norm_dom,
            contact_identifier_hash=c_hash,
            channel=ch,
            reason=reason,
            source_candidate=candidate,
            suppressed_by=actor,
            notes=notes,
            is_active=True,
        )
        if candidate is not None and candidate.status != DiscoveryCandidateStatusChoices.CONVERTED:
            candidate.status = DiscoveryCandidateStatusChoices.SUPPRESSED
            candidate.rejection_reason = notes or reason
            candidate.save(update_fields=['status', 'rejection_reason', 'updated_at'])
        record_metric('outreach_suppressions')
        emit_search_outbox_event(
            'partner.outreach_opted_out',
            aggregate_type='OutreachSuppressionEntry',
            aggregate_id=entry.id,
            market_id=candidate.market_country if candidate else '',
            payload={'canonical_domain': norm_dom, 'channel': ch, 'reason': reason},
            idempotency_key=f"partner.outreach_opted_out:{entry.id}",
            actor_id=getattr(actor, 'id', None),
        )
        return entry

    @classmethod
    @transaction.atomic
    def qualify_candidate(
        cls,
        candidate: DiscoveryCandidate,
        *,
        actor,
        approve: bool = True,
        reason: str = '',
    ) -> DiscoveryCandidate:
        if cls.is_suppressed(canonical_domain=candidate.canonical_domain, contact_channel=candidate.contact_channel):
            candidate.status = DiscoveryCandidateStatusChoices.SUPPRESSED
            candidate.outreach_eligibility = 'SUPPRESSED_DO_NOT_CONTACT'
            candidate.save(update_fields=['status', 'outreach_eligibility', 'updated_at'])
            return candidate

        if not approve:
            candidate.status = DiscoveryCandidateStatusChoices.REJECTED
            candidate.rejection_reason = reason or 'Rejected by recruitment review.'
            candidate.outreach_eligibility = 'REJECTED'
            candidate.save(update_fields=['status', 'rejection_reason', 'outreach_eligibility', 'updated_at'])
            return candidate

        if candidate.status == DiscoveryCandidateStatusChoices.DISCOVERED:
            if not candidate.source_policy.is_active:
                raise DjangoValidationError("Source policy is inactive; candidate cannot be qualified.")
            candidate.status = DiscoveryCandidateStatusChoices.SOURCE_CHECKED

        if candidate.status == DiscoveryCandidateStatusChoices.SOURCE_CHECKED:
            candidate.status = DiscoveryCandidateStatusChoices.QUALIFIED
            candidate.outreach_eligibility = 'ELIGIBLE_FOR_REVIEW'
            candidate.human_approved_by = actor
            candidate.human_approved_at = timezone.now()
            candidate.save(update_fields=['status', 'outreach_eligibility', 'human_approved_by', 'human_approved_at', 'updated_at'])
            record_metric('candidates_qualified')
        return candidate

    @classmethod
    def check_outreach_compliance(
        cls,
        candidate: DiscoveryCandidate,
        *,
        channel: str,
        sender_identity: str,
        includes_opt_out_mechanism: bool,
        legal_basis: str,
        customer_data_disclosed: bool = False,
        specific_sole_trader_assessed: bool = False,
    ) -> None:
        ch = (channel or 'EMAIL').strip().upper()
        if cls.is_suppressed(canonical_domain=candidate.canonical_domain, contact_channel=candidate.contact_channel, channel=ch):
            raise DjangoValidationError("Recipient/domain is suppressed (DO_NOT_CONTACT); cross-channel evasion is blocked.")

        if candidate.status == DiscoveryCandidateStatusChoices.SUPPRESSED:
            raise DjangoValidationError("Candidate status is SUPPRESSED; outreach forbidden.")

        if customer_data_disclosed:
            raise DjangoValidationError("Customer identity, VIN, location & request contents may not be disclosed to prospective advertisers without explicit consent.")

        if not candidate.source_policy.is_usable() and candidate.source_policy.source_class == 'C_AUTHORIZED_CRAWL':
            # Allow contact only if source policy wasn't denied by kill switch
            if candidate.source_policy.kill_switch_engaged:
                raise DjangoValidationError("Source policy kill switch engaged.")

        market = (candidate.market_country or '').upper()
        # PART-02: never email unverified individuals in prohibited markets (UK/EU PECR/GDPR, IN/global)
        if candidate.recipient_type == RecipientTypeChoices.INDIVIDUAL and ch == 'EMAIL':
            raise DjangoValidationError("Unsolicited commercial email to unverified private individuals is prohibited.")

        # PART-03: UK sole traders & some partnerships require specific eligibility assessment
        if market == 'GB' and candidate.recipient_type == RecipientTypeChoices.SOLE_TRADER_PARTNERSHIP and ch == 'EMAIL':
            basis_upper = (legal_basis or '').strip().upper()
            if not specific_sole_trader_assessed or basis_upper == 'B2B_LEGITIMATE_INTEREST_PUBLISHED_CONTACT':
                raise DjangoValidationError(
                    "UK sole traders/unincorporated partnerships require specific PECR/ICO eligibility assessment and explicit legal basis before email contact."
                )

        # PART-04: US CAN-SPAM requires clear sender identity and working opt-out notice
        if not (sender_identity or '').strip() or not includes_opt_out_mechanism:
            raise DjangoValidationError(
                "Commercial B2B contact requires verified sender_identity and a clear opt-out mechanism."
            )
        if not (legal_basis or '').strip():
            raise DjangoValidationError("Documented legal_basis is required for B2B outreach.")

    @classmethod
    @transaction.atomic
    def authorize_and_contact_candidate(
        cls,
        candidate: DiscoveryCandidate,
        *,
        actor,
        channel: str = 'EMAIL',
        template_version: str = 'DX-B2B-INVITE-v1',
        locale: str = 'en-GB',
        legal_basis: str = 'B2B_LEGITIMATE_INTEREST_PUBLISHED_CONTACT',
        sender_identity: str = 'partnerships@driverxtra.com',
        includes_opt_out_mechanism: bool = True,
        customer_data_disclosed: bool = False,
        specific_sole_trader_assessed: bool = False,
        nonbinding_proposal_summary: str = '',
        dispatcher=None,
    ) -> OutreachAttemptLog:
        cls.check_outreach_compliance(
            candidate,
            channel=channel,
            sender_identity=sender_identity,
            includes_opt_out_mechanism=includes_opt_out_mechanism,
            legal_basis=legal_basis,
            customer_data_disclosed=customer_data_disclosed,
            specific_sole_trader_assessed=specific_sole_trader_assessed,
        )

        if candidate.status not in (
            DiscoveryCandidateStatusChoices.QUALIFIED,
            DiscoveryCandidateStatusChoices.APPROVED_TO_CONTACT,
        ):
            raise DjangoValidationError(f"Candidate must be QUALIFIED before outreach (current={candidate.status}).")

        ch_upper = channel.upper()
        dispatch_enabled = bool(getattr(settings, 'SEARCH_OUTREACH_DISPATCH_ENABLED', False))
        log_status = 'RECORDED_DISPATCH_DISABLED'
        blocked_reason = 'SEARCH_OUTREACH_DISPATCH_ENABLED is False (fail-closed).'

        if dispatch_enabled:
            if dispatcher is not None:
                dispatcher(candidate=candidate, channel=ch_upper, sender_identity=sender_identity, proposal=nonbinding_proposal_summary)
                log_status = 'SENT'
                blocked_reason = ''
            elif ch_upper == 'EMAIL' and '@' in (candidate.contact_channel or ''):
                send_mail(
                    subject=f"DriverXtra Partner Invitation ({candidate.normalized_name})",
                    message=(
                        f"{nonbinding_proposal_summary or 'You are invited to explore DriverXtra partner onboarding.'}\n\n"
                        "To opt out of future B2B invitations, reply OPT OUT or submit an opt-out request."
                    ),
                    from_email=sender_identity,
                    recipient_list=[candidate.contact_channel.strip()],
                    fail_silently=False,
                )
                log_status = 'SENT'
                blocked_reason = ''
            else:
                raise DjangoValidationError(
                    f"No active outreach transport available for channel '{ch_upper}' or missing contact email."
                )

        attempt = OutreachAttemptLog.objects.create(
            candidate=candidate,
            channel=ch_upper,
            template_version=template_version,
            locale=locale,
            recipient_type=candidate.recipient_type,
            legal_basis=legal_basis,
            sender_identity=sender_identity,
            includes_opt_out_mechanism=includes_opt_out_mechanism,
            customer_data_disclosed=False,
            approved_by=actor,
            status=log_status,
            nonbinding_proposal_summary=nonbinding_proposal_summary[:1000],
            blocked_reason=blocked_reason,
        )

        candidate.human_approved_by = actor
        candidate.human_approved_at = timezone.now()
        if log_status == 'SENT':
            candidate.status = DiscoveryCandidateStatusChoices.CONTACTED
            candidate.last_contacted_at = timezone.now()
        else:
            candidate.status = DiscoveryCandidateStatusChoices.APPROVED_TO_CONTACT
        candidate.save(update_fields=['status', 'human_approved_by', 'human_approved_at', 'last_contacted_at', 'updated_at'])

        emit_search_outbox_event(
            'partner.outreach_allowed',
            aggregate_type='DiscoveryCandidate',
            aggregate_id=candidate.id,
            market_id=candidate.market_country,
            payload={
                'candidate_id': candidate.candidate_id,
                'channel': ch_upper,
                'dispatch_enabled': dispatch_enabled,
                'status': log_status,
            },
            idempotency_key=f"partner.outreach_allowed:{attempt.id}",
            actor_id=getattr(actor, 'id', None),
        )
        return attempt

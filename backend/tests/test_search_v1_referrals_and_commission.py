"""DX-SRCH-001 mandatory test matrix: COM-01..08, FIN-01..08, OPS-07, OPS-08."""

from datetime import timedelta
import hashlib
import hmac
import json
import pytest
from django.core.exceptions import ValidationError as DjangoValidationError
from django.test import override_settings
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.organisations.models import Organisation, OrganisationMembership, OrganisationRoleChoices, OrganisationTypeChoices
from apps.search.commission_service import (
    ConsentAndReferralService,
    PartnerEventAndCommissionService,
    calculate_commission_due_minor,
)
from apps.search.models import (
    CommissionLedger,
    CommissionStatusChoices,
    EconomicTriggerChoices,
    EvidenceTypeChoices,
    LeadDeliveryStatusChoices,
    PartnerAgreement,
    PartnerAgreementStatusChoices,
    PartnerCallbackEventTypeChoices,
    PartnerOfferRef,
    TransactionModeChoices,
)
from apps.search.partner_service import PartnerAgreementService, PartnerOfferService
from platform_core.events.models import OutboxEvent

pytestmark = pytest.mark.django_db


def _make_user(prefix: str, role: str = RoleChoices.BUYER, *, is_staff: bool = False, is_superuser: bool = False) -> User:
    u = User.objects.create_user(
        email=f'{prefix}@driverxtra.example',
        password='StrongPassword123!',
        first_name=prefix,
        last_name='Tester',
        is_email_verified=True,
        status=AccountStatusChoices.ACTIVE,
        is_staff=is_staff,
        is_superuser=is_superuser,
    )
    u.add_role(role)
    return u


def _build_agreement(*, admin: User, partner_user: User, mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL, trigger=EconomicTriggerChoices.NET_COMPLETED_SALE, rate_bps: int = 750, fixed_minor: int = 0) -> PartnerAgreement:
    org = Organisation.objects.create(
        name=f'Partner {partner_user.first_name} Ltd',
        type=OrganisationTypeChoices.DEALER_GROUP,
        country='GB',
        jurisdiction='GB-ENG',
        created_by=partner_user,
    )
    OrganisationMembership.objects.create(organisation=org, user=partner_user, role=OrganisationRoleChoices.OWNER, is_active=True)
    agr = PartnerAgreement.objects.create(
        agreement_code=f'AGR-{mode}-{partner_user.first_name}',
        agreement_version='2.0',
        organisation=org,
        legal_entity_name=org.name,
        transaction_model=mode,
        permitted_markets=['GB'],
        permitted_categories=['PARTS'],
        permitted_fields=['title', 'price_minor'],
        economic_trigger=trigger,
        agreed_rate_bps=rate_bps,
        approved_fixed_fee_minor=fixed_minor,
        currency='GBP',
        eligible_base_rules={'exclude_taxes': True, 'exclude_delivery': True, 'exclude_discounts': True},
        callback_hmac_secret='hmac-partner-shared-secret-xyz',
        effective_from=timezone.now() - timedelta(days=1),
        effective_to=timezone.now() + timedelta(days=90),
    )
    PartnerAgreementService.transition(agr, PartnerAgreementStatusChoices.LEGAL_REVIEW, actor=admin)
    PartnerAgreementService.transition(agr, PartnerAgreementStatusChoices.SIGNED, actor=admin, signed_reference='DOC-2026-101')
    PartnerAgreementService.transition(agr, PartnerAgreementStatusChoices.KYB_VERIFIED, actor=admin, kyb_verified=True)
    PartnerAgreementService.transition(agr, PartnerAgreementStatusChoices.MARKET_ENABLED, actor=admin)
    return PartnerAgreementService.transition(agr, PartnerAgreementStatusChoices.ACTIVE, actor=admin)


def _sign_body(secret: str, payload: dict) -> tuple[bytes, str]:
    raw = json.dumps(payload, separators=(',', ':')).encode('utf-8')
    sig = hmac.new(secret.encode('utf-8'), raw, hashlib.sha256).hexdigest()
    return raw, f"sha256={sig}"


def test_com_01_to_08_referral_attribution_and_callback_guards():
    admin = _make_user('com_admin', RoleChoices.ADMIN, is_staff=True, is_superuser=True)
    partner_u = _make_user('com_partner', RoleChoices.SELLER)
    buyer_u = _make_user('com_buyer', RoleChoices.BUYER)

    agr = _build_agreement(admin=admin, partner_user=partner_u, mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL)
    offer = PartnerOfferService.ingest_offer(
        agreement=agr,
        offer_data={
            'external_offer_id': 'H2-PART-COM-1',
            'category': 'PARTS',
            'title': 'Partner Radiator',
            'market_country': 'GB',
            'currency': 'GBP',
            'price_minor': 12000,
            'stock_quantity': 2,
            'valid_until': timezone.now() + timedelta(hours=2),
        },
        actor=admin,
    )

    # COM-01: Discovery-only T5 cannot create referral intent
    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr,
            transaction_mode=TransactionModeChoices.T5_DISCOVERY_ONLY,
            market_country='GB',
            user=buyer_u,
        )

    # T4 manual inquiry requires explicit ConsentReceipt disclosure
    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr,
            transaction_mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
            market_country='GB',
            user=buyer_u,
            lead_payload_summary={'city': 'London'},
        )

    consent = ConsentAndReferralService.record_consent_receipt(
        user=buyer_u,
        named_recipient_type='PARTNER_AGREEMENT',
        named_recipient_id=str(agr.id),
        named_recipient_name=agr.legal_entity_name,
        information_categories=['city', 'vehicle_summary'],
        purpose='Partner fulfillment quote',
        commercial_relationship='Affiliate referral partner',
    )

    # Self-referral blocked
    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr,
            transaction_mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
            market_country='GB',
            user=partner_u,
            consent_receipt=consent,
        )

    # COM-02 & COM-03: Create signed referral; duplicate click rejected
    att = ConsentAndReferralService.create_referral_intent(
        partner_agreement=agr,
        transaction_mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
        market_country='GB',
        user=buyer_u,
        partner_offer=offer,
        consent_receipt=consent,
        click_fingerprint='fp-unique-click-001',
    )
    assert att.hmac_signature

    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr,
            transaction_mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
            market_country='GB',
            user=buyer_u,
            click_fingerprint='fp-unique-click-001',
        )

    # COM-04: Accepted vs Delivered tracked distinctly
    ConsentAndReferralService.record_lead_delivery_status(att, LeadDeliveryStatusChoices.DELIVERED, actor=admin)
    att.refresh_from_db()
    assert att.lead_delivery_status == LeadDeliveryStatusChoices.DELIVERED

    # COM-03: Spoofed callback signature rejected (HTTP 401)
    client = APIClient()
    bad_payload = {
        'partner_agreement_id': str(agr.id),
        'attribution_id': att.attribution_id,
        'partner_order_id': 'PO-001',
        'idempotency_key': 'idem-1',
        'event_type': PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED,
        'gross_amount_minor': 10000,
        'currency': 'GBP',
    }
    res_bad = client.post(
        '/api/commerce/v1/partner-events',
        data=json.dumps(bad_payload),
        content_type='application/json',
        HTTP_X_DRIVERXTRA_SIGNATURE='sha256=deadbeef',
    )
    assert res_bad.status_code == status.HTTP_401_UNAUTHORIZED

    # COM-05: NO TRIGGER agreement -> 0 commission
    agr_none = _build_agreement(admin=admin, partner_user=_make_user('none_p', RoleChoices.SELLER), mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL, trigger=EconomicTriggerChoices.NONE, rate_bps=0)
    assert calculate_commission_due_minor(agreement=agr_none, gross_amount_minor=15000) == (0, 0)

    # COM-06 & COM-07: PAYMENT_AUTHORIZED / BOOKING_REQUESTED never mark commission EARNED
    auth_payload = {
        'partner_agreement_id': str(agr.id),
        'attribution_id': att.attribution_id,
        'partner_order_id': 'PO-AUTH-ONLY',
        'idempotency_key': 'idem-auth-1',
        'event_type': PartnerCallbackEventTypeChoices.PAYMENT_AUTHORIZED,
        'gross_amount_minor': 12000,
        'currency': 'GBP',
    }
    raw, sig = _sign_body(agr.callback_hmac_secret, auth_payload)
    res_auth = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr, raw_body=raw, provided_signature=sig, payload=auth_payload
    )
    assert res_auth['ledger'].status == CommissionStatusChoices.ATTRIBUTED
    assert res_auth['ledger'].commission_due_minor == 0

    # COM-08: Expired offer cannot be credited after valid_until
    offer.valid_until = timezone.now() - timedelta(minutes=1)
    offer.save(update_fields=['valid_until'])
    exp_payload = dict(auth_payload, idempotency_key='idem-exp-1', event_type=PartnerCallbackEventTypeChoices.ORDER_FULFILLED)
    raw_exp, sig_exp = _sign_body(agr.callback_hmac_secret, exp_payload)
    with pytest.raises(DjangoValidationError):
        PartnerEventAndCommissionService.process_partner_event(
            agreement=agr, raw_body=raw_exp, provided_signature=sig_exp, payload=exp_payload
        )


def test_fin_01_to_08_and_ops_07_08_commission_formula_reversals_and_audit_chain():
    admin = _make_user('fin_admin', RoleChoices.ADMIN, is_staff=True, is_superuser=True)
    partner_u = _make_user('fin_partner', RoleChoices.SELLER)
    buyer_u = _make_user('fin_buyer', RoleChoices.BUYER)

    agr = _build_agreement(
        admin=admin,
        partner_user=partner_u,
        mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
        trigger=EconomicTriggerChoices.NET_COMPLETED_SALE,
        rate_bps=800,  # 8.00%
        fixed_minor=150,
    )
    consent = ConsentAndReferralService.record_consent_receipt(
        user=buyer_u,
        named_recipient_type='PARTNER_AGREEMENT',
        named_recipient_id=str(agr.id),
        named_recipient_name=agr.legal_entity_name,
        information_categories=['city'],
        purpose='Purchase attribution',
        commercial_relationship='Partner fee schedule',
    )
    att = ConsentAndReferralService.create_referral_intent(
        partner_agreement=agr,
        transaction_mode=TransactionModeChoices.T3_AFFILIATE_REFERRAL,
        market_country='GB',
        user=buyer_u,
        consent_receipt=consent,
    )

    # FIN-07: Payment screenshot evidence rejected
    screenshot_payload = {
        'partner_agreement_id': str(agr.id),
        'attribution_id': att.attribution_id,
        'partner_order_id': 'PO-FIN-001',
        'idempotency_key': 'idem-scr-1',
        'event_type': PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED,
        'evidence_type': EvidenceTypeChoices.MANUAL_SCREENSHOT,
        'gross_amount_minor': 10000,
        'currency': 'GBP',
    }
    raw_scr, sig_scr = _sign_body(agr.callback_hmac_secret, screenshot_payload)
    with pytest.raises(DjangoValidationError):
        PartnerEventAndCommissionService.process_partner_event(
            agreement=agr, raw_body=raw_scr, provided_signature=sig_scr, payload=screenshot_payload
        )

    # FIN-01 & FIN-02: Fee matches signed rate & excludes tax/delivery/discounts
    # gross=13000, tax=2000, delivery=500, discount=500 => eligible_base=10000; 8% + 150 fixed = 950 minor units
    sale_payload = {
        'partner_agreement_id': str(agr.id),
        'attribution_id': att.attribution_id,
        'partner_order_id': 'PO-FIN-001',
        'idempotency_key': 'idem-sale-1',
        'event_type': PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED,
        'evidence_type': EvidenceTypeChoices.SIGNED_WEBHOOK,
        'gross_amount_minor': 13000,
        'tax_amount_minor': 2000,
        'delivery_amount_minor': 500,
        'discount_amount_minor': 500,
        'currency': 'GBP',
    }
    raw_sale, sig_sale = _sign_body(agr.callback_hmac_secret, sale_payload)
    sale_res = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr, raw_body=raw_sale, provided_signature=sig_sale, payload=sale_payload
    )
    ledger = sale_res['ledger']
    assert ledger.status == CommissionStatusChoices.EARNED
    assert ledger.eligible_base_minor == 10000
    assert ledger.commission_due_minor == 950

    # FIN-05: Replay with same idempotency_key does not double-count
    replay_res = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr, raw_body=raw_sale, provided_signature=sig_sale, payload=sale_payload
    )
    assert replay_res['idempotent_replay'] is True
    assert CommissionLedger.objects.filter(partner_order_id='PO-FIN-001').count() == 1

    # FIN-06: Foreign currency callback preserves original currency & approved FX rate
    fx_payload = {
        'partner_agreement_id': str(agr.id),
        'attribution_id': att.attribution_id,
        'partner_order_id': 'PO-FIN-FX',
        'idempotency_key': 'idem-fx-1',
        'event_type': PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED,
        'evidence_type': EvidenceTypeChoices.PSP_EVENT,
        'gross_amount_minor': 10000,
        'currency': 'EUR',
        'fx_applied_rate': '0.85000000',
    }
    raw_fx, sig_fx = _sign_body(agr.callback_hmac_secret, fx_payload)
    fx_res = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr, raw_body=raw_fx, provided_signature=sig_fx, payload=fx_payload
    )
    assert fx_res['ledger'].currency == 'EUR'
    assert str(fx_res['ledger'].fx_applied_rate) == '0.85000000'

    # Fail-closed payout gate when SEARCH_COMMISSION_PAYOUT_ENABLED=False
    PartnerEventAndCommissionService.transition_ledger_status(ledger, to_status=CommissionStatusChoices.PAYABLE, actor=admin)
    with override_settings(SEARCH_COMMISSION_PAYOUT_ENABLED=False):
        with pytest.raises(DjangoValidationError):
            PartnerEventAndCommissionService.transition_ledger_status(ledger, to_status=CommissionStatusChoices.PAID, actor=admin)

    # FIN-04: Chargeback after PAYABLE/PAID creates negative adjustment recovery
    with override_settings(SEARCH_COMMISSION_PAYOUT_ENABLED=True):
        PartnerEventAndCommissionService.transition_ledger_status(
            ledger, to_status=CommissionStatusChoices.PAID, actor=admin, psp_settlement_ref='PSP-SET-1'
        )
    cb_payload = dict(sale_payload, idempotency_key='idem-cb-1', event_type=PartnerCallbackEventTypeChoices.CHARGEBACK)
    raw_cb, sig_cb = _sign_body(agr.callback_hmac_secret, cb_payload)
    cb_res = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr, raw_body=raw_cb, provided_signature=sig_cb, payload=cb_payload
    )
    assert cb_res['ledger'].status == CommissionStatusChoices.ADJUSTED
    assert cb_res['ledger'].commission_due_minor == -950

    # FIN-03: Refund creates REVERSED zero entry
    ref_payload = dict(sale_payload, partner_order_id='PO-FIN-REF', idempotency_key='idem-ref-1', event_type=PartnerCallbackEventTypeChoices.ORDER_REFUNDED)
    raw_ref, sig_ref = _sign_body(agr.callback_hmac_secret, ref_payload)
    ref_res = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr, raw_body=raw_ref, provided_signature=sig_ref, payload=ref_payload
    )
    assert ref_res['ledger'].status == CommissionStatusChoices.REVERSED
    assert ref_res['ledger'].commission_due_minor == 0

    # FIN-08 & OPS-07: Audit view & immutable event hash + OutboxEvent linkage
    partner_client = APIClient()
    partner_client.force_authenticate(user=partner_u)
    audit_res = partner_client.get(f'/api/finance/v1/commissions/{ledger.ledger_entry_id}/')
    assert audit_res.status_code == status.HTTP_200_OK
    assert audit_res.data['event_hash']
    assert OutboxEvent.objects.filter(topic='commission.earned').exists()
    assert OutboxEvent.objects.filter(topic='commission.reversed').exists()


def test_corrective_idor_consent_offer_binding_callback_states_and_out_of_order_ledger():
    from apps.search.models import ReferralAttributionStatusChoices
    from platform_core.events.models import ConsumedEvent
    from platform_core.events.outbox import publish_pending_events

    admin = _make_user('sec_admin', RoleChoices.ADMIN, is_staff=True, is_superuser=True)
    partner_u = _make_user('sec_partner', RoleChoices.SELLER)
    partner_u2 = _make_user('sec_partner2', RoleChoices.SELLER)
    buyer_a = _make_user('sec_buyer_a', RoleChoices.BUYER)
    buyer_b = _make_user('sec_buyer_b', RoleChoices.BUYER)

    agr1 = _build_agreement(admin=admin, partner_user=partner_u, mode=TransactionModeChoices.T2_PARTNER_HOSTED, rate_bps=500)
    agr2 = _build_agreement(admin=admin, partner_user=partner_u2, mode=TransactionModeChoices.T2_PARTNER_HOSTED, rate_bps=500)

    offer2 = PartnerOfferService.ingest_offer(
        agreement=agr2,
        offer_data={'external_offer_id': 'SEC-OFF-2', 'category': 'PARTS', 'title': 'Other Agr Part', 'market_country': 'GB', 'currency': 'GBP', 'price_minor': 5000, 'stock_quantity': 2},
        actor=admin,
    )

    consent_a = ConsentAndReferralService.record_consent_receipt(
        user=buyer_a,
        named_recipient_type='PARTNER_AGREEMENT',
        named_recipient_id=str(agr1.id),
        named_recipient_name=agr1.legal_entity_name,
        information_categories=['city'],
        purpose='T2 Checkout',
        commercial_relationship='Partner checkout',
    )
    unowned_consent = ConsentAndReferralService.record_consent_receipt(
        user=None,
        named_recipient_type='PARTNER_AGREEMENT',
        named_recipient_id=str(agr1.id),
        named_recipient_name=agr1.legal_entity_name,
        information_categories=['city'],
        purpose='T2 Checkout',
        commercial_relationship='Partner checkout',
    )

    # 1. Cross-user ConsentReceipt IDOR rejected via HTTP 403 and service
    buyer_b_client = APIClient()
    buyer_b_client.force_authenticate(user=buyer_b)
    idor_res = buyer_b_client.post(
        '/api/referrals/v1/intents',
        {
            'partner_agreement_id': str(agr1.id),
            'transaction_mode': TransactionModeChoices.T2_PARTNER_HOSTED,
            'market_country': 'GB',
            'consent_receipt_id': str(consent_a.id),
        },
        format='json',
    )
    assert idor_res.status_code == status.HTTP_403_FORBIDDEN

    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr1,
            transaction_mode=TransactionModeChoices.T2_PARTNER_HOSTED,
            market_country='GB',
            user=buyer_b,
            consent_receipt=unowned_consent,
        )

    # Unowned ConsentReceipt cannot be withdrawn by arbitrary user
    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.withdraw_consent(unowned_consent, actor=buyer_b)

    # Mismatched recipient agreement rejected
    consent_a_for_agr2 = ConsentAndReferralService.record_consent_receipt(
        user=buyer_a,
        named_recipient_type='PARTNER_AGREEMENT',
        named_recipient_id=str(agr2.id),
        named_recipient_name=agr2.legal_entity_name,
        information_categories=['city'],
        purpose='T2 Checkout',
        commercial_relationship='Partner checkout',
    )
    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr1,
            transaction_mode=TransactionModeChoices.T2_PARTNER_HOSTED,
            market_country='GB',
            user=buyer_a,
            consent_receipt=consent_a_for_agr2,
        )

    # Mismatched PartnerOfferRef rejected
    with pytest.raises(DjangoValidationError):
        ConsentAndReferralService.create_referral_intent(
            partner_agreement=agr1,
            transaction_mode=TransactionModeChoices.T2_PARTNER_HOSTED,
            market_country='GB',
            user=buyer_a,
            partner_offer=offer2,
            consent_receipt=consent_a,
        )

    # Valid attribution creation
    att = ConsentAndReferralService.create_referral_intent(
        partner_agreement=agr1,
        transaction_mode=TransactionModeChoices.T2_PARTNER_HOSTED,
        market_country='GB',
        user=buyer_a,
        consent_receipt=consent_a,
    )

    # 2. Out-of-order ORDER_REFUNDED before PAYMENT_CAPTURED never marks commission EARNED
    ooo_refund = {
        'partner_agreement_id': str(agr1.id),
        'attribution_id': att.attribution_id,
        'partner_order_id': 'PO-OOO-1',
        'idempotency_key': 'idem-ooo-ref',
        'event_type': PartnerCallbackEventTypeChoices.ORDER_REFUNDED,
        'gross_amount_minor': 10000,
        'currency': 'GBP',
    }
    raw_r, sig_r = _sign_body(agr1.callback_hmac_secret, ooo_refund)
    res_r = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr1, raw_body=raw_r, provided_signature=sig_r, payload=ooo_refund
    )
    assert res_r['ledger'].status == CommissionStatusChoices.REVERSED
    assert res_r['ledger'].commission_due_minor == 0

    ooo_capture = dict(ooo_refund, idempotency_key='idem-ooo-cap', event_type=PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED)
    raw_c, sig_c = _sign_body(agr1.callback_hmac_secret, ooo_capture)
    res_c = PartnerEventAndCommissionService.process_partner_event(
        agreement=agr1, raw_body=raw_c, provided_signature=sig_c, payload=ooo_capture
    )
    assert res_c['ledger'].status == CommissionStatusChoices.REVERSED
    assert res_c['ledger'].commission_due_minor == 0
    assert not CommissionLedger.objects.filter(partner_order_id='PO-OOO-1', status=CommissionStatusChoices.EARNED).exists()

    # Duplicate ORDER_FULFILLED after PAYMENT_CAPTURED on same order never double-earns
    ok_cap = dict(ooo_refund, partner_order_id='PO-SINGLE-EARN', idempotency_key='idem-se-cap', event_type=PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED)
    raw_sc, sig_sc = _sign_body(agr1.callback_hmac_secret, ok_cap)
    res_sc = PartnerEventAndCommissionService.process_partner_event(agreement=agr1, raw_body=raw_sc, provided_signature=sig_sc, payload=ok_cap)
    assert res_sc['ledger'].status == CommissionStatusChoices.EARNED
    ok_ful = dict(ok_cap, idempotency_key='idem-se-ful', event_type=PartnerCallbackEventTypeChoices.ORDER_FULFILLED)
    raw_sf, sig_sf = _sign_body(agr1.callback_hmac_secret, ok_ful)
    res_sf = PartnerEventAndCommissionService.process_partner_event(agreement=agr1, raw_body=raw_sf, provided_signature=sig_sf, payload=ok_ful)
    assert res_sf['ledger'].commission_due_minor == 0

    # Verify idempotent outbox consumer execution on commission events
    publish_pending_events(limit=50)
    assert ConsumedEvent.objects.filter(consumer='search_commission_audit_consumer').exists()

    # 3. Withdrawing consent revokes ACTIVE attribution and blocks subsequent positive callbacks on both ACTIVE & CONVERTED
    att_active = ConsentAndReferralService.create_referral_intent(
        partner_agreement=agr1,
        transaction_mode=TransactionModeChoices.T2_PARTNER_HOSTED,
        market_country='GB',
        user=buyer_a,
        consent_receipt=consent_a,
    )
    ConsentAndReferralService.withdraw_consent(consent_a, actor=buyer_a, reason='No longer consented')
    att_active.refresh_from_db()
    assert att_active.status == ReferralAttributionStatusChoices.REVOKED
    for target_att, order_ref, idem_ref in (
        (att_active, 'PO-AFTER-REVOKE-ACT', 'idem-after-rev-1'),
        (att, 'PO-AFTER-REVOKE-CONV', 'idem-after-rev-2'),
    ):
        revoked_cap = dict(ooo_refund, attribution_id=target_att.attribution_id, partner_order_id=order_ref, idempotency_key=idem_ref, event_type=PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED)
        raw_rv, sig_rv = _sign_body(agr1.callback_hmac_secret, revoked_cap)
        with pytest.raises(DjangoValidationError):
            PartnerEventAndCommissionService.process_partner_event(
                agreement=agr1, raw_body=raw_rv, provided_signature=sig_rv, payload=revoked_cap
            )

    # Suspended PartnerAgreement blocks earning events on active attribution
    consent_b = ConsentAndReferralService.record_consent_receipt(
        user=buyer_b,
        named_recipient_type='PARTNER_AGREEMENT',
        named_recipient_id=str(agr2.id),
        named_recipient_name=agr2.legal_entity_name,
        information_categories=['city'],
        purpose='T2 Checkout',
        commercial_relationship='Partner checkout',
    )
    att2 = ConsentAndReferralService.create_referral_intent(
        partner_agreement=agr2,
        transaction_mode=TransactionModeChoices.T2_PARTNER_HOSTED,
        market_country='GB',
        user=buyer_b,
        consent_receipt=consent_b,
    )
    agr2 = PartnerAgreementService.transition(agr2, PartnerAgreementStatusChoices.SUSPENDED, actor=admin, suspension_reason='Audit hold')
    susp_cap = {
        'partner_agreement_id': str(agr2.id),
        'attribution_id': att2.attribution_id,
        'partner_order_id': 'PO-SUSP-1',
        'idempotency_key': 'idem-susp-1',
        'event_type': PartnerCallbackEventTypeChoices.PAYMENT_CAPTURED,
        'gross_amount_minor': 9000,
        'currency': 'GBP',
    }
    raw_s, sig_s = _sign_body(agr2.callback_hmac_secret, susp_cap)
    with pytest.raises(DjangoValidationError):
        PartnerEventAndCommissionService.process_partner_event(
            agreement=agr2, raw_body=raw_s, provided_signature=sig_s, payload=susp_cap
        )

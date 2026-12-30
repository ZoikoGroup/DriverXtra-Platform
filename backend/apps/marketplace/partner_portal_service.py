"""Service layer for External Finance & Insurance Partner Onboarding, Portal Workflows, and Quote Governance."""

import hashlib
import logging
import secrets
import smtplib
from datetime import timedelta
from decimal import Decimal
from typing import Any, Optional, Union

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Max, Q
from django.utils import timezone

from common.email_config import ensure_email_delivery_configured
from apps.identity.authentication import revoke_user_sessions
from apps.identity.models import AccountStatusChoices, RoleChoices, User
from apps.organisations.models import (
    Organisation,
    OrganisationMembership,
    OrganisationRoleChoices,
    OrganisationTypeChoices,
)
from apps.marketplace.finance_insurance_service import FinanceInsuranceService
from apps.marketplace.models import (
    EnquiryReferralActivity,
    EnquiryStatusChoices,
    FinanceInsurancePartner,
    FinanceInsurancePartnerTypeChoices,
    PartnerApplication,
    PartnerApplicationStatusChoices,
    PartnerApprovalStatusChoices,
    PartnerInviteToken,
    PartnerQuoteReviewStatusChoices,
    PartnerQuoteSubmission,
    VehicleFinanceEnquiry,
    VehicleInsuranceEnquiry,
)
from platform_core.audit.writer import record_audit_entry

logger = logging.getLogger(__name__)


PARTNER_VISIBLE_ENQUIRY_STATUSES = (
    EnquiryStatusChoices.REFERRED,
    EnquiryStatusChoices.IN_PROGRESS,
    EnquiryStatusChoices.PARTNER_RESPONDED,
    EnquiryStatusChoices.APPROVED,
    EnquiryStatusChoices.REJECTED,
    EnquiryStatusChoices.COMPLETED,
    EnquiryStatusChoices.CANCELLED,
)

PARTNER_ACTIONABLE_STATUSES = (
    EnquiryStatusChoices.REFERRED,
    EnquiryStatusChoices.IN_PROGRESS,
    EnquiryStatusChoices.PARTNER_RESPONDED,
)


def _hash_invite_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.strip().encode('utf-8')).hexdigest()


def _is_authorized_fi_staff(user, *, is_finance: Optional[bool] = None, require_partner_manage: bool = False, require_quote_record: bool = False) -> bool:
    """Strictly validates staff/admin permissions without allowing FI_PARTNER escalation."""
    if not (user and getattr(user, 'is_authenticated', False)):
        return False
    if getattr(user, 'is_effective_admin', False):
        return True
    if not getattr(user, 'is_platform_staff', False):
        return False
    if require_partner_manage and not user.has_permission('fi.partner.manage'):
        return False
    if require_quote_record and not user.has_permission('fi.quote.record'):
        return False
    if is_finance is True and not user.has_permission('fi.finance_enquiry.manage'):
        return False
    if is_finance is False and not user.has_permission('fi.insurance_enquiry.manage'):
        return False
    return True


class PartnerPortalService:
    """Orchestrates partner applications, invitations, portal referral queues, and quote reviews."""

    # -------------------------------------------------------------------------
    # Partner Applications (External Onboarding)
    # -------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def submit_partner_application(cls, *, applicant_user, data: dict[str, Any]) -> PartnerApplication:
        if not (applicant_user and applicant_user.is_authenticated):
            raise ValidationError("Authenticated user account is required to apply as a partner.")

        company_name = (data.get('company_name') or '').strip()
        if not company_name:
            raise ValidationError({'company_name': 'Company name is required.'})

        if PartnerApplication.objects.filter(
            applicant_user=applicant_user,
            status=PartnerApplicationStatusChoices.PENDING_REVIEW,
        ).exists():
            raise ValidationError("You already have a partner application pending staff review.")

        if FinanceInsurancePartner.objects.filter(name__iexact=company_name).exists():
            raise ValidationError({'company_name': f"A partner named '{company_name}' already exists."})

        app = PartnerApplication.objects.create(
            applicant_user=applicant_user,
            company_name=company_name,
            company_registration_number=(data.get('company_registration_number') or '').strip(),
            partner_type=data.get('partner_type') or FinanceInsurancePartnerTypeChoices.FINANCE,
            contact_name=(data.get('contact_name') or '').strip() or applicant_user.full_name,
            contact_email=(data.get('contact_email') or applicant_user.email).strip().lower(),
            contact_phone=(data.get('contact_phone') or '').strip(),
            website=(data.get('website') or '').strip(),
            supported_countries=data.get('supported_countries') or [],
            supported_products=data.get('supported_products') or [],
            regulator_license_number=(data.get('regulator_license_number') or '').strip(),
            compliance_documents=data.get('compliance_documents') or [],
            status=PartnerApplicationStatusChoices.PENDING_REVIEW,
        )

        record_audit_entry(
            event_type='FI_PARTNER_APPLICATION_SUBMITTED',
            action='partner_app:submit',
            resource_type='PartnerApplication',
            resource_id=str(app.id),
            actor_id=applicant_user.id,
            metadata={
                'company_name': app.company_name,
                'partner_type': app.partner_type,
                'contact_email': app.contact_email,
            },
        )
        return app

    @classmethod
    @transaction.atomic
    def approve_partner_application(
        cls,
        *,
        application: PartnerApplication,
        staff_user,
        review_notes: str = '',
        sla_response_hours: int = 48,
        enable_portal: bool = True,
    ) -> PartnerApplication:
        if not _is_authorized_fi_staff(staff_user, require_partner_manage=True):
            raise ValidationError("Authorized F&I partner management permission is required.")

        if application.status != PartnerApplicationStatusChoices.PENDING_REVIEW:
            raise ValidationError("Only pending partner applications can be approved.")

        if str(application.applicant_user_id) == str(staff_user.id):
            raise ValidationError("Applicants cannot approve their own partner application.")

        if FinanceInsurancePartner.objects.filter(name__iexact=application.company_name).exists():
            raise ValidationError(f"A partner named '{application.company_name}' already exists.")

        from platform_core.regional import get_default_jurisdiction_for_country

        countries = [str(c).strip().upper() for c in (application.supported_countries or []) if str(c).strip()]
        primary_country = countries[0] if countries and countries[0] in ('GB', 'IN') else ('IN' if 'IN' in countries and 'GB' not in countries else 'GB')

        org = Organisation.objects.create(
            name=application.company_name,
            type=OrganisationTypeChoices.FI_PARTNER,
            country=primary_country,
            jurisdiction=get_default_jurisdiction_for_country(primary_country),
            created_by=staff_user,
            is_active=True,
        )

        now = timezone.now()
        partner = FinanceInsurancePartner.objects.create(
            name=application.company_name,
            partner_type=application.partner_type,
            company_registration_number=application.company_registration_number,
            contact_name=application.contact_name,
            contact_email=application.contact_email,
            contact_phone=application.contact_phone,
            website=application.website,
            supported_countries=countries,
            supported_products=application.supported_products or [],
            regulator_license_number=application.regulator_license_number,
            sla_response_hours=sla_response_hours,
            is_active=True,
            approval_status=PartnerApprovalStatusChoices.APPROVED,
            portal_enabled=bool(enable_portal),
            approved_by=staff_user,
            approved_at=now,
            organisation=org,
            created_by=staff_user,
        )

        applicant = application.applicant_user
        org.add_member(applicant, role=OrganisationRoleChoices.OWNER)
        applicant.add_role(RoleChoices.FI_PARTNER, actor_id=staff_user.id)

        application.status = PartnerApplicationStatusChoices.APPROVED
        application.reviewed_by = staff_user
        application.reviewed_at = now
        application.review_notes = (review_notes or '').strip()
        application.created_partner = partner
        application.save(update_fields=[
            'status',
            'reviewed_by',
            'reviewed_at',
            'review_notes',
            'created_partner',
            'updated_at',
        ])

        record_audit_entry(
            event_type='FI_PARTNER_APPLICATION_APPROVED',
            action='partner_app:approve',
            resource_type='PartnerApplication',
            resource_id=str(application.id),
            actor_id=staff_user.id,
            operating_org_id=org.id,
            metadata={
                'partner_id': str(partner.id),
                'organisation_id': str(org.id),
                'applicant_user_id': str(applicant.id),
                'portal_enabled': partner.portal_enabled,
            },
        )
        return application

    @classmethod
    @transaction.atomic
    def reject_partner_application(
        cls,
        *,
        application: PartnerApplication,
        staff_user,
        review_notes: str,
    ) -> PartnerApplication:
        if not _is_authorized_fi_staff(staff_user, require_partner_manage=True):
            raise ValidationError("Authorized F&I partner management permission is required.")

        if application.status != PartnerApplicationStatusChoices.PENDING_REVIEW:
            raise ValidationError("Only pending partner applications can be rejected.")

        if str(application.applicant_user_id) == str(staff_user.id):
            raise ValidationError("Applicants cannot review their own partner application.")

        clean_notes = (review_notes or '').strip()
        if not clean_notes:
            raise ValidationError({'review_notes': 'Rejection reason is required.'})

        application.status = PartnerApplicationStatusChoices.REJECTED
        application.reviewed_by = staff_user
        application.reviewed_at = timezone.now()
        application.review_notes = clean_notes
        application.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'review_notes', 'updated_at'])

        record_audit_entry(
            event_type='FI_PARTNER_APPLICATION_REJECTED',
            action='partner_app:reject',
            resource_type='PartnerApplication',
            resource_id=str(application.id),
            actor_id=staff_user.id,
            metadata={
                'company_name': application.company_name,
                'applicant_user_id': str(application.applicant_user_id),
            },
        )
        return application

    # -------------------------------------------------------------------------
    # Partner Portal Invitations & Team Membership Governance
    # -------------------------------------------------------------------------

    @classmethod
    def ensure_partner_organisation(cls, partner: FinanceInsurancePartner, *, actor_user) -> Organisation:
        """Provision or verify an FI_PARTNER organisation for a partner directory record."""
        if partner.organisation is not None:
            if partner.organisation.type != OrganisationTypeChoices.FI_PARTNER:
                raise ValidationError("Partner is linked to a non-partner organisation type.")
            return partner.organisation

        from platform_core.regional import get_default_jurisdiction_for_country

        countries = [str(c).strip().upper() for c in (partner.supported_countries or []) if str(c).strip()]
        primary_country = countries[0] if countries and countries[0] in ('GB', 'IN') else ('IN' if 'IN' in countries and 'GB' not in countries else 'GB')
        org = Organisation.objects.create(
            name=partner.name,
            type=OrganisationTypeChoices.FI_PARTNER,
            country=primary_country,
            jurisdiction=get_default_jurisdiction_for_country(primary_country),
            created_by=actor_user,
            is_active=True,
        )
        partner.organisation = org
        partner.save(update_fields=['organisation', 'updated_at'])
        return org

    @classmethod
    @transaction.atomic
    def create_partner_invitation(
        cls,
        *,
        partner: FinanceInsurancePartner,
        invited_email: str,
        intended_org_role: str = PartnerInviteToken.IntendedOrgRoleChoices.MEMBER,
        actor_user,
        allow_owner_role: bool = False,
        enable_portal_on_staff_invite: bool = False,
        expires_hours: int = 72,
    ) -> tuple[PartnerInviteToken, str]:
        if not partner.is_active or partner.approval_status != PartnerApprovalStatusChoices.APPROVED:
            raise ValidationError("Only active, approved partners may issue portal invitations.")

        clean_email = (invited_email or '').strip().lower()
        if not clean_email:
            raise ValidationError({'invited_email': 'Invitation email is required.'})

        if intended_org_role not in PartnerInviteToken.IntendedOrgRoleChoices.values:
            raise ValidationError({'intended_org_role': 'Invalid intended organisation role.'})

        if intended_org_role == PartnerInviteToken.IntendedOrgRoleChoices.OWNER and not allow_owner_role:
            raise ValidationError({'intended_org_role': 'OWNER role invitations may only be issued by platform staff.'})

        cls.ensure_partner_organisation(partner, actor_user=actor_user)

        if enable_portal_on_staff_invite and not partner.portal_enabled:
            partner.portal_enabled = True
            partner.save(update_fields=['portal_enabled', 'updated_at'])

        now = timezone.now()
        duplicate_active = PartnerInviteToken.objects.filter(
            partner=partner,
            invited_email=clean_email,
            consumed_at__isnull=True,
            revoked_at__isnull=True,
            expires_at__gt=now,
        ).exists()
        if duplicate_active:
            raise ValidationError("An active unexpired invitation already exists for this email and partner.")

        raw_token = secrets.token_urlsafe(32)
        invite = PartnerInviteToken.objects.create(
            partner=partner,
            invited_email=clean_email,
            token_hash=_hash_invite_token(raw_token),
            intended_org_role=intended_org_role,
            expires_at=now + timedelta(hours=expires_hours),
            invited_by=actor_user,
        )

        # Explicit SMTP / email backend handling (never logs raw_token or invite_url)
        email_sent = False
        email_error = ''
        try:
            ensure_email_delivery_configured()
            frontend_base = getattr(settings, 'FRONTEND_URL', 'http://localhost:3000').rstrip('/')
            invite_url = f"{frontend_base}/partner-invite?token={raw_token}"
            sent_count = send_mail(
                subject=f"DriverXtra F&I Partner Portal Invitation — {partner.name}",
                message=(
                    f"You have been invited to access the DriverXtra F&I Partner Portal for {partner.name} "
                    f"as {intended_org_role}.\n\nAccept invitation: {invite_url}\n"
                    f"This link expires in {expires_hours} hours."
                ),
                from_email=getattr(settings, 'DEFAULT_FROM_EMAIL', 'Info@driverxtra.com'),
                recipient_list=[clean_email],
                fail_silently=False,
            )
            email_sent = bool(sent_count and sent_count > 0)
            if not email_sent:
                email_error = 'Email backend returned 0 messages sent.'
        except (smtplib.SMTPException, OSError) as exc:
            email_error = type(exc).__name__
            logger.warning(
                "Partner invite email delivery failed for invite_id=%s partner_id=%s: %s",
                invite.id,
                partner.id,
                email_error,
            )
        except Exception as exc:
            email_error = type(exc).__name__
            logger.warning(
                "Unexpected email backend failure for invite_id=%s partner_id=%s: %s",
                invite.id,
                partner.id,
                email_error,
            )

        invite._email_sent = email_sent
        invite._email_error = email_error

        record_audit_entry(
            event_type='FI_PARTNER_INVITE_ISSUED' if email_sent else 'FI_PARTNER_INVITE_EMAIL_FAILED',
            action='partner:invite',
            resource_type='PartnerInviteToken',
            resource_id=str(invite.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={
                'partner_id': str(partner.id),
                'invited_email': clean_email,
                'intended_org_role': intended_org_role,
                'email_sent': email_sent,
                'email_delivery_error': email_error,
            },
        )
        return invite, raw_token

    @classmethod
    @transaction.atomic
    def revoke_partner_invitation(cls, *, invite: PartnerInviteToken, actor_user) -> PartnerInviteToken:
        if invite.consumed_at is not None:
            raise ValidationError("Accepted invitations cannot be revoked.")
        if invite.revoked_at is not None:
            raise ValidationError("This invitation has already been revoked.")

        invite.revoked_at = timezone.now()
        invite.save(update_fields=['revoked_at', 'updated_at'])

        record_audit_entry(
            event_type='FI_PARTNER_INVITE_REVOKED',
            action='partner:invite.revoke',
            resource_type='PartnerInviteToken',
            resource_id=str(invite.id),
            actor_id=actor_user.id,
            operating_org_id=invite.partner.organisation_id,
            metadata={'partner_id': str(invite.partner_id), 'invited_email': invite.invited_email},
        )
        return invite

    @classmethod
    @transaction.atomic
    def accept_partner_invitation(
        cls,
        *,
        raw_token: str,
        new_password: str = '',
        current_password: str = '',
        first_name: str = '',
        last_name: str = '',
        acting_user=None,
    ) -> tuple[User, FinanceInsurancePartner]:
        from django.contrib.auth.password_validation import validate_password

        cleaned_token = (raw_token or '').strip()
        if not cleaned_token:
            raise ValidationError({'token': 'Invitation token is required.'})

        token_digest = _hash_invite_token(cleaned_token)
        invite = (
            PartnerInviteToken.objects.select_for_update(of=('self',))
            .select_related('partner', 'partner__organisation')
            .filter(token_hash=token_digest)
            .first()
        )
        if not invite:
            raise ValidationError({'token': 'Invalid partner invitation token.'})
        if invite.revoked_at is not None:
            raise ValidationError({'token': 'This partner invitation has been revoked.'})
        if invite.consumed_at is not None:
            raise ValidationError({'token': 'This partner invitation has already been used.'})
        if invite.expires_at < timezone.now():
            raise ValidationError({'token': 'This partner invitation has expired.'})

        partner = invite.partner
        org = partner.organisation
        if (
            not partner.is_active
            or partner.approval_status != PartnerApprovalStatusChoices.APPROVED
            or org is None
            or not org.is_active
            or org.type != OrganisationTypeChoices.FI_PARTNER
        ):
            raise ValidationError("This partner organisation is not active or approved for onboarding.")

        invited_email = invite.invited_email.strip().lower()
        if acting_user is not None and getattr(acting_user, 'is_authenticated', False):
            if acting_user.email.strip().lower() != invited_email:
                raise ValidationError(
                    {'token': 'Invitation email does not match your authenticated account.'}
                )

        existing_user = User.objects.filter(email__iexact=invited_email).first()
        now = timezone.now()

        if existing_user is not None:
            if existing_user.status in (AccountStatusChoices.SUSPENDED, AccountStatusChoices.DEACTIVATED) or not existing_user.is_active:
                raise ValidationError("Target user account is suspended or deactivated.")

            if existing_user.has_usable_password():
                # Never allow unauthenticated password overwrite on an already-initialized account
                is_same_signed_in = bool(
                    acting_user is not None
                    and getattr(acting_user, 'is_authenticated', False)
                    and str(acting_user.id) == str(existing_user.id)
                )
                if not is_same_signed_in:
                    if not current_password or not existing_user.check_password(current_password):
                        raise ValidationError(
                            "An account already exists for this email. Sign in or confirm your existing password to accept."
                        )
            else:
                if not new_password:
                    raise ValidationError({'new_password': 'A password is required to activate your account.'})
                validate_password(new_password, user=existing_user)
                existing_user.set_password(new_password)

            if first_name.strip() and not existing_user.first_name:
                existing_user.first_name = first_name.strip()
            if last_name.strip() and not existing_user.last_name:
                existing_user.last_name = last_name.strip()
            existing_user.is_email_verified = True
            existing_user.email_verified_at = existing_user.email_verified_at or now
            existing_user.status = AccountStatusChoices.ACTIVE
            existing_user.is_active = True
            existing_user.save()
            user = existing_user
        else:
            if not new_password:
                raise ValidationError({'new_password': 'Password is required to create your partner account.'})
            temp_user = User(email=invited_email, first_name=first_name.strip(), last_name=last_name.strip())
            validate_password(new_password, user=temp_user)
            user = User.objects.create_user(
                email=invited_email,
                password=new_password,
                first_name=first_name.strip(),
                last_name=last_name.strip(),
                status=AccountStatusChoices.ACTIVE,
                is_active=True,
                is_email_verified=True,
                email_verified_at=now,
                is_staff=False,
                is_superuser=False,
            )

        org.add_member(user, role=invite.intended_org_role)
        user.add_role(RoleChoices.FI_PARTNER, actor_id=user.id)

        invite.consumed_at = now
        invite.accepted_user = user
        invite.save(update_fields=['consumed_at', 'accepted_user', 'updated_at'])

        record_audit_entry(
            event_type='FI_PARTNER_INVITE_ACCEPTED',
            action='partner:invite.accept',
            resource_type='PartnerInviteToken',
            resource_id=str(invite.id),
            actor_id=user.id,
            operating_org_id=org.id,
            metadata={
                'partner_id': str(partner.id),
                'org_role': invite.intended_org_role,
            },
        )
        return user, partner

    @classmethod
    @transaction.atomic
    def revoke_partner_membership(
        cls,
        *,
        partner: FinanceInsurancePartner,
        target_user: User,
        actor_user,
        reason: str = '',
    ) -> None:
        if partner.organisation is None:
            raise ValidationError("Partner does not have a linked organisation.")

        if str(target_user.id) == str(actor_user.id):
            raise ValidationError("You cannot revoke your own partner membership.")

        membership = OrganisationMembership.objects.filter(
            organisation=partner.organisation,
            user=target_user,
            is_active=True,
        ).first()
        if not membership:
            raise ValidationError("Target user is not an active member of this partner organisation.")

        if membership.role == OrganisationRoleChoices.OWNER:
            other_owners = OrganisationMembership.objects.filter(
                organisation=partner.organisation,
                role=OrganisationRoleChoices.OWNER,
                is_active=True,
            ).exclude(user=target_user).count()
            if other_owners == 0 and not _is_authorized_fi_staff(actor_user, require_partner_manage=True):
                raise ValidationError("Cannot remove the last organisation OWNER.")

        membership.is_active = False
        membership.save(update_fields=['is_active', 'updated_at'])

        has_other_partner_orgs = OrganisationMembership.objects.filter(
            user=target_user,
            is_active=True,
            organisation__is_active=True,
            organisation__type=OrganisationTypeChoices.FI_PARTNER,
        ).exists()
        if not has_other_partner_orgs and target_user.has_role(RoleChoices.FI_PARTNER):
            target_user.remove_role(RoleChoices.FI_PARTNER, actor_id=actor_user.id)

        revoke_user_sessions(target_user)

        record_audit_entry(
            event_type='FI_PARTNER_ACCESS_REVOKED',
            action='partner:member.revoke',
            resource_type='OrganisationMembership',
            resource_id=str(membership.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={
                'partner_id': str(partner.id),
                'target_user_id': str(target_user.id),
                'reason': (reason or '').strip(),
                'session_version_bumped': True,
            },
        )

    @classmethod
    @transaction.atomic
    def set_partner_suspension(
        cls,
        *,
        partner: FinanceInsurancePartner,
        suspend: bool,
        actor_user,
        reason: str = '',
        portal_enabled: Optional[bool] = None,
    ) -> FinanceInsurancePartner:
        if not _is_authorized_fi_staff(actor_user, require_partner_manage=True):
            raise ValidationError("Authorized partner management permission required.")

        if suspend:
            partner.is_active = False
            partner.approval_status = PartnerApprovalStatusChoices.SUSPENDED
            partner.portal_enabled = False
            if reason:
                partner.notes = f"{partner.notes}\n[{timezone.now().strftime('%Y-%m-%d %H:%M')}] Suspended: {reason}".strip()
            partner.save(update_fields=['is_active', 'approval_status', 'portal_enabled', 'notes', 'updated_at'])

            if partner.organisation_id:
                for mem in OrganisationMembership.objects.filter(
                    organisation=partner.organisation, is_active=True
                ).select_related('user'):
                    revoke_user_sessions(mem.user)
        else:
            partner.is_active = True
            partner.approval_status = PartnerApprovalStatusChoices.APPROVED
            if portal_enabled is not None:
                partner.portal_enabled = bool(portal_enabled)
            if reason:
                partner.notes = f"{partner.notes}\n[{timezone.now().strftime('%Y-%m-%d %H:%M')}] Reactivated: {reason}".strip()
            partner.save(update_fields=['is_active', 'approval_status', 'portal_enabled', 'notes', 'updated_at'])

        record_audit_entry(
            event_type='FI_PARTNER_SUSPENDED' if suspend else 'FI_PARTNER_REACTIVATED',
            action='partner:suspend' if suspend else 'partner:reactivate',
            resource_type='FinanceInsurancePartner',
            resource_id=str(partner.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={
                'partner_name': partner.name,
                'suspended': suspend,
                'portal_enabled': partner.portal_enabled,
                'reason': (reason or '').strip(),
            },
        )
        return partner

    # -------------------------------------------------------------------------
    # Partner Portal Enquiry Queue, Responses & History
    # -------------------------------------------------------------------------

    @classmethod
    def get_partner_finance_queryset(cls, partner: FinanceInsurancePartner):
        return (
            VehicleFinanceEnquiry.objects.filter(
                assigned_partner=partner,
                referred_at__isnull=False,
                status__in=PARTNER_VISIBLE_ENQUIRY_STATUSES,
            )
            .select_related('buyer', 'listing', 'listing__make', 'listing__organisation', 'assigned_partner')
            .order_by('-referred_at', '-created_at')
        )

    @classmethod
    def get_partner_insurance_queryset(cls, partner: FinanceInsurancePartner):
        return (
            VehicleInsuranceEnquiry.objects.filter(
                assigned_partner=partner,
                referred_at__isnull=False,
                status__in=PARTNER_VISIBLE_ENQUIRY_STATUSES,
            )
            .select_related('buyer', 'listing', 'listing__make', 'listing__organisation', 'assigned_partner')
            .order_by('-referred_at', '-created_at')
        )

    @classmethod
    def get_partner_dashboard_metrics(cls, partner: FinanceInsurancePartner) -> dict[str, Any]:
        now = timezone.now()
        sla_cutoff = now - timedelta(hours=partner.sla_response_hours)
        fin_qs = cls.get_partner_finance_queryset(partner)
        ins_qs = cls.get_partner_insurance_queryset(partner)
        quotes_qs = PartnerQuoteSubmission.objects.filter(partner=partner)

        pending_response = (
            fin_qs.filter(status=EnquiryStatusChoices.REFERRED).count()
            + ins_qs.filter(status=EnquiryStatusChoices.REFERRED).count()
        )
        in_progress = (
            fin_qs.filter(status=EnquiryStatusChoices.IN_PROGRESS).count()
            + ins_qs.filter(status=EnquiryStatusChoices.IN_PROGRESS).count()
        )
        overdue_sla = (
            fin_qs.filter(status=EnquiryStatusChoices.REFERRED, referred_at__lt=sla_cutoff).count()
            + ins_qs.filter(status=EnquiryStatusChoices.REFERRED, referred_at__lt=sla_cutoff).count()
        )
        declined_referrals = (
            fin_qs.filter(status=EnquiryStatusChoices.REJECTED).count()
            + ins_qs.filter(status=EnquiryStatusChoices.REJECTED).count()
        )

        from django.db.models import Count, Sum

        quote_buckets = (
            quotes_qs.values('currency')
            .annotate(
                quote_count=Count('id'),
                approved_quote_count=Count('id', filter=Q(review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER)),
                indicative_offered_loan_total=Sum('offered_loan_amount'),
                indicative_annual_premium_total=Sum('annual_premium'),
            )
            .order_by('currency')
        )
        indicative_quotes_by_currency = [
            {
                'currency': (row['currency'] or '').strip().upper() or 'UNKNOWN',
                'quote_count': row['quote_count'],
                'approved_quote_count': row['approved_quote_count'],
                'indicative_offered_loan_total': str(row['indicative_offered_loan_total'] or Decimal('0.00')),
                'indicative_annual_premium_total': str(row['indicative_annual_premium_total'] or Decimal('0.00')),
            }
            for row in quote_buckets
        ]

        return {
            'partner_id': str(partner.id),
            'partner_name': partner.name,
            'organisation_country': getattr(getattr(partner, 'organisation', None), 'country', None),
            'supported_countries': list(partner.supported_countries or []),
            'sla_response_hours': partner.sla_response_hours,
            'total_assigned_enquiries': fin_qs.count() + ins_qs.count(),
            'pending_responses': pending_response,
            'in_progress_enquiries': in_progress,
            'overdue_sla_count': overdue_sla,
            'pending_quote_submissions': quotes_qs.filter(
                review_status=PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW
            ).count(),
            'approved_quotes': quotes_qs.filter(
                review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER
            ).count(),
            'rejected_declined_referrals': declined_referrals + quotes_qs.filter(
                review_status=PartnerQuoteReviewStatusChoices.REJECTED_BY_STAFF
            ).count(),
            'indicative_quotes_by_currency': indicative_quotes_by_currency,
        }

    @classmethod
    @transaction.atomic
    def partner_accept_referral(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        partner: FinanceInsurancePartner,
        actor_user,
        notes: str = '',
    ):
        cls._assert_partner_owns_referred_enquiry(enquiry, partner)
        if enquiry.status != EnquiryStatusChoices.REFERRED:
            raise ValidationError("Only newly referred enquiries can be accepted.")

        old_status = enquiry.status
        now = timezone.now()
        enquiry.status = EnquiryStatusChoices.IN_PROGRESS
        enquiry.partner_responded_at = enquiry.partner_responded_at or now
        enquiry.save(update_fields=['status', 'partner_responded_at', 'updated_at'])

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.REFERRAL_ACCEPTED,
            actor=actor_user,
            from_status=old_status,
            to_status=EnquiryStatusChoices.IN_PROGRESS,
            partner=partner,
            notes=(notes or '').strip() or f"{partner.name} accepted referral and began underwriting.",
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
        )

        record_audit_entry(
            event_type='FI_PARTNER_REFERRAL_ACCEPTED',
            action='partner:referral.accept',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={'enquiry_number': enquiry.enquiry_number, 'partner_id': str(partner.id)},
        )
        return enquiry

    @classmethod
    @transaction.atomic
    def partner_decline_referral(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        partner: FinanceInsurancePartner,
        actor_user,
        reason: str,
    ):
        cls._assert_partner_owns_referred_enquiry(enquiry, partner)
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError({'reason': 'A decline reason is required.'})
        if enquiry.status not in (EnquiryStatusChoices.REFERRED, EnquiryStatusChoices.IN_PROGRESS):
            raise ValidationError(f"Referral cannot be declined in status '{enquiry.status}'.")

        old_status = enquiry.status
        enquiry.status = EnquiryStatusChoices.REJECTED
        enquiry.partner_responded_at = timezone.now()
        enquiry.save(update_fields=['status', 'partner_responded_at', 'updated_at'])

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.PARTNER_DECLINED,
            actor=actor_user,
            from_status=old_status,
            to_status=EnquiryStatusChoices.REJECTED,
            partner=partner,
            notes=clean_reason,
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.PARTNER_AND_STAFF,
        )

        record_audit_entry(
            event_type='FI_PARTNER_REFERRAL_DECLINED',
            action='partner:referral.decline',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={'enquiry_number': enquiry.enquiry_number, 'partner_id': str(partner.id)},
        )
        return enquiry

    @classmethod
    @transaction.atomic
    def partner_update_status(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        partner: FinanceInsurancePartner,
        actor_user,
        new_status: str = EnquiryStatusChoices.IN_PROGRESS,
        notes: str = '',
    ):
        cls._assert_partner_owns_referred_enquiry(enquiry, partner)
        if new_status != EnquiryStatusChoices.IN_PROGRESS:
            raise ValidationError("Partners may only update active processing status to IN_PROGRESS via this action.")
        if enquiry.status not in (EnquiryStatusChoices.REFERRED, EnquiryStatusChoices.IN_PROGRESS):
            raise ValidationError(f"Processing status cannot be updated from '{enquiry.status}'.")

        old_status = enquiry.status
        now = timezone.now()
        enquiry.status = EnquiryStatusChoices.IN_PROGRESS
        enquiry.partner_responded_at = enquiry.partner_responded_at or now
        enquiry.save(update_fields=['status', 'partner_responded_at', 'updated_at'])

        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.PARTNER_STARTED_PROCESSING,
            actor=actor_user,
            from_status=old_status,
            to_status=EnquiryStatusChoices.IN_PROGRESS,
            partner=partner,
            notes=(notes or '').strip() or f"{partner.name} updated application processing progress.",
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.PARTNER_AND_STAFF,
        )

        record_audit_entry(
            event_type='FI_PARTNER_STATUS_UPDATED',
            action='partner:referral.status',
            resource_type='VehicleFinanceEnquiry' if is_finance else 'VehicleInsuranceEnquiry',
            resource_id=str(enquiry.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={'enquiry_number': enquiry.enquiry_number, 'to_status': EnquiryStatusChoices.IN_PROGRESS},
        )
        return enquiry

    # -------------------------------------------------------------------------
    # Partner Quote Submission, Versioning & Staff Review Workflow
    # -------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def submit_partner_quote(
        cls,
        *,
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        partner: FinanceInsurancePartner,
        actor_user,
        quote_data: dict[str, Any],
    ) -> PartnerQuoteSubmission:
        # Lock parent enquiry row to serialize version increments & concurrent checks
        is_finance = isinstance(enquiry, VehicleFinanceEnquiry)
        model_cls = VehicleFinanceEnquiry if is_finance else VehicleInsuranceEnquiry
        locked_enquiry = model_cls.objects.select_for_update().get(id=enquiry.id)

        cls._assert_partner_owns_referred_enquiry(locked_enquiry, partner)

        if locked_enquiry.status not in PARTNER_ACTIONABLE_STATUSES:
            raise ValidationError(
                f"Cannot submit a quote when enquiry is in status '{locked_enquiry.status}'."
            )

        eligible, reason = FinanceInsuranceService.check_partner_eligibility(partner, locked_enquiry)
        if not eligible:
            raise ValidationError(reason)

        valid_until = quote_data.get('valid_until')
        if valid_until is not None and valid_until < timezone.localdate():
            raise ValidationError({'valid_until': 'Quote validity date cannot be in the past.'})

        filter_kwargs = {'finance_enquiry': locked_enquiry} if is_finance else {'insurance_enquiry': locked_enquiry}
        existing_quotes = PartnerQuoteSubmission.objects.select_for_update().filter(
            partner=partner,
            **filter_kwargs,
        )
        max_ver = existing_quotes.aggregate(max_v=Max('version')).get('max_v') or 0
        next_version = max_ver + 1

        # Supersede any open pending review submission by this partner for this enquiry
        existing_quotes.filter(
            review_status=PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW,
        ).update(review_status=PartnerQuoteReviewStatusChoices.SUPERSEDED, updated_at=timezone.now())

        enquiry_currency = (
            (getattr(locked_enquiry, 'currency', '') or '').strip().upper()
            or FinanceInsuranceService.resolve_listing_authoritative_currency(
                getattr(locked_enquiry, 'listing', None)
            )
        )
        if enquiry_currency not in ('GBP', 'INR'):
            raise ValidationError({
                'currency': (
                    f"Enquiry currency '{enquiry_currency or 'UNSET'}' is unsupported for F&I quote submission. "
                    "Supported currencies are GBP and INR."
                )
            })

        supplied_currency = (quote_data.get('currency') or '').strip().upper()
        if supplied_currency:
            if supplied_currency not in ('GBP', 'INR'):
                raise ValidationError({
                    'currency': f"Unsupported quote currency '{supplied_currency}'. Supported currencies are GBP and INR."
                })
            if supplied_currency != enquiry_currency:
                raise ValidationError({
                    'currency': (
                        f"Quote currency ({supplied_currency}) must match the enquiry currency ({enquiry_currency})."
                    )
                })

        quote = PartnerQuoteSubmission(
            finance_enquiry=locked_enquiry if is_finance else None,
            insurance_enquiry=locked_enquiry if not is_finance else None,
            partner=partner,
            submitted_by=actor_user,
            version=next_version,
            external_reference=(quote_data.get('external_reference') or '').strip(),
            currency=enquiry_currency,
            offered_loan_amount=quote_data.get('offered_loan_amount'),
            deposit_required=quote_data.get('deposit_required'),
            interest_rate_percent=quote_data.get('interest_rate_percent'),
            apr_percent=quote_data.get('apr_percent'),
            loan_term_months=quote_data.get('loan_term_months'),
            monthly_instalment=quote_data.get('monthly_instalment'),
            arrangement_fee=quote_data.get('arrangement_fee'),
            total_payable=quote_data.get('total_payable'),
            annual_premium=quote_data.get('annual_premium'),
            monthly_premium=quote_data.get('monthly_premium'),
            excess_amount=quote_data.get('excess_amount'),
            policy_term_months=quote_data.get('policy_term_months'),
            coverage_summary=quote_data.get('coverage_summary') or {},
            insurer_name=(quote_data.get('insurer_name') or '').strip(),
            conditions=(quote_data.get('conditions') or '').strip(),
            partner_remarks=(quote_data.get('partner_remarks') or '').strip(),
            valid_until=valid_until,
            raw_terms=quote_data.get('raw_terms') or {},
            review_status=PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW,
        )
        quote.full_clean()
        quote.save()

        old_status = locked_enquiry.status
        locked_enquiry.status = EnquiryStatusChoices.PARTNER_RESPONDED
        locked_enquiry.partner_responded_at = timezone.now()
        locked_enquiry.save(update_fields=['status', 'partner_responded_at', 'updated_at'])

        # Pending quote stays invisible to buyer (PARTNER_AND_STAFF) until staff approves it
        EnquiryReferralActivity.objects.create(
            finance_enquiry=locked_enquiry if is_finance else None,
            insurance_enquiry=locked_enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.QUOTE_SUBMITTED,
            actor=actor_user,
            from_status=old_status,
            to_status=EnquiryStatusChoices.PARTNER_RESPONDED,
            partner=partner,
            notes=f"{partner.name} submitted quote v{next_version} for staff review.",
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.PARTNER_AND_STAFF,
        )

        record_audit_entry(
            event_type='FI_PARTNER_QUOTE_SUBMITTED',
            action='partner:quote.submit',
            resource_type='PartnerQuoteSubmission',
            resource_id=str(quote.id),
            actor_id=actor_user.id,
            operating_org_id=partner.organisation_id,
            metadata={
                'enquiry_number': locked_enquiry.enquiry_number,
                'partner_id': str(partner.id),
                'version': next_version,
            },
        )
        return quote

    @classmethod
    @transaction.atomic
    def approve_quote_submission(
        cls,
        *,
        quote: PartnerQuoteSubmission,
        staff_user,
        review_notes: str = '',
        buyer_visible_remarks: str = '',
    ) -> PartnerQuoteSubmission:
        locked_quote = PartnerQuoteSubmission.objects.select_for_update(of=('self',)).select_related(
            'partner', 'finance_enquiry', 'insurance_enquiry'
        ).get(id=quote.id)

        is_finance = locked_quote.finance_enquiry_id is not None
        if not _is_authorized_fi_staff(staff_user, is_finance=is_finance, require_quote_record=True):
            raise ValidationError("Authorized staff quote review permission is required.")

        if locked_quote.submitted_by_id and str(locked_quote.submitted_by_id) == str(staff_user.id):
            raise ValidationError("Quote submitter cannot approve their own quote.")

        if locked_quote.review_status != PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW:
            raise ValidationError(f"Only quotes pending staff review can be approved (current: {locked_quote.review_status}).")

        if locked_quote.valid_until < timezone.localdate():
            locked_quote.review_status = PartnerQuoteReviewStatusChoices.EXPIRED
            locked_quote.save(update_fields=['review_status', 'updated_at'])
            raise ValidationError("Cannot approve an expired quote. Request an updated quote from the partner.")

        model_cls = VehicleFinanceEnquiry if is_finance else VehicleInsuranceEnquiry
        enquiry_id = locked_quote.finance_enquiry_id if is_finance else locked_quote.insurance_enquiry_id
        enquiry = model_cls.objects.select_for_update().get(id=enquiry_id)

        if enquiry.status in (EnquiryStatusChoices.CANCELLED, EnquiryStatusChoices.COMPLETED):
            raise ValidationError(f"Cannot publish a quote on enquiry in status '{enquiry.status}'.")

        now = timezone.now()
        # Supersede any earlier APPROVED_FOR_BUYER quote for this enquiry before publishing this one
        filter_kwargs = {'finance_enquiry': enquiry} if is_finance else {'insurance_enquiry': enquiry}
        PartnerQuoteSubmission.objects.filter(
            review_status=PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER,
            **filter_kwargs,
        ).exclude(id=locked_quote.id).update(
            review_status=PartnerQuoteReviewStatusChoices.SUPERSEDED,
            updated_at=now,
        )

        locked_quote.review_status = PartnerQuoteReviewStatusChoices.APPROVED_FOR_BUYER
        locked_quote.reviewed_by = staff_user
        locked_quote.reviewed_at = now
        locked_quote.published_at = now
        locked_quote.review_notes = (review_notes or '').strip()
        locked_quote.save(update_fields=[
            'review_status',
            'reviewed_by',
            'reviewed_at',
            'published_at',
            'review_notes',
            'updated_at',
        ])

        snapshot = cls._build_buyer_quote_snapshot(locked_quote)
        old_status = enquiry.status
        enquiry.partner_quote_details = snapshot
        enquiry.partner_responded_at = enquiry.partner_responded_at or now
        enquiry.status = EnquiryStatusChoices.APPROVED
        if (buyer_visible_remarks or '').strip():
            enquiry.buyer_visible_remarks = buyer_visible_remarks.strip()
        elif not enquiry.buyer_visible_remarks:
            enquiry.buyer_visible_remarks = (
                f"Staff approved a verified quote from {locked_quote.partner.name} (valid until {locked_quote.valid_until.isoformat()})."
            )
        enquiry.save(update_fields=[
            'partner_quote_details',
            'partner_responded_at',
            'status',
            'buyer_visible_remarks',
            'updated_at',
        ])

        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.QUOTE_APPROVED,
            actor=staff_user,
            from_status=old_status,
            to_status=EnquiryStatusChoices.APPROVED,
            partner=locked_quote.partner,
            notes=f"Staff approved quote v{locked_quote.version} from {locked_quote.partner.name}.",
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.ALL_PARTIES,
        )

        record_audit_entry(
            event_type='FI_QUOTE_APPROVED_FOR_BUYER',
            action='staff:quote.approve',
            resource_type='PartnerQuoteSubmission',
            resource_id=str(locked_quote.id),
            actor_id=staff_user.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'partner_id': str(locked_quote.partner_id),
                'version': locked_quote.version,
            },
        )
        return locked_quote

    @classmethod
    @transaction.atomic
    def reject_quote_submission(
        cls,
        *,
        quote: PartnerQuoteSubmission,
        staff_user,
        review_notes: str,
    ) -> PartnerQuoteSubmission:
        locked_quote = PartnerQuoteSubmission.objects.select_for_update(of=('self',)).select_related(
            'partner', 'finance_enquiry', 'insurance_enquiry'
        ).get(id=quote.id)

        is_finance = locked_quote.finance_enquiry_id is not None
        if not _is_authorized_fi_staff(staff_user, is_finance=is_finance, require_quote_record=True):
            raise ValidationError("Authorized staff quote review permission is required.")

        if locked_quote.review_status != PartnerQuoteReviewStatusChoices.PENDING_STAFF_REVIEW:
            raise ValidationError(f"Only quotes pending staff review can be rejected (current: {locked_quote.review_status}).")

        clean_notes = (review_notes or '').strip()
        if not clean_notes:
            raise ValidationError({'review_notes': 'Mandatory review notes are required when rejecting a quote.'})

        locked_quote.review_status = PartnerQuoteReviewStatusChoices.REJECTED_BY_STAFF
        locked_quote.reviewed_by = staff_user
        locked_quote.reviewed_at = timezone.now()
        locked_quote.review_notes = clean_notes
        locked_quote.save(update_fields=['review_status', 'reviewed_by', 'reviewed_at', 'review_notes', 'updated_at'])

        enquiry = locked_quote.finance_enquiry if is_finance else locked_quote.insurance_enquiry
        EnquiryReferralActivity.objects.create(
            finance_enquiry=enquiry if is_finance else None,
            insurance_enquiry=enquiry if not is_finance else None,
            activity_type=EnquiryReferralActivity.ActivityTypeChoices.QUOTE_REJECTED,
            actor=staff_user,
            from_status=enquiry.status,
            to_status=enquiry.status,
            partner=locked_quote.partner,
            notes=f"Staff rejected quote v{locked_quote.version}: {clean_notes}",
            visibility_scope=EnquiryReferralActivity.VisibilityScopeChoices.PARTNER_AND_STAFF,
        )

        record_audit_entry(
            event_type='FI_QUOTE_REJECTED_BY_STAFF',
            action='staff:quote.reject',
            resource_type='PartnerQuoteSubmission',
            resource_id=str(locked_quote.id),
            actor_id=staff_user.id,
            metadata={
                'enquiry_number': enquiry.enquiry_number,
                'partner_id': str(locked_quote.partner_id),
                'version': locked_quote.version,
            },
        )
        return locked_quote

    # -------------------------------------------------------------------------
    # Internal Guards & Snapshot Formatting
    # -------------------------------------------------------------------------

    @staticmethod
    def _assert_partner_owns_referred_enquiry(
        enquiry: Union[VehicleFinanceEnquiry, VehicleInsuranceEnquiry],
        partner: FinanceInsurancePartner,
    ):
        if enquiry.assigned_partner_id != partner.id or enquiry.referred_at is None:
            raise ValidationError("Enquiry is not referred to this partner.")

    @staticmethod
    def _build_buyer_quote_snapshot(quote: PartnerQuoteSubmission) -> dict[str, Any]:
        """Builds clean JSON snapshot preserving existing BuyerFinanceInsuranceView keys."""
        snap: dict[str, Any] = {
            'quote_id': str(quote.id),
            'version': quote.version,
            'currency': quote.currency,
            'valid_until': quote.valid_until.isoformat(),
            'published_at': quote.published_at.isoformat() if quote.published_at else None,
        }
        if quote.external_reference:
            snap['partner_reference'] = quote.external_reference
        if quote.finance_enquiry_id:
            if quote.offered_loan_amount is not None:
                snap['offered_loan_amount'] = str(quote.offered_loan_amount)
            if quote.deposit_required is not None:
                snap['deposit_required'] = str(quote.deposit_required)
            if quote.interest_rate_percent is not None:
                snap['interest_rate_percent'] = str(quote.interest_rate_percent)
            if quote.apr_percent is not None:
                snap['apr_percent'] = str(quote.apr_percent)
            if quote.loan_term_months is not None:
                snap['loan_term_months'] = quote.loan_term_months
            if quote.monthly_instalment is not None:
                snap['monthly_payment'] = str(quote.monthly_instalment)
            if quote.arrangement_fee is not None:
                snap['arrangement_fee'] = str(quote.arrangement_fee)
            if quote.total_payable is not None:
                snap['total_payable'] = str(quote.total_payable)
        else:
            if quote.annual_premium is not None:
                snap['annual_premium'] = str(quote.annual_premium)
            if quote.monthly_premium is not None:
                snap['monthly_payment'] = str(quote.monthly_premium)
            if quote.excess_amount is not None:
                snap['excess_amount'] = str(quote.excess_amount)
            if quote.policy_term_months is not None:
                snap['policy_term_months'] = quote.policy_term_months
            if quote.insurer_name:
                snap['insurer_name'] = quote.insurer_name
            if quote.coverage_summary:
                snap['coverage_summary'] = quote.coverage_summary
        if quote.conditions:
            snap['conditions'] = quote.conditions
        return snap

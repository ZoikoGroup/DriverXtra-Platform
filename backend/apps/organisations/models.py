import uuid
from django.db import IntegrityError, models, transaction
from django.utils import timezone
from django.utils.text import slugify
from django.core.exceptions import ValidationError
from common.models import BaseUUIDModel
from apps.identity.models import User
from platform_core.regional import (
    CountryCode,
    validate_country_code,
    validate_jurisdiction,
    derive_country_from_jurisdiction,
    get_default_jurisdiction_for_country,
    get_country_spec,
    is_supported_country,
)


class OrganisationTypeChoices(models.TextChoices):
    INDIVIDUAL = 'INDIVIDUAL', 'Individual / Personal Garage'
    DEALER_GROUP = 'DEALER_GROUP', 'Dealer Group'
    WORKSHOP = 'WORKSHOP', 'Workshop'
    FLEET_OPERATOR = 'FLEET_OPERATOR', 'Fleet Operator'
    FI_PARTNER = 'FI_PARTNER', 'Finance & Insurance Partner'
    INTERNAL_OPS = 'INTERNAL_OPS', 'Internal Operations'


class OrganisationRoleChoices(models.TextChoices):
    OWNER = 'OWNER', 'Owner'
    ADMIN = 'ADMIN', 'Admin'
    MEMBER = 'MEMBER', 'Member'
    TECHNICIAN = 'TECHNICIAN', 'Technician'
    ANALYST = 'ANALYST', 'Analyst'


class Organisation(BaseUUIDModel):
    """Tenant / Business Entity model (e.g. Dealer Group, Workshop Bay, Fleet)."""

    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=255, unique=True, db_index=True, blank=True)
    type = models.CharField(
        max_length=50,
        choices=OrganisationTypeChoices.choices,
        default=OrganisationTypeChoices.INDIVIDUAL,
    )
    country = models.CharField(
        max_length=2,
        default=CountryCode.GB,
        db_index=True,
        help_text="Authoritative ISO 3166-1 alpha-2 country code (e.g. IN, GB, US, DE).",
    )
    jurisdiction = models.CharField(
        max_length=50,
        default='GB-ENG',
        blank=True,
        help_text="Authoritative ISO 3166-2 legal jurisdiction (e.g. IN-TG, GB-ENG).",
    )
    created_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='created_organisations',
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = 'Organisation'
        verbose_name_plural = 'Organisations'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['country', 'is_active']),
            models.Index(fields=['jurisdiction', 'is_active']),
        ]

    def __str__(self):
        return f"{self.name} ({self.type}) [{self.country}:{self.jurisdiction}]"

    def clean(self):
        super().clean()

        # 1. Populate slug candidate if not present
        if not self.slug and self.name:
            base_slug = slugify(self.name) or "org"
            candidate = base_slug
            counter = 1
            while Organisation.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base_slug}-{counter}"
                counter += 1
            self.slug = candidate

        # 2. Harmonize missing country from jurisdiction if jurisdiction is provided
        if self.jurisdiction and not self.country:
            derived = derive_country_from_jurisdiction(self.jurisdiction)
            if derived:
                self.country = derived
            else:
                self.country = CountryCode.GB.value

        # 3. Harmonize missing jurisdiction from country if country is provided
        if self.country and not self.jurisdiction:
            if is_supported_country(self.country):
                self.jurisdiction = get_default_jurisdiction_for_country(self.country)

        # 4. Validate country code strictly
        self.country = validate_country_code(self.country)

        # 5. Validate jurisdiction strictly and reject country/jurisdiction mismatch
        self.jurisdiction = validate_jurisdiction(self.country, self.jurisdiction)

        # 6. Prevent country changes that diverge from existing dependent records
        if not self._state.adding and self.pk:
            old_country = (
                Organisation.objects.filter(pk=self.pk)
                .values_list('country', flat=True)
                .first()
            )
            if old_country and old_country.strip().upper() != self.country.strip().upper():
                self.validate_country_change_compatibility(self.country, old_country=old_country)

    def validate_country_change_compatibility(self, new_country: str, old_country: str | None = None):
        """Rejects country updates when existing workshop or currency-scoped records would diverge."""
        from apps.workshops.models import WorkshopProfile
        from apps.marketplace.models import VehicleListing, SparePartListing, AdvertisingCampaign

        target_currency = get_country_spec(new_country).default_currency.value
        old_label = (old_country or self.country or '').strip().upper()
        new_label = (new_country or '').strip().upper()

        if WorkshopProfile.objects.filter(organisation_id=self.pk).exists():
            raise ValidationError({
                'country': (
                    f"Cannot change organisation country from '{old_label}' to '{new_label}' "
                    "while a WorkshopProfile exists for this organisation."
                )
            })

        if (
            VehicleListing.objects.filter(organisation_id=self.pk).exclude(currency=target_currency).exists()
            or SparePartListing.objects.filter(organisation_id=self.pk).exclude(currency=target_currency).exists()
            or AdvertisingCampaign.objects.filter(organisation_id=self.pk).exclude(currency=target_currency).exists()
        ):
            raise ValidationError({
                'country': (
                    f"Cannot change organisation country from '{old_label}' to '{new_label}' "
                    f"while existing inventory or campaign records use a currency other than '{target_currency}'."
                )
            })

    def save(self, *args, **kwargs):
        if not self.slug:
            base_slug = slugify(self.name) or "org"
            candidate = base_slug
            counter = 1
            while Organisation.objects.filter(slug=candidate).exclude(pk=self.pk).exists():
                candidate = f"{base_slug}-{counter}"
                counter += 1
            self.slug = candidate

        if self.jurisdiction and not self.country:
            derived = derive_country_from_jurisdiction(self.jurisdiction)
            if derived:
                self.country = derived

        if self.country and not self.jurisdiction:
            if is_supported_country(self.country):
                self.jurisdiction = get_default_jurisdiction_for_country(self.country)

        self.full_clean()
        super().save(*args, **kwargs)

    @property
    def regional_specification(self):
        """Returns authoritative CountrySpecification for this organisation."""
        return get_country_spec(self.country)

    @property
    def subdivision_specification(self):
        """Returns SubdivisionSpecification for this organisation's jurisdiction."""
        spec = self.regional_specification
        return spec.get_subdivision(self.jurisdiction)

    def is_member(self, user: User) -> bool:
        if not (user and user.is_authenticated):
            return False
        return self.memberships.filter(user=user, is_active=True).exists()

    def get_member_role(self, user: User) -> str | None:
        if not (user and user.is_authenticated):
            return None
        membership = self.memberships.filter(user=user, is_active=True).first()
        return membership.role if membership else None

    def add_member(
        self,
        user: User,
        role: str = OrganisationRoleChoices.MEMBER,
        actor_id=None,
    ) -> 'OrganisationMembership':
        membership = OrganisationMembership.objects.filter(organisation=self, user=user).first()
        if membership is None:
            membership = OrganisationMembership(
                organisation=self,
                user=user,
                role=role,
                is_active=True,
            )
            if actor_id is not None:
                membership._sync_actor_id = actor_id
            try:
                with transaction.atomic():
                    membership.save()
                return membership
            except IntegrityError:
                membership = OrganisationMembership.objects.get(organisation=self, user=user)

        updated_fields = []
        if not membership.is_active:
            membership.is_active = True
            updated_fields.append('is_active')
        if (
            membership.role != role
            and membership.role != OrganisationRoleChoices.OWNER
            and role != OrganisationRoleChoices.OWNER
        ):
            membership.role = role
            updated_fields.append('role')

        if updated_fields:
            if actor_id is not None:
                membership._sync_actor_id = actor_id
            membership.save(update_fields=updated_fields + ['updated_at'])
        elif self.type == OrganisationTypeChoices.WORKSHOP:
            from .role_sync import sync_workshop_role_for_user
            sync_workshop_role_for_user(
                user,
                actor_id=actor_id,
                revoke_if_ineligible=False,
            )
        return membership


class OrganisationMembership(BaseUUIDModel):
    """Represents a user's role and membership inside a specific organisation."""

    organisation = models.ForeignKey(
        Organisation,
        on_delete=models.CASCADE,
        related_name='memberships',
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='organisation_memberships',
    )
    role = models.CharField(
        max_length=50,
        choices=OrganisationRoleChoices.choices,
        default=OrganisationRoleChoices.MEMBER,
    )
    is_active = models.BooleanField(default=True)
    joined_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = 'Organisation Membership'
        verbose_name_plural = 'Organisation Memberships'
        unique_together = ('organisation', 'user')
        indexes = [
            models.Index(fields=['organisation', 'user']),
            models.Index(fields=['organisation', 'role']),
        ]

    def __str__(self):
        return f"{self.user.email} -> {self.organisation.name} ({self.role})"

from django.db import migrations

WORKSHOP_OPERATIONAL_ROLES = ('OWNER', 'ADMIN', 'TECHNICIAN')


def sync_workshop_role_for_eligible_memberships(apps, schema_editor):
    """
    Backfills RoleChoices.WORKSHOP for active users holding an active operational
    membership (OWNER, ADMIN, TECHNICIAN) in an active, verified WORKSHOP
    organisation. Preserves SELLER, BUYER, and all other existing roles.
    """
    UserRole = apps.get_model('identity', 'UserRole')
    OrganisationMembership = apps.get_model('organisations', 'OrganisationMembership')

    eligible_user_ids = (
        OrganisationMembership.objects.filter(
            is_active=True,
            role__in=WORKSHOP_OPERATIONAL_ROLES,
            organisation__is_active=True,
            organisation__type='WORKSHOP',
            organisation__workshop_profile__is_verified=True,
            user__is_active=True,
            user__status='ACTIVE',
        )
        .values_list('user_id', flat=True)
        .distinct()
    )

    for user_id in eligible_user_ids.iterator():
        UserRole.objects.get_or_create(user_id=user_id, role='WORKSHOP')


class Migration(migrations.Migration):

    dependencies = [
        ('organisations', '0004_alter_organisation_type'),
        ('identity', '0018_alter_userrole_role'),
        ('workshops', '0015_workorderlabourentry_and_more'),
    ]

    operations = [
        # Additive reconciliation: once granted, a backfilled WORKSHOP role cannot
        # safely be distinguished from a pre-existing or manually granted role,
        # so reverse is intentionally a no-op to avoid revoking valid access.
        migrations.RunPython(
            sync_workshop_role_for_eligible_memberships,
            migrations.RunPython.noop,
        ),
    ]

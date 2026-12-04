from django.db import migrations

# Phase 1 Staff RBAC Security Hardening:
# Seeds granular permissions for Finance & Insurance operations (granted to FINANCE_OFFICER),
# plus explicitly scoped administrative permissions for Workshop Oversight, Workshop Tax
# Authorization, Buyer Oversight, Order Monitoring, and Commercial/B2B Management.
# Platform ADMIN / superusers hold every permission when operating in ADMIN context.

PERMISSIONS = [
    (
        'fi.finance_enquiry.manage',
        'Finance Enquiry Management',
        'View and manage buyer vehicle finance enquiries and F&I overview metrics.',
        ['FINANCE_OFFICER'],
    ),
    (
        'fi.insurance_enquiry.manage',
        'Insurance Enquiry Management',
        'View and manage buyer vehicle insurance enquiries and F&I overview metrics.',
        ['FINANCE_OFFICER'],
    ),
    (
        'fi.partner.manage',
        'F&I Partner Directory Management',
        'Create, edit, enable, disable, and manage finance and insurance partner records.',
        ['FINANCE_OFFICER'],
    ),
    (
        'fi.referral.dispatch',
        'F&I Partner Assignment & Referral Dispatch',
        'Inspect eligible partners, assign partners, and dispatch enquiry referrals.',
        ['FINANCE_OFFICER'],
    ),
    (
        'fi.quote.record',
        'F&I Quote Recording & Status Update',
        'Record partner quote details and update finance or insurance enquiry statuses.',
        ['FINANCE_OFFICER'],
    ),
    (
        'workshop.oversight',
        'Workshop Booking Oversight',
        'Inspect platform-wide workshop bookings and operational compliance logs.',
        [],
    ),
    (
        'workshop.tax.manage',
        'Workshop Tax Collection Authorization',
        'Grant or revoke workshop tax collection authorization.',
        [],
    ),
    (
        'buyer.view',
        'Buyer Account Oversight',
        'Inspect platform buyer accounts, orders, and activity history.',
        [],
    ),
    (
        'order.view',
        'Platform Order Monitoring',
        'Monitor platform-wide customer orders across vehicles and spare parts.',
        [],
    ),
    (
        'commercial.manage',
        'Commercial & B2B Control Plane',
        'Manage commercial SKUs, rate schedules, B2B dealer tiers, and pricing rules.',
        [],
    ),
]


def seed_phase1_rbac_permissions(apps, schema_editor):
    Permission = apps.get_model('identity', 'Permission')
    StaffRole = apps.get_model('identity', 'StaffRole')
    StaffRolePermission = apps.get_model('identity', 'StaffRolePermission')

    for code, name, description, granted_roles in PERMISSIONS:
        perm, _ = Permission.objects.get_or_create(
            code=code,
            defaults={'name': name, 'description': description},
        )
        if granted_roles:
            for role in StaffRole.objects.filter(code__in=granted_roles):
                StaffRolePermission.objects.get_or_create(staff_role=role, permission=perm)


def remove_phase1_rbac_permissions(apps, schema_editor):
    Permission = apps.get_model('identity', 'Permission')
    StaffRolePermission = apps.get_model('identity', 'StaffRolePermission')
    codes = [item[0] for item in PERMISSIONS]
    StaffRolePermission.objects.filter(permission__code__in=codes).delete()
    Permission.objects.filter(code__in=codes).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('identity', '0015_deliveryaddress'),
    ]

    operations = [
        migrations.RunPython(seed_phase1_rbac_permissions, remove_phase1_rbac_permissions),
    ]

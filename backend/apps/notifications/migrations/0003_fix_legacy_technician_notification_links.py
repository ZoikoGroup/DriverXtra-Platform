import uuid
from urllib.parse import parse_qs, urlencode, urlparse

from django.db import migrations

TECHNICIAN_ONLY_WORKSHOP_EVENTS = (
    'workshop.workorder.assigned',
    'workshop.workorder.reassigned',
    'workshop.workorder.task_assigned',
    'workshop.workorder.task_reassigned',
    'workshop.workorder.rework_required',
    'workshop.booking.technician_assigned',
    'workshop.booking.technician_reassigned',
)


def _safe_uuid(value):
    if not value:
        return None
    try:
        return uuid.UUID(str(value).strip())
    except (ValueError, TypeError, AttributeError):
        return None


def fix_legacy_technician_notification_links(apps, schema_editor):
    """
    Updates legacy Technician-targeted notifications whose links still point to
    '/platform?tab=workshop_landing' so they point to '/platform?tab=technician_dashboard'
    with preserved WorkOrder / task / booking identifiers.

    Strictly scoped to positively identified Technician-only event types; Owner/Admin
    notifications remain untouched.
    """
    Notification = apps.get_model('notifications', 'Notification')
    WorkOrder = apps.get_model('workshops', 'WorkOrder')
    WorkOrderTask = apps.get_model('workshops', 'WorkOrderTask')

    candidates = Notification.objects.filter(
        event_type__in=TECHNICIAN_ONLY_WORKSHOP_EVENTS,
        link__contains='workshop_landing',
    )

    for notif in candidates.iterator():
        parsed = urlparse(notif.link or '')
        if parsed.path != '/platform':
            continue
        query = parse_qs(parsed.query, keep_blank_values=False)
        tabs = [t.strip().lower() for t in query.get('tab', []) if t.strip()]
        if tabs != ['workshop_landing']:
            continue

        params = {'tab': 'technician_dashboard'}
        existing_wo_id = (query.get('work_order_id') or [''])[0].strip()
        existing_task_id = (query.get('task_id') or [''])[0].strip()
        existing_booking_id = (query.get('booking_id') or [''])[0].strip()

        res_type = (notif.resource_type or '').strip()
        res_id = (notif.resource_id or '').strip()

        if existing_wo_id:
            params['work_order_id'] = existing_wo_id
        if existing_task_id:
            params['task_id'] = existing_task_id
        if existing_booking_id:
            params['booking_id'] = existing_booking_id

        if res_type == 'WorkOrder' and res_id and 'work_order_id' not in params:
            params['work_order_id'] = res_id
        elif res_type == 'WorkOrderTask' and res_id:
            if 'task_id' not in params:
                params['task_id'] = res_id
            if 'work_order_id' not in params:
                task_uuid = _safe_uuid(res_id)
                if task_uuid:
                    wo_id = (
                        WorkOrderTask.objects.filter(id=task_uuid)
                        .values_list('work_order_id', flat=True)
                        .first()
                    )
                    if wo_id:
                        params['work_order_id'] = str(wo_id)
        elif res_type == 'WorkshopBooking' and res_id:
            if 'booking_id' not in params:
                params['booking_id'] = res_id
            if 'work_order_id' not in params:
                booking_uuid = _safe_uuid(res_id)
                if booking_uuid:
                    wo_id = (
                        WorkOrder.objects.filter(booking_id=booking_uuid)
                        .values_list('id', flat=True)
                        .first()
                    )
                    if wo_id:
                        params['work_order_id'] = str(wo_id)

        for key, values in query.items():
            if key in ('tab', 'subtab', 'work_order_id', 'task_id', 'booking_id'):
                continue
            if values and values[0]:
                params[key] = values[0]

        new_link = f"/platform?{urlencode(params)}"
        if new_link != notif.link:
            notif.link = new_link
            notif.save(update_fields=['link', 'updated_at'])


class Migration(migrations.Migration):

    dependencies = [
        ('notifications', '0002_notification_in_app_suppressed_and_more'),
        ('workshops', '0015_workorderlabourentry_and_more'),
    ]

    operations = [
        # Reversing would restore broken '/platform?tab=workshop_landing' links on
        # technician notifications, so reverse is intentionally a no-op.
        migrations.RunPython(
            fix_legacy_technician_notification_links,
            migrations.RunPython.noop,
        ),
    ]

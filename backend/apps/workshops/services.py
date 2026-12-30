import logging
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction, IntegrityError, models
from django.core.exceptions import ValidationError as DjangoValidationError, PermissionDenied
from django.utils import timezone

from apps.workshops.models import (
    WorkshopProfile,
    WorkshopBooking,
    BookingServiceItem,
    WorkshopService,
    WorkshopQuotation,
    QuotationLineItem,
    BookingStatusChoices,
    QuotationStatusChoices,
    DepositStatusChoices,
    LineItemTypeChoices,
    WorkOrder,
    WorkOrderTask,
    WorkOrderPartUsage,
    WorkOrderLabourEntry,
    WorkOrderStatusChoices,
    WorkOrderTaskStatusChoices,
    ChangeOrder,
    ChangeOrderLineItem,
    ChangeOrderStatusChoices,
    WorkshopReview,
    ReviewStatusChoices,
    WorkshopDepositWebhookEvent,
)
from apps.workshops.models import _quotation_transition  # service-owned status transitions (AUT-01)
from apps.garage.models import GarageVehicle
from apps.catalogue.models import Part
from apps.identity.models import User
from platform_core.audit.writer import record_audit_entry
from apps.notifications.services import create_notification
from apps.workshops.deposit_service import WorkshopDepositPaymentService
from apps.workshops.notification_helpers import (
    buyer_workshop_booking_link,
    dispatch_notifications,
    get_active_workshop_technician,
    get_work_order_assigned_technicians,
    get_workshop_manager_recipients,
    technician_work_order_link,
    workshop_manager_booking_link,
    workshop_manager_work_order_link,
)

logger = logging.getLogger(__name__)


class CapacityExceededError(DjangoValidationError):
    """Raised when an appointment exceeds the workshop's simultaneous bay capacity."""
    pass


class BookingService:

    @classmethod
    def create_booking(cls, buyer: User, data: dict) -> WorkshopBooking:
        """
        Creates a new customer booking request with vehicle snapshot and service items.
        """
        workshop_id = data['workshop_id']
        vehicle_id = data['vehicle_id']
        service_ids = data.get('service_ids', [])
        preferred_date = data['preferred_date']
        preferred_time_slot = data.get('preferred_time_slot', '')
        customer_notes = data.get('customer_notes', '')
        reported_faults = data.get('reported_faults', '')

        with transaction.atomic():
            workshop = WorkshopProfile.objects.select_related('organisation').get(id=workshop_id)
            if not workshop.is_accepting_bookings:
                raise DjangoValidationError("This workshop is currently not accepting new bookings.")

            vehicle = GarageVehicle.objects.get(id=vehicle_id, user=buyer)
            if vehicle.is_archived:
                raise DjangoValidationError("Cannot book an appointment for an archived vehicle.")

            booking = WorkshopBooking(
                workshop=workshop,
                buyer=buyer,
                vehicle=vehicle,
                preferred_date=preferred_date,
                preferred_time_slot=preferred_time_slot,
                customer_notes=customer_notes,
                reported_faults=reported_faults,
                status=BookingStatusChoices.REQUESTED,
            )
            booking.save()

            # Attach requested services
            if service_ids:
                services = WorkshopService.objects.filter(id__in=service_ids, workshop=workshop, is_active=True)
                for service in services:
                    BookingServiceItem.objects.create(
                        booking=booking,
                        service=service,
                        service_name=service.name,
                        service_price=service.base_price,
                        currency=service.currency,
                    )

            # Record audit entry
            audit = record_audit_entry(
                event_type="workshop.booking.created",
                action="workshop:booking.create",
                resource_type="WorkshopBooking",
                resource_id=str(booking.id),
                actor_id=buyer.id,
                metadata={
                    "booking_number": booking.booking_number,
                    "workshop_id": str(workshop.id),
                    "workshop_name": workshop.display_name,
                    "preferred_date": str(preferred_date),
                    "vehicle_plate": booking.vehicle_registration_plate,
                },
            )

            # Send notification to active workshop managers (OWNER + ADMIN)
            managers = get_workshop_manager_recipients(workshop, exclude_user_id=buyer.id)
            dispatch_notifications(
                managers,
                audit_entry=audit,
                title=f"New Booking Request #{booking.booking_number}",
                message=f"{buyer.full_name or buyer.email} requested a booking for {booking.vehicle_make} {booking.vehicle_model} on {preferred_date}.",
                link=workshop_manager_booking_link(booking.id),
                resource_type="WorkshopBooking",
                resource_id=str(booking.id),
                event_type="workshop.booking.created",
            )

            return booking

    @classmethod
    def accept_booking(cls, booking: WorkshopBooking, actor: User, internal_notes: str = '') -> WorkshopBooking:
        with transaction.atomic():
            booking = WorkshopBooking.objects.select_for_update(of=('self',)).select_related('assigned_technician').get(id=booking.id)
            previous_tech = booking.assigned_technician
            if booking.status not in (BookingStatusChoices.REQUESTED, BookingStatusChoices.UNDER_REVIEW):
                raise DjangoValidationError(f"Cannot accept booking in current status: {booking.status}")

            booking.status = BookingStatusChoices.ACCEPTED
            if internal_notes:
                booking.internal_notes = internal_notes
            booking.save(update_fields=['status', 'internal_notes', 'updated_at'])

            audit = record_audit_entry(
                event_type="workshop.booking.accepted",
                action="workshop:booking.accept",
                resource_type="WorkshopBooking",
                resource_id=str(booking.id),
                actor_id=actor.id,
                metadata={"booking_number": booking.booking_number, "status": booking.status},
            )

            try:
                actor_id = actor.id if actor else None
                if audit and booking.buyer and booking.buyer_id != actor_id:
                    create_notification(
                        recipient=booking.buyer,
                        audit_entry=audit,
                        title=f"Booking Accepted #{booking.booking_number}",
                        message=f"{booking.workshop.display_name} has accepted your booking request.",
                        link=buyer_workshop_booking_link(booking.id),
                        resource_type="WorkshopBooking",
                        resource_id=str(booking.id),
                        event_type="workshop.booking.accepted",
                    )
            except Exception as e:
                logger.warning("Failed to dispatch accept notification: %s", e)

            return booking

    @classmethod
    def reject_booking(cls, booking: WorkshopBooking, reason: str, actor: User) -> WorkshopBooking:
        if not reason or not reason.strip():
            raise DjangoValidationError("A rejection reason is mandatory.")

        with transaction.atomic():
            booking = WorkshopBooking.objects.select_for_update(of=('self',)).select_related('assigned_technician').get(id=booking.id)
            previous_tech = booking.assigned_technician
            if booking.status in (BookingStatusChoices.CONFIRMED, BookingStatusChoices.CANCELLED, BookingStatusChoices.REJECTED):
                raise DjangoValidationError(f"Cannot reject booking in current status: {booking.status}")

            booking.status = BookingStatusChoices.REJECTED
            booking.rejection_reason = reason.strip()
            booking.save(update_fields=['status', 'rejection_reason', 'updated_at'])

            audit = record_audit_entry(
                event_type="workshop.booking.rejected",
                action="workshop:booking.reject",
                resource_type="WorkshopBooking",
                resource_id=str(booking.id),
                actor_id=actor.id,
                metadata={"booking_number": booking.booking_number, "reason": reason},
            )

            try:
                actor_id = actor.id if actor else None
                if audit and booking.buyer and booking.buyer_id != actor_id:
                    create_notification(
                        recipient=booking.buyer,
                        audit_entry=audit,
                        title=f"Booking Update #{booking.booking_number}",
                        message=f"{booking.workshop.display_name} could not accept your booking: {reason}",
                        link=buyer_workshop_booking_link(booking.id),
                        resource_type="WorkshopBooking",
                        resource_id=str(booking.id),
                        event_type="workshop.booking.rejected",
                    )
            except Exception as e:
                logger.warning("Failed to dispatch rejection notification: %s", e)

            return booking

    @classmethod
    def schedule_appointment(
        cls,
        booking: WorkshopBooking,
        start_time,
        end_time,
        technician_id=None,
        internal_notes: str = '',
        actor: User = None,
    ) -> WorkshopBooking:
        """
        Transaction-safe appointment slot allocation checking workshop simultaneous bay capacity.
        """
        if end_time <= start_time:
            raise DjangoValidationError("Scheduled appointment end time must be after start time.")

        with transaction.atomic():
            # Lock the workshop profile row to serialize concurrent scheduling
            workshop = WorkshopProfile.objects.select_for_update().get(id=booking.workshop_id)
            booking = WorkshopBooking.objects.select_for_update(of=('self',)).select_related('assigned_technician').get(id=booking.id)
            previous_tech = booking.assigned_technician

            if booking.status in (BookingStatusChoices.CANCELLED, BookingStatusChoices.REJECTED):
                raise DjangoValidationError(f"Cannot schedule an appointment for a {booking.status} booking.")

            # Count overlapping confirmed / scheduled appointments
            overlapping_count = WorkshopBooking.objects.filter(
                workshop=workshop,
                status__in=[BookingStatusChoices.ACCEPTED, BookingStatusChoices.CONFIRMED, BookingStatusChoices.QUOTED],
                scheduled_appointment_start__lt=end_time,
                scheduled_appointment_end__gt=start_time,
            ).exclude(id=booking.id).count()

            if overlapping_count >= workshop.bay_capacity:
                raise CapacityExceededError(
                    f"Workshop bay capacity ({workshop.bay_capacity}) is fully booked during this time window ({overlapping_count} active bookings)."
                )

            booking.scheduled_appointment_start = start_time
            booking.scheduled_appointment_end = end_time
            booking.status = BookingStatusChoices.CONFIRMED

            assigned_tech_obj = None
            if technician_id:
                from apps.workshops.permissions import is_workshop_assignable_technician
                tech = User.objects.filter(id=technician_id).first()
                if not tech:
                    raise DjangoValidationError("Selected technician does not exist.")
                if not tech.is_active or not is_workshop_assignable_technician(tech, workshop):
                    raise DjangoValidationError(
                        "Assigned technician must be an active operational member of this workshop organisation."
                    )
                booking.assigned_technician = tech
                assigned_tech_obj = tech
            if internal_notes:
                booking.internal_notes = internal_notes

            booking.save()

            actor_id = actor.id if actor else None
            audit = record_audit_entry(
                event_type="workshop.booking.scheduled",
                action="workshop:booking.schedule",
                resource_type="WorkshopBooking",
                resource_id=str(booking.id),
                actor_id=(actor.id if actor else booking.workshop.organisation.created_by.id),
                metadata={
                    "booking_number": booking.booking_number,
                    "scheduled_start": start_time.isoformat(),
                    "scheduled_end": end_time.isoformat(),
                },
            )

            try:
                if audit and booking.buyer_id != actor_id:
                    create_notification(
                        recipient=booking.buyer,
                        audit_entry=audit,
                        title=f"Appointment Confirmed #{booking.booking_number}",
                        message=f"Your appointment at {workshop.display_name} has been scheduled for {start_time.strftime('%d %b %Y at %H:%M')}.",
                        link=buyer_workshop_booking_link(booking.id),
                        resource_type="WorkshopBooking",
                        resource_id=str(booking.id),
                        event_type="workshop.booking.scheduled",
                    )
            except Exception as e:
                logger.warning("Failed to dispatch schedule notification: %s", e)

            # Notify assigned technician (and previous technician on reassignment)
            prev_tech_id = previous_tech.id if previous_tech else None
            if assigned_tech_obj and prev_tech_id != assigned_tech_obj.id:
                existing_wo = getattr(booking, 'work_order', None)
                tech_link = (
                    technician_work_order_link(existing_wo.id, booking_id=booking.id)
                    if existing_wo
                    else f"/platform?tab=technician_dashboard&booking_id={booking.id}"
                )
                tech_res_type = "WorkOrder" if existing_wo else "WorkshopBooking"
                tech_res_id = str(existing_wo.id if existing_wo else booking.id)

                tech_audit = record_audit_entry(
                    event_type="workshop.booking.technician_assigned",
                    action="workshop:booking.assign_technician",
                    resource_type=tech_res_type,
                    resource_id=tech_res_id,
                    actor_id=actor_id,
                    metadata={
                        "booking_number": booking.booking_number,
                        "technician_id": str(assigned_tech_obj.id),
                        "previous_technician_id": str(prev_tech_id) if prev_tech_id else None,
                    },
                )
                valid_new_tech = get_active_workshop_technician(
                    assigned_tech_obj, workshop, exclude_user_id=actor_id
                )
                if valid_new_tech:
                    dispatch_notifications(
                        [valid_new_tech],
                        audit_entry=tech_audit,
                        title=f"Appointment Assigned #{booking.booking_number}",
                        message=(
                            f"You have been assigned to appointment #{booking.booking_number} "
                            f"({booking.vehicle_make} {booking.vehicle_model}) on {start_time.strftime('%d %b %Y at %H:%M')}."
                        ),
                        link=tech_link,
                        resource_type=tech_res_type,
                        resource_id=tech_res_id,
                        event_type="workshop.booking.technician_assigned",
                    )

                if previous_tech:
                    valid_prev_tech = get_active_workshop_technician(
                        previous_tech, workshop, exclude_user_id=actor_id
                    )
                    if valid_prev_tech and valid_prev_tech.id != assigned_tech_obj.id:
                        dispatch_notifications(
                            [valid_prev_tech],
                            audit_entry=tech_audit,
                            title=f"Appointment Reassigned #{booking.booking_number}",
                            message=(
                                f"Your technician assignment for appointment #{booking.booking_number} "
                                f"({booking.vehicle_make} {booking.vehicle_model}) has been reassigned."
                            ),
                            link="/platform?tab=technician_dashboard",
                            resource_type="WorkshopBooking",
                            resource_id=str(booking.id),
                            event_type="workshop.booking.technician_reassigned",
                        )

            return booking

    @classmethod
    def cancel_booking(cls, booking: WorkshopBooking, reason: str, actor: User) -> WorkshopBooking:
        from apps.workshops.refund_service import WorkshopRefundService
        return WorkshopRefundService.process_booking_cancellation_refunds(
            booking=booking,
            reason=reason,
            actor=actor,
        )


class QuotationService:

    @classmethod
    def create_or_revise_quotation(cls, booking: WorkshopBooking, data: dict, actor: User) -> WorkshopQuotation:
        """
        Creates a new draft quotation, or increments version if a previous quote was issued/rejected.
        """
        workshop_currency = booking.workshop.currency
        client_currency = data.get('currency')
        if client_currency and client_currency.strip().upper() != workshop_currency.upper():
            raise DjangoValidationError(
                f"Conflicting quotation currency '{client_currency}' rejected. "
                f"Quotation must use workshop currency '{workshop_currency}'."
            )

        line_items_data = data.get('line_items', [])
        discount_amount = data.get('discount_amount', Decimal('0.00'))
        tax_rate_percent = data.get('tax_rate_percent')
        valid_until = data.get('valid_until')
        workshop_notes = data.get('workshop_notes', '')
        terms_and_conditions = data.get('terms_and_conditions', '')
        requires_deposit = data.get('requires_deposit')
        deposit_percentage = data.get('deposit_percentage')
        deposit_amount = data.get('deposit_amount')

        with transaction.atomic():
            # Lock any draft quotation before the booking: issue/accept/reject lock quotation -> booking,
            # and saving the draft below re-locks the quotation row (AUT-01), so keep the same order.
            list(
                WorkshopQuotation.objects.select_for_update(of=('self',))
                .filter(booking_id=booking.id, status=QuotationStatusChoices.DRAFT)
                .order_by('pk')  # deterministic: Meta.ordering would lock by -version
                .values_list('id', flat=True)
            )
            # Lock booking row to prevent concurrent version assignment races
            booking = WorkshopBooking.objects.select_for_update(of=('self',)).select_related('assigned_technician').get(id=booking.id)
            previous_tech = booking.assigned_technician

            if requires_deposit is None and getattr(booking.workshop, 'requires_deposit', False):
                requires_deposit = True
                if deposit_percentage is None:
                    deposit_percentage = getattr(booking.workshop, 'default_deposit_percentage', Decimal('0.00'))

            # Check if an existing unissued DRAFT quotation exists for this booking
            draft_quotation = WorkshopQuotation.objects.filter(
                booking=booking,
                status=QuotationStatusChoices.DRAFT,
            ).order_by('-version').first()

            if draft_quotation:
                quotation = draft_quotation
                # Clear existing draft line items to replace with revised items
                quotation.line_items.all().delete()
                quotation.discount_amount = discount_amount
                if tax_rate_percent is not None:
                    quotation.tax_rate_percent = tax_rate_percent
                quotation.valid_until = valid_until
                quotation.workshop_notes = workshop_notes
                quotation.terms_and_conditions = terms_and_conditions
                if requires_deposit:
                    quotation.requires_deposit = True
                    if deposit_percentage is not None:
                        quotation.deposit_percentage = Decimal(str(deposit_percentage))
                    if deposit_amount is not None:
                        quotation.deposit_amount = Decimal(str(deposit_amount))
                    quotation.deposit_status = DepositStatusChoices.NOT_REQUIRED
                elif requires_deposit is False:
                    quotation.requires_deposit = False
                    quotation.deposit_percentage = Decimal('0.00')
                    quotation.deposit_amount = Decimal('0.00')
                    quotation.deposit_status = DepositStatusChoices.NOT_REQUIRED
                quotation.save()
            else:
                # Create next version
                latest_version = WorkshopQuotation.objects.filter(booking=booking).aggregate(
                    models_max=models.Max('version')
                )['models_max'] or 0

                quotation = WorkshopQuotation(
                    booking=booking,
                    version=latest_version + 1,
                    status=QuotationStatusChoices.DRAFT,
                    discount_amount=discount_amount,
                    valid_until=valid_until,
                    workshop_notes=workshop_notes,
                    terms_and_conditions=terms_and_conditions,
                    created_by=actor,
                    currency=workshop_currency,
                )
                if tax_rate_percent is not None:
                    quotation.tax_rate_percent = tax_rate_percent
                if requires_deposit:
                    quotation.requires_deposit = True
                    if deposit_percentage is not None:
                        quotation.deposit_percentage = Decimal(str(deposit_percentage))
                    if deposit_amount is not None:
                        quotation.deposit_amount = Decimal(str(deposit_amount))
                    quotation.deposit_status = DepositStatusChoices.NOT_REQUIRED
                elif requires_deposit is False:
                    quotation.requires_deposit = False
                    quotation.deposit_percentage = Decimal('0.00')
                    quotation.deposit_amount = Decimal('0.00')
                    quotation.deposit_status = DepositStatusChoices.NOT_REQUIRED
                quotation.save()

            # Insert line items
            for item in line_items_data:
                catalogue_part = None
                part_id = item.get('catalogue_part_id')
                if part_id:
                    catalogue_part = Part.objects.filter(id=part_id).first()

                QuotationLineItem.objects.create(
                    quotation=quotation,
                    item_type=item.get('item_type', LineItemTypeChoices.LABOUR),
                    description=item['description'],
                    part_number=item.get('part_number', ''),
                    catalogue_part=catalogue_part,
                    quantity=Decimal(str(item.get('quantity', '1.00'))),
                    unit_price=Decimal(str(item.get('unit_price', '0.00'))),
                )

            # Recalculate totals with Decimal precision and commit
            quotation.recalculate_totals(commit=True)

            record_audit_entry(
                event_type="workshop.quotation.drafted",
                action="workshop:quotation.draft",
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                actor_id=actor.id,
                metadata={
                    "quotation_number": quotation.quotation_number,
                    "booking_number": booking.booking_number,
                    "version": quotation.version,
                    "total_amount": str(quotation.total_amount),
                },
            )

            return quotation

    @classmethod
    def issue_quotation(cls, quotation: WorkshopQuotation, actor: User) -> WorkshopQuotation:
        with transaction.atomic():
            # Lock order (AUT-01): every quotation this call may change (the draft and any earlier
            # ISSUED version it supersedes), in primary-key order, then the booking.
            booking_id = WorkshopQuotation.objects.filter(id=quotation.id).values_list('booking_id', flat=True).get()
            list(
                WorkshopQuotation.objects.select_for_update(of=('self',))
                .filter(models.Q(id=quotation.id) | models.Q(booking_id=booking_id, status=QuotationStatusChoices.ISSUED))
                .order_by('pk')
                .values_list('id', flat=True)
            )
            quotation = WorkshopQuotation.objects.get(id=quotation.id)
            booking = WorkshopBooking.objects.select_for_update().get(id=quotation.booking_id)

            if quotation.status != QuotationStatusChoices.DRAFT:
                raise DjangoValidationError(f"Only draft quotations can be issued (current: {quotation.status}).")
            if quotation.line_items.count() == 0:
                raise DjangoValidationError("Cannot issue an empty quotation with no line items.")

            # Enforce statutory tax compliance before issuing
            tax_doc_type = (quotation.tax_breakdown or {}).get('document_type')
            if tax_doc_type == 'BLOCKED':
                review_reason = (quotation.tax_breakdown or {}).get('review_reason') or (
                    "Tax invoicing is blocked pending workshop tax registration or place-of-supply verification."
                )
                raise DjangoValidationError(f"Cannot issue quotation with blocked tax status: {review_reason}")

            # Supersede any previously ISSUED quotation for this booking
            previous_ids = list(
                WorkshopQuotation.objects.filter(booking=booking, status=QuotationStatusChoices.ISSUED)
                .exclude(id=quotation.id)
                .values_list('id', flat=True)
            )
            with _quotation_transition(previous_ids, QuotationStatusChoices.ISSUED, QuotationStatusChoices.SUPERSEDED):
                WorkshopQuotation.objects.filter(id__in=previous_ids).update(status=QuotationStatusChoices.SUPERSEDED)

            quotation.status = QuotationStatusChoices.ISSUED
            quotation.issued_at = timezone.now()
            if quotation.requires_deposit and quotation.deposit_status == DepositStatusChoices.NOT_REQUIRED:
                quotation.deposit_status = DepositStatusChoices.PENDING
            with _quotation_transition([quotation.id], QuotationStatusChoices.DRAFT, QuotationStatusChoices.ISSUED):
                quotation.save(update_fields=['status', 'issued_at', 'deposit_status', 'updated_at'])

            # Update booking status to QUOTED if still pending or confirmed without an active work order
            if booking.status in (
                BookingStatusChoices.REQUESTED,
                BookingStatusChoices.UNDER_REVIEW,
                BookingStatusChoices.ACCEPTED,
                BookingStatusChoices.CONFIRMED,
            ):
                from apps.workshops.models import WorkOrder
                if not WorkOrder.objects.filter(booking=booking).exists():
                    booking.status = BookingStatusChoices.QUOTED
                    booking.save(update_fields=['status', 'updated_at'])

            audit = record_audit_entry(
                event_type="workshop.quotation.issued",
                action="workshop:quotation.issue",
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                actor_id=actor.id,
                metadata={
                    "quotation_number": quotation.quotation_number,
                    "booking_number": booking.booking_number,
                    "version": quotation.version,
                    "total_amount": str(quotation.total_amount),
                    "currency": quotation.currency,
                },
            )

            try:
                actor_id = actor.id if actor else None
                if audit and booking.buyer and booking.buyer_id != actor_id:
                    create_notification(
                        recipient=booking.buyer,
                        audit_entry=audit,
                        title=f"Quotation Ready #{quotation.quotation_number}",
                        message=f"{booking.workshop.display_name} has prepared an estimate of {quotation.currency} {quotation.total_amount} for your review.",
                        link=buyer_workshop_booking_link(booking.id),
                        resource_type="WorkshopQuotation",
                        resource_id=str(quotation.id),
                        event_type="workshop.quotation.issued",
                    )
            except Exception as e:
                logger.warning("Failed to dispatch quote issue notification: %s", e)

            return quotation

    @classmethod
    def accept_quotation(cls, quotation: WorkshopQuotation, buyer: User) -> WorkshopQuotation:
        with transaction.atomic():
            quotation = WorkshopQuotation.objects.select_for_update().get(id=quotation.id)
            booking = WorkshopBooking.objects.select_for_update().get(id=quotation.booking_id)

            if booking.buyer_id != buyer.id:
                raise DjangoValidationError("Only the customer who placed this booking can accept this quotation.")
            if booking.status == BookingStatusChoices.CANCELLED:
                raise DjangoValidationError("Cannot accept quotation for a cancelled booking.")
            if quotation.status != QuotationStatusChoices.ISSUED:
                raise DjangoValidationError(f"Cannot accept quotation in '{quotation.status}' status (must be ISSUED).")

            if quotation.requires_deposit and quotation.deposit_status != DepositStatusChoices.PAID:
                raise DjangoValidationError(
                    f"Quotation #{quotation.quotation_number} requires an upfront deposit payment of "
                    f"{quotation.currency} {quotation.deposit_amount} before it can be accepted."
                )

            # Mark quotation as ACCEPTED
            quotation.status = QuotationStatusChoices.ACCEPTED
            quotation.accepted_at = timezone.now()
            with _quotation_transition([quotation.id], QuotationStatusChoices.ISSUED, QuotationStatusChoices.ACCEPTED):
                quotation.save(update_fields=['status', 'accepted_at', 'updated_at'])

            # Update booking status
            if booking.status != BookingStatusChoices.CONFIRMED:
                booking.status = BookingStatusChoices.CONFIRMED
                booking.save(update_fields=['status', 'updated_at'])

            # Automatically create Work Order upon quotation acceptance
            WorkOrderService.create_work_order_for_booking(
                booking=booking,
                quotation=quotation,
                actor=buyer,
            )

            audit = record_audit_entry(
                event_type="workshop.quotation.accepted",
                action="workshop:quotation.accept",
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                actor_id=buyer.id,
                metadata={
                    "quotation_number": quotation.quotation_number,
                    "booking_number": booking.booking_number,
                    "version": quotation.version,
                    "total_amount": str(quotation.total_amount),
                },
            )

            managers = get_workshop_manager_recipients(booking.workshop, exclude_user_id=buyer.id)
            dispatch_notifications(
                managers,
                audit_entry=audit,
                title=f"Quotation Accepted #{quotation.quotation_number}",
                message=f"Customer {buyer.full_name or buyer.email} has accepted quotation #{quotation.quotation_number} ({quotation.currency} {quotation.total_amount}).",
                link=workshop_manager_booking_link(booking.id),
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                event_type="workshop.quotation.accepted",
            )

            return quotation

    @classmethod
    def reject_quotation(cls, quotation: WorkshopQuotation, buyer: User, reason: str = '') -> WorkshopQuotation:
        with transaction.atomic():
            quotation = WorkshopQuotation.objects.select_for_update().get(id=quotation.id)
            booking = WorkshopBooking.objects.select_for_update().get(id=quotation.booking_id)

            if booking.buyer_id != buyer.id:
                raise DjangoValidationError("Only the customer who placed this booking can reject this quotation.")
            if quotation.status != QuotationStatusChoices.ISSUED:
                raise DjangoValidationError(f"Cannot reject quotation in '{quotation.status}' status (must be ISSUED).")

            quotation.status = QuotationStatusChoices.REJECTED
            quotation.customer_rejection_reason = reason.strip() if reason else ''
            quotation.rejected_at = timezone.now()
            with _quotation_transition([quotation.id], QuotationStatusChoices.ISSUED, QuotationStatusChoices.REJECTED):
                quotation.save(update_fields=['status', 'customer_rejection_reason', 'rejected_at', 'updated_at'])

            audit = record_audit_entry(
                event_type="workshop.quotation.rejected",
                action="workshop:quotation.reject",
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                actor_id=buyer.id,
                metadata={
                    "quotation_number": quotation.quotation_number,
                    "booking_number": booking.booking_number,
                    "reason": reason,
                },
            )

            managers = get_workshop_manager_recipients(booking.workshop, exclude_user_id=buyer.id)
            dispatch_notifications(
                managers,
                audit_entry=audit,
                title=f"Quotation Declined #{quotation.quotation_number}",
                message=f"Customer declined quotation #{quotation.quotation_number}. Reason: {reason or 'No reason provided'}",
                link=workshop_manager_booking_link(booking.id),
                resource_type="WorkshopQuotation",
                resource_id=str(quotation.id),
                event_type="workshop.quotation.rejected",
            )

            return quotation



class WorkOrderService:
    """
    Business logic and lifecycle state transitions for Workshop Work Orders.
    """

    @classmethod
    def create_work_order_for_booking(
        cls,
        booking: WorkshopBooking,
        quotation: WorkshopQuotation,
        actor: User,
    ) -> WorkOrder:
        """
        Creates a new WorkOrder upon buyer acceptance of a WorkshopQuotation.
        Pre-populates tasks from quotation labour items and parts usage from quotation part items.
        Idempotent: if a work order already exists for this booking, returns it.
        """
        existing = WorkOrder.objects.filter(booking=booking).first()
        if existing:
            return existing

        if quotation.status != QuotationStatusChoices.ACCEPTED:
            raise DjangoValidationError("Work orders can only be created for accepted quotations.")

        if quotation.booking_id != booking.id:
            raise DjangoValidationError("The accepted quotation does not belong to the specified booking.")

        if quotation.booking.workshop_id != booking.workshop_id:
            raise DjangoValidationError("The quotation and booking must belong to the same workshop.")

        from platform_core.regional import get_default_odometer_unit_for_country
        from platform_core.regional.validators import normalize_country_code

        workshop_country = normalize_country_code(getattr(booking.workshop, 'country', None))
        default_odometer_unit = (
            get_default_odometer_unit_for_country(workshop_country)
            if workshop_country in ('IN', 'GB')
            else 'mi'
        )

        try:
            with transaction.atomic():
                work_order = WorkOrder(
                    booking=booking,
                    quotation=quotation,
                    workshop=booking.workshop,
                    buyer=booking.buyer,
                    vehicle=booking.vehicle,
                    vehicle_make=booking.vehicle_make,
                    vehicle_model=booking.vehicle_model,
                    vehicle_year=booking.vehicle_year,
                    vehicle_registration_plate=booking.vehicle_registration_plate,
                    vehicle_vin=booking.vehicle_vin,
                    current_odometer=booking.current_odometer,
                    odometer_unit=booking.odometer_unit or (booking.vehicle.odometer_unit if booking.vehicle_id and booking.vehicle.odometer_unit else default_odometer_unit),
                    lead_technician=booking.assigned_technician,
                    assigned_by=actor if booking.assigned_technician else None,
                    assigned_at=timezone.now() if booking.assigned_technician else None,
                    status=WorkOrderStatusChoices.ASSIGNED,
                )
                work_order.full_clean()
                work_order.save()

                # Pre-populate tasks from quotation labour and diagnostic items.
                # Conversion: multiply the original decimal quantity by 60 before rounding:
                # (quantity * Decimal('60')).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
                tasks_to_create = []
                order_idx = 0
                for item in quotation.line_items.all():
                    if item.item_type in (LineItemTypeChoices.LABOUR, LineItemTypeChoices.DIAGNOSTIC):
                        quantity = item.quantity if item.quantity is not None else Decimal('1.00')
                        est_minutes = int((quantity * Decimal('60')).quantize(Decimal('1'), rounding=ROUND_HALF_UP))

                        tasks_to_create.append(
                            WorkOrderTask(
                                work_order=work_order,
                                description=item.description,
                                assigned_technician=work_order.lead_technician,
                                estimated_labour_minutes=est_minutes,
                                status=WorkOrderTaskStatusChoices.PENDING,
                                order_index=order_idx,
                            )
                        )
                        order_idx += 1

                if tasks_to_create:
                    WorkOrderTask.objects.bulk_create(tasks_to_create)

                # NOTE: Quotation PART line items represent planned/estimated parts quoted to the customer.
                # They are accessible via work_order.quotation.line_items.
                # WorkOrderPartUsage strictly tracks actual floor parts consumption recorded during repair,
                # avoiding premature assumption of inventory consumption before work commences.

                # Record audit entry
                audit = record_audit_entry(
                    event_type="workshop.workorder.created",
                    action="workshop:workorder.create",
                    resource_type="WorkOrder",
                    resource_id=str(work_order.id),
                    actor_id=actor.id,
                    metadata={
                        "work_order_number": work_order.work_order_number,
                        "booking_number": booking.booking_number,
                        "quotation_number": quotation.quotation_number,
                        "vehicle_plate": work_order.vehicle_registration_plate,
                        "status": work_order.status,
                    },
                )

                # Notify active workshop managers (OWNER + ADMIN)
                actor_id = actor.id if actor else None
                managers = get_workshop_manager_recipients(booking.workshop, exclude_user_id=actor_id)
                dispatch_notifications(
                    managers,
                    audit_entry=audit,
                    title=f"Work Order Created #{work_order.work_order_number}",
                    message=f"Work Order #{work_order.work_order_number} has been generated for {work_order.vehicle_make} {work_order.vehicle_model} ({work_order.vehicle_registration_plate}).",
                    link=workshop_manager_work_order_link(work_order.id),
                    resource_type="WorkOrder",
                    resource_id=str(work_order.id),
                    event_type="workshop.workorder.created",
                )

                # Notify pre-assigned lead technician when WorkOrder is created
                if work_order.lead_technician:
                    assigned_tech = get_active_workshop_technician(
                        work_order.lead_technician,
                        booking.workshop,
                        exclude_user_id=actor_id,
                    )
                    if assigned_tech:
                        assign_audit = record_audit_entry(
                            event_type="workshop.workorder.assigned",
                            action="workshop:workorder.assign",
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            actor_id=actor_id,
                            metadata={
                                "work_order_number": work_order.work_order_number,
                                "technician_id": str(assigned_tech.id),
                                "technician_name": assigned_tech.full_name or assigned_tech.email,
                                "source": "work_order_creation",
                            },
                        )
                        dispatch_notifications(
                            [assigned_tech],
                            audit_entry=assign_audit,
                            title=f"Work Order Assigned #{work_order.work_order_number}",
                            message=f"You have been assigned as lead technician on Work Order #{work_order.work_order_number} ({work_order.vehicle_make} {work_order.vehicle_model}).",
                            link=technician_work_order_link(work_order.id),
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.assigned",
                        )

                return work_order
        except IntegrityError:
            existing = WorkOrder.objects.filter(booking=booking).first()
            if existing:
                return existing
            raise

    @classmethod
    def assign_technician(
        cls,
        work_order: WorkOrder,
        technician: User,
        actor: User,
    ) -> WorkOrder:
        """
        Assigns or reassigns lead technician to a WorkOrder.
        Validates technician is an active member of the workshop organisation.
        """
        with transaction.atomic():
            work_order = (
                WorkOrder.objects.select_for_update(of=('self',))
                .select_related('workshop', 'workshop__organisation', 'lead_technician', 'booking')
                .get(id=work_order.id)
            )

            from apps.workshops.permissions import (
                is_workshop_assignable_technician,
                is_workshop_assigned_technician,
                is_workshop_manager,
            )

            if not (actor and is_workshop_manager(actor, work_order.workshop)):
                raise PermissionDenied("Only workshop Owners, Admins, or authorized platform oversight can assign technicians.")

            # Validate technician is an active operational member of this workshop organisation
            if not getattr(technician, 'is_active', False) or not is_workshop_assignable_technician(technician, work_order.workshop):
                raise DjangoValidationError(
                    "Selected technician must be an active member of this workshop organisation with technician access."
                )

            previous_lead = work_order.lead_technician
            previous_lead_id = previous_lead.id if previous_lead else None
            work_order.lead_technician = technician
            work_order.assigned_by = actor
            work_order.assigned_at = timezone.now()
            work_order.save(update_fields=['lead_technician', 'assigned_by', 'assigned_at', 'updated_at'])

            # Also sync to booking if not already set
            if work_order.booking.assigned_technician_id != technician.id:
                work_order.booking.assigned_technician = technician
                work_order.booking.save(update_fields=['assigned_technician', 'updated_at'])

            audit = record_audit_entry(
                event_type="workshop.workorder.assigned",
                action="workshop:workorder.assign",
                resource_type="WorkOrder",
                resource_id=str(work_order.id),
                actor_id=actor.id,
                metadata={
                    "work_order_number": work_order.work_order_number,
                    "technician_id": str(technician.id),
                    "technician_name": technician.full_name or technician.email,
                    "previous_technician_id": str(previous_lead_id) if previous_lead_id else None,
                },
            )

            # Notify only when assignment changed; notify previous lead if reassigned away
            if audit and previous_lead_id != technician.id:
                new_tech = get_active_workshop_technician(technician, work_order.workshop, exclude_user_id=actor.id)
                if new_tech:
                    dispatch_notifications(
                        [new_tech],
                        audit_entry=audit,
                        title=f"Work Order Assigned #{work_order.work_order_number}",
                        message=f"You have been assigned as lead technician on Work Order #{work_order.work_order_number} ({work_order.vehicle_make} {work_order.vehicle_model}).",
                        link=technician_work_order_link(work_order.id),
                        resource_type="WorkOrder",
                        resource_id=str(work_order.id),
                        event_type="workshop.workorder.assigned",
                    )

                if previous_lead and previous_lead.id != technician.id:
                    prev_tech = get_active_workshop_technician(previous_lead, work_order.workshop, exclude_user_id=actor.id)
                    if prev_tech:
                        still_assigned = is_workshop_assigned_technician(prev_tech, work_order)
                        prev_link = (
                            technician_work_order_link(work_order.id)
                            if still_assigned
                            else "/platform?tab=technician_dashboard"
                        )
                        dispatch_notifications(
                            [prev_tech],
                            audit_entry=audit,
                            title=f"Work Order Reassigned #{work_order.work_order_number}",
                            message=f"Lead technician assignment on Work Order #{work_order.work_order_number} ({work_order.vehicle_make} {work_order.vehicle_model}) has changed.",
                            link=prev_link,
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.reassigned",
                        )

            return work_order

    @classmethod
    def update_status(
        cls,
        work_order: WorkOrder,
        new_status: str,
        actor: User,
        internal_notes: str = '',
        quality_notes: str = '',
        cancellation_reason: str = '',
        progress_notes: str = '',
    ) -> WorkOrder:
        """
        Executes a validated status transition for a WorkOrder:
        - ASSIGNED -> IN_PROGRESS
        - IN_PROGRESS -> AWAITING_PARTS
        - AWAITING_PARTS -> IN_PROGRESS
        - IN_PROGRESS -> QUALITY_CHECK
        - QUALITY_CHECK -> IN_PROGRESS (inspection failed, returned for rework)
        - QUALITY_CHECK -> COMPLETED (inspection passed, repair completed)
        - CANCELLED (from any non-completed state)
        """
        from apps.workshops.permissions import (
            can_access_workshop_work_order,
            can_transition_work_order_status,
        )

        if not actor or not getattr(actor, 'is_authenticated', False):
            raise PermissionDenied("An authenticated actor is required to update work order status.")

        valid_transitions = {
            WorkOrderStatusChoices.ASSIGNED: [
                WorkOrderStatusChoices.IN_PROGRESS,
                WorkOrderStatusChoices.CANCELLED,
            ],
            WorkOrderStatusChoices.IN_PROGRESS: [
                WorkOrderStatusChoices.AWAITING_PARTS,
                WorkOrderStatusChoices.QUALITY_CHECK,
                WorkOrderStatusChoices.CANCELLED,
            ],
            WorkOrderStatusChoices.AWAITING_PARTS: [
                WorkOrderStatusChoices.IN_PROGRESS,
                WorkOrderStatusChoices.CANCELLED,
            ],
            WorkOrderStatusChoices.QUALITY_CHECK: [
                WorkOrderStatusChoices.IN_PROGRESS,  # Inspection failed
                WorkOrderStatusChoices.COMPLETED,    # Inspection passed
                WorkOrderStatusChoices.CANCELLED,
            ],
            WorkOrderStatusChoices.COMPLETED: [],  # Terminal
            WorkOrderStatusChoices.CANCELLED: [],  # Terminal
        }

        with transaction.atomic():
            work_order = (
                WorkOrder.objects.select_for_update()
                .select_related('workshop', 'workshop__organisation')
                .get(id=work_order.id)
            )
            current_status = work_order.status

            if not can_access_workshop_work_order(actor, work_order):
                raise PermissionDenied("You are not authorized to update this work order.")

            if not can_transition_work_order_status(actor, work_order, current_status, new_status):
                raise PermissionDenied(
                    "Only workshop Owners, Admins, or authorized platform oversight can complete quality inspection, reopen work orders, or cancel work orders."
                )

            if new_status == current_status:
                return work_order

            allowed = valid_transitions.get(current_status, [])
            if new_status not in allowed:
                raise DjangoValidationError(
                    f"Cannot transition Work Order from '{current_status}' to '{new_status}'."
                )

            from apps.workshops.permissions import (
                is_workshop_manager,
            )
            actor_is_manager = is_workshop_manager(actor, work_order.workshop)

            # Apply state updates
            work_order.status = new_status
            update_fields = ['status', 'updated_at']

            if internal_notes and actor_is_manager:
                work_order.internal_notes = internal_notes
                update_fields.append('internal_notes')

            cleaned_progress_note = (progress_notes or '').strip()
            if not cleaned_progress_note and not actor_is_manager and internal_notes:
                cleaned_progress_note = internal_notes.strip()

            if new_status == WorkOrderStatusChoices.IN_PROGRESS:
                if not work_order.started_at:
                    work_order.started_at = timezone.now()
                    update_fields.append('started_at')

            elif new_status == WorkOrderStatusChoices.QUALITY_CHECK:
                work_order.quality_inspected_at = timezone.now()
                work_order.quality_inspected_by = actor
                if quality_notes:
                    work_order.quality_notes = quality_notes
                    update_fields.append('quality_notes')
                update_fields.extend(['quality_inspected_at', 'quality_inspected_by'])

            elif new_status == WorkOrderStatusChoices.COMPLETED:
                # Must be coming from QUALITY_CHECK
                if current_status != WorkOrderStatusChoices.QUALITY_CHECK:
                    raise DjangoValidationError("Work order must pass Quality Check before being marked completed.")
                # Prevent completion while unresolved change orders exist
                if work_order.change_orders.filter(status=ChangeOrderStatusChoices.SUBMITTED).exists():
                    raise DjangoValidationError("Cannot complete Work Order while unresolved Change Orders are pending buyer approval.")
                work_order.completed_at = timezone.now()
                if quality_notes:
                    work_order.quality_notes = quality_notes
                    update_fields.append('quality_notes')
                update_fields.append('completed_at')

            elif new_status == WorkOrderStatusChoices.CANCELLED:
                work_order.cancellation_reason = cancellation_reason or 'Work order cancelled by workshop.'
                update_fields.append('cancellation_reason')

                # Automatically restock any parts consumed on this work order
                import math
                from apps.marketplace.models import SparePartListing, StockMovement, StockMovementReasonChoices

                for pu in work_order.parts_used.filter(is_stock_deducted=True, inventory_item__isnull=False).select_related('inventory_item'):
                    listing = SparePartListing.objects.select_for_update().filter(id=pu.inventory_item_id).first()
                    if listing:
                        qty_restore = max(1, int(math.ceil(pu.quantity)))
                        listing.stock_quantity += qty_restore
                        listing.save(update_fields=['stock_quantity', 'updated_at'])

                        StockMovement.objects.create(
                            listing=listing,
                            delta=qty_restore,
                            resulting_quantity=listing.stock_quantity,
                            reason=StockMovementReasonChoices.WORK_ORDER_RESTOCK,
                            actor=actor,
                            note=f"Restocked upon cancellation of Work Order {work_order.work_order_number}",
                        )
                        pu.is_stock_deducted = False
                        pu.save(update_fields=['is_stock_deducted', 'updated_at'])

            work_order.save(update_fields=update_fields)

            # Generate platform-verified vehicle service history record upon successful completion
            status_warnings = []
            if new_status == WorkOrderStatusChoices.COMPLETED:
                from apps.garage.services import VehicleServiceHistoryService
                VehicleServiceHistoryService.create_verified_record_for_work_order(
                    work_order=work_order,
                    actor=actor,
                )
                # Check for odometer unit mismatch between vehicle and work order
                vehicle = work_order.vehicle
                if vehicle and getattr(vehicle, 'odometer_unit', None) and work_order.odometer_unit:
                    veh_unit = str(vehicle.odometer_unit).strip().lower()
                    wo_unit = str(work_order.odometer_unit).strip().lower()
                    if veh_unit != wo_unit:
                        status_warnings.append({
                            "code": "ODOMETER_UNIT_MISMATCH",
                            "message": f"Vehicle odometer not updated due to unit mismatch (vehicle: {veh_unit}, work order: {wo_unit}).",
                            "vehicle_odometer_unit": veh_unit,
                            "work_order_odometer_unit": wo_unit,
                            "vehicle_current_odometer": vehicle.current_odometer,
                            "work_order_odometer_reading": work_order.current_odometer,
                        })

            work_order._status_update_warnings = status_warnings

            # Record audit event
            event_type = f"workshop.workorder.{new_status.lower()}"
            audit_metadata = {
                "work_order_number": work_order.work_order_number,
                "previous_status": current_status,
                "new_status": new_status,
            }
            if cleaned_progress_note:
                audit_metadata["progress_notes"] = cleaned_progress_note
            if status_warnings:
                audit_metadata["warnings"] = status_warnings
                for w in status_warnings:
                    if w.get("code") == "ODOMETER_UNIT_MISMATCH":
                        audit_metadata["odometer_unit_mismatch"] = True
                        audit_metadata["vehicle_odometer_unit"] = w["vehicle_odometer_unit"]
                        audit_metadata["work_order_odometer_unit"] = w["work_order_odometer_unit"]

            audit = record_audit_entry(
                event_type=event_type,
                action="workshop:workorder.status_update",
                resource_type="WorkOrder",
                resource_id=str(work_order.id),
                actor_id=actor.id,
                metadata=audit_metadata,
            )

            # Send notifications
            try:
                if new_status == WorkOrderStatusChoices.IN_PROGRESS:
                    if work_order.buyer_id != actor.id:
                        create_notification(
                            recipient=work_order.buyer,
                            audit_entry=audit,
                            title=f"Repair Work Commenced #{work_order.work_order_number}",
                            message=f"Work has started on your {work_order.vehicle_make} {work_order.vehicle_model} at {work_order.workshop.display_name}.",
                            link=buyer_workshop_booking_link(work_order.booking_id, work_order_id=work_order.id),
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.in_progress",
                        )
                    if current_status == WorkOrderStatusChoices.QUALITY_CHECK:
                        assigned_techs = get_work_order_assigned_technicians(work_order, exclude_user_id=actor.id)
                        if assigned_techs:
                            rework_audit = record_audit_entry(
                                event_type="workshop.workorder.rework_required",
                                action="workshop:workorder.rework",
                                resource_type="WorkOrder",
                                resource_id=str(work_order.id),
                                actor_id=actor.id,
                                metadata={
                                    "work_order_number": work_order.work_order_number,
                                    "quality_notes": quality_notes or "",
                                    "progress_notes": cleaned_progress_note,
                                },
                            )
                            rework_note = (quality_notes or cleaned_progress_note or "").strip()
                            rework_msg = (
                                f"Work Order #{work_order.work_order_number} failed quality inspection and requires rework."
                                + (f" Notes: {rework_note}" if rework_note else "")
                            )
                            dispatch_notifications(
                                assigned_techs,
                                audit_entry=rework_audit,
                                title=f"QC Rework Required #{work_order.work_order_number}",
                                message=rework_msg,
                                link=technician_work_order_link(work_order.id),
                                resource_type="WorkOrder",
                                resource_id=str(work_order.id),
                                event_type="workshop.workorder.rework_required",
                            )
                elif new_status == WorkOrderStatusChoices.QUALITY_CHECK:
                    managers = get_workshop_manager_recipients(work_order.workshop, exclude_user_id=actor.id)
                    dispatch_notifications(
                        managers,
                        audit_entry=audit,
                        title=f"Quality Check Required #{work_order.work_order_number}",
                        message=f"Work Order #{work_order.work_order_number} is ready for quality inspection.",
                        link=workshop_manager_work_order_link(work_order.id),
                        resource_type="WorkOrder",
                        resource_id=str(work_order.id),
                        event_type="workshop.workorder.quality_check",
                    )
                elif new_status == WorkOrderStatusChoices.COMPLETED:
                    if work_order.buyer_id != actor.id:
                        completed_msg = f"Repairs and quality inspection on your {work_order.vehicle_make} {work_order.vehicle_model} have been successfully completed."
                        if status_warnings:
                            for w in status_warnings:
                                if w.get("code") == "ODOMETER_UNIT_MISMATCH":
                                    completed_msg += f" Note: Vehicle odometer was not updated due to unit difference ({w['vehicle_odometer_unit']} vs {w['work_order_odometer_unit']})."
                        create_notification(
                            recipient=work_order.buyer,
                            audit_entry=audit,
                            title=f"Service Completed #{work_order.work_order_number}",
                            message=completed_msg,
                            link=buyer_workshop_booking_link(work_order.booking_id, work_order_id=work_order.id),
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.completed",
                        )
                elif new_status == WorkOrderStatusChoices.CANCELLED:
                    reason_text = (cancellation_reason or work_order.cancellation_reason or "").strip()
                    cancel_msg = f"Work Order #{work_order.work_order_number} has been cancelled." + (
                        f" Reason: {reason_text}" if reason_text else ""
                    )
                    notified_ids = set()
                    if work_order.buyer_id != actor.id:
                        create_notification(
                            recipient=work_order.buyer,
                            audit_entry=audit,
                            title=f"Work Order Cancelled #{work_order.work_order_number}",
                            message=cancel_msg,
                            link=buyer_workshop_booking_link(work_order.booking_id, work_order_id=work_order.id),
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.cancelled",
                        )
                        notified_ids.add(work_order.buyer_id)

                    assigned_techs = [
                        t for t in get_work_order_assigned_technicians(work_order, exclude_user_id=actor.id)
                        if t.id not in notified_ids
                    ]
                    if assigned_techs:
                        dispatch_notifications(
                            assigned_techs,
                            audit_entry=audit,
                            title=f"Work Order Cancelled #{work_order.work_order_number}",
                            message=cancel_msg,
                            link=technician_work_order_link(work_order.id),
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.cancelled",
                        )
                        notified_ids.update(t.id for t in assigned_techs)

                    managers = [
                        m for m in get_workshop_manager_recipients(work_order.workshop, exclude_user_id=actor.id)
                        if m.id not in notified_ids
                    ]
                    if managers:
                        dispatch_notifications(
                            managers,
                            audit_entry=audit,
                            title=f"Work Order Cancelled #{work_order.work_order_number}",
                            message=cancel_msg,
                            link=workshop_manager_work_order_link(work_order.id),
                            resource_type="WorkOrder",
                            resource_id=str(work_order.id),
                            event_type="workshop.workorder.cancelled",
                        )
            except Exception as e:
                logger.warning("Failed to dispatch work order status notification: %s", e)

            return work_order

    @classmethod
    def add_task(
        cls,
        work_order: WorkOrder,
        description: str,
        assigned_technician: User | None = None,
        estimated_labour_minutes: int = 60,
        notes: str = '',
        actor: User | None = None,
    ) -> WorkOrderTask:
        """Adds a new task to a work order and notifies the assigned active technician."""
        if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
            raise DjangoValidationError("Cannot add tasks to a completed or cancelled work order.")

        if assigned_technician:
            from apps.workshops.permissions import is_workshop_assignable_technician
            if not getattr(assigned_technician, 'is_active', False) or not is_workshop_assignable_technician(
                assigned_technician, work_order.workshop
            ):
                raise DjangoValidationError(
                    "Assigned technician must be an active technician member of this workshop organisation."
                )

        effective_tech = assigned_technician or work_order.lead_technician
        actor_id = actor.id if actor else None

        with transaction.atomic():
            task = WorkOrderTask.objects.create(
                work_order=work_order,
                description=description,
                assigned_technician=effective_tech,
                estimated_labour_minutes=estimated_labour_minutes,
                notes=notes,
                order_index=work_order.tasks.count(),
            )

            audit = record_audit_entry(
                event_type="workshop.workorder.task_assigned",
                action="workshop:workorder.task.assign",
                resource_type="WorkOrderTask",
                resource_id=str(task.id),
                actor_id=actor_id,
                metadata={
                    "work_order_id": str(work_order.id),
                    "work_order_number": work_order.work_order_number,
                    "task_description": task.description,
                    "technician_id": str(effective_tech.id) if effective_tech else None,
                },
            )

            valid_tech = get_active_workshop_technician(
                effective_tech, work_order.workshop, exclude_user_id=actor_id
            )
            if valid_tech:
                dispatch_notifications(
                    [valid_tech],
                    audit_entry=audit,
                    title=f"New Task Assigned #{work_order.work_order_number}",
                    message=f"You have been assigned task '{task.description}' on Work Order #{work_order.work_order_number}.",
                    link=technician_work_order_link(work_order.id, task_id=task.id),
                    resource_type="WorkOrderTask",
                    resource_id=str(task.id),
                    event_type="workshop.workorder.task_assigned",
                )

        return task

    @classmethod
    def update_task(
        cls,
        task: WorkOrderTask,
        status: str | None = None,
        actual_labour_minutes: int | None = None,
        notes: str | None = None,
        assigned_technician: User | None = None,
        actor: User | None = None,
    ) -> WorkOrderTask:
        """Updates task progress, actual labour time, and status, notifying on technician assignment changes."""
        from apps.workshops.permissions import is_workshop_assignable_technician, is_workshop_assigned_technician

        update_fields = ['updated_at']
        previous_tech = task.assigned_technician
        previous_tech_id = previous_tech.id if previous_tech else None
        assignment_changed = False

        if status:
            task.status = status
            update_fields.append('status')
            if status == WorkOrderTaskStatusChoices.IN_PROGRESS and not task.started_at:
                task.started_at = timezone.now()
                update_fields.append('started_at')
            elif status == WorkOrderTaskStatusChoices.COMPLETED:
                task.completed_at = timezone.now()
                update_fields.append('completed_at')

        if actual_labour_minutes is not None:
            task.actual_labour_minutes = actual_labour_minutes
            update_fields.append('actual_labour_minutes')

        if notes is not None:
            task.notes = notes
            update_fields.append('notes')

        if assigned_technician is not None:
            if not getattr(assigned_technician, 'is_active', False) or not is_workshop_assignable_technician(
                assigned_technician, task.work_order.workshop
            ):
                raise DjangoValidationError(
                    "Assigned technician must be an active technician member of this workshop organisation."
                )
            if previous_tech_id != assigned_technician.id:
                task.assigned_technician = assigned_technician
                update_fields.append('assigned_technician')
                assignment_changed = True

        actor_id = actor.id if actor else None
        with transaction.atomic():
            task.save(update_fields=update_fields)

            if assignment_changed and assigned_technician is not None:
                work_order = task.work_order
                audit = record_audit_entry(
                    event_type="workshop.workorder.task_reassigned",
                    action="workshop:workorder.task.assign",
                    resource_type="WorkOrderTask",
                    resource_id=str(task.id),
                    actor_id=actor_id,
                    metadata={
                        "work_order_id": str(work_order.id),
                        "work_order_number": work_order.work_order_number,
                        "task_description": task.description,
                        "technician_id": str(assigned_technician.id),
                        "previous_technician_id": str(previous_tech_id) if previous_tech_id else None,
                    },
                )

                new_tech = get_active_workshop_technician(
                    assigned_technician, work_order.workshop, exclude_user_id=actor_id
                )
                if new_tech:
                    dispatch_notifications(
                        [new_tech],
                        audit_entry=audit,
                        title=f"Task Assigned #{work_order.work_order_number}",
                        message=f"You have been assigned task '{task.description}' on Work Order #{work_order.work_order_number}.",
                        link=technician_work_order_link(work_order.id, task_id=task.id),
                        resource_type="WorkOrderTask",
                        resource_id=str(task.id),
                        event_type="workshop.workorder.task_assigned",
                    )

                if previous_tech and previous_tech.id != assigned_technician.id:
                    prev_tech = get_active_workshop_technician(
                        previous_tech, work_order.workshop, exclude_user_id=actor_id
                    )
                    if prev_tech:
                        still_assigned = is_workshop_assigned_technician(prev_tech, work_order)
                        prev_link = (
                            technician_work_order_link(work_order.id)
                            if still_assigned
                            else "/platform?tab=technician_dashboard"
                        )
                        dispatch_notifications(
                            [prev_tech],
                            audit_entry=audit,
                            title=f"Task Reassigned #{work_order.work_order_number}",
                            message=f"Task '{task.description}' on Work Order #{work_order.work_order_number} has been reassigned.",
                            link=prev_link,
                            resource_type="WorkOrderTask",
                            resource_id=str(task.id),
                            event_type="workshop.workorder.task_reassigned",
                        )

        return task

    @classmethod
    def record_part_usage(
        cls,
        work_order: WorkOrder,
        part_name: str,
        quantity: Decimal,
        unit_cost: Decimal = Decimal('0.00'),
        part_number: str = '',
        description: str = '',
        catalogue_part=None,
        inventory_item=None,
        actor: User | None = None,
        idempotency_key: str | None = None,
    ) -> WorkOrderPartUsage:
        """
        Records physical spare part usage on a work order.
        If linked to workshop inventory (SparePartListing), atomically validates
        and decrements stock, creating a StockMovement ledger audit entry.
        Prevents duplicate stock deductions when the same idempotency_key is replayed.
        """
        import math
        from apps.marketplace.models import SparePartListing, StockMovement, StockMovementReasonChoices
        from apps.workshops.permissions import can_access_workshop_work_order, is_workshop_manager

        if quantity is None or Decimal(quantity) <= Decimal('0.00'):
            raise DjangoValidationError("Part quantity must be greater than zero.")
        if unit_cost is None or Decimal(unit_cost) < Decimal('0.00'):
            raise DjangoValidationError("Unit cost cannot be negative.")

        cleaned_idem_key = (idempotency_key or '').strip() or None

        with transaction.atomic():
            work_order = (
                WorkOrder.objects.select_for_update()
                .select_related('workshop', 'workshop__organisation')
                .get(id=work_order.id)
            )
            if actor is not None and not can_access_workshop_work_order(actor, work_order):
                raise PermissionDenied("You are not authorized to record part usage on this work order.")

            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError("Cannot add parts to a completed or cancelled work order.")

            if cleaned_idem_key:
                existing_usage = WorkOrderPartUsage.objects.filter(
                    work_order=work_order,
                    idempotency_key=cleaned_idem_key,
                ).first()
                if existing_usage:
                    existing_usage._idempotent_replay = True
                    return existing_usage

            org = getattr(work_order.workshop, 'organisation', None)
            if inventory_item is not None:
                if not org or inventory_item.organisation_id != org.id:
                    raise DjangoValidationError("Inventory part does not belong to this workshop organisation.")
                if not getattr(inventory_item, 'is_active', True):
                    raise DjangoValidationError("Selected inventory item is inactive.")
            elif org:
                if part_number:
                    inventory_item = SparePartListing.objects.filter(
                        organisation=org,
                        mpn__iexact=part_number,
                        is_active=True,
                    ).first()
                if not inventory_item and catalogue_part:
                    inventory_item = SparePartListing.objects.filter(
                        organisation=org,
                        catalogue_part=catalogue_part,
                        is_active=True,
                    ).first()

            is_deducted = False
            qty_units = max(1, int(math.ceil(quantity)))
            resolved_unit_cost = Decimal(unit_cost)
            is_non_manager_tech = bool(actor is not None and not is_workshop_manager(actor, work_order.workshop))

            if inventory_item:
                listing = SparePartListing.objects.select_for_update().filter(
                    id=inventory_item.id,
                    organisation=org,
                    is_active=True,
                ).first()
                if not listing:
                    raise DjangoValidationError("Selected inventory item does not belong to this workshop or is inactive.")
                if listing.stock_quantity < qty_units:
                    raise DjangoValidationError(
                        f"Insufficient inventory stock for '{listing.name}'. Available: {listing.stock_quantity}, requested: {qty_units}."
                    )
                listing.stock_quantity -= qty_units
                listing.save(update_fields=['stock_quantity', 'updated_at'])

                StockMovement.objects.create(
                    listing=listing,
                    delta=-qty_units,
                    resulting_quantity=listing.stock_quantity,
                    reason=StockMovementReasonChoices.WORK_ORDER,
                    actor=actor,
                    note=f"Consumed in Work Order {work_order.work_order_number}",
                )
                is_deducted = True
                inventory_item = listing
                if is_non_manager_tech:
                    resolved_unit_cost = listing.price if listing.price is not None else Decimal('0.00')
                    if not part_number and listing.mpn:
                        part_number = listing.mpn
                    if not part_name and listing.name:
                        part_name = listing.name
            elif is_non_manager_tech:
                # Non-manager technicians cannot invent or override financial part pricing
                resolved_unit_cost = Decimal('0.00')

            part_usage = WorkOrderPartUsage.objects.create(
                work_order=work_order,
                part_name=part_name,
                part_number=part_number,
                description=description,
                catalogue_part=catalogue_part,
                inventory_item=inventory_item,
                is_stock_deducted=is_deducted,
                quantity=quantity,
                unit_cost=resolved_unit_cost,
                added_by=actor,
                idempotency_key=cleaned_idem_key,
            )
            part_usage._idempotent_replay = False

        record_audit_entry(
            event_type="workshop.workorder.part_recorded",
            action="workshop:workorder.part.record",
            resource_type="WorkOrderPartUsage",
            resource_id=str(part_usage.id),
            actor_id=actor.id if actor else None,
            metadata={
                "work_order_id": str(work_order.id),
                "work_order_number": work_order.work_order_number,
                "part_name": part_usage.part_name,
                "part_number": part_usage.part_number,
                "quantity": str(quantity),
                "total_cost": str(part_usage.total_cost),
                "stock_deducted": is_deducted,
                "inventory_item_id": str(inventory_item.id) if inventory_item else None,
            },
        )
        return part_usage

    @classmethod
    def log_labour(
        cls,
        work_order: WorkOrder,
        actor: User,
        description: str,
        minutes_spent: int,
        task: WorkOrderTask | None = None,
        performed_at=None,
        notes: str = '',
    ) -> WorkOrderLabourEntry:
        """
        Records a historical technician labour time entry against an assigned work order
        and (optionally) a specific task, atomically syncing task actual_labour_minutes.
        """
        from apps.workshops.permissions import (
            can_access_workshop_work_order,
            is_workshop_assignable_technician,
            is_workshop_manager,
        )

        if not actor or not getattr(actor, 'is_authenticated', False):
            raise PermissionDenied("An authenticated user is required to record labour.")

        cleaned_desc = (description or '').strip()
        if not cleaned_desc:
            raise DjangoValidationError("Labour description is required.")
        if minutes_spent is None or int(minutes_spent) <= 0:
            raise DjangoValidationError("Time spent must be greater than zero minutes.")

        with transaction.atomic():
            work_order = (
                WorkOrder.objects.select_for_update()
                .select_related('workshop', 'workshop__organisation')
                .get(id=work_order.id)
            )
            if not can_access_workshop_work_order(actor, work_order):
                raise PermissionDenied("You are not authorized to record labour on this work order.")

            if not is_workshop_assignable_technician(actor, work_order.workshop):
                raise PermissionDenied("Only active workshop operational members can record labour.")

            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError("Cannot record labour on a completed or cancelled work order.")

            locked_task = None
            if task is not None:
                locked_task = WorkOrderTask.objects.select_for_update().filter(id=task.id).first()
                if not locked_task or locked_task.work_order_id != work_order.id:
                    raise DjangoValidationError("Selected task does not belong to this work order.")
                is_manager = is_workshop_manager(actor, work_order.workshop)
                if not is_manager and work_order.lead_technician_id != actor.id and locked_task.assigned_technician_id != actor.id:
                    raise PermissionDenied("You can only log labour against tasks assigned to you.")

            entry = WorkOrderLabourEntry.objects.create(
                work_order=work_order,
                task=locked_task,
                technician=actor,
                description=cleaned_desc,
                minutes_spent=int(minutes_spent),
                performed_at=performed_at or timezone.now(),
                notes=(notes or '').strip(),
            )

            if locked_task is not None:
                locked_task.actual_labour_minutes = (locked_task.actual_labour_minutes or 0) + entry.minutes_spent
                update_fields = ['actual_labour_minutes', 'updated_at']
                if not locked_task.started_at:
                    locked_task.started_at = timezone.now()
                    update_fields.append('started_at')
                locked_task.save(update_fields=update_fields)

        record_audit_entry(
            event_type="workshop.workorder.labour_logged",
            action="workshop:workorder.labour.log",
            resource_type="WorkOrderLabourEntry",
            resource_id=str(entry.id),
            actor_id=actor.id,
            operating_org_id=work_order.workshop.organisation_id,
            metadata={
                "work_order_id": str(work_order.id),
                "work_order_number": work_order.work_order_number,
                "task_id": str(locked_task.id) if locked_task else None,
                "description": entry.description,
                "minutes_spent": entry.minutes_spent,
                "performed_at": entry.performed_at.isoformat(),
            },
        )
        return entry

    @classmethod
    def update_labour_entry(
        cls,
        entry: WorkOrderLabourEntry,
        actor: User,
        description: str | None = None,
        minutes_spent: int | None = None,
        performed_at=None,
        notes: str | None = None,
    ) -> WorkOrderLabourEntry:
        """
        Updates an existing labour entry. Non-manager technicians may only edit their own records.
        """
        from apps.workshops.permissions import (
            can_access_workshop_work_order,
            is_workshop_manager,
        )

        if not actor or not getattr(actor, 'is_authenticated', False):
            raise PermissionDenied("Authentication is required to update a labour entry.")

        with transaction.atomic():
            locked_entry = (
                WorkOrderLabourEntry.objects.select_for_update(of=('self',))
                .select_related('work_order', 'work_order__workshop', 'task')
                .get(id=entry.id)
            )
            work_order = locked_entry.work_order
            is_manager = is_workshop_manager(actor, work_order.workshop)
            if not is_manager:
                if not can_access_workshop_work_order(actor, work_order):
                    raise PermissionDenied("You are not authorized to modify labour entries on this work order.")
                if locked_entry.technician_id != actor.id:
                    raise PermissionDenied("You can only modify your own labour entries.")

            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError("Cannot modify labour records on a completed or cancelled work order.")

            old_minutes = locked_entry.minutes_spent
            update_fields = ['updated_at']
            if description is not None:
                cleaned = description.strip()
                if not cleaned:
                    raise DjangoValidationError("Labour description cannot be empty.")
                locked_entry.description = cleaned
                update_fields.append('description')
            if minutes_spent is not None:
                new_mins = int(minutes_spent)
                if new_mins <= 0:
                    raise DjangoValidationError("Time spent must be greater than zero minutes.")
                locked_entry.minutes_spent = new_mins
                update_fields.append('minutes_spent')
            if performed_at is not None:
                locked_entry.performed_at = performed_at
                update_fields.append('performed_at')
            if notes is not None:
                locked_entry.notes = notes.strip()
                update_fields.append('notes')

            locked_entry.save(update_fields=update_fields)

            delta = locked_entry.minutes_spent - old_minutes
            if delta != 0 and locked_entry.task_id:
                locked_task = WorkOrderTask.objects.select_for_update().get(id=locked_entry.task_id)
                locked_task.actual_labour_minutes = max(0, (locked_task.actual_labour_minutes or 0) + delta)
                locked_task.save(update_fields=['actual_labour_minutes', 'updated_at'])

        record_audit_entry(
            event_type="workshop.workorder.labour_updated",
            action="workshop:workorder.labour.update",
            resource_type="WorkOrderLabourEntry",
            resource_id=str(locked_entry.id),
            actor_id=actor.id,
            operating_org_id=work_order.workshop.organisation_id,
            metadata={
                "work_order_id": str(work_order.id),
                "work_order_number": work_order.work_order_number,
                "minutes_spent": locked_entry.minutes_spent,
            },
        )
        return locked_entry

    @classmethod
    def delete_labour_entry(cls, entry: WorkOrderLabourEntry, actor: User) -> None:
        """
        Deletes a labour entry. Non-manager technicians may only delete their own records.
        """
        from apps.workshops.permissions import (
            can_access_workshop_work_order,
            is_workshop_manager,
        )

        if not actor or not getattr(actor, 'is_authenticated', False):
            raise PermissionDenied("Authentication is required to delete a labour entry.")

        with transaction.atomic():
            locked_entry = (
                WorkOrderLabourEntry.objects.select_for_update()
                .select_related('work_order', 'work_order__workshop')
                .get(id=entry.id)
            )
            work_order = locked_entry.work_order
            is_manager = is_workshop_manager(actor, work_order.workshop)
            if not is_manager:
                if not can_access_workshop_work_order(actor, work_order):
                    raise PermissionDenied("You are not authorized to remove labour entries on this work order.")
                if locked_entry.technician_id != actor.id:
                    raise PermissionDenied("You can only remove your own labour entries.")

            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError("Cannot remove labour records from a completed or cancelled work order.")

            minutes_to_subtract = locked_entry.minutes_spent
            task_id = locked_entry.task_id
            entry_id = str(locked_entry.id)
            desc = locked_entry.description
            locked_entry.delete()

            if task_id:
                locked_task = WorkOrderTask.objects.select_for_update().get(id=task_id)
                locked_task.actual_labour_minutes = max(0, (locked_task.actual_labour_minutes or 0) - minutes_to_subtract)
                locked_task.save(update_fields=['actual_labour_minutes', 'updated_at'])

        record_audit_entry(
            event_type="workshop.workorder.labour_deleted",
            action="workshop:workorder.labour.delete",
            resource_type="WorkOrderLabourEntry",
            resource_id=entry_id,
            actor_id=actor.id,
            operating_org_id=work_order.workshop.organisation_id,
            metadata={
                "work_order_id": str(work_order.id),
                "work_order_number": work_order.work_order_number,
                "description": desc,
                "minutes_removed": minutes_to_subtract,
            },
        )

    @classmethod
    def get_technician_dashboard_summary(cls, workshop: WorkshopProfile, actor: User) -> dict:
        """
        Computes technician-scoped dashboard KPI metrics for assigned work orders and tasks.
        """
        assigned_qs = (
            WorkOrder.objects.filter(workshop=workshop)
            .filter(models.Q(lead_technician=actor) | models.Q(tasks__assigned_technician=actor))
            .distinct()
        )
        wo_statuses = list(assigned_qs.values_list('status', flat=True))

        tasks_qs = WorkOrderTask.objects.filter(work_order__workshop=workshop).filter(
            models.Q(assigned_technician=actor) | models.Q(work_order__lead_technician=actor)
        ).distinct()
        task_statuses = list(tasks_qs.values_list('status', flat=True))

        labour_total = (
            WorkOrderLabourEntry.objects.filter(work_order__workshop=workshop, technician=actor)
            .aggregate(total=models.Sum('minutes_spent'))
            .get('total')
            or 0
        )

        return {
            'total_assigned_work_orders': len(wo_statuses),
            'assigned_count': sum(1 for s in wo_statuses if s == WorkOrderStatusChoices.ASSIGNED),
            'in_progress_count': sum(1 for s in wo_statuses if s == WorkOrderStatusChoices.IN_PROGRESS),
            'awaiting_parts_count': sum(1 for s in wo_statuses if s == WorkOrderStatusChoices.AWAITING_PARTS),
            'quality_check_count': sum(1 for s in wo_statuses if s == WorkOrderStatusChoices.QUALITY_CHECK),
            'completed_count': sum(1 for s in wo_statuses if s == WorkOrderStatusChoices.COMPLETED),
            'pending_tasks_count': sum(1 for s in task_statuses if s == WorkOrderTaskStatusChoices.PENDING),
            'in_progress_tasks_count': sum(1 for s in task_statuses if s == WorkOrderTaskStatusChoices.IN_PROGRESS),
            'blocked_tasks_count': sum(1 for s in task_statuses if s == WorkOrderTaskStatusChoices.BLOCKED),
            'completed_tasks_count': sum(1 for s in task_statuses if s == WorkOrderTaskStatusChoices.COMPLETED),
            'total_labour_minutes_logged': int(labour_total),
        }

    @classmethod
    def delete_task(cls, task: WorkOrderTask, actor: User) -> None:
        """Removes a task from an active work order with audit logging."""
        work_order = task.work_order
        if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
            raise DjangoValidationError("Cannot delete tasks on a completed or cancelled work order.")

        task_id = str(task.id)
        desc = task.description
        labour = task.actual_labour_minutes
        task.delete()

        record_audit_entry(
            event_type="workshop.workorder.task_deleted",
            action="workshop:workorder.task.delete",
            resource_type="WorkOrderTask",
            resource_id=task_id,
            actor_id=actor.id,
            metadata={
                "work_order_number": work_order.work_order_number,
                "description": desc,
                "actual_labour_minutes": labour,
            },
        )

    @classmethod
    def delete_part_usage(cls, part_usage: WorkOrderPartUsage, actor: User) -> None:
        """Removes a recorded part usage entry from an active work order with audit logging and stock restoration."""
        import math
        from apps.marketplace.models import SparePartListing, StockMovement, StockMovementReasonChoices

        work_order = part_usage.work_order
        if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
            raise DjangoValidationError("Cannot delete parts on a completed or cancelled work order.")

        with transaction.atomic():
            if part_usage.is_stock_deducted and part_usage.inventory_item_id:
                listing = SparePartListing.objects.select_for_update().filter(id=part_usage.inventory_item_id).first()
                if listing:
                    qty_restore = max(1, int(math.ceil(part_usage.quantity)))
                    listing.stock_quantity += qty_restore
                    listing.save(update_fields=['stock_quantity', 'updated_at'])

                    StockMovement.objects.create(
                        listing=listing,
                        delta=qty_restore,
                        resulting_quantity=listing.stock_quantity,
                        reason=StockMovementReasonChoices.WORK_ORDER_RESTOCK,
                        actor=actor,
                        note=f"Restocked from deleted part usage on Work Order {work_order.work_order_number}",
                    )
                    part_usage.is_stock_deducted = False

            part_id = str(part_usage.id)
            part_name = part_usage.part_name
            quantity = str(part_usage.quantity)
            total_cost = str(part_usage.total_cost)
            part_usage.delete()

        record_audit_entry(
            event_type="workshop.workorder.part_deleted",
            action="workshop:workorder.part.delete",
            resource_type="WorkOrderPartUsage",
            resource_id=part_id,
            actor_id=actor.id,
            metadata={
                "work_order_number": work_order.work_order_number,
                "part_name": part_name,
                "quantity": quantity,
                "total_cost": total_cost,
            },
        )

class ChangeOrderService:
    """
    Business logic, authorization workflows and state management for Workshop Change Orders.
    Enforces strict buyer approval before additional repairs or parts are executed.
    """

    @classmethod
    def _validate_workshop_actor(cls, work_order: WorkOrder, actor: User):
        from apps.workshops.permissions import is_workshop_manager
        if not is_workshop_manager(actor, work_order.workshop):
            raise DjangoValidationError("You do not have permission to manage change orders for this workshop.")

    @classmethod
    def create_change_order(cls, work_order: WorkOrder, data: dict, actor: User) -> ChangeOrder:
        """
        Creates a new Change Order requesting additional work/parts authorization.
        Validates work order eligibility and actor permissions.
        """
        cls._validate_workshop_actor(work_order, actor)

        if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
            raise DjangoValidationError(f"Cannot raise a change order for a {work_order.get_status_display().lower()} work order.")

        reason = data.get('reason', '').strip()
        if not reason:
            raise DjangoValidationError("A clear reason for additional work is required.")

        line_items_data = data.get('line_items', [])
        if not line_items_data:
            raise DjangoValidationError("At least one line item is required for a change order.")

        discount_amount = data.get('discount_amount', Decimal('0.00'))
        tax_rate_percent = data.get('tax_rate_percent')
        workshop_notes = data.get('workshop_notes', '')
        submit_for_approval = data.get('submit_for_approval', False) or data.get('status') == ChangeOrderStatusChoices.SUBMITTED

        with transaction.atomic():
            work_order = WorkOrder.objects.select_for_update().get(id=work_order.id)
            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError(f"Cannot raise a change order for a {work_order.get_status_display().lower()} work order.")

            # Inherit tax rate and currency from workshop if not specified
            workshop = work_order.workshop
            expected_currency = work_order.quotation.currency if work_order.quotation else workshop.currency
            client_currency = data.get('currency')
            if client_currency and client_currency.strip().upper() != expected_currency.upper():
                raise DjangoValidationError(
                    f"Conflicting change order currency '{client_currency}' rejected. "
                    f"Change order must use work order currency '{expected_currency}'."
                )

            can_collect = getattr(workshop, 'can_collect_tax', False) and workshop.is_tax_registered
            if tax_rate_percent is None:
                tax_rate_percent = workshop.default_tax_rate_percent if can_collect else Decimal('0.00')
            elif tax_rate_percent > Decimal('0.00') and not getattr(workshop, 'can_collect_tax', False):
                raise DjangoValidationError(
                    f"Workshop '{workshop.display_name}' is not authorized to collect tax. Change order tax rate must be 0.00%."
                )

            change_order = ChangeOrder(
                work_order=work_order,
                reason=reason,
                discount_amount=discount_amount,
                tax_rate_percent=tax_rate_percent,
                currency=work_order.quotation.currency if work_order.quotation else workshop.currency,
                workshop_notes=workshop_notes,
                created_by=actor,
                status=ChangeOrderStatusChoices.DRAFT,
            )
            change_order.save()

            for item_data in line_items_data:
                catalogue_part = None
                if item_data.get('catalogue_part_id'):
                    catalogue_part = Part.objects.filter(id=item_data['catalogue_part_id']).first()

                qty = Decimal(str(item_data.get('quantity', '1.00')))
                price = Decimal(str(item_data.get('unit_price', '0.00')))
                ChangeOrderLineItem.objects.create(
                    change_order=change_order,
                    item_type=item_data.get('item_type', LineItemTypeChoices.LABOUR),
                    description=item_data.get('description', ''),
                    part_number=item_data.get('part_number', ''),
                    catalogue_part=catalogue_part,
                    quantity=qty,
                    unit_price=price,
                    estimated_labour_minutes=item_data.get('estimated_labour_minutes'),
                )

            change_order.recalculate_totals(commit=True)

            if submit_for_approval:
                cls._submit_change_order_internal(change_order, actor)

            return change_order

    @classmethod
    def _submit_change_order_internal(cls, change_order: ChangeOrder, actor: User) -> ChangeOrder:
        """Internal helper to submit a change order to the buyer and trigger audit and notifications."""
        work_order = change_order.work_order
        change_order.status = ChangeOrderStatusChoices.SUBMITTED
        change_order.submitted_at = timezone.now()
        change_order.save(update_fields=['status', 'submitted_at', 'updated_at'])

        audit = record_audit_entry(
            event_type="workshop.changeorder.submitted",
            action="workshop:changeorder.submit",
            resource_type="ChangeOrder",
            resource_id=str(change_order.id),
            actor_id=actor.id,
            metadata={
                "change_order_number": change_order.change_order_number,
                "work_order_number": work_order.work_order_number,
                "version": change_order.version,
                "additional_amount": str(change_order.additional_amount),
                "revised_authorized_total": str(change_order.revised_authorized_total),
                "currency": change_order.currency,
            },
        )

        try:
            actor_id = actor.id if actor else None
            if audit and work_order.buyer and work_order.buyer_id != actor_id:
                create_notification(
                    recipient=work_order.buyer,
                    audit_entry=audit,
                    title=f"Additional Authorization Required #{change_order.change_order_number}",
                    message=f"{work_order.workshop.display_name} requested authorization for additional work ({change_order.currency} {change_order.additional_amount}) on {work_order.vehicle_registration_plate}. Reason: {change_order.reason[:100]}",
                    link=buyer_workshop_booking_link(work_order.booking_id, work_order_id=work_order.id),
                    resource_type="ChangeOrder",
                    resource_id=str(change_order.id),
                    event_type="workshop.changeorder.submitted",
                )
        except Exception as e:
            logger.warning("Failed to dispatch change order submitted notification: %s", e)

        return change_order

    @classmethod
    def submit_change_order(cls, change_order: ChangeOrder, actor: User) -> ChangeOrder:
        """Submits a draft change order for buyer approval."""
        with transaction.atomic():
            change_order = ChangeOrder.objects.select_for_update().get(id=change_order.id)
            work_order = WorkOrder.objects.select_for_update().get(id=change_order.work_order_id)
            cls._validate_workshop_actor(work_order, actor)

            if change_order.status != ChangeOrderStatusChoices.DRAFT:
                raise DjangoValidationError(f"Only draft change orders can be submitted (current status: {change_order.status}).")

            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError(f"Cannot submit a change order for a {work_order.get_status_display().lower()} work order.")

            if change_order.line_items.count() == 0:
                raise DjangoValidationError("Cannot submit an empty change order with no line items.")

            change_order.recalculate_totals(commit=True)
            tax_doc_type = (change_order.tax_breakdown or {}).get('document_type')
            if tax_doc_type == 'BLOCKED':
                review_reason = (change_order.tax_breakdown or {}).get('review_reason') or (
                    "Tax invoicing is blocked pending workshop tax registration or place-of-supply verification."
                )
                raise DjangoValidationError(f"Cannot submit change order with blocked tax status: {review_reason}")
            return cls._submit_change_order_internal(change_order, actor)

    @classmethod
    def approve_change_order(cls, change_order: ChangeOrder, buyer: User, notes: str = '') -> ChangeOrder:
        """
        Buyer authorizes the additional work and costs described in the change order.
        - Atomically locks WorkOrder and ChangeOrder.
        - Validates buyer ownership and status.
        - Transitions to APPROVED.
        - Spawns WorkOrderTask records for labour items (does NOT consume parts).
        - Dispatches audit logging and notifications.
        """
        with transaction.atomic():
            work_order = WorkOrder.objects.select_for_update().get(id=change_order.work_order_id)
            change_order = ChangeOrder.objects.select_for_update().get(id=change_order.id)

            from apps.workshops.permissions import is_platform_admin_or_staff
            if work_order.buyer_id != buyer.id and not is_platform_admin_or_staff(buyer):
                raise DjangoValidationError("Only the vehicle owner who placed this booking can authorize additional work.")

            if change_order.status != ChangeOrderStatusChoices.SUBMITTED:
                raise DjangoValidationError(
                    f"Cannot approve Change Order #{change_order.change_order_number} in status '{change_order.status}' (must be SUBMITTED)."
                )

            if work_order.status in (WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED):
                raise DjangoValidationError(f"Cannot approve a change order for a {work_order.get_status_display().lower()} work order.")

            change_order.status = ChangeOrderStatusChoices.APPROVED
            change_order.reviewed_by = buyer
            change_order.reviewed_at = timezone.now()
            change_order.buyer_notes = notes.strip() if notes else ''
            change_order.recalculate_totals(commit=False)
            change_order.save(update_fields=[
                'status', 'reviewed_by', 'reviewed_at', 'buyer_notes',
                'revised_authorized_total', 'updated_at'
            ])

            # Pre-populate tasks from change order labour and diagnostic line items
            max_order_idx = work_order.tasks.aggregate(models.Max('order_index'))['order_index__max'] or 0
            tasks_to_create = []
            for idx, item in enumerate(change_order.line_items.all()):
                if item.item_type in (LineItemTypeChoices.LABOUR, LineItemTypeChoices.DIAGNOSTIC):
                    est_minutes = item.estimated_labour_minutes or 60
                    tasks_to_create.append(
                        WorkOrderTask(
                            work_order=work_order,
                            description=f"[{change_order.change_order_number}] {item.description}",
                            assigned_technician=work_order.lead_technician,
                            estimated_labour_minutes=est_minutes,
                            status=WorkOrderTaskStatusChoices.PENDING,
                            notes=f"Approved under Change Order #{change_order.change_order_number}",
                            order_index=max_order_idx + idx + 1,
                        )
                    )

            if tasks_to_create:
                WorkOrderTask.objects.bulk_create(tasks_to_create)

            # NOTE: Parts in change order represent approved scope.
            # They are NOT automatically marked as consumed until technicians physically install them.

            audit = record_audit_entry(
                event_type="workshop.changeorder.approved",
                action="workshop:changeorder.approve",
                resource_type="ChangeOrder",
                resource_id=str(change_order.id),
                actor_id=buyer.id,
                metadata={
                    "change_order_number": change_order.change_order_number,
                    "work_order_number": work_order.work_order_number,
                    "additional_amount": str(change_order.additional_amount),
                    "revised_authorized_total": str(change_order.revised_authorized_total),
                    "currency": change_order.currency,
                },
            )

            managers = get_workshop_manager_recipients(work_order.workshop, exclude_user_id=buyer.id)
            dispatch_notifications(
                managers,
                audit_entry=audit,
                title=f"Change Order Approved #{change_order.change_order_number}",
                message=f"Customer {buyer.full_name or buyer.email} approved Change Order #{change_order.change_order_number} (+{change_order.currency} {change_order.additional_amount}) for {work_order.vehicle_registration_plate}.",
                link=workshop_manager_work_order_link(work_order.id),
                resource_type="ChangeOrder",
                resource_id=str(change_order.id),
                event_type="workshop.changeorder.approved",
            )

            # Notify active technicians assigned to the newly approved tasks
            if tasks_to_create:
                techs_map = {}
                for t in tasks_to_create:
                    valid_tech = get_active_workshop_technician(
                        t.assigned_technician, work_order.workshop, exclude_user_id=buyer.id
                    )
                    if valid_tech and valid_tech.id not in techs_map:
                        techs_map[valid_tech.id] = valid_tech
                if techs_map:
                    task_audit = record_audit_entry(
                        event_type="workshop.workorder.task_assigned",
                        action="workshop:workorder.task.assign",
                        resource_type="WorkOrder",
                        resource_id=str(work_order.id),
                        actor_id=buyer.id,
                        metadata={
                            "change_order_number": change_order.change_order_number,
                            "work_order_number": work_order.work_order_number,
                            "tasks_added": len(tasks_to_create),
                        },
                    )
                    dispatch_notifications(
                        list(techs_map.values()),
                        audit_entry=task_audit,
                        title=f"New Approved Tasks #{work_order.work_order_number}",
                        message=(
                            f"Change Order #{change_order.change_order_number} approved: "
                            f"{len(tasks_to_create)} new task(s) assigned on Work Order #{work_order.work_order_number}."
                        ),
                        link=technician_work_order_link(work_order.id),
                        resource_type="WorkOrder",
                        resource_id=str(work_order.id),
                        event_type="workshop.workorder.task_assigned",
                    )

            return change_order

    @classmethod
    def reject_change_order(cls, change_order: ChangeOrder, buyer: User, reason: str = '') -> ChangeOrder:
        """
        Buyer declines the additional work or parts request.
        - Atomically locks WorkOrder and ChangeOrder.
        - Validates buyer ownership and status.
        - Transitions to REJECTED.
        - Records buyer rejection reason.
        - Dispatches audit logging and notifications.
        """
        with transaction.atomic():
            work_order = WorkOrder.objects.select_for_update().get(id=change_order.work_order_id)
            change_order = ChangeOrder.objects.select_for_update().get(id=change_order.id)

            from apps.workshops.permissions import is_platform_admin_or_staff
            if work_order.buyer_id != buyer.id and not is_platform_admin_or_staff(buyer):
                raise DjangoValidationError("Only the vehicle owner who placed this booking can reject this change order.")

            if change_order.status != ChangeOrderStatusChoices.SUBMITTED:
                raise DjangoValidationError(
                    f"Cannot reject Change Order #{change_order.change_order_number} in status '{change_order.status}' (must be SUBMITTED)."
                )

            change_order.status = ChangeOrderStatusChoices.REJECTED
            change_order.reviewed_by = buyer
            change_order.reviewed_at = timezone.now()
            change_order.buyer_notes = reason.strip() if reason else ''
            change_order.save(update_fields=['status', 'reviewed_by', 'reviewed_at', 'buyer_notes', 'updated_at'])

            audit = record_audit_entry(
                event_type="workshop.changeorder.rejected",
                action="workshop:changeorder.reject",
                resource_type="ChangeOrder",
                resource_id=str(change_order.id),
                actor_id=buyer.id,
                metadata={
                    "change_order_number": change_order.change_order_number,
                    "work_order_number": work_order.work_order_number,
                    "rejection_reason": change_order.buyer_notes,
                },
            )

            managers = get_workshop_manager_recipients(work_order.workshop, exclude_user_id=buyer.id)
            dispatch_notifications(
                managers,
                audit_entry=audit,
                title=f"Change Order Declined #{change_order.change_order_number}",
                message=f"Customer declined Change Order #{change_order.change_order_number} for {work_order.vehicle_registration_plate}. Reason: {reason or 'No reason provided'}",
                link=workshop_manager_work_order_link(work_order.id),
                resource_type="ChangeOrder",
                resource_id=str(change_order.id),
                event_type="workshop.changeorder.rejected",
            )

            return change_order

    @classmethod
    def cancel_change_order(cls, change_order: ChangeOrder, actor: User, reason: str = '') -> ChangeOrder:
        """Workshop cancels a draft or submitted change order before buyer decision."""
        with transaction.atomic():
            work_order = WorkOrder.objects.select_for_update().get(id=change_order.work_order_id)
            change_order = ChangeOrder.objects.select_for_update().get(id=change_order.id)
            cls._validate_workshop_actor(work_order, actor)

            if change_order.status in (ChangeOrderStatusChoices.APPROVED, ChangeOrderStatusChoices.REJECTED):
                raise DjangoValidationError(f"Cannot cancel a {change_order.status.lower()} change order.")

            change_order.status = ChangeOrderStatusChoices.CANCELLED
            if reason:
                change_order.workshop_notes = (change_order.workshop_notes + f"\nCancelled: {reason}").strip()
            change_order.save(update_fields=['status', 'workshop_notes', 'updated_at'])

            record_audit_entry(
                event_type="workshop.changeorder.cancelled",
                action="workshop:changeorder.cancel",
                resource_type="ChangeOrder",
                resource_id=str(change_order.id),
                actor_id=actor.id,
                metadata={
                    "change_order_number": change_order.change_order_number,
                    "work_order_number": work_order.work_order_number,
                    "reason": reason,
                },
            )

            return change_order


class WorkshopTaxAuthorizationService:
    """
    Administrative service for platform staff to explicitly grant or revoke
    tax collection authorization for a WorkshopProfile.

    Enforces prerequisite tax registration and emits immutable audit logs.
    """

    @classmethod
    def set_tax_collection_authorization(
        cls,
        workshop: WorkshopProfile,
        authorized: bool,
        actor: User,
        reason: str = "",
    ) -> WorkshopProfile:
        from apps.workshops.permissions import can_manage_workshop_tax, is_effective_platform_admin

        if not (actor and can_manage_workshop_tax(actor)):
            raise PermissionDenied("Only authorized platform administrators and staff with 'workshop.tax.manage' can modify workshop tax collection permissions.")

        if authorized and not workshop.is_tax_registered:
            raise DjangoValidationError("Cannot authorize tax collection for a workshop that is not tax registered.")

        with transaction.atomic():
            workshop = WorkshopProfile.objects.select_for_update().get(id=workshop.id)
            previous_state = workshop.can_collect_tax
            workshop.can_collect_tax = authorized
            workshop.save(update_fields=['can_collect_tax', 'updated_at'])

            event_type = "workshop.tax_authorization.granted" if authorized else "workshop.tax_authorization.revoked"
            action = "workshop:tax_authorization.grant" if authorized else "workshop:tax_authorization.revoke"

            record_audit_entry(
                event_type=event_type,
                action=action,
                resource_type="WorkshopProfile",
                resource_id=str(workshop.id),
                actor_id=actor.id,
                actor_kind="ADMIN" if is_effective_platform_admin(actor) else "STAFF",
                operating_org_id=workshop.organisation_id,
                reason_code=reason or ("TAX_AUTHORIZED" if authorized else "TAX_REVOKED"),
                metadata={
                    "workshop_id": str(workshop.id),
                    "business_name": workshop.business_name,
                    "organisation_id": str(workshop.organisation_id) if workshop.organisation_id else None,
                    "previous_state": previous_state,
                    "new_state": authorized,
                    "is_tax_registered": workshop.is_tax_registered,
                    "reason": reason,
                },
            )

        return workshop


class WorkshopReviewService:
    """
    Orchestrates review eligibility checks, verified review submissions,
    workshop public responses, and reputation metrics calculation.
    """

    @classmethod
    def check_review_eligibility(cls, booking: WorkshopBooking, user: User) -> tuple[bool, str, WorkOrder | None]:
        """
        Validates whether user is eligible to submit a review for the booking.
        Eligibility rules:
        1. User must be authenticated.
        2. Authenticated user must be the actual booking buyer (booking.buyer_id == user.id).
        3. Booking must not be cancelled.
        4. WorkOrder must exist and belong to this booking and workshop.
        5. WorkOrder status must be COMPLETED.
        6. WorkOrder completed_at must be populated.
        7. Booking must not already have a review submitted.
        """
        if not user or not user.is_authenticated:
            return False, "Authentication required to review workshop services.", None

        if booking.buyer_id != user.id:
            from apps.workshops.permissions import is_platform_admin_or_staff
            if not is_platform_admin_or_staff(user):
                return False, "You can only review bookings placed by your account.", None

        if booking.status == BookingStatusChoices.CANCELLED:
            return False, f"Booking {booking.booking_number} is cancelled. Cancelled bookings cannot be reviewed.", None

        if not hasattr(booking, 'work_order') or not booking.work_order:
            return False, f"No work order found for booking {booking.booking_number}. Services must have an operational work order to be reviewed.", None

        work_order = booking.work_order
        if work_order.workshop_id != booking.workshop_id:
            return False, "Work order does not match the booking workshop.", None

        if work_order.status != WorkOrderStatusChoices.COMPLETED:
            return False, f"Work order {work_order.work_order_number} is currently '{work_order.get_status_display()}'. Reviews can only be submitted after work is marked COMPLETED.", work_order

        if not work_order.completed_at:
            return False, f"Work order {work_order.work_order_number} has no recorded completion date.", work_order

        if hasattr(booking, 'review') and booking.review:
            return False, "A review has already been submitted for this service booking.", work_order

        if WorkshopReview.objects.filter(booking=booking).exists():
            return False, "A review has already been submitted for this service booking.", work_order

        return True, "Eligible to review.", work_order

    @classmethod
    def create_review(
        cls,
        booking: WorkshopBooking,
        buyer: User,
        data: dict,
        actor: User | None = None,
    ) -> WorkshopReview:
        """
        Creates a verified workshop review.
        Enforces eligibility, database transactions, locking, and audit/notification dispatch.
        """
        is_eligible, err_msg, work_order = cls.check_review_eligibility(booking, buyer)
        if not is_eligible:
            raise DjangoValidationError(err_msg)

        # Validate rating
        raw_rating = data.get('rating')
        if raw_rating is None:
            raise DjangoValidationError("Overall rating is required.")
        try:
            rating = int(raw_rating)
        except (ValueError, TypeError):
            raise DjangoValidationError("Rating must be an integer between 1 and 5.")

        if not (1 <= rating <= 5):
            raise DjangoValidationError("Rating must be between 1 and 5 stars.")

        # Validate dimensional ratings if provided
        dimensional = {}
        for field in ('communication_rating', 'workmanship_rating', 'pricing_transparency_rating'):
            val = data.get(field)
            if val is not None and str(val).strip() != '':
                try:
                    int_val = int(val)
                    if not (1 <= int_val <= 5):
                        raise DjangoValidationError(f"{field.replace('_', ' ').capitalize()} must be between 1 and 5.")
                    dimensional[field] = int_val
                except (ValueError, TypeError):
                    raise DjangoValidationError(f"{field.replace('_', ' ').capitalize()} must be an integer between 1 and 5.")

        # Validate comment
        comment = (data.get('comment') or '').strip()
        if len(comment) < 5:
            raise DjangoValidationError("Review comment must be at least 5 characters long.")

        title = (data.get('title') or '').strip()

        with transaction.atomic():
            # Lock booking to prevent race conditions
            locked_booking = WorkshopBooking.objects.select_for_update().get(id=booking.id)
            if hasattr(locked_booking, 'review') or WorkshopReview.objects.filter(booking=locked_booking).exists():
                raise DjangoValidationError("A review has already been submitted for this booking.")

            workshop = locked_booking.workshop
            actual_work_order = locked_booking.work_order

            try:
                review = WorkshopReview.objects.create(
                    workshop=workshop,
                    booking=locked_booking,
                    work_order=actual_work_order,
                    buyer=buyer,
                    rating=rating,
                    title=title,
                    comment=comment,
                    status=ReviewStatusChoices.APPROVED,
                    is_verified_service=True,
                    **dimensional,
                )
            except IntegrityError:
                raise DjangoValidationError("A review has already been submitted for this booking.")

            # Record audit entry
            audit = record_audit_entry(
                event_type="workshop.review.created",
                action="workshop:review.create",
                resource_type="WorkshopReview",
                resource_id=str(review.id),
                actor_id=buyer.id,
                operating_org_id=workshop.organisation_id,
                metadata={
                    "review_id": str(review.id),
                    "workshop_id": str(workshop.id),
                    "workshop_name": workshop.business_name,
                    "booking_id": str(locked_booking.id),
                    "booking_number": locked_booking.booking_number,
                    "work_order_id": str(actual_work_order.id),
                    "work_order_number": actual_work_order.work_order_number,
                    "rating": rating,
                    "buyer_id": str(buyer.id),
                },
            )

            # Send in-app notification to active workshop managers (OWNER + ADMIN)
            managers = get_workshop_manager_recipients(workshop, exclude_user_id=buyer.id)
            dispatch_notifications(
                managers,
                audit_entry=audit,
                title=f"New Customer Review for {workshop.display_name}",
                message=f"{buyer.full_name or buyer.email} left a {rating}★ review for service on {locked_booking.vehicle_make} {locked_booking.vehicle_model}.",
                link=workshop_manager_booking_link(locked_booking.id),
                resource_type="WorkshopReview",
                resource_id=str(review.id),
                event_type="workshop.review.created",
            )

        return review

    @classmethod
    def reply_to_review(cls, review: WorkshopReview, user: User, reply_text: str) -> WorkshopReview:
        """
        Allows authorized workshop staff or organisation members to post a public response.
        """
        workshop = review.workshop
        from apps.workshops.permissions import (
            WORKSHOP_OPERATIONAL_ROLES,
            get_workshop_org_role,
            is_effective_platform_admin,
            is_workshop_context_active,
        )
        is_operational_member = get_workshop_org_role(user, workshop) in WORKSHOP_OPERATIONAL_ROLES
        if not is_operational_member and workshop.organisation and workshop.organisation.created_by_id == user.id:
            is_operational_member = is_workshop_context_active(user)

        if not (is_operational_member or is_effective_platform_admin(user)):
            raise PermissionDenied("You do not have permission to reply on behalf of this workshop.")

        text = (reply_text or '').strip()
        if len(text) < 2:
            raise DjangoValidationError("Reply message cannot be empty.")

        with transaction.atomic():
            locked_review = WorkshopReview.objects.select_for_update().get(id=review.id)
            if locked_review.workshop_reply:
                raise DjangoValidationError("A reply has already been posted for this review.")

            locked_review.workshop_reply = text
            locked_review.workshop_reply_at = timezone.now()
            locked_review.workshop_replied_by = user
            locked_review.save(update_fields=['workshop_reply', 'workshop_reply_at', 'workshop_replied_by', 'updated_at'])
            review = locked_review

            audit = record_audit_entry(
                event_type="workshop.review.replied",
                action="workshop:review.reply",
                resource_type="WorkshopReview",
                resource_id=str(review.id),
                actor_id=user.id,
                operating_org_id=workshop.organisation_id,
                metadata={
                    "review_id": str(review.id),
                    "workshop_id": str(workshop.id),
                    "reply_preview": text[:100],
                },
            )

            # Notify the customer
            try:
                if review.buyer and review.buyer_id != user.id and audit:
                    create_notification(
                        recipient=review.buyer,
                        audit_entry=audit,
                        title=f"{workshop.display_name} replied to your review",
                        message=f"{workshop.display_name} has posted an official response to your service review.",
                        link=buyer_workshop_booking_link(review.booking_id),
                        resource_type="WorkshopReview",
                        resource_id=str(review.id),
                        event_type="workshop.review.replied",
                    )
            except Exception as e:
                logger.warning("Failed to dispatch review reply notification: %s", e)

        return review

    @classmethod
    def moderate_review(cls, review: WorkshopReview, user: User, status: str, reason: str = "") -> WorkshopReview:
        """
        Allows platform staff/admin to moderate review status (APPROVED, REJECTED, FLAGGED).
        """
        from apps.workshops.permissions import can_moderate_reviews
        if not can_moderate_reviews(user):
            raise PermissionDenied("Only authorized platform administrators and staff can moderate reviews.")

        target_status = status.strip().upper()
        if target_status not in ReviewStatusChoices.values:
            raise DjangoValidationError(f"Invalid moderation status '{target_status}'. Must be one of {ReviewStatusChoices.values}.")

        with transaction.atomic():
            review = WorkshopReview.objects.select_for_update().get(id=review.id)
            previous_status = review.status
            review.status = target_status
            review.save(update_fields=['status', 'updated_at'])

            record_audit_entry(
                event_type="workshop.review.moderated",
                action="workshop:review.moderate",
                resource_type="WorkshopReview",
                resource_id=str(review.id),
                actor_id=user.id,
                metadata={
                    "review_id": str(review.id),
                    "workshop_id": str(review.workshop_id),
                    "previous_status": previous_status,
                    "new_status": target_status,
                    "reason": reason,
                },
            )

        return review

    @classmethod
    def get_workshop_reputation_summary(cls, workshop: WorkshopProfile) -> dict:
        """
        Computes average rating, count, star distribution, and sub-ratings for approved reviews.
        """
        approved_qs = workshop.reviews.filter(status=ReviewStatusChoices.APPROVED)
        total_reviews = approved_qs.count()

        if total_reviews == 0:
            return {
                "average_rating": 0.0,
                "total_reviews": 0,
                "verified_reviews_count": 0,
                "distribution": {"5": 0, "4": 0, "3": 0, "2": 0, "1": 0},
                "sub_ratings": {
                    "communication": 0.0,
                    "workmanship": 0.0,
                    "pricing_transparency": 0.0,
                },
            }

        agg = approved_qs.aggregate(
            avg_rating=models.Avg('rating'),
            avg_comm=models.Avg('communication_rating'),
            avg_work=models.Avg('workmanship_rating'),
            avg_price=models.Avg('pricing_transparency_rating'),
        )

        avg_rating = round(float(agg['avg_rating'] or 0.0), 2)
        avg_comm = round(float(agg['avg_comm'] or 0.0), 1) if agg['avg_comm'] is not None else None
        avg_work = round(float(agg['avg_work'] or 0.0), 1) if agg['avg_work'] is not None else None
        avg_price = round(float(agg['avg_price'] or 0.0), 1) if agg['avg_price'] is not None else None

        distribution = {
            "5": approved_qs.filter(rating=5).count(),
            "4": approved_qs.filter(rating=4).count(),
            "3": approved_qs.filter(rating=3).count(),
            "2": approved_qs.filter(rating=2).count(),
            "1": approved_qs.filter(rating=1).count(),
        }

        sub_ratings = {}
        if avg_comm is not None:
            sub_ratings["communication"] = avg_comm
        if avg_work is not None:
            sub_ratings["workmanship"] = avg_work
        if avg_price is not None:
            sub_ratings["pricing_transparency"] = avg_price

        return {
            "average_rating": avg_rating,
            "total_reviews": total_reviews,
            "verified_reviews_count": approved_qs.filter(is_verified_service=True).count(),
            "distribution": distribution,
            "sub_ratings": sub_ratings,
        }


class WorkshopTeamService:
    """
    Authoritative service-layer management for workshop organisation team memberships
    and technician lifecycle (list, eligible-user lookup, add, activate, deactivate).
    """

    @classmethod
    def _require_team_manager(cls, workshop: WorkshopProfile, actor: User):
        from apps.workshops.permissions import is_workshop_manager
        if not (actor and is_workshop_manager(actor, workshop)):
            raise PermissionDenied(
                "Only workshop Owners, Admins, or authorized platform oversight may manage workshop team members."
            )

    @classmethod
    def _compute_work_order_counts(cls, workshop: WorkshopProfile) -> dict:
        """Compute active, completed, and total distinct work order counts per user in this workshop."""
        terminal = {WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED}
        user_orders: dict = {}

        for wo_id, status_val, lead_id in WorkOrder.objects.filter(
            workshop=workshop, lead_technician_id__isnull=False
        ).values_list('id', 'status', 'lead_technician_id'):
            entry = user_orders.setdefault(lead_id, {'active': set(), 'completed': set(), 'total': set()})
            entry['total'].add(wo_id)
            if status_val == WorkOrderStatusChoices.COMPLETED:
                entry['completed'].add(wo_id)
            elif status_val not in terminal:
                entry['active'].add(wo_id)

        for wo_id, status_val, tech_id in WorkOrderTask.objects.filter(
            work_order__workshop=workshop, assigned_technician_id__isnull=False
        ).values_list('work_order_id', 'work_order__status', 'assigned_technician_id'):
            entry = user_orders.setdefault(tech_id, {'active': set(), 'completed': set(), 'total': set()})
            entry['total'].add(wo_id)
            if status_val == WorkOrderStatusChoices.COMPLETED:
                entry['completed'].add(wo_id)
            elif status_val not in terminal:
                entry['active'].add(wo_id)

        return {
            uid: {
                'active': len(sets['active']),
                'completed': len(sets['completed']),
                'total': len(sets['total']),
            }
            for uid, sets in user_orders.items()
        }

    @classmethod
    def _attach_counts(cls, membership, counts_map: dict):
        counts = counts_map.get(membership.user_id, {'active': 0, 'completed': 0, 'total': 0})
        membership._active_wo_count = counts['active']
        membership._completed_wo_count = counts['completed']
        membership._total_wo_count = counts['total']
        return membership

    @classmethod
    def list_team_members(
        cls,
        workshop: WorkshopProfile,
        actor: User,
        status_filter: str | None = None,
        role_filter: str | None = None,
        search: str | None = None,
    ) -> tuple[list, dict]:
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        cls._require_team_manager(workshop, actor)

        org = workshop.organisation
        base_qs = OrganisationMembership.objects.filter(organisation=org).select_related('user')

        # Unfiltered summary counts across this workshop organisation
        all_rows = list(base_qs.values_list('role', 'is_active'))
        summary = {
            'total_count': len(all_rows),
            'active_technicians_count': sum(
                1 for role_val, active in all_rows if active and role_val == OrganisationRoleChoices.TECHNICIAN
            ),
            'inactive_technicians_count': sum(
                1 for role_val, active in all_rows if (not active) and role_val == OrganisationRoleChoices.TECHNICIAN
            ),
            'managers_count': sum(
                1
                for role_val, active in all_rows
                if active and role_val in (OrganisationRoleChoices.OWNER, OrganisationRoleChoices.ADMIN)
            ),
        }

        filtered_qs = base_qs
        norm_status = (status_filter or '').strip().upper()
        if norm_status == 'ACTIVE':
            filtered_qs = filtered_qs.filter(is_active=True)
        elif norm_status == 'INACTIVE':
            filtered_qs = filtered_qs.filter(is_active=False)

        norm_role = (role_filter or '').strip().upper()
        if norm_role and norm_role != 'ALL':
            filtered_qs = filtered_qs.filter(role=norm_role)

        q = (search or '').strip()
        if q:
            filtered_qs = filtered_qs.filter(
                models.Q(user__email__icontains=q)
                | models.Q(user__first_name__icontains=q)
                | models.Q(user__last_name__icontains=q)
            )

        memberships = list(filtered_qs.order_by('-is_active', 'role', '-joined_at', 'user__email'))
        counts_map = cls._compute_work_order_counts(workshop)
        for m in memberships:
            cls._attach_counts(m, counts_map)

        return memberships, summary

    @classmethod
    def get_team_member_detail(cls, workshop: WorkshopProfile, membership_id, actor: User):
        from apps.organisations.models import OrganisationMembership
        cls._require_team_manager(workshop, actor)

        membership = (
            OrganisationMembership.objects.filter(id=membership_id, organisation=workshop.organisation)
            .select_related('user')
            .first()
        )
        if not membership:
            return None
        counts_map = cls._compute_work_order_counts(workshop)
        return cls._attach_counts(membership, counts_map)

    @classmethod
    def search_eligible_user(cls, workshop: WorkshopProfile, email: str, actor: User) -> dict | None:
        from apps.identity.models import AccountStatusChoices
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        cls._require_team_manager(workshop, actor)

        normalized_email = (email or '').strip().lower()
        if not normalized_email:
            raise DjangoValidationError("An email address is required to search for a user.")

        target_user = User.objects.filter(email__iexact=normalized_email).first()
        if not target_user:
            return None

        account_active = bool(target_user.is_active and target_user.status == AccountStatusChoices.ACTIVE)
        existing_membership = OrganisationMembership.objects.filter(
            organisation=workshop.organisation,
            user=target_user,
        ).first()

        if existing_membership and existing_membership.is_active:
            current_status = "ACTIVE"
            eligible = False
        elif existing_membership and not existing_membership.is_active:
            current_status = "INACTIVE"
            eligible = account_active and existing_membership.role != OrganisationRoleChoices.OWNER
        else:
            current_status = "NONE"
            eligible = account_active

        return {
            'user_id': str(target_user.id),
            'email': target_user.email,
            'full_name': target_user.full_name or target_user.email,
            'account_active': account_active,
            'membership_id': str(existing_membership.id) if existing_membership else None,
            'current_workshop_role': existing_membership.role if existing_membership else None,
            'current_workshop_status': current_status,
            'eligible_to_add': eligible,
        }

    @classmethod
    def add_technician(cls, workshop: WorkshopProfile, email: str, actor: User):
        from apps.identity.models import AccountStatusChoices, RoleChoices
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        cls._require_team_manager(workshop, actor)

        normalized_email = (email or '').strip().lower()
        if not normalized_email:
            raise DjangoValidationError("User email is required.")

        with transaction.atomic():
            target_user = User.objects.select_for_update().filter(email__iexact=normalized_email).first()
            if not target_user:
                raise DjangoValidationError(
                    "No registered DriverXtra user exists with this email address. Users must register an account first."
                )

            if not target_user.is_active or target_user.status != AccountStatusChoices.ACTIVE:
                raise DjangoValidationError(
                    "This user account is inactive or suspended and cannot be added to the workshop team."
                )

            org = workshop.organisation
            membership = OrganisationMembership.objects.select_for_update().filter(
                organisation=org,
                user=target_user,
            ).first()

            if membership and membership.is_active:
                raise DjangoValidationError(
                    f"User {target_user.email} is already an active member of this workshop team (role: {membership.get_role_display()})."
                )

            had_workshop_role = target_user.has_role(RoleChoices.WORKSHOP)
            reactivated = False
            if membership and not membership.is_active:
                if membership.role == OrganisationRoleChoices.OWNER:
                    raise DjangoValidationError("Ownership memberships cannot be modified via technician assignment.")
                previous_role = membership.role
                membership.is_active = True
                membership.role = OrganisationRoleChoices.TECHNICIAN
                membership._sync_actor_id = actor.id
                membership.save(update_fields=['is_active', 'role', 'updated_at'])
                reactivated = True
            else:
                previous_role = None
                membership = OrganisationMembership(
                    organisation=org,
                    user=target_user,
                    role=OrganisationRoleChoices.TECHNICIAN,
                    is_active=True,
                )
                membership._sync_actor_id = actor.id
                membership.save()

            target_user.add_role(RoleChoices.WORKSHOP, actor_id=actor.id)

            record_audit_entry(
                event_type=(
                    "workshop.team.technician_reactivated" if reactivated else "workshop.team.technician_added"
                ),
                action="workshop:team.reactivate" if reactivated else "workshop:team.add_technician",
                resource_type="OrganisationMembership",
                resource_id=str(membership.id),
                actor_id=actor.id,
                operating_org_id=org.id,
                metadata={
                    "workshop_id": str(workshop.id),
                    "organisation_id": str(org.id),
                    "target_user_id": str(target_user.id),
                    "target_email": target_user.email,
                    "role": OrganisationRoleChoices.TECHNICIAN,
                    "previous_role": previous_role,
                    "reactivated": reactivated,
                    "workshop_role_granted": not had_workshop_role,
                },
            )

            counts_map = cls._compute_work_order_counts(workshop)
            return cls._attach_counts(membership, counts_map), not reactivated

    @classmethod
    def activate_technician(cls, workshop: WorkshopProfile, membership_id, actor: User):
        from apps.identity.models import AccountStatusChoices, RoleChoices
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        cls._require_team_manager(workshop, actor)

        with transaction.atomic():
            membership = (
                OrganisationMembership.objects.select_for_update()
                .select_related('user')
                .filter(id=membership_id, organisation=workshop.organisation)
                .first()
            )
            if not membership:
                return None

            if membership.role != OrganisationRoleChoices.TECHNICIAN:
                raise DjangoValidationError(
                    "Only technician memberships can be activated or deactivated from Workshop Team management."
                )

            target_user = membership.user
            if not target_user.is_active or target_user.status != AccountStatusChoices.ACTIVE:
                raise DjangoValidationError(
                    "Cannot activate technician because the underlying platform user account is not active."
                )

            if membership.is_active:
                raise DjangoValidationError("Technician membership is already active.")

            had_workshop_role = target_user.has_role(RoleChoices.WORKSHOP)
            membership.is_active = True
            membership._sync_actor_id = actor.id
            membership.save(update_fields=['is_active', 'updated_at'])

            target_user.add_role(RoleChoices.WORKSHOP, actor_id=actor.id)

            record_audit_entry(
                event_type="workshop.team.technician_activated",
                action="workshop:team.activate",
                resource_type="OrganisationMembership",
                resource_id=str(membership.id),
                actor_id=actor.id,
                operating_org_id=workshop.organisation_id,
                metadata={
                    "workshop_id": str(workshop.id),
                    "organisation_id": str(workshop.organisation_id),
                    "target_user_id": str(target_user.id),
                    "target_email": target_user.email,
                    "role": membership.role,
                    "workshop_role_granted": not had_workshop_role,
                },
            )

            counts_map = cls._compute_work_order_counts(workshop)
            return cls._attach_counts(membership, counts_map)

    @classmethod
    def deactivate_technician(cls, workshop: WorkshopProfile, membership_id, actor: User, reason: str = ""):
        from apps.organisations.models import OrganisationMembership, OrganisationRoleChoices
        cls._require_team_manager(workshop, actor)

        with transaction.atomic():
            membership = (
                OrganisationMembership.objects.select_for_update()
                .select_related('user')
                .filter(id=membership_id, organisation=workshop.organisation)
                .first()
            )
            if not membership:
                return None

            if membership.user_id == actor.id:
                raise DjangoValidationError("You cannot deactivate your own workshop membership.")

            if membership.role != OrganisationRoleChoices.TECHNICIAN:
                raise DjangoValidationError(
                    "Only technician memberships can be activated or deactivated from Workshop Team management."
                )

            if not membership.is_active:
                raise DjangoValidationError("Technician membership is already inactive.")

            membership.is_active = False
            membership._sync_actor_id = actor.id
            membership.save(update_fields=['is_active', 'updated_at'])

            open_wo_count = (
                WorkOrder.objects.filter(workshop=workshop)
                .filter(
                    models.Q(lead_technician=membership.user)
                    | models.Q(tasks__assigned_technician=membership.user)
                )
                .exclude(status__in=[WorkOrderStatusChoices.COMPLETED, WorkOrderStatusChoices.CANCELLED])
                .distinct()
                .count()
            )

            record_audit_entry(
                event_type="workshop.team.technician_deactivated",
                action="workshop:team.deactivate",
                resource_type="OrganisationMembership",
                resource_id=str(membership.id),
                actor_id=actor.id,
                operating_org_id=workshop.organisation_id,
                reason_code=(reason or "TECHNICIAN_DEACTIVATED")[:100],
                metadata={
                    "workshop_id": str(workshop.id),
                    "organisation_id": str(workshop.organisation_id),
                    "target_user_id": str(membership.user_id),
                    "target_email": membership.user.email,
                    "role": membership.role,
                    "open_assigned_work_orders_count": open_wo_count,
                    "reason": (reason or "").strip(),
                },
            )

            counts_map = cls._compute_work_order_counts(workshop)
            return cls._attach_counts(membership, counts_map)




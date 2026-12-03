"""Service layer for buyer-scoped saved delivery address management."""

import re
from typing import Any, Dict, Optional, Tuple
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction

from apps.identity.models import AddressLabelChoices, DeliveryAddress, User


MAX_SAVED_ADDRESSES_PER_USER = 25


def _clean_normalized_text(value: Any) -> str:
    """Normalizes whitespace and case for duplicate address comparisons."""
    return re.sub(r'\s+', ' ', str(value or '').strip()).lower()


def normalize_phone_digits(phone: Any) -> str:
    """Strips formatting characters from a phone number for comparison."""
    return re.sub(r'\D', '', str(phone or ''))


def build_address_signature(data: Dict[str, Any]) -> Tuple[str, ...]:
    """Builds a normalized comparison tuple including recipient and phone formatting."""
    return (
        _clean_normalized_text(data.get('recipient_name')),
        normalize_phone_digits(data.get('phone_number')),
        _clean_normalized_text(data.get('address_line1')),
        _clean_normalized_text(data.get('address_line2')),
        _clean_normalized_text(data.get('city')),
        _clean_normalized_text(data.get('state')),
        _clean_normalized_text(data.get('postal_code')),
        str(data.get('country_code') or '').strip().upper(),
    )


def find_duplicate_address(
    user: User,
    data: Dict[str, Any],
    exclude_id: Optional[Any] = None,
) -> Optional[DeliveryAddress]:
    """Returns an existing saved address matching the normalized signature for this user, or None."""
    target_sig = build_address_signature(data)
    qs = DeliveryAddress.objects.filter(
        user=user,
        country_code=str(data.get('country_code') or '').strip().upper(),
    )
    if exclude_id is not None:
        qs = qs.exclude(id=exclude_id)

    for existing in qs:
        existing_sig = build_address_signature({
            'recipient_name': existing.recipient_name,
            'phone_number': existing.phone_number,
            'address_line1': existing.address_line1,
            'address_line2': existing.address_line2,
            'city': existing.city,
            'state': existing.state,
            'postal_code': existing.postal_code,
            'country_code': existing.country_code,
        })
        if existing_sig == target_sig:
            return existing
    return None


def _lock_user_address_book(user: User) -> None:
    """Acquires a row-level lock on the owning user to serialize concurrent default mutations."""
    User.objects.select_for_update().filter(pk=user.pk).exists()


def _normalize_label_fields(data: Dict[str, Any]) -> None:
    label = str(data.get('label') or AddressLabelChoices.HOME).strip().upper()
    data['label'] = label
    if label != AddressLabelChoices.OTHER:
        data['custom_label'] = ''
    else:
        data['custom_label'] = str(data.get('custom_label') or '').strip()


@transaction.atomic
def create_delivery_address(user: User, validated_data: Dict[str, Any]) -> DeliveryAddress:
    """Creates a saved delivery address, enforcing limits, duplicates, and atomic default state."""
    _lock_user_address_book(user)

    existing_count = DeliveryAddress.objects.filter(user=user).count()
    if existing_count >= MAX_SAVED_ADDRESSES_PER_USER:
        raise DjangoValidationError(
            f"You can save at most {MAX_SAVED_ADDRESSES_PER_USER} delivery addresses. Please delete an unused address first."
        )

    data = dict(validated_data)
    _normalize_label_fields(data)

    if find_duplicate_address(user, data) is not None:
        raise DjangoValidationError(
            "This delivery address is already saved in your address book."
        )

    should_be_default = bool(data.pop('is_default', False)) or existing_count == 0
    if should_be_default:
        DeliveryAddress.objects.filter(user=user, is_default=True).update(is_default=False)

    return DeliveryAddress.objects.create(
        user=user,
        is_default=should_be_default,
        **data,
    )


@transaction.atomic
def update_delivery_address(
    user: User,
    address: DeliveryAddress,
    validated_data: Dict[str, Any],
) -> DeliveryAddress:
    """Updates an owned delivery address while preserving single-default and duplicate invariants."""
    _lock_user_address_book(user)

    locked_address = DeliveryAddress.objects.select_for_update().get(pk=address.pk, user=user)
    merged = {
        'label': validated_data.get('label', locked_address.label),
        'custom_label': validated_data.get('custom_label', locked_address.custom_label),
        'recipient_name': validated_data.get('recipient_name', locked_address.recipient_name),
        'phone_number': validated_data.get('phone_number', locked_address.phone_number),
        'address_line1': validated_data.get('address_line1', locked_address.address_line1),
        'address_line2': validated_data.get('address_line2', locked_address.address_line2),
        'city': validated_data.get('city', locked_address.city),
        'state': validated_data.get('state', locked_address.state),
        'postal_code': validated_data.get('postal_code', locked_address.postal_code),
        'country': validated_data.get('country', locked_address.country),
        'country_code': validated_data.get('country_code', locked_address.country_code),
    }
    _normalize_label_fields(merged)

    if find_duplicate_address(user, merged, exclude_id=locked_address.id) is not None:
        raise DjangoValidationError(
            "Another saved address with these exact delivery details already exists in your address book."
        )

    requested_default = validated_data.get('is_default', locked_address.is_default)
    was_default = locked_address.is_default

    for field, val in merged.items():
        setattr(locked_address, field, val)

    if requested_default:
        DeliveryAddress.objects.filter(user=user, is_default=True).exclude(pk=locked_address.pk).update(is_default=False)
        locked_address.is_default = True
        locked_address.save()
    elif was_default and not requested_default:
        other = (
            DeliveryAddress.objects.filter(user=user)
            .exclude(pk=locked_address.pk)
            .order_by('-updated_at', '-created_at')
            .first()
        )
        if other:
            locked_address.is_default = False
            locked_address.save()
            other.is_default = True
            other.save(update_fields=['is_default', 'updated_at'])
        else:
            # Sole address remains default
            locked_address.is_default = True
            locked_address.save()
    else:
        locked_address.is_default = False
        locked_address.save()

    return locked_address


@transaction.atomic
def set_default_delivery_address(user: User, address: DeliveryAddress) -> DeliveryAddress:
    """Atomically marks the given user-owned address as default and clears any previous default."""
    _lock_user_address_book(user)

    locked_address = DeliveryAddress.objects.select_for_update().get(pk=address.pk, user=user)
    if not locked_address.is_default:
        DeliveryAddress.objects.filter(user=user, is_default=True).exclude(pk=locked_address.pk).update(is_default=False)
        locked_address.is_default = True
        locked_address.save(update_fields=['is_default', 'updated_at'])
    return locked_address


@transaction.atomic
def delete_delivery_address(user: User, address: DeliveryAddress) -> Optional[DeliveryAddress]:
    """Deletes an owned address and promotes the most recent remaining address if it was default."""
    _lock_user_address_book(user)

    locked_address = DeliveryAddress.objects.select_for_update().get(pk=address.pk, user=user)
    was_default = locked_address.is_default
    locked_address.delete()

    if was_default:
        replacement = (
            DeliveryAddress.objects.filter(user=user)
            .order_by('-updated_at', '-created_at')
            .first()
        )
        if replacement:
            replacement.is_default = True
            replacement.save(update_fields=['is_default', 'updated_at'])
            return replacement
    return None


@transaction.atomic
def save_or_reuse_checkout_address(
    user: User,
    address_data: Dict[str, Any],
) -> Optional[DeliveryAddress]:
    """Saves a manual checkout address without creating duplicates or overwriting existing ones.

    Returns the existing matching address if an exact normalized duplicate is already saved,
    creates a new address if under MAX_SAVED_ADDRESSES_PER_USER, or returns None if the user
    has already reached the saved-address limit.
    """
    _lock_user_address_book(user)

    data = dict(address_data)
    _normalize_label_fields(data)

    existing = find_duplicate_address(user, data)
    if existing is not None:
        return existing

    existing_count = DeliveryAddress.objects.filter(user=user).count()
    if existing_count >= MAX_SAVED_ADDRESSES_PER_USER:
        return None

    should_be_default = existing_count == 0
    return DeliveryAddress.objects.create(
        user=user,
        is_default=should_be_default,
        **data,
    )


import csv
import io
import logging
import os
import re
import uuid
import zipfile
from decimal import Decimal, InvalidOperation
from typing import Dict, Any, List, Tuple, Set, Optional, Union
from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction, models
from django.db.models import F
from django.utils import timezone

from apps.catalogue.models import (
    VehicleMake,
    VehicleModel,
    VehicleVariant,
    PartCategory,
    FuelTypeChoices,
    TransmissionChoices,
)
from apps.marketplace.models import (
    BulkUploadJob,
    BulkUploadRowError,
    BulkUploadImageError,
    BulkUploadTypeChoices,
    BulkUploadStatusChoices,
    BulkUploadDuplicatePolicy,
    BulkUploadImageStatusChoices,
    VehicleListing,
    SparePartListing,
    ListingStatusChoices,
    VehicleListingAvailabilityChoices,
    VehicleConditionChoices,
    PartConditionChoices,
    StockMovementReasonChoices,
)
from apps.marketplace.tax import (
    validate_gst_classification,
    resolve_default_hsn_for_category,
)
from apps.marketplace.services import (
    adjust_stock,
    record_audit_entry,
)
from apps.notifications.services import create_notification
from platform_core.audit.models import AuditLog

logger = logging.getLogger(__name__)


def _bulk_upload_job_link(job_id) -> str:
    return f"/platform?tab=seller_inventory&subtab=bulk_upload&job_id={job_id}"

# Maximum file size allowed for bulk uploads: 15 MB
MAX_BULK_UPLOAD_FILE_SIZE_BYTES = 15 * 1024 * 1024
# Maximum data rows permitted in a single bulk import
MAX_BULK_UPLOAD_DATA_ROWS = 5000


class RowValidationError(Exception):
    """Encapsulates a row-level validation error with machine code and readable message."""

    def __init__(self, field_name: str, error_code: str, message: str):
        super().__init__(message)
        self.field_name = field_name
        self.error_code = error_code
        self.message = message


def sanitize_csv_formula(val: Any) -> Any:
    """Neutralizes formula injection characters (=, +, -, @, \\t, \\r) by prefixing a single quote."""
    if val is None:
        return ""
    str_val = str(val)
    stripped = str_val.lstrip()
    if stripped.startswith(('=', '+', '-', '@', '\t', '\r')):
        return f"'{str_val}"
    return str_val


def normalize_header(header: str) -> str:
    """Normalizes CSV header to lower_snake_case for resilient matching."""
    cleaned = re.sub(r'[^\w\s]', '', str(header or '').strip())
    return re.sub(r'\s+', '_', cleaned).lower()


def resolve_tax_country_from_jurisdiction(jurisdiction: Optional[str]) -> Optional[str]:
    """Derives sovereign tax country from authoritative jurisdiction string for active markets."""
    if not jurisdiction or not isinstance(jurisdiction, str):
        return None
    from platform_core.regional import is_supported_country
    from platform_core.regional.validators import derive_country_from_jurisdiction, normalize_country_code
    clean = jurisdiction.strip().upper()
    country = derive_country_from_jurisdiction(clean)
    if country and is_supported_country(country):
        return country
    norm = normalize_country_code(clean)
    if norm and is_supported_country(norm):
        return norm
    return None


# ---------------------------------------------------------------------------
# Column Aliases
# ---------------------------------------------------------------------------

VEHICLE_COLUMN_ALIASES: Dict[str, str] = {
    'title': 'title',
    'listing_title': 'title',
    'vehicle_title': 'title',
    'name': 'title',
    'heading': 'title',
    'make': 'make',
    'vehicle_make': 'make',
    'car_make': 'make',
    'manufacturer': 'make',
    'model': 'model',
    'vehicle_model': 'model',
    'car_model': 'model',
    'variant': 'variant',
    'trim': 'variant',
    'edition': 'variant',
    'submodel': 'variant',
    'year': 'year',
    'reg_year': 'year',
    'registration_year': 'year',
    'mfg_year': 'year',
    'vin': 'vin',
    'vin_number': 'vin',
    'chassis_number': 'vin',
    'chassis_no': 'vin',
    'registration_number': 'registration_number',
    'registration': 'registration_number',
    'reg': 'registration_number',
    'reg_no': 'registration_number',
    'license_plate': 'registration_number',
    'vrm': 'registration_number',
    'mileage': 'mileage',
    'odometer': 'mileage',
    'miles': 'mileage',
    'km': 'mileage',
    'fuel_type': 'fuel_type',
    'fuel': 'fuel_type',
    'transmission': 'transmission',
    'gearbox': 'transmission',
    'trans': 'transmission',
    'body_type': 'body_type',
    'body': 'body_type',
    'price': 'price',
    'asking_price': 'price',
    'cost': 'price',
    'currency': 'currency',
    'condition': 'condition',
    'description': 'description',
    'primary_image_url': 'primary_image_url',
    'image': 'primary_image_url',
    'primary_image': 'primary_image_url',
    'photo': 'primary_image_url',
    'images': 'images',
    'photos': 'images',
    'location_city': 'location_city',
    'city': 'location_city',
    'location_postcode': 'location_postcode',
    'postcode': 'location_postcode',
    'postal_code': 'location_postcode',
    'zip': 'location_postcode',
}

SPARE_PART_COLUMN_ALIASES: Dict[str, str] = {
    'name': 'name',
    'part_name': 'name',
    'title': 'name',
    'item_name': 'name',
    'brand': 'brand',
    'manufacturer': 'brand',
    'mfr': 'brand',
    'mpn': 'mpn',
    'part_number': 'mpn',
    'part_no': 'mpn',
    'manufacturer_part_number': 'mpn',
    'oem_numbers': 'oem_numbers',
    'oem': 'oem_numbers',
    'oem_no': 'oem_numbers',
    'category': 'category',
    'part_category': 'category',
    'taxonomy': 'category',
    'catalogue_part': 'catalogue_part',
    'price': 'price',
    'retail_price': 'price',
    'unit_price': 'price',
    'selling_price': 'price',
    'compare_at_price': 'compare_at_price',
    'msrp': 'compare_at_price',
    'rrp': 'compare_at_price',
    'list_price': 'compare_at_price',
    'currency': 'currency',
    'stock_quantity': 'stock_quantity',
    'stock': 'stock_quantity',
    'quantity': 'stock_quantity',
    'qty': 'stock_quantity',
    'low_stock_threshold': 'low_stock_threshold',
    'condition': 'condition',
    'hsn_code': 'hsn_code',
    'hsn': 'hsn_code',
    'gst_rate': 'gst_rate',
    'gst': 'gst_rate',
    'description': 'description',
    'primary_image_url': 'primary_image_url',
    'image': 'primary_image_url',
    'images': 'images',
    'compatibility_notes': 'compatibility_notes',
}


class BulkUploadProcessor:
    """Robust, concurrency-safe, transactional processing engine for CSV inventory imports."""

    def __init__(self, job: BulkUploadJob):
        self.job = job
        # In-memory caches to prevent N+1 queries during bulk lookups
        self._makes_cache: Dict[str, VehicleMake] = {}
        self._models_cache: Dict[Tuple[str, str], VehicleModel] = {}
        self._categories_cache: Dict[str, PartCategory] = {}
        # Intra-file duplicate trackers
        self._file_vins: Set[str] = set()
        self._file_registrations: Set[str] = set()
        self._file_parts: Set[Tuple[str, str]] = set()

    def process(self) -> BulkUploadJob:
        """Executes the complete processing lifecycle with row savepoints and atomic metrics."""
        logger.info("Starting processing for BulkUploadJob %s (%s)", self.job.id, self.job.upload_type)

        # 1. Inspect raw file and decode text stream
        try:
            content = self._read_and_validate_file()
        except Exception as exc:
            logger.error("Failed to read file for BulkUploadJob %s: %s", self.job.id, exc)
            self._fail_job(str(exc))
            return self.job

        # 2. Parse CSV rows
        try:
            rows, header_map = self._parse_csv_content(content)
        except Exception as exc:
            logger.error("CSV parse error in BulkUploadJob %s: %s", self.job.id, exc)
            self._fail_job(f"Malformed CSV file format: {exc}")
            return self.job

        total_rows = len(rows)
        if total_rows == 0:
            self._fail_job("The uploaded CSV file contains no data rows.")
            return self.job

        if total_rows > MAX_BULK_UPLOAD_DATA_ROWS:
            self._fail_job(
                f"File contains {total_rows} data rows, which exceeds the maximum limit of {MAX_BULK_UPLOAD_DATA_ROWS} rows."
            )
            return self.job

        # Update total rows on job
        BulkUploadJob.objects.filter(id=self.job.id).update(total_rows=total_rows)
        self.job.total_rows = total_rows

        # 3. Pre-load catalogue reference caches
        self._warm_up_catalogue_caches()

        # 4. Iterate over rows with individual savepoints
        successful_count = 0
        failed_count = 0
        duplicate_count = 0

        for row_index, raw_row in enumerate(rows, start=1):
            normalized_row = {
                header_map[col]: val.strip()
                for col, val in raw_row.items()
                if col in header_map
            }

            # Check if row is completely empty
            if not any(normalized_row.values()):
                # Skip empty row without recording failure
                continue

            try:
                with transaction.atomic():
                    is_duplicate, is_skipped = self._handle_row(row_index, normalized_row)
                    if is_skipped:
                        duplicate_count += 1
                    else:
                        successful_count += 1
            except RowValidationError as val_err:
                self._record_row_error(row_index, val_err, normalized_row)
                failed_count += 1
            except Exception as unhandled_err:
                logger.exception("Unexpected error processing row %s of job %s", row_index, self.job.id)
                self._record_row_error(
                    row_index,
                    RowValidationError(
                        field_name="",
                        error_code="UNEXPECTED_SYSTEM_ERROR",
                        message=f"System error processing row: {unhandled_err}",
                    ),
                    normalized_row,
                )
                failed_count += 1

            # Atomic progress update every 25 rows or at end
            if (row_index % 25 == 0) or (row_index == total_rows):
                BulkUploadJob.objects.filter(id=self.job.id).update(
                    processed_rows=row_index,
                    successful_rows=successful_count,
                    failed_rows=failed_count,
                    duplicate_rows=duplicate_count,
                )

        # 5. Process attached image archive if present
        if self.job.image_archive:
            try:
                img_processor = ZipArchiveImageProcessor(self.job)
                img_processor.process()
            except Exception as img_exc:
                logger.exception("Image archive processing failed for job %s: %s", self.job.id, img_exc)
                BulkUploadJob.objects.filter(id=self.job.id).update(
                    image_status=BulkUploadImageStatusChoices.FAILED,
                )

        # 6. Finalize status and conclude job
        self._conclude_job(successful_count, failed_count, duplicate_count)
        return self.job

    # -----------------------------------------------------------------------
    # File Reading & Validation
    # -----------------------------------------------------------------------

    def _read_and_validate_file(self) -> str:
        """Reads file, validates size, detects binary content and resolves text encoding."""
        if not self.job.file:
            raise ValueError("No uploaded file attached to this BulkUploadJob.")

        # Check size
        file_obj = self.job.file
        try:
            size = file_obj.size
        except Exception:
            size = self.job.file_size_bytes or 0

        if size > MAX_BULK_UPLOAD_FILE_SIZE_BYTES:
            raise ValueError(
                f"File size ({size / (1024 * 1024):.2f} MB) exceeds maximum allowed limit of 15 MB."
            )

        file_obj.seek(0)
        raw_bytes = file_obj.read()

        # Reject binary files masquerading as CSV
        if b'\x00' in raw_bytes[:4096]:
            raise ValueError("Uploaded file contains binary data or is not a valid text-based CSV file.")

        # Decode encoding (UTF-8 with BOM removal, or Latin-1 fallback)
        try:
            text = raw_bytes.decode('utf-8-sig')
        except UnicodeDecodeError:
            try:
                text = raw_bytes.decode('latin-1')
            except Exception as dec_err:
                raise ValueError(f"Unable to decode CSV text with UTF-8 or Latin-1: {dec_err}")

        return text

    def _parse_csv_content(self, text: str) -> Tuple[List[Dict[str, str]], Dict[str, str]]:
        """Parses CSV text, normalizes headers, and validates mandatory columns."""
        # Sniff delimiter safely
        sample = text[:4096]
        delimiter = ','
        try:
            sniffer = csv.Sniffer()
            dialect = sniffer.sniff(sample, delimiters=',;\t')
            delimiter = dialect.delimiter
        except Exception:
            delimiter = ','

        reader = csv.reader(io.StringIO(text), delimiter=delimiter)
        try:
            raw_headers = next(reader)
        except StopIteration:
            return [], {}

        # Build alias map
        alias_dict = (
            VEHICLE_COLUMN_ALIASES
            if self.job.upload_type == BulkUploadTypeChoices.VEHICLES
            else SPARE_PART_COLUMN_ALIASES
        )

        header_map: Dict[str, str] = {}
        for raw_h in raw_headers:
            clean_h = normalize_header(raw_h)
            mapped = alias_dict.get(clean_h)
            if mapped:
                header_map[raw_h] = mapped

        # Verify mandatory columns
        if self.job.upload_type == BulkUploadTypeChoices.VEHICLES:
            required = {'make', 'model', 'year', 'price'}
        else:
            required = {'name', 'brand', 'mpn', 'category', 'price'}

        mapped_fields = set(header_map.values())
        missing = required - mapped_fields
        if missing:
            missing_str = ", ".join(sorted(missing))
            raise ValueError(f"Missing mandatory CSV column(s): {missing_str}.")

        # Collect data rows
        rows: List[Dict[str, str]] = []
        for row_vals in reader:
            if not row_vals or not any(row_vals):
                continue
            row_dict = {}
            for col_idx, raw_h in enumerate(raw_headers):
                if col_idx < len(row_vals):
                    row_dict[raw_h] = row_vals[col_idx]
                else:
                    row_dict[raw_h] = ""
            rows.append(row_dict)

        return rows, header_map

    # -----------------------------------------------------------------------
    # Catalogue Caches
    # -----------------------------------------------------------------------

    def _warm_up_catalogue_caches(self):
        """Pre-loads vehicle makes, models, and categories into memory for $O(1)$ lookups."""
        if self.job.upload_type == BulkUploadTypeChoices.VEHICLES:
            for make in VehicleMake.objects.filter(is_active=True):
                self._makes_cache[make.name.strip().lower()] = make
            for model in VehicleModel.objects.filter(is_active=True).select_related('make'):
                key = (model.make.name.strip().lower(), model.name.strip().lower())
                self._models_cache[key] = model
        else:
            for cat in PartCategory.objects.filter(is_active=True):
                self._categories_cache[cat.name.strip().lower()] = cat
                self._categories_cache[cat.slug.strip().lower()] = cat

    # -----------------------------------------------------------------------
    # Row Processing Dispatch
    # -----------------------------------------------------------------------

    def _handle_row(self, row_idx: int, row: Dict[str, str]) -> Tuple[bool, bool]:
        """Validates and creates one inventory listing. Returns (is_duplicate, is_skipped)."""
        if self.job.upload_type == BulkUploadTypeChoices.VEHICLES:
            return self._process_vehicle_row(row_idx, row)
        else:
            return self._process_spare_part_row(row_idx, row)

    # -----------------------------------------------------------------------
    # Vehicle Row Execution
    # -----------------------------------------------------------------------

    def _resolve_job_organisation(self):
        org = self.job.organisation
        if not org and self.job.seller:
            membership = getattr(self.job.seller, 'organisation_memberships', None)
            if membership:
                active_mem = (
                    membership.filter(is_active=True)
                    .select_related('organisation')
                    .order_by('-created_at')
                    .first()
                )
                if active_mem:
                    org = active_mem.organisation
        return org

    def _process_vehicle_row(self, row_idx: int, row: Dict[str, str]) -> Tuple[bool, bool]:
        from platform_core.regional import get_supported_currencies, resolve_organisation_currency
        from apps.marketplace.payments.currency_registry import get_currency_symbol

        org = self._resolve_job_organisation()
        expected_currency = resolve_organisation_currency(org)
        supported_currencies = get_supported_currencies()
        row_currency = row.get('currency', '').strip().upper()
        curr_sym = get_currency_symbol(expected_currency) if expected_currency else (
            get_currency_symbol(row_currency) if row_currency in supported_currencies else ''
        )
        # 1. Make
        raw_make = row.get('make', '').strip()
        if not raw_make:
            raise RowValidationError('make', 'MISSING_MAKE', "Vehicle make is required.")
        make_obj = self._makes_cache.get(raw_make.lower())
        if not make_obj:
            make_obj = VehicleMake.objects.filter(name__iexact=raw_make, is_active=True).first()
            if not make_obj:
                raise RowValidationError(
                    'make',
                    'INVALID_MAKE',
                    f"Vehicle make '{raw_make}' was not found in the platform catalogue.",
                )
            self._makes_cache[raw_make.lower()] = make_obj

        # 2. Model
        raw_model = row.get('model', '').strip()
        if not raw_model:
            raise RowValidationError('model', 'MISSING_MODEL', "Vehicle model is required.")
        model_key = (make_obj.name.strip().lower(), raw_model.lower())
        model_obj = self._models_cache.get(model_key)
        if not model_obj:
            model_obj = VehicleModel.objects.filter(make=make_obj, name__iexact=raw_model, is_active=True).first()
            if not model_obj:
                raise RowValidationError(
                    'model',
                    'INVALID_MODEL',
                    f"Vehicle model '{raw_model}' does not belong to make '{make_obj.name}'.",
                )
            self._models_cache[model_key] = model_obj

        # 3. Variant (Optional)
        raw_variant = row.get('variant', '').strip()
        variant_obj = None
        if raw_variant:
            variant_obj = VehicleVariant.objects.filter(
                model=model_obj, name__iexact=raw_variant, is_active=True
            ).first()

        # 4. Year
        raw_year = row.get('year', '').strip()
        try:
            year_val = int(raw_year)
            if year_val < 1900 or year_val > 2050:
                raise ValueError()
        except Exception:
            raise RowValidationError(
                'year',
                'INVALID_YEAR',
                f"Manufacturing year '{raw_year}' is invalid. Must be between 1900 and 2050.",
            )

        # 5. Price
        raw_price = row.get('price', '').strip()
        try:
            price_val = Decimal(raw_price)
            if price_val <= Decimal('0.00'):
                raise ValueError()
        except Exception:
            raise RowValidationError(
                'price',
                'INVALID_PRICE',
                f"Asking price '{raw_price}' must be a positive decimal greater than {curr_sym}0.00.",
            )

        # 5b. Currency (authoritative from org, or required explicit active market currency when no org country exists)
        if expected_currency:
            if row_currency and row_currency not in supported_currencies:
                raise RowValidationError(
                    'currency',
                    'UNSUPPORTED_CURRENCY',
                    f"Unsupported currency '{row_currency}'. Supported currencies are {', '.join(supported_currencies)}.",
                )
            if row_currency and row_currency != expected_currency:
                raise RowValidationError(
                    'currency',
                    'CURRENCY_MISMATCH',
                    f"Currency '{row_currency}' does not match dealership organisation currency '{expected_currency}'.",
                )
            resolved_currency = expected_currency
        else:
            if not row_currency:
                raise RowValidationError(
                    'currency',
                    'MISSING_CURRENCY',
                    "Currency is required when the seller organisation has no resolved country.",
                )
            if row_currency not in supported_currencies:
                raise RowValidationError(
                    'currency',
                    'UNSUPPORTED_CURRENCY',
                    f"Unsupported currency '{row_currency}'. Supported currencies are {', '.join(supported_currencies)}.",
                )
            resolved_currency = row_currency

        # 6. Mileage
        raw_mileage = row.get('mileage', '').strip()
        mileage_val = 0
        if raw_mileage:
            try:
                mileage_val = int(raw_mileage)
                if mileage_val < 0:
                    raise ValueError()
            except Exception:
                raise RowValidationError('mileage', 'INVALID_MILEAGE', "Mileage cannot be negative.")

        # 7. Fuel Type
        raw_fuel = row.get('fuel_type', '').strip().upper()
        fuel_val = FuelTypeChoices.PETROL
        if raw_fuel:
            fuel_map = {
                'PETROL': FuelTypeChoices.PETROL,
                'DIESEL': FuelTypeChoices.DIESEL,
                'HYBRID': FuelTypeChoices.HYBRID,
                'EV': FuelTypeChoices.EV,
                'ELECTRIC': FuelTypeChoices.EV,
            }
            if raw_fuel not in fuel_map:
                raise RowValidationError(
                    'fuel_type',
                    'INVALID_FUEL_TYPE',
                    f"Unsupported fuel type '{row.get('fuel_type')}'. Supported: PETROL, DIESEL, HYBRID, EV.",
                )
            fuel_val = fuel_map[raw_fuel]

        # 8. Transmission
        raw_trans = row.get('transmission', '').strip().upper()
        trans_val = TransmissionChoices.AUTOMATIC
        if raw_trans:
            trans_map = {
                'AUTOMATIC': TransmissionChoices.AUTOMATIC,
                'AUTO': TransmissionChoices.AUTOMATIC,
                'MANUAL': TransmissionChoices.MANUAL,
                'DUAL_CLUTCH': TransmissionChoices.DUAL_CLUTCH,
                'DCT': TransmissionChoices.DUAL_CLUTCH,
                'DSG': TransmissionChoices.DUAL_CLUTCH,
            }
            if raw_trans not in trans_map:
                raise RowValidationError(
                    'transmission',
                    'INVALID_TRANSMISSION',
                    f"Unsupported transmission '{row.get('transmission')}'. Supported: AUTOMATIC, MANUAL, DUAL_CLUTCH.",
                )
            trans_val = trans_map[raw_trans]

        # 9. Condition
        raw_cond = row.get('condition', '').strip().upper()
        cond_val = VehicleConditionChoices.VERY_GOOD
        if raw_cond:
            valid_conds = {c.value for c in VehicleConditionChoices}
            if raw_cond not in valid_conds:
                raise RowValidationError(
                    'condition',
                    'INVALID_CONDITION',
                    f"Invalid vehicle condition '{row.get('condition')}'. Supported: {', '.join(sorted(valid_conds))}.",
                )
            cond_val = raw_cond

        # 10. VIN and Registration Checks (Duplicate Detection)
        vin = row.get('vin', '').strip().upper()
        reg_no = row.get('registration_number', '').strip().upper()

        if vin:
            # Intra-file duplicate
            if vin in self._file_vins:
                if self.job.duplicate_policy == BulkUploadDuplicatePolicy.SKIP:
                    return True, True
                raise RowValidationError('vin', 'DUPLICATE_VIN_IN_FILE', f"Duplicate VIN '{vin}' found within file.")
            # DB duplicate
            if VehicleListing.objects.filter(vin__iexact=vin, is_active=True).exists():
                if self.job.duplicate_policy == BulkUploadDuplicatePolicy.SKIP:
                    return True, True
                raise RowValidationError(
                    'vin',
                    'DUPLICATE_VIN_DATABASE',
                    f"An active vehicle listing with VIN '{vin}' already exists on the platform.",
                )
            self._file_vins.add(vin)

        if reg_no:
            # Intra-file duplicate
            if reg_no in self._file_registrations:
                if self.job.duplicate_policy == BulkUploadDuplicatePolicy.SKIP:
                    return True, True
                raise RowValidationError(
                    'registration_number',
                    'DUPLICATE_REGISTRATION_IN_FILE',
                    f"Duplicate registration '{reg_no}' found within file.",
                )
            # DB duplicate
            if VehicleListing.objects.filter(registration_number__iexact=reg_no, is_active=True).exists():
                if self.job.duplicate_policy == BulkUploadDuplicatePolicy.SKIP:
                    return True, True
                raise RowValidationError(
                    'registration_number',
                    'DUPLICATE_REGISTRATION_DATABASE',
                    f"An active vehicle listing with registration '{reg_no}' already exists.",
                )
            self._file_registrations.add(reg_no)

        # 11. Title
        title = row.get('title', '').strip()
        if not title:
            variant_str = f" {variant_obj.name}" if variant_obj else ""
            title = f"{year_val} {make_obj.name} {model_obj.name}{variant_str}"

        # 12. Create VehicleListing in PENDING_APPROVAL
        primary_img = row.get('primary_image_url', '').strip()
        VehicleListing.objects.create(
            seller=self.job.seller,
            organisation=org or self.job.organisation,
            title=title[:255],
            make=make_obj,
            model=model_obj,
            variant=variant_obj,
            year=year_val,
            registration_number=reg_no[:20],
            vin=vin[:50],
            mileage=mileage_val,
            fuel_type=fuel_val,
            transmission=trans_val,
            body_type=row.get('body_type', '').strip()[:50],
            price=price_val,
            currency=resolved_currency,
            condition=cond_val,
            description=row.get('description', '').strip(),
            primary_image_url=primary_img,
            images=[primary_img] if primary_img else [],
            location_city=row.get('location_city', '').strip()[:100],
            location_postcode=row.get('location_postcode', '').strip()[:20],
            status=ListingStatusChoices.PENDING_APPROVAL,
            is_active=True,
            availability_status=VehicleListingAvailabilityChoices.AVAILABLE,
            submitted_at=timezone.now(),
        )

        return False, False

    # -----------------------------------------------------------------------
    # Spare Part Row Execution
    # -----------------------------------------------------------------------

    def _process_spare_part_row(self, row_idx: int, row: Dict[str, str]) -> Tuple[bool, bool]:
        from platform_core.regional import resolve_organisation_currency
        from apps.marketplace.payments.currency_registry import get_currency_symbol

        # Resolve authoritative tax jurisdiction from dealership organisation
        org = self._resolve_job_organisation()

        org_jurisdiction = getattr(org, 'jurisdiction', None) if org else None
        if not org_jurisdiction or not str(org_jurisdiction).strip():
            raise RowValidationError(
                'organisation',
                'MISSING_JURISDICTION',
                "Dealership organisation must have a configured legal jurisdiction to determine tax routing.",
            )

        tax_country = resolve_tax_country_from_jurisdiction(org_jurisdiction)
        if not tax_country:
            raise RowValidationError(
                'organisation',
                'UNSUPPORTED_JURISDICTION',
                f"Dealership jurisdiction '{org_jurisdiction}' is not supported for tax routing. Supported jurisdictions: UK (GB-ENG, GB) or India (IN-*, IN).",
            )
        name = row.get('name', '').strip()
        if not name:
            raise RowValidationError('name', 'MISSING_NAME', "Part name is required.")

        brand = row.get('brand', '').strip()
        if not brand:
            raise RowValidationError('brand', 'MISSING_BRAND', "Manufacturer/Brand is required.")

        mpn = row.get('mpn', '').strip()
        if not mpn:
            raise RowValidationError('mpn', 'MISSING_MPN', "Manufacturer Part Number (MPN) is required.")

        # Duplicate check (brand + MPN)
        part_key = (brand.lower(), mpn.lower())
        if part_key in self._file_parts:
            if self.job.duplicate_policy == BulkUploadDuplicatePolicy.SKIP:
                return True, True
            raise RowValidationError(
                'mpn',
                'DUPLICATE_MPN_IN_FILE',
                f"Duplicate part with brand '{brand}' and MPN '{mpn}' found within file.",
            )

        # Check existing inventory
        filter_kwargs: Dict[str, Any] = {
            'brand__iexact': brand,
            'mpn__iexact': mpn,
            'is_active': True,
        }
        if self.job.organisation_id:
            filter_kwargs['organisation_id'] = self.job.organisation_id
        elif self.job.seller_id:
            filter_kwargs['seller_id'] = self.job.seller_id

        if SparePartListing.objects.filter(**filter_kwargs).exists():
            if self.job.duplicate_policy == BulkUploadDuplicatePolicy.SKIP:
                return True, True
            raise RowValidationError(
                'mpn',
                'DUPLICATE_MPN_DATABASE',
                f"Spare part '{brand} {mpn}' already exists in your active inventory.",
            )
        self._file_parts.add(part_key)

        # Category
        raw_cat = row.get('category', '').strip()
        if not raw_cat:
            raise RowValidationError('category', 'MISSING_CATEGORY', "Part taxonomy category is required.")

        cat_obj = self._categories_cache.get(raw_cat.lower())
        if not cat_obj:
            cat_obj = PartCategory.objects.filter(
                models.Q(name__iexact=raw_cat) | models.Q(slug__iexact=raw_cat),
                is_active=True,
            ).first()
            if not cat_obj:
                raise RowValidationError(
                    'category',
                    'INVALID_CATEGORY',
                    f"Taxonomy category '{raw_cat}' was not found in the platform catalogue.",
                )
            self._categories_cache[raw_cat.lower()] = cat_obj

        # Price
        raw_price = row.get('price', '').strip()
        try:
            price_val = Decimal(raw_price)
            if price_val <= Decimal('0.00'):
                raise ValueError()
        except Exception:
            from platform_core.regional import get_default_currency_for_country
            tax_curr = get_default_currency_for_country(tax_country) if tax_country else ''
            curr_sym = get_currency_symbol(tax_curr) if tax_curr else ''
            raise RowValidationError('price', 'INVALID_PRICE', f"Price '{raw_price}' must be greater than {curr_sym}0.00.")

        # Compare-at price
        raw_compare = row.get('compare_at_price', '').strip()
        compare_val = None
        if raw_compare:
            try:
                compare_val = Decimal(raw_compare)
                if compare_val <= price_val:
                    raise RowValidationError(
                        'compare_at_price',
                        'INVALID_COMPARE_AT_PRICE',
                        "Compare-at price must be strictly greater than retail price.",
                    )
            except RowValidationError:
                raise
            except Exception:
                raise RowValidationError('compare_at_price', 'INVALID_COMPARE_AT_PRICE', "Invalid compare-at price.")

        # Stock quantity
        raw_stock = row.get('stock_quantity', '').strip()
        stock_val = 1
        if raw_stock:
            try:
                stock_val = int(raw_stock)
                if stock_val < 0:
                    raise ValueError()
            except Exception:
                raise RowValidationError('stock_quantity', 'INVALID_STOCK', "Stock quantity cannot be negative.")

        # Condition
        raw_cond = row.get('condition', '').strip().upper()
        cond_val = PartConditionChoices.NEW
        if raw_cond:
            valid_part_conds = {c.value for c in PartConditionChoices}
            if raw_cond not in valid_part_conds:
                raise RowValidationError(
                    'condition',
                    'INVALID_CONDITION',
                    f"Unsupported part condition '{row.get('condition')}'. Supported: {', '.join(sorted(valid_part_conds))}.",
                )
            cond_val = raw_cond

        # Sovereign Tax Routing (UK/EU VAT, Indian GST, or other active regional scheme)
        raw_hsn = row.get('hsn_code', '').strip()
        raw_gst = row.get('gst_rate', '').strip()

        from platform_core.regional import get_global_country_config, TaxScheme
        tax_spec = get_global_country_config(tax_country)
        tax_scheme = tax_spec.tax_config.tax_scheme if tax_spec else None

        if tax_scheme == TaxScheme.VAT:
            # Sovereign VAT: derive product classification via statutory schedules, no Indian HSN code
            from platform_core.tax.registry.uk_vat_schedules import resolve_uk_vat_classification

            hsn_code = ""
            if raw_gst:
                try:
                    gst_rate = Decimal(raw_gst)
                    if gst_rate < Decimal('0.00') or gst_rate > Decimal('100.00'):
                        raise ValueError()
                except Exception:
                    raise RowValidationError('gst_rate', 'INVALID_VAT_RATE', f"Invalid VAT rate percentage '{raw_gst}'.")
            else:
                if tax_country == 'GB':
                    gst_rate, _, _, _, _ = resolve_uk_vat_classification(
                        item_type='PART',
                        description=name,
                    )
                else:
                    gst_rate = Decimal(str(tax_spec.tax_config.default_standard_rate or Decimal('0.00')))
            # Statutory tax authority verification is kept distinct from application default rate classification
            is_tax_verified = False

        elif tax_scheme == TaxScheme.GST and tax_country == 'IN':
            # Sovereign Indian GST: HSN code & statutory CBIC rate validation
            if raw_hsn and raw_gst:
                try:
                    gst_dec = Decimal(raw_gst)
                except Exception:
                    raise RowValidationError('gst_rate', 'INVALID_GST_RATE', f"Invalid GST rate percentage '{raw_gst}'.")
                is_valid, err_msg, is_verified = validate_gst_classification(raw_hsn, gst_dec)
                if not is_valid:
                    raise RowValidationError('gst_rate', 'INVALID_GST_CLASSIFICATION', err_msg or "Invalid GST rate for HSN.")
                hsn_code = raw_hsn
                gst_rate = gst_dec
                is_tax_verified = is_verified
            elif raw_hsn and not raw_gst:
                # Auto-lookup rate from official schedule
                from apps.marketplace.tax import get_official_hsn_entry
                entry = get_official_hsn_entry(raw_hsn)
                if entry:
                    hsn_code = raw_hsn
                    gst_rate = entry['standard_rate']
                    is_tax_verified = entry['is_verified']
                else:
                    hsn_code = raw_hsn
                    gst_rate = Decimal("18.00")
                    is_tax_verified = False
            else:
                # Auto-resolve default HSN & rate
                hsn_code, gst_rate = resolve_default_hsn_for_category(cat_obj.name, name)
                is_tax_verified = True
        elif tax_spec:
            hsn_code = ""
            if raw_gst:
                try:
                    gst_rate = Decimal(raw_gst)
                    if gst_rate < Decimal('0.00') or gst_rate > Decimal('100.00'):
                        raise ValueError()
                except Exception:
                    raise RowValidationError('gst_rate', 'INVALID_TAX_RATE', f"Invalid tax rate percentage '{raw_gst}'.")
            else:
                gst_rate = Decimal(str(tax_spec.tax_config.default_standard_rate or Decimal('0.00')))
            is_tax_verified = False
        else:
            raise RowValidationError(
                'organisation',
                'UNSUPPORTED_JURISDICTION',
                f"Unsupported sovereign tax country '{tax_country}'.",
            )

        # Parse OEM list
        raw_oem = row.get('oem_numbers', '').strip()
        oem_list = [s.strip() for s in raw_oem.split(',') if s.strip()] if raw_oem else []

        # Currency resolution
        from platform_core.regional import get_supported_currencies
        supported_currencies = get_supported_currencies()
        row_currency = row.get('currency', '').strip().upper()
        expected_currency = resolve_organisation_currency(org)
        if row_currency:
            if row_currency not in supported_currencies:
                raise RowValidationError(
                    'currency',
                    'UNSUPPORTED_CURRENCY',
                    f"Unsupported currency '{row_currency}'. Supported currencies are {', '.join(supported_currencies)}.",
                )
            if expected_currency and row_currency != expected_currency:
                raise RowValidationError(
                    'currency',
                    'CURRENCY_MISMATCH',
                    f"Currency '{row_currency}' does not match dealership organisation currency '{expected_currency}'.",
                )
        currency_val = row_currency or expected_currency
        if not currency_val:
            raise RowValidationError(
                'currency',
                'MISSING_CURRENCY',
                "Currency could not be resolved for this dealership organisation.",
            )

        # Create Part Listing with initial stock 0
        primary_img = row.get('primary_image_url', '').strip()
        listing = SparePartListing.objects.create(
            seller=self.job.seller,
            organisation=org or self.job.organisation,
            name=name[:255],
            brand=brand[:100],
            mpn=mpn[:100],
            oem_numbers=oem_list,
            category=cat_obj,
            description=row.get('description', '').strip(),
            price=price_val,
            compare_at_price=compare_val,
            currency=currency_val,
            stock_quantity=0,
            condition=cond_val,
            hsn_code=hsn_code,
            gst_rate=gst_rate,
            is_tax_verified=is_tax_verified,
            primary_image_url=primary_img,
            images=[primary_img] if primary_img else [],
            compatibility_notes=row.get('compatibility_notes', '').strip(),
            status=ListingStatusChoices.PENDING_APPROVAL,
            is_active=True,
            submitted_at=timezone.now(),
        )

        # Initial stock allocation through stock ledger
        if stock_val > 0:
            adjust_stock(
                listing=listing,
                delta=stock_val,
                reason=StockMovementReasonChoices.INITIAL,
                actor=self.job.seller,
                note=f"Initial stock allocation via bulk upload job {self.job.id}",
            )

        return False, False

    # -----------------------------------------------------------------------
    # Error Recording & Completion
    # -----------------------------------------------------------------------

    def _record_row_error(self, row_idx: int, err: RowValidationError, raw_row: Dict[str, str]):
        """Records an error row with formula-sanitized raw data."""
        sanitized_data = {k: sanitize_csv_formula(v) for k, v in raw_row.items()}
        BulkUploadRowError.objects.update_or_create(
            job=self.job,
            row_number=row_idx,
            defaults={
                'field_name': err.field_name,
                'error_code': err.error_code,
                'error_message': err.message,
                'raw_data': sanitized_data,
                'is_resolved': False,
            },
        )

    def _fail_job(self, summary: str):
        """Marks the job as fatally failed and logs audit entry."""
        BulkUploadJob.objects.filter(id=self.job.id).update(
            status=BulkUploadStatusChoices.FAILED,
            error_summary=summary,
            completed_at=timezone.now(),
        )
        self.job.refresh_from_db()
        self._record_audit_and_notification("FAILED")

    def _conclude_job(self, successful: int, failed: int, duplicates: int):
        """Concludes the job, updates final status, writes audit entry and sends notification."""
        if failed > 0 and successful > 0:
            final_status = BulkUploadStatusChoices.PARTIALLY_FAILED
        elif failed > 0 and successful == 0:
            final_status = BulkUploadStatusChoices.FAILED
        else:
            final_status = BulkUploadStatusChoices.COMPLETED

        BulkUploadJob.objects.filter(id=self.job.id).update(
            status=final_status,
            successful_rows=successful,
            failed_rows=failed,
            duplicate_rows=duplicates,
            completed_at=timezone.now(),
        )
        self.job.refresh_from_db()
        self._record_audit_and_notification(final_status)

    def _record_audit_and_notification(self, final_status: str):
        """Writes audit entry and dispatches notification to seller."""
        if final_status == BulkUploadStatusChoices.COMPLETED:
            event_type = "marketplace.bulk_upload.completed"
            title = f"Bulk Upload Completed ({self.job.successful_rows}/{self.job.total_rows} items)"
            msg = (
                f"Your {self.job.get_upload_type_display()} import completed successfully. "
                f"Imported: {self.job.successful_rows}, Skipped duplicates: {self.job.duplicate_rows}."
            )
        elif final_status == BulkUploadStatusChoices.PARTIALLY_FAILED:
            event_type = "marketplace.bulk_upload.partial"
            title = (
                f"Bulk Upload Partially Completed "
                f"({self.job.successful_rows} imported, {self.job.failed_rows} failed)"
            )
            msg = (
                f"Your {self.job.get_upload_type_display()} import partially completed. "
                f"Successfully imported: {self.job.successful_rows}, "
                f"Failed: {self.job.failed_rows}, "
                f"Skipped duplicates: {self.job.duplicate_rows}."
            )
        else:
            event_type = "marketplace.bulk_upload.failed"
            title = f"Bulk Upload Failed ({self.job.get_upload_type_display()})"
            error_note = (self.job.error_summary or "").strip()
            msg = (
                f"Your {self.job.get_upload_type_display()} import failed"
                + (f": {error_note}" if error_note else (
                    f" ({self.job.failed_rows} row errors, 0 items imported)."
                ))
            )

        audit_entry = record_audit_entry(
            event_type=event_type,
            action="bulk_upload:process",
            resource_type="BulkUploadJob",
            resource_id=str(self.job.id),
            actor_id=getattr(self.job.seller, 'id', None),
            operating_org_id=self.job.organisation_id,
            status=AuditLog.STATUS_ALLOWED,
            metadata={
                "job_id": str(self.job.id),
                "upload_type": self.job.upload_type,
                "status": final_status,
                "outcome": (
                    "SUCCESS" if final_status == BulkUploadStatusChoices.COMPLETED
                    else ("PARTIAL" if final_status == BulkUploadStatusChoices.PARTIALLY_FAILED else "FAILED")
                ),
                "total_rows": self.job.total_rows,
                "successful_rows": self.job.successful_rows,
                "failed_rows": self.job.failed_rows,
                "duplicate_rows": self.job.duplicate_rows,
            },
        )

        if self.job.seller and getattr(self.job.seller, "is_active", False):
            try:
                create_notification(
                    recipient=self.job.seller,
                    audit_entry=audit_entry,
                    title=title,
                    message=msg,
                    link=_bulk_upload_job_link(self.job.id),
                    resource_type="BulkUploadJob",
                    resource_id=str(self.job.id),
                    event_type=event_type,
                )
            except Exception as notif_err:
                logger.warning("Could not dispatch notification for job %s: %s", self.job.id, notif_err)


    def retry_failed_rows(self) -> BulkUploadJob:
        """Retries only unresolved failed rows for this job without touching successful listings."""
        unresolved_errors = list(self.job.row_errors.filter(is_resolved=False).order_by('row_number'))
        if not unresolved_errors:
            return self.job

        self._warm_up_catalogue_caches()
        resolved_count = 0

        for err_record in unresolved_errors:
            raw_row = err_record.raw_data or {}
            cleaned_row = {
                k: (
                    v[1:]
                    if isinstance(v, str) and v.startswith("'") and v[1:].startswith(('=', '+', '-', '@', '\t', '\r'))
                    else v
                )
                for k, v in raw_row.items()
            }

            try:
                with transaction.atomic():
                    self._handle_row(err_record.row_number, cleaned_row)
                err_record.is_resolved = True
                err_record.save(update_fields=['is_resolved', 'updated_at'])
                resolved_count += 1
            except RowValidationError as val_err:
                err_record.error_code = val_err.error_code
                err_record.error_message = val_err.message
                err_record.field_name = val_err.field_name
                err_record.save(update_fields=['error_code', 'error_message', 'field_name', 'updated_at'])
            except Exception as exc:
                err_record.error_message = f"Retry error: {exc}"
                err_record.save(update_fields=['error_message', 'updated_at'])

        if resolved_count > 0:
            BulkUploadJob.objects.filter(id=self.job.id).update(
                successful_rows=F('successful_rows') + resolved_count,
                failed_rows=F('failed_rows') - resolved_count,
            )
            self.job.refresh_from_db()

        remaining_unresolved = self.job.row_errors.filter(is_resolved=False).count()
        if remaining_unresolved == 0:
            final_status = BulkUploadStatusChoices.COMPLETED
        else:
            final_status = BulkUploadStatusChoices.PARTIALLY_FAILED

        BulkUploadJob.objects.filter(id=self.job.id).update(
            status=final_status,
            completed_at=timezone.now(),
        )
        self.job.refresh_from_db()
        self._record_audit_and_notification(final_status)
        return self.job


def generate_csv_template(upload_type: str, country_code: Optional[str] = None) -> str:
    """Generates a downloadable CSV sample template tailored to the organisation's market (GB or IN).

    When no country is provided, outputs the canonical header row without fabricating INR/GBP sample defaults.
    """
    from platform_core.regional.validators import normalize_country_code

    resolved_country = normalize_country_code(country_code) if country_code else None
    if resolved_country not in ('IN', 'GB'):
        resolved_country = None

    output = io.StringIO()
    writer = csv.writer(output)
    clean_type = str(upload_type or '').strip().upper()

    if clean_type in ('VEHICLES', 'VEHICLE'):
        headers = [
            'make', 'model', 'variant', 'year', 'price', 'currency', 'fuel_type',
            'transmission', 'mileage', 'condition', 'vin', 'registration_number',
            'body_type', 'location_city', 'location_postcode', 'description', 'primary_image_url'
        ]
        if resolved_country == 'IN':
            sample_rows = [
                [
                    'BMW', '3 Series', '320d M Sport', '2022', '4250000.00', 'INR', 'DIESEL',
                    'AUTOMATIC', '32000', 'VERY_GOOD', 'WBA3X11000K123456', 'MH02AB1234',
                    'Saloon', 'Mumbai', '400001', 'Full service history, 1 owner, excellent condition.',
                    'https://images.unsplash.com/photo-1555215695-3004980ad54e'
                ],
                [
                    'Audi', 'A4', '2.0 TDI S Line', '2021', '3650000.00', 'INR', 'DIESEL',
                    'AUTOMATIC', '45000', 'GOOD', 'WAUZZZF40MA123456', 'DL01CD5678',
                    'Saloon', 'Delhi', '110001', 'Well maintained dealership stock, verified service record.',
                    'https://images.unsplash.com/photo-1603584173870-7f23fdae1b7a'
                ]
            ]
        elif resolved_country == 'GB':
            sample_rows = [
                [
                    'BMW', '3 Series', '320d M Sport', '2022', '23500.00', 'GBP', 'DIESEL',
                    'AUTOMATIC', '32000', 'VERY_GOOD', 'WBA3X11000K123456', 'AB22CDE',
                    'Saloon', 'London', 'SW1A 1AA', 'Full service history, 1 owner, excellent condition.',
                    'https://images.unsplash.com/photo-1555215695-3004980ad54e'
                ],
                [
                    'Audi', 'A4', '2.0 TDI S Line', '2021', '21000.00', 'GBP', 'DIESEL',
                    'AUTOMATIC', '45000', 'GOOD', 'WAUZZZF40MA123456', 'EF21GHI',
                    'Saloon', 'Manchester', 'M1 1AA', 'Well maintained company car, motorway miles.',
                    'https://images.unsplash.com/photo-1603584173870-7f23fdae1b7a'
                ]
            ]
        else:
            sample_rows = []
    else:
        headers = [
            'name', 'brand', 'mpn', 'oem_numbers', 'category', 'price',
            'compare_at_price', 'currency', 'stock_quantity', 'condition',
            'hsn_code', 'gst_rate', 'description', 'primary_image_url', 'compatibility_notes'
        ]
        if resolved_country == 'IN':
            sample_rows = [
                [
                    'Front Ceramic Brake Pad Set', 'Brembo', 'P85020', '1K0698151, 1K0698151E',
                    'Braking Systems', '3500.00', '4200.00', 'INR', '20', 'NEW',
                    '8708', '28.00', 'Premium low-metallic front brake pad set.',
                    'https://images.unsplash.com/photo-1486006920555-c77dce18193b',
                    'Fits VW Golf MK7, Audi A3 8V, Seat Leon 5F'
                ],
                [
                    'Oil Filter Element', 'Bosch', 'F026407008', '03L115562',
                    'Filters', '899.00', '1150.00', 'INR', '50', 'NEW',
                    '8421', '18.00', 'High efficiency engine oil filter element with O-ring seal.',
                    '', 'Fits 2.0 TDI engines'
                ]
            ]
        elif resolved_country == 'GB':
            sample_rows = [
                [
                    'Front Ceramic Brake Pad Set', 'Brembo', 'P85020', '1K0698151, 1K0698151E',
                    'Braking Systems', '42.50', '55.00', 'GBP', '20', 'NEW',
                    '', '20.00', 'Premium low-metallic front brake pad set (standard 20% UK VAT).',
                    'https://images.unsplash.com/photo-1486006920555-c77dce18193b',
                    'Fits VW Golf MK7, Audi A3 8V, Seat Leon 5F'
                ],
                [
                    'Oil Filter Element', 'Bosch', 'F026407008', '03L115562',
                    'Filters', '8.99', '12.50', 'GBP', '50', 'NEW',
                    '', '20.00', 'High efficiency engine oil filter element with O-ring seal (standard 20% UK VAT).',
                    '', 'Fits 2.0 TDI engines'
                ]
            ]
        else:
            sample_rows = []

    writer.writerow(headers)
    for row in sample_rows:
        writer.writerow(row)
    return output.getvalue()


def generate_error_csv(job: BulkUploadJob) -> str:
    """Generates an export CSV file containing only failed rows with error descriptions.

    All cell values are sanitized against formula injection.
    """
    errors = job.row_errors.all().order_by('row_number')
    output = io.StringIO()
    writer = csv.writer(output)

    all_raw_cols: List[str] = []
    for err in errors:
        for k in err.raw_data.keys():
            if k not in all_raw_cols:
                all_raw_cols.append(k)

    headers = ['row_number', 'error_field', 'error_code', 'error_message'] + all_raw_cols
    writer.writerow([sanitize_csv_formula(h) for h in headers])

    for err in errors:
        row = [
            err.row_number,
            sanitize_csv_formula(err.field_name),
            sanitize_csv_formula(err.error_code),
            sanitize_csv_formula(err.error_message),
        ]
        for col in all_raw_cols:
            val = err.raw_data.get(col, '')
            row.append(sanitize_csv_formula(val))
        writer.writerow(row)

    return output.getvalue()


# =============================================================================
# ZIP IMAGE ARCHIVE PROCESSOR
# =============================================================================

# Safety limits for ZIP image processing
MAX_ZIP_ARCHIVE_FILE_SIZE_BYTES = 50 * 1024 * 1024       # 50 MB max zip file
MAX_ZIP_UNCOMPRESSED_TOTAL_BYTES = 150 * 1024 * 1024     # 150 MB max uncompressed
MAX_ZIP_IMAGE_FILE_COUNT = 500                           # Max 500 images per archive
MAX_SINGLE_IMAGE_BYTES = 10 * 1024 * 1024                # 10 MB per image
MAX_ZIP_COMPRESSION_RATIO = 100.0                        # Zip bomb threshold
MAX_IMAGES_PER_LISTING = 10                              # Maximum photos per listing

ALLOWED_IMAGE_EXTENSIONS = {'.jpg', '.jpeg', '.png', '.webp'}


class ZipArchiveImageProcessor:
    """Processes, extracts, validates, and matches images from a ZIP archive to inventory listings.

    Security & Resilience:
    - Path traversal & Zip Slip prevention (rejects '..', absolute paths, backslashes, drive letters)
    - Decompression bomb protection (enforces file count, uncompressed total size, compression ratio)
    - Magic-byte validation (authenticates JPEG, PNG, and WebP binaries)
    - Safe unique storage paths via default_storage (UUID-based naming)
    - Granular error capture in BulkUploadImageError without failing inventory imports
    """

    def __init__(self, job: BulkUploadJob):
        self.job = job

    def process(self) -> BulkUploadJob:
        if not self.job.image_archive:
            return self.job

        logger.info("Starting ZIP image processing for BulkUploadJob %s", self.job.id)
        BulkUploadJob.objects.filter(id=self.job.id).update(
            image_status=BulkUploadImageStatusChoices.PROCESSING,
        )

        # 1. Validate archive existence and file size
        archive_file = self.job.image_archive
        try:
            archive_size = archive_file.size
        except Exception:
            archive_size = self.job.image_archive_size_bytes or 0

        if archive_size > MAX_ZIP_ARCHIVE_FILE_SIZE_BYTES:
            self._fail_archive(
                error_code="ARCHIVE_SIZE_EXCEEDED",
                error_message=f"ZIP archive size ({archive_size / (1024 * 1024):.2f} MB) exceeds maximum allowed limit of 50 MB.",
            )
            return self.job

        # 2. Inspect ZIP archive structure safely
        try:
            archive_file.seek(0)
            zip_buffer = io.BytesIO(archive_file.read())
            if not zipfile.is_zipfile(zip_buffer):
                self._fail_archive(
                    error_code="INVALID_ZIP_ARCHIVE",
                    error_message="The uploaded file is not a valid ZIP archive or is corrupted.",
                )
                return self.job
            zip_buffer.seek(0)
            zf = zipfile.ZipFile(zip_buffer, mode='r')
        except Exception as exc:
            logger.error("Failed to open ZIP archive for job %s: %s", self.job.id, exc)
            self._fail_archive(
                error_code="CORRUPTED_ARCHIVE",
                error_message=f"Corrupted or unreadable ZIP archive: {exc}",
            )
            return self.job

        try:
            infolist = zf.infolist()
        except Exception as exc:
            self._fail_archive(
                error_code="CORRUPTED_ARCHIVE",
                error_message=f"Unable to read archive table of contents: {exc}",
            )
            return self.job

        # Filter out directories and OS metadata entries (e.g. __MACOSX, .DS_Store, Thumbs.db)
        file_entries = [
            info for info in infolist
            if not info.is_dir()
            and not info.filename.startswith('__MACOSX/')
            and not os.path.basename(info.filename).startswith('.')
            and os.path.basename(info.filename).lower() != 'thumbs.db'
        ]

        # Check total file count limit
        if len(file_entries) > MAX_ZIP_IMAGE_FILE_COUNT:
            self._fail_archive(
                error_code="EXCESSIVE_FILE_COUNT",
                error_message=f"Archive contains {len(file_entries)} image files, which exceeds the limit of {MAX_ZIP_IMAGE_FILE_COUNT}.",
            )
            return self.job

        # Check uncompressed size bomb protection
        total_uncompressed = sum(info.file_size for info in file_entries)
        if total_uncompressed > MAX_ZIP_UNCOMPRESSED_TOTAL_BYTES:
            self._fail_archive(
                error_code="ZIP_BOMB_DETECTED",
                error_message=f"Total uncompressed archive size ({total_uncompressed / (1024 * 1024):.2f} MB) exceeds safety threshold of 150 MB.",
            )
            return self.job

        BulkUploadJob.objects.filter(id=self.job.id).update(total_images=len(file_entries))
        self.job.total_images = len(file_entries)

        # 3. Process image entries
        processed_count = 0
        failed_count = 0
        unmatched_count = 0
        matched_image_count = 0

        seen_entry_names: Set[str] = set()
        # Map: listing_id -> list of tuples: (seq_num, filename, data, canonical_ext)
        matched_listing_images: Dict[str, List[Tuple[int, str, bytes, str]]] = {}

        for info in file_entries:
            processed_count += 1
            filename = info.filename

            # Check for path traversal / Zip Slip attempts
            if self._is_traversal_attempt(filename):
                self._record_image_error(
                    filename=filename,
                    error_code="TRAVERSAL_ATTEMPT",
                    error_message="Image entry rejected: filename contains unsafe path traversal sequences or absolute paths.",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue

            # Normalized entry path for duplicate check
            norm_name = os.path.normpath(filename).replace('\\', '/')
            if norm_name.lower() in seen_entry_names:
                self._record_image_error(
                    filename=filename,
                    error_code="DUPLICATE_FILENAME",
                    error_message=f"Duplicate image filename in archive: '{filename}'.",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue
            seen_entry_names.add(norm_name.lower())

            # Check individual compression ratio
            if info.compress_size > 0 and (info.file_size / info.compress_size) > MAX_ZIP_COMPRESSION_RATIO:
                self._record_image_error(
                    filename=filename,
                    error_code="SUSPICIOUS_COMPRESSION_RATIO",
                    error_message="Entry exhibits an abnormally high compression ratio indicative of a decompression bomb.",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue

            # Check individual file size
            if info.file_size > MAX_SINGLE_IMAGE_BYTES:
                self._record_image_error(
                    filename=filename,
                    error_code="FILE_SIZE_EXCEEDED",
                    error_message=f"Image size ({info.file_size / (1024 * 1024):.2f} MB) exceeds maximum allowed size of 10 MB.",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue

            # Check file extension
            _, ext = os.path.splitext(filename)
            ext_lower = ext.lower()
            if ext_lower not in ALLOWED_IMAGE_EXTENSIONS:
                self._record_image_error(
                    filename=filename,
                    error_code="UNSUPPORTED_FORMAT",
                    error_message=f"Unsupported image extension '{ext_lower}'. Allowed formats are JPEG (.jpg, .jpeg), PNG (.png), and WebP (.webp).",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue

            # Extract content safely
            try:
                data = zf.read(info)
            except Exception as read_err:
                self._record_image_error(
                    filename=filename,
                    error_code="DECOMPRESSION_FAILED",
                    error_message=f"Failed to decompress image entry: {read_err}",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue

            # Verify binary magic bytes
            is_valid, canonical_ext = self._verify_magic_bytes(data)
            if not is_valid:
                self._record_image_error(
                    filename=filename,
                    error_code="INVALID_MAGIC_BYTES",
                    error_message="Image content is corrupted or does not match genuine JPEG, PNG, or WebP magic bytes.",
                    file_size=info.file_size,
                )
                failed_count += 1
                continue

            # Extract inventory identifier and sequence number
            identifier, seq = self._extract_identifier_and_sequence(filename)
            target_listing = self._find_target_listing(identifier)

            if not target_listing:
                self._record_image_error(
                    filename=filename,
                    matched_identifier=identifier,
                    error_code="UNMATCHED_IDENTIFIER",
                    error_message=f"No {self.job.upload_type.lower()[:-1] if self.job.upload_type.endswith('S') else self.job.upload_type.lower()} found matching identifier '{identifier}'.",
                    file_size=info.file_size,
                )
                unmatched_count += 1
                continue

            listing_id_str = str(target_listing.id)
            if listing_id_str not in matched_listing_images:
                matched_listing_images[listing_id_str] = []
            matched_listing_images[listing_id_str].append((seq, filename, data, canonical_ext))

        # 4. Save and attach images to matching listings
        year_month = timezone.now().strftime("%Y/%m")
        category = 'vehicle' if self.job.upload_type == BulkUploadTypeChoices.VEHICLES else 'part'

        for listing_id_str, img_tuples in matched_listing_images.items():
            # Sort by sequence number then filename
            img_tuples.sort(key=lambda x: (x[0], x[1]))
            # Cap at platform limit
            selected_imgs = img_tuples[:MAX_IMAGES_PER_LISTING]

            uploaded_urls: List[str] = []
            for seq, fname, img_bytes, canonical_ext in selected_imgs:
                try:
                    unique_id = uuid.uuid4().hex
                    storage_path = f"uploads/{category}s/{year_month}/{unique_id}{canonical_ext}"
                    saved_path = default_storage.save(storage_path, ContentFile(img_bytes))
                    url = default_storage.url(saved_path)
                    uploaded_urls.append(url)
                    matched_image_count += 1
                except Exception as save_err:
                    logger.error("Failed to save image %s to storage: %s", fname, save_err)
                    self._record_image_error(
                        filename=fname,
                        error_code="STORAGE_SAVE_FAILED",
                        error_message=f"Failed to persist image to media storage: {save_err}",
                        file_size=len(img_bytes),
                    )
                    failed_count += 1

            if uploaded_urls:
                self._update_listing_images(listing_id_str, uploaded_urls)

        # 5. Conclude image processing status
        self._conclude_image_processing(
            total=len(file_entries),
            processed=processed_count,
            matched=matched_image_count,
            unmatched=unmatched_count,
            failed=failed_count,
        )

        return self.job

    def _is_traversal_attempt(self, filename: str) -> bool:
        if not filename or '\x00' in filename:
            return True
        if '..' in filename:
            return True
        if filename.startswith(('/', '\\')):
            return True
        if len(filename) > 1 and filename[1] == ':':
            return True
        norm = os.path.normpath(filename).replace('\\', '/')
        if norm.startswith('..') or os.path.isabs(norm):
            return True
        return False

    def _verify_magic_bytes(self, data: bytes) -> Tuple[bool, str]:
        if len(data) < 12:
            return False, ''
        # JPEG
        if data.startswith(b'\xff\xd8\xff'):
            return True, '.jpg'
        # PNG
        if data.startswith(b'\x89PNG\r\n\x1a\n'):
            return True, '.png'
        # WebP
        if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
            return True, '.webp'
        return False, ''

    def _extract_identifier_and_sequence(self, raw_path: str) -> Tuple[str, int]:
        clean_path = raw_path.replace('\\', '/').strip('/')
        parts = clean_path.split('/')
        base_name = parts[-1]
        name_no_ext, _ = os.path.splitext(base_name)

        # 1. First, check if the full name_no_ext directly matches a listing
        if self._find_target_listing(name_no_ext):
            return name_no_ext.strip(), 1

        # 2. Check underscore sequence: e.g. <IDENTIFIER>_<NUM>
        m_und = re.match(r'^(.*?)[_](\d+)$', name_no_ext)
        if m_und:
            candidate_id = m_und.group(1).strip()
            if self._find_target_listing(candidate_id):
                return candidate_id, int(m_und.group(2))

        # 3. Check hyphen sequence: e.g. <IDENTIFIER>-<NUM> where NUM is 1-2 digits
        m_hyp = re.match(r'^(.*?)[-](\d{1,2})$', name_no_ext)
        if m_hyp:
            candidate_id = m_hyp.group(1).strip()
            if self._find_target_listing(candidate_id):
                return candidate_id, int(m_hyp.group(2))

        # 4. Check folder convention: <FOLDER_IDENTIFIER>/<filename>
        if len(parts) > 1 and parts[0]:
            folder_ident = parts[0].strip()
            if self._find_target_listing(folder_ident):
                seq_match = re.search(r'(\d+)$', name_no_ext)
                seq = int(seq_match.group(1)) if seq_match else 1
                return folder_ident, seq

        # If underscore pattern matched syntax, return it as candidate even if unmatched
        if m_und:
            return m_und.group(1).strip(), int(m_und.group(2))
        if m_hyp:
            return m_hyp.group(1).strip(), int(m_hyp.group(2))

        return name_no_ext.strip(), 1

    def _find_target_listing(self, identifier: str) -> Optional[Union[VehicleListing, SparePartListing]]:
        if not identifier:
            return None
        ident_clean = identifier.strip().upper()

        org_filter = (
            models.Q(organisation=self.job.organisation)
            if self.job.organisation
            else models.Q(seller=self.job.seller)
        )

        if self.job.upload_type == BulkUploadTypeChoices.VEHICLES:
            # Match VIN
            listing = VehicleListing.objects.filter(org_filter, vin__iexact=ident_clean).first()
            if listing:
                return listing
            # Match Registration number (remove spaces and hyphens)
            clean_reg = re.sub(r'[\s\-]', '', ident_clean)
            for v in VehicleListing.objects.filter(org_filter):
                if re.sub(r'[\s\-]', '', (v.registration_number or '').upper()) == clean_reg:
                    return v
            return None

        elif self.job.upload_type == BulkUploadTypeChoices.SPARE_PARTS:
            # Match MPN
            listing = SparePartListing.objects.filter(org_filter, mpn__iexact=ident_clean).first()
            if listing:
                return listing
            # Match Name / SKU
            listing = SparePartListing.objects.filter(org_filter, name__iexact=ident_clean).first()
            if listing:
                return listing
            # Match OEM
            for part in SparePartListing.objects.filter(org_filter):
                oems = [str(o).strip().upper() for o in (part.oem_numbers or [])]
                if ident_clean in oems:
                    return part
            return None

    def _update_listing_images(self, listing_id: str, new_urls: List[str]):
        if not new_urls:
            return
        if self.job.upload_type == BulkUploadTypeChoices.VEHICLES:
            listing = VehicleListing.objects.filter(id=listing_id).first()
            if listing:
                listing.primary_image_url = new_urls[0]
                listing.images = new_urls
                listing.save(update_fields=['primary_image_url', 'images', 'updated_at'])
        else:
            listing = SparePartListing.objects.filter(id=listing_id).first()
            if listing:
                listing.primary_image_url = new_urls[0]
                listing.images = new_urls
                listing.save(update_fields=['primary_image_url', 'images', 'updated_at'])

    def _record_image_error(
        self,
        filename: str,
        error_code: str,
        error_message: str,
        file_size: int = 0,
        matched_identifier: str = '',
    ):
        BulkUploadImageError.objects.create(
            job=self.job,
            filename=filename[:255],
            matched_identifier=matched_identifier[:100],
            error_code=error_code[:50],
            error_message=error_message,
            file_size_bytes=file_size,
        )

    def _fail_archive(self, error_code: str, error_message: str):
        BulkUploadJob.objects.filter(id=self.job.id).update(
            image_status=BulkUploadImageStatusChoices.FAILED,
            failed_images=1,
        )
        self._record_image_error(
            filename=self.job.image_archive.name if self.job.image_archive else "archive.zip",
            error_code=error_code,
            error_message=error_message,
        )
        audit_entry = record_audit_entry(
            event_type="marketplace.bulk_upload.images_failed",
            action="bulk_upload:images_process",
            resource_type="BulkUploadJob",
            resource_id=str(self.job.id),
            actor_id=getattr(self.job.seller, 'id', None),
            operating_org_id=self.job.organisation_id,
            status=AuditLog.STATUS_ALLOWED,
            metadata={
                "job_id": str(self.job.id),
                "image_status": BulkUploadImageStatusChoices.FAILED,
                "error_code": error_code,
                "error_message": error_message,
            },
        )
        if self.job.seller and getattr(self.job.seller, "is_active", False):
            try:
                create_notification(
                    recipient=self.job.seller,
                    audit_entry=audit_entry,
                    title="Bulk Image Archive Failed",
                    message=f"Image archive processing failed for job: {error_message}",
                    link=_bulk_upload_job_link(self.job.id),
                    resource_type="BulkUploadJob",
                    resource_id=str(self.job.id),
                    event_type="marketplace.bulk_upload.images_failed",
                )
            except Exception as notif_err:
                logger.warning("Could not dispatch archive failure notification for job %s: %s", self.job.id, notif_err)

    def _conclude_image_processing(self, total: int, processed: int, matched: int, unmatched: int, failed: int):
        if failed > 0 and matched > 0:
            st = BulkUploadImageStatusChoices.PARTIALLY_FAILED
        elif failed > 0 or (total > 0 and matched == 0):
            st = BulkUploadImageStatusChoices.FAILED if failed > 0 else (
                BulkUploadImageStatusChoices.PARTIALLY_FAILED if unmatched > 0 else BulkUploadImageStatusChoices.COMPLETED
            )
        elif unmatched > 0:
            st = BulkUploadImageStatusChoices.PARTIALLY_FAILED
        else:
            st = BulkUploadImageStatusChoices.COMPLETED

        BulkUploadJob.objects.filter(id=self.job.id).update(
            image_status=st,
            total_images=total,
            processed_images=processed,
            matched_images=matched,
            unmatched_images=unmatched,
            failed_images=failed,
        )
        self.job.refresh_from_db()
        if st == BulkUploadImageStatusChoices.COMPLETED:
            img_event = "marketplace.bulk_upload.images_processed"
            img_title = f"Bulk Images Processed ({matched}/{total} matched)"
        elif st == BulkUploadImageStatusChoices.PARTIALLY_FAILED:
            img_event = "marketplace.bulk_upload.images_partial"
            img_title = f"Bulk Images Partially Processed ({matched}/{total} matched)"
        else:
            img_event = "marketplace.bulk_upload.images_failed"
            img_title = "Bulk Image Processing Failed"

        audit_entry = record_audit_entry(
            event_type=img_event,
            action="bulk_upload:images_process",
            resource_type="BulkUploadJob",
            resource_id=str(self.job.id),
            actor_id=getattr(self.job.seller, 'id', None),
            operating_org_id=self.job.organisation_id,
            status=AuditLog.STATUS_ALLOWED,
            metadata={
                "job_id": str(self.job.id),
                "image_status": st,
                "outcome": (
                    "SUCCESS" if st == BulkUploadImageStatusChoices.COMPLETED
                    else ("PARTIAL" if st == BulkUploadImageStatusChoices.PARTIALLY_FAILED else "FAILED")
                ),
                "total_images": total,
                "processed_images": processed,
                "matched_images": matched,
                "unmatched_images": unmatched,
                "failed_images": failed,
            },
        )
        if (
            st != BulkUploadImageStatusChoices.COMPLETED
            and self.job.seller
            and getattr(self.job.seller, "is_active", False)
        ):
            try:
                create_notification(
                    recipient=self.job.seller,
                    audit_entry=audit_entry,
                    title=img_title,
                    message=(
                        f"Image processing finished with status {st}. "
                        f"Matched: {matched}, Unmatched: {unmatched}, Failed: {failed}."
                    ),
                    link=_bulk_upload_job_link(self.job.id),
                    resource_type="BulkUploadJob",
                    resource_id=str(self.job.id),
                    event_type=img_event,
                )
            except Exception as notif_err:
                logger.warning("Could not dispatch image processing notification for job %s: %s", self.job.id, notif_err)


def generate_image_error_csv(job: BulkUploadJob) -> str:
    """Generates an export CSV file containing all image processing errors for a bulk upload job.

    All cell values are sanitized against formula injection.
    """
    errors = job.image_errors.all().order_by('created_at', 'id')
    output = io.StringIO()
    writer = csv.writer(output)

    headers = ['filename', 'matched_identifier', 'error_code', 'error_message', 'file_size_bytes', 'created_at']
    writer.writerow([sanitize_csv_formula(h) for h in headers])

    for err in errors:
        row = [
            sanitize_csv_formula(err.filename),
            sanitize_csv_formula(err.matched_identifier),
            sanitize_csv_formula(err.error_code),
            sanitize_csv_formula(err.error_message),
            sanitize_csv_formula(str(err.file_size_bytes)),
            sanitize_csv_formula(err.created_at.isoformat() if err.created_at else ''),
        ]
        writer.writerow(row)

    return output.getvalue()


def recover_stuck_bulk_upload_jobs(stuck_threshold_minutes: int = 30) -> int:
    """Recovers jobs stuck in PROCESSING due to worker crashes or termination."""
    cutoff = timezone.now() - timezone.timedelta(minutes=stuck_threshold_minutes)
    stuck_jobs = BulkUploadJob.objects.filter(
        status=BulkUploadStatusChoices.PROCESSING,
        started_at__lte=cutoff,
    )
    recovered = 0
    for job in stuck_jobs:
        has_success = job.successful_rows > 0
        new_status = (
            BulkUploadStatusChoices.PARTIALLY_FAILED
            if has_success
            else BulkUploadStatusChoices.FAILED
        )
        job.status = new_status
        job.error_summary = "Processing interrupted by worker crash or termination."
        job.completed_at = timezone.now()
        job.save(update_fields=['status', 'error_summary', 'completed_at', 'updated_at'])
        recovered += 1

    return recovered


def recover_pending_bulk_upload_jobs(max_age_minutes: int = 120) -> int:
    """Finds PENDING bulk upload jobs and re-dispatches them to Celery.

    Safe recovery mechanism when Redis or the Celery worker was temporarily offline.
    """
    from apps.marketplace.tasks import dispatch_bulk_upload_job

    cutoff = timezone.now() - timezone.timedelta(minutes=max_age_minutes)
    pending_jobs = BulkUploadJob.objects.filter(
        status=BulkUploadStatusChoices.PENDING,
        created_at__gte=cutoff,
    ).order_by('created_at')

    dispatched = 0
    for job in pending_jobs:
        dispatch_bulk_upload_job(job.id)
        dispatched += 1

    return dispatched

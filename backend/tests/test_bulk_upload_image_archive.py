import io
import os
import zipfile
from unittest.mock import patch
import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.files.storage import default_storage
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APIClient

from apps.identity.models import User, RoleChoices
from apps.organisations.models import Organisation, OrganisationMembership, OrganisationRoleChoices, OrganisationTypeChoices
from apps.catalogue.models import (
    VehicleMake,
    VehicleModel,
    VehicleVariant,
    PartCategory,
)
from apps.marketplace.models import (
    BulkUploadJob,
    BulkUploadRowError,
    BulkUploadImageError,
    BulkUploadTypeChoices,
    BulkUploadStatusChoices,
    BulkUploadImageStatusChoices,
    VehicleListing,
    SparePartListing,
)
from apps.marketplace.bulk_upload_service import (
    BulkUploadProcessor,
    ZipArchiveImageProcessor,
    generate_image_error_csv,
)
from apps.marketplace.tasks import process_bulk_upload_job

# Minimal valid 1x1 image binaries for magic-byte validation
VALID_JPEG = (
    b'\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xdb\x00C\x00\x08\x06\x06'
    b'\x07\x06\x05\x08\x07\x07\x07\t\t\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a\x1f\x1e'
    b'\x1d\x1a\x1c\x1c $.\' \",#\x1c\x1c(7),01444\x1f\'9=82<.342\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01'
    b'\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02'
    b'\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?\x00\xbf\x00\xff\xd9'
)

VALID_PNG = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15c4'
    b'\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
)

VALID_WEBP = (
    b'RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x000\x01\x00\x9d\x01*\x01\x00\x01\x00\x02\x004\x25'
)


def create_zip_archive_bytes(files_map: dict) -> bytes:
    """Creates in-memory ZIP archive from a dict of {path_in_zip: bytes_content}."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, data in files_map.items():
            zf.writestr(fname, data)
    return buffer.getvalue()


@pytest.fixture
def bmw_make(db):
    return VehicleMake.objects.create(name="BMW", country_of_origin="Germany", is_active=True)


@pytest.fixture
def bmw_3series(db, bmw_make):
    return VehicleModel.objects.create(make=bmw_make, name="3 Series", year_start=2019, is_active=True)


@pytest.fixture
def bmw_320d_variant(db, bmw_3series):
    return VehicleVariant.objects.create(model=bmw_3series, name="320d M Sport", year=2021, is_active=True)


@pytest.fixture
def brakes_category(db):
    return PartCategory.objects.create(name="Braking Systems", slug="braking-systems", is_active=True)


@pytest.mark.django_db
class TestBulkUploadZipImageProcessing:
    """Comprehensive test suite for Bulk Upload ZIP image archives."""

    def test_valid_vehicle_zip_matching(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies successful matching of vehicle images by VIN in a ZIP archive."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K123456,AB21CDE\n"
        ).encode('utf-8')

        zip_data = create_zip_archive_bytes({
            "WBA3X11000K123456.jpg": VALID_JPEG,
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("images.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.status == BulkUploadStatusChoices.COMPLETED
        assert job.image_status == BulkUploadImageStatusChoices.COMPLETED
        assert job.total_images == 1
        assert job.matched_images == 1
        assert job.unmatched_images == 0
        assert job.failed_images == 0

        listing = VehicleListing.objects.get(vin="WBA3X11000K123456")
        assert listing.primary_image_url != ""
        assert len(listing.images) == 1
        assert listing.primary_image_url == listing.images[0]

    def test_valid_spare_parts_zip_matching(self, seller_user, test_organisation, brakes_category):
        """Verifies successful matching of spare part images by MPN in a ZIP archive."""
        test_organisation.jurisdiction = 'GB-ENG'
        test_organisation.save()

        csv_data = (
            "name,brand,mpn,category,price,currency,stock_quantity,condition,description\n"
            "Brembo Front Pads,Brembo,P85020,Braking Systems,45.00,GBP,10,NEW,Premium pads\n"
        ).encode('utf-8')

        zip_data = create_zip_archive_bytes({
            "P85020.png": VALID_PNG,
        })

        csv_file = SimpleUploadedFile("parts.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("parts_images.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.SPARE_PARTS,
            filename="parts.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.status == BulkUploadStatusChoices.COMPLETED
        assert job.image_status == BulkUploadImageStatusChoices.COMPLETED
        assert job.matched_images == 1

        part = SparePartListing.objects.get(mpn="P85020")
        assert part.primary_image_url != ""
        assert len(part.images) == 1

    def test_multiple_images_matching_and_ordering(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies multiple images matching to a single vehicle with correct sequence ordering."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K999888,AB21XYZ\n"
        ).encode('utf-8')

        # Provide 3 images: _1 (primary), _2 (gallery), _3 (gallery)
        zip_data = create_zip_archive_bytes({
            "WBA3X11000K999888_2.jpg": VALID_JPEG,
            "WBA3X11000K999888_1.jpg": VALID_JPEG,
            "WBA3X11000K999888_3.webp": VALID_WEBP,
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("multi_images.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.COMPLETED
        assert job.matched_images == 3

        listing = VehicleListing.objects.get(vin="WBA3X11000K999888")
        assert len(listing.images) == 3
        # Primary image must match the first sequenced image (_1)
        assert listing.primary_image_url == listing.images[0]

    def test_corrupted_zip_archive_fails_gracefully(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies corrupted ZIP file fails image status gracefully without corrupting CSV inventory creation."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K777777,AB21DEF\n"
        ).encode('utf-8')

        corrupted_zip = b"PK\x03\x04ThisIsNotAValidZipFileBinaryBlob"

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("corrupt.zip", corrupted_zip, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(corrupted_zip),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        # Row import succeeded
        assert job.status == BulkUploadStatusChoices.COMPLETED
        assert job.successful_rows == 1
        assert VehicleListing.objects.filter(vin="WBA3X11000K777777").exists()

        # Image status is FAILED
        assert job.image_status == BulkUploadImageStatusChoices.FAILED
        assert job.image_errors.filter(error_code="INVALID_ZIP_ARCHIVE").exists()

    def test_zip_path_traversal_attempt_blocked(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies Zip Slip / path traversal attempts are detected and recorded as security errors."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K555555,AB21TRA\n"
        ).encode('utf-8')

        zip_data = create_zip_archive_bytes({
            "../../etc/passwd.jpg": VALID_JPEG,
            "WBA3X11000K555555.jpg": VALID_JPEG,
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("traversal.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.PARTIALLY_FAILED
        assert job.failed_images == 1
        assert job.matched_images == 1

        err = job.image_errors.filter(error_code="TRAVERSAL_ATTEMPT").first()
        assert err is not None
        assert "../../etc/passwd.jpg" in err.filename

    def test_invalid_magic_bytes_rejected(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies non-image files masquerading with .jpg extension are rejected by magic byte inspection."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K444444,AB21MAG\n"
        ).encode('utf-8')

        fake_image = b"#!/bin/bash\necho 'Not a real JPEG image file!'"

        zip_data = create_zip_archive_bytes({
            "WBA3X11000K444444.jpg": fake_image,
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("spoofed.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.FAILED
        assert job.failed_images == 1
        assert job.image_errors.filter(error_code="INVALID_MAGIC_BYTES").exists()

    def test_unmatched_identifier_recorded(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies images with no corresponding inventory record are flagged as unmatched."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K333333,AB21UNM\n"
        ).encode('utf-8')

        zip_data = create_zip_archive_bytes({
            "NON_EXISTENT_VIN_9999.jpg": VALID_JPEG,
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("unmatched.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.PARTIALLY_FAILED
        assert job.unmatched_images == 1
        assert job.image_errors.filter(error_code="UNMATCHED_IDENTIFIER").exists()

    def test_unsupported_file_format_in_archive(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies unsupported formats (e.g. .gif, .exe) in ZIP are rejected."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K222222,AB21UNS\n"
        ).encode('utf-8')

        zip_data = create_zip_archive_bytes({
            "WBA3X11000K222222.gif": b"GIF89aSomeGifData",
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("gif.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.FAILED
        assert job.failed_images == 1
        assert job.image_errors.filter(error_code="UNSUPPORTED_FORMAT").exists()

    def test_duplicate_filenames_in_archive(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies duplicate entries within a ZIP archive are flagged as DUPLICATE_FILENAME."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K111111,AB21DUP\n"
        ).encode('utf-8')

        bio = io.BytesIO()
        with zipfile.ZipFile(bio, 'w') as zf:
            zf.writestr("WBA3X11000K111111_1.jpg", VALID_JPEG)
            zf.writestr("WBA3X11000K111111_1.jpg", VALID_JPEG)
        zip_data = bio.getvalue()

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("dup.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.PARTIALLY_FAILED
        assert job.image_errors.filter(error_code="DUPLICATE_FILENAME").exists()

    def test_excessive_file_count_rejected(self, seller_user, test_organisation, bmw_make, bmw_3series):
        """Verifies ZIP with excessive file entries (>500) is rejected for decompression bomb safety."""
        csv_data = (
            "make,model,year,price,currency,fuel_type,transmission,mileage,condition,vin\n"
            "BMW,3 Series,2021,22500,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K666666\n"
        ).encode('utf-8')
        files_map = {f"file_{i}.jpg": VALID_JPEG for i in range(502)}
        zip_data = create_zip_archive_bytes(files_map)

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("huge.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        processor = BulkUploadProcessor(job)
        processor.process()

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.FAILED
        assert job.image_errors.filter(error_code="EXCESSIVE_FILE_COUNT").exists()

    def test_celery_task_with_zip_archive_e2e(self, seller_user, test_organisation, bmw_make, bmw_3series, bmw_320d_variant):
        """Verifies process_bulk_upload_job Celery task completes row and image processing end-to-end."""
        csv_data = (
            "make,model,variant,year,price,currency,fuel_type,transmission,mileage,condition,vin,registration_number\n"
            "BMW,3 Series,320d M Sport,2021,22500.00,GBP,DIESEL,AUTOMATIC,35000,EXCELLENT,WBA3X11000K888888,AB21CEL\n"
        ).encode('utf-8')

        zip_data = create_zip_archive_bytes({
            "WBA3X11000K888888.jpg": VALID_JPEG,
        })

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("celery_images.zip", zip_data, content_type="application/zip")

        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            file=csv_file,
            file_size_bytes=len(csv_data),
            image_archive=zip_file,
            image_archive_size_bytes=len(zip_data),
            status=BulkUploadStatusChoices.PENDING,
            image_status=BulkUploadImageStatusChoices.PENDING,
        )

        result = process_bulk_upload_job(str(job.id))
        assert result['status'] == BulkUploadStatusChoices.COMPLETED
        assert result['successful_rows'] == 1

        job.refresh_from_db()
        assert job.image_status == BulkUploadImageStatusChoices.COMPLETED
        assert job.matched_images == 1
        listing = VehicleListing.objects.get(vin="WBA3X11000K888888")
        assert len(listing.images) == 1

    def test_generate_image_error_csv_export(self, seller_user, test_organisation):
        """Verifies CSV generation for image processing errors with formula injection defense."""
        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="test.csv",
            status=BulkUploadStatusChoices.PARTIALLY_FAILED,
            image_status=BulkUploadImageStatusChoices.PARTIALLY_FAILED,
        )

        BulkUploadImageError.objects.create(
            job=job,
            filename="=cmd|' /C calc'!A0.jpg",
            matched_identifier="=VIN123",
            error_code="UNMATCHED_IDENTIFIER",
            error_message="No vehicle found.",
            file_size_bytes=1024,
        )

        csv_out = generate_image_error_csv(job)
        assert "filename,matched_identifier,error_code,error_message,file_size_bytes,created_at" in csv_out
        # Formula characters must be sanitized with single quote
        assert "'=cmd|' /C calc'!A0.jpg" in csv_out
        assert "'=VIN123" in csv_out


@pytest.mark.django_db
class TestBulkUploadZipImageRESTAPI:
    """Verifies REST API endpoints for uploading ZIP archives and exporting errors."""

    def test_api_submit_with_image_archive(self, seller_auth_client, seller_user, test_organisation):
        """Verifies POST /api/v1/marketplace/bulk-upload/ accepts both CSV and ZIP archive."""
        csv_data = b"make,model,year,price,currency,fuel_type,transmission,mileage,condition,vin\n"
        zip_data = create_zip_archive_bytes({"test.jpg": VALID_JPEG})

        csv_file = SimpleUploadedFile("vehicles.csv", csv_data, content_type="text/csv")
        zip_file = SimpleUploadedFile("images.zip", zip_data, content_type="application/zip")

        payload = {
            "file": csv_file,
            "image_archive": zip_file,
            "upload_type": "VEHICLES",
            "duplicate_policy": "SKIP",
            "organisation": str(test_organisation.id),
        }

        with patch('apps.marketplace.views.dispatch_bulk_upload_job') as mock_dispatch:
            res = seller_auth_client.post('/api/v1/marketplace/bulk-upload/', payload, format='multipart')
            assert res.status_code == status.HTTP_201_CREATED, res.data
            mock_dispatch.assert_called_once()

        job_id = res.data['id']
        job = BulkUploadJob.objects.get(id=job_id)
        assert job.image_archive.name != ""
        assert job.image_archive_size_bytes == len(zip_data)
        assert job.image_status == BulkUploadImageStatusChoices.PENDING

    def test_api_submit_with_invalid_zip_extension_rejected(self, seller_auth_client):
        """Verifies submitting a non-zip file for image_archive is rejected with 400 Bad Request."""
        csv_file = SimpleUploadedFile("vehicles.csv", b"dummy,csv\n", content_type="text/csv")
        fake_zip = SimpleUploadedFile("images.rar", b"FakeRarData", content_type="application/octet-stream")

        payload = {
            "file": csv_file,
            "image_archive": fake_zip,
            "upload_type": "VEHICLES",
        }

        res = seller_auth_client.post('/api/v1/marketplace/bulk-upload/', payload, format='multipart')
        assert res.status_code == status.HTTP_400_BAD_REQUEST
        assert "image_archive" in str(res.data)

    def test_api_export_image_errors_csv(self, seller_auth_client, seller_user, test_organisation):
        """Verifies GET /api/v1/marketplace/bulk-upload/<id>/export-image-errors/ returns CSV attachment."""
        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            status=BulkUploadStatusChoices.COMPLETED,
            image_status=BulkUploadImageStatusChoices.PARTIALLY_FAILED,
        )

        BulkUploadImageError.objects.create(
            job=job,
            filename="missing_vin.jpg",
            matched_identifier="MISSING_VIN",
            error_code="UNMATCHED_IDENTIFIER",
            error_message="No vehicle listing found.",
            file_size_bytes=2048,
        )

        res = seller_auth_client.get(f'/api/v1/marketplace/bulk-upload/{job.id}/export-image-errors/')
        assert res.status_code == status.HTTP_200_OK
        assert res['Content-Type'] == 'text/csv; charset=utf-8'
        assert f'bulk_upload_image_errors_{job.id}.csv' in res['Content-Disposition']
        assert b"missing_vin.jpg" in res.content
        assert b"UNMATCHED_IDENTIFIER" in res.content

    def test_api_get_image_errors_list(self, seller_auth_client, seller_user, test_organisation):
        """Verifies GET /api/v1/marketplace/bulk-upload/<id>/image-errors/ returns paginated results."""
        job = BulkUploadJob.objects.create(
            seller=seller_user,
            organisation=test_organisation,
            upload_type=BulkUploadTypeChoices.VEHICLES,
            filename="vehicles.csv",
            status=BulkUploadStatusChoices.COMPLETED,
            image_status=BulkUploadImageStatusChoices.FAILED,
        )

        BulkUploadImageError.objects.create(
            job=job,
            filename="corrupt.jpg",
            error_code="INVALID_MAGIC_BYTES",
            error_message="Corrupted header.",
            file_size_bytes=512,
        )

        res = seller_auth_client.get(f'/api/v1/marketplace/bulk-upload/{job.id}/image-errors/')
        assert res.status_code == status.HTTP_200_OK
        assert res.data['count'] == 1
        assert res.data['results'][0]['error_code'] == 'INVALID_MAGIC_BYTES'
        assert res.data['results'][0]['filename'] == 'corrupt.jpg'

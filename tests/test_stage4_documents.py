import io
import os
import uuid
import pytest
from PIL import Image, ImageOps
from django.urls import reverse
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command

from apps.accounts.permissions import RoleCode
from apps.accounts.models import AuthEvent, Role, User, UserProfile
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.core.models import AuditEvent
from apps.core.storage import PrivateFileSystemStorage
from apps.students.models import Student, StudentStatus, StudentDocument, Guardian, StudentGuardian
from apps.students.services import (
    upload_student_document, replace_student_document, archive_student_document,
    upload_student_photo, validate_and_process_upload
)


def create_test_jpeg(width=100, height=100, with_exif=False):
    img = Image.new('RGB', (width, height), color='blue')
    output = io.BytesIO()
    if with_exif:
        exif = img.getexif()
        exif[0x010e] = "Test Image Description"  # ImageDescription tag
        img.save(output, format='JPEG', exif=exif)
    else:
        img.save(output, format='JPEG')
    return output.getvalue()


def create_test_png(width=100, height=100):
    img = Image.new('RGBA', (width, height), color=(255, 0, 0, 255))
    output = io.BytesIO()
    img.save(output, format='PNG')
    return output.getvalue()


def create_test_pdf(active_marker=None):
    pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog"
    if active_marker:
        pdf += f" /{active_marker} ".encode('utf-8')
    pdf += b">>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF"
    return pdf


@pytest.fixture
def db_setup(db, create_roles):
    year = AcademicYear.objects.create(name="2026-2027", start_date="2026-09-01", end_date="2027-06-30", is_active=True)
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1, min_age_years=6, max_age_years=8)
    section = Section.objects.create(name="A", grade_level=grade, academic_year=year, capacity=35)

    def _make_user(phone, first, last, role_code, is_staff=False, is_superuser=False):
        u = User.objects.create_user(phone_number=phone, password='Password123!', first_name=first, last_name=last, is_staff=is_staff, is_superuser=is_superuser)
        u.roles.add(create_roles[role_code])
        UserProfile.objects.create(user=u)
        return u

    admin = _make_user('+252617000001', 'Admin', 'User', RoleCode.ADMIN, True, True)
    head_teacher = _make_user('+252617000002', 'Head', 'Teacher', RoleCode.HEAD_TEACHER)
    registrar = _make_user('+252617000003', 'Reg', 'Istrar', RoleCode.REGISTRAR)
    accountant = _make_user('+252617000004', 'Acc', 'Ountant', RoleCode.ACCOUNTANT)
    teacher = _make_user('+252617000005', 'Tea', 'Cher', RoleCode.TEACHER)
    parent = _make_user('+252617000006', 'Par', 'Ent', RoleCode.PARENT)

    student1 = Student.objects.create(first_name="Ahmed", last_name="Ali", date_of_birth="2016-01-01", gender="MALE", status=StudentStatus.ACTIVE)
    student2 = Student.objects.create(first_name="Fatima", last_name="Hassan", date_of_birth="2016-05-05", gender="FEMALE", status=StudentStatus.ACTIVE)

    guardian = Guardian.objects.create(full_name="Parent User", phone_number="+252617000006", user=parent)
    StudentGuardian.objects.create(student=student1, guardian=guardian, relationship='MOTHER', is_primary_contact=True)

    return {
        'year': year, 'grade': grade, 'section': section,
        'users': {
            'admin': admin, 'head_teacher': head_teacher, 'registrar': registrar,
            'accountant': accountant, 'teacher': teacher, 'parent': parent
        },
        'students': [student1, student2]
    }



@pytest.mark.django_db
class TestStage4PrivateStorageAndUploads:

    def test_valid_pdf_jpeg_png_upload_succeeds(self, db_setup):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        # 1. Valid PDF
        pdf_bytes = create_test_pdf()
        pdf_file = SimpleUploadedFile("birth_cert.pdf", pdf_bytes, content_type="application/pdf")
        doc_pdf = upload_student_document(student, 'BIRTH_CERTIFICATE', pdf_file, admin)

        assert doc_pdf.document_type == 'BIRTH_CERTIFICATE'
        assert doc_pdf.original_filename == "birth_cert.pdf"
        assert doc_pdf.detected_content_type == "application/pdf"
        assert doc_pdf.file_size == len(pdf_bytes)
        assert len(doc_pdf.sha256) == 64
        assert not doc_pdf.is_archived
        assert doc_pdf.file_path.endswith('.pdf')

        # 2. Valid JPEG
        jpeg_bytes = create_test_jpeg()
        jpeg_file = SimpleUploadedFile("report.jpg", jpeg_bytes, content_type="image/jpeg")
        doc_jpeg = upload_student_document(student, 'PREVIOUS_REPORT', jpeg_file, admin)
        assert doc_jpeg.detected_content_type == "image/jpeg"

        # 3. Valid PNG
        png_bytes = create_test_png()
        png_file = SimpleUploadedFile("photo_id.png", png_bytes, content_type="image/png")
        doc_png = upload_student_document(student, 'OTHER', png_file, admin)
        assert doc_png.detected_content_type == "image/png"

        # Verify storage location & path
        storage = PrivateFileSystemStorage()
        assert storage.exists(doc_pdf.file_path)
        assert storage.exists(doc_jpeg.file_path)
        assert storage.exists(doc_png.file_path)

        # Calling .url() on storage backend must raise NotImplementedError
        with pytest.raises(NotImplementedError):
            storage.url(doc_pdf.file_path)

    def test_rejected_invalid_files(self, db_setup):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        # A. Executable renamed .pdf (libmagic detection rejection)
        exe_file = SimpleUploadedFile("script.pdf", b"#!/bin/bash\necho 'malicious'", content_type="application/pdf")
        with pytest.raises(Exception, match="not allowed|content type"):
            upload_student_document(student, 'OTHER', exe_file, admin)

        # B. HTML file renamed .jpg
        html_file = SimpleUploadedFile("image.jpg", b"<html><body><script>alert(1)</script></body></html>", content_type="image/jpeg")
        with pytest.raises(Exception):
            upload_student_document(student, 'OTHER', html_file, admin)

        # C. Oversized file (> 5 MB)
        big_bytes = b"0" * (5 * 1024 * 1024 + 1)
        big_file = SimpleUploadedFile("big.pdf", big_bytes, content_type="application/pdf")
        with pytest.raises(Exception, match="exceeds maximum allowed size"):
            upload_student_document(student, 'OTHER', big_file, admin)

        # D. Empty file (0 bytes)
        empty_file = SimpleUploadedFile("empty.pdf", b"", content_type="application/pdf")
        with pytest.raises(Exception, match="empty"):
            upload_student_document(student, 'OTHER', empty_file, admin)

        # E. Extension mismatch (JPEG content with .pdf extension)
        mismatch_file = SimpleUploadedFile("fake_pdf.pdf", create_test_jpeg(), content_type="application/pdf")
        with pytest.raises(Exception, match="does not match detected content type"):
            upload_student_document(student, 'OTHER', mismatch_file, admin)

        # F. Encrypted PDF
        enc_pdf = create_test_pdf(active_marker="Encrypt")
        enc_file = SimpleUploadedFile("encrypted.pdf", enc_pdf, content_type="application/pdf")
        with pytest.raises(Exception, match="security check failed"):
            upload_student_document(student, 'OTHER', enc_file, admin)

        # G. PDF with JavaScript active content
        js_pdf = create_test_pdf(active_marker="JavaScript")
        js_file = SimpleUploadedFile("js.pdf", js_pdf, content_type="application/pdf")
        with pytest.raises(Exception, match="disallowed marker"):
            upload_student_document(student, 'OTHER', js_file, admin)

        # H. Path traversal and null-byte filenames
        path_file = SimpleUploadedFile("../../etc/passwd.pdf", create_test_pdf(), content_type="application/pdf")
        doc_path = upload_student_document(student, 'OTHER', path_file, admin)
        assert "/" not in doc_path.original_filename
        assert ".." not in doc_path.original_filename
        assert doc_path.original_filename == "passwd.pdf"

    def test_photo_exif_gps_stripped(self, db_setup):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        jpeg_with_exif = create_test_jpeg(with_exif=True)
        img_check = Image.open(io.BytesIO(jpeg_with_exif))
        assert len(img_check.getexif()) > 0

        photo_file = SimpleUploadedFile("avatar.jpg", jpeg_with_exif, content_type="image/jpeg")
        upload_student_photo(student, photo_file, admin)

        storage = PrivateFileSystemStorage()
        saved_photo_bytes = storage.open(student.photo.name, 'rb').read()
        saved_img = Image.open(io.BytesIO(saved_photo_bytes))
        assert len(saved_img.getexif()) == 0

    def test_role_matrix_for_documents_and_photos(self, db_setup, client):
        admin = db_setup['users']['admin']
        head_teacher = db_setup['users']['head_teacher']
        registrar = db_setup['users']['registrar']
        accountant = db_setup['users']['accountant']
        teacher = db_setup['users']['teacher']
        parent = db_setup['users']['parent']

        student = db_setup['students'][0]
        student2 = db_setup['students'][1]

        # Upload a test document using admin
        pdf_file = SimpleUploadedFile("doc.pdf", create_test_pdf(), content_type="application/pdf")
        doc = upload_student_document(student, 'BIRTH_CERTIFICATE', pdf_file, admin)

        dl_url = reverse('students:download_document', kwargs={'pk': student.id, 'doc_id': doc.id})
        photo_url = reverse('students:serve_photo', kwargs={'pk': student.id})

        # 1. Anonymous user -> redirect to login
        res_anon = client.get(dl_url)
        assert res_anon.status_code == 302
        assert '/accounts/login/' in res_anon.url

        # 2. Admin & Registrar -> full access
        client.force_login(admin)
        assert client.get(dl_url).status_code == 200
        assert client.get(photo_url).status_code == 200

        client.force_login(registrar)
        assert client.get(dl_url).status_code == 200
        assert client.get(photo_url).status_code == 200

        # 3. Head Teacher -> read-only document access & photo view
        client.force_login(head_teacher)
        assert client.get(dl_url).status_code == 200
        assert client.get(photo_url).status_code == 200
        # Upload attempt by Head Teacher fails with 403
        res_ht_up = client.post(reverse('students:upload_document', kwargs={'pk': student.id}), {'document_type': 'OTHER'})
        assert res_ht_up.status_code == 403

        # 4. Accountant & Teacher -> denied document access
        client.force_login(accountant)
        assert client.get(dl_url).status_code == 403

        client.force_login(teacher)
        assert client.get(dl_url).status_code == 403

        # 5. Parent requesting another child's document or photo -> denied 403
        client.force_login(parent)
        assert client.get(dl_url).status_code == 403
        photo_url_child2 = reverse('students:serve_photo', kwargs={'pk': student2.id})
        assert client.get(photo_url_child2).status_code == 403

        # Verify AuthEvent permission denied logs written
        denial_events = AuthEvent.objects.filter(event_type=AuthEvent.EVENT_PERMISSION_DENIED)
        assert denial_events.exists()

    def test_file_requested_under_wrong_student_id_fails(self, db_setup, client):
        admin = db_setup['users']['admin']
        student1 = db_setup['students'][0]
        student2 = db_setup['students'][1]

        doc1 = upload_student_document(student1, 'BIRTH_CERTIFICATE', SimpleUploadedFile("s1.pdf", create_test_pdf()), admin)

        # Attempt to access student1's doc under student2's URL path
        wrong_url = reverse('students:download_document', kwargs={'pk': student2.id, 'doc_id': doc1.id})
        client.force_login(admin)
        res = client.get(wrong_url)
        assert res.status_code == 404

    def test_download_response_headers(self, db_setup, client):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        pdf_file = SimpleUploadedFile("certificate.pdf", create_test_pdf(), content_type="application/pdf")
        doc = upload_student_document(student, 'BIRTH_CERTIFICATE', pdf_file, admin)

        dl_url = reverse('students:download_document', kwargs={'pk': student.id, 'doc_id': doc.id})
        client.force_login(admin)
        res = client.get(dl_url)

        assert res.status_code == 200
        assert res['Content-Type'] == 'application/pdf'
        assert 'attachment; filename="certificate.pdf"' in res['Content-Disposition']
        assert res['X-Content-Type-Options'] == 'nosniff'
        assert res['Content-Security-Policy'] == 'sandbox'
        assert res['Cache-Control'] == 'private, no-store'

    def test_direct_url_guessing_to_storage_fails(self, client):
        res1 = client.get('/media/private_media/secret.pdf')
        assert res1.status_code == 404

        res2 = client.get('/private_media/secret.pdf')
        assert res2.status_code == 404

    def test_archive_and_replace_documents(self, db_setup):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        doc1 = upload_student_document(student, 'BIRTH_CERTIFICATE', SimpleUploadedFile("v1.pdf", create_test_pdf()), admin)
        assert not doc1.is_archived

        # Replace document
        doc2 = replace_student_document(doc1, SimpleUploadedFile("v2.pdf", create_test_pdf()), admin)

        doc1.refresh_from_db()
        assert doc1.is_archived
        assert not doc2.is_archived
        assert StudentDocument.objects.filter(student=student).count() == 2
        assert StudentDocument.objects.filter(student=student, is_archived=False).count() == 1

        # Archive doc2
        archive_student_document(doc2, admin)
        doc2.refresh_from_db()
        assert doc2.is_archived
        assert StudentDocument.objects.filter(student=student, is_archived=False).count() == 0

        # File content preserved in storage
        storage = PrivateFileSystemStorage()
        assert storage.exists(doc1.file_path)
        assert storage.exists(doc2.file_path)

    def test_per_student_document_limit(self, db_setup, settings):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        settings.MAX_STUDENT_DOCUMENTS = 3

        for i in range(3):
            upload_student_document(student, 'OTHER', SimpleUploadedFile(f"doc_{i}.pdf", create_test_pdf()), admin)

        with pytest.raises(Exception, match="Maximum document limit"):
            upload_student_document(student, 'OTHER', SimpleUploadedFile("doc_4.pdf", create_test_pdf()), admin)

    def test_cleanup_orphan_files_dry_run_and_apply(self, db_setup, tmp_path, settings):
        private_dir = str(tmp_path / "test_private_media")
        settings.PRIVATE_MEDIA_ROOT = private_dir

        storage = PrivateFileSystemStorage(location=private_dir)

        # Create orphan file directly on disk in temp directory
        orphan_filename = "orphan_test_file.pdf"
        storage.save(orphan_filename, io.BytesIO(create_test_pdf()))
        assert storage.exists(orphan_filename)

        # Dry run management command
        out_dry = io.StringIO()
        call_command('cleanup_orphan_files', stdout=out_dry)
        dry_output = out_dry.getvalue()

        assert "CLEANUP ORPHAN FILES REPORT (DRY RUN)" in dry_output
        assert "Orphan files on disk" in dry_output
        assert orphan_filename in dry_output
        assert storage.exists(orphan_filename)  # Must NOT be deleted in dry run mode

        # Apply cleanup command
        out_apply = io.StringIO()
        call_command('cleanup_orphan_files', '--apply', stdout=out_apply)
        apply_output = out_apply.getvalue()

        assert "Cleanup complete" in apply_output
        assert not storage.exists(orphan_filename)  # Deleted with --apply flag

    def test_audit_rows_written_for_document_actions(self, db_setup, client):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        initial_count = AuditEvent.objects.count()

        # 1. Upload audit
        doc = upload_student_document(student, 'BIRTH_CERTIFICATE', SimpleUploadedFile("audit_test.pdf", create_test_pdf()), admin)
        assert AuditEvent.objects.filter(event_type='DOCUMENT_UPLOADED').exists()

        # 2. Download audit
        dl_url = reverse('students:download_document', kwargs={'pk': student.id, 'doc_id': doc.id})
        client.force_login(admin)
        client.get(dl_url)
        assert AuditEvent.objects.filter(event_type='DOCUMENT_DOWNLOADED').exists()

        # 3. Replace audit
        replace_student_document(doc, SimpleUploadedFile("v2.pdf", create_test_pdf()), admin)
        assert AuditEvent.objects.filter(event_type='DOCUMENT_REPLACED').exists()

        # 4. Archive audit
        archive_student_document(doc, admin)
        assert AuditEvent.objects.filter(event_type='DOCUMENT_ARCHIVED').exists()

    def test_profile_query_count_constant_with_and_without_documents(self, db_setup, client, django_assert_num_queries):
        admin = db_setup['users']['admin']
        student = db_setup['students'][0]

        profile_url = reverse('students:profile', kwargs={'pk': student.id})
        client.force_login(admin)

        # Pre-warm session
        client.get(profile_url)

        from django.test.utils import CaptureQueriesContext
        from django.db import connection

        # Capture baseline query count with 0 documents
        with CaptureQueriesContext(connection) as baseline_queries:
            res1 = client.get(profile_url)
            assert res1.status_code == 200

        baseline_count = len(baseline_queries)

        # Upload 5 documents
        for i in range(5):
            upload_student_document(student, 'OTHER', SimpleUploadedFile(f"doc_{i}.pdf", create_test_pdf()), admin)

        # Query count with 5 documents must match baseline_count exactly (no N+1 query regression)
        with django_assert_num_queries(baseline_count):
            res2 = client.get(profile_url)
            assert res2.status_code == 200




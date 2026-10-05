import datetime
from django.db import transaction
from django.core.exceptions import ValidationError
from django.conf import settings
from django.utils import timezone

from apps.core.services import record_audit_event
from apps.accounts.models import User, AuthEvent
from apps.accounts.permissions import RoleCode, user_has_any_role
from apps.accounts.services import record_auth_event
from apps.accounts.utils import normalize_phone_number
from apps.academics.models import Section, AcademicYear
from apps.students.models import (
    Student, Guardian, StudentGuardian, Enrollment, StudentStatus, EnrollmentStatus,
    StudentStatusChange, AdmissionCounter, StudentDocument, PromotionRun,
    CapacityOverrideRequest, CapacityOverrideStatus
)

_ROLLBACK_BLOCKERS = []


def register_rollback_blocker(blocker_func):
    """Register a callback function to check whether a promotion run can be safely rolled back."""
    if blocker_func not in _ROLLBACK_BLOCKERS:
        _ROLLBACK_BLOCKERS.append(blocker_func)


def can_rollback_promotion(promotion_run):
    """
    Check all registered rollback blockers (Section 5.3).
    Returns:
        (can_rollback: bool, reasons: list[str])
    """
    reasons = []
    for blocker in _ROLLBACK_BLOCKERS:
        res = blocker(promotion_run)
        if isinstance(res, tuple):
            is_blocked, blocker_reason = res
            if is_blocked:
                if isinstance(blocker_reason, (list, tuple)):
                    reasons.extend([r for r in blocker_reason if r])
                elif blocker_reason:
                    reasons.append(str(blocker_reason))
        elif isinstance(res, bool) and res:
            reasons.append("A registered rollback blocker prevented this rollback.")
    return (len(reasons) == 0), reasons


_PROFILE_TABS = []


def register_profile_tab(code, label, url_name, permission_check, order=100):
    """Register a dynamic profile tab for the student detail view per Section 9.3."""
    for idx, tab in enumerate(_PROFILE_TABS):
        if tab['code'] == code:
            _PROFILE_TABS[idx] = {
                'code': code,
                'label': label,
                'url_name': url_name,
                'permission_check': permission_check,
                'order': order,
            }
            return
    _PROFILE_TABS.append({
        'code': code,
        'label': label,
        'url_name': url_name,
        'permission_check': permission_check,
        'order': order,
    })
    _PROFILE_TABS.sort(key=lambda t: t['order'])


def get_registered_profile_tabs(user, student):
    """Retrieve registered profile tabs permitted for the given user and student."""
    visible = []
    for tab in _PROFILE_TABS:
        try:
            if tab['permission_check'](user, student):
                visible.append(tab)
        except Exception:
            pass
    return visible

ALLOWED_STATUS_TRANSITIONS = {
    StudentStatus.APPLICANT: [StudentStatus.ACTIVE, StudentStatus.WITHDRAWN],
    StudentStatus.ACTIVE: [StudentStatus.SUSPENDED, StudentStatus.TRANSFERRED, StudentStatus.GRADUATED, StudentStatus.WITHDRAWN],
    StudentStatus.SUSPENDED: [StudentStatus.ACTIVE, StudentStatus.WITHDRAWN, StudentStatus.TRANSFERRED],
    StudentStatus.WITHDRAWN: [StudentStatus.ACTIVE],
    StudentStatus.TRANSFERRED: [StudentStatus.ACTIVE],
    StudentStatus.GRADUATED: [],
}


@transaction.atomic
def generate_admission_number(academic_year):
    """Atomic sequence generator for student admission numbers using AdmissionCounter table row locking."""
    year_val = academic_year.start_date.year if isinstance(academic_year, AcademicYear) else int(academic_year)
    
    counter, _ = AdmissionCounter.objects.select_for_update().get_or_create(year=year_val)
    counter.last_sequence += 1
    counter.save()

    fmt = getattr(settings, 'ADMISSION_NUMBER_FORMAT', "ADM-{year}-{seq:04d}")
    return fmt.format(year=year_val, seq=counter.last_sequence)


@transaction.atomic
def update_student_status(student, new_status, reason="", actor=None):
    """Update student status with transition validation, enrollment closure, and status change auditing."""
    old_status = student.status

    if old_status == new_status:
        return student

    # Validate transition map
    allowed = ALLOWED_STATUS_TRANSITIONS.get(old_status, [])
    if new_status not in allowed:
        raise ValidationError(f"Invalid status transition from {old_status} to {new_status}.")

    # Rule: To become ACTIVE, student MUST have at least 1 guardian, 1 primary contact, and 1 active enrollment
    if new_status == StudentStatus.ACTIVE:
        guardians_count = student.student_guardians.count()
        if guardians_count == 0:
            raise ValidationError("A student must have at least one linked guardian before becoming Active.")
        
        primary_count = student.student_guardians.filter(is_primary_contact=True).count()
        if primary_count != 1:
            raise ValidationError("A student must have exactly one primary contact guardian before becoming Active.")

        active_enrollment = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).exists()
        if not active_enrollment:
            raise ValidationError("A student must have an active section enrollment before becoming Active.")

        # Assign admission number on final active confirmation if draft
        if not student.admission_number:
            active_enroll = student.enrollments.filter(status=EnrollmentStatus.ENROLLED).first()
            if active_enroll:
                student.admission_number = generate_admission_number(active_enroll.academic_year)

    # Rule: Transitioning to WITHDRAWN, TRANSFERRED, or GRADUATED closes active enrollment
    if new_status in [StudentStatus.WITHDRAWN, StudentStatus.TRANSFERRED, StudentStatus.GRADUATED]:
        today = timezone.now().date()
        close_enroll_status = EnrollmentStatus.WITHDRAWN if new_status != StudentStatus.GRADUATED else EnrollmentStatus.COMPLETED
        student.enrollments.filter(status=EnrollmentStatus.ENROLLED).update(
            status=close_enroll_status,
            end_date=today
        )

    student.status = new_status
    student.save()

    StudentStatusChange.objects.create(
        student=student,
        old_status=old_status,
        new_status=new_status,
        reason=reason,
        actor=actor
    )

    record_audit_event(
        request=None,
        event_type='STUDENT_STATUS_CHANGED',
        actor=actor,
        object_type='Student',
        object_id=student.id,
        metadata={'old_status': old_status, 'new_status': new_status, 'reason': reason}
    )

    return student


@transaction.atomic
def enroll_student_in_section(student, section, academic_year, start_date=None, capacity_override_reason="", capacity_override_by=None):
    """Enrolls a student into a section with concurrency row-locking capacity enforcement."""
    if start_date is None:
        start_date = timezone.now().date()

    if section.academic_year_id != academic_year.id:
        raise ValidationError("Section academic year must match enrollment academic year.")

    # Concurrency capacity enforcement using row locking on Section
    locked_section = Section.objects.select_for_update().get(id=section.id)

    active_count = Enrollment.objects.filter(section=locked_section, status=EnrollmentStatus.ENROLLED).count()

    if active_count >= locked_section.capacity:
        if not capacity_override_reason or not capacity_override_by:
            raise ValidationError(
                f"Section '{locked_section.name}' is at full capacity ({locked_section.capacity}). "
                "An Admin or Head Teacher capacity override with a recorded reason is required."
            )
        # Verify approver role
        if not user_has_any_role(capacity_override_by, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
            raise ValidationError("Only an Admin or Head Teacher can approve a section capacity override.")

    # Create active enrollment
    enrollment = Enrollment.objects.create(
        student=student,
        academic_year=academic_year,
        section=locked_section,
        status=EnrollmentStatus.ENROLLED,
        start_date=start_date,
        capacity_override_reason=capacity_override_reason or "",
        capacity_override_by=capacity_override_by if capacity_override_reason else None
    )

    return enrollment


@transaction.atomic
def create_parent_account_for_guardian(guardian, actor, confirmed_user_id=None):
    """Creates or links a Parent User account for a Guardian with explicit conflict confirmation handling."""
    normalized_phone = normalize_phone_number(guardian.phone_number)

    existing_user = User.objects.filter(phone_number=normalized_phone).first()

    if existing_user and not confirmed_user_id:
        return {
            'requires_confirmation': True,
            'existing_user': existing_user,
            'message': f"A User account with phone number '{normalized_phone}' already exists for {existing_user.get_full_name}. Confirm linking?"
        }

    if existing_user and str(existing_user.id) == str(confirmed_user_id):
        # Explicit confirmation approved by Registrar/Admin
        parent_role = RoleCode.PARENT
        from apps.accounts.models import Role
        role_obj = Role.objects.get(code=parent_role)
        existing_user.roles.add(role_obj)

        guardian.user = existing_user
        guardian.save()

        record_audit_event(
            request=None,
            event_type='PARENT_ACCOUNT_LINKED',
            actor=actor,
            object_type='Guardian',
            object_id=guardian.id,
            metadata={'action': 'link_existing_parent_account', 'user_id': str(existing_user.id)}
        )

        return {'requires_confirmation': False, 'linked_user': existing_user}

    # Create new user account
    temp_password = "TempPassword123!"
    from apps.accounts.services import create_user_account
    new_user = create_user_account(
        phone_number=normalized_phone,
        email=guardian.email,
        password=temp_password,
        first_name=guardian.full_name.split()[0],
        last_name=" ".join(guardian.full_name.split()[1:]) if " " in guardian.full_name else "Guardian",
        role_codes=[RoleCode.PARENT],
        must_change_password=True,
        is_staff=False
    )

    guardian.user = new_user
    guardian.save()

    return {'requires_confirmation': False, 'linked_user': new_user, 'temp_password': temp_password}


@transaction.atomic
def create_capacity_override_request(student, section, academic_year, requested_by, reason, request=None):
    """Creates a CapacityOverrideRequest when a section is at capacity. Student stays un-enrolled."""
    if not user_has_any_role(requested_by, [RoleCode.REGISTRAR, RoleCode.ADMIN]):
        raise ValidationError("Only Registrar or Admin can request a section capacity override.")

    override_req = CapacityOverrideRequest.objects.create(
        student=student,
        section=section,
        academic_year=academic_year,
        requested_by=requested_by,
        reason=reason,
        status=CapacityOverrideStatus.PENDING
    )

    record_audit_event(
        request=request,
        event_type='CAPACITY_OVERRIDE_REQUESTED',
        actor=requested_by,
        object_type='CapacityOverrideRequest',
        object_id=override_req.id,
        metadata={
            'student_id': str(student.id),
            'section_id': str(section.id),
            'reason': reason
        }
    )
    return override_req


@transaction.atomic
def decide_capacity_override_request(override_req, action, decided_by, decision_note="", request=None):
    """Approve or reject a CapacityOverrideRequest. A user can never approve their own request."""
    if override_req.status != CapacityOverrideStatus.PENDING:
        raise ValidationError("Capacity override request has already been decided.")

    # Rule: Registrar can never approve their own request
    if str(decided_by.id) == str(override_req.requested_by_id):
        raise ValidationError("A Registrar or requester can never approve their own capacity override request.")

    if not user_has_any_role(decided_by, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
        raise ValidationError("Only Admin or Head Teacher can approve or reject a capacity override.")

    if action == 'APPROVE':
        override_req.status = CapacityOverrideStatus.APPROVED
        override_req.decided_by = decided_by
        override_req.decision_note = decision_note
        override_req.save()

        # Perform actual enrollment using existing row-locking service
        enroll_student_in_section(
            student=override_req.student,
            section=override_req.section,
            academic_year=override_req.academic_year,
            capacity_override_reason=override_req.reason,
            capacity_override_by=decided_by
        )

        record_audit_event(
            request=request,
            event_type='CAPACITY_OVERRIDE_APPROVED',
            actor=decided_by,
            object_type='CapacityOverrideRequest',
            object_id=override_req.id,
            metadata={
                'student_id': str(override_req.student.id),
                'section_id': str(override_req.section.id),
                'decision_note': decision_note
            }
        )

    elif action == 'REJECT':
        override_req.status = CapacityOverrideStatus.REJECTED
        override_req.decided_by = decided_by
        override_req.decision_note = decision_note
        override_req.save()

        record_audit_event(
            request=request,
            event_type='CAPACITY_OVERRIDE_REJECTED',
            actor=decided_by,
            object_type='CapacityOverrideRequest',
            object_id=override_req.id,
            metadata={
                'student_id': str(override_req.student.id),
                'section_id': str(override_req.section.id),
                'decision_note': decision_note
            }
        )
    else:
        raise ValidationError(f"Invalid decision action '{action}'.")

    return override_req


def calculate_age_warning(date_of_birth, academic_year, grade_level):
    """Calculates student age on year start date and compares against grade min/max age limits."""
    if not date_of_birth or not academic_year or not grade_level:
        return None

    year_start = academic_year.start_date
    age = year_start.year - date_of_birth.year - ((year_start.month, year_start.day) < (date_of_birth.month, date_of_birth.day))

    warnings = []
    if grade_level.min_age_years and age < grade_level.min_age_years:
        warnings.append(f"Student age ({age} yrs) is below the recommended minimum age ({grade_level.min_age_years} yrs) for {grade_level.name}.")

    if grade_level.max_age_years and age > grade_level.max_age_years:
        warnings.append(f"Student age ({age} yrs) exceeds the recommended maximum age ({grade_level.max_age_years} yrs) for {grade_level.name}.")

    return {'age': age, 'warnings': warnings} if warnings else {'age': age, 'warnings': []}


@transaction.atomic
def save_student_applicant(student_data, guardian_data_list, actor=None):
    """Saves or updates a draft student APPLICANT. Holds no seat and assigns no admission number."""
    student_id = student_data.get('id')
    if student_id:
        student = Student.objects.select_for_update().get(id=student_id)
        for key, val in student_data.items():
            if key != 'id':
                setattr(student, key, val)
        student.save()
    else:
        student_data['status'] = StudentStatus.APPLICANT
        student = Student.objects.create(**student_data)

    # Link/create guardians
    for g_item in guardian_data_list:
        guardian_id = g_item.get('guardian_id')
        if guardian_id:
            guardian = Guardian.objects.get(id=guardian_id)
        else:
            guardian = Guardian.objects.create(
                full_name=g_item['full_name'],
                phone_number=g_item['phone_number'],
                email=g_item.get('email', ''),
                national_id_number=g_item.get('national_id_number', '')
            )
        
        StudentGuardian.objects.get_or_create(
            student=student,
            guardian=guardian,
            defaults={
                'relationship': g_item.get('relationship', 'GUARDIAN'),
                'is_primary_contact': g_item.get('is_primary_contact', False)
            }
        )

    return student


@transaction.atomic
def confirm_student_admission(student, section, academic_year, actor, capacity_override_reason=None, duplicate_acknowledged=False):
    """Atomically assigns admission number, enrolls in section, activates student, and logs duplicate audit if applicable."""
    # 1. Enroll in section (locking section for capacity)
    enrollment = enroll_student_in_section(
        student=student,
        section=section,
        academic_year=academic_year,
        start_date=timezone.now().date(),
        capacity_override_reason=capacity_override_reason,
        capacity_override_by=actor if capacity_override_reason else None
    )

    # 2. Update status to ACTIVE (triggers admission number generation)
    update_student_status(student, StudentStatus.ACTIVE, reason="Admission confirmed", actor=actor)

    if duplicate_acknowledged:
        record_audit_event(
            request=None,
            event_type='DUPLICATE_STUDENT_ACKNOWLEDGED',
            actor=actor,
            object_type='Student',
            object_id=student.id,
            metadata={'admission_number': student.admission_number}
        )

    return student, enrollment


def sanitize_csv_cell(value):
    """Sanitizes CSV cell string to prevent formula injection by prefixing =, +, -, @, tab, CR with single quote."""
    if value is None:
        return ""
    val_str = str(value)
    stripped = val_str.lstrip(' \t\r\n')
    if stripped.startswith(('=', '+', '-', '@', '\t', '\r')):
        return f"'{val_str}"
    return val_str


@transaction.atomic
def generate_students_csv_export(user, search_query='', grade_id=None, section_id=None, status=None, year_id=None):
    """Generates sanitized CSV text for Student Directory or Section Roster, auditing export action."""
    if not user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        raise ValidationError("Only Admin, Head Teacher, and Registrar roles can export CSV data.")

    from apps.students.selectors import get_directory_students_queryset
    qs = get_directory_students_queryset(user, search_query, grade_id, section_id, status, year_id)

    import csv
    import io
    output = io.StringIO()
    writer = csv.writer(output)

    # Header without sensitive fields (medical_alerts, notes, national_id_number excluded)
    headers = ["Admission Number", "First Name", "Last Name", "Gender", "Date of Birth", "Status", "Guardians"]
    writer.writerow([sanitize_csv_cell(h) for h in headers])

    count = 0
    for student in qs:
        count += 1
        guardians_str = "; ".join([f"{sg.guardian.full_name} ({sg.guardian.phone_number})" for sg in student.student_guardians.all()])
        row = [
            student.admission_number or "Pending",
            student.first_name,
            student.last_name,
            student.get_gender_display(),
            str(student.date_of_birth),
            student.get_status_display(),
            guardians_str
        ]
        writer.writerow([sanitize_csv_cell(cell) for cell in row])

    # Record Audit Event
    record_audit_event(
        request=None,
        event_type='CSV_EXPORT_GENERATED',
        actor=user,
        object_type='Student',
        metadata={
            'row_count': count,
            'filters': {'q': search_query, 'grade_id': str(grade_id), 'section_id': str(section_id), 'status': status, 'year_id': str(year_id)}
        }
    )

    return output.getvalue(), count


import os
import io
import uuid
import hashlib
import warnings
import magic
from PIL import Image, ImageOps
from django.core.files.base import ContentFile
from apps.core.storage import PrivateFileSystemStorage, UnsafeStoragePath, resolve_inside_root


def check_image_pixel_limit(content):
    """Reject an image whose header dimensions exceed settings.MAX_IMAGE_PIXELS.

    Image.open() is lazy: it parses the header only, so the size is known before any pixel
    data is decoded. The process-wide Image.MAX_IMAGE_PIXELS is never modified. Must be
    called inside a warnings.catch_warnings() block that escalates DecompressionBombWarning.
    """
    max_pixels = int(getattr(settings, 'MAX_IMAGE_PIXELS', 60_000_000))
    with Image.open(io.BytesIO(content)) as probe:
        width, height = probe.size
    if width * height > max_pixels:
        raise ValidationError(
            f"Image of {width}x{height} ({width * height:,} pixels) exceeds max pixels "
            f"limit of {max_pixels:,}."
        )
    return width, height


def scan_upload(content):
    """Production hook for scanning uploaded file content with an antivirus (e.g. ClamAV). No-op default."""
    pass


def sanitize_filename(filename):
    """Sanitize original filename by removing paths, control chars, null bytes, and whitespace."""
    if not filename:
        return "unnamed_file"
    filename = os.path.basename(str(filename))
    cleaned = "".join(c for c in filename if c.isalnum() or c in "._- ")
    cleaned = cleaned.strip(" .")
    return cleaned or "unnamed_file"


def validate_and_process_upload(uploaded_file, category='DOCUMENT'):
    """Validates file upload using libmagic, size constraints, Pillow image checks/EXIF stripping, and PDF security scanning."""
    if not uploaded_file:
        raise ValidationError("No file provided.")

    if hasattr(uploaded_file, 'read'):
        content = uploaded_file.read()
    else:
        content = uploaded_file

    if not content or len(content) == 0:
        raise ValidationError("Uploaded file is empty (0 bytes).")

    max_size = getattr(settings, 'MAX_UPLOAD_SIZE_BYTES', 5 * 1024 * 1024)
    if len(content) > max_size:
        raise ValidationError(f"File size ({len(content) / (1024*1024):.2f} MB) exceeds maximum allowed size ({max_size / (1024*1024):.1f} MB).")

    # Antivirus Hook
    scan_upload(content)

    # 1. Detect Mime Type using libmagic
    try:
        detected_mime = magic.from_buffer(content[:4096], mime=True)
    except Exception as e:
        raise ValidationError(f"Failed to detect file content type: {str(e)}")

    if category == 'PHOTO':
        allowed_mimes = {'image/jpeg', 'image/png'}
    else:
        allowed_mimes = {'application/pdf', 'image/jpeg', 'image/png'}

    if detected_mime not in allowed_mimes:
        raise ValidationError(f"Detected file content type '{detected_mime}' is not allowed.")

    # 2. Extension verification against detected mime
    orig_name = sanitize_filename(getattr(uploaded_file, 'name', 'file'))
    ext = os.path.splitext(orig_name)[1].lower()

    valid_exts = {
        'application/pdf': ['.pdf'],
        'image/jpeg': ['.jpg', '.jpeg'],
        'image/png': ['.png'],
    }
    allowed_exts_for_mime = valid_exts.get(detected_mime, [])
    if ext not in allowed_exts_for_mime:
        raise ValidationError(f"File extension '{ext}' does not match detected content type '{detected_mime}'.")

    # 3. Image validation & EXIF stripping for photos / decompression bomb protection.
    # Pillow's DecompressionBombWarning is escalated to an error for every decode step.
    # LOAD_TRUNCATED_IMAGES is deliberately left at its default (False).
    if detected_mime in ['image/jpeg', 'image/png']:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            try:
                check_image_pixel_limit(content)  # header only, before verify()/decode
                with Image.open(io.BytesIO(content)) as img:
                    img.verify()
            except ValidationError:
                raise
            except (Image.DecompressionBombWarning, Image.DecompressionBombError) as e:
                raise ValidationError(f"Image exceeds max pixels (decompression bomb guard): {str(e)}")
            except Exception as e:
                raise ValidationError(f"Invalid or corrupted image file (format error): {str(e)}")

            if category == 'PHOTO':
                try:
                    img_reopen = Image.open(io.BytesIO(content))
                    img_reopen = ImageOps.exif_transpose(img_reopen)

                    # Downscale photo to at most 1024 px on longest side
                    if max(img_reopen.width, img_reopen.height) > 1024:
                        img_reopen.thumbnail((1024, 1024), Image.Resampling.LANCZOS)

                    output = io.BytesIO()
                    fmt = 'PNG' if detected_mime == 'image/png' else 'JPEG'
                    if fmt == 'JPEG' and img_reopen.mode in ('RGBA', 'P'):
                        img_reopen = img_reopen.convert('RGB')

                    img_reopen.save(output, format=fmt, quality=90)
                    content = output.getvalue()
                except (Image.DecompressionBombWarning, Image.DecompressionBombError) as e:
                    raise ValidationError(f"Image exceeds max pixels (decompression bomb guard): {str(e)}")
                except Exception as e:
                    raise ValidationError(f"Failed to re-encode image file: {str(e)}")

    # 4. PDF validation & security scan
    elif detected_mime == 'application/pdf':
        if not content.startswith(b'%PDF-'):
            raise ValidationError("Invalid PDF header.")

        active_markers = [b'/JavaScript', b'/JS', b'/Launch', b'/OpenAction', b'/Encrypt']
        for marker in active_markers:
            if marker in content:
                raise ValidationError(f"PDF security check failed: contains disallowed marker '{marker.decode('utf-8', errors='ignore')}' or encryption.")

    # 5. Save to private storage with random UUID filename
    storage = PrivateFileSystemStorage()
    uuid_filename = f"{uuid.uuid4().hex}{ext}"
    try:
        resolve_inside_root(storage.location, uuid_filename)
    except UnsafeStoragePath:
        raise ValidationError("Path traversal attempt detected in storage path.")
    saved_rel_path = storage.save(uuid_filename, ContentFile(content))

    # Containment verification on the name the storage actually used
    try:
        resolve_inside_root(storage.location, saved_rel_path)
    except UnsafeStoragePath:
        storage.delete(saved_rel_path)
        raise ValidationError("Path traversal attempt detected in storage path.")

    sha256_hash = hashlib.sha256(content).hexdigest()

    return {
        'file_path': saved_rel_path,
        'original_filename': orig_name,
        'file_size': len(content),
        'sha256': sha256_hash,
        'detected_content_type': detected_mime
    }



@transaction.atomic
def upload_student_document(student, document_type, uploaded_file, user, request=None):
    """Uploads a StudentDocument into private storage with limit enforcement and audit logging."""
    if not user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
        raise ValidationError("Only Admin and Registrar can upload student documents.")

    max_docs = getattr(settings, 'MAX_STUDENT_DOCUMENTS', 20)
    active_count = StudentDocument.objects.filter(student=student, is_archived=False).count()
    if active_count >= max_docs:
        raise ValidationError(f"Maximum document limit ({max_docs}) reached for this student.")

    res = validate_and_process_upload(uploaded_file, category='DOCUMENT')

    doc = StudentDocument.objects.create(
        student=student,
        document_type=document_type,
        file_path=res['file_path'],
        original_filename=res['original_filename'],
        file_size=res['file_size'],
        sha256=res['sha256'],
        detected_content_type=res['detected_content_type'],
        is_archived=False,
        uploaded_by=user
    )

    record_audit_event(
        request=request,
        event_type='DOCUMENT_UPLOADED',
        actor=user,
        object_type='StudentDocument',
        object_id=doc.id,
        metadata={
            'student_id': str(student.id),
            'document_type': document_type,
            'original_filename': doc.original_filename
        }
    )
    return doc


@transaction.atomic
def replace_student_document(existing_doc, uploaded_file, user, request=None):
    """Replaces a StudentDocument by archiving the old record and creating a new active record."""
    if not user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
        raise ValidationError("Only Admin and Registrar can replace student documents.")

    existing_doc.is_archived = True
    existing_doc.save(update_fields=['is_archived'])

    new_doc = upload_student_document(
        student=existing_doc.student,
        document_type=existing_doc.document_type,
        uploaded_file=uploaded_file,
        user=user,
        request=request
    )

    record_audit_event(
        request=request,
        event_type='DOCUMENT_REPLACED',
        actor=user,
        object_type='StudentDocument',
        object_id=new_doc.id,
        metadata={
            'old_document_id': str(existing_doc.id),
            'student_id': str(existing_doc.student.id)
        }
    )
    return new_doc


@transaction.atomic
def archive_student_document(doc, user, request=None):
    """Archives a StudentDocument record. Never hard-deletes file or database row."""
    if not user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
        raise ValidationError("Only Admin and Registrar can archive student documents.")

    doc.is_archived = True
    doc.save(update_fields=['is_archived'])

    record_audit_event(
        request=request,
        event_type='DOCUMENT_ARCHIVED',
        actor=user,
        object_type='StudentDocument',
        object_id=doc.id,
        metadata={'student_id': str(doc.student.id)}
    )
    return doc


@transaction.atomic
def upload_student_photo(student, uploaded_file, user, request=None):
    """Uploads and normalizes a student photo into private storage with EXIF stripping."""
    if not user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
        raise ValidationError("Only Admin and Registrar can upload student photos.")

    res = validate_and_process_upload(uploaded_file, category='PHOTO')

    student.photo.name = res['file_path']
    student.save(update_fields=['photo'])

    record_audit_event(
        request=request,
        event_type='PHOTO_UPLOADED',
        actor=user,
        object_type='Student',
        object_id=student.id,
        metadata={'file_path': res['file_path']}
    )
    return student


# Promotion Engine Services (Stage 5)
from apps.students.promotion import (
    ExclusionReason,
    validate_year_rules,
    compute_world_fingerprint,
    compute_eligibility,
    get_next_grade_map,
    propose_sections_for_eligible,
    create_promotion_draft,
    refresh_promotion_draft,
    update_draft_item,
    bulk_assign_section,
    validate_draft,
    discard_promotion_draft,
    get_source_enrollment_close_date,
    bulk_change_student_status,
    execute_promotion,
    ROLLBACK_STATUS_TRANSITIONS,
    check_run_conflicts,
    check_can_rollback_run,
    rollback_promotion,
)





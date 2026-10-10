import secrets
import string
from datetime import date
from django.db import transaction, models
from django.db.models import Q
from django.core.exceptions import ValidationError, PermissionDenied
from django.conf import settings

from apps.core.services import record_audit_event
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode, user_has_any_role, user_has_permission, PermissionCode
from apps.accounts.services import create_user_account, deactivate_user
from apps.accounts.utils import normalize_phone_number
from apps.academics.models import Shift, Subject, Section, GradeLevelSubject, AcademicYear
from apps.students.services import validate_and_process_upload
from apps.staff.models import (
    StaffCategory, Position, StaffCounter, StaffMember, StaffStatus,
    SeparationReason, StaffStatusChange, ClassTeacherAssignment, SubjectTeacherAssignment,
    StaffShiftAssignment, StaffDocument
)

_SUBJECT_ASSIGNMENT_LISTENERS = []
_STAFF_CHANGE_BLOCKERS = []
_TEACHER_TODAY_SCHEDULE_PROVIDERS = []
_STAFF_PROFILE_TABS = []


def register_staff_profile_tab(code, label, url_name, permission_check, order=100):
    """
    Registers a profile tab to be dynamically rendered on the staff profile.
    - code: str identifier
    - label: str display label
    - url_name: str URL pattern name accepting pk=staff.id
    - permission_check: callable(user, staff) -> bool
    - order: int sorting order
    """
    global _STAFF_PROFILE_TABS
    _STAFF_PROFILE_TABS = [t for t in _STAFF_PROFILE_TABS if t['code'] != code]
    _STAFF_PROFILE_TABS.append({
        'code': code,
        'label': label,
        'url_name': url_name,
        'permission_check': permission_check,
        'order': order,
    })
    _STAFF_PROFILE_TABS.sort(key=lambda t: t['order'])


def get_registered_staff_profile_tabs(user, staff):
    """Returns the list of registered profile tabs permitted for (user, staff)."""
    allowed = []
    for tab in _STAFF_PROFILE_TABS:
        try:
            if tab['permission_check'](user, staff):
                allowed.append(tab)
        except Exception:
            pass
    return allowed


def register_subject_assignment_listener(listener):
    """
    Registers a listener for subject teacher assignments with two methods:
    - before(section, subject, new_staff) -> list of clash error messages
    - after(section, subject, old_staff, new_staff, actor)
    """
    if listener not in _SUBJECT_ASSIGNMENT_LISTENERS:
        _SUBJECT_ASSIGNMENT_LISTENERS.append(listener)


def register_staff_change_blocker(func):
    """
    Registers a blocker callback consulted on staff changes:
    - func('remove_shift', staff=staff, removed_shifts=removed_shifts) -> (blocked: bool, message: str)
    - func('status_change', staff=staff, new_status=new_status) -> dict with affected_count
    """
    if func not in _STAFF_CHANGE_BLOCKERS:
        _STAFF_CHANGE_BLOCKERS.append(func)


def register_teacher_today_schedule_provider(func):
    """Registers a provider callable(staff) returning today's schedule dict."""
    if func not in _TEACHER_TODAY_SCHEDULE_PROVIDERS:
        _TEACHER_TODAY_SCHEDULE_PROVIDERS.append(func)


def get_teacher_today_schedule_from_registry(staff):
    """Consults registered provider to fetch today's lessons for staff."""
    for provider in _TEACHER_TODAY_SCHEDULE_PROVIDERS:
        try:
            return provider(staff)
        except Exception:
            pass
    return None


class DuplicateStaffError(ValidationError):
    """Raised when duplicate staff records are detected and not acknowledged."""
    def __init__(self, duplicates):
        self.duplicates = duplicates
        messages = [d['reason'] for d in duplicates]
        super().__init__({'duplicate_warning': messages})


def generate_temporary_password(length=12):
    """Generates a secure temporary password meeting complexity requirements."""
    specials = "!@#$%^&*()-_=+"
    alphabet = string.ascii_letters + string.digits + specials
    while True:
        pwd = ''.join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pwd)
            and any(c.isupper() for c in pwd)
            and any(c.isdigit() for c in pwd)
            and any(c in specials for c in pwd)):
            return pwd


def find_duplicate_staff(first_name, last_name, date_of_birth=None, phone_number=None, exclude_id=None):
    """
    Duplicate detection for staff creation/updating:
    - Same first + last name and date of birth
    - Same phone number on another non-separated staff member
    """
    duplicates = []
    qs = StaffMember.objects.exclude(status__in=[StaffStatus.RESIGNED, StaffStatus.TERMINATED])
    if exclude_id:
        qs = qs.exclude(id=exclude_id)

    # Check 1: Same phone number
    if phone_number:
        try:
            norm_phone = normalize_phone_number(phone_number)
            phone_matches = qs.filter(phone_number=norm_phone)
            for s in phone_matches:
                duplicates.append({
                    'staff': s,
                    'reason': f"Matching phone number ({norm_phone}) with active staff {s.full_name} ({s.staff_number})"
                })
        except ValidationError:
            pass

    # Check 2: Same first + last name and date of birth
    if first_name and last_name and date_of_birth:
        name_dob_matches = qs.filter(
            first_name__iexact=first_name.strip(),
            last_name__iexact=last_name.strip(),
            date_of_birth=date_of_birth
        )
        for s in name_dob_matches:
            if not any(d['staff'].id == s.id for d in duplicates):
                duplicates.append({
                    'staff': s,
                    'reason': f"Matching name ({s.full_name}) and date of birth ({date_of_birth}) with staff {s.staff_number}"
                })

    return duplicates


@transaction.atomic
def create_staff_member(data, actor, acknowledged_duplicates=False, create_login=False, roles=None, request=None):
    """
    Creates a new staff member profile with field validation, atomic staff number generation,
    shift assignments, duplicate check, and audit event recording.
    """
    first_name = data.get('first_name', '').strip()
    last_name = data.get('last_name', '').strip()
    middle_name = data.get('middle_name', '').strip()
    preferred_name = data.get('preferred_name', '').strip()
    gender = data.get('gender')
    date_of_birth = data.get('date_of_birth')
    raw_phone = data.get('phone_number')
    raw_pos = data.get('position_id') or data.get('position')
    position_id = raw_pos.id if hasattr(raw_pos, 'id') else raw_pos
    hire_date = data.get('hire_date') or date.today()

    if not first_name or not last_name:
        raise ValidationError("First name and last name are required.")
    if not gender:
        raise ValidationError("Gender is required.")
    if not raw_phone:
        raise ValidationError("Phone number is required.")

    # Phone normalization using settings-configured default region
    default_region = getattr(settings, 'DEFAULT_PHONE_REGION', 'SO')
    normalized_phone = normalize_phone_number(raw_phone, default_region=default_region)

    # Position validation
    try:
        position = Position.objects.select_related('category').get(id=position_id, is_active=True)
    except (Position.DoesNotExist, ValueError, TypeError):
        raise ValidationError({'position': "A valid active position must be selected."})

    # Duplicate detection before saving
    duplicates = find_duplicate_staff(
        first_name=first_name,
        last_name=last_name,
        date_of_birth=date_of_birth,
        phone_number=normalized_phone
    )
    if duplicates and not acknowledged_duplicates:
        raise DuplicateStaffError(duplicates)

    # Validate shifts
    raw_shifts = data.get('shift_ids') or data.get('shifts') or []
    if hasattr(raw_shifts, '__iter__') and not isinstance(raw_shifts, (str, bytes)):
        shift_ids = [s.id if hasattr(s, 'id') else s for s in raw_shifts]
    else:
        shift_ids = [raw_shifts] if raw_shifts else []

    shifts = []
    if shift_ids:
        shifts = list(Shift.objects.filter(id__in=shift_ids, is_active=True))
        if len(shifts) != len(shift_ids):
            raise ValidationError({'shifts': "One or more selected shifts are invalid or inactive."})

    # Validate specialisations
    raw_specs = data.get('specialisation_ids') or data.get('specialisations') or []
    if hasattr(raw_specs, '__iter__') and not isinstance(raw_specs, (str, bytes)):
        specialisation_ids = [s.id if hasattr(s, 'id') else s for s in raw_specs]
    else:
        specialisation_ids = [raw_specs] if raw_specs else []

    specialisations = []
    if specialisation_ids:
        specialisations = list(Subject.objects.filter(id__in=specialisation_ids, is_active=True))

    # Generate staff number
    hire_year = hire_date.year if isinstance(hire_date, (date,)) else date.today().year
    staff_number = StaffCounter.next_staff_number(year=hire_year)

    staff = StaffMember.objects.create(
        staff_number=staff_number,
        first_name=first_name,
        middle_name=middle_name,
        last_name=last_name,
        preferred_name=preferred_name,
        gender=gender,
        date_of_birth=date_of_birth,
        national_id_number=data.get('national_id_number', '').strip(),
        phone_number=normalized_phone,
        alternate_phone=data.get('alternate_phone', '').strip(),
        email=data.get('email', '').strip(),
        home_address=data.get('home_address', '').strip(),
        emergency_contact_name=data.get('emergency_contact_name', '').strip(),
        emergency_contact_phone=data.get('emergency_contact_phone', '').strip(),
        emergency_contact_relationship=data.get('emergency_contact_relationship', '').strip(),
        internal_notes=data.get('internal_notes', '').strip(),
        qualification=data.get('qualification', '').strip(),
        position=position,
        employment_type=data.get('employment_type', 'FULL_TIME'),
        hire_date=hire_date,
        status=StaffStatus.ACTIVE,
    )

    if shifts:
        staff.shifts.set(shifts)
        for s in shifts:
            StaffShiftAssignment.objects.create(
                staff=staff,
                shift=s,
                start_date=hire_date if isinstance(hire_date, date) else date.today(),
                is_active=True
            )

    if specialisations:
        staff.specialisations.set(specialisations)

    # Audit duplicate acknowledgement if applicable
    if duplicates and acknowledged_duplicates:
        record_audit_event(
            request=request,
            event_type='STAFF_DUPLICATE_ACKNOWLEDGED',
            actor=actor,
            object_type='StaffMember',
            object_id=staff.id,
            metadata={
                'staff_number': staff.staff_number,
                'duplicate_reasons': [d['reason'] for d in duplicates]
            }
        )

    # Audit staff creation
    record_audit_event(
        request=request,
        event_type='STAFF_CREATED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'staff_number': staff.staff_number,
            'full_name': staff.full_name,
            'position': position.title,
            'category': position.category.name if position.category else '',
        }
    )

    # Optional login creation
    temp_password = None
    if create_login:
        login_roles = roles or ([position.default_role_code] if position.default_role_code else [])
        user, temp_password = create_login_for_staff(staff=staff, roles=login_roles, actor=actor, request=request)

    return staff, temp_password


@transaction.atomic
def update_staff_member(staff, data, actor, request=None):
    """
    Updates staff details with field permission checking, change auditing, and M2M updates.
    """
    changes = {}

    # Track position change
    new_position_id = data.get('position_id')
    if new_position_id and str(staff.position_id) != str(new_position_id):
        old_pos = staff.position.title
        new_pos = Position.objects.get(id=new_position_id, is_active=True)
        staff.position = new_pos
        changes['position'] = {'old': old_pos, 'new': new_pos.title}

    # Track hire_date change
    new_hire_date = data.get('hire_date')
    if new_hire_date and str(staff.hire_date) != str(new_hire_date):
        changes['hire_date'] = {'old': str(staff.hire_date), 'new': str(new_hire_date)}
        staff.hire_date = new_hire_date

    # Basic fields
    for field in ['first_name', 'middle_name', 'last_name', 'preferred_name', 'gender',
                  'date_of_birth', 'alternate_phone', 'email', 'home_address',
                  'qualification', 'employment_type']:
        if field in data:
            val = data[field]
            if getattr(staff, field) != val:
                setattr(staff, field, val)

    # Phone normalization
    if 'phone_number' in data and data['phone_number']:
        default_region = getattr(settings, 'DEFAULT_PHONE_REGION', 'SO')
        norm_phone = normalize_phone_number(data['phone_number'], default_region=default_region)
        if staff.phone_number != norm_phone:
            changes['phone_number'] = {'old': staff.phone_number, 'new': norm_phone}
            staff.phone_number = norm_phone

    # Sensitive fields permission handling (section 7)
    actor_roles = getattr(actor, '_cached_role_codes', None)
    if actor_roles is None and hasattr(actor, 'roles'):
        actor_roles = set(actor.roles.values_list('code', flat=True))
    elif actor_roles is None:
        actor_roles = set()

    is_admin = actor.is_superuser or RoleCode.ADMIN in actor_roles
    is_head_teacher = RoleCode.HEAD_TEACHER in actor_roles

    # Admin only can edit national_id_number
    if is_admin and 'national_id_number' in data:
        staff.national_id_number = data['national_id_number'].strip()

    # Admin and Head Teacher can edit emergency contacts and internal notes
    if (is_admin or is_head_teacher):
        for f in ['emergency_contact_name', 'emergency_contact_phone', 'emergency_contact_relationship', 'internal_notes']:
            if f in data:
                setattr(staff, f, data[f])

    staff.save()

    # Track shift changes
    if 'shift_ids' in data:
        new_shifts = list(Shift.objects.filter(id__in=data['shift_ids'], is_active=True))
        current_shifts = list(staff.shifts.all())
        removed_shifts = [s for s in current_shifts if s not in new_shifts]
        if removed_shifts:
            for blocker in _STAFF_CHANGE_BLOCKERS:
                is_blocked, reason = blocker('remove_shift', staff=staff, removed_shifts=removed_shifts)
                if is_blocked:
                    raise ValidationError({'shift_ids': reason})
        old_shift_names = [s.name for s in current_shifts]
        new_shift_names = [s.name for s in new_shifts]
        if set(old_shift_names) != set(new_shift_names):
            changes['shifts'] = {'old': old_shift_names, 'new': new_shift_names}
            staff.shifts.set(new_shifts)
            today = date.today()
            # Deactivate removed shift assignments
            staff.shift_assignments.filter(shift__in=removed_shifts, is_active=True).update(is_active=False, end_date=today)
            # Create or reactivate added shift assignments
            added_shifts = [s for s in new_shifts if s not in current_shifts]
            for s in added_shifts:
                sa = staff.shift_assignments.filter(shift=s).first()
                if sa:
                    sa.is_active = True
                    sa.start_date = today
                    sa.end_date = None
                    sa.save(update_fields=['is_active', 'start_date', 'end_date'])
                else:
                    StaffShiftAssignment.objects.create(staff=staff, shift=s, start_date=today, is_active=True)

    if 'specialisation_ids' in data:
        new_specs = list(Subject.objects.filter(id__in=data['specialisation_ids'], is_active=True))
        staff.specialisations.set(new_specs)

    # Record AuditEvent
    record_audit_event(
        request=request,
        event_type='STAFF_UPDATED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'staff_number': staff.staff_number,
            'changes': changes
        }
    )
    return staff


ALLOWED_STATUS_TRANSITIONS = {
    StaffStatus.ACTIVE: [StaffStatus.ON_LEAVE, StaffStatus.SUSPENDED, StaffStatus.RESIGNED, StaffStatus.TERMINATED],
    StaffStatus.ON_LEAVE: [StaffStatus.ACTIVE, StaffStatus.SUSPENDED, StaffStatus.RESIGNED, StaffStatus.TERMINATED],
    StaffStatus.SUSPENDED: [StaffStatus.ACTIVE, StaffStatus.ON_LEAVE, StaffStatus.RESIGNED, StaffStatus.TERMINATED],
    StaffStatus.RESIGNED: [],  # Only through reinstate_staff
    StaffStatus.TERMINATED: [],  # Only through reinstate_staff
}


@transaction.atomic
def update_staff_status(staff, new_status, reason, actor, separation_reason=None, effective_date=None, request=None):
    """
    Updates staff status enforcing transition rules:
    - SUSPENDED / ON_LEAVE: block login, keep assignments.
    - RESIGNED / TERMINATED: requires effective date and reason, ends active assignments,
      deactivates linked user account.
    - Transitions to ACTIVE: restores login access.
    """
    if not reason or not reason.strip():
        raise ValidationError({'reason': "A reason must be provided for status changes."})

    old_status = staff.status
    if new_status == old_status:
        return staff

    allowed = ALLOWED_STATUS_TRANSITIONS.get(old_status, [])
    if new_status not in allowed:
        if old_status in (StaffStatus.RESIGNED, StaffStatus.TERMINATED):
            raise ValidationError("Departed staff can only be reactivated through the Admin Rehire / Reinstatement procedure.")
        raise ValidationError(f"Invalid status transition from {old_status} to {new_status}.")

    eff_date = effective_date or date.today()

    # Rule: Resigned / Terminated
    if new_status in (StaffStatus.RESIGNED, StaffStatus.TERMINATED):
        if not separation_reason:
            raise ValidationError({'separation_reason': "A separation reason is required."})
        sep_reason = separation_reason
        staff.separation_reason = sep_reason
        staff.end_date = eff_date

        # In the SAME transaction: end every active ClassTeacherAssignment, SubjectTeacherAssignment, and StaffShiftAssignment
        staff.class_teacher_assignments.filter(is_active=True).update(is_active=False, end_date=eff_date)
        staff.subject_teacher_assignments.filter(is_active=True).update(is_active=False, end_date=eff_date)
        staff.shift_assignments.filter(is_active=True).update(is_active=False, end_date=eff_date)

        # Deactivate linked user login if present
        if staff.user:
            deactivate_user(
                user=staff.user,
                actor=actor,
                reason=f"Staff separated ({sep_reason}): {reason}",
                request=request
            )

    # Rule: Suspended / On Leave -> block login, KEEP assignments
    elif new_status in (StaffStatus.ON_LEAVE, StaffStatus.SUSPENDED):
        if staff.user:
            staff.user.is_active = False
            staff.user.save(update_fields=['is_active'])

    # Rule: Transitioning back to ACTIVE -> restore login access
    elif new_status == StaffStatus.ACTIVE:
        if staff.user:
            staff.user.is_active = True
            staff.user.save(update_fields=['is_active'])

    affected_entries_count = 0
    if new_status in (StaffStatus.ON_LEAVE, StaffStatus.SUSPENDED):
        for blocker in _STAFF_CHANGE_BLOCKERS:
            res = blocker('status_change', staff=staff, new_status=new_status)
            if isinstance(res, dict) and 'affected_count' in res:
                affected_entries_count = res['affected_count']
    staff.affected_entries_count = affected_entries_count

    staff.status = new_status
    staff.save()

    # Immutable status change log
    StaffStatusChange.objects.create(
        staff=staff,
        old_status=old_status,
        new_status=new_status,
        reason=reason,
        actor=actor
    )

    # Stage 6 AuditEvent
    record_audit_event(
        request=request,
        event_type='STAFF_STATUS_CHANGED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'old_status': old_status,
            'new_status': new_status,
            'reason': reason,
            'separation_reason': staff.separation_reason,
            'effective_date': str(eff_date),
            'staff_number': staff.staff_number,
            'affected_entries_count': affected_entries_count,
        }
    )
    return staff


@transaction.atomic
def create_login_for_staff(staff, roles, actor, confirmed_user_id=None, request=None):
    """
    Admin-only service to create or safely link a login User account for a staff member.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN]):
        raise PermissionDenied("Only Administrator can create staff login accounts.")

    if staff.user_id is not None:
        raise ValidationError("This staff member already has a login account.")

    # Identifier is staff phone number
    phone = staff.phone_number
    existing_user = User.objects.filter(phone_number=phone).first()

    if existing_user:
        if not confirmed_user_id or str(existing_user.id) != str(confirmed_user_id):
            # Prompt for confirmation with existing account details
            return {
                'conflict': True,
                'existing_user_id': str(existing_user.id),
                'name': existing_user.get_full_name,
                'roles': list(existing_user.roles.values_list('code', flat=True)),
            }, None

        # Confirmed link
        staff.user = existing_user
        staff.save(update_fields=['user'])

        # If roles provided, grant roles
        if roles:
            role_objs = Role.objects.filter(code__in=roles)
            existing_user.roles.add(*role_objs)
            if hasattr(existing_user, '_cached_role_codes'):
                delattr(existing_user, '_cached_role_codes')

        record_audit_event(
            request=request,
            event_type='STAFF_LOGIN_LINKED',
            actor=actor,
            object_type='StaffMember',
            object_id=staff.id,
            metadata={
                'user_id': str(existing_user.id),
                'phone_number': phone,
                'roles': roles or []
            }
        )
        return existing_user, None

    # No user exists -> create one with temporary password
    temp_password = generate_temporary_password(12)
    user = create_user_account(
        phone_number=phone,
        password=temp_password,
        first_name=staff.first_name,
        last_name=staff.last_name,
        email=staff.email or None,
        role_codes=roles,
        must_change_password=True,
        is_staff=True
    )

    staff.user = user
    staff.save(update_fields=['user'])

    record_audit_event(
        request=request,
        event_type='STAFF_LOGIN_CREATED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'user_id': str(user.id),
            'phone_number': phone,
            'roles': roles or []
        }
    )
    return user, temp_password


@transaction.atomic
def change_staff_roles(staff, roles, actor, request=None):
    """
    Admin-only service to update roles for a staff member's linked user account.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN]):
        raise PermissionDenied("Only Administrator can change staff roles.")

    if not staff.user:
        raise ValidationError("Staff member has no linked login account.")

    old_roles = list(staff.user.roles.values_list('code', flat=True))
    role_objs = Role.objects.filter(code__in=roles)
    staff.user.roles.set(role_objs)

    # Invalidate cached role codes
    if hasattr(staff.user, '_cached_role_codes'):
        delattr(staff.user, '_cached_role_codes')

    record_audit_event(
        request=request,
        event_type='STAFF_ROLES_CHANGED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'user_id': str(staff.user.id),
            'old_roles': old_roles,
            'new_roles': roles
        }
    )
    return staff.user


@transaction.atomic
def reinstate_staff(staff, hire_date, reason, actor, request=None):
    """
    Service to reinstate a staff member who previously RESIGNED or was TERMINATED.
    Restores ACTIVE status and restores linked user account access.
    Assignments must be re-created manually.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN]):
        raise PermissionDenied("Only Administrator can reinstate staff members.")

    if staff.status not in (StaffStatus.RESIGNED, StaffStatus.TERMINATED):
        raise ValidationError("Only departed staff members (Resigned / Terminated) can be reinstated.")

    if not reason or not reason.strip():
        raise ValidationError({'reason': "A reason must be provided for reinstating staff."})

    old_status = staff.status
    staff.status = StaffStatus.ACTIVE
    if hire_date:
        staff.hire_date = hire_date
    staff.end_date = None
    staff.separation_reason = None
    staff.save()

    # Restore linked login access if present
    if staff.user:
        staff.user.is_active = True
        staff.user.save(update_fields=['is_active'])

    StaffStatusChange.objects.create(
        staff=staff,
        old_status=old_status,
        new_status=StaffStatus.ACTIVE,
        reason=f"Reinstatement: {reason}",
        actor=actor
    )

    record_audit_event(
        request=request,
        event_type='STAFF_REINSTATED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'staff_number': staff.staff_number,
            'hire_date': str(staff.hire_date),
            'reason': reason
        }
    )
    return staff


def rehire_staff(staff, hire_date, reason, actor, request=None):
    """Alias for reinstate_staff."""
    return reinstate_staff(staff=staff, hire_date=hire_date, reason=reason, actor=actor, request=request)


def archive_staff_member(staff, actor, reason, request=None):
    """Archiving staff member (restricted to Admin, prohibited if user or assignments exist)."""
    if not (actor.is_superuser or user_has_any_role(actor, [RoleCode.ADMIN])):
        raise PermissionDenied("Only Administrators can archive staff members.")
    if staff.user:
        raise ValidationError("Staff member has a login account and cannot be archived.")
    if staff.class_teacher_assignments.exists() or staff.subject_teacher_assignments.exists():
        raise ValidationError("Staff member has teaching assignments and cannot be archived.")
    if staff.attendance_records.exists():
        raise ValidationError("Staff member has attendance record(s) exist and cannot be archived.")

    staff.status = StaffStatus.TERMINATED
    staff.separation_reason = SeparationReason.TERMINATED
    staff.end_date = date.today()
    staff.save()
    return staff


@transaction.atomic
def upload_staff_photo(staff, uploaded_file, actor, request=None):
    """
    Uploads and processes a photo for a staff member using the secured validation pipeline.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
        raise PermissionDenied("Only Admin and Head Teacher can upload staff photos.")

    res = validate_and_process_upload(uploaded_file, category='PHOTO')

    staff.photo = res['file_path']
    staff.save(update_fields=['photo'])

    record_audit_event(
        request=request,
        event_type='STAFF_PHOTO_UPLOADED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'staff_number': staff.staff_number,
            'file_path': res['file_path']
        }
    )
    return staff


@transaction.atomic
def assign_class_teacher(section, staff, actor, start_date=None, request=None):
    """
    Assigns an active teaching staff member as class teacher of a section with row-level locking.
    Replaces existing active class teacher atomically in the same transaction.
    Enforces:
    - Exactly one active class teacher per teacher per shift per academic year (DB + service).
    - Exactly one active class teacher per section (DB + service).
    - Teacher is assigned to section's shift.
    - Position category is TEACHING.
    """
    locked_sec = Section.objects.select_for_update().select_related('academic_year', 'shift').get(id=section.id)
    locked_staff = StaffMember.objects.select_for_update().select_related('position', 'position__category').get(id=staff.id)

    if locked_staff.status != StaffStatus.ACTIVE:
        raise ValidationError(f"Staff member {locked_staff.full_name} is not ACTIVE.")

    if not locked_staff.position or locked_staff.position.category.code != 'TEACHING':
        raise ValidationError(f"Staff member {locked_staff.full_name} is not in a TEACHING position.")

    # Check shift assignment
    staff_shift_ids = set(locked_staff.shifts.values_list('id', flat=True))
    staff_shift_ids.update(locked_staff.shift_assignments.filter(is_active=True).values_list('shift_id', flat=True))
    if locked_sec.shift_id not in staff_shift_ids:
        raise ValidationError(f"Staff member {locked_staff.full_name} does not work the {locked_sec.shift.name} shift.")

    if not locked_sec.is_active:
        raise ValidationError(f"Section {locked_sec.name} is not active.")

    if not locked_sec.academic_year.is_active:
        raise ValidationError(f"Academic year {locked_sec.academic_year.name} is archived.")

    # Rule: One active class-teacher assignment per teacher per shift per academic year
    existing_cta = ClassTeacherAssignment.objects.filter(
        staff=locked_staff,
        academic_year=locked_sec.academic_year,
        shift=locked_sec.shift,
        is_active=True
    ).exclude(section=locked_sec).first()

    if existing_cta:
        raise ValidationError(
            f"Teacher {locked_staff.full_name} is already active class teacher of {existing_cta.section.name} "
            f"in the {locked_sec.shift.name} shift for academic year {locked_sec.academic_year.name}."
        )

    # Replacement logic: If section already has an active class teacher, end old assignment
    old_cta = ClassTeacherAssignment.objects.filter(section=locked_sec, is_active=True).first()
    start = start_date or date.today()

    if old_cta:
        if old_cta.staff_id == locked_staff.id:
            return old_cta  # Already assigned to this section
        old_cta.is_active = False
        old_cta.end_date = start
        old_cta.save()

    new_cta = ClassTeacherAssignment.objects.create(
        section=locked_sec,
        staff=locked_staff,
        academic_year=locked_sec.academic_year,
        shift=locked_sec.shift,
        start_date=start,
        is_active=True,
        created_by=actor
    )

    record_audit_event(
        request=request,
        event_type='CLASS_TEACHER_REPLACED' if old_cta else 'CLASS_TEACHER_ASSIGNED',
        actor=actor,
        object_type='ClassTeacherAssignment',
        object_id=new_cta.id,
        metadata={
            'section_id': str(locked_sec.id),
            'section_name': str(locked_sec),
            'shift_name': locked_sec.shift.name,
            'academic_year': locked_sec.academic_year.name,
            'staff_id': str(locked_staff.id),
            'staff_name': locked_staff.full_name,
            'old_staff_name': old_cta.staff.full_name if old_cta else None
        }
    )
    return new_cta


@transaction.atomic
def assign_subject_teacher(section, subject, staff, actor, start_date=None, request=None):
    """
    Assigns an active teaching staff member to teach a subject in a section.
    Enforces:
    (a) Teacher is qualified for the subject (specialisations).
    (b) Teacher is assigned to the section's shift.
    (c) No duplicate active (section, subject) assignment exists (replaces atomically).
    NOTE: Does NOT block teaching multiple sections in the same shift.
    """
    locked_sec = Section.objects.select_for_update().select_related('grade_level', 'academic_year', 'shift').get(id=section.id)
    locked_staff = StaffMember.objects.select_for_update().select_related('position', 'position__category').get(id=staff.id)

    if locked_staff.status != StaffStatus.ACTIVE:
        raise ValidationError(f"Staff member {locked_staff.full_name} is not ACTIVE.")

    if not locked_staff.position or locked_staff.position.category.code != 'TEACHING':
        raise ValidationError(f"Staff member {locked_staff.full_name} is not in a TEACHING position.")

    if not locked_sec.is_active:
        raise ValidationError(f"Section {locked_sec.name} is not active.")

    if not locked_sec.academic_year.is_active:
        raise ValidationError(f"Academic year {locked_sec.academic_year.name} is archived.")

    # (1) Subject must be taught in that section's grade level (GradeLevelSubject)
    if not GradeLevelSubject.objects.filter(grade_level=locked_sec.grade_level, subject=subject).exists():
        raise ValidationError(f"Subject '{subject.name}' is not taught in {locked_sec.grade_level.name}.")

    # (2) Teacher is qualified for the subject (if specialisations are defined)
    if locked_staff.specialisations.exists() and not locked_staff.specialisations.filter(id=subject.id).exists():
        raise ValidationError(f"Teacher {locked_staff.full_name} is not qualified/specialised in {subject.name}.")

    # (3) Teacher is assigned to section's shift
    staff_shift_ids = set(locked_staff.shifts.values_list('id', flat=True))
    staff_shift_ids.update(locked_staff.shift_assignments.filter(is_active=True).values_list('shift_id', flat=True))
    if locked_sec.shift_id not in staff_shift_ids:
        raise ValidationError(f"Staff member {locked_staff.full_name} does not work the {locked_sec.shift.name} shift.")

    start = start_date or date.today()
    old_sta = SubjectTeacherAssignment.objects.filter(section=locked_sec, subject=subject, is_active=True).first()

    if old_sta and old_sta.staff_id == locked_staff.id:
        return old_sta

    # Consult assignment listeners before writing
    for listener in _SUBJECT_ASSIGNMENT_LISTENERS:
        if hasattr(listener, 'before'):
            clashes = listener.before(locked_sec, subject, locked_staff)
            if clashes:
                msg = " ".join(clashes) if isinstance(clashes, list) else str(clashes)
                raise ValidationError(msg)

    if old_sta:
        old_sta.is_active = False
        old_sta.end_date = start
        old_sta.save()

    new_sta = SubjectTeacherAssignment.objects.create(
        section=locked_sec,
        subject=subject,
        staff=locked_staff,
        start_date=start,
        is_active=True,
        created_by=actor
    )

    old_staff = old_sta.staff if old_sta else None
    for listener in _SUBJECT_ASSIGNMENT_LISTENERS:
        if hasattr(listener, 'after'):
            listener.after(locked_sec, subject, old_staff, locked_staff, actor)

    record_audit_event(
        request=request,
        event_type='SUBJECT_TEACHER_REPLACED' if old_sta else 'SUBJECT_TEACHER_ASSIGNED',
        actor=actor,
        object_type='SubjectTeacherAssignment',
        object_id=new_sta.id,
        metadata={
            'section_id': str(locked_sec.id),
            'section_name': str(locked_sec),
            'subject_id': str(subject.id),
            'subject_name': subject.name,
            'staff_id': str(locked_staff.id),
            'staff_name': locked_staff.full_name,
            'old_staff_name': old_sta.staff.full_name if old_sta else None
        }
    )
    return new_sta



@transaction.atomic
def assign_class_teacher_to_all_subjects(section, actor, request=None):
    """
    Primary-school convenience: Makes the active class teacher the subject teacher
    of every subject in the section's grade level that does not have an active teacher yet.
    Reports created and skipped assignments.
    """
    cta = ClassTeacherAssignment.objects.filter(section=section, is_active=True).select_related('staff').first()
    if not cta:
        raise ValidationError(f"Section '{section.name}' has no active class teacher.")

    class_teacher = cta.staff
    gl_subjects = GradeLevelSubject.objects.filter(grade_level=section.grade_level).select_related('subject')

    created = []
    skipped = []

    for gls in gl_subjects:
        has_active = SubjectTeacherAssignment.objects.filter(
            section=section, subject=gls.subject, is_active=True
        ).exists()

        if has_active:
            skipped.append({'subject': gls.subject.name, 'reason': 'Already has active teacher'})
        else:
            assign_subject_teacher(
                section=section,
                subject=gls.subject,
                staff=class_teacher,
                actor=actor,
                request=request
            )
            created.append({'subject': gls.subject.name})

    record_audit_event(
        request=request,
        event_type='CLASS_TEACHER_ASSIGNED_ALL_SUBJECTS',
        actor=actor,
        object_type='Section',
        object_id=section.id,
        metadata={
            'section_name': str(section),
            'class_teacher': class_teacher.full_name,
            'created_subjects': [c['subject'] for c in created],
            'skipped_subjects': skipped
        }
    )

    return {'created': created, 'skipped': skipped}


@transaction.atomic
def end_assignment(assignment, actor, reason="", request=None):
    """
    Ends one assignment without replacement (is_active False, end_date today, audited).
    """
    assignment.is_active = False
    assignment.end_date = date.today()
    assignment.save()

    is_class_teacher = isinstance(assignment, ClassTeacherAssignment)
    event_type = 'CLASS_TEACHER_ASSIGNMENT_ENDED' if is_class_teacher else 'SUBJECT_TEACHER_ASSIGNMENT_ENDED'

    metadata = {
        'assignment_id': str(assignment.id),
        'section_id': str(assignment.section_id),
        'section_name': str(assignment.section),
        'staff_id': str(assignment.staff_id),
        'staff_name': assignment.staff.full_name,
        'reason': reason
    }
    if not is_class_teacher:
        metadata['subject_id'] = str(assignment.subject_id)
        metadata['subject_name'] = assignment.subject.name

    record_audit_event(
        request=request,
        event_type=event_type,
        actor=actor,
        object_type=assignment.__class__.__name__,
        object_id=assignment.id,
        metadata=metadata
    )
    return assignment


@transaction.atomic
def preview_and_copy_assignments(source_year_id, target_year_id, actor, confirm=False, request=None):
    """
    Two-phase service (preview first, then confirm) to copy assignments from source year
    to target year by matching sections on (grade_level, name, shift).
    Never overwrites existing target assignments. Proposes carrying only valid staff.
    """
    if not user_has_any_role(actor, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER]):
        raise PermissionDenied("Only Administrator and Head Teacher can copy assignments.")

    source_year = AcademicYear.objects.get(id=source_year_id)
    target_year = AcademicYear.objects.get(id=target_year_id)

    # Map target sections by (grade_level_id, name, shift_id)
    target_sections = {
        (s.grade_level_id, s.name, s.shift_id): s
        for s in Section.objects.filter(academic_year=target_year, is_active=True).select_related('grade_level', 'shift')
    }

    # Fetch source active assignments
    source_ctas = ClassTeacherAssignment.objects.filter(
        section__academic_year=source_year, is_active=True
    ).select_related('section', 'staff__position', 'section__shift', 'section__grade_level')

    source_stas = SubjectTeacherAssignment.objects.filter(
        section__academic_year=source_year, is_active=True
    ).select_related('section', 'subject', 'staff__position', 'section__shift', 'section__grade_level')

    class_teacher_proposals = []
    subject_teacher_proposals = []
    unmapped_reasons = []

    # 1. Class Teachers
    for cta in source_ctas:
        key = (cta.section.grade_level_id, cta.section.name, cta.section.shift_id)
        target_sec = target_sections.get(key)
        if not target_sec:
            unmapped_reasons.append(
                f"Class teacher {cta.staff.full_name} for {cta.section}: No matching section in target year."
            )
            continue

        # Check existing assignment on target section
        if ClassTeacherAssignment.objects.filter(section=target_sec, is_active=True).exists():
            unmapped_reasons.append(
                f"Section {target_sec.name} ({target_sec.grade_level.name}, {target_sec.shift.name}) already has active class teacher."
            )
            continue

        # Validate staff
        staff = cta.staff
        if staff.status != StaffStatus.ACTIVE:
            unmapped_reasons.append(f"Teacher {staff.full_name} is no longer ACTIVE.")
            continue

        if not staff.shifts.filter(id=target_sec.shift_id).exists():
            unmapped_reasons.append(f"Teacher {staff.full_name} no longer works the {target_sec.shift.name} shift.")
            continue

        # Check if staff is already proposed or active in target year for this shift
        already_has_shift_section = ClassTeacherAssignment.objects.filter(
            staff=staff, section__academic_year=target_year, section__shift=target_sec.shift, is_active=True
        ).exists()
        already_proposed_in_shift = any(
            p['staff_id'] == staff.id and p['shift_id'] == target_sec.shift_id for p in class_teacher_proposals
        )
        if already_has_shift_section or already_proposed_in_shift:
            unmapped_reasons.append(f"Teacher {staff.full_name} is already assigned class teacher in target {target_sec.shift.name} shift.")
            continue

        class_teacher_proposals.append({
            'source_section': str(cta.section),
            'target_section_id': target_sec.id,
            'target_section_name': str(target_sec),
            'staff_id': staff.id,
            'staff_name': staff.full_name,
            'shift_id': target_sec.shift_id,
            'shift_name': target_sec.shift.name,
        })

    # 2. Subject Teachers
    for sta in source_stas:
        key = (sta.section.grade_level_id, sta.section.name, sta.section.shift_id)
        target_sec = target_sections.get(key)
        if not target_sec:
            continue

        if SubjectTeacherAssignment.objects.filter(section=target_sec, subject=sta.subject, is_active=True).exists():
            unmapped_reasons.append(
                f"Subject {sta.subject.name} in {target_sec}: Target section already has active teacher."
            )
            continue

        staff = sta.staff
        if staff.status != StaffStatus.ACTIVE:
            unmapped_reasons.append(f"Subject teacher {staff.full_name} is no longer ACTIVE.")
            continue

        if not staff.shifts.filter(id=target_sec.shift_id).exists():
            unmapped_reasons.append(f"Subject teacher {staff.full_name} no longer works {target_sec.shift.name} shift.")
            continue

        if not GradeLevelSubject.objects.filter(grade_level=target_sec.grade_level, subject=sta.subject).exists():
            unmapped_reasons.append(f"Subject {sta.subject.name} is no longer taught in {target_sec.grade_level.name}.")
            continue

        subject_teacher_proposals.append({
            'source_section': str(sta.section),
            'target_section_id': target_sec.id,
            'target_section_name': str(target_sec),
            'subject_id': sta.subject.id,
            'subject_name': sta.subject.name,
            'staff_id': staff.id,
            'staff_name': staff.full_name,
        })

    if not confirm:
        return {
            'class_teacher_proposals': class_teacher_proposals,
            'subject_teacher_proposals': subject_teacher_proposals,
            'unmapped_reasons': unmapped_reasons
        }

    # Execute copy
    created_ctas = 0
    created_stas = 0

    for prop in class_teacher_proposals:
        sec = Section.objects.get(id=prop['target_section_id'])
        stf = StaffMember.objects.get(id=prop['staff_id'])
        ClassTeacherAssignment.objects.create(
            section=sec,
            staff=stf,
            academic_year=sec.academic_year,
            shift=sec.shift,
            start_date=target_year.start_date,
            is_active=True,
            created_by=actor
        )
        created_ctas += 1

    for prop in subject_teacher_proposals:
        sec = Section.objects.get(id=prop['target_section_id'])
        sbj = Subject.objects.get(id=prop['subject_id'])
        stf = StaffMember.objects.get(id=prop['staff_id'])
        SubjectTeacherAssignment.objects.create(
            section=sec,
            subject=sbj,
            staff=stf,
            start_date=target_year.start_date,
            is_active=True,
            created_by=actor
        )
        created_stas += 1

    record_audit_event(
        request=request,
        event_type='ASSIGNMENTS_COPIED',
        actor=actor,
        object_type='AcademicYear',
        object_id=target_year.id,
        metadata={
            'source_year': source_year.name,
            'target_year': target_year.name,
            'class_teachers_copied': created_ctas,
            'subject_teachers_copied': created_stas,
        }
    )

    return {
        'class_teacher_count': created_ctas,
        'subject_teacher_count': created_stas,
        'unmapped_reasons': unmapped_reasons
    }


@transaction.atomic
def assign_staff_shift(staff, shift, actor, start_date=None, request=None):
    """Assigns an active shift to a staff member (Morning, Afternoon, Both)."""
    start = start_date or date.today()
    assignment, created = StaffShiftAssignment.objects.get_or_create(
        staff=staff,
        shift=shift,
        defaults={'is_active': True, 'start_date': start}
    )
    if not created and not assignment.is_active:
        assignment.is_active = True
        assignment.start_date = start
        assignment.end_date = None
        assignment.save(update_fields=['is_active', 'start_date', 'end_date'])

    staff.shifts.add(shift)

    record_audit_event(
        request=request,
        event_type='STAFF_SHIFT_ASSIGNED',
        actor=actor,
        object_type='StaffShiftAssignment',
        object_id=assignment.id,
        metadata={
            'staff_number': staff.staff_number,
            'shift_name': shift.name,
        }
    )
    return assignment


@transaction.atomic
def remove_staff_shift(staff, shift, actor, request=None):
    """Ends an active shift assignment for a staff member."""
    # Check blockers
    for blocker in _STAFF_CHANGE_BLOCKERS:
        is_blocked, reason = blocker('remove_shift', staff=staff, removed_shifts=[shift])
        if is_blocked:
            raise ValidationError(reason)

    today = date.today()
    StaffShiftAssignment.objects.filter(staff=staff, shift=shift, is_active=True).update(
        is_active=False,
        end_date=today
    )
    staff.shifts.remove(shift)

    record_audit_event(
        request=request,
        event_type='STAFF_SHIFT_REMOVED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'staff_number': staff.staff_number,
            'shift_name': shift.name,
        }
    )


@transaction.atomic
def link_staff_user_account(staff, target_user, actor, request=None):
    """
    Links a staff member profile to an existing User account.
    Requires staff.link_account permission.
    Rejects linking to superusers or admin role accounts.
    """
    from apps.accounts.permissions import PermissionCode
    if not actor.is_superuser and not user_has_permission(actor, PermissionCode.STAFF_LINK_ACCOUNT):
        raise PermissionDenied("You do not have permission to link staff user accounts.")

    if target_user.is_superuser:
        raise ValidationError("Cannot link a staff profile to a superuser account.")

    if hasattr(target_user, 'roles') and target_user.roles.filter(code=RoleCode.ADMIN).exists():
        raise ValidationError("Cannot link a staff profile to an administrator account.")

    if hasattr(target_user, 'is_staff') and target_user.is_staff and target_user.is_superuser:
        raise ValidationError("Cannot link a staff profile to an administrator account.")

    if StaffMember.objects.filter(user=target_user).exclude(id=staff.id).exists():
        raise ValidationError("This user account is already linked to another staff member.")

    staff.user = target_user
    staff.save(update_fields=['user'])

    record_audit_event(
        request=request,
        event_type='STAFF_USER_LINKED',
        actor=actor,
        object_type='StaffMember',
        object_id=staff.id,
        metadata={
            'staff_number': staff.staff_number,
            'user_id': str(target_user.id),
            'username': getattr(target_user, 'phone_number', str(target_user)),
        }
    )
    return staff


@transaction.atomic
def upload_staff_document(staff, uploaded_file, document_type, actor, request=None):
    """
    Uploads a private staff document with file size, extension, and storage validation.
    """
    import os
    from apps.core.storage import PrivateFileSystemStorage

    valid_types = [t[0] for t in StaffDocument.DOCUMENT_TYPES]
    if document_type not in valid_types:
        raise ValidationError({'document_type': f"Invalid document type '{document_type}'."})

    max_size = 10 * 1024 * 1024  # 10 MB
    if uploaded_file.size > max_size:
        raise ValidationError("File size exceeds 10MB limit.")

    allowed_exts = {'.pdf', '.jpg', '.jpeg', '.png', '.webp', '.doc', '.docx'}
    ext = os.path.splitext(uploaded_file.name)[1].lower()
    if ext not in allowed_exts:
        raise ValidationError(f"File extension '{ext}' is not permitted.")

    storage = PrivateFileSystemStorage()
    sub_path = f"staff_documents/{staff.id}/{secrets.token_hex(6)}_{uploaded_file.name}"
    saved_path = storage.save(sub_path, uploaded_file)

    doc = StaffDocument.objects.create(
        staff=staff,
        document_type=document_type,
        file_path=saved_path,
        file_name=os.path.basename(saved_path),
        original_filename=uploaded_file.name,
        file_size=uploaded_file.size,
        mime_type=getattr(uploaded_file, 'content_type', 'application/octet-stream') or 'application/octet-stream',
        uploaded_by=actor
    )

    record_audit_event(
        request=request,
        event_type='STAFF_DOCUMENT_UPLOADED',
        actor=actor,
        object_type='StaffDocument',
        object_id=doc.id,
        metadata={
            'staff_number': staff.staff_number,
            'document_type': document_type,
            'original_filename': uploaded_file.name,
            'file_size': uploaded_file.size,
        }
    )
    return doc


@transaction.atomic
def archive_staff_document(document, actor, request=None):
    """Soft-archives a staff document."""
    from django.utils import timezone
    document.is_archived = True
    document.archived_at = timezone.now()
    document.archived_by = actor
    document.save(update_fields=['is_archived', 'archived_at', 'archived_by'])

    record_audit_event(
        request=request,
        event_type='STAFF_DOCUMENT_ARCHIVED',
        actor=actor,
        object_type='StaffDocument',
        object_id=document.id,
        metadata={
            'staff_number': document.staff.staff_number,
            'document_type': document.document_type,
            'original_filename': document.original_filename,
        }
    )
    return document


def mask_sensitive_audit_data(metadata):
    """
    Masks national ID, emergency contact fields and internal notes in audit metadata.
    """
    if not isinstance(metadata, dict):
        return metadata

    masked = metadata.copy()
    sensitive_keys = {
        'national_id_number', 'emergency_contact_name',
        'emergency_contact_phone', 'emergency_contact_relationship',
        'internal_notes'
    }

    # Mask in direct keys
    for k in sensitive_keys:
        if k in masked and masked[k]:
            val = str(masked[k])
            if k == 'national_id_number':
                masked[k] = ('*' * max(0, len(val) - 3)) + val[-3:] if len(val) > 3 else '***'
            elif 'phone' in k:
                masked[k] = val[:3] + '***' + val[-2:] if len(val) > 5 else '***'
            else:
                masked[k] = '***CONFIDENTIAL***'

    # Mask inside changes dict if present
    if 'changes' in masked and isinstance(masked['changes'], dict):
        masked_changes = {}
        for field, change in masked['changes'].items():
            if field in sensitive_keys:
                masked_changes[field] = {
                    'old': '***CONFIDENTIAL***',
                    'new': '***CONFIDENTIAL***',
                }
            else:
                masked_changes[field] = change
        masked['changes'] = masked_changes

    return masked


def get_staff_audit_trail(staff, user):
    """
    Queries existing Stage 6 central AuditEvent entries for a staff member,
    masking sensitive fields if the requesting user lacks staff.view_sensitive permission.
    """
    from apps.core.models import AuditEvent
    from apps.accounts.permissions import PermissionCode
    has_sensitive = user.is_superuser or user_has_permission(user, PermissionCode.STAFF_VIEW_SENSITIVE)

    events = AuditEvent.objects.filter(
        object_type__in=['StaffMember', 'ClassTeacherAssignment', 'SubjectTeacherAssignment', 'StaffDocument', 'StaffShiftAssignment'],
    ).filter(
        models.Q(object_id=staff.id) |
        models.Q(metadata__staff_number=staff.staff_number) |
        models.Q(metadata__staff_id=str(staff.id))
    ).select_related('actor').order_by('-timestamp')[:50]

    trail = []
    for evt in events:
        meta = evt.metadata or {}
        if not has_sensitive:
            meta = mask_sensitive_audit_data(meta)
        trail.append({
            'event': evt,
            'timestamp': evt.timestamp,
            'event_type': evt.event_type,
            'actor': evt.actor,
            'metadata': meta,
            'details': meta,
        })
    return trail



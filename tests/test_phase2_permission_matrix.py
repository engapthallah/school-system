import datetime
import pytest
from django.urls import get_resolver, reverse
from django.test import Client

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
from apps.attendance.models import (
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
    SchoolClosure,
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceStatus,
    StaffSessionStatus,
)
from apps.staff.models import (
    StaffMember,
    Position,
    StaffCategory,
    StaffStatus,
    ClassTeacherAssignment,
    SubjectTeacherAssignment,
)
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, EnrollmentStatus
from apps.timetable.models import (
    TimetableEntry,
    TeachingDay,
    Period,
    PeriodKind,
)


@pytest.fixture
def matrix_env(db):
    """Fixture providing populated data for testing all URL patterns."""
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    registrar_role, _ = Role.objects.get_or_create(code=RoleCode.REGISTRAR, defaults={'name': 'Registrar'})
    accountant_role, _ = Role.objects.get_or_create(code=RoleCode.ACCOUNTANT, defaults={'name': 'Accountant'})
    parent_role, _ = Role.objects.get_or_create(code=RoleCode.PARENT, defaults={'name': 'Parent'})

    # 1. Admin
    admin_user = User.objects.create_user(phone_number='+252615990001', password='Password123!', first_name='Admin', last_name='User', must_change_password=False)
    admin_user.roles.add(admin_role)

    # 2. Head Teacher
    ht_user = User.objects.create_user(phone_number='+252615990002', password='Password123!', first_name='Head', last_name='Teacher', must_change_password=False)
    ht_user.roles.add(ht_role)

    # 3. Assigned Teacher
    assigned_teacher_user = User.objects.create_user(phone_number='+252615990003', password='Password123!', first_name='Assigned', last_name='Teacher', must_change_password=False)
    assigned_teacher_user.roles.add(teacher_role)

    # 4. Unassigned Teacher
    unassigned_teacher_user = User.objects.create_user(phone_number='+252615990004', password='Password123!', first_name='Unassigned', last_name='Teacher', must_change_password=False)
    unassigned_teacher_user.roles.add(teacher_role)

    # 5. Registrar
    registrar_user = User.objects.create_user(phone_number='+252615990005', password='Password123!', first_name='Registrar', last_name='User', must_change_password=False)
    registrar_user.roles.add(registrar_role)

    # 6. Accountant
    accountant_user = User.objects.create_user(phone_number='+252615990006', password='Password123!', first_name='Accountant', last_name='User', must_change_password=False)
    accountant_user.roles.add(accountant_role)

    # 7. Parent
    parent_user = User.objects.create_user(phone_number='+252615990007', password='Password123!', first_name='Parent', last_name='User', must_change_password=False)
    parent_user.roles.add(parent_role)

    # 8. Linked Staff Non-Staff (Accountant with linked StaffMember record)
    linked_staff_user = User.objects.create_user(phone_number='+252615990008', password='Password123!', first_name='Accountant', last_name='WithStaff', must_change_password=False)
    linked_staff_user.roles.add(accountant_role)

    shift = Shift.objects.create(name='Morning Matrix', code='MORN_MAT', start_time=datetime.time(7, 30), end_time=datetime.time(12, 30), is_active=True)
    ay = AcademicYear.objects.create(name='2025/2026 Matrix', start_date=datetime.date(2025, 9, 1), end_date=datetime.date(2026, 6, 30), is_current=True)
    gl = GradeLevel.objects.create(name='Grade 1 Matrix', short_code='G1_MAT', order=1)
    section = Section.objects.create(name='1A', grade_level=gl, academic_year=ay, shift=shift)
    subject = Subject.objects.create(name='Math Matrix', code='MATH_MAT')
    GradeLevelSubject.objects.get_or_create(grade_level=gl, subject=subject)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    cat_admin, _ = StaffCategory.objects.get_or_create(code='ADMINISTRATIVE', defaults={'name': 'Administrative'})
    pos_teach = Position.objects.create(title='Teacher Position', category=cat_teach)
    pos_admin = Position.objects.create(title='Accountant Position', category=cat_admin)

    # Staff record for Assigned Teacher
    staff_assigned = StaffMember.objects.create(
        user=assigned_teacher_user,
        staff_number='STF-MAT-01',
        first_name='Assigned',
        last_name='Staff',
        phone_number='+252615990003',
        hire_date=datetime.date(2025, 1, 1),
        position=pos_teach,
        status=StaffStatus.ACTIVE
    )
    staff_assigned.shifts.add(shift)

    # Staff record for Unassigned Teacher
    staff_unassigned = StaffMember.objects.create(
        user=unassigned_teacher_user,
        staff_number='STF-MAT-02',
        first_name='Unassigned',
        last_name='Staff',
        phone_number='+252615990004',
        hire_date=datetime.date(2025, 1, 1),
        position=pos_teach,
        status=StaffStatus.ACTIVE
    )
    staff_unassigned.shifts.add(shift)

    # Staff record for Linked Staff (Accountant)
    staff_linked = StaffMember.objects.create(
        user=linked_staff_user,
        staff_number='STF-MAT-03',
        first_name='Accountant',
        last_name='Staff',
        phone_number='+252615990008',
        hire_date=datetime.date(2025, 1, 1),
        position=pos_admin,
        status=StaffStatus.ACTIVE
    )
    staff_linked.shifts.add(shift)

    # Assign Assigned Teacher as Class Teacher for Section
    class_assign = ClassTeacherAssignment.objects.create(
        section=section,
        staff=staff_assigned,
        is_active=True,
        created_by=admin_user
    )

    subj_assign = SubjectTeacherAssignment.objects.create(
        section=section,
        subject=subject,
        staff=staff_assigned,
        is_active=True,
        created_by=admin_user
    )

    for day in range(7):
        TeachingDay.objects.update_or_create(weekday=day, defaults={'is_teaching': (day in [0, 1, 2, 3])})

    period = Period.objects.create(
        shift=shift,
        name='Period 1',
        kind=PeriodKind.LESSON,
        order=1,
        start_time=datetime.time(8, 0),
        end_time=datetime.time(8, 45),
        is_active=True
    )

    timetable_entry = TimetableEntry.objects.create(
        section=section,
        subject=subject,
        period=period,
        weekday=0,
        staff=staff_assigned,
        is_active=True,
        created_by=admin_user,
        academic_year=ay,
        start_time=period.start_time,
        end_time=period.end_time
    )

    student = Student.objects.create(
        first_name='Ali',
        last_name='Matrix',
        gender='MALE',
        date_of_birth=datetime.date(2018, 1, 1)
    )
    guardian = Guardian.objects.create(
        user=parent_user,
        full_name='Parent Matrix',
        phone_number='+252615990007',
    )
    StudentGuardian.objects.create(
        student=student,
        guardian=guardian,
        relationship='MOTHER',
        is_primary_contact=True
    )
    enrollment = Enrollment.objects.create(
        student=student,
        section=section,
        academic_year=ay,
        start_date=datetime.date(2025, 9, 1),
        status=EnrollmentStatus.ENROLLED
    )

    student_session = AttendanceSession.objects.create(
        section=section,
        shift=section.shift,
        academic_year=section.academic_year,
        date=datetime.date(2026, 3, 2),
        opened_by=admin_user,
        status=SessionStatus.DRAFT,
        roster_count=1
    )
    student_record = AttendanceRecord.objects.create(
        session=student_session,
        student=student,
        status=AttendanceStatus.PRESENT,
        marked_by=admin_user
    )

    staff_session = StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 3, 2),
        shift=shift,
        opened_by=admin_user,
        status=StaffSessionStatus.OPEN,
        roster_count=3,
        unmarked_count=3
    )
    staff_record = StaffAttendanceRecord.objects.create(
        session=staff_session,
        staff=staff_assigned,
        status=StaffAttendanceStatus.PRESENT,
        marked_by=admin_user
    )
    staff_unassigned_record = StaffAttendanceRecord.objects.create(
        session=staff_session,
        staff=staff_unassigned,
        status=StaffAttendanceStatus.UNMARKED
    )

    user_to_deactivate = User.objects.create_user(
        phone_number='+252615990099',
        password='Password123!',
        first_name='Deact',
        last_name='User',
        must_change_password=False
    )
    staff_to_deactivate = StaffMember.objects.create(
        user=user_to_deactivate,
        staff_number='STF-MAT-99',
        first_name='Deact',
        last_name='Staff',
        phone_number='+252615990099',
        hire_date=datetime.date(2025, 1, 1),
        position=pos_teach,
        status=StaffStatus.ACTIVE
    )
    staff_to_deactivate.shifts.add(shift)

    closure = SchoolClosure.objects.create(
        start_date=datetime.date(2026, 4, 1),
        end_date=datetime.date(2026, 4, 2),
        reason='Matrix Holiday',
        shift=shift,
        created_by=admin_user,
        is_active=True
    )

    from django.core.files.base import ContentFile
    from apps.core.storage import PrivateFileSystemStorage
    from apps.staff.models import StaffDocument
    storage = PrivateFileSystemStorage()
    file_path = storage.save('staff_documents/test.pdf', ContentFile(b'%PDF-1.4 sample content'))
    staff_doc = StaffDocument.objects.create(
        staff=staff_assigned,
        document_type='CONTRACT',
        original_filename='test_contract.pdf',
        file_path=file_path,
        file_size=30,
        uploaded_by=admin_user,
        is_archived=False
    )

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'assigned_teacher_user': assigned_teacher_user,
        'unassigned_teacher_user': unassigned_teacher_user,
        'registrar_user': registrar_user,
        'accountant_user': accountant_user,
        'parent_user': parent_user,
        'linked_staff_user': linked_staff_user,
        'shift': shift,
        'ay': ay,
        'gl': gl,
        'section': section,
        'subject': subject,
        'staff_assigned': staff_assigned,
        'staff_unassigned': staff_unassigned,
        'staff_linked': staff_linked,
        'staff_to_deactivate': staff_to_deactivate,
        'staff_doc': staff_doc,
        'class_assign': class_assign,
        'subj_assign': subj_assign,
        'period': period,
        'timetable_entry': timetable_entry,
        'student': student,
        'enrollment': enrollment,
        'student_session': student_session,
        'student_record': student_record,
        'staff_session': staff_session,
        'staff_record': staff_record,
        'staff_unassigned_record': staff_unassigned_record,
        'closure': closure,
        'date_str': '2026-03-02',
    }


# ==============================================================================
# CONSOLIDATED DATA-DRIVEN PERMISSION MATRIX
# ==============================================================================
MATRIX_SPEC = [
    # --- Academics (Shift screens) ---
    {
        'url_name': 'academics:create_shift',
        'method': 'POST',
        'kwargs': lambda env: {},
        'post_data': lambda env: {'name': 'New Shift Matrix', 'code': 'NEW_SHIFT_M', 'order': 2},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'academics:edit_shift',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['shift'].id},
        'post_data': lambda env: {'name': 'Updated Shift Matrix', 'code': 'MORN_MAT', 'order': 1},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'academics:archive_shift',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['shift'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },

    # --- Staff App ---
    {
        'url_name': 'staff:directory',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:create',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:export_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:profile',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:edit',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:update_status',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_unassigned'].id},
        'post_data': lambda env: {'new_status': 'ACTIVE', 'reason': 'Test transition'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:serve_photo',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 404, 'HEAD_TEACHER': 404,
            'ASSIGNED_TEACHER': 404, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:upload_photo',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_unassigned'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:create_login',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_unassigned'].id},
        'post_data': lambda env: {'roles': ['TEACHER']},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 403,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:change_roles',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'post_data': lambda env: {'roles': ['TEACHER']},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 403,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:deactivate_user',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_to_deactivate'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 403,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:assignments',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:assign_class_teacher',
        'method': 'POST',
        'kwargs': lambda env: {},
        'post_data': lambda env: {'section_id': str(env['section'].id), 'staff_id': str(env['staff_unassigned'].id)},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:assign_subject_teacher',
        'method': 'POST',
        'kwargs': lambda env: {},
        'post_data': lambda env: {'section_id': str(env['section'].id), 'staff_id': str(env['staff_unassigned'].id), 'subject_id': str(env['subject'].id)},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:assign_all_subjects',
        'method': 'POST',
        'kwargs': lambda env: {},
        'post_data': lambda env: {'section_id': str(env['section'].id), 'staff_id': str(env['staff_unassigned'].id)},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:end_assignment',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['class_assign'].id},
        'post_data': lambda env: {'type': 'class', 'reason': 'Testing end'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:copy_assignments_preview',
        'method': 'GET',
        'kwargs': lambda env: {},
        'query_params': lambda env: f"?source_year={env['ay'].id}&target_year={env['ay'].id}",
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:copy_assignments_confirm',
        'method': 'POST',
        'kwargs': lambda env: {},
        'post_data': lambda env: {'source_year_id': str(env['ay'].id), 'target_year_id': str(env['ay'].id)},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:my_classes',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 403, 'HEAD_TEACHER': 403,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 200,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 200
        }
    },
    {
        'url_name': 'staff:my_profile',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 302, 'UNASSIGNED_TEACHER': 302,
            'REGISTRAR': 302, 'ACCOUNTANT': 302, 'PARENT': 302, 'LINKED_STAFF_NON_STAFF': 302
        }
    },
    {
        'url_name': 'staff:reinstate',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_to_deactivate'].id},
        'post_data': lambda env: {'reason': 'Reinstating staff member', 'hire_date': '2026-01-01'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:upload_document',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'post_data': lambda env: {'document_type': 'CONTRACT'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:archive_document',
        'method': 'POST',
        'kwargs': lambda env: {'staff_pk': env['staff_assigned'].id, 'doc_pk': env['staff_doc'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:serve_document',
        'method': 'GET',
        'kwargs': lambda env: {'staff_pk': env['staff_assigned'].id, 'doc_pk': env['staff_doc'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 403,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:link_account',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['staff_unassigned'].id},
        'post_data': lambda env: {'user_id': str(env['parent_user'].id)},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:reports',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:export_distribution_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:export_workload_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:export_unassigned_sections_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'staff:export_unassigned_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },

    # --- Timetable App ---
    {
        'url_name': 'timetable:home',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:teaching_days',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:periods',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:period_generator',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:weekly_loads',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:sections',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 200,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_detail',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['section'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_print',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['section'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_cell_modal',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['section'].id, 'weekday': 0, 'period_id': env['period'].id},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_place',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['section'].id},
        'post_data': lambda env: {'weekday': 1, 'period_id': str(env['period'].id), 'subject_id': str(env['subject'].id)},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_move',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['section'].id},
        'post_data': lambda env: {'entry_id': str(env['timetable_entry'].id), 'new_weekday': 2, 'new_period_id': str(env['period'].id)},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_remove',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['section'].id},
        'post_data': lambda env: {'entry_id': str(env['timetable_entry'].id)},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_clear',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['section'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_copy',
        'method': 'POST',
        'kwargs': lambda env: {'pk': env['section'].id},
        'post_data': lambda env: {'source_year_id': str(env['ay'].id), 'confirm': 'true'},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:section_export_csv',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['section'].id},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:teacher_detail',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:teacher_export_csv',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 403, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:teacher_workload',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:my_timetable',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 403, 'HEAD_TEACHER': 403,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 200,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'timetable:attention',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },

    # --- Student Attendance & Closures ---
    {
        'url_name': 'attendance:dashboard',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:today',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 200,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:take',
        'method': 'GET',
        'kwargs': lambda env: {'section_id': env['section'].id, 'date_str': env['date_str']},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 200,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:mark_student',
        'method': 'POST',
        'kwargs': lambda env: {'section_id': env['section'].id, 'date_str': env['date_str']},
        'post_data': lambda env: {'student_id': str(env['student'].id), 'status': 'PRESENT'},
        'expected': {
            'ANONYMOUS': 401, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:mark_all',
        'method': 'POST',
        'kwargs': lambda env: {'section_id': env['section'].id, 'date_str': env['date_str']},
        'post_data': lambda env: {'status': 'PRESENT'},
        'expected': {
            'ANONYMOUS': 401, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:refresh_roster',
        'method': 'POST',
        'kwargs': lambda env: {'section_id': env['section'].id, 'date_str': env['date_str']},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 401, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:submit',
        'method': 'POST',
        'kwargs': lambda env: {'section_id': env['section'].id, 'date_str': env['date_str']},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:correct_record',
        'method': 'POST',
        'kwargs': lambda env: {'record_id': env['student_record'].id},
        'post_data': lambda env: {'status': 'LATE', 'reason': 'Correcting record reason'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 400, 'UNASSIGNED_TEACHER': 400,
            'REGISTRAR': 400, 'ACCOUNTANT': 400, 'PARENT': 400, 'LINKED_STAFF_NON_STAFF': 400
        }
    },
    {
        'url_name': 'attendance:section_report',
        'method': 'GET',
        'kwargs': lambda env: {'section_id': env['section'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:section_report_csv',
        'method': 'GET',
        'kwargs': lambda env: {'section_id': env['section'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:concerns',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:concerns_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:closures',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:closure_deactivate',
        'method': 'POST',
        'kwargs': lambda env: {'closure_id': env['closure'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:student_attendance_tab',
        'method': 'GET',
        'kwargs': lambda env: {'student_id': env['student'].id},
        'expected': {
            'ANONYMOUS': 401, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 200, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:student_tab',
        'method': 'GET',
        'kwargs': lambda env: {'student_id': env['student'].id},
        'expected': {
            'ANONYMOUS': 401, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 200, 'ACCOUNTANT': 403, 'PARENT': 200, 'LINKED_STAFF_NON_STAFF': 403
        }
    },

    # --- Staff Attendance URLs ---
    {
        'url_name': 'attendance:staff_dashboard',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_open_special_day',
        'method': 'POST',
        'kwargs': lambda env: {},
        'post_data': lambda env: {'date': '2026-03-06', 'shift_id': str(env['shift'].id), 'reason': 'Special Sports Day'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_take_attendance',
        'method': 'GET',
        'kwargs': lambda env: {'date_str': env['date_str'], 'shift_id': env['shift'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_mark_htmx',
        'method': 'POST',
        'kwargs': lambda env: {'date_str': env['date_str'], 'shift_id': env['shift'].id, 'staff_id': env['staff_unassigned'].id},
        'post_data': lambda env: {'status': 'PRESENT', 'check_in_time': '07:45'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_mark_all_htmx',
        'method': 'POST',
        'kwargs': lambda env: {'date_str': env['date_str'], 'shift_id': env['shift'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_refresh_roster_htmx',
        'method': 'POST',
        'kwargs': lambda env: {'date_str': env['date_str'], 'shift_id': env['shift'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_submit',
        'method': 'POST',
        'kwargs': lambda env: {'date_str': env['date_str'], 'shift_id': env['shift'].id},
        'post_data': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_correct_record',
        'method': 'POST',
        'kwargs': lambda env: {'record_id': env['staff_record'].id},
        'post_data': lambda env: {'status': 'LATE', 'reason': 'Correcting record', 'check_in_time': '08:00'},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 302, 'HEAD_TEACHER': 302,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_range_report',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_range_report_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_concerns',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_concerns_csv',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_member_attendance',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:staff_member_tab',
        'method': 'GET',
        'kwargs': lambda env: {'pk': env['staff_assigned'].id},
        'expected': {
            'ANONYMOUS': 401, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 403, 'UNASSIGNED_TEACHER': 403,
            'REGISTRAR': 403, 'ACCOUNTANT': 403, 'PARENT': 403, 'LINKED_STAFF_NON_STAFF': 403
        }
    },
    {
        'url_name': 'attendance:my_attendance',
        'method': 'GET',
        'kwargs': lambda env: {},
        'expected': {
            'ANONYMOUS': 302, 'ADMIN': 200, 'HEAD_TEACHER': 200,
            'ASSIGNED_TEACHER': 200, 'UNASSIGNED_TEACHER': 200,
            'REGISTRAR': 200, 'ACCOUNTANT': 200, 'PARENT': 200, 'LINKED_STAFF_NON_STAFF': 200
        }
    },
]


def test_coverage_of_all_phase2_url_patterns():
    """Verify that EVERY URL pattern across apps/staff, apps/timetable, apps/attendance,

    and the shift screens of apps/academics is explicitly represented in MATRIX_SPEC.
    Fails if any URL pattern is missing from the table.
    """
    resolver = get_resolver()
    registered_names = set()

    for ns, val in resolver.namespace_dict.items():
        if ns in ('staff', 'timetable', 'attendance'):
            for name in val[1].reverse_dict.keys():
                if isinstance(name, str):
                    registered_names.add(f"{ns}:{name}")

    # Academics shift URLs
    shift_urls = {'academics:create_shift', 'academics:edit_shift', 'academics:archive_shift'}
    registered_names.update(shift_urls)

    table_names = {entry['url_name'] for entry in MATRIX_SPEC}

    missing_from_table = registered_names - table_names
    assert not missing_from_table, f"Missing URL patterns in permission matrix table: {missing_from_table}"


@pytest.mark.parametrize("entry", MATRIX_SPEC, ids=lambda e: e['url_name'])
def test_matrix_role_permissions(entry, matrix_env):
    """Data-driven test evaluating each URL pattern in MATRIX_SPEC against all 9 roles."""
    url_name = entry['url_name']
    method = entry['method']
    kwargs = entry['kwargs'](matrix_env)
    query_str = entry.get('query_params', lambda env: '')(matrix_env)
    url = reverse(url_name, kwargs=kwargs) + query_str
    expected_map = entry['expected']
    post_data = entry.get('post_data', lambda env: {})(matrix_env)

    roles = [
        ('ANONYMOUS', None),
        ('ADMIN', matrix_env['admin_user']),
        ('HEAD_TEACHER', matrix_env['ht_user']),
        ('ASSIGNED_TEACHER', matrix_env['assigned_teacher_user']),
        ('UNASSIGNED_TEACHER', matrix_env['unassigned_teacher_user']),
        ('REGISTRAR', matrix_env['registrar_user']),
        ('ACCOUNTANT', matrix_env['accountant_user']),
        ('PARENT', matrix_env['parent_user']),
        ('LINKED_STAFF_NON_STAFF', matrix_env['linked_staff_user']),
    ]

    for role_name, user in roles:
        # Reset mutable states for isolation across roles
        matrix_env['student_record'].status = AttendanceStatus.PRESENT
        matrix_env['student_record'].save(update_fields=['status'])
        matrix_env['staff_record'].status = StaffAttendanceStatus.PRESENT
        matrix_env['staff_unassigned_record'].status = StaffAttendanceStatus.UNMARKED
        matrix_env['staff_unassigned_record'].check_in_time = None
        matrix_env['staff_unassigned_record'].save(update_fields=['status', 'check_in_time'])
        if matrix_env['staff_to_deactivate'].user:
            matrix_env['staff_to_deactivate'].user.is_active = True
            matrix_env['staff_to_deactivate'].user.save(update_fields=['is_active'])
        matrix_env['staff_to_deactivate'].status = StaffStatus.TERMINATED
        matrix_env['staff_to_deactivate'].save(update_fields=['status'])
        matrix_env['staff_doc'].is_archived = False
        matrix_env['staff_doc'].save(update_fields=['is_archived'])
        matrix_env['staff_unassigned'].user = matrix_env['unassigned_teacher_user']
        matrix_env['staff_unassigned'].save(update_fields=['user'])

        client = Client()
        if user:
            client.force_login(user)

        expected_status = expected_map[role_name]

        if method == 'GET':
            resp = client.get(url)
        else:
            resp = client.post(url, post_data)

        assert resp.status_code == expected_status, (
            f"URL '{url_name}' ({method}) for role '{role_name}': expected {expected_status}, got {resp.status_code}"
        )


def test_csrf_protection_on_all_post_endpoints(matrix_env):
    """Verify that every POST endpoint in MATRIX_SPEC requires CSRF token and rejects requests without one."""
    post_entries = [e for e in MATRIX_SPEC if e['method'] == 'POST']
    admin_user = matrix_env['admin_user']

    for entry in post_entries:
        url_name = entry['url_name']
        kwargs = entry['kwargs'](matrix_env)
        url = reverse(url_name, kwargs=kwargs)

        # Client with enforce_csrf_checks=True
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.get('/accounts/login/', HTTP_HOST='localhost')
        csrf_client.force_login(admin_user)

        # POST without CSRF token must return 403 Forbidden
        resp = csrf_client.post(url, {}, HTTP_HOST='localhost')
        assert resp.status_code == 403, (
            f"POST endpoint '{url_name}' did not enforce CSRF protection! Got status {resp.status_code}"
        )

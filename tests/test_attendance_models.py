import datetime
import pytest
from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.db import connection, transaction, IntegrityError, DatabaseError
from django.db.migrations.loader import MigrationLoader
from django.db.models import ProtectedError
from django.utils import timezone

from apps.accounts.models import User
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.attendance.admin import (
    SchoolClosureAdmin,
    AttendanceSessionAdmin,
    AttendanceRecordAdmin,
    AttendanceCorrectionAdmin,
)
from apps.attendance.models import (
    SchoolClosure,
    AttendanceSession,
    AttendanceRecord,
    AttendanceCorrection,
    AttendanceStatus,
    SessionStatus,
)
from apps.core.clock import get_today
from apps.students.models import Student


@pytest.fixture
def test_setup(db):
    user = User.objects.create_user(
        phone_number='+252615111111',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    shift = Shift.objects.create(name='Morning Shift', code='MORN', start_time='07:30', end_time='12:30')
    year = AcademicYear.objects.create(
        name='2026-2027',
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2027, 6, 30),
        is_active=True
    )
    grade = GradeLevel.objects.create(name='Grade 1', short_code='G1', order=1)
    section = Section.objects.create(
        name='Grade 1A',
        grade_level=grade,
        academic_year=year,
        shift=shift,
        capacity=35
    )
    student = Student.objects.create(
        first_name='Ali',
        last_name='Farah',
        admission_number='ADM-2026-0001',
        date_of_birth=datetime.date(2018, 1, 1),
        gender='M',
        status='ENROLLED'
    )
    return {
        'user': user,
        'shift': shift,
        'year': year,
        'section': section,
        'student': student,
    }


def test_clock_get_today():
    today = get_today()
    assert isinstance(today, datetime.date)
    assert today == timezone.localdate()


def test_school_closure_check_constraint(test_setup):
    user = test_setup['user']
    # Valid closure: end_date >= start_date
    closure = SchoolClosure.objects.create(
        start_date=datetime.date(2026, 10, 1),
        end_date=datetime.date(2026, 10, 3),
        reason='Eid Holiday',
        created_by=user
    )
    assert closure.id is not None
    assert closure.is_active is True
    assert closure.history.count() == 1

    # Invalid closure: end_date < start_date
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            SchoolClosure.objects.create(
                start_date=datetime.date(2026, 10, 5),
                end_date=datetime.date(2026, 10, 2),
                reason='Invalid Dates',
                created_by=user
            )


def test_attendance_session_unique_section_date(test_setup):
    user = test_setup['user']
    section = test_setup['section']
    session_date = datetime.date(2026, 10, 5)

    session = AttendanceSession.objects.create(
        section=section,
        date=session_date,
        opened_by=user,
        status=SessionStatus.OPEN
    )
    assert session.status == SessionStatus.OPEN
    assert session.roster_count == 0

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AttendanceSession.objects.create(
                section=section,
                date=session_date,
                opened_by=user,
                status=SessionStatus.OPEN
            )


def test_attendance_record_unique_session_student(test_setup):
    user = test_setup['user']
    section = test_setup['section']
    student = test_setup['student']
    session_date = datetime.date(2026, 10, 5)

    session = AttendanceSession.objects.create(
        section=section,
        date=session_date,
        opened_by=user
    )

    rec = AttendanceRecord.objects.create(
        session=session,
        student=student,
        status=AttendanceStatus.PRESENT,
        marked_by=user
    )
    assert rec.status == AttendanceStatus.PRESENT

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AttendanceRecord.objects.create(
                session=session,
                student=student,
                status=AttendanceStatus.ABSENT,
                marked_by=user
            )


def test_attendance_correction_append_only_and_db_trigger(test_setup):
    user = test_setup['user']
    section = test_setup['section']
    student = test_setup['student']
    session = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 10, 5),
        opened_by=user
    )
    rec = AttendanceRecord.objects.create(
        session=session,
        student=student,
        status=AttendanceStatus.PRESENT,
        marked_by=user
    )

    corr = AttendanceCorrection.objects.create(
        record=rec,
        old_status=AttendanceStatus.PRESENT,
        new_status=AttendanceStatus.ABSENT,
        reason='Student arrived then left sick',
        actor=user
    )
    assert corr.id is not None

    # 1. save() on existing row raises PermissionError
    with pytest.raises(PermissionError):
        corr.reason = 'Changed reason'
        corr.save()

    # 2. delete() raises PermissionError
    with pytest.raises(PermissionError):
        corr.delete()

    # 3. queryset.update() raises DatabaseError via DB trigger
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AttendanceCorrection.objects.filter(id=corr.id).update(reason='Bulk update')

    # 4. queryset.delete() raises DatabaseError via DB trigger
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            AttendanceCorrection.objects.filter(id=corr.id).delete()

    # 5. Raw SQL UPDATE raises DatabaseError
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE attendance_attendancecorrection SET reason = 'SQL UPDATE' WHERE id = %s",
                    [str(corr.id)]
                )

    # 6. Raw SQL DELETE raises DatabaseError
    with pytest.raises(DatabaseError):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM attendance_attendancecorrection WHERE id = %s",
                    [str(corr.id)]
                )


def test_migration_order_attendance_0002_trigger():
    loader = MigrationLoader(connection)
    att_0002_key = ('attendance', '0002_append_only_triggers')
    att_0001_key = ('attendance', '0001_initial')
    core_0002_key = ('core', '0002_append_only_triggers')

    assert att_0002_key in loader.graph.nodes
    att_node = loader.graph.node_map[att_0002_key]
    parent_keys = [parent.key for parent in att_node.parents]

    assert att_0001_key in parent_keys
    assert core_0002_key in parent_keys

    plan = loader.graph.forwards_plan(att_0002_key)
    assert att_0001_key in plan
    assert plan.index(att_0001_key) < plan.index(att_0002_key)


def test_attendance_admin_read_only(rf, test_setup):
    site = AdminSite()
    user = test_setup['user']
    request = rf.get('/admin/')
    request.user = user

    admins = [
        SchoolClosureAdmin(SchoolClosure, site),
        AttendanceSessionAdmin(AttendanceSession, site),
        AttendanceRecordAdmin(AttendanceRecord, site),
        AttendanceCorrectionAdmin(AttendanceCorrection, site),
    ]

    for model_admin in admins:
        assert model_admin.has_add_permission(request) is False
        assert model_admin.has_change_permission(request) is False
        assert model_admin.has_delete_permission(request) is False
        actions = model_admin.get_actions(request)
        assert 'delete_selected' not in actions


def test_user_foreign_keys_protected(test_setup):
    user = test_setup['user']
    section = test_setup['section']
    student = test_setup['student']

    session = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 10, 5),
        opened_by=user
    )

    with pytest.raises(ProtectedError):
        user.delete()

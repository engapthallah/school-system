import datetime
import pytest
from django.conf import settings
from django.contrib.admin.sites import AdminSite
from django.db import connection, transaction, IntegrityError, DatabaseError
from django.db.migrations.loader import MigrationLoader

from apps.accounts.models import User
from apps.academics.models import Shift
from apps.attendance.admin import (
    StaffAttendanceSessionAdmin,
    StaffAttendanceRecordAdmin,
    StaffAttendanceCorrectionAdmin,
)
from apps.attendance.models import (
    StaffAttendanceSession,
    StaffAttendanceRecord,
    StaffAttendanceCorrection,
    StaffAttendanceStatus,
    StaffSessionStatus,
)
from apps.staff.models import StaffMember, Position, StaffCategory


@pytest.fixture
def staff_setup(db):
    user = User.objects.create_user(
        phone_number='+252615999999',
        password='Password123!',
        first_name='Admin',
        last_name='User'
    )
    shift = Shift.objects.create(name='Morning Shift', code='MORN', start_time='07:30', end_time='12:30')
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    position = Position.objects.create(
        title='Primary Teacher',
        category=cat_teach
    )
    staff1 = StaffMember.objects.create(
        user=None,
        staff_number='STF-2026-0001',
        first_name='Hassan',
        last_name='Warsame',
        phone_number='+252615000001',
        position=position,
        hire_date=datetime.date(2026, 9, 1),
        status='ACTIVE'
    )
    staff1.shifts.add(shift)
    staff2 = StaffMember.objects.create(
        user=None,
        staff_number='STF-2026-0002',
        first_name='Amina',
        last_name='Yusuf',
        phone_number='+252615000002',
        position=position,
        hire_date=datetime.date(2026, 9, 1),
        status='ACTIVE'
    )
    staff2.shifts.add(shift)
    return {
        'user': user,
        'shift': shift,
        'staff1': staff1,
        'staff2': staff2,
    }


def test_staff_attendance_session_constraints(staff_setup):
    user = staff_setup['user']
    shift = staff_setup['shift']
    session_date = datetime.date(2026, 10, 5)

    # Valid session
    session = StaffAttendanceSession.objects.create(
        date=session_date,
        shift=shift,
        opened_by=user,
        status=StaffSessionStatus.OPEN
    )
    assert session.id is not None
    assert session.status == StaffSessionStatus.OPEN

    # Duplicate session for same (date, shift) rejected
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffAttendanceSession.objects.create(
                date=session_date,
                shift=shift,
                opened_by=user
            )

    # Special day with empty reason rejected by check constraint
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffAttendanceSession.objects.create(
                date=datetime.date(2026, 10, 6),
                shift=shift,
                opened_by=user,
                is_special_day=True,
                special_day_reason=''
            )

    # Special day with valid reason accepted
    special_session = StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 10, 6),
        shift=shift,
        opened_by=user,
        is_special_day=True,
        special_day_reason='Weekend Staff Training'
    )
    assert special_session.is_special_day is True
    assert special_session.special_day_reason == 'Weekend Staff Training'


def test_staff_attendance_record_constraints(staff_setup):
    user = staff_setup['user']
    shift = staff_setup['shift']
    staff1 = staff_setup['staff1']
    staff2 = staff_setup['staff2']
    session_date = datetime.date(2026, 10, 5)

    session = StaffAttendanceSession.objects.create(
        date=session_date,
        shift=shift,
        opened_by=user
    )

    # Valid record
    rec1 = StaffAttendanceRecord.objects.create(
        session=session,
        staff=staff1,
        status=StaffAttendanceStatus.PRESENT,
        check_in_time=datetime.time(7, 25),
        marked_by=user
    )
    assert rec1.id is not None

    # Duplicate record for same (session, staff) rejected
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffAttendanceRecord.objects.create(
                session=session,
                staff=staff1,
                status=StaffAttendanceStatus.ABSENT,
                marked_by=user
            )

    # EXCUSED without note rejected by check constraint
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffAttendanceRecord.objects.create(
                session=session,
                staff=staff2,
                status=StaffAttendanceStatus.EXCUSED,
                note='',
                marked_by=user
            )

    # EXCUSED with note accepted
    rec_excused = StaffAttendanceRecord.objects.create(
        session=session,
        staff=staff2,
        status=StaffAttendanceStatus.EXCUSED,
        note='Medical appointment with clinic note',
        marked_by=user
    )
    assert rec_excused.status == StaffAttendanceStatus.EXCUSED

    staff3 = StaffMember.objects.create(
        staff_number='STF-2026-0003',
        first_name='Abdi',
        last_name='Jama',
        phone_number='+252615000003',
        position=staff1.position,
        hire_date=datetime.date(2026, 9, 1),
        status='ACTIVE'
    )
    staff3.shifts.add(shift)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            StaffAttendanceRecord.objects.create(
                session=session,
                staff=staff3,
                status=StaffAttendanceStatus.ABSENT,
                check_in_time=datetime.time(8, 0),
                marked_by=user
            )


def test_staff_attendance_correction_append_only_and_db_trigger(staff_setup):
    user = staff_setup['user']
    shift = staff_setup['shift']
    staff1 = staff_setup['staff1']

    session = StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 10, 5),
        shift=shift,
        opened_by=user
    )
    record = StaffAttendanceRecord.objects.create(
        session=session,
        staff=staff1,
        status=StaffAttendanceStatus.ABSENT,
        marked_by=user
    )

    correction = StaffAttendanceCorrection.objects.create(
        record=record,
        old_status=StaffAttendanceStatus.ABSENT,
        new_status=StaffAttendanceStatus.PRESENT,
        old_note='',
        new_note='Arrived on time, register marked incorrectly',
        old_check_in_time=None,
        new_check_in_time=datetime.time(7, 30),
        reason='Rectify typo by marker',
        actor=user
    )
    assert correction.id is not None

    # Python level protection
    with pytest.raises(PermissionError, match="append-only and cannot be updated"):
        correction.reason = "Modified reason"
        correction.save()

    with pytest.raises(PermissionError, match="append-only and cannot be deleted"):
        correction.delete()

    # Database level PostgreSQL trigger protection: Raw SQL UPDATE
    with pytest.raises(DatabaseError, match="append-only"):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE attendance_staffattendancecorrection SET reason = 'Hacked' WHERE id = %s",
                    [str(correction.id)]
                )

    # Database level PostgreSQL trigger protection: Raw SQL DELETE
    with pytest.raises(DatabaseError, match="append-only"):
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute(
                    "DELETE FROM attendance_staffattendancecorrection WHERE id = %s",
                    [str(correction.id)]
                )


def test_migration_order_staff_attendance_0004_trigger():
    loader = MigrationLoader(connection)
    loader.build_graph()

    migration_0004 = loader.graph.nodes.get(('attendance', '0004_staff_append_only_triggers'))
    assert migration_0004 is not None, "Migration 0004_staff_append_only_triggers must exist in migration graph."

    parent_keys = [parent for parent in migration_0004.dependencies]
    assert ('attendance', '0003_staffattendancerecord_staffattendancecorrection_and_more') in parent_keys, (
        "0004_staff_append_only_triggers must depend on 0003 migration."
    )


def test_staff_attendance_admin_read_only(rf, staff_setup):
    site = AdminSite()
    user = staff_setup['user']
    request = rf.get('/admin/')
    request.user = user

    session_admin = StaffAttendanceSessionAdmin(StaffAttendanceSession, site)
    record_admin = StaffAttendanceRecordAdmin(StaffAttendanceRecord, site)
    correction_admin = StaffAttendanceCorrectionAdmin(StaffAttendanceCorrection, site)

    for adm in [session_admin, record_admin, correction_admin]:
        assert adm.has_add_permission(request) is False
        assert adm.has_change_permission(request) is False
        assert adm.has_delete_permission(request) is False
        actions = adm.get_actions(request)
        assert 'delete_selected' not in actions


def test_user_foreign_keys_protected(staff_setup):
    from django.db.models import ProtectedError
    user = staff_setup['user']
    shift = staff_setup['shift']
    StaffAttendanceSession.objects.create(
        date=datetime.date(2026, 10, 5),
        shift=shift,
        opened_by=user
    )
    with pytest.raises(ProtectedError):
        user.delete()


def test_staff_attendance_settings():
    assert getattr(settings, 'STAFF_ATTENDANCE_HEAD_TEACHER_EDIT_DAYS') == 7
    assert getattr(settings, 'STAFF_ATTENDANCE_CONSECUTIVE_ABSENCE_ALERT') == 3
    assert getattr(settings, 'STAFF_ATTENDANCE_LOW_RATE_PERCENT') == 90
    assert getattr(settings, 'STAFF_ATTENDANCE_LATE_ALERT_COUNT') == 5


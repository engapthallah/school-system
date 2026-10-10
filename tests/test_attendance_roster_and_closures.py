import datetime
import pytest
from django.core.exceptions import ValidationError

from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.attendance.models import (
    SchoolClosure,
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
)
from apps.attendance.selectors import (
    validate_attendance_date,
    expected_dates,
    roster_for,
    user_can_view_attendance_notes,
)
from apps.attendance.services import (
    create_closure,
    update_closure,
    deactivate_closure,
)
from apps.core.models import AuditEvent
from apps.staff.models import StaffMember, Position, StaffCategory, ClassTeacherAssignment
from apps.students.models import Student, Enrollment, StudentStatus


@pytest.fixture
def base_setup(db):
    # Roles
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    reg_role, _ = Role.objects.get_or_create(code=RoleCode.REGISTRAR, defaults={'name': 'Registrar'})

    admin_user = User.objects.create_user(phone_number='+252615000001', password='Password123!', first_name='Adm', last_name='User')
    admin_user.roles.add(admin_role)

    ht_user = User.objects.create_user(phone_number='+252615000002', password='Password123!', first_name='Head', last_name='Teacher')
    ht_user.roles.add(ht_role)

    ct_user = User.objects.create_user(phone_number='+252615000003', password='Password123!', first_name='Class', last_name='Teacher')
    ct_user.roles.add(teacher_role)

    reg_user = User.objects.create_user(phone_number='+252615000004', password='Password123!', first_name='Reg', last_name='Istrar')
    reg_user.roles.add(reg_role)

    # Teaching position and staff member
    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher', category=cat_teach, default_role_code=RoleCode.TEACHER)
    ct_staff = StaffMember.objects.create(
        staff_number='STF-2026-0001',
        first_name='Class',
        last_name='Teacher',
        gender='FEMALE',
        phone_number='+252615000003',
        hire_date=datetime.date(2026, 1, 1),
        position=pos,
        user=ct_user
    )

    # Shifts
    morning_shift = Shift.objects.create(name='Morning', code='MORN', start_time='07:30', end_time='12:30')
    afternoon_shift = Shift.objects.create(name='Afternoon', code='AFT', start_time='13:00', end_time='17:30')

    # Academic year (2026-09-01 to 2027-06-30)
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
        shift=morning_shift,
        capacity=35
    )

    # Class teacher assignment
    cta = ClassTeacherAssignment.objects.create(
        section=section,
        staff=ct_staff,
        start_date=datetime.date(2026, 9, 1),
        is_active=True,
        created_by=admin_user
    )

    # Teaching days: Mon (0), Tue (1), Wed (2), Thu (3), Fri (4) are teaching
    from apps.timetable.models import TeachingDay
    for day in range(7):
        is_teach = day in (0, 1, 2, 3, 4)
        TeachingDay.objects.update_or_create(weekday=day, defaults={'is_teaching': is_teach})

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'ct_user': ct_user,
        'reg_user': reg_user,
        'ct_staff': ct_staff,
        'morning_shift': morning_shift,
        'afternoon_shift': afternoon_shift,
        'year': year,
        'section': section,
    }


def test_validate_attendance_date(base_setup, monkeypatch):
    section = base_setup['section']
    admin_user = base_setup['admin_user']
    morning_shift = base_setup['morning_shift']

    # Freeze today to 2026-10-15 (Thursday, teaching day)
    frozen_today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: frozen_today)

    # 1. Future date refused
    future_date = datetime.date(2026, 10, 16)
    valid, msg = validate_attendance_date(section, future_date)
    assert valid is False
    assert "future date" in msg.lower()

    # 2. Date outside academic year refused
    outside_date = datetime.date(2026, 8, 30)
    valid, msg = validate_attendance_date(section, outside_date)
    assert valid is False
    assert "outside academic year" in msg.lower()

    # 3. Non-teaching day (Saturday 2026-10-10) refused
    saturday = datetime.date(2026, 10, 10)
    valid, msg = validate_attendance_date(section, saturday)
    assert valid is False
    assert "not a designated teaching day" in msg.lower()

    # 4. School closure day refused
    closure = SchoolClosure.objects.create(
        start_date=datetime.date(2026, 10, 12),
        end_date=datetime.date(2026, 10, 14),
        reason='Flood emergency',
        shift=morning_shift,
        created_by=admin_user
    )
    closed_date = datetime.date(2026, 10, 13)
    valid, msg = validate_attendance_date(section, closed_date)
    assert valid is False
    assert "School is closed" in msg
    assert "Flood emergency" in msg

    # 5. Valid teaching day (2026-10-15) succeeds
    valid, msg = validate_attendance_date(section, frozen_today)
    assert valid is True
    assert msg is None


def test_expected_dates_calculation(base_setup, monkeypatch):
    section = base_setup['section']
    admin_user = base_setup['admin_user']
    morning_shift = base_setup['morning_shift']
    afternoon_shift = base_setup['afternoon_shift']

    # Case A: Section has no enrollments yet -> returns empty list
    assert expected_dates(section) == []

    # Create student with enrollment starting 2026-10-05 (Monday)
    student = Student.objects.create(
        first_name='Hassan',
        last_name='Aden',
        admission_number='ADM-2026-0100',
        date_of_birth=datetime.date(2018, 5, 5),
        gender='MALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=student,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 10, 5)
    )

    # Freeze today to 2026-10-09 (Friday)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: datetime.date(2026, 10, 9))

    # Without closure: 2026-10-05 (Mon) to 2026-10-09 (Fri) = 5 teaching days
    dates = expected_dates(section)
    assert len(dates) == 5
    assert dates[0] == datetime.date(2026, 10, 5)
    assert dates[-1] == datetime.date(2026, 10, 9)

    # Add closure for afternoon shift only -> morning section still has 5 days
    SchoolClosure.objects.create(
        start_date=datetime.date(2026, 10, 7),
        end_date=datetime.date(2026, 10, 7),
        reason='Afternoon teacher training',
        shift=afternoon_shift,
        created_by=admin_user
    )
    assert len(expected_dates(section)) == 5

    # Add closure for all shifts on 2026-10-07 (Wednesday)
    SchoolClosure.objects.create(
        start_date=datetime.date(2026, 10, 7),
        end_date=datetime.date(2026, 10, 7),
        reason='National Holiday',
        shift=None,
        created_by=admin_user
    )
    dates_after_closure = expected_dates(section)
    assert len(dates_after_closure) == 4
    assert datetime.date(2026, 10, 7) not in dates_after_closure


def test_roster_by_date_and_field_allowlist(base_setup):
    section = base_setup['section']
    admin_user = base_setup['admin_user']
    ct_user = base_setup['ct_user']
    reg_user = base_setup['reg_user']

    # Student 1: Enrolled whole year
    s1 = Student.objects.create(
        first_name='Amina',
        last_name='Abdi',
        admission_number='ADM-2026-0001',
        date_of_birth=datetime.date(2018, 1, 1),
        gender='FEMALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s1,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 9, 1)
    )

    # Student 2: Joined mid-year on 2026-10-15
    s2 = Student.objects.create(
        first_name='Bilal',
        last_name='Barkhad',
        admission_number='ADM-2026-0002',
        date_of_birth=datetime.date(2018, 2, 2),
        gender='MALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s2,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 10, 15)
    )

    # Student 3: Left on 2026-10-10
    s3 = Student.objects.create(
        first_name='Canab',
        last_name='Cali',
        admission_number='ADM-2026-0003',
        date_of_birth=datetime.date(2018, 3, 3),
        gender='FEMALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s3,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 9, 1),
        end_date=datetime.date(2026, 10, 10)
    )

    # Student 4: Cancelled enrollment
    s4 = Student.objects.create(
        first_name='Daahir',
        last_name='Diriye',
        admission_number='ADM-2026-0004',
        date_of_birth=datetime.date(2018, 4, 4),
        gender='MALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(
        student=s4,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 9, 1),
        status='CANCELLED'
    )

    # Student 5: APPLICANT status
    s5 = Student.objects.create(
        first_name='Ebyan',
        last_name='Elmi',
        admission_number='ADM-2026-0005',
        date_of_birth=datetime.date(2018, 5, 5),
        gender='FEMALE',
        status=StudentStatus.APPLICANT
    )
    Enrollment.objects.create(
        student=s5,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 9, 1)
    )

    # Student 6: Archived
    s6 = Student.objects.create(
        first_name='Farhan',
        last_name='Faarax',
        admission_number='ADM-2026-0006',
        date_of_birth=datetime.date(2018, 6, 6),
        gender='MALE',
        status=StudentStatus.ACTIVE,
        is_archived=True
    )
    Enrollment.objects.create(
        student=s6,
        section=section,
        academic_year=section.academic_year,
        start_date=datetime.date(2026, 9, 1)
    )

    # Date 1: 2026-10-05 (s1 and s3 should appear; s2 hasn't joined yet; s4, s5, s6 excluded)
    roster_oct5 = roster_for(section, datetime.date(2026, 10, 5), requesting_user=admin_user)
    ids_oct5 = [item.student_id for item in roster_oct5]
    assert s1.id in ids_oct5
    assert s3.id in ids_oct5
    assert s2.id not in ids_oct5
    assert s4.id not in ids_oct5
    assert s5.id not in ids_oct5
    assert s6.id not in ids_oct5

    # Date 2: 2026-10-20 (s1 and s2 should appear; s3 has left)
    roster_oct20 = roster_for(section, datetime.date(2026, 10, 20), requesting_user=admin_user)
    ids_oct20 = [item.student_id for item in roster_oct20]
    assert s1.id in ids_oct20
    assert s2.id in ids_oct20
    assert s3.id not in ids_oct20

    # Note privacy test (Section 2.11)
    session = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 10, 5),
        opened_by=admin_user
    )
    AttendanceRecord.objects.create(
        session=session,
        student=s1,
        status=AttendanceStatus.EXCUSED,
        note='Has confidential doctor appointment for malaria test',
        marked_by=admin_user
    )

    # Admin sees note
    roster_admin = roster_for(section, datetime.date(2026, 10, 5), requesting_user=admin_user)
    s1_item_admin = next(item for item in roster_admin if item.student_id == s1.id)
    assert s1_item_admin.note == 'Has confidential doctor appointment for malaria test'

    # Class teacher sees note
    roster_ct = roster_for(section, datetime.date(2026, 10, 5), requesting_user=ct_user)
    s1_item_ct = next(item for item in roster_ct if item.student_id == s1.id)
    assert s1_item_ct.note == 'Has confidential doctor appointment for malaria test'

    # Registrar sees status but NOT note (note is empty)
    roster_reg = roster_for(section, datetime.date(2026, 10, 5), requesting_user=reg_user)
    s1_item_reg = next(item for item in roster_reg if item.student_id == s1.id)
    assert s1_item_reg.status == AttendanceStatus.EXCUSED
    assert s1_item_reg.note == ''


def test_closure_services_and_conflict_rejection(base_setup):
    section = base_setup['section']
    admin_user = base_setup['admin_user']
    morning_shift = base_setup['morning_shift']

    # 1. Invalid date range fails
    with pytest.raises(ValidationError) as exc:
        create_closure(
            start_date=datetime.date(2026, 11, 10),
            end_date=datetime.date(2026, 11, 5),
            reason='Invalid',
            actor=admin_user
        )
    assert "earlier than start date" in str(exc.value)

    # 2. Blank reason fails
    with pytest.raises(ValidationError) as exc:
        create_closure(
            start_date=datetime.date(2026, 11, 5),
            end_date=datetime.date(2026, 11, 6),
            reason='',
            actor=admin_user
        )
    assert "reason is required" in str(exc.value).lower()

    # 3. Create submitted session on 2026-11-05
    session = AttendanceSession.objects.create(
        section=section,
        date=datetime.date(2026, 11, 5),
        opened_by=admin_user,
        status=SessionStatus.SUBMITTED
    )

    # 4. Attempting to create a closure over a submitted session is refused
    with pytest.raises(ValidationError) as exc:
        create_closure(
            start_date=datetime.date(2026, 11, 4),
            end_date=datetime.date(2026, 11, 6),
            reason='Late holiday declaration',
            shift=morning_shift,
            actor=admin_user
        )
    assert "submitted attendance sessions exist" in str(exc.value)
    assert "Grade 1A on 2026-11-05" in str(exc.value)

    # 5. Create closure on a different date range succeeds and records AuditEvent
    closure = create_closure(
        start_date=datetime.date(2026, 11, 15),
        end_date=datetime.date(2026, 11, 17),
        reason='Maintenance',
        shift=morning_shift,
        actor=admin_user
    )
    assert closure.id is not None
    assert closure.is_active is True

    audit = AuditEvent.objects.filter(event_type="attendance.closure_created", object_id=str(closure.pk)).first()
    assert audit is not None
    assert audit.actor_id == admin_user.id
    assert audit.metadata["reason"] == "Maintenance"

    # 6. Update closure over conflicting submitted session is refused
    with pytest.raises(ValidationError) as exc:
        update_closure(
            closure=closure,
            start_date=datetime.date(2026, 11, 5),
            actor=admin_user
        )
    assert "submitted attendance sessions exist" in str(exc.value)

    # 7. Update closure with valid changes succeeds and audits
    updated = update_closure(
        closure=closure,
        reason='Campus Renovation',
        actor=admin_user
    )
    assert updated.reason == 'Campus Renovation'
    assert AuditEvent.objects.filter(event_type="attendance.closure_updated", object_id=str(closure.pk)).exists()

    # 8. Deactivate closure succeeds and audits
    deactivated = deactivate_closure(closure=closure, actor=admin_user)
    assert deactivated.is_active is False
    assert AuditEvent.objects.filter(event_type="attendance.closure_deactivated", object_id=str(closure.pk)).exists()

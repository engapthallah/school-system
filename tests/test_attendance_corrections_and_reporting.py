import datetime
import pytest
from django.core.exceptions import ValidationError, PermissionDenied

from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
from apps.academics.services import can_archive_entity
from apps.attendance.models import (
    AttendanceSession,
    AttendanceRecord,
    AttendanceStatus,
    SessionStatus,
    SchoolClosure,
)
from apps.attendance.selectors import (
    section_day_view,
    school_day_dashboard,
    teacher_today,
    section_range_summary,
    student_attendance_summary,
    student_attendance,
    concerns,
)
from apps.attendance.services import (
    open_session,
    mark_student,
    submit_session,
    correct_record,
)
from apps.core.models import AuditEvent
from apps.staff.models import StaffMember, Position, StaffCategory, ClassTeacherAssignment, SubjectTeacherAssignment
from apps.students.models import Student, Enrollment, StudentStatus, PromotionRun, PromotionRunItem, PromotionOutcome, EnrollmentStatus
from apps.students.services import can_rollback_promotion, get_registered_profile_tabs
from apps.timetable.models import TeachingDay


@pytest.fixture
def reporting_setup(db):
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    ht_role, _ = Role.objects.get_or_create(code=RoleCode.HEAD_TEACHER, defaults={'name': 'Head Teacher'})
    teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={'name': 'Teacher'})
    reg_role, _ = Role.objects.get_or_create(code=RoleCode.REGISTRAR, defaults={'name': 'Registrar'})
    parent_role, _ = Role.objects.get_or_create(code=RoleCode.PARENT, defaults={'name': 'Parent'})

    admin_user = User.objects.create_user(phone_number='+252615200001', password='Password123!', first_name='Adm', last_name='User')
    admin_user.roles.add(admin_role)

    ht_user = User.objects.create_user(phone_number='+252615200002', password='Password123!', first_name='Head', last_name='Teacher')
    ht_user.roles.add(ht_role)

    ct_user = User.objects.create_user(phone_number='+252615200003', password='Password123!', first_name='Class', last_name='Teacher')
    ct_user.roles.add(teacher_role)

    reg_user = User.objects.create_user(phone_number='+252615200004', password='Password123!', first_name='Reg', last_name='Istrar')
    reg_user.roles.add(reg_role)

    parent_user = User.objects.create_user(phone_number='+252615200005', password='Password123!', first_name='Parent', last_name='User')
    parent_user.roles.add(parent_role)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title='Teacher', category=cat_teach, default_role_code=RoleCode.TEACHER)
    staff_ct = StaffMember.objects.create(
        staff_number='STF-2026-0021',
        first_name='Class',
        last_name='Teacher',
        gender='FEMALE',
        phone_number='+252615200003',
        hire_date=datetime.date(2026, 1, 1),
        position=pos,
        user=ct_user
    )

    morning_shift = Shift.objects.create(name='Morning', code='MORN', start_time='07:30', end_time='12:30')
    afternoon_shift = Shift.objects.create(name='Afternoon', code='AFT', start_time='13:00', end_time='17:30')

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

    section_no_ct = Section.objects.create(
        name='Grade 1B',
        grade_level=grade,
        academic_year=year,
        shift=morning_shift,
        capacity=35
    )

    ClassTeacherAssignment.objects.create(
        section=section,
        staff=staff_ct,
        start_date=datetime.date(2026, 9, 1),
        is_active=True,
        created_by=admin_user
    )

    for day in range(7):
        TeachingDay.objects.update_or_create(weekday=day, defaults={'is_teaching': day in (0, 1, 2, 3, 4)})

    s1 = Student.objects.create(
        first_name='Ali',
        last_name='Farah',
        admission_number='ADM-2026-0021',
        date_of_birth=datetime.date(2018, 1, 1),
        gender='MALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(student=s1, section=section, academic_year=year, start_date=datetime.date(2026, 9, 1))

    s2 = Student.objects.create(
        first_name='Barni',
        last_name='Barre',
        admission_number='ADM-2026-0022',
        date_of_birth=datetime.date(2018, 2, 2),
        gender='FEMALE',
        status=StudentStatus.ACTIVE
    )
    Enrollment.objects.create(student=s2, section=section, academic_year=year, start_date=datetime.date(2026, 9, 1))

    return {
        'admin_user': admin_user,
        'ht_user': ht_user,
        'ct_user': ct_user,
        'reg_user': reg_user,
        'parent_user': parent_user,
        'staff_ct': staff_ct,
        'year': year,
        'grade': grade,
        'section': section,
        'section_no_ct': section_no_ct,
        'morning_shift': morning_shift,
        'afternoon_shift': afternoon_shift,
        's1': s1,
        's2': s2,
    }


def test_correct_record_workflow(reporting_setup, monkeypatch):
    section = reporting_setup['section']
    ct_user = reporting_setup['ct_user']
    admin_user = reporting_setup['admin_user']
    s1 = reporting_setup['s1']

    today = datetime.date(2026, 10, 15)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    session = open_session(section, today, actor=ct_user)
    record = mark_student(session, s1, AttendanceStatus.PRESENT, '', ct_user)
    mark_student(session, reporting_setup['s2'], AttendanceStatus.PRESENT, '', ct_user)
    submit_session(session, actor=ct_user)

    assert record.status == AttendanceStatus.PRESENT

    # 1. Blank reason rejected
    with pytest.raises(ValidationError):
        correct_record(record, AttendanceStatus.ABSENT, '', '', actor=ct_user)

    # 2. No-change correction rejected
    with pytest.raises(ValidationError) as exc:
        correct_record(record, AttendanceStatus.PRESENT, '', 'No change reason', actor=ct_user)
    assert "no change made" in str(exc.value).lower()

    # 3. Class teacher corrects within edit window succeeds
    corr = correct_record(record, AttendanceStatus.ABSENT, '', 'Came late then went home sick', actor=ct_user)
    assert corr.id == record.id
    assert corr.status == AttendanceStatus.ABSENT

    audit = AuditEvent.objects.filter(event_type="attendance.record_corrected", object_id=str(record.id)).latest('timestamp')
    assert audit.metadata['old_status'] == AttendanceStatus.PRESENT
    assert audit.metadata['new_status'] == AttendanceStatus.ABSENT
    assert audit.metadata['reason'] == 'Came late then went home sick'
    assert audit.actor == ct_user

    record.refresh_from_db()
    assert record.status == AttendanceStatus.ABSENT
    session.refresh_from_db()
    assert session.absent_count == 1
    assert session.present_count == 1

    # 4. Teacher outside edit window fails
    old_date = today - datetime.timedelta(days=10)
    # create session on old date
    with pytest.raises(PermissionDenied):
        record.session.date = old_date
        record.session.save()
        correct_record(record, AttendanceStatus.PRESENT, '', 'Trying old edit', actor=ct_user)

    # 5. Admin can correct outside teacher edit window
    corr_admin = correct_record(record, AttendanceStatus.PRESENT, '', 'Principal review override', actor=admin_user)
    assert corr_admin.status == AttendanceStatus.PRESENT
    audit_admin = AuditEvent.objects.filter(event_type="attendance.record_corrected", object_id=str(record.id)).latest('timestamp')
    assert audit_admin.actor == admin_user
    record.refresh_from_db()
    assert record.status == AttendanceStatus.PRESENT


def test_school_day_dashboard_and_section_day_view(reporting_setup, monkeypatch):
    section = reporting_setup['section']
    section_no_ct = reporting_setup['section_no_ct']
    ct_user = reporting_setup['ct_user']
    morning_shift = reporting_setup['morning_shift']

    today = datetime.date(2026, 10, 15)  # Thursday (teaching)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: today)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: today)

    # Initially: section has class teacher -> NOT_STARTED; section_no_ct has no class teacher -> NO_CLASS_TEACHER
    dash = school_day_dashboard(today)
    assert dash['is_teaching_day'] is True
    sec_map = {item['section'].id: item for item in dash['sections']}
    assert sec_map[section.id]['state'] == 'NOT_STARTED'
    assert sec_map[section_no_ct.id]['state'] == 'NO_CLASS_TEACHER'
    assert len(dash['missing_sections']) == 2

    # Open session -> state becomes DRAFT
    sess = open_session(section, today, actor=ct_user)
    dash2 = school_day_dashboard(today)
    sec_map2 = {item['section'].id: item for item in dash2['sections']}
    assert sec_map2[section.id]['state'] == 'DRAFT'

    # Mark all students PRESENT and submit -> state becomes SUBMITTED
    mark_student(sess, reporting_setup['s1'], AttendanceStatus.PRESENT, '', ct_user)
    mark_student(sess, reporting_setup['s2'], AttendanceStatus.PRESENT, '', ct_user)
    submit_session(sess, actor=ct_user)
    dash3 = school_day_dashboard(today)
    sec_map3 = {item['section'].id: item for item in dash3['sections']}
    assert sec_map3[section.id]['state'] == 'SUBMITTED'
    assert sec_map3[section.id]['present_percentage'] == 100.0
    assert dash3['summary']['submitted_sections_count'] == 1

    # Non-teaching day test (Saturday)
    saturday = datetime.date(2026, 10, 17)
    dash_sat = school_day_dashboard(saturday)
    assert dash_sat['is_teaching_day'] is False
    assert all(item['state'] == 'NOT_TEACHING_DAY' for item in dash_sat['sections'])

    # Closure test
    SchoolClosure.objects.create(
        start_date=today,
        end_date=today,
        reason='Holiday',
        shift=morning_shift,
        created_by=reporting_setup['admin_user']
    )
    view = section_day_view(section, today)
    assert view['state'] == 'CLOSED'


def test_section_range_summary_and_rate_definition(reporting_setup, monkeypatch):
    section = reporting_setup['section']
    ct_user = reporting_setup['ct_user']
    s1 = reporting_setup['s1']
    s2 = reporting_setup['s2']

    # 1. No sessions in range -> rate is None (not 0 and not 100)
    summary_empty = section_range_summary(section, datetime.date(2026, 10, 1), datetime.date(2026, 10, 2))
    assert all(row['rate'] is None for row in summary_empty['students'])

    # Setup sessions: Day 1 (Mon Oct 5), Day 2 (Tue Oct 6)
    d1 = datetime.date(2026, 10, 5)
    d2 = datetime.date(2026, 10, 6)
    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: d2)
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: d2)

    sess1 = open_session(section, d1, actor=ct_user)
    # s1 PRESENT, s2 ABSENT
    mark_student(sess1, s1, AttendanceStatus.PRESENT, '', ct_user)
    mark_student(sess1, s2, AttendanceStatus.ABSENT, '', ct_user)
    submit_session(sess1, actor=ct_user)

    d2 = datetime.date(2026, 10, 6)
    sess2 = open_session(section, d2, actor=ct_user)
    # s1 LATE, s2 EXCUSED
    mark_student(sess2, s1, AttendanceStatus.LATE, '', ct_user)
    mark_student(sess2, s2, AttendanceStatus.EXCUSED, 'Doctor note', ct_user)
    submit_session(sess2, actor=ct_user)

    summary = section_range_summary(section, d1, d2)
    s1_row = next(r for r in summary['students'] if r['student'].id == s1.id)
    s2_row = next(r for r in summary['students'] if r['student'].id == s2.id)

    # s1: 1 PRESENT + 1 LATE out of 2 total = 100.0%
    assert s1_row['present_count'] == 1
    assert s1_row['late_count'] == 1
    assert s1_row['rate'] == 100.0

    # s2: 1 ABSENT + 1 EXCUSED out of 2 total = 0.0%
    assert s2_row['absent_count'] == 1
    assert s2_row['excused_count'] == 1
    assert s2_row['rate'] == 0.0


def test_concerns_consecutive_absences_and_low_rate(reporting_setup, monkeypatch):
    section = reporting_setup['section']
    ct_user = reporting_setup['ct_user']
    s1 = reporting_setup['s1']
    s2 = reporting_setup['s2']

    monkeypatch.setattr('apps.attendance.selectors.get_today', lambda: datetime.date(2026, 10, 7))
    monkeypatch.setattr('apps.attendance.services.get_today', lambda: datetime.date(2026, 10, 7))

    # Create 3 consecutive teaching days: Mon (Oct 5), Tue (Oct 6), Wed (Oct 7)
    days = [datetime.date(2026, 10, 5), datetime.date(2026, 10, 6), datetime.date(2026, 10, 7)]
    for day in days:
        sess = open_session(section, day, actor=ct_user)
        # s1: ABSENT on all 3 days
        mark_student(sess, s1, AttendanceStatus.ABSENT, '', ct_user)
        # s2: PRESENT on all 3 days
        mark_student(sess, s2, AttendanceStatus.PRESENT, '', ct_user)
        submit_session(sess, actor=ct_user)

    # Concerns check
    res = concerns(start=days[0], end=days[-1])
    consecutive_ids = [c['student'].id for c in res['consecutive_absence_students']]
    low_rate_ids = [c['student'].id for c in res['low_rate_students']]

    assert s1.id in consecutive_ids
    assert s1.id in low_rate_ids
    assert s2.id not in consecutive_ids
    assert s2.id not in low_rate_ids


def test_cross_app_registries_and_blockers(reporting_setup):
    year = reporting_setup['year']
    section = reporting_setup['section']
    shift = reporting_setup['morning_shift']
    admin_user = reporting_setup['admin_user']
    reg_user = reporting_setup['reg_user']
    parent_user = reporting_setup['parent_user']
    s1 = reporting_setup['s1']

    # 1. Rollback blocker test (Section 9.1)
    target_year = AcademicYear.objects.create(name='2027-2028', start_date=datetime.date(2027, 9, 1), end_date=datetime.date(2028, 6, 30))
    target_sec = Section.objects.create(name='Grade 2A', grade_level=reporting_setup['grade'], academic_year=target_year, shift=shift)

    promo_run = PromotionRun.objects.create(
        source_year=year,
        target_year=target_year,
        executed_by=admin_user,
        promoted_count=1
    )
    src_enr = Enrollment.objects.get(student=s1, section=section)
    src_enr.status = EnrollmentStatus.COMPLETED
    src_enr.save()
    tgt_enr = Enrollment.objects.create(student=s1, section=target_sec, academic_year=target_year, start_date=datetime.date(2027, 9, 1))
    PromotionRunItem.objects.create(
        run=promo_run,
        student=s1,
        outcome=PromotionOutcome.PROMOTE,
        source_enrollment=src_enr,
        source_previous_status=EnrollmentStatus.ENROLLED,
        target_enrollment=tgt_enr,
        student_previous_status=StudentStatus.ACTIVE
    )

    # No attendance yet in target section -> can rollback
    can_rb, reasons = can_rollback_promotion(promo_run)
    assert can_rb is True

    # Record attendance in target section
    AttendanceSession.objects.create(section=target_sec, date=datetime.date(2027, 9, 2), opened_by=admin_user)

    # Now rollback must be blocked!
    can_rb2, reasons2 = can_rollback_promotion(promo_run)
    assert can_rb2 is False
    assert any("attendance session(s) recorded" in r for r in reasons2)

    # 2. Archive blocker test (Section 9.2)
    # Year has attendance session
    can_arch_yr, msg_yr = can_archive_entity('academic_year', target_year)
    assert can_arch_yr is False
    assert "attendance session(s)" in msg_yr

    # Section has attendance session
    can_arch_sec, msg_sec = can_archive_entity('section', target_sec)
    assert can_arch_sec is False
    assert "attendance session(s)" in msg_sec

    # Shift with active closure cannot be archived
    afternoon_shift = reporting_setup['afternoon_shift']
    can_arch_shift, _ = can_archive_entity('shift', afternoon_shift)
    assert can_arch_shift is True
    SchoolClosure.objects.create(start_date=datetime.date(2026, 10, 1), end_date=datetime.date(2026, 10, 2), reason='Holiday', shift=afternoon_shift, created_by=admin_user)
    can_arch_shift2, msg_shift = can_archive_entity('shift', afternoon_shift)
    assert can_arch_shift2 is False
    assert "active school closure(s)" in msg_shift

    # 3. Profile tab registry (Section 9.3)
    # Admin sees attendance tab
    tabs_admin = [t['code'] for t in get_registered_profile_tabs(admin_user, s1)]
    assert 'attendance' in tabs_admin

    # Registrar sees attendance tab
    tabs_reg = [t['code'] for t in get_registered_profile_tabs(reg_user, s1)]
    assert 'attendance' in tabs_reg

    # Parent does NOT see attendance tab
    tabs_parent = [t['code'] for t in get_registered_profile_tabs(parent_user, s1)]
    assert 'attendance' not in tabs_parent

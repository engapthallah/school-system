import pytest
import threading
from datetime import time, date, datetime
from zoneinfo import ZoneInfo
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection, transaction

from apps.academics.models import AcademicYear, GradeLevel, Section, Subject, Shift, GradeLevelSubject
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus, SubjectTeacherAssignment
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.core.models import AuditEvent
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry
from apps.timetable.services import (
    update_teaching_days, create_period, place_entry, move_entry, remove_entry,
    clear_section_timetable, copy_timetable_from_previous_year
)
from apps.timetable.selectors import (
    get_section_grid, get_teacher_timetable, get_teacher_today_schedule,
    get_section_completeness, get_teacher_weekly_load, get_entries_needing_attention
)


@pytest.fixture
def timetable_setup(db):
    call_command("setup_initial_timetable_data")
    update_teaching_days([0, 1, 2, 3, 4])  # Monday - Friday

    user = User.objects.create_user(phone_number="252615000003", first_name="Admin", last_name="User")
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    user.roles.add(admin_role)

    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30), is_current=True)
    
    shift_morning, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': "Morning Shift", 'order': 1})
    shift_morning.name = "Morning Shift"
    shift_morning.start_time = time(7, 30)
    shift_morning.end_time = time(12, 30)
    shift_morning.is_active = True
    shift_morning.save()

    shift_afternoon, _ = Shift.objects.get_or_create(code="AFTERNOON", defaults={'name': "Afternoon Shift", 'order': 2})
    shift_afternoon.start_time = time(12, 30)
    shift_afternoon.end_time = time(17, 30)
    shift_afternoon.is_active = True
    shift_afternoon.save()

    for s in Shift.objects.exclude(pk__in=[shift_morning.pk, shift_afternoon.pk]):
        s.is_active = False
        s.save()

    grade1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    grade2 = GradeLevel.objects.create(name="Grade 2", short_code="G2", order=2)

    sec_1a = Section.objects.create(name="1-A", grade_level=grade1, academic_year=year, shift=shift_morning)
    sec_1b = Section.objects.create(name="1-B", grade_level=grade1, academic_year=year, shift=shift_morning)
    sec_2a = Section.objects.create(name="2-A", grade_level=grade2, academic_year=year, shift=shift_afternoon)

    math = Subject.objects.create(name="Math", code="MTH")
    english = Subject.objects.create(name="English", code="ENG")
    biology = Subject.objects.create(name="Biology", code="BIO")

    GradeLevelSubject.objects.create(grade_level=grade1, subject=math)
    GradeLevelSubject.objects.create(grade_level=grade1, subject=english)
    GradeLevelSubject.objects.create(grade_level=grade2, subject=math)
    GradeLevelSubject.objects.create(grade_level=grade2, subject=biology)

    SubjectWeeklyLoad.objects.create(grade_level=grade1, subject=math, periods_per_week=2)
    SubjectWeeklyLoad.objects.create(grade_level=grade1, subject=english, periods_per_week=3)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER)
    
    t1 = StaffMember.objects.create(
        staff_number="STF-0101",
        first_name="Hassan",
        last_name="Ali",
        gender="MALE",
        phone_number="+252618000101",
        position=pos,
        status=StaffStatus.ACTIVE,
        hire_date=date(2026, 1, 1),
    )
    t1.shifts.add(shift_morning, shift_afternoon)

    t2 = StaffMember.objects.create(
        staff_number="STF-0102",
        first_name="Amina",
        last_name="Nur",
        gender="FEMALE",
        phone_number="+252618000102",
        position=pos,
        status=StaffStatus.ACTIVE,
        hire_date=date(2026, 1, 1),
    )
    t2.shifts.add(shift_morning)

    # Assignments
    SubjectTeacherAssignment.objects.create(section=sec_1a, subject=math, staff=t1, is_active=True, created_by=user)
    SubjectTeacherAssignment.objects.create(section=sec_1a, subject=english, staff=t2, is_active=True, created_by=user)
    SubjectTeacherAssignment.objects.create(section=sec_1b, subject=math, staff=t1, is_active=True, created_by=user)
    SubjectTeacherAssignment.objects.create(section=sec_2a, subject=math, staff=t1, is_active=True, created_by=user)

    # Periods
    p_m1 = Period.objects.create(shift=shift_morning, name="P1", order=1, start_time=time(7, 30), end_time=time(8, 15), kind=PeriodKind.LESSON)
    p_m2 = Period.objects.create(shift=shift_morning, name="P2", order=2, start_time=time(8, 15), end_time=time(9, 0), kind=PeriodKind.LESSON)
    p_m_break = Period.objects.create(shift=shift_morning, name="Break", order=3, start_time=time(9, 0), end_time=time(9, 20), kind=PeriodKind.BREAK)

    p_a1 = Period.objects.create(shift=shift_afternoon, name="P1-Aft", order=1, start_time=time(12, 30), end_time=time(13, 15), kind=PeriodKind.LESSON)

    return {
        "user": user,
        "year": year,
        "shift_morning": shift_morning,
        "shift_afternoon": shift_afternoon,
        "grade1": grade1,
        "grade2": grade2,
        "sec_1a": sec_1a,
        "sec_1b": sec_1b,
        "sec_2a": sec_2a,
        "math": math,
        "english": english,
        "biology": biology,
        "t1": t1,
        "t2": t2,
        "p_m1": p_m1,
        "p_m2": p_m2,
        "p_m_break": p_m_break,
        "p_a1": p_a1,
    }


@pytest.mark.django_db
def test_place_entry_success_and_rules(timetable_setup):
    data = timetable_setup
    user = data["user"]
    sec_1a = data["sec_1a"]
    p_m1 = data["p_m1"]
    p_m2 = data["p_m2"]
    math = data["math"]
    english = data["english"]
    biology = data["biology"]
    t1 = data["t1"]

    # 1. Successful placement
    entry, warnings = place_entry(section=sec_1a, weekday=0, period=p_m1, subject=math, actor=user)
    assert entry.pk is not None
    assert entry.staff == t1  # Teacher derived from assignment
    assert entry.academic_year == sec_1a.academic_year
    assert entry.start_time == p_m1.start_time
    assert entry.end_time == p_m1.end_time
    assert len(warnings) == 0
    assert AuditEvent.objects.filter(event_type="timetable.entry_placed", object_id=str(entry.pk)).exists()

    # 2. Refused on non-teaching day (Saturday=5 is not a teaching day)
    with pytest.raises(ValidationError, match="is not an active teaching day"):
        place_entry(section=sec_1a, weekday=5, period=p_m2, subject=math, actor=user)

    # 3. Refused in BREAK period
    with pytest.raises(ValidationError, match="Entries can only be placed in LESSON periods"):
        place_entry(section=sec_1a, weekday=0, period=data["p_m_break"], subject=math, actor=user)

    # 4. Refused for period from another shift
    with pytest.raises(ValidationError, match="Period does not belong to the section's shift"):
        place_entry(section=sec_1a, weekday=0, period=data["p_a1"], subject=math, actor=user)

    # 5. Refused for inactive section
    sec_1a.is_active = False
    sec_1a.save()
    with pytest.raises(ValidationError, match="is inactive"):
        place_entry(section=sec_1a, weekday=0, period=p_m2, subject=math, actor=user)
    sec_1a.is_active = True
    sec_1a.save()

    # 6. Refused for subject not in grade
    with pytest.raises(ValidationError, match="is not taught in grade"):
        place_entry(section=sec_1a, weekday=0, period=p_m2, subject=biology, actor=user)

    # 7. Refused if no assigned teacher exists
    subj_no_teacher = Subject.objects.create(name="Chemistry", code="CHM")
    GradeLevelSubject.objects.create(grade_level=data["grade1"], subject=subj_no_teacher)
    with pytest.raises(ValidationError, match="No active subject teacher assigned"):
        place_entry(section=sec_1a, weekday=0, period=p_m2, subject=subj_no_teacher, actor=user)

    # 8. Refused for RESIGNED teacher
    t1.status = StaffStatus.RESIGNED
    t1.save()
    with pytest.raises(ValidationError, match="has left and cannot be scheduled"):
        place_entry(section=sec_1a, weekday=0, period=p_m2, subject=math, actor=user)
    t1.status = StaffStatus.ACTIVE
    t1.save()

    # 9. Warning for ON_LEAVE teacher
    t1.status = StaffStatus.ON_LEAVE
    t1.save()
    entry2, warnings2 = place_entry(section=sec_1a, weekday=1, period=p_m1, subject=math, actor=user)
    assert any("On Leave" in w for w in warnings2)
    t1.status = StaffStatus.ACTIVE
    t1.save()

    # 10. Occupied cell refused
    with pytest.raises(ValidationError, match="already has an active entry"):
        place_entry(section=sec_1a, weekday=0, period=p_m1, subject=english, actor=user)

    # 11. Teacher double-booking refused at service level across different sections
    with pytest.raises(ValidationError, match="is already teaching Math in section 1-A"):
        place_entry(section=data["sec_1b"], weekday=0, period=p_m1, subject=math, actor=user)


@pytest.mark.django_db
def test_weekly_load_overrun_warning(timetable_setup):
    data = timetable_setup
    user = data["user"]
    sec_1a = data["sec_1a"]
    math = data["math"]
    p_m1 = data["p_m1"]
    p_m2 = data["p_m2"]

    # math target load in Grade 1 is 2 periods
    # Period 1 on Monday
    _, w1 = place_entry(section=sec_1a, weekday=0, period=p_m1, subject=math, actor=user)
    assert len(w1) == 0

    # Period 2 on Monday (now 2 scheduled == target)
    _, w2 = place_entry(section=sec_1a, weekday=0, period=p_m2, subject=math, actor=user)
    assert len(w2) == 0

    # Period 1 on Tuesday (now 3 scheduled > target 2) -> over-schedule warning!
    _, w3 = place_entry(section=sec_1a, weekday=1, period=p_m1, subject=math, actor=user)
    assert any("exceeding the target weekly load" in w for w in w3)


@pytest.mark.django_db
def test_move_entry_service(timetable_setup):
    data = timetable_setup
    user = data["user"]
    sec_1a = data["sec_1a"]
    p_m1 = data["p_m1"]
    p_m2 = data["p_m2"]
    math = data["math"]

    entry, _ = place_entry(section=sec_1a, weekday=0, period=p_m1, subject=math, actor=user)
    assert entry.weekday == 0
    assert entry.period == p_m1

    # Move to Tuesday Period 2
    moved, _ = move_entry(entry, new_weekday=1, new_period=p_m2, actor=user)
    assert moved.weekday == 1
    assert moved.period == p_m2
    assert moved.start_time == p_m2.start_time

    audit = AuditEvent.objects.filter(event_type="timetable.entry_moved", object_id=str(entry.pk)).latest("timestamp")
    assert audit.metadata["old_cell"]["weekday"] == 0
    assert audit.metadata["old_cell"]["period_name"] == "P1"
    assert audit.metadata["new_cell"]["weekday"] == 1
    assert audit.metadata["new_cell"]["period_name"] == "P2"


@pytest.mark.django_db
def test_remove_and_clear_section_timetable(timetable_setup):
    data = timetable_setup
    user = data["user"]
    sec_1a = data["sec_1a"]
    p_m1 = data["p_m1"]
    p_m2 = data["p_m2"]
    math = data["math"]

    e1, _ = place_entry(section=sec_1a, weekday=0, period=p_m1, subject=math, actor=user)
    e2, _ = place_entry(section=sec_1a, weekday=0, period=p_m2, subject=math, actor=user)

    # Remove single entry
    remove_entry(e1, actor=user)
    e1.refresh_from_db()
    assert e1.is_active is False
    assert AuditEvent.objects.filter(event_type="timetable.entry_removed", object_id=str(e1.pk)).exists()

    # Clear section timetable
    cleared_count = clear_section_timetable(sec_1a, actor=user)
    assert cleared_count == 1  # e2 was still active
    e2.refresh_from_db()
    assert e2.is_active is False
    assert AuditEvent.objects.filter(event_type="timetable.section_timetable_cleared").exists()


@pytest.mark.django_db
def test_copy_timetable_from_previous_year(timetable_setup):
    data = timetable_setup
    user = data["user"]
    src_year = data["year"]
    sec_1a = data["sec_1a"]
    math = data["math"]
    english = data["english"]
    t1 = data["t1"]
    t2 = data["t2"]

    p_m1 = data["p_m1"]
    p_m2 = data["p_m2"]

    # Place entries in source year
    place_entry(section=sec_1a, weekday=0, period=p_m1, subject=math, actor=user)
    place_entry(section=sec_1a, weekday=0, period=p_m2, subject=english, actor=user)

    # Create target year 2027-2028
    target_year = AcademicYear.objects.create(name="2027-2028", start_date=date(2027, 9, 1), end_date=date(2028, 6, 30))
    target_sec = Section.objects.create(name="1-A", grade_level=data["grade1"], academic_year=target_year, shift=data["shift_morning"])

    # In target section, assign math to t1, but do NOT assign english yet
    SubjectTeacherAssignment.objects.create(section=target_sec, subject=math, staff=t1, is_active=True, created_by=user)

    # 1. Preview copy
    preview = copy_timetable_from_previous_year(src_year, target_year, actor=user, confirm=False)
    assert preview["can_copy_count"] == 1  # Math can be copied
    assert preview["cannot_copy_count"] == 1  # English missing assignment in target section
    assert TimetableEntry.objects.filter(academic_year=target_year).count() == 0

    # 2. Confirm copy
    result = copy_timetable_from_previous_year(src_year, target_year, actor=user, confirm=True)
    assert result["can_copy_count"] == 1
    assert TimetableEntry.objects.filter(academic_year=target_year, is_active=True).count() == 1
    assert AuditEvent.objects.filter(event_type="timetable.timetable_copied", object_id=str(target_year.pk)).exists()

    # Copying again never overwrites existing target entries
    re_copy = copy_timetable_from_previous_year(src_year, target_year, actor=user, confirm=True)
    assert re_copy["can_copy_count"] == 0
    assert re_copy["cannot_copy_count"] == 2  # Math cell now occupied, English still missing assignment


@pytest.mark.django_db
def test_selectors(timetable_setup):
    data = timetable_setup
    user = data["user"]
    sec_1a = data["sec_1a"]
    math = data["math"]
    t1 = data["t1"]
    p_m1 = data["p_m1"]

    place_entry(section=sec_1a, weekday=0, period=p_m1, subject=math, actor=user)

    # 1. Section grid
    grid_data = get_section_grid(sec_1a)
    assert grid_data["total_entries"] == 1
    assert len(grid_data["teaching_days"]) == 5
    assert len(grid_data["periods"]) == 3

    # 2. Teacher timetable
    tt_data = get_teacher_timetable(t1, data["year"])
    assert tt_data["total_periods"] == 1

    # 3. Today schedule
    # Simulate Monday (weekday=0)
    monday_dt = datetime(2026, 10, 5, 8, 0, tzinfo=ZoneInfo("Africa/Mogadishu"))
    schedule = get_teacher_today_schedule(t1, reference_dt=monday_dt)
    assert schedule["is_teaching_day"] is True
    assert schedule["total_lessons"] == 1

    # Simulate Sunday (weekday=6, non-teaching day)
    sunday_dt = datetime(2026, 10, 4, 8, 0, tzinfo=ZoneInfo("Africa/Mogadishu"))
    schedule_sun = get_teacher_today_schedule(t1, reference_dt=sunday_dt)
    assert schedule_sun["is_teaching_day"] is False
    assert schedule_sun["total_lessons"] == 0

    # 4. Completeness
    completeness = get_section_completeness(sec_1a)
    assert completeness["total_scheduled"] == 1
    assert completeness["total_required"] == 5  # Math(2) + English(3)
    assert completeness["is_complete"] is False

    # 5. Teacher weekly load
    workload = get_teacher_weekly_load(data["year"])
    t1_load = next(w for w in workload if w["teacher"].id == t1.id)
    assert t1_load["total_periods"] == 1
    assert t1_load["shifts_breakdown"]["Morning Shift"] == 1

    # 6. Attention list
    # Deactivate t1's assignment to trigger attention
    assignment = SubjectTeacherAssignment.objects.get(section=sec_1a, subject=math)
    assignment.is_active = False
    assignment.save()

    attention = get_entries_needing_attention(data["year"])
    assert len(attention) == 1
    assert "No active subject teacher assigned" in attention[0]["reasons"][0]


@pytest.mark.django_db(transaction=True)
def test_concurrent_placements_yield_exactly_one_success(timetable_setup):
    """
    Two real concurrent transactions placing the same teacher at the same time
    must yield exactly one success and one failure.
    """
    data = timetable_setup
    user = data["user"]
    sec_1a = data["sec_1a"]
    sec_1b = data["sec_1b"]
    math = data["math"]
    p_m1 = data["p_m1"]

    results = []

    def try_place(section):
        # Create a fresh database connection per thread
        from django.db import connection
        try:
            place_entry(section=section, weekday=2, period=p_m1, subject=math, actor=user)
            results.append("SUCCESS")
        except Exception as e:
            results.append(f"FAILED: {type(e).__name__}")
        finally:
            connection.close()

    t1 = threading.Thread(target=try_place, args=(sec_1a,))
    t2 = threading.Thread(target=try_place, args=(sec_1b,))

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert results.count("SUCCESS") == 1
    assert len([r for r in results if r.startswith("FAILED")]) == 1

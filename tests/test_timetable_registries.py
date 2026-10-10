import pytest
from datetime import time, date
from django.core.exceptions import ValidationError
from django.core.management import call_command

from apps.academics.models import AcademicYear, GradeLevel, Section, Subject, Shift, GradeLevelSubject
from apps.academics.services import archive_academic_entity
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus, SubjectTeacherAssignment
from apps.staff.services import (
    assign_subject_teacher, update_staff_member, update_staff_status, end_assignment
)
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.core.models import AuditEvent
from apps.timetable.models import TeachingDay, Period, PeriodKind, TimetableEntry
from apps.timetable.services import update_teaching_days, place_entry
from apps.timetable.selectors import get_entries_needing_attention


@pytest.fixture
def reg_setup(db):
    call_command("setup_initial_timetable_data")
    update_teaching_days([0, 1, 2, 3, 4])

    user = User.objects.create_user(phone_number="252615000004", first_name="Admin", last_name="User")
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    user.roles.add(admin_role)

    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30), is_current=True)

    shift_m, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': "Morning Shift", 'order': 1})
    shift_m.name = "Morning Shift"
    shift_m.start_time = time(7, 30)
    shift_m.end_time = time(12, 30)
    shift_m.is_active = True
    shift_m.save()

    shift_a, _ = Shift.objects.get_or_create(code="AFTERNOON", defaults={'name': "Afternoon Shift", 'order': 2})
    shift_a.name = "Afternoon Shift"
    shift_a.start_time = time(12, 30)
    shift_a.end_time = time(17, 30)
    shift_a.is_active = True
    shift_a.save()

    for s in Shift.objects.exclude(pk__in=[shift_m.pk, shift_a.pk]):
        s.is_active = False
        s.save()

    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    sec_a = Section.objects.create(name="1-A", grade_level=grade, academic_year=year, shift=shift_m)
    sec_b = Section.objects.create(name="1-B", grade_level=grade, academic_year=year, shift=shift_m)

    math = Subject.objects.create(name="Math", code="MTH")
    english = Subject.objects.create(name="English", code="ENG")
    GradeLevelSubject.objects.create(grade_level=grade, subject=math)
    GradeLevelSubject.objects.create(grade_level=grade, subject=english)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER)
    
    teacher1 = StaffMember.objects.create(
        staff_number="STF-0201",
        first_name="Abdi",
        last_name="Warsame",
        gender="MALE",
        phone_number="+252618000201",
        position=pos,
        status=StaffStatus.ACTIVE,
        hire_date=date(2026, 1, 1),
    )
    teacher1.shifts.add(shift_m, shift_a)

    teacher2 = StaffMember.objects.create(
        staff_number="STF-0202",
        first_name="Hawa",
        last_name="Jama",
        gender="FEMALE",
        phone_number="+252618000202",
        position=pos,
        status=StaffStatus.ACTIVE,
        hire_date=date(2026, 1, 1),
    )
    teacher2.shifts.add(shift_m)

    p1 = Period.objects.create(shift=shift_m, name="P1", order=1, start_time=time(8, 0), end_time=time(8, 45), kind=PeriodKind.LESSON)
    p2 = Period.objects.create(shift=shift_m, name="P2", order=2, start_time=time(8, 45), end_time=time(9, 30), kind=PeriodKind.LESSON)

    # Initial assignment: teacher1 teaches Math in 1-A
    asgn_math = SubjectTeacherAssignment.objects.create(section=sec_a, subject=math, staff=teacher1, is_active=True, created_by=user)
    # teacher2 teaches English in 1-B
    asgn_eng = SubjectTeacherAssignment.objects.create(section=sec_b, subject=english, staff=teacher2, is_active=True, created_by=user)

    return {
        "user": user,
        "year": year,
        "shift_m": shift_m,
        "shift_a": shift_a,
        "grade": grade,
        "sec_a": sec_a,
        "sec_b": sec_b,
        "math": math,
        "english": english,
        "teacher1": teacher1,
        "teacher2": teacher2,
        "p1": p1,
        "p2": p2,
        "asgn_math": asgn_math,
        "asgn_eng": asgn_eng,
    }


@pytest.mark.django_db
def test_subject_assignment_listener_double_booking_and_repointing(reg_setup):
    data = reg_setup
    user = data["user"]
    sec_a = data["sec_a"]
    sec_b = data["sec_b"]
    math = data["math"]
    english = data["english"]
    teacher1 = data["teacher1"]
    teacher2 = data["teacher2"]
    p1 = data["p1"]
    p2 = data["p2"]

    # Place entry for teacher1 in 1-A (Monday P1)
    entry_1a, _ = place_entry(section=sec_a, weekday=0, period=p1, subject=math, actor=user)
    assert entry_1a.staff == teacher1

    # Place entry for teacher2 in 1-B (Monday P1)
    entry_1b, _ = place_entry(section=sec_b, weekday=0, period=p1, subject=english, actor=user)
    assert entry_1b.staff == teacher2

    # Attempt to assign teacher1 to teach English in 1-B:
    # 1-B English has a scheduled entry on Monday P1, but teacher1 is already teaching Math in 1-A on Monday P1!
    with pytest.raises(ValidationError, match="already scheduled to teach Math in section 1-A"):
        assign_subject_teacher(section=sec_b, subject=english, staff=teacher1, actor=user)

    # Now assign teacher2 to replace teacher1 in 1-A Math for Monday P2 (no conflict)
    # Move entry_1a to P2
    entry_1a.period = p2
    entry_1a.start_time = p2.start_time
    entry_1a.end_time = p2.end_time
    entry_1a.save()

    # Replacing teacher1 with teacher2 in 1-A Math should succeed and re-point active entries!
    assign_subject_teacher(section=sec_a, subject=math, staff=teacher2, actor=user)

    entry_1a.refresh_from_db()
    assert entry_1a.staff == teacher2
    assert AuditEvent.objects.filter(event_type="timetable.entries_repointed").exists()


@pytest.mark.django_db
def test_staff_change_blocker_shift_removal(reg_setup):
    data = reg_setup
    user = data["user"]
    teacher1 = data["teacher1"]
    sec_a = data["sec_a"]
    math = data["math"]
    p1 = data["p1"]

    # Place entry in Morning Shift
    place_entry(section=sec_a, weekday=0, period=p1, subject=math, actor=user)

    # Attempt to remove Morning Shift from teacher1 (keeping only Afternoon Shift)
    with pytest.raises(ValidationError, match="Cannot remove shift: teacher Abdi Warsame has 1 active timetable entries"):
        update_staff_member(
            staff=teacher1,
            data={"shift_ids": [data["shift_a"].id]},
            actor=user
        )

    # Removing unused Afternoon Shift succeeds
    update_staff_member(
        staff=teacher1,
        data={"shift_ids": [data["shift_m"].id]},
        actor=user
    )
    assert set(teacher1.shifts.all()) == {data["shift_m"]}


@pytest.mark.django_db
def test_staff_change_blocker_status_change(reg_setup):
    data = reg_setup
    user = data["user"]
    teacher1 = data["teacher1"]
    sec_a = data["sec_a"]
    math = data["math"]
    p1 = data["p1"]

    # Place entry
    place_entry(section=sec_a, weekday=0, period=p1, subject=math, actor=user)

    # Change status to ON_LEAVE
    updated = update_staff_status(
        staff=teacher1,
        new_status=StaffStatus.ON_LEAVE,
        reason="Medical leave",
        actor=user
    )
    assert updated.status == StaffStatus.ON_LEAVE
    assert getattr(updated, "affected_entries_count", 0) == 1

    audit = AuditEvent.objects.filter(event_type="STAFF_STATUS_CHANGED").latest("timestamp")
    assert audit.metadata.get("affected_entries_count") == 1


@pytest.mark.django_db
def test_assignment_ended_marks_entries_needs_attention(reg_setup):
    data = reg_setup
    user = data["user"]
    sec_a = data["sec_a"]
    math = data["math"]
    p1 = data["p1"]

    entry, _ = place_entry(section=sec_a, weekday=0, period=p1, subject=math, actor=user)

    # End assignment without replacement
    asgn = data["asgn_math"]
    end_assignment(asgn, actor=user, reason="Teacher reassigned")

    attention = get_entries_needing_attention(data["year"])
    assert len(attention) == 1
    assert attention[0]["entry"].id == entry.id
    assert "No active subject teacher assigned" in attention[0]["reasons"][0]


@pytest.mark.django_db
def test_shift_deactivation_and_time_change_blocker(reg_setup):
    data = reg_setup
    shift_m = data["shift_m"]  # has periods p1 and p2

    # Attempt to deactivate shift_m via clean/save
    shift_m.is_active = False
    with pytest.raises(ValidationError, match="Cannot deactivate shift: Shift 'Morning Shift' has 2 active periods"):
        shift_m.clean()
    shift_m.is_active = True

    # Attempt to change shift times when periods exist
    shift_m.start_time = time(8, 0)
    with pytest.raises(ValidationError, match="Cannot change shift times: Shift 'Morning Shift' has 2 active periods"):
        shift_m.clean()
    shift_m.start_time = time(7, 30)

    # Shift without periods (shift_a) can change times
    shift_a = data["shift_a"]
    shift_a.start_time = time(13, 0)
    shift_a.clean()  # should not raise
    shift_a.save()
    assert shift_a.start_time == time(13, 0)


@pytest.mark.django_db
def test_archive_blockers_for_academic_entities(reg_setup):
    data = reg_setup
    user = data["user"]
    sec_a = data["sec_a"]
    math = data["math"]
    year = data["year"]
    p1 = data["p1"]

    # Place entry
    place_entry(section=sec_a, weekday=0, period=p1, subject=math, actor=user)

    # 1. Section cannot be archived
    with pytest.raises(ValidationError, match="Section '1-A' has 1 active timetable entries"):
        archive_academic_entity("section", sec_a, actor=user)

    # 2. Subject cannot be archived
    with pytest.raises(ValidationError, match="Subject 'Math' has 1 active timetable entries"):
        archive_academic_entity("subject", math, actor=user)

    # 3. AcademicYear cannot be archived
    year.is_current = False
    year.save()
    with pytest.raises(ValidationError, match="Academic year '2026-2027' has 1 active timetable entries"):
        archive_academic_entity("academic_year", year, actor=user)

    # 4. Shift cannot be archived
    with pytest.raises(ValidationError, match="Shift 'Morning Shift' has 2 active periods"):
        archive_academic_entity("shift", data["shift_m"], actor=user)

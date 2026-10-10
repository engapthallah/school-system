import pytest
from datetime import time, date
from django.core.exceptions import ValidationError
from django.core.management import call_command

from apps.academics.models import AcademicYear, GradeLevel, Section, Subject, Shift, GradeLevelSubject
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus, SubjectTeacherAssignment
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.core.models import AuditEvent
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry
from apps.timetable.services import (
    update_teaching_days, create_period, update_period, deactivate_period,
    generate_period_template, set_subject_weekly_load, clear_subject_weekly_load,
    bulk_set_grade_weekly_loads
)
from apps.timetable.selectors import get_setup_checklist


@pytest.fixture
def setup_data(db):
    call_command("setup_initial_timetable_data")
    user = User.objects.create_user(phone_number="252615000002", first_name="Admin", last_name="User")
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    user.roles.add(admin_role)

    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30), is_current=True)
    shift, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': "Morning Shift", 'order': 1})
    shift.start_time = time(7, 30)
    shift.end_time = time(12, 30)
    shift.is_active = True
    shift.save()
    # Ensure any other unconfigured shifts from migrations are inactive or configured
    for other_shift in Shift.objects.exclude(pk=shift.pk):
        other_shift.is_active = False
        other_shift.save()
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    section = Section.objects.create(name="1-A", grade_level=grade, academic_year=year, shift=shift)

    subj_math = Subject.objects.create(name="Math", code="MTH")
    subj_eng = Subject.objects.create(name="English", code="ENG")
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj_math)
    GradeLevelSubject.objects.create(grade_level=grade, subject=subj_eng)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER)
    staff = StaffMember.objects.create(
        staff_number="STF-0002",
        first_name="Farah",
        last_name="Osman",
        gender="MALE",
        phone_number="+252618000002",
        position=pos,
        status=StaffStatus.ACTIVE,
        hire_date=date(2026, 1, 1),
    )
    staff.shifts.add(shift)

    SubjectTeacherAssignment.objects.create(
        section=section,
        subject=subj_math,
        staff=staff,
        is_active=True,
        created_by=user
    )

    return {
        "user": user,
        "year": year,
        "shift": shift,
        "grade": grade,
        "section": section,
        "subj_math": subj_math,
        "subj_eng": subj_eng,
        "staff": staff,
    }


@pytest.mark.django_db
def test_update_teaching_days(setup_data):
    user = setup_data["user"]
    # Enable Monday(0), Tuesday(1), Wednesday(2)
    updated = update_teaching_days([0, 1, 2], actor=user)
    assert len(updated) == 7
    assert TeachingDay.objects.filter(is_teaching=True).count() == 3

    # Audit event written
    audit = AuditEvent.objects.filter(event_type="timetable.teaching_days_updated").latest("timestamp")
    assert audit.actor == user
    assert audit.metadata["teaching_weekdays"] == [0, 1, 2]

    # Cannot switch off Monday if it has an active entry
    p = create_period(
        shift=setup_data["shift"],
        name="P1",
        order=1,
        start_time=time(8, 0),
        end_time=time(8, 45),
        actor=user
    )
    TimetableEntry.objects.create(
        section=setup_data["section"],
        subject=setup_data["subj_math"],
        period=p,
        weekday=0,
        staff=setup_data["staff"],
        academic_year=setup_data["year"],
        start_time=p.start_time,
        end_time=p.end_time,
        created_by=user,
        is_active=True
    )

    # Attempt to disable Monday (only [1, 2] active)
    with pytest.raises(ValidationError, match="Cannot disable Monday as a teaching day: 1 active timetable entries exist"):
        update_teaching_days([1, 2], actor=user)


@pytest.mark.django_db
def test_period_crud_services(setup_data):
    user = setup_data["user"]
    shift = setup_data["shift"]

    # 1. Create period
    p = create_period(
        shift=shift,
        name="Lesson 1",
        order=1,
        start_time=time(8, 0),
        end_time=time(8, 45),
        actor=user
    )
    assert p.pk is not None
    assert AuditEvent.objects.filter(event_type="timetable.period_created", object_id=str(p.pk)).exists()

    # 2. Update period name & order
    p = update_period(p, name="Period 1", order=1, actor=user)
    assert p.name == "Period 1"

    # Add active entry using this period
    TimetableEntry.objects.create(
        section=setup_data["section"],
        subject=setup_data["subj_math"],
        period=p,
        weekday=0,
        staff=setup_data["staff"],
        academic_year=setup_data["year"],
        start_time=p.start_time,
        end_time=p.end_time,
        created_by=user,
        is_active=True
    )

    # Attempt to change times when active entries exist -> refused
    with pytest.raises(ValidationError, match="Cannot change period times while 1 active timetable entries use this period"):
        update_period(p, start_time=time(8, 15), actor=user)

    # Attempt to change kind to BREAK when active entries exist -> refused
    with pytest.raises(ValidationError, match="Cannot change period kind to BREAK while 1 active timetable entries use this period"):
        update_period(p, kind=PeriodKind.BREAK, actor=user)

    # Attempt to deactivate period when active entries exist -> refused
    with pytest.raises(ValidationError, match="Cannot deactivate period while 1 active timetable entries use this period"):
        deactivate_period(p, actor=user)

    # If entry deactivated, update times and deactivation succeed
    entry = TimetableEntry.objects.get(period=p)
    entry.is_active = False
    entry.save()

    p = update_period(p, start_time=time(8, 5), end_time=time(8, 50), actor=user)
    assert p.start_time == time(8, 5)

    p = deactivate_period(p, actor=user)
    assert p.is_active is False
    assert AuditEvent.objects.filter(event_type="timetable.period_deactivated", object_id=str(p.pk)).exists()


@pytest.mark.django_db
def test_generate_period_template(setup_data):
    user = setup_data["user"]
    shift = setup_data["shift"]  # 07:30 - 12:30 (300 mins)

    # Preview generation
    breaks = [
        {"after_lesson": 2, "duration_minutes": 15, "name": "Morning Break"},
    ]
    preview = generate_period_template(
        shift=shift,
        lesson_minutes=45,
        first_lesson_start=time(7, 30),
        breaks=breaks,
        confirm=False,
        actor=user
    )
    # Check proposed periods
    assert len(preview) >= 5
    assert preview[0]["name"] == "Period 1"
    assert preview[0]["kind"] == PeriodKind.LESSON
    assert preview[0]["start_time"] == time(7, 30)
    assert preview[0]["end_time"] == time(8, 15)

    assert preview[1]["name"] == "Period 2"
    assert preview[1]["start_time"] == time(8, 15)
    assert preview[1]["end_time"] == time(9, 0)

    assert preview[2]["name"] == "Morning Break"
    assert preview[2]["kind"] == PeriodKind.BREAK
    assert preview[2]["start_time"] == time(9, 0)
    assert preview[2]["end_time"] == time(9, 15)

    assert preview[3]["name"] == "Period 3"
    assert preview[3]["start_time"] == time(9, 15)
    assert preview[3]["end_time"] == time(10, 0)

    # No periods created in DB yet
    assert Period.objects.filter(shift=shift).count() == 0

    # Confirm generation
    created = generate_period_template(
        shift=shift,
        lesson_minutes=45,
        first_lesson_start=time(7, 30),
        breaks=breaks,
        confirm=True,
        actor=user
    )
    assert Period.objects.filter(shift=shift, is_active=True).count() == len(created)
    assert AuditEvent.objects.filter(event_type="timetable.period_template_generated").exists()

    # Re-generating when active periods exist is refused
    with pytest.raises(ValidationError, match="already has active periods"):
        generate_period_template(
            shift=shift,
            lesson_minutes=45,
            first_lesson_start=time(7, 30),
            confirm=False,
            actor=user
        )


@pytest.mark.django_db
def test_subject_weekly_loads_services(setup_data):
    user = setup_data["user"]
    grade = setup_data["grade"]
    subj_math = setup_data["subj_math"]
    subj_eng = setup_data["subj_eng"]

    # 1. Set load
    load = set_subject_weekly_load(grade, subj_math, 5, actor=user)
    assert load.periods_per_week == 5
    assert AuditEvent.objects.filter(event_type="timetable.weekly_load_set", object_id=str(load.pk)).exists()

    # Update load
    load2 = set_subject_weekly_load(grade, subj_math, 6, actor=user)
    assert load2.pk == load.pk
    assert load2.periods_per_week == 6

    # 2. Clear load
    cleared = clear_subject_weekly_load(grade, subj_math, actor=user)
    assert cleared is True
    assert SubjectWeeklyLoad.objects.filter(grade_level=grade, subject=subj_math, is_active=True).count() == 0
    assert AuditEvent.objects.filter(event_type="timetable.weekly_load_cleared").exists()

    # 3. Bulk set loads
    bulk_result = bulk_set_grade_weekly_loads(
        grade_level=grade,
        loads_map={
            str(subj_math.pk): 4,
            str(subj_eng.pk): 3,
        },
        actor=user
    )
    assert bulk_result["updated"] == 2
    assert SubjectWeeklyLoad.objects.filter(grade_level=grade, is_active=True).count() == 2


@pytest.mark.django_db
def test_setup_checklist_selector(setup_data):
    year = setup_data["year"]
    checklist = get_setup_checklist(year)

    # Before setting days, teaching_days step is incomplete
    assert checklist["steps"]["teaching_days"]["status"] == "incomplete"

    # Set teaching days
    update_teaching_days([0, 1, 2, 3, 4])
    checklist = get_setup_checklist(year)
    assert checklist["steps"]["teaching_days"]["status"] == "complete"
    assert checklist["steps"]["shift_times"]["status"] == "complete"

    # Generate periods
    generate_period_template(
        shift=setup_data["shift"],
        lesson_minutes=45,
        first_lesson_start=time(7, 30),
        confirm=True
    )
    checklist = get_setup_checklist(year)
    assert checklist["steps"]["periods"]["status"] == "complete"

    # Assignments: 1 assigned, 1 unassigned
    assert checklist["steps"]["assignments"]["assigned_count"] == 1
    assert checklist["steps"]["assignments"]["unassigned_count"] == 1
    assert checklist["steps"]["assignments"]["status"] == "partial"

    # Timetables: 0 built
    assert checklist["steps"]["timetables"]["sections_without_entries"] == 1
    assert checklist["steps"]["timetables"]["status"] == "incomplete"
    assert checklist["ready_to_build"] is True

import pytest
from datetime import time, date
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.contrib.admin.sites import AdminSite
from django.db import IntegrityError, transaction
from django.test import RequestFactory

from apps.academics.models import AcademicYear, GradeLevel, Section, Subject, Shift, GradeLevelSubject
from apps.staff.models import Position, StaffCategory, StaffMember, StaffStatus
from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.timetable.models import TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, TimetableEntry
from apps.timetable.admin import TeachingDayAdmin, PeriodAdmin, SubjectWeeklyLoadAdmin, TimetableEntryAdmin


class MockSuperUser:
    def has_perm(self, perm):
        return True
    @property
    def is_active(self):
        return True
    @property
    def is_staff(self):
        return True


@pytest.fixture
def base_setup(db):
    user = User.objects.create_user(phone_number="252615000001", first_name="Admin", last_name="User")
    admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    user.roles.add(admin_role)
    year = AcademicYear.objects.create(name="2026-2027", start_date=date(2026, 9, 1), end_date=date(2027, 6, 30))
    shift_morning = Shift.objects.create(name="Morning Shift", code="MORN", start_time=time(7, 30), end_time=time(12, 30))
    shift_afternoon = Shift.objects.create(name="Afternoon Shift", code="AFT", start_time=time(12, 45), end_time=time(17, 45))
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1)
    section = Section.objects.create(name="1-A", grade_level=grade, academic_year=year, shift=shift_morning)
    subject = Subject.objects.create(name="Math", code="MTH")
    GradeLevelSubject.objects.create(grade_level=grade, subject=subject)

    cat_teach, _ = StaffCategory.objects.get_or_create(code='TEACHING', defaults={'name': 'Teaching'})
    pos = Position.objects.create(title="Teacher", category=cat_teach, default_role_code=RoleCode.TEACHER)
    staff = StaffMember.objects.create(
        staff_number="STF-0001",
        first_name="Ahmed",
        last_name="Ali",
        gender="MALE",
        phone_number="+252618000001",
        position=pos,
        status=StaffStatus.ACTIVE,
        hire_date=date(2026, 1, 1),
    )
    staff.shifts.add(shift_morning)
    return {
        "user": user,
        "year": year,
        "shift_morning": shift_morning,
        "shift_afternoon": shift_afternoon,
        "grade": grade,
        "section": section,
        "subject": subject,
        "staff": staff,
    }


@pytest.mark.django_db
def test_setup_initial_timetable_data_idempotent():
    call_command("setup_initial_timetable_data")
    assert TeachingDay.objects.count() == 7

    mon = TeachingDay.objects.get(weekday=0)
    assert mon.is_teaching is False
    assert mon.name == "Monday"

    # Edit a day
    mon.is_teaching = True
    mon.save()

    # Re-running setup command does not overwrite edit
    call_command("setup_initial_timetable_data")
    mon.refresh_from_db()
    assert mon.is_teaching is True
    assert TeachingDay.objects.count() == 7


@pytest.mark.django_db
def test_period_validation_rules(base_setup):
    shift = base_setup["shift_morning"]

    # Shift must have start and end times
    shift_no_times = Shift.objects.create(name="No Time Shift", code="NOTIME")
    p_invalid_shift = Period(shift=shift_no_times, name="P1", order=1, start_time=time(8, 0), end_time=time(8, 45))
    with pytest.raises(ValidationError, match="does not have start and end times configured"):
        p_invalid_shift.clean()

    # end_time <= start_time
    p_bad_times = Period(shift=shift, name="P1", order=1, start_time=time(9, 0), end_time=time(8, 45))
    with pytest.raises(ValidationError, match="Period end time must be later than start time"):
        p_bad_times.clean()

    # Outside shift bounds (shift is 07:30 to 12:30)
    p_before_shift = Period(shift=shift, name="Early", order=1, start_time=time(7, 0), end_time=time(8, 0))
    with pytest.raises(ValidationError, match="cannot be earlier than shift start time"):
        p_before_shift.clean()

    p_after_shift = Period(shift=shift, name="Late", order=1, start_time=time(12, 0), end_time=time(13, 0))
    with pytest.raises(ValidationError, match="cannot be later than shift end time"):
        p_after_shift.clean()

    # Valid period
    p_valid = Period(shift=shift, name="Period 1", order=1, start_time=time(8, 0), end_time=time(8, 45), kind=PeriodKind.LESSON)
    p_valid.full_clean()
    p_valid.save()
    assert p_valid.pk is not None


@pytest.mark.django_db
def test_period_unique_shift_order(base_setup):
    shift = base_setup["shift_morning"]
    Period.objects.create(shift=shift, name="P1", order=1, start_time=time(8, 0), end_time=time(8, 45))

    # Duplicate order for active period
    p2 = Period(shift=shift, name="P2", order=1, start_time=time(9, 0), end_time=time(9, 45))
    with pytest.raises(ValidationError, match="A period with order 1 already exists for this shift"):
        p2.clean()


@pytest.mark.django_db
def test_period_exclusion_constraint_overlap(base_setup):
    shift = base_setup["shift_morning"]
    # P1: 08:00 - 08:45
    Period.objects.create(shift=shift, name="P1", order=1, start_time=time(8, 0), end_time=time(8, 45))

    # Overlapping: 08:30 - 09:15 in same shift rejected by exclusion constraint / full_clean
    with pytest.raises((ValidationError, IntegrityError)):
        with transaction.atomic():
            Period.objects.create(shift=shift, name="Overlap", order=2, start_time=time(8, 30), end_time=time(9, 15))

    # Bypassing full_clean via bulk_create directly proves PostgreSQL database ExclusionConstraint raises IntegrityError!
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Period.objects.bulk_create([
                Period(shift=shift, name="DirectDBOverlap", order=3, start_time=time(8, 30), end_time=time(9, 15))
            ])

    # Adjacent: 08:45 - 09:30 allowed!
    p_adj = Period.objects.create(shift=shift, name="P2", order=2, start_time=time(8, 45), end_time=time(9, 30))
    assert p_adj.pk is not None

    # Different shift can have exact same time!
    shift2 = base_setup["shift_afternoon"]
    # shift2 is 12:45 to 17:45. Let's create an overlapping time within shift2:
    p_shift2 = Period.objects.create(shift=shift2, name="P1-Afternoon", order=1, start_time=time(13, 0), end_time=time(13, 45))
    assert p_shift2.pk is not None


@pytest.mark.django_db
def test_subject_weekly_load_validation(base_setup):
    grade = base_setup["grade"]
    subject = base_setup["subject"]

    # Subject taught in grade
    load = SubjectWeeklyLoad(grade_level=grade, subject=subject, periods_per_week=5)
    load.full_clean()
    load.save()

    # periods_per_week must be > 0
    load_zero = SubjectWeeklyLoad(grade_level=grade, subject=subject, periods_per_week=0)
    with pytest.raises(ValidationError, match="Periods per week must be at least 1"):
        load_zero.clean()

    # Subject not in grade
    other_subject = Subject.objects.create(name="Biology", code="BIO")
    load_not_in_grade = SubjectWeeklyLoad(grade_level=grade, subject=other_subject, periods_per_week=3)
    with pytest.raises(ValidationError, match="is not taught in"):
        load_not_in_grade.clean()

    # Duplicate active load
    dup_load = SubjectWeeklyLoad(grade_level=grade, subject=subject, periods_per_week=4)
    with pytest.raises(ValidationError, match="already exists"):
        dup_load.clean()


@pytest.mark.django_db
def test_timetable_entry_database_exclusion_constraints(base_setup):
    shift = base_setup["shift_morning"]
    sec = base_setup["section"]
    subj = base_setup["subject"]
    staff = base_setup["staff"]
    year = base_setup["year"]
    user = base_setup["user"]

    p1 = Period.objects.create(shift=shift, name="P1", order=1, start_time=time(8, 0), end_time=time(8, 45))
    p2 = Period.objects.create(shift=shift, name="P2", order=2, start_time=time(8, 45), end_time=time(9, 30))

    entry1 = TimetableEntry.objects.create(
        section=sec,
        subject=subj,
        period=p1,
        weekday=0,
        staff=staff,
        academic_year=year,
        start_time=p1.start_time,
        end_time=p1.end_time,
        created_by=user,
    )
    assert entry1.pk is not None

    # Unique cell (section, weekday, period)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            TimetableEntry.objects.create(
                section=sec,
                subject=subj,
                period=p1,
                weekday=0,
                staff=staff,
                academic_year=year,
                start_time=p1.start_time,
                end_time=p1.end_time,
                created_by=user,
            )

    # Teacher double booking across different sections in the same academic year
    sec2 = Section.objects.create(name="1-B", grade_level=base_setup["grade"], academic_year=year, shift=shift)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            TimetableEntry.objects.create(
                section=sec2,
                subject=subj,
                period=p1,
                weekday=0,
                staff=staff,
                academic_year=year,
                start_time=p1.start_time,
                end_time=p1.end_time,
                created_by=user,
            )

    # Teacher can be scheduled at different period (p2)
    entry2 = TimetableEntry.objects.create(
        section=sec2,
        subject=subj,
        period=p2,
        weekday=0,
        staff=staff,
        academic_year=year,
        start_time=p2.start_time,
        end_time=p2.end_time,
        created_by=user,
    )
    assert entry2.pk is not None


@pytest.mark.django_db
def test_admin_is_read_only(base_setup):
    site = AdminSite()
    req = RequestFactory().get("/admin/")
    req.user = MockSuperUser()

    td_admin = TeachingDayAdmin(TeachingDay, site)
    p_admin = PeriodAdmin(Period, site)
    wl_admin = SubjectWeeklyLoadAdmin(SubjectWeeklyLoad, site)
    te_admin = TimetableEntryAdmin(TimetableEntry, site)

    for admin in [td_admin, p_admin, wl_admin, te_admin]:
        assert admin.has_add_permission(req) is False
        assert admin.has_change_permission(req) is False
        assert admin.has_delete_permission(req) is False

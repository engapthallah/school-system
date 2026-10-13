import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings


@pytest.mark.django_db
def test_seed_demo_data_refuses_when_debug_false():
    with override_settings(DEBUG=False):
        with pytest.raises(CommandError, match="seed_demo_data can only be run in development environments where DEBUG=True"):
            call_command("seed_demo_data")


@pytest.mark.django_db
def test_seed_demo_data_runs_and_is_idempotent():
    with override_settings(DEBUG=True):
        # First execution
        call_command("seed_demo_data")
        from apps.attendance.models import AttendanceSession, AttendanceRecord
        from apps.academics.models import AcademicYear

        demo_year = AcademicYear.objects.get(name="2026-2027 Demo")
        sessions_count_1 = AttendanceSession.objects.filter(academic_year=demo_year).count()
        records_count_1 = AttendanceRecord.objects.filter(session__academic_year=demo_year).count()
        assert sessions_count_1 > 0
        assert records_count_1 > 0

        # Second execution (idempotent)
        call_command("seed_demo_data")
        sessions_count_2 = AttendanceSession.objects.filter(academic_year=demo_year).count()
        records_count_2 = AttendanceRecord.objects.filter(session__academic_year=demo_year).count()
        assert sessions_count_1 == sessions_count_2
        assert records_count_1 == records_count_2

        # Test --remove option
        call_command("seed_demo_data", remove=True)
        assert AttendanceSession.objects.filter(academic_year=demo_year).count() == 0
        assert not AcademicYear.objects.filter(name="2026-2027 Demo").exists()

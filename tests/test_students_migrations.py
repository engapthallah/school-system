import datetime
import pytest
from django.db import connection, transaction, IntegrityError
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_students_migration_0007_unique_active_enrollment_forward_and_backward():
    """
    Test forward and backward migration for students 0007:
    1. At 0007: unique_active_enrollment_per_student enforces at most one active enrollment per student globally.
    2. Attempting a second active enrollment for the same student in a different academic year raises IntegrityError.
    3. Backward migration to 0006 removes the constraint, allowing multi-year active enrollments.
    4. Forward migration to 0007 restores the constraint.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    target_0006 = [('students', '0006_backfill_lifecycle_events')]
    target_0007 = [('students', '0007_enrollment_unique_active_enrollment_per_student')]

    try:
        # 1. Migrate forward to 0007
        executor.migrate(target_0007)
        apps_0007 = executor.loader.project_state(target_0007).apps
        Student = apps_0007.get_model('students', 'Student')
        Enrollment = apps_0007.get_model('students', 'Enrollment')
        Section = apps_0007.get_model('academics', 'Section')
        Shift = apps_0007.get_model('academics', 'Shift')
        AcademicYear = apps_0007.get_model('academics', 'AcademicYear')
        GradeLevel = apps_0007.get_model('academics', 'GradeLevel')

        shift, _ = Shift.objects.get_or_create(code='MORN_0007_TEST', defaults={'name': 'Morning Test', 'order': 1})
        ay1, _ = AcademicYear.objects.get_or_create(
            name='2025/2026 Test 0007',
            defaults={'start_date': datetime.date(2025, 9, 1), 'end_date': datetime.date(2026, 6, 30)}
        )
        ay2, _ = AcademicYear.objects.get_or_create(
            name='2026/2027 Test 0007',
            defaults={'start_date': datetime.date(2026, 9, 1), 'end_date': datetime.date(2027, 6, 30)}
        )
        grade, _ = GradeLevel.objects.get_or_create(short_code='G1_0007_TEST', defaults={'name': 'Grade 1', 'order': 1})
        sec1, _ = Section.objects.get_or_create(name='1A Test', defaults={'grade_level': grade, 'academic_year': ay1, 'shift': shift})
        sec2, _ = Section.objects.get_or_create(name='1B Test', defaults={'grade_level': grade, 'academic_year': ay2, 'shift': shift})

        student, _ = Student.objects.get_or_create(
            admission_number='TEST-0007-01',
            defaults={
                'first_name': 'Test',
                'last_name': 'Student',
                'date_of_birth': datetime.date(2018, 1, 1),
                'gender': 'MALE'
            }
        )

        # First active enrollment succeeds
        e1 = Enrollment.objects.create(
            student=student,
            academic_year=ay1,
            section=sec1,
            status='ENROLLED',
            start_date=datetime.date(2025, 9, 1)
        )
        assert e1.id is not None

        # At 0007: Second active enrollment for SAME student in DIFFERENT year MUST fail with IntegrityError
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                Enrollment.objects.create(
                    student=student,
                    academic_year=ay2,
                    section=sec2,
                    status='ENROLLED',
                    start_date=datetime.date(2026, 9, 1)
                )

        # 2. Migrate backward to 0006
        executor.loader.build_graph()
        executor.migrate(target_0006)
        apps_0006 = executor.loader.project_state(target_0006).apps
        Enrollment_0006 = apps_0006.get_model('students', 'Enrollment')

        # At 0006: Second active enrollment in DIFFERENT year succeeds because constraint does not exist yet
        e2 = Enrollment_0006.objects.create(
            student_id=student.id,
            academic_year_id=ay2.id,
            section_id=sec2.id,
            status='ENROLLED',
            start_date=datetime.date(2026, 9, 1)
        )
        assert e2.id is not None

        # Clean up second enrollment before migrating forward again so unique index can be created
        e2.delete()

        # 3. Migrate forward back to 0007
        executor.loader.build_graph()
        executor.migrate(target_0007)

    finally:
        # Ensure latest state restored cleanly
        executor.loader.build_graph()
        executor.migrate([
            ('students', '0007_enrollment_unique_active_enrollment_per_student'),
            ('attendance', '0009_attendancesession_version'),
        ])

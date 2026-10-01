import datetime
import concurrent.futures
import pytest
from django.db import connection, transaction
from django.core.exceptions import ValidationError
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import Student, AdmissionCounter, Enrollment, EnrollmentStatus
from apps.students.services import generate_admission_number, enroll_student_in_section


@pytest.mark.django_db(transaction=True)
def test_concurrent_section_enrollment_last_seat():
    """Test two simultaneous multithreaded enrollments for the last seat: exactly one succeeds."""
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30), is_current=True
    )
    grade = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=4)
    # Section with capacity 1
    section = Section.objects.create(grade_level=grade, academic_year=year, name="A", capacity=1)

    student1 = Student.objects.create(first_name="First", last_name="Student", date_of_birth=datetime.date(2018, 1, 1), gender="MALE")
    student2 = Student.objects.create(first_name="Second", last_name="Student", date_of_birth=datetime.date(2018, 2, 2), gender="FEMALE")

    results = []
    errors = []

    def attempt_enroll(student_id):
        # Open separate DB connection per thread in Django
        connection.close()
        try:
            st = Student.objects.get(id=student_id)
            sec = Section.objects.get(id=section.id)
            yr = AcademicYear.objects.get(id=year.id)
            enrollment = enroll_student_in_section(st, sec, yr)
            results.append(enrollment)
        except ValidationError as e:
            errors.append(e)
        finally:
            connection.close()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(attempt_enroll, student1.id)
        f2 = executor.submit(attempt_enroll, student2.id)
        concurrent.futures.wait([f1, f2])

    # Exactly one enrollment succeeded, one failed with capacity error
    assert len(results) == 1
    assert len(errors) == 1
    assert "at full capacity" in str(errors[0])
    assert Enrollment.objects.filter(section=section, status=EnrollmentStatus.ENROLLED).count() == 1


@pytest.mark.django_db(transaction=True)
def test_concurrent_admission_number_generation():
    """Test parallel multithreaded admission number generation: all generated numbers are unique with no gaps reused."""
    year = AcademicYear.objects.create(
        name="2026-2027", start_date=datetime.date(2026, 9, 1), end_date=datetime.date(2027, 6, 30), is_current=True
    )

    admission_numbers = []

    def generate_num():
        connection.close()
        try:
            num = generate_admission_number(year)
            admission_numbers.append(num)
        finally:
            connection.close()

    thread_count = 10
    with concurrent.futures.ThreadPoolExecutor(max_workers=thread_count) as executor:
        futures = [executor.submit(generate_num) for _ in range(thread_count)]
        concurrent.futures.wait(futures)

    assert len(admission_numbers) == thread_count
    # All generated numbers must be unique
    assert len(set(admission_numbers)) == thread_count

    # Check that sequences range strictly from 0001 to 0010
    expected = {f"ADM-2026-{i:04d}" for i in range(1, thread_count + 1)}
    assert set(admission_numbers) == expected
    assert AdmissionCounter.objects.get(year=2026).last_sequence == thread_count

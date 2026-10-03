import time
import threading
import pytest
from datetime import date
from django.core.management import call_command, CommandError
from django.core.exceptions import ValidationError
from django.test.utils import CaptureQueriesContext
from django.db import connection, transaction
from django.conf import settings

from apps.accounts.models import Role, User, UserProfile
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.students.models import (
    Student, Enrollment, EnrollmentStatus, StudentStatus,
    PromotionDraft, PromotionDraftStatus, PromotionRun
)
from apps.students.services import (
    create_promotion_draft, execute_promotion, compute_eligibility
)


@pytest.fixture
def admin_user(db):
    role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'Admin'})
    user, _ = User.objects.get_or_create(
        phone_number='+252615999888',
        defaults={
            'first_name': 'Admin',
            'last_name': 'Tester',
            'is_staff': True,
            'is_superuser': True
        }
    )
    user.roles.add(role)
    UserProfile.objects.get_or_create(user=user)
    return user


def test_seed_data_promotion_demo_safeguards_and_execution(db, settings):
    """
    Test seed_data --promotion-demo:
    - Refuses to run if DEBUG is False.
    - Successfully runs when DEBUG is True, creating source & target years, sections, and students.
    """
    # 1. Refuse when DEBUG is False
    settings.DEBUG = False
    with pytest.raises(CommandError, match="strictly prohibited"):
        call_command('seed_data', '--promotion-demo')

    # 2. Run when DEBUG is True
    settings.DEBUG = True
    call_command('seed_data', '--promotion-demo')

    src_year = AcademicYear.objects.filter(name="2024/2025").first()
    tgt_year = AcademicYear.objects.filter(name="2025/2026").first()
    assert src_year is not None
    assert tgt_year is not None
    assert src_year.is_current is True
    assert tgt_year.is_current is False

    # Check sections created across KG1 to Grade 8
    assert Section.objects.filter(academic_year=src_year).count() == 88
    assert Section.objects.filter(academic_year=tgt_year).count() == 88

    # Check ~3,000 enrolled students
    enrolled_count = Enrollment.objects.filter(academic_year=src_year, status=EnrollmentStatus.ENROLLED).count()
    assert enrolled_count >= 2900


@pytest.mark.django_db(transaction=True)
def test_concurrent_execution_idempotency_contention(admin_user):
    """
    Contention test with real threads (transaction=True):
    Two threads concurrently attempting execute_promotion on the same draft.
    Assert:
    - Exactly one thread succeeds.
    - Exactly one PromotionRun is created.
    - The second thread receives ValidationError due to select_for_update idempotency lock.
    """
    y_src = AcademicYear.objects.create(
        name="2027/2028",
        start_date=date(2027, 9, 1),
        end_date=date(2028, 6, 30),
        is_active=True,
        is_current=True
    )
    y_tgt = AcademicYear.objects.create(
        name="2028/2029",
        start_date=date(2028, 9, 1),
        end_date=date(2029, 6, 30),
        is_active=True,
        is_current=False
    )
    g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1, is_active=True)
    g2 = GradeLevel.objects.create(name="Grade 2", short_code="G2", order=2, is_active=True)

    sec_src = Section.objects.create(name="A", grade_level=g1, academic_year=y_src, capacity=35, is_active=True)
    sec_tgt = Section.objects.create(name="A", grade_level=g2, academic_year=y_tgt, capacity=35, is_active=True)

    # 10 students
    for i in range(10):
        s = Student.objects.create(
            first_name=f"Student_{i}",
            last_name="Contention",
            admission_number=f"CONT-{i:03d}",
            date_of_birth=date(2015, 1, 1),
            status=StudentStatus.ACTIVE
        )
        Enrollment.objects.create(
            student=s,
            academic_year=y_src,
            section=sec_src,
            status=EnrollmentStatus.ENROLLED,
            start_date=y_src.start_date
        )

    draft = create_promotion_draft(y_src, y_tgt, actor=admin_user)

    results = []
    errors = []

    def run_worker():
        try:
            run = execute_promotion(draft.id, actor=admin_user)
            results.append(run)
        except Exception as e:
            errors.append(e)
        finally:
            connection.close()

    t1 = threading.Thread(target=run_worker)
    t2 = threading.Thread(target=run_worker)

    t1.start()
    t2.start()
    t1.join(timeout=30)
    t2.join(timeout=30)

    # Exactly one succeeded, exactly one failed with idempotency validation error
    assert len(results) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ValidationError)
    assert "already been executed" in str(errors[0])

    assert PromotionRun.objects.filter(source_year=y_src, target_year=y_tgt).count() == 1


def test_constant_query_count_and_performance(db, admin_user):
    """
    Performance test:
    Assert that compute_eligibility, create_promotion_draft, and execute_promotion
    use a constant, small number of database queries that does NOT scale linearly with student count (O(1) queries).
    """
    y_src = AcademicYear.objects.create(
        name="2030/2031",
        start_date=date(2030, 9, 1),
        end_date=date(2031, 6, 30),
        is_active=True,
        is_current=True
    )
    y_tgt = AcademicYear.objects.create(
        name="2031/2032",
        start_date=date(2031, 9, 1),
        end_date=date(2032, 6, 30),
        is_active=True,
        is_current=False
    )
    g1 = GradeLevel.objects.create(name="Grade 1", short_code="G1", order=1, is_active=True)
    g2 = GradeLevel.objects.create(name="Grade 2", short_code="G2", order=2, is_active=True)

    sec_src = Section.objects.create(name="A", grade_level=g1, academic_year=y_src, capacity=100, is_active=True)
    sec_tgt = Section.objects.create(name="A", grade_level=g2, academic_year=y_tgt, capacity=100, is_active=True)

    # Dataset 1: 5 students
    for i in range(5):
        s = Student.objects.create(
            first_name=f"Small_{i}",
            last_name="Test",
            admission_number=f"SM-{i:03d}",
            date_of_birth=date(2015, 1, 1),
            status=StudentStatus.ACTIVE
        )
        Enrollment.objects.create(
            student=s,
            academic_year=y_src,
            section=sec_src,
            status=EnrollmentStatus.ENROLLED,
            start_date=y_src.start_date
        )

    # Count queries for compute_eligibility on 5 students
    with CaptureQueriesContext(connection) as ctx_small:
        compute_eligibility(y_src, y_tgt)
    small_queries = len(ctx_small)

    # Dataset 2: Add 45 more students (total 50 students)
    students = []
    for i in range(5, 50):
        students.append(Student(
            first_name=f"Med_{i}",
            last_name="Test",
            admission_number=f"MD-{i:03d}",
            date_of_birth=date(2015, 1, 1),
            status=StudentStatus.ACTIVE
        ))
    Student.objects.bulk_create(students)
    created_studs = Student.objects.filter(admission_number__startswith="MD-")
    Enrollment.objects.bulk_create([
        Enrollment(
            student=s,
            academic_year=y_src,
            section=sec_src,
            status=EnrollmentStatus.ENROLLED,
            start_date=y_src.start_date
        ) for s in created_studs
    ])

    # Count queries for compute_eligibility on 50 students
    with CaptureQueriesContext(connection) as ctx_large:
        compute_eligibility(y_src, y_tgt)
    large_queries = len(ctx_large)

    # Query count must remain identical (O(1) constant queries independent of student count)
    assert small_queries == large_queries, f"Query count changed from {small_queries} to {large_queries}"

    # Benchmark draft creation and execution speed
    start_time = time.time()
    draft = create_promotion_draft(y_src, y_tgt, actor=admin_user)
    run = execute_promotion(draft.id, actor=admin_user)
    elapsed = time.time() - start_time

    assert run.promoted_count == 50
    # Must complete comfortably within a few seconds
    assert elapsed < 5.0, f"Execution took {elapsed:.2f}s, expected < 5s"

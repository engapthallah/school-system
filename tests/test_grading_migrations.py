import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_grading_migrations_forward_and_backward():
    """
    Test forward and backward migration for apps.grading:
    1. Migrate forward to 0004_scoresheet_status_stamps_and_strict_excused_reason.
    2. Verify scoresheet_status_stamps_valid and updated studentscore_excused_requires_reason exist.
    3. Migrate backward to 0003_assessmentcomponent_kind_and_more and verify 0004 constraints dropped.
    4. Migrate backward to 0002_append_only_triggers and verify 0003 constraints/columns dropped.
    5. Migrate backward to 0001_initial and verify trigger is removed.
    6. Migrate backward to zero and verify all grading tables are dropped.
    7. Migrate forward back to 0004_scoresheet_status_stamps_and_strict_excused_reason.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    target_0001 = [('grading', '0001_initial')]
    target_0002 = [('grading', '0002_append_only_triggers')]
    target_0003 = [('grading', '0003_assessmentcomponent_kind_and_more')]
    target_0004 = [('grading', '0004_scoresheet_status_stamps_and_strict_excused_reason')]
    target_zero = [('grading', None)]

    try:
        # 1. Forward to 0004
        executor.migrate(target_0004)
        with connection.cursor() as cursor:
            # Check scoresheet_status_stamps_valid constraint exists
            cursor.execute("""
                SELECT conname FROM pg_constraint
                WHERE conname = 'scoresheet_status_stamps_valid';
            """)
            assert cursor.fetchone() is not None

            # Check studentscore_excused_requires_reason constraint exists
            cursor.execute("""
                SELECT conname FROM pg_constraint
                WHERE conname = 'studentscore_excused_requires_reason';
            """)
            assert cursor.fetchone() is not None

            # Check kind column and trigger exist
            cursor.execute("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name = 'grading_assessmentcomponent'
                  AND column_name = 'kind';
            """)
            assert cursor.fetchone() is not None

            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is not None

        # 2. Backward to 0003 (unapplies 0004)
        executor.loader.build_graph()
        executor.migrate(target_0003)
        with connection.cursor() as cursor:
            # scoresheet_status_stamps_valid dropped
            cursor.execute("""
                SELECT conname FROM pg_constraint
                WHERE conname = 'scoresheet_status_stamps_valid';
            """)
            assert cursor.fetchone() is None

        # 3. Backward to 0002 (unapplies 0003)
        executor.loader.build_graph()
        executor.migrate(target_0002)
        with connection.cursor() as cursor:
            # Check kind column dropped
            cursor.execute("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name = 'grading_assessmentcomponent'
                  AND column_name = 'kind';
            """)
            assert cursor.fetchone() is None

            # Trigger still exists at 0002
            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is not None

        # 4. Backward to 0001 (unapplies 0002 trigger)
        executor.loader.build_graph()
        executor.migrate(target_0001)
        with connection.cursor() as cursor:
            # Trigger dropped
            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is None

            # Tables still exist
            cursor.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'grading_termgradesnapshot'
                );
            """)
            assert cursor.fetchone()[0] is True

        # 5. Backward to zero (drops all grading tables)
        executor.loader.build_graph()
        executor.migrate(target_zero)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'grading_termgradesnapshot'
                );
            """)
            assert cursor.fetchone()[0] is False

        # 6. Forward back to 0004
        executor.loader.build_graph()
        executor.migrate(target_0004)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT conname FROM pg_constraint
                WHERE conname = 'scoresheet_status_stamps_valid';
            """)
            assert cursor.fetchone() is not None

            cursor.execute("""
                SELECT conname FROM pg_constraint
                WHERE conname = 'studentscore_excused_requires_reason';
            """)
            assert cursor.fetchone() is not None

            cursor.execute("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name = 'grading_assessmentcomponent'
                  AND column_name = 'kind';
            """)
            assert cursor.fetchone() is not None

            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is not None

    finally:
        # Ensure clean state at target_0004
        executor.loader.build_graph()
        executor.migrate(target_0004)

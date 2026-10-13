import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_grading_migrations_forward_and_backward():
    """
    Test forward and backward migration for apps.grading:
    1. Migrate forward to 0003_assessmentcomponent_kind_and_more.
    2. Verify kind column, new constraints, and append-only trigger exist.
    3. Migrate backward to 0002_append_only_triggers and verify 0003 constraints/columns dropped.
    4. Migrate backward to 0001_initial and verify trigger is removed.
    5. Migrate backward to zero and verify all grading tables are dropped.
    6. Migrate forward back to 0003_assessmentcomponent_kind_and_more.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    target_0001 = [('grading', '0001_initial')]
    target_0002 = [('grading', '0002_append_only_triggers')]
    target_0003 = [('grading', '0003_assessmentcomponent_kind_and_more')]
    target_zero = [('grading', None)]

    try:
        # 1. Forward to 0003
        executor.migrate(target_0003)
        with connection.cursor() as cursor:
            # Check table exists
            cursor.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'grading_assessmentcomponent'
                );
            """)
            assert cursor.fetchone()[0] is True

            # Check kind column exists
            cursor.execute("""
                SELECT column_name 
                FROM information_schema.columns 
                WHERE table_name = 'grading_assessmentcomponent'
                  AND column_name = 'kind';
            """)
            assert cursor.fetchone() is not None

            # Check trigger exists
            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is not None

        # 2. Backward to 0002 (unapplies 0003)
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

        # 3. Backward to 0001 (unapplies 0002 trigger)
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

        # 4. Backward to zero (drops all grading tables)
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

        # 5. Forward back to 0003
        executor.loader.build_graph()
        executor.migrate(target_0003)
        with connection.cursor() as cursor:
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
        # Ensure clean state at target_0003
        executor.loader.build_graph()
        executor.migrate(target_0003)

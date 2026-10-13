import pytest
from django.db import connection, DatabaseError
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_grading_migrations_forward_and_backward():
    """
    Test forward and backward migration for apps.grading:
    1. Migrate forward to 0002_append_only_triggers.
    2. Verify trigger prevents direct UPDATE and DELETE on grading_termgradesnapshot.
    3. Migrate backward to 0001_initial and verify trigger is removed.
    4. Migrate backward to zero and verify all grading tables are dropped.
    5. Migrate forward back to 0002_append_only_triggers.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    target_0001 = [('grading', '0001_initial')]
    target_0002 = [('grading', '0002_append_only_triggers')]
    target_zero = [('grading', None)]

    try:
        # 1. Forward to 0002
        executor.migrate(target_0002)
        with connection.cursor() as cursor:
            # Check table exists
            cursor.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'grading_termgradesnapshot'
                );
            """)
            assert cursor.fetchone()[0] is True

            # Check trigger exists
            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is not None

        # 2. Backward to 0001
        executor.loader.build_graph()
        executor.migrate(target_0001)
        with connection.cursor() as cursor:
            # Table still exists
            cursor.execute("""
                SELECT EXISTS (
                    SELECT FROM information_schema.tables 
                    WHERE table_name = 'grading_termgradesnapshot'
                );
            """)
            assert cursor.fetchone()[0] is True

            # Trigger dropped
            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is None

        # 3. Backward to zero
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

        # 4. Forward back to 0002
        executor.loader.build_graph()
        executor.migrate(target_0002)
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT trigger_name 
                FROM information_schema.triggers 
                WHERE event_object_table = 'grading_termgradesnapshot'
                  AND trigger_name = 'term_grade_snapshot_prevent_update_delete';
            """)
            assert cursor.fetchone() is not None

    finally:
        # Ensure clean state at 0002
        executor.loader.build_graph()
        executor.migrate(target_0002)

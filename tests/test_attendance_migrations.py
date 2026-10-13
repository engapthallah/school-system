import datetime
import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone


@pytest.mark.django_db(transaction=True)
def test_attendance_migration_forward_and_backward():
    """
    Automated migration test on seeded legacy data (User Requirement 3):
    1. Migrates back to ('attendance', '0004_staff_append_only_triggers').
    2. Seeds legacy-state rows at 0004:
       - Duplicate (section, date) pair with conflicting records.
       - A legacy AttendanceCorrection row.
       - A normal OPEN session.
    3. Migrates forward to 0005:
       - Confirms deterministic survivor kept and duplicates removed.
       - Confirms conflict logged and persisted to AuditEvent.
       - Confirms OPEN -> DRAFT status conversion.
       - Confirms shift and academic_year populated from section.
       - Confirms legacy AttendanceCorrection converted to AuditEvent.
       - Confirms AttendanceCorrection table dropped.
    4. Migrates backward from 0005 to 0004:
       - Confirms DRAFT -> OPEN reversal.
       - Confirms AttendanceCorrection table restored.
    5. Migrates forward again to 0005 to leave database in latest clean state.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    old_target = [('attendance', '0004_staff_append_only_triggers')]
    new_target = [('attendance', '0009_attendancesession_version')]

    try:
        # 1. Migrate back to 0004
        executor.migrate(old_target)
        old_apps = executor.loader.project_state(old_target).apps

        # Models at state 0004
        OldShift = old_apps.get_model('academics', 'Shift')
        OldAcademicYear = old_apps.get_model('academics', 'AcademicYear')
        OldGradeLevel = old_apps.get_model('academics', 'GradeLevel')
        OldSection = old_apps.get_model('academics', 'Section')
        OldStudent = old_apps.get_model('students', 'Student')
        OldUser = old_apps.get_model('accounts', 'User')
        OldAttendanceSession = old_apps.get_model('attendance', 'AttendanceSession')
        OldAttendanceRecord = old_apps.get_model('attendance', 'AttendanceRecord')
        OldAttendanceCorrection = old_apps.get_model('attendance', 'AttendanceCorrection')

        user = OldUser.objects.create(
            phone_number='+252610000001',
            first_name='Mig',
            last_name='Admin',
            is_staff=True
        )
        shift, _ = OldShift.objects.get_or_create(code='MORNING_MIG', defaults={'name': 'Morning Mig', 'order': 1})
        ay, _ = OldAcademicYear.objects.get_or_create(
            name='2024-2025 Mig',
            defaults={'start_date': datetime.date(2024, 1, 1), 'end_date': datetime.date(2024, 12, 31)}
        )
        grade, _ = OldGradeLevel.objects.get_or_create(
            short_code='G1_MIG',
            defaults={'name': 'Grade 1 Mig', 'order': 1}
        )
        section = OldSection.objects.create(
            name='A_MIG',
            grade_level=grade,
            academic_year=ay,
            shift=shift,
            capacity=40
        )

        s1 = OldStudent.objects.create(
            admission_number='MIG-STU-001',
            first_name='Ali',
            last_name='Hassan',
            date_of_birth=datetime.date(2015, 1, 1),
            gender='MALE'
        )
        s2 = OldStudent.objects.create(
            admission_number='MIG-STU-002',
            first_name='Fatima',
            last_name='Nur',
            date_of_birth=datetime.date(2015, 2, 2),
            gender='FEMALE'
        )

        target_date = datetime.date(2024, 5, 10)

        # Create Duplicate Sessions on (section, target_date):
        # Session A: SUBMITTED (Survivor)
        session_a = OldAttendanceSession.objects.create(
            section=section,
            date=target_date,
            status='SUBMITTED',
            opened_by=user,
            submitted_by=user,
            submitted_at=timezone.now()
        )
        rec_a1 = OldAttendanceRecord.objects.create(
            session=session_a,
            student=s1,
            status='PRESENT',
            note='',
            marked_by=user
        )

        # Temporarily drop unique constraint to simulate legacy duplicate (section, date) rows
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE attendance_attendancesession DROP CONSTRAINT IF EXISTS unique_section_attendance_session_date;")

        # Session B: OPEN (Duplicate to be removed)
        session_b = OldAttendanceSession.objects.create(
            section=section,
            date=target_date,
            status='OPEN',
            opened_by=user
        )
        rec_b1 = OldAttendanceRecord.objects.create(
            session=session_b,
            student=s1,
            status='ABSENT',
            note='Conflicting mark on duplicate session',
            marked_by=user
        )
        rec_b2 = OldAttendanceRecord.objects.create(
            session=session_b,
            student=s2,
            status='LATE',
            note='Transferred to survivor',
            marked_by=user
        )

        # Another session: OPEN on different date
        other_date = datetime.date(2024, 5, 11)
        session_other = OldAttendanceSession.objects.create(
            section=section,
            date=other_date,
            status='OPEN',
            opened_by=user
        )

        # Legacy AttendanceCorrection row
        correction = OldAttendanceCorrection.objects.create(
            record=rec_a1,
            old_status='ABSENT',
            new_status='PRESENT',
            old_note='Was sick',
            new_note='Doctor note verified',
            reason='Parent produced doctor note',
            actor=user
        )

        # 2. Migrate forward to 0005
        executor.loader.build_graph()
        executor.migrate(new_target)
        new_apps = executor.loader.project_state(new_target).apps

        NewAttendanceSession = new_apps.get_model('attendance', 'AttendanceSession')
        NewAttendanceRecord = new_apps.get_model('attendance', 'AttendanceRecord')
        AuditEvent = new_apps.get_model('core', 'AuditEvent')

        # Verify duplicate session resolution
        assert NewAttendanceSession.objects.filter(id=session_a.id).exists()
        assert not NewAttendanceSession.objects.filter(id=session_b.id).exists()

        survivor_db = NewAttendanceSession.objects.get(id=session_a.id)
        assert survivor_db.status == 'SUBMITTED'
        assert survivor_db.shift_id == shift.id
        assert survivor_db.academic_year_id == ay.id
        assert survivor_db.roster_count == 2
        assert survivor_db.present_count == 1
        assert survivor_db.late_count == 1

        # Verify conflicting record discarded event
        conflict_event = AuditEvent.objects.filter(
            event_type='migration.conflicting_record_discarded',
            object_id=str(rec_b1.id)
        ).first()
        assert conflict_event is not None
        assert conflict_event.metadata['discarded_status'] == 'ABSENT'
        assert conflict_event.metadata['survivor_status'] == 'PRESENT'

        # Verify duplicate session resolved event
        dup_event = AuditEvent.objects.filter(
            event_type='migration.duplicate_session_resolved',
            object_id=str(session_b.id)
        ).first()
        assert dup_event is not None
        assert dup_event.metadata['survivor_session_id'] == str(session_a.id)

        # Verify s2 record transferred to survivor
        r2_db = NewAttendanceRecord.objects.get(session_id=session_a.id, student_id=s2.id)
        assert r2_db.status == 'LATE'

        # Verify OPEN -> DRAFT conversion
        other_db = NewAttendanceSession.objects.get(id=session_other.id)
        assert other_db.status == 'DRAFT'
        assert other_db.shift_id == shift.id
        assert other_db.academic_year_id == ay.id

        # Verify legacy AttendanceCorrection mapped to AuditEvent
        corr_event = AuditEvent.objects.filter(
            event_type='attendance.corrected',
            object_id=str(rec_a1.id)
        ).first()
        assert corr_event is not None
        assert corr_event.actor_id == user.id
        assert corr_event.metadata['old_status'] == 'ABSENT'
        assert corr_event.metadata['new_status'] == 'PRESENT'
        assert corr_event.metadata['reason'] == 'Parent produced doctor note'
        assert corr_event.metadata['migrated_from_legacy_correction'] is True

        # Confirm AttendanceCorrection table is dropped
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_name = 'attendance_attendancecorrection'
                );
            """)
            assert cursor.fetchone()[0] is False
            # Verify that unique constraint can now be safely applied because duplicate was eliminated
            cursor.execute("ALTER TABLE attendance_attendancesession ADD CONSTRAINT unique_section_attendance_session_date UNIQUE (section_id, date);")

        # 3. Migrate backward to 0004
        executor.loader.build_graph()
        executor.migrate(old_target)
        rev_apps = executor.loader.project_state(old_target).apps

        RevAttendanceSession = rev_apps.get_model('attendance', 'AttendanceSession')
        # Confirm DRAFT reverted to OPEN
        rev_other = RevAttendanceSession.objects.get(id=session_other.id)
        assert rev_other.status == 'OPEN'

        # Confirm AttendanceCorrection table restored
        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables
                    WHERE table_name = 'attendance_attendancecorrection'
                );
            """)
            assert cursor.fetchone()[0] is True

    finally:
        # Always restore test DB to latest state
        executor.loader.build_graph()
        executor.migrate(new_target)
        with connection.cursor() as cursor:
            cursor.execute("""
                DO $$
                BEGIN
                    IF NOT EXISTS (
                        SELECT 1 FROM pg_constraint WHERE conname = 'unique_section_attendance_session_date'
                    ) THEN
                        ALTER TABLE attendance_attendancesession ADD CONSTRAINT unique_section_attendance_session_date UNIQUE (section_id, date);
                    END IF;
                END $$;
            """)


@pytest.mark.django_db(transaction=True)
def test_attendance_migration_fails_on_section_without_shift():
    """
    Migration rule 1: Do NOT assign a guessed shift.
    If a section has no shift, abort the migration with a clear error listing affected section IDs.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    old_target = [('attendance', '0004_staff_append_only_triggers')]
    new_target = [('attendance', '0007_finalize_attendance_schema')]

    try:
        executor.migrate(old_target)
        old_apps = executor.loader.project_state(old_target).apps

        OldShift = old_apps.get_model('academics', 'Shift')
        OldAcademicYear = old_apps.get_model('academics', 'AcademicYear')
        OldGradeLevel = old_apps.get_model('academics', 'GradeLevel')
        OldSection = old_apps.get_model('academics', 'Section')
        OldUser = old_apps.get_model('accounts', 'User')
        OldAttendanceSession = old_apps.get_model('attendance', 'AttendanceSession')

        user = OldUser.objects.create(
            phone_number='+252610000002',
            first_name='Mig',
            last_name='NoShift'
        )
        shift, _ = OldShift.objects.get_or_create(code='MORN_NS', defaults={'name': 'Morn NS', 'order': 1})
        ay, _ = OldAcademicYear.objects.get_or_create(
            name='2025-2026 NS',
            defaults={'start_date': datetime.date(2025, 1, 1), 'end_date': datetime.date(2025, 12, 31)}
        )
        grade, _ = OldGradeLevel.objects.get_or_create(short_code='G_NS', defaults={'name': 'G NS', 'order': 1})
        sec = OldSection.objects.create(name='NS_A', grade_level=grade, academic_year=ay, shift=shift)

        session = OldAttendanceSession.objects.create(
            section=sec,
            date=datetime.date(2025, 6, 1),
            status='OPEN',
            opened_by=user
        )

        # Drop NOT NULL constraint on academics_section.shift_id temporarily to simulate a section with no shift
        with connection.cursor() as cursor:
            cursor.execute("ALTER TABLE academics_section ALTER COLUMN shift_id DROP NOT NULL;")
            cursor.execute("UPDATE academics_section SET shift_id = NULL WHERE id = %s;", [str(sec.id)])

        try:
            executor.loader.build_graph()
            with pytest.raises(ValueError) as exc_info:
                executor.migrate(new_target)
            
            err_msg = str(exc_info.value)
            assert "Cannot backfill shift on AttendanceSession" in err_msg
            assert str(sec.id) in err_msg
        finally:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE academics_section SET shift_id = %s WHERE id = %s;", [str(shift.id), str(sec.id)])
                cursor.execute("ALTER TABLE academics_section ALTER COLUMN shift_id SET NOT NULL;")

    finally:
        executor.loader.build_graph()
        executor.migrate([('attendance', '0009_attendancesession_version')])


@pytest.mark.django_db(transaction=True)
def test_attendance_migration_fails_on_unknown_status():
    """
    Migration rule 3: Unknown legacy status values must make the migration fail with a clear message.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    old_target = [('attendance', '0004_staff_append_only_triggers')]
    new_target = [('attendance', '0009_attendancesession_version')]

    try:
        executor.migrate(old_target)
        old_apps = executor.loader.project_state(old_target).apps

        OldShift = old_apps.get_model('academics', 'Shift')
        OldAcademicYear = old_apps.get_model('academics', 'AcademicYear')
        OldGradeLevel = old_apps.get_model('academics', 'GradeLevel')
        OldSection = old_apps.get_model('academics', 'Section')
        OldUser = old_apps.get_model('accounts', 'User')
        OldAttendanceSession = old_apps.get_model('attendance', 'AttendanceSession')

        user = OldUser.objects.create(
            phone_number='+252610000003',
            first_name='Mig',
            last_name='UnkStatus'
        )
        shift, _ = OldShift.objects.get_or_create(code='MORN_UNK', defaults={'name': 'Morn UNK', 'order': 1})
        ay, _ = OldAcademicYear.objects.get_or_create(
            name='2026-2027 UNK',
            defaults={'start_date': datetime.date(2026, 1, 1), 'end_date': datetime.date(2026, 12, 31)}
        )
        grade, _ = OldGradeLevel.objects.get_or_create(short_code='G_UNK', defaults={'name': 'G UNK', 'order': 1})
        sec = OldSection.objects.create(name='UNK_A', grade_level=grade, academic_year=ay, shift=shift)

        session = OldAttendanceSession.objects.create(
            section=sec,
            date=datetime.date(2026, 7, 1),
            status='OPEN',
            opened_by=user
        )

        # Update session status to unknown status in DB
        with connection.cursor() as cursor:
            cursor.execute("UPDATE attendance_attendancesession SET status = 'CORRUPTED_STATUS' WHERE id = %s;", [str(session.id)])

        try:
            executor.loader.build_graph()
            with pytest.raises(ValueError) as exc_info:
                executor.migrate(new_target)

            err_msg = str(exc_info.value)
            assert "Unknown legacy status found in AttendanceSession" in err_msg
            assert "CORRUPTED_STATUS" in err_msg
        finally:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE attendance_attendancesession SET status = 'OPEN' WHERE id = %s;", [str(session.id)])

    finally:
        executor.loader.build_graph()
        executor.migrate(new_target)


@pytest.mark.django_db(transaction=True)
def test_migration_0008_status_check_constraint_forward_and_backward():
    """
    Test 0008 status check constraint:
    1. Forward: applies constraint enforcing status IN ('DRAFT', 'SUBMITTED', 'LOCKED').
    2. Failing insert: inserting invalid status ('OPEN', 'INVALID') raises IntegrityError wrapped in transaction.atomic().
    3. Backward: reverses 0008 back to 0007 cleanly.
    4. Forward: reapplies 0008 cleanly.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    target_0007 = [('attendance', '0007_finalize_attendance_schema')]
    target_0008 = [('attendance', '0008_attendancesession_attendance_session_valid_status_check')]

    try:
        # Migrate to 0008
        executor.migrate(target_0008)
        apps_0008 = executor.loader.project_state(target_0008).apps
        Section = apps_0008.get_model('academics', 'Section')
        Shift = apps_0008.get_model('academics', 'Shift')
        AcademicYear = apps_0008.get_model('academics', 'AcademicYear')
        GradeLevel = apps_0008.get_model('academics', 'GradeLevel')
        User = apps_0008.get_model('accounts', 'User')
        AttendanceSession = apps_0008.get_model('attendance', 'AttendanceSession')

        user, _ = User.objects.get_or_create(
            phone_number='+252610000008',
            defaults={'first_name': 'Test', 'last_name': 'User0008'}
        )
        shift, _ = Shift.objects.get_or_create(code='MORN_0008', defaults={'name': 'Morn 0008', 'order': 1})
        ay, _ = AcademicYear.objects.get_or_create(
            name='2026-2027 0008',
            defaults={'start_date': datetime.date(2026, 1, 1), 'end_date': datetime.date(2026, 12, 31)}
        )
        grade, _ = GradeLevel.objects.get_or_create(short_code='G_0008', defaults={'name': 'G 0008', 'order': 1})
        sec, _ = Section.objects.get_or_create(name='SEC_0008', defaults={'grade_level': grade, 'academic_year': ay, 'shift': shift})

        # Valid status DRAFT succeeds
        s_draft = AttendanceSession.objects.create(
            section=sec, shift=shift, academic_year=ay,
            date=datetime.date(2026, 8, 1), opened_by=user, status='DRAFT'
        )
        assert s_draft.status == 'DRAFT'

        # Invalid status insert (wrapped in transaction.atomic()) MUST fail with IntegrityError
        from django.db import IntegrityError, transaction
        with pytest.raises(IntegrityError):
            with transaction.atomic():
                AttendanceSession.objects.create(
                    section=sec, shift=shift, academic_year=ay,
                    date=datetime.date(2026, 8, 2), opened_by=user, status='OPEN'
                )

        with pytest.raises(IntegrityError):
            with transaction.atomic():
                AttendanceSession.objects.create(
                    section=sec, shift=shift, academic_year=ay,
                    date=datetime.date(2026, 8, 3), opened_by=user, status='INVALID_STATUS'
                )

        # 3. Backward migration to 0007 removes the constraint
        executor.loader.build_graph()
        executor.migrate(target_0007)

        # 4. Forward migration back to 0008 restores constraint
        executor.loader.build_graph()
        executor.migrate(target_0008)

    finally:
        executor.loader.build_graph()
        executor.migrate([('attendance', '0009_attendancesession_version')])

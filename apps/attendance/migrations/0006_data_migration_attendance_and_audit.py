"""Migration 0006: Data migration for Student Attendance and AttendanceCorrection deprecation.

Data migration rules applied:
1. Shift Assignment: Aborts migration if any section referenced by AttendanceSession has no shift assigned.
2. Deterministic Deduplication: When resolving duplicate (section, date) sessions, keeps the deterministic survivor (status priority LOCKED > SUBMITTED > DRAFT/OPEN, latest timestamp, tiebreaker ID), logs conflicts to terminal and persists AuditEvent entries.
3. Status Mapping: Explicitly maps known legacy status 'OPEN' -> 'DRAFT'. Aborts migration with a descriptive error if any unknown status is encountered.
4. AttendanceCorrection Deprecation: Converts all legacy AttendanceCorrection rows into core.AuditEvent records before dropping the table and removing the append-only trigger.

Irreversible steps on backward migration:
- Duplicates merged/removed during forward migration cannot be automatically reconstituted. Full details are preserved in core_auditevent.
- Migrated AttendanceCorrection records preserved in core_auditevent are not synthesized back into attendance_attendancecorrection.
"""

from django.db import migrations


def migrate_attendance_data_forward(apps, schema_editor):
    AttendanceSession = apps.get_model('attendance', 'AttendanceSession')
    AttendanceRecord = apps.get_model('attendance', 'AttendanceRecord')
    AttendanceCorrection = apps.get_model('attendance', 'AttendanceCorrection')
    AuditEvent = apps.get_model('core', 'AuditEvent')

    # 1. Validation: Unknown legacy status
    KNOWN_STATUSES = {'OPEN', 'DRAFT', 'SUBMITTED', 'LOCKED'}
    invalid_status_sessions = list(
        AttendanceSession.objects.exclude(status__in=KNOWN_STATUSES)
        .values_list('id', 'status')
    )
    if invalid_status_sessions:
        sample = invalid_status_sessions[:10]
        raise ValueError(
            f"Unknown legacy status found in AttendanceSession. Migration aborted. "
            f"Known values are {sorted(list(KNOWN_STATUSES))}. Offending sessions: {sample}"
        )

    # 2. Validation: Sections with no shift
    sections_without_shift = list(
        AttendanceSession.objects.filter(section__shift__isnull=True)
        .values_list('section_id', flat=True)
        .distinct()
    )
    if sections_without_shift:
        raise ValueError(
            f"Cannot backfill shift on AttendanceSession: section(s) {[str(s) for s in sections_without_shift]} "
            f"have no shift assigned. Migration aborted."
        )

    sections_without_ay = list(
        AttendanceSession.objects.filter(section__academic_year__isnull=True)
        .values_list('section_id', flat=True)
        .distinct()
    )
    if sections_without_ay:
        raise ValueError(
            f"Cannot backfill academic_year on AttendanceSession: section(s) {[str(s) for s in sections_without_ay]} "
            f"have no academic_year assigned. Migration aborted."
        )

    # 3. Deduplication: Resolve duplicate (section, date) sessions deterministically
    from django.db.models import Count
    duplicate_groups = (
        AttendanceSession.objects.values('section_id', 'date')
        .annotate(total=Count('id'))
        .filter(total__gt=1)
    )

    STATUS_PRIORITY = {
        'LOCKED': 3,
        'SUBMITTED': 2,
        'DRAFT': 1,
        'OPEN': 1,
    }

    for group in duplicate_groups:
        sec_id = group['section_id']
        dt = group['date']
        sessions = list(AttendanceSession.objects.filter(section_id=sec_id, date=dt))

        sessions.sort(
            key=lambda s: (
                STATUS_PRIORITY.get(s.status, 0),
                s.submitted_at.isoformat() if s.submitted_at else '',
                s.updated_at.isoformat() if hasattr(s, 'updated_at') and s.updated_at else '',
                s.created_at.isoformat() if hasattr(s, 'created_at') and s.created_at else '',
                str(s.id)
            ),
            reverse=True
        )

        survivor = sessions[0]
        duplicates = sessions[1:]

        print(
            f"\n[MIGRATION LOG] Resolving duplicate session for section={sec_id}, date={dt}. "
            f"Keeping survivor session {survivor.id} (status={survivor.status})."
        )

        survivor_records = {
            r.student_id: r for r in AttendanceRecord.objects.filter(session_id=survivor.id)
        }

        for dup in duplicates:
            dup_records = list(AttendanceRecord.objects.filter(session_id=dup.id))
            for rec in dup_records:
                if rec.student_id in survivor_records:
                    surv_rec = survivor_records[rec.student_id]
                    if surv_rec.status != rec.status or (surv_rec.note or '').strip() != (rec.note or '').strip():
                        msg = (
                            f"[CONFLICT DETECTED] Section {sec_id}, Date {dt}, Student {rec.student_id}: "
                            f"Survivor record {surv_rec.id} (status={surv_rec.status}, note={surv_rec.note}) vs "
                            f"Duplicate record {rec.id} (status={rec.status}, note={rec.note})."
                        )
                        print(f"  {msg}")
                        AuditEvent.objects.create(
                            event_type="migration.conflicting_record_discarded",
                            object_type="AttendanceRecord",
                            object_id=str(rec.id),
                            metadata={
                                "conflict_reason": "duplicate_session_resolution",
                                "survivor_session_id": str(survivor.id),
                                "survivor_record_id": str(surv_rec.id),
                                "survivor_status": surv_rec.status,
                                "survivor_note": surv_rec.note,
                                "discarded_session_id": str(dup.id),
                                "discarded_record_id": str(rec.id),
                                "discarded_status": rec.status,
                                "discarded_note": rec.note,
                                "student_id": str(rec.student_id),
                                "section_id": str(sec_id),
                                "date": str(dt),
                            }
                        )
                    rec.delete()
                else:
                    rec.session_id = survivor.id
                    rec.save(update_fields=['session_id'])
                    survivor_records[rec.student_id] = rec

            AuditEvent.objects.create(
                event_type="migration.duplicate_session_resolved",
                object_type="AttendanceSession",
                object_id=str(dup.id),
                metadata={
                    "section_id": str(sec_id),
                    "date": str(dt),
                    "survivor_session_id": str(survivor.id),
                    "removed_session_id": str(dup.id),
                    "removed_status": dup.status,
                }
            )
            print(f"  [REMOVED SESSION] Deleted duplicate session ID: {dup.id}")
            dup.delete()

        records = list(AttendanceRecord.objects.filter(session_id=survivor.id))
        survivor.roster_count = len(records)
        survivor.present_count = sum(1 for r in records if r.status == 'PRESENT')
        survivor.absent_count = sum(1 for r in records if r.status == 'ABSENT')
        survivor.late_count = sum(1 for r in records if r.status == 'LATE')
        survivor.excused_count = sum(1 for r in records if r.status == 'EXCUSED')
        survivor.save(update_fields=[
            'roster_count', 'present_count', 'absent_count', 'late_count', 'excused_count'
        ])

    # 4. Backfill shift and academic_year from section and map OPEN -> DRAFT
    for session in AttendanceSession.objects.select_related('section').all():
        session.shift_id = session.section.shift_id
        session.academic_year_id = session.section.academic_year_id
        if session.status == 'OPEN':
            session.status = 'DRAFT'
        session.save(update_fields=['shift_id', 'academic_year_id', 'status'])

    # 5. Migrate AttendanceCorrection rows to AuditEvent
    corr_count = AttendanceCorrection.objects.count()
    if corr_count > 0:
        print(f"\n[MIGRATION LOG] Migrating {corr_count} legacy AttendanceCorrection rows to AuditEvent...")
        for corr in AttendanceCorrection.objects.all():
            AuditEvent.objects.create(
                actor_id=corr.actor_id,
                event_type="attendance.corrected",
                object_type="AttendanceRecord",
                object_id=str(corr.record_id),
                timestamp=corr.created_at,
                metadata={
                    "migrated_from_legacy_correction": True,
                    "legacy_correction_id": str(corr.id),
                    "old_status": corr.old_status,
                    "new_status": corr.new_status,
                    "old_note": corr.old_note,
                    "new_note": corr.new_note,
                    "reason": corr.reason,
                }
            )


def migrate_attendance_data_backward(apps, schema_editor):
    AttendanceSession = apps.get_model('attendance', 'AttendanceSession')
    # Revert DRAFT back to OPEN
    AttendanceSession.objects.filter(status='DRAFT').update(status='OPEN')


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0005_attendancesession_shift_and_academic_year_nullable'),
        ('core', '0002_append_only_triggers'),
    ]

    operations = [
        migrations.RunPython(
            migrate_attendance_data_forward,
            migrate_attendance_data_backward,
        ),
        migrations.RunSQL(
            sql="DROP TRIGGER IF EXISTS attendance_correction_prevent_update_delete ON attendance_attendancecorrection;",
            reverse_sql="""
                CREATE OR REPLACE FUNCTION prevent_attendance_correction_update_or_delete()
                RETURNS TRIGGER AS $$
                BEGIN
                    RAISE EXCEPTION 'Table % is append-only. UPDATE and DELETE operations are prohibited.', TG_TABLE_NAME;
                END;
                $$ LANGUAGE plpgsql;

                DROP TRIGGER IF EXISTS attendance_correction_prevent_update_delete ON attendance_attendancecorrection;
                CREATE TRIGGER attendance_correction_prevent_update_delete
                BEFORE UPDATE OR DELETE ON attendance_attendancecorrection
                FOR EACH ROW EXECUTE FUNCTION prevent_attendance_correction_update_or_delete();
            """
        ),
        migrations.DeleteModel(
            name='AttendanceCorrection',
        ),
    ]

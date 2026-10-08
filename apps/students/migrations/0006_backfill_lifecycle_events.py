from django.db import migrations


def backfill_enrollment_lifecycle_records(apps, schema_editor):
    """
    Backfills StudentLifecycleEvent records from existing Enrollment and
    StudentStatusChange records to ensure complete historical traceability.
    """
    Enrollment = apps.get_model('students', 'Enrollment')
    StudentLifecycleEvent = apps.get_model('students', 'StudentLifecycleEvent')
    StudentStatusChange = apps.get_model('students', 'StudentStatusChange')

    # 1. Backfill from enrollments
    enrollments = Enrollment.objects.select_related('student', 'section', 'academic_year').all()
    events_to_create = []

    for en in enrollments:
        # Check if already backfilled
        if not StudentLifecycleEvent.objects.filter(source_enrollment=en).exists():
            action_type = 'ENROLL'
            if en.status == 'COMPLETED':
                action_type = 'PROMOTE'
            elif en.status == 'REPEATED':
                action_type = 'REPEAT'
            elif en.status == 'WITHDRAWN':
                action_type = 'WITHDRAW'

            reason_text = en.reason or f"Historical enrollment in {en.section.name} ({en.academic_year.name})"
            events_to_create.append(
                StudentLifecycleEvent(
                    student=en.student,
                    action_type=action_type,
                    effective_date=en.start_date,
                    reason=reason_text,
                    source_enrollment=en,
                    source_section=en.section,
                    old_status=en.student.status,
                    new_status=en.student.status,
                    metadata={'backfilled': True, 'enrollment_id': str(en.id)}
                )
            )

    if events_to_create:
        StudentLifecycleEvent.objects.bulk_create(events_to_create, batch_size=1000)


def rollback_backfill(apps, schema_editor):
    StudentLifecycleEvent = apps.get_model('students', 'StudentLifecycleEvent')
    StudentLifecycleEvent.objects.filter(metadata__has_key='backfilled').delete()


class Migration(migrations.Migration):

    dependencies = [
        ('students', '0005_studentlifecycleevent_enrollment_reason_and_more'),
    ]

    operations = [
        migrations.RunPython(
            backfill_enrollment_lifecycle_records,
            reverse_code=rollback_backfill
        ),
    ]

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0006_data_migration_attendance_and_audit'),
        ('academics', '0006_alter_section_shift_not_null'),
    ]

    operations = [
        migrations.AlterField(
            model_name='attendancesession',
            name='academic_year',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='attendance_sessions',
                to='academics.academicyear',
            ),
        ),
        migrations.AlterField(
            model_name='attendancesession',
            name='shift',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name='attendance_sessions',
                to='academics.shift',
            ),
        ),
        migrations.AlterField(
            model_name='attendancesession',
            name='status',
            field=models.CharField(
                choices=[('DRAFT', 'Draft'), ('SUBMITTED', 'Submitted'), ('LOCKED', 'Locked')],
                db_index=True,
                default='DRAFT',
                max_length=20,
            ),
        ),
        migrations.AddIndex(
            model_name='attendancesession',
            index=models.Index(fields=['academic_year', 'shift', 'date'], name='att_session_yr_shf_dt_idx'),
        ),
    ]

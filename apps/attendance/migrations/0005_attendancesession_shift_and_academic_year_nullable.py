import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('attendance', '0004_staff_append_only_triggers'),
        ('academics', '0006_alter_section_shift_not_null'),
    ]

    operations = [
        migrations.AddField(
            model_name='attendancerecord',
            name='arrival_time',
            field=models.TimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='attendancesession',
            name='academic_year',
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='attendance_sessions',
                to='academics.academicyear',
            ),
        ),
        migrations.AddField(
            model_name='attendancesession',
            name='shift',
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name='attendance_sessions',
                to='academics.shift',
            ),
        ),
        migrations.AddField(
            model_name='attendancesession',
            name='locked_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='attendancesession',
            name='override_reason',
            field=models.TextField(blank=True, default=''),
        ),
    ]

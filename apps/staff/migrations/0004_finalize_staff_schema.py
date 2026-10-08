# Generated manually for Stage 7 Staff Management Schema Finalization

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('academics', '0006_alter_section_shift_not_null'),
        ('staff', '0003_data_migration_categories_shifts_and_statuses'),
    ]

    operations = [
        # Remove old category CharField
        migrations.RemoveField(
            model_name='position',
            name='category',
        ),
        migrations.RemoveField(
            model_name='historicalposition',
            name='category',
        ),

        # Rename category_fk -> category
        migrations.RenameField(
            model_name='position',
            old_name='category_fk',
            new_name='category',
        ),
        migrations.RenameField(
            model_name='historicalposition',
            old_name='category_fk',
            new_name='category',
        ),

        # Alter category to null=False and set related_name
        migrations.AlterField(
            model_name='position',
            name='category',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='positions', to='staff.staffcategory'),
        ),
        migrations.AlterField(
            model_name='historicalposition',
            name='category',
            field=models.ForeignKey(blank=True, db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='staff.staffcategory'),
        ),

        # Alter ClassTeacherAssignment fields to null=False
        migrations.AlterField(
            model_name='classteacherassignment',
            name='academic_year',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='class_teacher_assignments', to='academics.academicyear'),
        ),
        migrations.AlterField(
            model_name='classteacherassignment',
            name='shift',
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='class_teacher_assignments', to='academics.shift'),
        ),

        # Add index and constraint on ClassTeacherAssignment
        migrations.AddIndex(
            model_name='classteacherassignment',
            index=models.Index(fields=['staff', 'academic_year', 'shift', 'is_active'], name='staff_class_staff_i_ea82ca_idx'),
        ),
        migrations.AddConstraint(
            model_name='classteacherassignment',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('staff', 'academic_year', 'shift'), name='unique_active_class_teacher_per_staff_year_shift'),
        ),
    ]

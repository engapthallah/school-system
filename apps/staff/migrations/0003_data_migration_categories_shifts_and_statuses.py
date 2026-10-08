# Generated manually for Stage 7 Staff Management Data Migration

from django.db import migrations


def forwards_func(apps, schema_editor):
    StaffCategory = apps.get_model('staff', 'StaffCategory')
    Position = apps.get_model('staff', 'Position')
    HistoricalPosition = apps.get_model('staff', 'HistoricalPosition')
    StaffMember = apps.get_model('staff', 'StaffMember')
    HistoricalStaffMember = apps.get_model('staff', 'HistoricalStaffMember')
    ClassTeacherAssignment = apps.get_model('staff', 'ClassTeacherAssignment')
    HistoricalClassTeacherAssignment = apps.get_model('staff', 'HistoricalClassTeacherAssignment')
    StaffShiftAssignment = apps.get_model('staff', 'StaffShiftAssignment')

    # 1. Seed categories
    categories_data = [
        {'code': 'TEACHING', 'name': 'Teaching', 'order': 1, 'description': 'Academic and classroom instructional staff'},
        {'code': 'ADMINISTRATIVE', 'name': 'Administrative', 'order': 2, 'description': 'Office, operations, and management personnel'},
        {'code': 'SUPPORT', 'name': 'Support', 'order': 3, 'description': 'Auxiliary, facility, and support services personnel'},
    ]
    cat_objs = {}
    for item in categories_data:
        cat, _ = StaffCategory.objects.get_or_create(
            code=item['code'],
            defaults={
                'name': item['name'],
                'order': item['order'],
                'description': item['description'],
                'is_active': True,
            }
        )
        cat_objs[item['code']] = cat

    # 2. Backfill Position.category_fk from Position.category (CharField)
    for pos in Position.objects.all():
        cat_code = (pos.category or '').upper()
        target_cat = cat_objs.get(cat_code, cat_objs.get('ADMINISTRATIVE'))
        pos.category_fk = target_cat
        pos.save(update_fields=['category_fk'])

    # 3. Backfill HistoricalPosition.category_fk
    for hpos in HistoricalPosition.objects.all():
        cat_code = (hpos.category or '').upper()
        target_cat = cat_objs.get(cat_code, cat_objs.get('ADMINISTRATIVE'))
        hpos.category_fk = target_cat
        hpos.save(update_fields=['category_fk'])

    # 4. Migrate StaffMember status LEFT -> RESIGNED
    StaffMember.objects.filter(status='LEFT').update(status='RESIGNED')
    HistoricalStaffMember.objects.filter(status='LEFT').update(status='RESIGNED')

    # 5. Populate ClassTeacherAssignment academic_year and shift from section
    for cta in ClassTeacherAssignment.objects.select_related('section').all():
        if cta.section:
            cta.academic_year_id = cta.section.academic_year_id
            cta.shift_id = cta.section.shift_id
            cta.save(update_fields=['academic_year', 'shift'])

    # 6. Populate HistoricalClassTeacherAssignment academic_year and shift
    for hcta in HistoricalClassTeacherAssignment.objects.all():
        if hcta.section_id:
            # Look up section directly
            Section = apps.get_model('academics', 'Section')
            sec = Section.objects.filter(id=hcta.section_id).first()
            if sec:
                hcta.academic_year_id = sec.academic_year_id
                hcta.shift_id = sec.shift_id
                hcta.save(update_fields=['academic_year', 'shift'])

    # 7. Migrate existing StaffMember.shifts M2M into active StaffShiftAssignment records
    for staff in StaffMember.objects.prefetch_related('shifts').all():
        for shift in staff.shifts.all():
            StaffShiftAssignment.objects.get_or_create(
                staff=staff,
                shift=shift,
                defaults={
                    'is_active': True,
                    'start_date': staff.hire_date,
                }
            )


def backwards_func(apps, schema_editor):
    Position = apps.get_model('staff', 'Position')
    HistoricalPosition = apps.get_model('staff', 'HistoricalPosition')
    StaffMember = apps.get_model('staff', 'StaffMember')
    HistoricalStaffMember = apps.get_model('staff', 'HistoricalStaffMember')
    StaffShiftAssignment = apps.get_model('staff', 'StaffShiftAssignment')

    # Revert status RESIGNED -> LEFT
    StaffMember.objects.filter(status='RESIGNED').update(status='LEFT')
    HistoricalStaffMember.objects.filter(status='RESIGNED').update(status='LEFT')

    # Revert Position.category from category_fk
    for pos in Position.objects.select_related('category_fk').all():
        if pos.category_fk:
            pos.category = pos.category_fk.code
            pos.save(update_fields=['category'])

    for hpos in HistoricalPosition.objects.select_related('category_fk').all():
        if hpos.category_fk:
            hpos.category = hpos.category_fk.code
            hpos.save(update_fields=['category'])

    # Delete created shift assignments
    StaffShiftAssignment.objects.all().delete()


class Migration(migrations.Migration):

    dependencies = [
        ('staff', '0002_staffcategory_staffdocument_staffshiftassignment_and_more'),
    ]

    operations = [
        migrations.RunPython(forwards_func, backwards_func),
    ]

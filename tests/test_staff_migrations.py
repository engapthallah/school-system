import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


@pytest.mark.django_db(transaction=True)
def test_staff_migrations_forward_and_backward():
    """
    Automated migration test (Amendment 4a):
    1. Migrates back to 0001_initial.
    2. Populates legacy data (string category, status='LEFT', legacy shift M2M).
    3. Migrates forward through 0002, 0003, 0004:
       - Confirms StaffCategory creation and FK linking.
       - Confirms status 'LEFT' -> 'RESIGNED'.
       - Confirms StaffShiftAssignment historical backfill.
    4. Migrates backward from 0004 to 0001:
       - Confirms reversal 'RESIGNED' -> 'LEFT'.
       - Confirms reversal StaffCategory FK -> string category.
    5. Re-applies 0004 to leave test environment in latest state.
    """
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()

    # Step 1: Migrate back to 0001_initial
    old_targets = [('staff', '0001_initial')]
    executor.migrate(old_targets)
    old_apps = executor.loader.project_state(old_targets).apps

    OldPosition = old_apps.get_model('staff', 'Position')
    OldStaffMember = old_apps.get_model('staff', 'StaffMember')
    OldShift = old_apps.get_model('academics', 'Shift')

    morn_shift, _ = OldShift.objects.get_or_create(
        code='MORN_MIG', defaults={'name': 'Morning Mig', 'order': 1}
    )

    pos_teach = OldPosition.objects.create(
        title='Migration Test Teacher',
        category='TEACHING',
        default_role_code='TEACHER',
        order=1
    )
    pos_supp = OldPosition.objects.create(
        title='Migration Test Cleaner',
        category='SUPPORT',
        default_role_code=None,
        order=2
    )

    staff_left = OldStaffMember.objects.create(
        staff_number='STF-2026-MIG1',
        first_name='Legacy',
        last_name='StaffMember',
        gender='MALE',
        phone_number='+252618999881',
        hire_date='2026-01-01',
        position=pos_teach,
        status='LEFT'
    )
    staff_left.shifts.add(morn_shift)

    # Step 2: Migrate forward to 0004_finalize_staff_schema
    new_targets = [('staff', '0004_finalize_staff_schema')]
    executor.loader.build_graph()
    executor.migrate(new_targets)
    new_apps = executor.loader.project_state(new_targets).apps

    NewPosition = new_apps.get_model('staff', 'Position')
    NewStaffMember = new_apps.get_model('staff', 'StaffMember')
    NewStaffCategory = new_apps.get_model('staff', 'StaffCategory')
    NewStaffShiftAssignment = new_apps.get_model('staff', 'StaffShiftAssignment')

    # Verify category creation & FK mapping
    cat_teach = NewStaffCategory.objects.get(code='TEACHING')
    p1 = NewPosition.objects.get(id=pos_teach.id)
    assert p1.category_id == cat_teach.id

    # Verify status conversion 'LEFT' -> 'RESIGNED'
    s1 = NewStaffMember.objects.get(id=staff_left.id)
    assert s1.status == 'RESIGNED'

    # Verify shift assignment populated
    assert NewStaffShiftAssignment.objects.filter(staff_id=s1.id, shift_id=morn_shift.id).exists()

    # Step 3: Migrate backward back to 0001_initial
    executor.loader.build_graph()
    executor.migrate(old_targets)
    rev_apps = executor.loader.project_state(old_targets).apps

    RevPosition = rev_apps.get_model('staff', 'Position')
    RevStaffMember = rev_apps.get_model('staff', 'StaffMember')

    # Verify reverse category conversion back to string
    p_rev = RevPosition.objects.get(id=pos_teach.id)
    assert p_rev.category == 'TEACHING'

    # Verify reverse status conversion back to 'LEFT'
    s_rev = RevStaffMember.objects.get(id=staff_left.id)
    assert s_rev.status == 'LEFT'

    # Step 4: Restore 0004
    executor.loader.build_graph()
    executor.migrate(new_targets)

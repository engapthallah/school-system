from django.conf import settings
from apps.accounts.permissions import RoleCode


def site_context(request):
    """Global context processor supplying school name identity and role-based sidebar navigation items."""
    school_name = getattr(settings, 'SCHOOL_NAME', 'School Management System')

    if not request.user or not request.user.is_authenticated:
        return {
            'SCHOOL_NAME': school_name,
            'sidebar_nav_items': [],
        }

    user = request.user
    user_roles = set(user.roles.values_list('code', flat=True)) if hasattr(user, 'roles') else set()
    if user.is_superuser:
        user_roles.add(RoleCode.ADMIN)

    nav_items = []

    # 1. Dashboard (All authenticated users)
    nav_items.append({
        'title': 'Dashboard',
        'url_name': 'core:dashboard',
        'icon': 'dashboard',
    })

    # 2. Students Navigation (Admin, Head Teacher, Registrar, Accountant, Parent)
    if user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR, RoleCode.ACCOUNTANT, RoleCode.PARENT]):
        title = "My Children" if (RoleCode.PARENT in user_roles and len(user_roles) == 1) else "Students Directory"
        nav_items.append({
            'title': title,
            'url_name': 'students:directory',
            'icon': 'students',
        })

    # 3. Admission Wizard (Admin, Head Teacher, Registrar)
    if user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        nav_items.append({
            'title': 'Admission Wizard',
            'url_name': 'students:admission_wizard',
            'icon': 'wizard',
        })

    # 4. Academic Setup Hub (Admin, Head Teacher, Registrar)
    if user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        nav_items.append({
            'title': 'Academic Setup',
            'url_name': 'academics:hub',
            'icon': 'academics',
        })

    # 5. Promotion (Admin, Head Teacher, Registrar driven by central permission mapping)
    from apps.accounts.permissions import user_has_permission
    if user_has_permission(user, 'view_promotion_history'):
        nav_items.append({
            'title': 'Promotion',
            'url_name': 'students:promotion_history',
            'icon': 'promotion',
        })

    # 5b. Records Governance & Reports (Stage 6)
    if user_has_permission(user, 'students.audit_view'):
        nav_items.append({
            'title': 'Lifecycle Audit',
            'url_name': 'students:audit_log',
            'icon': 'audit',
        })
    if user_has_permission(user, 'students.reports_view'):
        nav_items.append({
            'title': 'Records & Reports',
            'url_name': 'students:reports_hub',
            'icon': 'reports',
        })

    # 6. Staff & Assignments (Admin and Head Teacher)
    if user_has_permission(user, 'staff.view'):
        nav_items.append({
            'title': 'Staff',
            'url_name': 'staff:directory',
            'icon': 'staff',
        })
    if user_has_permission(user, 'assignments.view'):
        nav_items.append({
            'title': 'Assignments',
            'url_name': 'staff:assignments',
            'icon': 'assignments',
        })

    # 7. Timetable (Admin and Head Teacher)
    if user_has_permission(user, 'timetable.view'):
        nav_items.append({
            'title': 'Timetable',
            'url_name': 'timetable:home',
            'icon': 'timetable',
        })

    # 8. Attendance (Admin, Head Teacher, Registrar -> dashboard; Teachers with active assignments -> today)
    if user_has_permission(user, 'attendance.view_all'):
        nav_items.append({
            'title': 'Attendance',
            'url_name': 'attendance:dashboard',
            'icon': 'attendance',
        })
    elif user_has_permission(user, 'attendance.take') or user_has_permission(user, 'attendance.view_section'):
        from apps.staff.selectors import get_assigned_section_ids_for_teacher
        assigned_sections = get_assigned_section_ids_for_teacher(user)
        if assigned_sections:
            nav_items.append({
                'title': 'Attendance',
                'url_name': 'attendance:today',
                'icon': 'attendance',
            })

    # 8. Teacher My classes, My timetable & My profile (Teachers who have a linked staff record)
    if RoleCode.TEACHER in user_roles and not (user.is_superuser or RoleCode.ADMIN in user_roles or RoleCode.HEAD_TEACHER in user_roles):
        from apps.staff.selectors import get_staff_member_by_user
        teacher_staff = get_staff_member_by_user(user)
        if teacher_staff:
            nav_items.append({
                'title': 'My classes',
                'url_name': 'staff:my_classes',
                'icon': 'classes',
            })
            if user_has_permission(user, 'timetable.view_own'):
                nav_items.append({
                    'title': 'My timetable',
                    'url_name': 'timetable:my_timetable',
                    'icon': 'timetable',
                })
            nav_items.append({
                'title': 'My profile',
                'url_name': 'staff:my_profile',
                'icon': 'profile',
            })

    # 9. Staff attendance (Admin and Head Teacher via staff_attendance.view_all)
    if user_has_permission(user, 'staff_attendance.view_all'):
        nav_items.append({
            'title': 'Staff attendance',
            'url_name': 'attendance:staff_dashboard',
            'icon': 'attendance',
        })

    # 10. My attendance (Any user with a linked staff record)
    linked_staff = getattr(user, 'staff_member', None)
    if linked_staff:
        nav_items.append({
            'title': 'My attendance',
            'url_name': 'attendance:my_attendance',
            'icon': 'attendance',
        })

    return {
        'SCHOOL_NAME': school_name,
        'sidebar_nav_items': nav_items,
    }

class RoleCode:
    ADMIN = 'ADMIN'
    HEAD_TEACHER = 'HEAD_TEACHER'
    TEACHER = 'TEACHER'
    ACCOUNTANT = 'ACCOUNTANT'
    REGISTRAR = 'REGISTRAR'
    PARENT = 'PARENT'

    CHOICES = [
        (ADMIN, 'System Administrator'),
        (HEAD_TEACHER, 'Head Teacher'),
        (TEACHER, 'Teacher'),
        (ACCOUNTANT, 'Accountant'),
        (REGISTRAR, 'Registrar'),
        (PARENT, 'Parent / Guardian'),
    ]


class PermissionCode:
    VIEW_PROMOTION_HISTORY = 'view_promotion_history'
    MANAGE_PROMOTION = 'manage_promotion'
    EXECUTE_PROMOTION = 'execute_promotion'
    ROLLBACK_PROMOTION = 'rollback_promotion'
    SET_CURRENT_ACADEMIC_YEAR = 'set_current_academic_year'

    STAFF_VIEW = 'staff.view'
    STAFF_MANAGE = 'staff.manage'
    STAFF_VIEW_SENSITIVE = 'staff.view_sensitive'
    STAFF_EXPORT = 'staff.export'
    STAFF_VIEW_OWN = 'staff.view_own'
    STAFF_CREATE_LOGIN = 'staff.create_login'
    STAFF_LINK_ACCOUNT = 'staff.link_account'
    ASSIGNMENTS_VIEW = 'assignments.view'
    ASSIGNMENTS_MANAGE = 'assignments.manage'
    SHIFTS_MANAGE = 'shifts.manage'

    TIMETABLE_VIEW = 'timetable.view'
    TIMETABLE_MANAGE = 'timetable.manage'
    TIMETABLE_CONFIGURE = 'timetable.configure'
    TIMETABLE_VIEW_OWN = 'timetable.view_own'

    ATTENDANCE_TAKE = 'attendance.take'
    ATTENDANCE_TAKE_ON_BEHALF = 'attendance.take_on_behalf'
    ATTENDANCE_VIEW_SECTION = 'attendance.view_section'
    ATTENDANCE_VIEW_ALL = 'attendance.view_all'
    ATTENDANCE_CORRECT = 'attendance.correct'
    ATTENDANCE_CONFIGURE = 'attendance.configure'
    ATTENDANCE_EXPORT = 'attendance.export'
    ATTENDANCE_VIEW_NOTES = 'attendance.view_notes'

    STAFF_ATTENDANCE_TAKE = 'staff_attendance.take'
    STAFF_ATTENDANCE_CORRECT = 'staff_attendance.correct'
    STAFF_ATTENDANCE_VIEW_ALL = 'staff_attendance.view_all'
    STAFF_ATTENDANCE_EXPORT = 'staff_attendance.export'
    STAFF_ATTENDANCE_VIEW_NOTES = 'staff_attendance.view_notes'
    STAFF_ATTENDANCE_VIEW_OWN = 'staff_attendance.view_own'
    STAFF_ATTENDANCE_CONFIGURE_SPECIAL_DAY = 'staff_attendance.configure_special_day'

    # Student Lifecycle & Governance Permissions (Stage 6)
    STUDENT_LIFECYCLE_MANAGE = 'students.lifecycle_manage'
    STUDENT_WITHDRAW = 'students.withdraw'
    STUDENT_GRADUATE = 'students.graduate'
    STUDENT_REINSTATE = 'students.reinstate'
    STUDENT_TRANSFER = 'students.transfer'
    STUDENT_AUDIT_VIEW = 'students.audit_view'
    STUDENT_REPORTS_VIEW = 'students.reports_view'

    # Grading Permissions (Stage 9 Steps 3, 4 & 5)
    GRADES_CONFIGURE = 'grades.configure'
    GRADES_OVERRIDE = 'grades.override'
    GRADES_ENTER = 'grades.enter'
    GRADES_VIEW = 'grades.view'
    GRADES_LOCK = 'grades.lock'


ROLE_PERMISSIONS = {
    RoleCode.ADMIN: ['*'],
    RoleCode.HEAD_TEACHER: [
        'view_dashboard', 'manage_academics', 'view_academics', 'view_reports', 'manage_staff', 'view_all_students',
        'view_promotion_history', 'manage_promotion', 'execute_promotion', 'set_current_academic_year',
        'shifts.manage', 'staff.view', 'staff.manage', 'staff.link_account', 'assignments.view', 'assignments.manage', 'staff.export',
        'timetable.view', 'timetable.manage', 'timetable.configure', 'timetable.view_own',
        'attendance.take_on_behalf', 'attendance.view_all', 'attendance.correct', 'attendance.configure',
        'attendance.export', 'attendance.view_notes', 'attendance.view_section', 'attendance.take',
        'staff_attendance.take', 'staff_attendance.correct', 'staff_attendance.view_all',
        'staff_attendance.export', 'staff_attendance.view_notes', 'staff_attendance.configure_special_day',
        'students.lifecycle_manage', 'students.withdraw', 'students.graduate', 'students.reinstate',
        'students.transfer', 'students.audit_view', 'students.reports_view',
        'grades.configure', 'grades.override', 'grades.view', 'grades.lock',
    ],
    RoleCode.TEACHER: [
        'view_dashboard', 'view_academics', 'view_assigned_classes', 'grade_students', 'view_student_profiles',
        'staff.view_own', 'timetable.view_own',
        'attendance.take', 'attendance.correct', 'attendance.view_notes', 'attendance.view_section',
        'grades.enter', 'grades.view',
    ],
    RoleCode.ACCOUNTANT: [
        'view_dashboard', 'view_academics', 'manage_fees', 'view_financial_reports', 'issue_receipts'
    ],
    RoleCode.REGISTRAR: [
        'view_dashboard', 'view_academics', 'manage_students', 'view_students', 'manage_guardians', 'view_guardians', 'manage_enrollments',
        'view_promotion_history', 'attendance.view_all', 'attendance.view_section',
        'students.lifecycle_manage', 'students.withdraw', 'students.graduate', 'students.reinstate',
        'students.transfer', 'students.audit_view', 'students.reports_view',
        'grades.view',
    ],
    RoleCode.PARENT: [
        'view_dashboard', 'view_child_records', 'view_child_attendance', 'pay_fees'
    ],
}


def get_user_role_codes(user):
    """Retrieve and cache role codes set on the user instance to prevent redundant database queries within a request."""
    if not user or not user.is_authenticated:
        return set()
    if not hasattr(user, '_cached_role_codes'):
        user._cached_role_codes = set(user.roles.values_list('code', flat=True))
    return user._cached_role_codes


def invalidate_user_role_cache(user):
    """Explicitly invalidate cached role codes on a user instance."""
    if user and hasattr(user, '_cached_role_codes'):
        delattr(user, '_cached_role_codes')



def user_has_any_role(user, allowed_roles):
    """Check if the user possesses ANY of the given role codes."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    
    if isinstance(allowed_roles, str):
        allowed_roles = [r.strip() for r in allowed_roles.split(',') if r.strip()]
        
    user_roles = get_user_role_codes(user)
    
    # Superuser has all permissions/roles
    if user.is_superuser or RoleCode.ADMIN in user_roles:
        return True
        
    return bool(user_roles.intersection(allowed_roles))


def user_has_permission(user, permission_name):
    """Check if any of the user's active roles grant the specified permission."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
        
    if user.is_superuser:
        return True

    user_roles = get_user_role_codes(user)
    for role_code in user_roles:
        perms = ROLE_PERMISSIONS.get(role_code, [])
        if '*' in perms or permission_name in perms:
            return True

    return False


from django.apps import AppConfig


class AttendanceConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.attendance'

    def ready(self):
        # 1. Rollback blocker (apps.students.services register_rollback_blocker)
        try:
            from apps.students.services import register_rollback_blocker
            from apps.attendance.models import AttendanceSession
            from apps.students.models import PromotionRunItem

            def attendance_rollback_blocker(promotion_run):
                target_section_ids = set(
                    PromotionRunItem.objects.filter(
                        run=promotion_run,
                        target_enrollment__isnull=False
                    ).values_list('target_enrollment__section_id', flat=True)
                )
                if target_section_ids:
                    count = AttendanceSession.objects.filter(section_id__in=target_section_ids).count()
                    if count > 0:
                        return True, f"Cannot rollback promotion: target sections have {count} attendance session(s) recorded."
                return False, ""

            register_rollback_blocker(attendance_rollback_blocker)
        except Exception:
            pass

        # 2. Archive blocker (apps.academics.services register_archive_blocker)
        try:
            from apps.academics.services import register_archive_blocker
            from apps.attendance.models import AttendanceSession, SchoolClosure

            def attendance_archive_blocker(entity_type, entity_obj):
                if entity_type == 'academic_year':
                    count = AttendanceSession.objects.filter(section__academic_year=entity_obj).count()
                    if count > 0:
                        return True, f"Academic year '{entity_obj.name}' has {count} attendance session(s)."
                elif entity_type == 'section':
                    count = AttendanceSession.objects.filter(section=entity_obj).count()
                    if count > 0:
                        return True, f"Section '{entity_obj.name}' has {count} attendance session(s)."
                elif entity_type in ('shift', 'shift_change', 'shift_time_change'):
                    count = SchoolClosure.objects.filter(shift=entity_obj, is_active=True).count()
                    if count > 0:
                        return True, f"Shift '{entity_obj.name}' has {count} active school closure(s)."
                    from apps.attendance.staff_models import StaffAttendanceSession
                    staff_count = StaffAttendanceSession.objects.filter(shift=entity_obj).count()
                    if staff_count > 0:
                        return True, f"Shift '{entity_obj.name}' has {staff_count} staff attendance session(s)."
                return False, ""

            register_archive_blocker(attendance_archive_blocker, prepend=True)
        except Exception:
            pass

        # 3. Student profile tab registry (apps.students.services register_profile_tab)
        try:
            from apps.students.services import register_profile_tab
            from apps.accounts.permissions import RoleCode

            def attendance_tab_permission_check(user, student):
                if not user or not user.is_authenticated:
                    return False
                if user.is_superuser:
                    return True
                roles = set(user.roles.values_list('code', flat=True))
                if RoleCode.ACCOUNTANT in roles or RoleCode.PARENT in roles:
                    return False
                if RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles or RoleCode.REGISTRAR in roles:
                    return True
                if RoleCode.TEACHER in roles:
                    from apps.staff.selectors import get_assigned_section_ids_for_teacher
                    teacher_section_ids = get_assigned_section_ids_for_teacher(user)
                    student_section_ids = set(
                        student.enrollments.filter(status='ENROLLED').values_list('section_id', flat=True)
                    )
                    return bool(teacher_section_ids & student_section_ids)
                return False

            register_profile_tab(
                code='attendance',
                label='Attendance',
                url_name='attendance:student_attendance_tab',
                permission_check=attendance_tab_permission_check,
                order=25
            )
        except Exception:
            pass

        # 4. Staff change blocker (apps.staff.services register_staff_change_blocker)
        try:
            from apps.staff.services import register_staff_change_blocker
            from apps.attendance.staff_models import StaffAttendanceRecord

            def staff_attendance_change_blocker(action, **kwargs):
                if action == 'archive':
                    staff = kwargs.get('staff')
                    if staff:
                        count = StaffAttendanceRecord.objects.filter(staff=staff).count()
                        if count > 0:
                            return True, f"Cannot archive staff member: {count} attendance record(s) exist."
                return False, ""

            register_staff_change_blocker(staff_attendance_change_blocker)
        except Exception:
            pass

        # 5. Staff profile tab registry (apps.staff.services register_staff_profile_tab)
        try:
            from apps.staff.services import register_staff_profile_tab
            from apps.accounts.permissions import RoleCode

            def staff_attendance_tab_permission_check(user, staff):
                if not user or not user.is_authenticated:
                    return False
                if user.is_superuser:
                    return True
                roles = set(user.roles.values_list('code', flat=True))
                if RoleCode.ADMIN in roles or RoleCode.HEAD_TEACHER in roles:
                    return True
                linked_staff = getattr(user, 'staff_member', None)
                if linked_staff and linked_staff.id == staff.id:
                    return True
                return False

            register_staff_profile_tab(
                code='attendance',
                label='Attendance',
                url_name='attendance:staff_member_tab',
                permission_check=staff_attendance_tab_permission_check,
                order=30
            )
        except Exception:
            pass

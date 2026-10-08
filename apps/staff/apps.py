from django.apps import AppConfig


class StaffConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.staff'
    verbose_name = 'Staff Management'

    def ready(self):
        from apps.academics.services import register_archive_blocker
        from apps.staff.models import (
            ClassTeacherAssignment, SubjectTeacherAssignment,
            StaffMember, StaffStatus, Position
        )

        def staff_archive_blocker(entity_type, entity_obj):
            if entity_type == 'academic_year':
                if ClassTeacherAssignment.objects.filter(section__academic_year=entity_obj, is_active=True).exists():
                    return True, f"Academic year '{entity_obj.name}' has active class teacher assignments."
                if SubjectTeacherAssignment.objects.filter(section__academic_year=entity_obj, is_active=True).exists():
                    return True, f"Academic year '{entity_obj.name}' has active subject teacher assignments."

            elif entity_type == 'section':
                if ClassTeacherAssignment.objects.filter(section=entity_obj, is_active=True).exists():
                    return True, f"Section '{entity_obj.name}' has an active class teacher."
                if SubjectTeacherAssignment.objects.filter(section=entity_obj, is_active=True).exists():
                    return True, f"Section '{entity_obj.name}' has active subject teachers."

            elif entity_type == 'subject':
                if SubjectTeacherAssignment.objects.filter(subject=entity_obj, is_active=True).exists():
                    return True, f"Subject '{entity_obj.name}' has active teacher assignments."

            elif entity_type == 'shift':
                if ClassTeacherAssignment.objects.filter(section__shift=entity_obj, is_active=True).exists():
                    return True, f"Shift '{entity_obj.name}' has active class teacher assignments."
                if SubjectTeacherAssignment.objects.filter(section__shift=entity_obj, is_active=True).exists():
                    return True, f"Shift '{entity_obj.name}' has active subject teacher assignments."
                if StaffMember.objects.filter(shifts=entity_obj).exclude(status__in=[StaffStatus.RESIGNED, StaffStatus.TERMINATED]).exists():
                    return True, f"Shift '{entity_obj.name}' is referenced by active staff members."

            elif entity_type == 'position':
                if StaffMember.objects.filter(position=entity_obj).exclude(status__in=[StaffStatus.RESIGNED, StaffStatus.TERMINATED]).exists():
                    return True, f"Position '{entity_obj.title}' is currently held by active staff members."

            return False, ""

        register_archive_blocker(staff_archive_blocker)

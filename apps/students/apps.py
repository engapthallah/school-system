from django.apps import AppConfig


class StudentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.students'

    def ready(self):
        # Register archive blocker hook in academics app to prevent archiving active sections/years with enrollments
        try:
            from apps.academics.services import register_archive_blocker
            from apps.students.models import Enrollment, EnrollmentStatus

            def check_student_enrollments_blocker(entity_type, entity_obj):
                if entity_type == 'section':
                    has_enrollments = Enrollment.objects.filter(
                        section=entity_obj,
                        status=EnrollmentStatus.ENROLLED
                    ).exists()
                    if has_enrollments:
                        return True, f"Section '{entity_obj.name}' contains active student enrollments."
                elif entity_type == 'academic_year':
                    has_enrollments = Enrollment.objects.filter(
                        academic_year=entity_obj,
                        status=EnrollmentStatus.ENROLLED
                    ).exists()
                    if has_enrollments:
                        return True, f"Academic year '{entity_obj.name}' contains active student enrollments."
                return False, ""

            register_archive_blocker(check_student_enrollments_blocker)
        except Exception:
            pass

from django.apps import AppConfig


class StudentsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.students'

    def ready(self):
        # Register archive blocker hook in academics app to prevent archiving active sections/years with enrollments, open drafts, or active runs
        try:
            from django.db.models import Q
            from apps.academics.services import register_archive_blocker
            from apps.students.models import (
                Enrollment, EnrollmentStatus, PromotionRun, PromotionDraft,
                PromotionDraftStatus, PromotionDraftItem, PromotionRunItem
            )

            def check_student_enrollments_blocker(entity_type, entity_obj):
                if entity_type == 'section':
                    has_enrollments = Enrollment.objects.filter(
                        section=entity_obj,
                        status=EnrollmentStatus.ENROLLED
                    ).exists()
                    if has_enrollments:
                        return True, f"Section '{entity_obj.name}' contains active student enrollments."

                    has_draft_section = PromotionDraftItem.objects.filter(
                        target_section=entity_obj,
                        draft__status=PromotionDraftStatus.OPEN
                    ).exists()
                    if has_draft_section:
                        return True, f"Section '{entity_obj.name}' is referenced as a target section in an open promotion draft."

                    has_run_section = PromotionRunItem.objects.filter(
                        target_enrollment__section=entity_obj,
                        run__is_rolled_back=False
                    ).exists()
                    if has_run_section:
                        return True, f"Section '{entity_obj.name}' is referenced by an active promotion run."

                elif entity_type == 'academic_year':
                    has_enrollments = Enrollment.objects.filter(
                        academic_year=entity_obj,
                        status=EnrollmentStatus.ENROLLED
                    ).exists()
                    if has_enrollments:
                        return True, f"Academic year '{entity_obj.name}' contains active student enrollments."

                    has_active_run = PromotionRun.objects.filter(
                        Q(source_year=entity_obj) | Q(target_year=entity_obj),
                        is_rolled_back=False
                    ).exists()
                    if has_active_run:
                        return True, f"Academic year '{entity_obj.name}' is referenced by an active promotion run."

                    has_open_draft = PromotionDraft.objects.filter(
                        Q(source_year=entity_obj) | Q(target_year=entity_obj),
                        status=PromotionDraftStatus.OPEN
                    ).exists()
                    if has_open_draft:
                        return True, f"Academic year '{entity_obj.name}' is referenced by an open promotion draft."

                return False, ""

            register_archive_blocker(check_student_enrollments_blocker)
        except Exception:
            pass

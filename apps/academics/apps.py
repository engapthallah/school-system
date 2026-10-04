from django.apps import AppConfig


class AcademicsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.academics'

    def ready(self):
        from apps.academics.services import register_archive_blocker

        def check_shift_sections_blocker(entity_type, entity_obj):
            if entity_type == 'shift':
                if entity_obj.sections.filter(is_active=True).exists():
                    return True, f"Shift '{entity_obj.name}' is referenced by active sections."
            return False, ""

        register_archive_blocker(check_shift_sections_blocker)

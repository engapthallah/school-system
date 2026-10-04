from django.apps import AppConfig


class StaffConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.staff'
    verbose_name = 'Staff Management'

    def ready(self):
        # Archive blockers will be registered in Part 4
        pass

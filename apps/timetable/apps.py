from django.apps import AppConfig


class TimetableConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'apps.timetable'

    def ready(self):
        # Cross-app listeners and archive blockers will be imported here in Part 4
        pass

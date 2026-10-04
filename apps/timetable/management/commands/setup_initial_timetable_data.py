from django.core.management.base import BaseCommand
from apps.timetable.models import TeachingDay


class Command(BaseCommand):
    help = 'Idempotent command to populate initial TeachingDay rows (weekdays 0-6 with is_teaching=False, never overwrites edits).'

    def handle(self, *args, **options):
        self.stdout.write("Initializing TeachingDay records (weekdays 0-6)...")

        weekdays_data = [
            {'weekday': 0, 'name': 'Monday', 'order': 1},
            {'weekday': 1, 'name': 'Tuesday', 'order': 2},
            {'weekday': 2, 'name': 'Wednesday', 'order': 3},
            {'weekday': 3, 'name': 'Thursday', 'order': 4},
            {'weekday': 4, 'name': 'Friday', 'order': 5},
            {'weekday': 5, 'name': 'Saturday', 'order': 6},
            {'weekday': 6, 'name': 'Sunday', 'order': 7},
        ]

        created_count = 0
        existing_count = 0

        for item in weekdays_data:
            day, created = TeachingDay.objects.get_or_create(
                weekday=item['weekday'],
                defaults={
                    'is_teaching': False,
                    'order': item['order'],
                }
            )
            if created:
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f" - Created TeachingDay '{item['name']}' (weekday={day.weekday})"))
            else:
                existing_count += 1
                self.stdout.write(f" - Existing TeachingDay '{item['name']}' (is_teaching={day.is_teaching}) preserved unchanged.")

        self.stdout.write(self.style.SUCCESS(
            f"\nFinished TeachingDay setup! Created: {created_count}, Preserved: {existing_count}."
        ))

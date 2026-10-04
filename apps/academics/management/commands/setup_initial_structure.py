from django.core.management.base import BaseCommand
from apps.academics.models import GradeLevel, Shift


class Command(BaseCommand):
    help = 'Idempotent command to populate initial GradeLevel structure and Shifts (MORNING, AFTERNOON).'

    def handle(self, *args, **options):
        self.stdout.write("Initializing standard GradeLevel structure...")

        grade_levels_data = [
            {'short_code': 'KG1', 'name': 'KG 1', 'order': 1, 'is_final_level': False},
            {'short_code': 'KG2', 'name': 'KG 2', 'order': 2, 'is_final_level': False},
            {'short_code': 'KG3', 'name': 'KG 3', 'order': 3, 'is_final_level': False},
            {'short_code': 'G1', 'name': 'Grade 1', 'order': 4, 'is_final_level': False},
            {'short_code': 'G2', 'name': 'Grade 2', 'order': 5, 'is_final_level': False},
            {'short_code': 'G3', 'name': 'Grade 3', 'order': 6, 'is_final_level': False},
            {'short_code': 'G4', 'name': 'Grade 4', 'order': 7, 'is_final_level': False},
            {'short_code': 'G5', 'name': 'Grade 5', 'order': 8, 'is_final_level': False},
            {'short_code': 'G6', 'name': 'Grade 6', 'order': 9, 'is_final_level': False},
            {'short_code': 'G7', 'name': 'Grade 7', 'order': 10, 'is_final_level': False},
            {'short_code': 'G8', 'name': 'Grade 8', 'order': 11, 'is_final_level': True},
        ]

        created_count = 0
        existing_count = 0

        for item in grade_levels_data:
            grade_level, created = GradeLevel.objects.get_or_create(
                short_code=item['short_code'],
                defaults={
                    'name': item['name'],
                    'order': item['order'],
                    'is_final_level': item['is_final_level'],
                    'is_active': True,
                }
            )
            if created:
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f" - Created GradeLevel '{grade_level.name}' ({grade_level.short_code})"))
            else:
                existing_count += 1
                self.stdout.write(f" - Existing GradeLevel '{grade_level.name}' ({grade_level.short_code}) preserved unchanged.")

        self.stdout.write(self.style.SUCCESS(
            f"\nFinished GradeLevel setup! Created: {created_count}, Preserved Existing: {existing_count}."
        ))

        # Initial Shifts
        self.stdout.write("\nInitializing standard Shifts (MORNING, AFTERNOON)...")
        shifts_data = [
            {'code': 'MORNING', 'name': 'Morning', 'order': 1},
            {'code': 'AFTERNOON', 'name': 'Afternoon', 'order': 2},
        ]

        created_shifts = 0
        existing_shifts = 0

        for item in shifts_data:
            shift, created = Shift.objects.get_or_create(
                code=item['code'],
                defaults={
                    'name': item['name'],
                    'order': item['order'],
                    'is_active': True,
                }
            )
            if created:
                created_shifts += 1
                self.stdout.write(self.style.SUCCESS(f" - Created Shift '{shift.name}' ({shift.code})"))
            else:
                existing_shifts += 1
                self.stdout.write(f" - Existing Shift '{shift.name}' ({shift.code}) preserved unchanged.")

        self.stdout.write(self.style.SUCCESS(
            f"Finished Shifts setup! Created: {created_shifts}, Preserved Existing: {existing_shifts}."
        ))

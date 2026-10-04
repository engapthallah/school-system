from django.core.management.base import BaseCommand
from apps.staff.models import Position, PositionCategory
from apps.accounts.permissions import RoleCode


class Command(BaseCommand):
    help = 'Idempotent command to populate editable starter positions (keyed on title, never overwriting edits).'

    def handle(self, *args, **options):
        self.stdout.write("Initializing standard Staff Positions...")

        positions_data = [
            {
                'title': 'Head Teacher',
                'category': PositionCategory.ADMINISTRATIVE,
                'default_role_code': RoleCode.HEAD_TEACHER,
                'order': 1,
            },
            {
                'title': 'Deputy Head Teacher',
                'category': PositionCategory.ADMINISTRATIVE,
                'default_role_code': None,
                'order': 2,
            },
            {
                'title': 'Teacher',
                'category': PositionCategory.TEACHING,
                'default_role_code': RoleCode.TEACHER,
                'order': 3,
            },
            {
                'title': 'Registrar',
                'category': PositionCategory.ADMINISTRATIVE,
                'default_role_code': RoleCode.REGISTRAR,
                'order': 4,
            },
            {
                'title': 'Accountant',
                'category': PositionCategory.ADMINISTRATIVE,
                'default_role_code': RoleCode.ACCOUNTANT,
                'order': 5,
            },
            {
                'title': 'Office Administrator',
                'category': PositionCategory.ADMINISTRATIVE,
                'default_role_code': None,
                'order': 6,
            },
            {
                'title': 'Security Guard',
                'category': PositionCategory.SUPPORT,
                'default_role_code': None,
                'order': 7,
            },
            {
                'title': 'Cleaner',
                'category': PositionCategory.SUPPORT,
                'default_role_code': None,
                'order': 8,
            },
            {
                'title': 'Driver',
                'category': PositionCategory.SUPPORT,
                'default_role_code': None,
                'order': 9,
            },
        ]

        created_count = 0
        existing_count = 0

        for item in positions_data:
            pos, created = Position.objects.get_or_create(
                title=item['title'],
                defaults={
                    'category': item['category'],
                    'default_role_code': item['default_role_code'],
                    'order': item['order'],
                    'is_active': True,
                }
            )
            if created:
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f" - Created Position '{pos.title}' ({pos.category})"))
            else:
                existing_count += 1
                self.stdout.write(f" - Existing Position '{pos.title}' preserved unchanged.")

        self.stdout.write(self.style.SUCCESS(
            f"\nFinished Staff Positions setup! Created: {created_count}, Preserved: {existing_count}."
        ))

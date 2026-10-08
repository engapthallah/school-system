from django.core.management.base import BaseCommand
from apps.staff.models import Position, StaffCategory
from apps.accounts.permissions import RoleCode


class Command(BaseCommand):
    help = 'Idempotent command to populate editable starter categories and positions.'

    def handle(self, *args, **options):
        self.stdout.write("Initializing standard Staff Categories and Positions...")

        categories_data = [
            {'code': 'TEACHING', 'name': 'Teaching', 'order': 1, 'description': 'Academic and classroom instructional staff'},
            {'code': 'ADMINISTRATIVE', 'name': 'Administrative', 'order': 2, 'description': 'Office, operations, and management personnel'},
            {'code': 'SUPPORT', 'name': 'Support', 'order': 3, 'description': 'Auxiliary, facility, and support services personnel'},
        ]

        categories = {}
        for cat_info in categories_data:
            cat, created = StaffCategory.objects.get_or_create(
                code=cat_info['code'],
                defaults={
                    'name': cat_info['name'],
                    'order': cat_info['order'],
                    'description': cat_info['description'],
                    'is_active': True,
                }
            )
            categories[cat_info['code']] = cat
            if created:
                self.stdout.write(self.style.SUCCESS(f" - Created Category '{cat.name}'"))

        positions_data = [
            {
                'title': 'Head Teacher',
                'category': categories['ADMINISTRATIVE'],
                'default_role_code': RoleCode.HEAD_TEACHER,
                'order': 1,
            },
            {
                'title': 'Deputy Head Teacher',
                'category': categories['ADMINISTRATIVE'],
                'default_role_code': None,
                'order': 2,
            },
            {
                'title': 'Teacher',
                'category': categories['TEACHING'],
                'default_role_code': RoleCode.TEACHER,
                'order': 3,
            },
            {
                'title': 'Registrar',
                'category': categories['ADMINISTRATIVE'],
                'default_role_code': RoleCode.REGISTRAR,
                'order': 4,
            },
            {
                'title': 'Accountant',
                'category': categories['ADMINISTRATIVE'],
                'default_role_code': RoleCode.ACCOUNTANT,
                'order': 5,
            },
            {
                'title': 'Office Administrator',
                'category': categories['ADMINISTRATIVE'],
                'default_role_code': None,
                'order': 6,
            },
            {
                'title': 'Security Guard',
                'category': categories['SUPPORT'],
                'default_role_code': None,
                'order': 7,
            },
            {
                'title': 'Cleaner',
                'category': categories['SUPPORT'],
                'default_role_code': None,
                'order': 8,
            },
            {
                'title': 'Driver',
                'category': categories['SUPPORT'],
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

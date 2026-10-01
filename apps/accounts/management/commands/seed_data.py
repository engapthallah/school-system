from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.accounts.services import create_user_account


class Command(BaseCommand):
    help = 'Seeds initial roles and demo users for Phase 0 testing.'

    def handle(self, *args, **options):
        # Strict safeguard check: refuse to run if DEBUG is False or prod settings active
        if not settings.DEBUG or getattr(settings, 'SETTINGS_MODULE', '').endswith('prod'):
            raise CommandError("ERROR: 'seed_data' is strictly prohibited in non-DEBUG or production environments!")

        self.stdout.write(self.style.SUCCESS("Starting Phase 0 database seeding..."))

        # 1. Create System Roles
        roles_data = [
            (RoleCode.ADMIN, 'System Administrator', 'Full administrative control over system settings and users.'),
            (RoleCode.HEAD_TEACHER, 'Head Teacher', 'Access to academic oversight, staff management, and school reports.'),
            (RoleCode.TEACHER, 'Teacher', 'Access to class rosters, student grading, and attendance.'),
            (RoleCode.ACCOUNTANT, 'Accountant', 'Access to fee management, financial reports, and receipts.'),
            (RoleCode.REGISTRAR, 'Registrar', 'Access to student admissions, enrollments, and guardian records.'),
            (RoleCode.PARENT, 'Parent / Guardian', 'Access to child progress, attendance, and fee status.'),
        ]

        roles_dict = {}
        for code, name, desc in roles_data:
            role, created = Role.objects.get_or_create(
                code=code,
                defaults={'name': name, 'description': desc}
            )
            roles_dict[code] = role
            status = "Created" if created else "Exists"
            self.stdout.write(f" - Role '{name}': {status}")

        # 2. Create Demo Users (One per role + one multi-role demo user)
        demo_users = [
            {
                'phone_number': '+252615000001',
                'email': 'admin@school.com',
                'first_name': 'Amina',
                'last_name': 'Admin',
                'roles': [RoleCode.ADMIN],
                'is_staff': True,
            },
            {
                'phone_number': '+252615000002',
                'email': 'headteacher@school.com',
                'first_name': 'Hassan',
                'last_name': 'Headmaster',
                'roles': [RoleCode.HEAD_TEACHER],
                'is_staff': True,
            },
            {
                'phone_number': '+252615000003',
                'email': 'teacher@school.com',
                'first_name': 'Tariq',
                'last_name': 'Teacher',
                'roles': [RoleCode.TEACHER],
                'is_staff': True,
            },
            {
                'phone_number': '+252615000004',
                'email': 'accountant@school.com',
                'first_name': 'Asma',
                'last_name': 'Accountant',
                'roles': [RoleCode.ACCOUNTANT],
                'is_staff': True,
            },
            {
                'phone_number': '+252615000005',
                'email': 'registrar@school.com',
                'first_name': 'Rashid',
                'last_name': 'Registrar',
                'roles': [RoleCode.REGISTRAR],
                'is_staff': True,
            },
            {
                'phone_number': '+252615000006',
                'email': 'parent@school.com',
                'first_name': 'Fatima',
                'last_name': 'Parent',
                'roles': [RoleCode.PARENT],
                'is_staff': False,
            },
            # Dual role user: Teacher + Parent
            {
                'phone_number': '+252615000007',
                'email': 'dualuser@school.com',
                'first_name': 'Omar',
                'last_name': 'TeacherParent',
                'roles': [RoleCode.TEACHER, RoleCode.PARENT],
                'is_staff': True,
            },
        ]

        password = 'Password123!'
        for udata in demo_users:
            phone = udata['phone_number']
            if not User.objects.filter(phone_number=phone).exists():
                user = create_user_account(
                    phone_number=phone,
                    email=udata['email'],
                    password=password,
                    first_name=udata['first_name'],
                    last_name=udata['last_name'],
                    role_codes=udata['roles'],
                    must_change_password=False,
                    is_staff=udata['is_staff']
                )
                role_names = ", ".join(udata['roles'])
                self.stdout.write(self.style.SUCCESS(
                    f" - User '{user.get_full_name}' ({phone}) created with roles: [{role_names}]"
                ))
            else:
                self.stdout.write(f" - User with phone {phone} already exists.")

        self.stdout.write(self.style.SUCCESS("\nDatabase seeding completed successfully! All demo passwords set to: 'Password123!'"))

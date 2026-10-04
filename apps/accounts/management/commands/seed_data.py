from django.core.management.base import BaseCommand, CommandError
from django.conf import settings
from apps.accounts.models import Role, User
from apps.accounts.permissions import RoleCode
from apps.accounts.services import create_user_account


class Command(BaseCommand):
    help = 'Seeds initial roles, demo users, and optional promotion testing data.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--promotion-demo',
            action='store_true',
            help='Seeds source & target academic years, sections across KG1-Grade 8, and ~3,000 enrolled students for testing promotion.'
        )

    def handle(self, *args, **options):
        settings_module = getattr(settings, 'SETTINGS_MODULE', '') or ''
        if not settings.DEBUG or settings_module.endswith('prod'):
            raise CommandError("ERROR: 'seed_data' is strictly prohibited in non-DEBUG or production environments!")

        if options.get('promotion_demo'):
            self.seed_promotion_demo()
            return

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

    def seed_promotion_demo(self):
        """Creates source and target academic years, sections, and ~3,000 enrolled students for testing promotion."""
        import random
        from datetime import date
        from django.db import transaction
        from simple_history.utils import bulk_create_with_history
        from apps.academics.models import AcademicYear, GradeLevel, Section, Shift
        from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, EnrollmentStatus, StudentStatus

        self.stdout.write(self.style.SUCCESS("Starting Promotion Demo Data Seeding (~3,000 students)..."))

        # 1. Shifts
        morning_shift, _ = Shift.objects.get_or_create(code="MORNING", defaults={'name': 'Morning', 'order': 1, 'is_active': True})
        afternoon_shift, _ = Shift.objects.get_or_create(code="AFTERNOON", defaults={'name': 'Afternoon', 'order': 2, 'is_active': True})

        # 2. Academic Years
        with transaction.atomic():
            # If current year exists, unmark it before creating/setting source year
            source_year, _ = AcademicYear.objects.get_or_create(
                name="2024/2025",
                defaults={
                    'start_date': date(2024, 9, 1),
                    'end_date': date(2025, 6, 30),
                    'is_active': True,
                    'is_current': False
                }
            )
            # Ensure it is current
            AcademicYear.objects.exclude(id=source_year.id).update(is_current=False)
            source_year.is_current = True
            source_year.is_active = True
            source_year.save()

            target_year, _ = AcademicYear.objects.get_or_create(
                name="2025/2026",
                defaults={
                    'start_date': date(2025, 9, 1),
                    'end_date': date(2026, 6, 30),
                    'is_active': True,
                    'is_current': False
                }
            )
            target_year.is_active = True
            target_year.is_current = False
            target_year.save()

        self.stdout.write(f" - Academic Years: {source_year.name} (Source) -> {target_year.name} (Target)")

        # 3. Grade Levels (KG1 to Grade 8)
        grades_config = [
            ("KG1", "Kindergarten 1", 1, False),
            ("KG2", "Kindergarten 2", 2, False),
            ("KG3", "Kindergarten 3", 3, False),
            ("G1", "Grade 1", 4, False),
            ("G2", "Grade 2", 5, False),
            ("G3", "Grade 3", 6, False),
            ("G4", "Grade 4", 7, False),
            ("G5", "Grade 5", 8, False),
            ("G6", "Grade 6", 9, False),
            ("G7", "Grade 7", 10, False),
            ("G8", "Grade 8", 11, True),
        ]

        grade_objs = []
        for code, name, order, is_final in grades_config:
            grade, _ = GradeLevel.objects.get_or_create(
                short_code=code,
                defaults={
                    'name': name,
                    'order': order,
                    'is_final_level': is_final,
                    'is_active': True
                }
            )
            grade_objs.append(grade)

        self.stdout.write(f" - Configured {len(grade_objs)} Grade Levels (KG1 through Grade 8)")

        # 4. Sections (8 sections per grade: A to H, capacity 35, both shifts used)
        section_names = ["A", "B", "C", "D", "E", "F", "G", "H"]
        source_sections = []
        target_sections = []

        for grade in grade_objs:
            for sname in section_names:
                sec_shift = morning_shift if sname in ["A", "B", "C", "D"] else afternoon_shift
                sec_src, _ = Section.objects.get_or_create(
                    academic_year=source_year,
                    grade_level=grade,
                    name=sname,
                    defaults={'capacity': 35, 'is_active': True, 'shift': sec_shift}
                )
                if sec_src.shift_id != sec_shift.id:
                    sec_src.shift = sec_shift
                    sec_src.save()
                source_sections.append(sec_src)

                sec_tgt, _ = Section.objects.get_or_create(
                    academic_year=target_year,
                    grade_level=grade,
                    name=sname,
                    defaults={'capacity': 35, 'is_active': True, 'shift': sec_shift}
                )
                if sec_tgt.shift_id != sec_shift.id:
                    sec_tgt.shift = sec_shift
                    sec_tgt.save()
                target_sections.append(sec_tgt)

        self.stdout.write(f" - Created {len(source_sections)} Source Sections and {len(target_sections)} Target Sections (Capacity 35, Morning & Afternoon shifts)")

        # 4. Generate ~3,000 Students & Enrollments (34 per source section = 2,992 students)
        first_names = [
            "Amina", "Mohamed", "Hassan", "Fatima", "Abdi", "Sahra", "Ali", "Khadija",
            "Yusuf", "Maryan", "Ibrahim", "Zaynab", "Farah", "Halima", "Ismail", "Ayan"
        ]
        last_names = [
            "Warsame", "Jama", "Farah", "Gedi", "Elmi", "Nur", "Hussein", "Osman",
            "Adan", "Barre", "Shire", "Duale", "Salah", "Guled", "Dirie", "Fahiye"
        ]

        # Check existing count
        existing_enrolled = Enrollment.objects.filter(academic_year=source_year, status=EnrollmentStatus.ENROLLED).count()
        if existing_enrolled >= 2500:
            self.stdout.write(f" - Found {existing_enrolled} existing enrolled students in {source_year.name}. Skipping generation.")
            return

        students_to_create = []
        guardians_to_create = []
        sg_links_to_create = []
        enrollments_to_create = []

        counter = 1
        guardian_counter = 1
        for sec in source_sections:
            for seat in range(1, 35):  # 34 students per section = 2,992 total
                fname = first_names[(counter + seat) % len(first_names)]
                lname = last_names[(counter * 3 + seat) % len(last_names)]
                adm_num = f"DEMO-{source_year.name[:4]}-{counter:05d}"

                student = Student(
                    first_name=fname,
                    last_name=lname,
                    admission_number=adm_num,
                    date_of_birth=date(2012, 1, 1),
                    gender='M' if (counter % 2 == 0) else 'F',
                    status=StudentStatus.ACTIVE
                )
                students_to_create.append(student)

                # 1 guardian per 2 students
                if counter % 2 == 1:
                    guardian = Guardian(
                        full_name=f"ParentOf_{fname} {lname}",
                        phone_number=f"+25261{guardian_counter:07d}",
                        email=f"parent_{guardian_counter}@demo.local"
                    )
                    guardians_to_create.append(guardian)
                    guardian_counter += 1

                counter += 1

        self.stdout.write(f" - Bulk creating {len(students_to_create)} students...")
        with transaction.atomic():
            bulk_create_with_history(students_to_create, Student, batch_size=1000)
            Guardian.objects.bulk_create(guardians_to_create, batch_size=1000)

            # Map created students to source sections
            # Fetch back in order
            created_students = list(Student.objects.filter(admission_number__startswith=f"DEMO-{source_year.name[:4]}-").order_by('id'))
            created_guardians = list(Guardian.objects.filter(email__endswith="@demo.local").order_by('id'))

            for idx, stud in enumerate(created_students):
                # Guardian link
                g_idx = idx // 2
                if g_idx < len(created_guardians):
                    sg_links_to_create.append(StudentGuardian(
                        student=stud,
                        guardian=created_guardians[g_idx],
                        relationship='FATHER' if (idx % 2 == 0) else 'MOTHER',
                        is_primary_contact=True,
                        may_pick_up=True
                    ))

                # Source enrollment
                sec_idx = idx // 34
                if sec_idx < len(source_sections):
                    enrollments_to_create.append(Enrollment(
                        student=stud,
                        academic_year=source_year,
                        section=source_sections[sec_idx],
                        status=EnrollmentStatus.ENROLLED,
                        start_date=source_year.start_date
                    ))

            StudentGuardian.objects.bulk_create(sg_links_to_create, batch_size=1000)
            bulk_create_with_history(enrollments_to_create, Enrollment, batch_size=1000)

        total_enrolled = len(enrollments_to_create)
        self.stdout.write(self.style.SUCCESS(
            f"\nPromotion demo seeding completed successfully! {total_enrolled} ACTIVE students enrolled in {source_year.name} ready for promotion."
        ))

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
        parser.add_argument(
            '--staff-demo',
            action='store_true',
            help='Seeds shifts, positions, ~60 staff members (including ~44 teachers), user logins, and section/subject assignments across the current academic year.'
        )

    def handle(self, *args, **options):
        settings_module = getattr(settings, 'SETTINGS_MODULE', '') or ''
        if not settings.DEBUG or settings_module.endswith('prod'):
            raise CommandError("ERROR: 'seed_data' is strictly prohibited in non-DEBUG or production environments!")

        if options.get('promotion_demo'):
            self.seed_promotion_demo()
            return

        if options.get('staff_demo'):
            self.seed_staff_demo()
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

    def seed_staff_demo(self):
        """Creates ~60 staff members (including ~44 teachers), user logins, and assignments."""
        from datetime import date
        from django.core.management import call_command
        from apps.accounts.models import Role, User
        from apps.accounts.permissions import RoleCode
        from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject, GradeLevelSubject
        from apps.staff.models import Position, PositionCategory, StaffMember, StaffStatus, ClassTeacherAssignment, SubjectTeacherAssignment
        from apps.staff.services import create_staff_member, assign_class_teacher, assign_subject_teacher

        self.stdout.write(self.style.SUCCESS("Starting Staff Demo Data Seeding (~60 staff, assignments)..."))

        # 1. Ensure setup_initial_structure and setup_initial_staff_data have run
        call_command('setup_initial_structure')
        call_command('setup_initial_staff_data')

        morning_shift = Shift.objects.get(code='MORNING')
        afternoon_shift = Shift.objects.get(code='AFTERNOON')

        # 2. Get or create current academic year
        current_year = AcademicYear.objects.filter(is_current=True, is_active=True).first()
        if not current_year:
            current_year, _ = AcademicYear.objects.get_or_create(
                name="2024/2025",
                defaults={
                    'start_date': date(2024, 9, 1),
                    'end_date': date(2025, 6, 30),
                    'is_active': True,
                    'is_current': True
                }
            )
            current_year.is_current = True
            current_year.is_active = True
            current_year.save()

        # 3. Create or ensure subjects and GradeLevelSubjects
        demo_subjects_data = [
            ("Mathematics", "MATH"),
            ("English", "ENG"),
            ("Somali", "SOM"),
            ("Science", "SCI"),
            ("Social Studies", "SOC"),
            ("Arabic", "ARB"),
            ("Islamic Studies", "ISL"),
            ("Physical Education", "PE"),
        ]
        created_subjects = []
        for sname, scode in demo_subjects_data:
            subj, _ = Subject.objects.get_or_create(code=scode, defaults={'name': sname, 'is_active': True})
            created_subjects.append(subj)

        grade_levels = list(GradeLevel.objects.filter(is_active=True).order_by('order'))
        for gl in grade_levels:
            for subj in created_subjects:
                GradeLevelSubject.objects.get_or_create(grade_level=gl, subject=subj, defaults={'is_mandatory': True})

        # 4. Ensure sections exist for current_year
        sections = list(Section.objects.filter(academic_year=current_year, is_active=True))
        if len(sections) < 20:
            for gl in grade_levels:
                for sname, shift in [("A", morning_shift), ("B", morning_shift), ("C", afternoon_shift), ("D", afternoon_shift)]:
                    sec, _ = Section.objects.get_or_create(
                        academic_year=current_year,
                        grade_level=gl,
                        name=sname,
                        defaults={'shift': shift, 'capacity': 35, 'is_active': True}
                    )
            sections = list(Section.objects.filter(academic_year=current_year, is_active=True))

        self.stdout.write(f" - Found/created {len(sections)} sections in current academic year {current_year.name}.")

        # 5. Admin actor for auditing
        admin_user = User.objects.filter(roles__code=RoleCode.ADMIN).first()
        if not admin_user:
            admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={'name': 'System Administrator'})
            admin_user = User.objects.create_user(
                phone_number='+252615000001',
                email='admin@school.com',
                password='Password123!',
                first_name='Admin',
                last_name='User',
                is_staff=True,
                is_superuser=True
            )
            admin_user.roles.add(admin_role)

        # 6. Positions
        pos_teacher = Position.objects.get(title='Teacher')
        pos_head = Position.objects.get(title='Head Teacher')
        pos_deputy = Position.objects.get(title='Deputy Head Teacher')
        pos_registrar = Position.objects.get(title='Registrar')
        pos_accountant = Position.objects.get(title='Accountant')
        pos_admin = Position.objects.get(title='Office Administrator')
        pos_guard = Position.objects.get(title='Security Guard')
        pos_cleaner = Position.objects.get(title='Cleaner')
        pos_driver = Position.objects.get(title='Driver')

        # Check existing staff
        existing_staff_count = StaffMember.objects.filter(is_archived=False).count()
        if existing_staff_count >= 50:
            self.stdout.write(f" - Found {existing_staff_count} existing staff members. Skipping staff creation.")
        else:
            # Create non-teaching staff (18)
            admin_positions_plan = [
                (pos_head, "Dahir", "Osman", "+252617000001", [morning_shift, afternoon_shift], True, [RoleCode.HEAD_TEACHER]),
                (pos_deputy, "Hodan", "Ali", "+252617000002", [morning_shift, afternoon_shift], False, []),
                (pos_registrar, "Rashid", "Gedi", "+252617000003", [morning_shift], True, [RoleCode.REGISTRAR]),
                (pos_registrar, "Filsan", "Nur", "+252617000004", [afternoon_shift], True, [RoleCode.REGISTRAR]),
                (pos_accountant, "Asma", "Warsame", "+252617000005", [morning_shift], True, [RoleCode.ACCOUNTANT]),
                (pos_accountant, "Kadar", "Elmi", "+252617000006", [afternoon_shift], True, [RoleCode.ACCOUNTANT]),
                (pos_admin, "Nasteexo", "Hussein", "+252617000007", [morning_shift, afternoon_shift], False, []),
                (pos_admin, "Zakaria", "Barre", "+252617000008", [morning_shift, afternoon_shift], False, []),
                (pos_guard, "Mahad", "Salah", "+252617000009", [morning_shift], False, []),
                (pos_guard, "Abdirahman", "Guled", "+252617000010", [morning_shift], False, []),
                (pos_guard, "Yasin", "Dirie", "+252617000011", [afternoon_shift], False, []),
                (pos_guard, "Mubarak", "Fahiye", "+252617000012", [afternoon_shift], False, []),
                (pos_cleaner, "Shukri", "Duale", "+252617000013", [morning_shift], False, []),
                (pos_cleaner, "Canab", "Shire", "+252617000014", [morning_shift], False, []),
                (pos_cleaner, "Fadumo", "Adan", "+252617000015", [afternoon_shift], False, []),
                (pos_cleaner, "Safia", "Jama", "+252617000016", [afternoon_shift], False, []),
                (pos_driver, "Hassan", "Farah", "+252617000017", [morning_shift], False, []),
                (pos_driver, "Mukhtar", "Mohamud", "+252617000018", [afternoon_shift], False, []),
            ]

            for pos, fname, lname, phone, shifts, create_login, roles in admin_positions_plan:
                if not StaffMember.objects.filter(phone_number=phone).exists():
                    data = {
                        'first_name': fname,
                        'last_name': lname,
                        'gender': 'M' if fname in ["Dahir", "Rashid", "Kadar", "Zakaria", "Mahad", "Abdirahman", "Yasin", "Mubarak", "Hassan", "Mukhtar"] else 'F',
                        'phone_number': phone,
                        'position_id': pos.id,
                        'hire_date': date(2023, 8, 1),
                        'shift_ids': [s.id for s in shifts],
                    }
                    create_staff_member(data, actor=admin_user, acknowledged_duplicates=True, create_login=create_login, roles=roles)

            # Create ~44 teachers (15 Morning, 15 Afternoon, 14 Both)
            teacher_first_names = [
                "Abdi", "Bilal", "Cumar", "Daauud", "Ereg", "Farhan", "Geedi", "Hamza", "Idris", "Jibriil",
                "Khaalid", "Liibaan", "Mustaf", "Nasir", "Qaasim", "Rageh", "Saciid", "Tariq", "Uways", "Wacays",
                "Yoonis", "Zubeir", "Amina", "Barno", "Cawo", "Deeqa", "Foos", "Gargaaro", "Hawa", "Idil",
                "Jamiila", "Khadra", "Ladan", "Muna", "Najax", "Qumman", "Rooda", "Sado", "Tiinso", "Ubax",
                "Warfa", "Xamdi", "Yusur", "Zahra"
            ]
            teacher_last_names = [
                "Ali", "Nur", "Farah", "Warsame", "Jama", "Gedi", "Elmi", "Hussein", "Osman", "Adan",
                "Barre", "Shire", "Duale", "Salah", "Guled", "Dirie", "Fahiye", "Hashi", "Jimale", "Kahin",
                "Liban", "Madar", "Nuh", "Omer", "Rabile", "Samatar", "Tifow", "Ulusow", "Waheliye", "Yalahow",
                "Xirsi", "Bile", "Cayte", "Darod", "Egal", "Guleid", "Hersi", "Iise", "Kulan", "Lugweyne",
                "Maalin", "Nabadoon", "Odawaa", "Qorane"
            ]

            self.stdout.write(" - Creating ~44 demo teachers with logins and specialisations...")
            for i in range(44):
                phone = f"+252616{i+1:06d}"
                if StaffMember.objects.filter(phone_number=phone).exists():
                    continue

                if i < 15:
                    t_shifts = [morning_shift]
                elif i < 30:
                    t_shifts = [afternoon_shift]
                else:
                    t_shifts = [morning_shift, afternoon_shift]

                s1 = created_subjects[i % len(created_subjects)]
                s2 = created_subjects[(i + 3) % len(created_subjects)]
                spec_ids = [s1.id, s2.id] if s1.id != s2.id else [s1.id]

                fname = teacher_first_names[i % len(teacher_first_names)]
                lname = teacher_last_names[i % len(teacher_last_names)]
                gender = 'F' if i >= 22 else 'M'

                data = {
                    'first_name': fname,
                    'last_name': lname,
                    'gender': gender,
                    'phone_number': phone,
                    'email': f"teacher_{i+1}@demo.local",
                    'position_id': pos_teacher.id,
                    'hire_date': date(2023, 9, 1),
                    'shift_ids': [s.id for s in t_shifts],
                    'specialisation_ids': spec_ids,
                    'qualification': 'Bachelor of Education',
                }
                create_staff_member(
                    data,
                    actor=admin_user,
                    acknowledged_duplicates=True,
                    create_login=True,
                    roles=[RoleCode.TEACHER]
                )

        # 7. Create Assignments across demo sections
        self.stdout.write(" - Assigning Class Teachers and Subject Teachers across sections...")
        all_teachers = list(StaffMember.objects.filter(
            position__category=PositionCategory.TEACHING,
            status=StaffStatus.ACTIVE
        ).prefetch_related('shifts', 'specialisations'))

        morning_teachers = [t for t in all_teachers if morning_shift in t.shifts.all()]
        afternoon_teachers = [t for t in all_teachers if afternoon_shift in t.shifts.all()]

        m_idx = 0
        a_idx = 0
        assigned_ct = 0
        assigned_st = 0

        for sec in sections:
            # Class teacher assignment
            if not ClassTeacherAssignment.objects.filter(section=sec, is_active=True).exists():
                chosen_t = None
                if sec.shift == morning_shift and morning_teachers:
                    for offset in range(len(morning_teachers)):
                        candidate = morning_teachers[(m_idx + offset) % len(morning_teachers)]
                        if not ClassTeacherAssignment.objects.filter(staff=candidate, is_active=True, section__shift=morning_shift).exists():
                            chosen_t = candidate
                            m_idx = (m_idx + offset + 1) % len(morning_teachers)
                            break
                elif sec.shift == afternoon_shift and afternoon_teachers:
                    for offset in range(len(afternoon_teachers)):
                        candidate = afternoon_teachers[(a_idx + offset) % len(afternoon_teachers)]
                        if not ClassTeacherAssignment.objects.filter(staff=candidate, is_active=True, section__shift=afternoon_shift).exists():
                            chosen_t = candidate
                            a_idx = (a_idx + offset + 1) % len(afternoon_teachers)
                            break

                if chosen_t:
                    assign_class_teacher(sec, chosen_t, actor=admin_user, start_date=current_year.start_date)
                    assigned_ct += 1

            # Subject teacher assignments for grade level subjects
            gl_subjects = Subject.objects.filter(grade_levels__grade_level=sec.grade_level, is_active=True)
            eligible_pool = morning_teachers if sec.shift == morning_shift else afternoon_teachers
            for subj in gl_subjects:
                if not SubjectTeacherAssignment.objects.filter(section=sec, subject=subj, is_active=True).exists():
                    subj_teachers = [t for t in eligible_pool if subj in t.specialisations.all()]
                    pool = subj_teachers if subj_teachers else eligible_pool
                    if pool:
                        t = pool[assigned_st % len(pool)]
                        assign_subject_teacher(sec, subj, t, actor=admin_user, start_date=current_year.start_date)
                        assigned_st += 1

        total_staff = StaffMember.objects.filter(is_archived=False).count()
        total_teachers = StaffMember.objects.filter(position__category=PositionCategory.TEACHING, is_archived=False).count()
        total_logins = StaffMember.objects.filter(user__isnull=False, is_archived=False).count()
        active_ct = ClassTeacherAssignment.objects.filter(is_active=True).count()
        active_st = SubjectTeacherAssignment.objects.filter(is_active=True).count()

        self.stdout.write(self.style.SUCCESS(
            f"\nStaff demo seeding completed successfully!\n"
            f" - Total Staff: {total_staff} (Teaching: {total_teachers})\n"
            f" - User Logins Linked: {total_logins}\n"
            f" - Active Class Teacher Assignments: {active_ct}\n"
            f" - Active Subject Teacher Assignments: {active_st}"
        ))


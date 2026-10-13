import datetime
import random
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import models, transaction
from django.utils import timezone

from apps.accounts.models import User, Role
from apps.accounts.permissions import RoleCode
from apps.academics.models import AcademicYear, GradeLevel, Section, Shift, Subject
from apps.staff.models import StaffMember, Position, StaffCategory, ClassTeacherAssignment, SubjectTeacherAssignment
from apps.students.models import Student, Enrollment, EnrollmentStatus, StudentStatus
from apps.attendance.models import AttendanceSession, AttendanceRecord, AttendanceStatus, SessionStatus
from apps.timetable.models import TeachingDay
from apps.attendance.services import compute_session_counts


FIRST_NAMES_MALE = [
    "Abdi", "Ahmed", "Ali", "Farah", "Hassan", "Hussein", "Ismail", "Jama", "Khalif",
    "Mohamed", "Mustaf", "Omar", "Osman", "Rashid", "Said", "Yasin", "Zakaria"
]
FIRST_NAMES_FEMALE = [
    "Amina", "Asli", "Barni", "Deqa", "Fadumo", "Halima", "Hodan", "Idil", "Leyla",
    "Mariam", "Muna", "Nasra", "Nimco", "Sahra", "Ubax", "Warsan", "Zahra"
]
LAST_NAMES = [
    "Abdirahman", "Aden", "Ali", "Bare", "Diriye", "Elmi", "Farah", "Gedi", "Guled",
    "Haji", "Hashi", "Ibrahim", "Jama", "Kahin", "Liban", "Mahamud", "Nur", "Qassim",
    "Roble", "Salah", "Samatar", "Shire", "Warsame", "Yusuf"
]

EXCUSED_REASONS = [
    "Medical appointment with doctor note",
    "Fever and malaria symptoms, parent informed class teacher",
    "Family emergency reported by father",
    "Dental clinic treatment",
    "Bereavement in immediate family",
]


class Command(BaseCommand):
    help = "Dev-only idempotent command to seed realistic demo data for attendance module."

    def add_arguments(self, parser):
        parser.add_argument(
            '--remove',
            action='store_true',
            help='Delete only demo records (DEMO- prefix, demo academic year, demo staff/students) instead of seeding.',
        )

    def handle(self, *args, **options):
        if not getattr(settings, 'DEBUG', False):
            raise CommandError("seed_demo_data can only be run in development environments where DEBUG=True.")

        if options.get('remove'):
            self.stdout.write(self.style.MIGRATE_HEADING("Removing demo attendance data..."))
            with transaction.atomic():
                demo_years = AcademicYear.objects.filter(name="2026-2027 Demo")
                # 1. Delete AttendanceRecords and AttendanceSessions in demo year
                AttendanceRecord.objects.filter(session__academic_year__in=demo_years).delete()
                sessions_deleted, _ = AttendanceSession.objects.filter(academic_year__in=demo_years).delete()

                # 2. Delete teacher assignments
                ClassTeacherAssignment.objects.filter(academic_year__in=demo_years).delete()
                SubjectTeacherAssignment.objects.filter(section__academic_year__in=demo_years).delete()

                # 3. Delete demo enrollments and students
                Enrollment.objects.filter(academic_year__in=demo_years).delete()
                students_deleted, _ = Student.objects.filter(admission_number__startswith="DEMO-ADM-").delete()

                # 4. Delete demo staff and users
                StaffMember.objects.filter(staff_number__startswith="DEMO-STF-").delete()
                users_deleted, _ = User.objects.filter(phone_number__startswith="+2526190000").delete()

                # 5. Delete demo sections & demo year
                sections_deleted, _ = Section.objects.filter(academic_year__in=demo_years).delete()
                years_deleted, _ = demo_years.delete()

            self.stdout.write(self.style.SUCCESS("[OK] Successfully removed demo records:"))
            self.stdout.write(f"  - Sessions & Records deleted: {sessions_deleted}")
            self.stdout.write(f"  - Students deleted: {students_deleted}")
            self.stdout.write(f"  - Staff/Users deleted: {users_deleted}")
            self.stdout.write(f"  - Academic Years deleted: {years_deleted}")
            return

        self.stdout.write(self.style.MIGRATE_HEADING("Seeding demo data for attendance module..."))

        with transaction.atomic():
            # 1. Academic Year
            year, _ = AcademicYear.objects.get_or_create(
                name="2026-2027 Demo",
                defaults={
                    "start_date": datetime.date(2026, 9, 1),
                    "end_date": datetime.date(2027, 6, 30),
                    "is_active": True,
                    "is_current": False,
                }
            )

            # 2. Shifts
            morning_shift, _ = Shift.objects.get_or_create(
                code="MORN",
                defaults={
                    "name": "Morning Shift",
                    "start_time": datetime.time(7, 30),
                    "end_time": datetime.time(12, 30),
                    "order": 1,
                    "is_active": True,
                }
            )
            afternoon_shift, _ = Shift.objects.get_or_create(
                code="AFTN",
                defaults={
                    "name": "Afternoon Shift",
                    "start_time": datetime.time(13, 0),
                    "end_time": datetime.time(17, 30),
                    "order": 2,
                    "is_active": True,
                }
            )

            # 3. Grade Levels
            g1, _ = GradeLevel.objects.get_or_create(short_code="G1", defaults={"name": "Grade 1", "order": 1})
            g2, _ = GradeLevel.objects.get_or_create(short_code="G2", defaults={"name": "Grade 2", "order": 2})

            # 4. Sections
            sec_1a, _ = Section.objects.get_or_create(
                name="Grade 1A",
                grade_level=g1,
                academic_year=year,
                shift=morning_shift,
                defaults={"capacity": 40}
            )
            sec_1b, _ = Section.objects.get_or_create(
                name="Grade 1B",
                grade_level=g1,
                academic_year=year,
                shift=morning_shift,
                defaults={"capacity": 40}
            )
            sec_2a, _ = Section.objects.get_or_create(
                name="Grade 2A",
                grade_level=g2,
                academic_year=year,
                shift=afternoon_shift,
                defaults={"capacity": 40}
            )

            sections = [sec_1a, sec_1b, sec_2a]

            # 5. Roles & Staff
            teacher_role, _ = Role.objects.get_or_create(code=RoleCode.TEACHER, defaults={"name": "Teacher"})
            admin_role, _ = Role.objects.get_or_create(code=RoleCode.ADMIN, defaults={"name": "Admin"})

            cat_teaching, _ = StaffCategory.objects.get_or_create(code="TEACHING", defaults={"name": "Teaching Staff"})
            pos_teacher, _ = Position.objects.get_or_create(
                title="Class Teacher",
                category=cat_teaching,
                defaults={"default_role_code": RoleCode.TEACHER}
            )

            # Admin taker
            admin_user, _ = User.objects.get_or_create(
                phone_number="+252619000001",
                defaults={
                    "first_name": "Demo",
                    "last_name": "Admin",
                    "is_staff": True,
                    "is_superuser": True,
                }
            )
            admin_user.set_password("DemoPassword123!")
            admin_user.roles.add(admin_role)
            admin_user.save()

            # Class Teachers for each section
            teachers = []
            for i, sec in enumerate(sections, start=1):
                t_user, _ = User.objects.get_or_create(
                    phone_number=f"+25261900001{i}",
                    defaults={
                        "first_name": f"Teacher{i}",
                        "last_name": f"Somali{i}",
                    }
                )
                t_user.set_password("DemoPassword123!")
                t_user.roles.add(teacher_role)
                t_user.save()

                staff, _ = StaffMember.objects.get_or_create(
                    staff_number=f"DEMO-STF-00{i}",
                    defaults={
                        "user": t_user,
                        "first_name": t_user.first_name,
                        "last_name": t_user.last_name,
                        "gender": "MALE" if i % 2 == 1 else "FEMALE",
                        "phone_number": t_user.phone_number,
                        "hire_date": datetime.date(2025, 9, 1),
                        "position": pos_teacher,
                    }
                )
                teachers.append((sec, t_user, staff))

                # Assign as Class Teacher
                cta, _ = ClassTeacherAssignment.objects.get_or_create(
                    section=sec,
                    staff=staff,
                    defaults={
                        "academic_year": year,
                        "shift": sec.shift,
                        "start_date": datetime.date(2026, 9, 1),
                        "is_active": True,
                        "created_by": admin_user,
                    }
                )

            # 6. Subjects and Subject Teacher
            sub_math, _ = Subject.objects.get_or_create(code="MATH", defaults={"name": "Mathematics"})
            sub_som, _ = Subject.objects.get_or_create(code="SOM", defaults={"name": "Somali Language"})

            for sec, t_user, staff in teachers:
                SubjectTeacherAssignment.objects.get_or_create(
                    section=sec,
                    subject=sub_math,
                    defaults={
                        "staff": staff,
                        "start_date": datetime.date(2026, 9, 1),
                        "is_active": True,
                        "created_by": admin_user,
                    }
                )

            # 7. Students (35 per section = 105 students total)
            rng = random.Random(42)  # Deterministic seed for idempotence
            total_students_created = 0
            student_num = 100

            section_students = {sec: [] for sec in sections}

            for sec in sections:
                for idx in range(35):
                    student_num += 1
                    gender = "MALE" if idx % 2 == 0 else "FEMALE"
                    f_name = FIRST_NAMES_MALE[(idx + student_num) % len(FIRST_NAMES_MALE)] if gender == "MALE" else FIRST_NAMES_FEMALE[(idx + student_num) % len(FIRST_NAMES_FEMALE)]
                    l_name = LAST_NAMES[(idx * 3 + student_num) % len(LAST_NAMES)]
                    adm_no = f"DEMO-ADM-{student_num:04d}"

                    dob_year = 2019 if sec.grade_level == g1 else 2018
                    dob = datetime.date(dob_year, (idx % 12) + 1, (idx % 27) + 1)

                    student, created = Student.objects.get_or_create(
                        admission_number=adm_no,
                        defaults={
                            "first_name": f_name,
                            "last_name": l_name,
                            "date_of_birth": dob,
                            "gender": gender,
                            "status": StudentStatus.ACTIVE,
                        }
                    )
                    if created:
                        total_students_created += 1

                    # Enrollment
                    enr, _ = Enrollment.objects.get_or_create(
                        student=student,
                        section=sec,
                        academic_year=year,
                        defaults={
                            "start_date": datetime.date(2026, 9, 1),
                            "status": EnrollmentStatus.ENROLLED,
                        }
                    )
                    section_students[sec].append((student, enr))

            # 8. Special lifecycle cases:
            # - One withdrawn student in Section 1A on 2026-09-20 (effective_date = 2026-09-20, end_date = 2026-09-19)
            withdrawn_student, withdrawn_enr = section_students[sec_1a][10]
            withdrawn_enr.end_date = datetime.date(2026, 9, 19)
            withdrawn_enr.status = EnrollmentStatus.WITHDRAWN
            withdrawn_enr.save()
            withdrawn_student.status = StudentStatus.WITHDRAWN
            withdrawn_student.save()

            # - One transferred student: from Section 1A to Section 1B on 2026-09-21
            #   (old enrollment end_date = 2026-09-20; new enrollment start_date = 2026-09-21)
            trans_student, trans_enr_old = section_students[sec_1a][11]
            trans_enr_old.end_date = datetime.date(2026, 9, 20)
            trans_enr_old.status = EnrollmentStatus.COMPLETED
            trans_enr_old.save()

            trans_enr_new, _ = Enrollment.objects.get_or_create(
                student=trans_student,
                section=sec_1b,
                academic_year=year,
                defaults={
                    "start_date": datetime.date(2026, 9, 21),
                    "status": EnrollmentStatus.ENROLLED,
                }
            )

            # 9. Realistic Attendance for several weeks (2026-09-01 to 2026-09-25)
            # Teaching weekdays only:
            teaching_weekdays = set(TeachingDay.objects.filter(is_teaching=True).values_list('weekday', flat=True))
            if not teaching_weekdays:
                teaching_weekdays = {0, 1, 2, 3, 4}  # Mon-Fri fallback

            curr_date = datetime.date(2026, 9, 1)
            end_date = datetime.date(2026, 9, 25)
            attendance_dates = []

            while curr_date <= end_date:
                if curr_date.weekday() in teaching_weekdays:
                    attendance_dates.append(curr_date)
                curr_date += datetime.timedelta(days=1)

            total_sessions = 0
            total_records = 0

            for sec, t_user, staff in teachers:
                for att_date in attendance_dates:
                    # Roster on this date
                    active_enrollments = Enrollment.objects.filter(
                        section=sec,
                        start_date__lte=att_date
                    ).filter(
                        models.Q(end_date__isnull=True) | models.Q(end_date__gte=att_date)
                    ).select_related('student')

                    session, _ = AttendanceSession.objects.get_or_create(
                        section=sec,
                        date=att_date,
                        defaults={
                            "shift": sec.shift,
                            "academic_year": year,
                            "status": SessionStatus.SUBMITTED,
                            "opened_by": t_user,
                            "submitted_by": t_user,
                            "submitted_at": timezone.make_aware(datetime.datetime.combine(att_date, datetime.time(8, 30))),
                            "roster_count": active_enrollments.count(),
                            "version": 2,
                        }
                    )
                    total_sessions += 1

                    records_to_create = []
                    existing_student_ids = set(AttendanceRecord.objects.filter(session=session).values_list('student_id', flat=True))

                    for enr_obj in active_enrollments:
                        stu = enr_obj.student
                        if stu.id in existing_student_ids:
                            continue

                        roll = rng.random()
                        if roll < 0.88:
                            st = AttendanceStatus.PRESENT
                            note = ""
                            arr_time = None
                        elif roll < 0.94:
                            st = AttendanceStatus.LATE
                            note = ""
                            if sec.shift == morning_shift:
                                arr_time = datetime.time(8, rng.randint(0, 20))
                            else:
                                arr_time = datetime.time(13, rng.randint(15, 35))
                        elif roll < 0.98:
                            st = AttendanceStatus.ABSENT
                            note = ""
                            arr_time = None
                        else:
                            st = AttendanceStatus.EXCUSED
                            note = rng.choice(EXCUSED_REASONS)
                            arr_time = None

                        records_to_create.append(
                            AttendanceRecord(
                                session=session,
                                student=stu,
                                status=st,
                                note=note,
                                arrival_time=arr_time,
                                marked_by=t_user,
                                marked_at=timezone.make_aware(datetime.datetime.combine(att_date, datetime.time(8, 0))),
                            )
                        )

                    if records_to_create:
                        AttendanceRecord.objects.bulk_create(records_to_create)
                        total_records += len(records_to_create)

                    # Recompute session counts
                    counts = compute_session_counts(session)
                    for k, v in counts.items():
                        setattr(session, k, v)
                    session.roster_count = active_enrollments.count()
                    session.status = SessionStatus.SUBMITTED
                    session.save()

        total_sessions = AttendanceSession.objects.filter(academic_year=year).count()
        total_records = AttendanceRecord.objects.filter(session__academic_year=year).count()
        present_cnt = AttendanceRecord.objects.filter(session__academic_year=year, status=AttendanceStatus.PRESENT).count()
        late_cnt = AttendanceRecord.objects.filter(session__academic_year=year, status=AttendanceStatus.LATE).count()
        absent_cnt = AttendanceRecord.objects.filter(session__academic_year=year, status=AttendanceStatus.ABSENT).count()
        excused_cnt = AttendanceRecord.objects.filter(session__academic_year=year, status=AttendanceStatus.EXCUSED).count()

        self.stdout.write(self.style.SUCCESS("[OK] Successfully seeded demo data:"))
        self.stdout.write(f"  - Academic Year: {year.name} ({year.start_date} to {year.end_date})")
        self.stdout.write(f"  - Shifts: {morning_shift.name} ({morning_shift.code}), {afternoon_shift.name} ({afternoon_shift.code})")
        self.stdout.write(f"  - Sections: {', '.join(s.name for s in sections)} (~35 students each)")
        self.stdout.write(f"  - Class Teachers: {len(teachers)} assigned")
        self.stdout.write(f"  - Special Lifecycle: 1 Withdrawn ({withdrawn_student.admission_number} on 2026-09-20), 1 Transferred ({trans_student.admission_number} from 1A to 1B on 2026-09-21)")
        self.stdout.write(f"  - Attendance History: {len(attendance_dates)} teaching days ({attendance_dates[0]} to {attendance_dates[-1]})")
        self.stdout.write(f"  - Total Sessions: {total_sessions}, Total Records: {total_records}")
        self.stdout.write(f"    * Present: {present_cnt}, Late: {late_cnt}, Absent: {absent_cnt}, Excused: {excused_cnt}")

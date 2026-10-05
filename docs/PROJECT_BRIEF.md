# PROJECT BRIEF: School Management System

- **Project Name**: School Management System (`SCHOOL_NAME`, default "School Management System")
- **Document Version**: 1.8
- **Last Updated**: 2026-10-05
- **Current Phase**: Phase 0 Done, Phase 1 Done, Phase 2 in Progress (Stage 1 Done: Shifts, Staff, Teacher Assignments & Teacher Student-Scoping; Stage 2 Done: Timetable & Periods; Stage 3 Done: Daily Student Attendance)

---

## 1. HOW TO USE THIS DOCUMENT

This document is the persistent memory and single source of truth for the project. Every future session and development phase prompt begins with the instruction: *"Read docs/PROJECT_BRIEF.md first"*.

### Mandatory Rules for AI Agents & Developers:
1. **Read Completely Before Planning**: Review this document entirely before producing any implementation plan or executing tasks.
2. **Implementation Plan First**: Produce a detailed implementation plan and wait for explicit user review and approval before writing code.
3. **Strict Scope Control**: Never exceed the scope of the currently active phase. Do not build features designated for future phases.
4. **Decision Log Authority**: Never contradict decisions recorded in the **Decision Log** without explicit user permission.
5. **Zero Speculation**: Record ONLY what is explicitly stated in this document. Never invent quantitative metrics, fee structures, curriculum details, or third-party integrations. Anything unconfirmed must be placed in **Open Questions** marked as `TBD`.
6. **No Secret Leaks**: Never commit real credentials, secret keys, API tokens, or personal identifiers into this file or repository.
7. **Explicit Python Interpreter**: For EVERY Python, pip, and pytest command, use the explicit interpreter `.\.venv\Scripts\python.exe` (e.g. `.\.venv\Scripts\python.exe -m pytest`). Never use bare `python`, `pip`, or `pytest`.

---

## 2. PROJECT SUMMARY

- **Target Organization**: ONE large primary school (capacity 1,000–3,000 students).
- **Architecture Scope**: Single-school system only (No multi-tenancy).
- **Language & Interface**: English-only interface.
- **Timezone**: `Africa/Mogadishu`.
- **Class Size Target**: 35 students per section.
- **Quality & Performance**: Premium, modern visual design system; reliable, scale-ready architecture under concurrent loads.

---

## 3. TECHNOLOGY STACK AND ARCHITECTURE PRINCIPLES

### Technology Stack Table

| Layer | Technology | Specification / Strategy |
| :--- | :--- | :--- |
| **Language** | Python 3.12 | Modern syntax, strict typing standards |
| **Backend Framework** | Django 5.1 | Web core framework, ORM |
| **Database** | PostgreSQL 16 | Relational data persistence, containerized |
| **Caching / Broker** | Redis 7 | Session storage, response caching, Celery message broker |
| **Async Tasks** | Celery 5.x | Asynchronous background worker process |
| **Frontend Reactive** | HTMX 2.x + Alpine.js 3.x | **100% Offline**: Vendored in `static/js/vendor/` (No CDN dependencies) |
| **Styling & CSS** | Tailwind CSS v3 | Standalone Tailwind CLI build outputting `static/css/styles.css` |
| **Containerization** | Docker Compose | Services: `web`, `db`, `redis`, `celery_worker`. Non-root container execution (`appuser` UID 1000) |
| **Testing** | pytest + pytest-django | Automated test suite in `tests/` |

### Architecture Principles:
1. **Service Layer Pattern**: Business logic lives strictly in domain service modules (`apps/<domain>/services.py`), never inside views or controllers. This enables future REST/GraphQL API additions without rewriting core logic.
2. **Domain-Driven App Structure**: Applications are isolated by domain inside the `apps/` directory (e.g. `apps/accounts`, `apps/core`).
3. **Environment-Driven Configuration**: Settings are split into `config/settings/base.py`, `dev.py`, and `prod.py` using `.env` environment variables.
4. **Pinned Dependencies**: Managed via pinned version files: `requirements/base.txt` for production and `requirements/dev.txt` for local development and testing.

---

## 4. USERS, ROLES AND ACCESS

### System Roles
- **System Administrator (`ADMIN`)**: Full system access, audit logs, and configuration.
- **Head Teacher (`HEAD_TEACHER`)**: Academic oversight, staff management, and school reports.
- **Teacher (`TEACHER`)**: Class rosters, attendance, student grading, and progress tracking.
- **Accountant (`ACCOUNTANT`)**: Fee structures, invoicing, payments, receipts, and financial reporting.
- **Registrar (`REGISTRAR`)**: Admissions, student profiles, guardian links, and enrollments.
- **Parent / Guardian (`PARENT`)**: View child records, attendance, report cards, and fee invoices.

### Access Control Rules:
1. **Multi-Role Support**: A user can hold one or more roles simultaneously (e.g., a Teacher who is also a Parent).
2. **User Identifiers**: `phone_number` is required and unique. `email` is optional and unique. Login accepts either email or phone number.
3. **No Public Registration**: Self-signup endpoints do not exist (returns HTTP 404). Accounts are created exclusively by Admin or Registrar staff.
4. **First-Login Password Reset**: Staff-created accounts carry `must_change_password=True`, enforcing a mandatory password change on first login.
5. **Centralized Role Permissions**: Role permissions are defined in a single mapping file (`apps/accounts/permissions.py`) and reused across views, mixins, decorators, and template tags.
6. **Principle of Least Privilege**: Enforced at all levels (e.g. teachers only view their assigned classes; parents only view their linked children).

---

## 5. SECURITY AND AUDIT REQUIREMENTS

- **Brute-Force Protection**: Enforced via `django-axes` (5 failed login attempt limit, 15-minute cooldown period).
- **Data Change Auditing**: Integrated `django-simple-history` on core models to record historical changes and acting users.
- **Security Event Audit (`AuthEvent`)**: Dedicated model capturing `LOGIN_SUCCESS`, `LOGIN_FAILURE`, `LOGOUT`, `PASSWORD_CHANGE`, and `PERMISSION_DENIED` events with user ID, IP address, user agent, and timestamp.
- **Database Append-Only Audit Triggers**: PostgreSQL `BEFORE UPDATE OR DELETE` triggers on `core_auditevent` and `accounts_authevent` preventing row mutation or deletion.
- **Environment Safeguards**: Management command `seed_data` raises `CommandError` if executed when `settings.DEBUG` is `False` or production settings are active.
- **Fail-Fast Production Settings**: `config/settings/prod.py` immediately halts server startup if `SECRET_KEY` or `ALLOWED_HOSTS` are missing or default.
- **Network Isolation**: Published container ports are bound to loopback (127.0.0.1) only (PostgreSQL `127.0.0.1:5432:5432`, Web `127.0.0.1:8000:8000`); Redis and Celery publish no ports and remain accessible only within the internal Docker Compose network.
- **Session Security**: Inactivity session timeout after 30 minutes with session update write throttling (max 1 write per minute); standard security headers (`X-Frame-Options`, `X-Content-Type-Options`, `CSRF`).

---

## 6. MODULES

| Module | Summary | Target Phase | Status |
| :--- | :--- | :--- | :--- |
| **1. Core** | Base models, modular settings, custom User model, multi-role RBAC, security audit logging, HTMX layout system. | Phase 0 | **Done** |
| **2. Academic Structure** | Academic years, terms, grades/classes, sections, shifts, and subjects setup. | Phase 1/2 | **Done (Phase 1 Stages 1–2 & Shifts Complete)** |
| **3. Students** | Student admissions, profiles, guardian linkages, documents, and yearly promotion engine. | Phase 1 | **Done (Stages 3–5 Complete)** |
| **4. Staff** | Staff directories, positions, teacher profiles, class/subject teacher assignments, scoping. | Phase 2 | **Done (Stage 1 Complete)** |
| **5. Timetable & Attendance** | Class timetables, daily attendance recording for students and staff. | Phase 2 | Stage 2–4 Planned |
| **6. Exams & Grades** | Exam schedules, assessment entries, grade calculations, and report card generation. | Phase 3 | Not Started |
| **7. Fees & Finance** | Fee structures, invoicing, payment recording, receipts, arrears, and discounts/scholarships. | Phase 4 | Not Started |
| **8. Parent Portal & Comms** | Parent dashboard, student reports view, invoice status, announcements, and SMS notifications. | Phase 5 | Not Started |
| **9. Dashboards & Reports** | Executive management overviews, attendance metrics, financial summaries, and data exports. | Phase 6 | Not Started |
| **10. Security & Operations** | Automated backup routines, production hardening, stress testing, deployment scripts. | Phase 6 | Not Started |

---

## 7. PHASE ROADMAP

### Phase Execution Table

| Phase | Scope | Status |
| :--- | :--- | :--- |
| **Phase 0** | Foundation: Project structure, auth, multi-role RBAC, design system, tests, seed command | **Done** |
| **Phase 1** | Academic structure, Student management, Documents & Storage, Yearly Promotion Engine (Stages 1–5 Complete) | **Done** |
| **Phase 2** | Staff, Timetable, and Attendance: Stage 1 (Staff & Assignments - Done); Stage 2 (Timetable); Stage 3 (Student Attendance by Class Teacher); Stage 4 (Staff Attendance & Phase 2 Closure) | **In Progress** |
| **Phase 3** | Exams, Grading system, Report cards generation | Not Started |
| **Phase 4** | Fee management, Financial invoicing, Payments & Receipts | Not Started |
| **Phase 5** | Parent Portal access, Announcements, SMS notification channels | Not Started |
| **Phase 6** | Executive Dashboards, System Hardening, Load Testing, Production Deployment | Not Started |

### Phase 2 Detailed Stages Breakdown
- **Stage 1: Shifts, Staff, Teacher Assignments & Teacher Student-Scoping** (`Done`): Configurable shifts (Morning/Afternoon), non-null shift on sections, complete staff model covering teaching, administrative and support staff, atomic staff number sequence (`STF-{year}-{seq:04d}`), audited staff lifecycle with cascade on `LEFT`, safe login creation with single-show temporary passwords, class and subject teacher assignments with primary-school bulk helper, copy assignments workflow, teacher student scoping in `students_visible_to` with multi-role union, field allowlists with `has_medical_alert`, IDOR protection, role-restricted UI with HTMX, staff CSV export, and demo seed `--staff-demo`.
- **Stage 2: Timetable and Periods** (`Done`): Dual-shift timetable architecture, PostgreSQL GiST exclusion constraints (`exclude_section_time_overlap`, `exclude_teacher_time_overlap`), immutable `timerange` function, deterministic row locking order (`section_id`, `staff_id`), cross-app registries in `apps/staff` and `apps/academics`, master setup checklist, periods generator, weekly loads, section master grids with live HTMX placement modal, conflict analysis, and completeness tracking, teacher schedules with East Africa Time (`Africa/Mogadishu`) today schedule, two-phase copy timetable from previous year, formula-injection-sanitized CSV exports, and `--timetable-demo` seed.
- **Stage 3: Student Attendance (Daily by Class Teacher)** (`Planned`): Daily student attendance taken once per day by the section's active class teacher, present/absent/late/excused statuses, automated absence alerts.
- **Stage 4: Staff Attendance & Phase 2 Closure** (`Planned`): Staff check-in/attendance logging, shift-based attendance reports, Phase 2 consolidation and hardening.

### Definition of Done (Required for Every Phase):
- [ ] Implementation plan submitted and explicitly approved by the user.
- [ ] Business logic implemented in domain service modules (`services.py`), not views.
- [ ] Database migrations generated and verified cleanly.
- [ ] Automated tests written and passing in `pytest`.
- [ ] Role-based permissions enforced on all endpoints and UI elements.
- [ ] UI rendered with Tailwind/HTMX/Alpine design system and verified responsive on mobile screens.
- [ ] `README.md` and documentation updated.
- [ ] `PROJECT_BRIEF.md` updated (roadmap, decision log, changelog).
- [ ] Code committed cleanly to Git repository.

---

## 8. PAYMENTS POLICY

1. **Accepted Payment Channels**: EVC Plus, Zaad, e-Dahab, Bank Transfer, and Manual Cash payments recorded by Accountants.
2. **Provider-Agnostic Interface**: The architecture must define a provider-agnostic payment gateway abstraction before any integration.
3. **Manual Recording First**: Phase 4 begins with manual payment recording (requiring transaction reference numbers, receipt generation, and manual reconciliation).
4. **Direct API Integration TBD**: Automated API integrations with mobile-money providers are optional future enhancements and currently marked as `TBD`.
5. **Auditability**: Every payment transaction must produce an immutable receipt record and an audit entry.

---

## 9. UI/UX PRINCIPLES

- **Visual Aesthetics**: Modern, polished dark/light glassmorphic tokens, deep slate background (`#0f172a`), indigo primary accents (`#4f46e5`), clear typographic hierarchy (Inter font stack).
- **Mobile-First Responsive Design**: Parents and teachers will access the system from smartphones; all components, sidebars, forms, and tables must be fully responsive.
- **Component Library**: Reusable UI partials including buttons, input fields, badges, modals, empty states, loading states, and dynamic HTMX data tables with live search, column sorting, and pagination.
- **Accessibility & Feedback**: Toast notifications, explicit loading spinners during HTMX swaps, clear form field validation error messages.

---

## 10. ENGINEERING CONVENTIONS

1. **Naming Conventions**: Python snake_case for functions/variables, PascalCase for classes/models, kebab-case for URL paths and HTML elements.
2. **Directory Structure**:
   - `apps/<domain>/`: Domain models, services, views, mixins, forms, URLs, and admin.
   - `templates/`: HTML templates organized into `layouts/`, `components/`, and `<domain>/`.
   - `static/`: Compiled `css/styles.css`, `js/app.js`, and `js/vendor/` (HTMX & Alpine).
   - `tests/`: Automated pytest files (`test_auth.py`, `test_permissions.py`, `conftest.py`).
3. **Migration Rules**: Never edit or alter an already applied migration file; create new migration files for schema updates.
4. **Git Hygiene**: Small, focused commits with clear descriptive commit messages; never commit secrets, `.env` files, or binary database dumps.

---

## 11. OPEN QUESTIONS (TBD - Do Not Assume)

| Question | Needed Before | Status / Answer |
| :--- | :--- | :--- |
| **Grading System & Assessment Scheme** | Phase 3 | `TBD` (Awaiting school specification) |
| **Fee Structure, Currencies & Payment Schedule**| Phase 4 | `TBD` (Awaiting finance specification) |
| **SMS Gateway Provider & Message Templates** | Phase 5 | `TBD` (Awaiting provider choice) |
| **Report Card Layout & Required Signature Fields**| Phase 3 | `TBD` (Awaiting template layout) |
| **Mobile Money Provider Direct API Details** | Phase 4 | `TBD` (Awaiting API documentation) |

---

## 12. DECISION LOG

| Date | Decision | Rationale |
| :--- | :--- | :--- |
| **2026-10-01** | Django Templates + HTMX + Alpine + Tailwind instead of SPA | Single cohesive codebase, faster development cycle, reduced complexity. |
| **2026-10-01** | Single school deployment, non-multi-tenant | Matches exact user requirement for one primary school; eliminates multi-tenant overhead. |
| **2026-10-01** | English-only user interface | Specified requirement for the initial deployment. |
| **2026-10-01** | Login by phone number OR email address | Many parents and staff prefer phone number login over email. |
| **2026-10-01** | Multi-role user support (`ManyToMany`) | A single individual can hold multiple roles (e.g. Teacher who is also a Parent). |
| **2026-10-01** | 100% Offline Static Assets (No CDN) | Ensures high availability and production reliability without external CDN failure risks. |
| **2026-10-01** | Manual payment recording first | Prevents dependency lock-in to specific mobile-money APIs during initial finance rollout. |
| **2026-10-01** | No public self-registration | All user accounts must be created by authorized staff to prevent unauthorized access. |
| **2026-10-01** | Grade levels set to KG1, KG2, KG3, then Grade 1 to Grade 8; 35 student section target | Defined academic grade level sequence. Standard class size is 35 per section; sections count is configurable data. |
| **2026-10-01** | No legacy student data import | New school deployment with zero legacy data; bulk import is out of scope. |
| **2026-10-02** | System Hardening & PostgreSQL Enforcement | Removed SQLite fallbacks, enforced environment variable startup guards, added session autouse fixture blocking non-PostgreSQL test databases, bound Docker published ports to loopback (127.0.0.1), split AuthEvent from general system AuditEvent (append-only), created formal CapacityOverrideRequest workflow, and validated database draft Admission Wizard persistence. |
| **2026-10-02** | Private Media Storage & Stage 4 Security | Implemented PrivateFileSystemStorage rooted outside static/media routes throwing NotImplementedError on .url() calls, enforced libmagic content detection, Pillow EXIF/GPS metadata stripping, active-content PDF scanning, per-student document caps, role-based download/upload/archive access control, and orphan file cleanup CLI. |
| **2026-10-02** | Capacity Override Approval Roles | Section capacity override requests can be requested by Registrar or Admin, but approved/rejected strictly by Admin or Head Teacher only. Requester cannot self-approve. |
| **2026-10-02** | Applicant Seat Allocation Rule | Applicant students hold no seat in any section; enrollment occurs only upon admission confirmation or override approval. |
| **2026-10-02** | Student Document & Photo Scoping Rules | Student documents are readable by Admin, Registrar, and Head Teacher, and writable strictly by Admin and Registrar. Student photo access follows `students_visible_to` scoping rules for all user roles. |
| **2026-10-02** | Configurable School Name Default | System branding defaults to `SCHOOL_NAME` read from environment, defaulting to "School Management System" instead of hardcoded vendor name. |
| **2026-10-02** | Platform-Conditional Magic Dependency | Pinned `python-magic` on POSIX/Linux (`sys_platform != "win32"`) and `python-magic-bin` on Windows (`sys_platform == "win32"`), with `libmagic1` system package installed in Docker runtime image. |
| **2026-10-02** | Accountant Student Visibility Scoping | Accountant role sees basic identity and guardian contact information for all students with status != `APPLICANT` (including `SUSPENDED` and `TRANSFERRED` for fee arrears tracking in Phase 4), with medical alerts, internal notes, national ID numbers, and document access strictly blocked. |
| **2026-10-02** | Standardized Virtual Environment (`.venv`) | Standardized virtual environment folder convention on `.venv` across all documentation and local run instructions. |
| **2026-10-03** | Named Docker Volume for Private Media (`private_data`) | Declared named volume `private_data` mounted at `/app/private_media` for `web` service (overriding the `.:/app` bind mount) to isolate uploaded student media files in Docker-managed storage with directory created and permissions set to `appuser` before container user drop. |
| **2026-10-03** | Container-versus-Host Network Environment Configuration | Set `REDIS_URL=redis://redis:6379/0`, `CELERY_BROKER_URL=redis://redis:6379/0`, and `POSTGRES_HOST=db` explicitly in `docker-compose.yml` service environment blocks so host-side `.env` files configured for host development (`localhost`) cannot break containerized inter-service networking. |
| **2026-10-04** | Roles for Promotion | Admin and Head Teacher have full draft management, execution, and explicit set-current rights; Admin strictly holds sole rollback rights; Registrar has read-only access to run history and run detail results; Teacher, Accountant, Parent are denied everywhere. |
| **2026-10-04** | No Grade Skipping | Promotion progresses strictly to the next active GradeLevel by order; deactivated grades are skipped; no grade skipping beyond that. |
| **2026-10-04** | Final Grade Graduates by Default | Students in final-level GradeLevel (`is_final_level=True`, Grade 8) default to GRADUATE outcome (transitioning status to GRADUATED with no target enrollment); non-final students cannot graduate; final students cannot promote. |
| **2026-10-04** | Repeaters Stay in the Same Grade | REPEAT retains students in the same GradeLevel for the target academic year, proposing an active section in that grade. |
| **2026-10-04** | Promotion Never Overrides Capacity | Section capacity overrides are strictly forbidden during promotion; overflow students are flagged; execution refuses while any section is over capacity or grade lacks sections. |
| **2026-10-04** | The Target Year is Not Made Current Automatically | Promotion execution leaves the current academic year unchanged; an explicit, separate action on the run detail page lets Admin or Head Teacher switch the target year to current via `set_current_academic_year`. |
| **2026-10-04** | Rollback Rules | Rollback is Admin-only, requires a reason, applies strictly to the most recent non-rolled-back run, and is blocked if registered blockers report downstream records or if any student's status or enrollment has mutated since execution. Re-promotion of the year pair is allowed afterwards. |
| **2026-10-04** | CANCELLED Enrollment Status | Added `EnrollmentStatus.CANCELLED` to choices; cancelled enrollments hold zero capacity seats, are ignored by one-active-enrollment uniqueness constraints, and are hidden by default in UI with a toggle. |
| **2026-10-04** | Two Shifts | The school operates across two distinct daily shifts (Morning and Afternoon), configured as `MORNING` and `AFTERNOON` in `apps/academics/models.py`. Every section requires a non-null shift foreign key (enforced in forms, rosters, and cloning). |
| **2026-10-04** | All Staff Included | The staff module covers all school staff across Teaching, Administrative, and Support categories (security guards, cleaners, drivers). |
| **2026-10-04** | Attendance Once Daily by the Class Teacher | Daily student attendance in Stage 3 will be taken once per day by the section's assigned Class Teacher. |
| **2026-10-04** | One Class Teacher per Section | Each active section has at most one active Class Teacher at any time, enforced by database partial unique index. |
| **2026-10-04** | Class Teacher Limited to One Section per Shift | A teacher may be the active class teacher of at most one section per shift, allowing staff who work both shifts to hold one morning section and one afternoon section. |
| **2026-10-04** | Teachers See Only Their Assigned Sections of Current Year | Teachers are scoped in `students_visible_to` strictly to students enrolled in sections of the current academic year where the teacher holds an active class or subject teacher assignment. Teachers with no assignments, no staff link, or non-active status see nobody. |
| **2026-10-04** | Teachers See Medical-Alert Flag but No Medical Text | Teacher student scoping exposes a boolean `has_medical_alert` flag for classroom duty-of-care while strictly concealing medical notes, texts, national IDs, and documents. |
| **2026-10-04** | Staff National ID Visible to Admin Only and Masked for Head Teacher | Staff National ID numbers are sensitive; fully visible only to System Administrator, masked (last 3 characters only) for Head Teacher, and hidden in Change History. |
| **2026-10-04** | Support Staff Have No Login by Default | Support staff (guards, cleaners, drivers) do not receive login User accounts by default; logins are created intentionally by an Administrator. |
| **2026-10-04** | LEFT Ends Assignments and Deactivates Login | Transitioning staff status to `LEFT` atomically ends all active class and subject teacher assignments, sets `end_date`, and deactivates the linked login account in a single transaction. |
| **2026-10-04** | Shift Times Set by Admin Before Timetable | Shift start and end times remain empty by default and must be configured by an Admin/Head Teacher prior to timetable creation in Stage 2. |
| **2026-10-04** | Staff Number Format | Staff identifiers follow format `STF-{year}-{seq:04d}`, generated atomically with `select_for_update` on `StaffCounter`. |
| **2026-10-04** | Dual-Shift Timetable with GiST Exclusion Constraints | Enforced mathematical clash prevention at the database level using PostgreSQL `BtreeGistExtension` exclusion constraints for both section time overlaps and teacher double-booking across shifts. |
| **2026-10-04** | Immutable TimeRange Function for PostgreSQL Indexing | Created an immutable PostgreSQL function `timerange(time, time, text)` to construct indexable time ranges since native time range operators in PostgreSQL lack default btree_gist support without immutable functions. |
| **2026-10-04** | Deterministic UUID Row Locking Order | Solved database deadlock risks under concurrent entry placement and moves by locking `section` first, then `staff`, in sorted primary key order before placing or validating entries. |
| **2026-10-04** | Cross-App Registry Architecture | Decoupled timetable dependencies from `apps/staff` and `apps/academics` using dynamic listener registries (`register_subject_assignment_listener`, `register_staff_change_blocker`, `register_teacher_today_schedule_provider`, and `_ARCHIVE_BLOCKERS` with `prepend=True`), preserving strict modularity rules. |
| **2026-10-04** | East Africa Time (`Africa/Mogadishu`) for Today Schedules | Configured teacher "Today's Lessons" cards to compute current weekday and active teaching slots strictly in Somali standard time. |
| **2026-10-04** | Two-Phase Copy Timetable | Built an atomic two-phase preview and confirmed copy engine matching sections on `(grade_level, name, shift)` that validates active teacher assignments and skips conflicting or occupied cells. |
| **2026-10-05** | Daily Attendance Taken Once Per Section Per Day | Enforced by database unique constraint on `AttendanceSession(section, date)` and taken by the active class teacher (`ClassTeacherAssignment`). Admin and Head Teacher can take on behalf anytime within the academic year with an audit trail. |
| **2026-10-05** | Four Standard Statuses and Rate Definition | Rate defined as `(PRESENT + LATE) / (PRESENT + LATE + ABSENT + EXCUSED)` over SUBMITTED sessions; unsubmitted or days without sessions return `None`. LATE counts positively in rate. EXCUSED requires mandatory explanatory note. |
| **2026-10-05** | Post-Submission Locking & Append-Only Corrections | Registers lock once submitted. Post-submission changes write an immutable `AttendanceCorrection` record with mandatory reason, protected by PostgreSQL `BEFORE UPDATE OR DELETE` database trigger. |
| **2026-10-05** | Medical Note Privacy via Query-Level Exclusion | Excused absence notes stripped at SQL query level (`.only(...)`) for Registrar, Parents, and Subject Teachers; visible exclusively to the active Class Teacher on date, Admin, and Head Teacher. |
| **2026-10-05** | Attendance Cross-App Blockers | Rollback of promotion runs is blocked if target sections have recorded attendance sessions. Archiving of academic years and sections is blocked if attendance sessions exist; archiving shifts is blocked if active school closures exist. |

---

## 13. CHANGELOG

| Date | Version | Summary of Changes |
| :--- | :--- | :--- |
| **2026-10-01** | `1.0` | Initial creation of project brief covering system scope, technology stack, security rules, module definitions, phase roadmap, decision log, and open questions. |
| **2026-10-01** | `1.1` | Resolved class structure (KG1-KG3, Grade 1-8, 35 target capacity) and confirmed no legacy import required. |
| **2026-10-02** | `1.2` | Completed Part A Hardening (PostgreSQL enforcement, loopback Docker bindings, AuditEvent append-only logging, CapacityOverrideRequest workflow, DB draft admission wizard) and Part B Stage 4 (Private Storage Backend, document/photo validation and security, role-based download/upload/archive views, orphan cleanup tool, test suite). |
| **2026-10-02** | `1.3` | Finalized Stage 4 Closure & Hardening: PostgreSQL append-only triggers on AuditEvent/AuthEvent, phone number E.164 normalization via phonenumbers library with Somali formats, 60 MP image limit & 1024px photo downscaling, private_media git exclusion & safe join path traversal protection, session update throttling, and brief/branding updates. |
| **2026-10-02** | `1.4` | Additional Hardening Fixes G1–G6: Resolved python-magic / libmagic1 Docker dependencies with platform markers, verified db.sqlite3 never committed and removed from working tree, untracked and documented standalone Tailwind CLI build workflow, expanded Accountant student visibility to all non-APPLICANT statuses with strict field privacy protections, cleaned duplicate settings/README sections, standardized on `.venv`, and expanded test suite to 86 tests. |
| **2026-10-04** | `1.5` | Completed Phase 1 Stage 5: Yearly Promotion Engine. Implemented eligibility engine with reason codes, deterministic section proposal with capacity enforcement, PromotionDraft/DraftItem models with SHA-256 state fingerprints, atomic execution service with select_for_update locking and simple_history tracking, ROLLBACK transition family with exact restoration and blocker/conflict detection, 3-step UI with HTMX preview and explicit confirmation modal, CSV injection-safe exports, and ~3,000 student demo seed option. Entire test suite (157 tests) passing. |
| **2026-10-04** | `1.6` | Completed Phase 2 Stage 1: Shifts, Staff, Teacher Assignments & Teacher Student-Scoping. Added Shift model and Section.shift migration, full apps/staff app (models, atomic counters, audited services, read-only Django admin), class/subject teacher assignments with primary-school bulk helper, copy assignments workflow, teacher student-scoping with multi-role union, field allowlists with has_medical_alert, IDOR protection, role-restricted UI with HTMX, staff CSV export, and --staff-demo command. Entire test suite (198 tests) passing. |
| **2026-10-04** | `1.7` | Completed Phase 2 Stage 2: The Timetable. Created apps/timetable with TeachingDay, Period, PeriodKind, SubjectWeeklyLoad, and TimetableEntry models featuring GiST exclusion constraints on section and teacher overlapping ranges across shifts; setup and entry services with deterministic row locking and simple_history tracking; cross-app listener registries in staff and academics; full UI with setup checklist, periods generator, weekly loads, section master grids, live HTMX cell placement modal, print views, teacher schedules in Africa/Mogadishu timezone, teacher workload analysis, formula-injection-safe CSV exports, --timetable-demo seed command, and performance tests for constant query counts. Entire test suite (233 tests) passing. |
| **2026-10-05** | `1.8` | Completed Phase 2 Stage 3: Daily Student Attendance. Created apps/attendance with AttendanceSession, AttendanceRecord, AttendanceCorrection (append-only PostgreSQL trigger), and SchoolClosure models; session management services (open, refresh roster, mark, mark all, submit, correct with mandatory reason); selectors enforcing date validity, closures, and note privacy at the query level; cross-app blockers for promotion rollback and academic archiving; touch-friendly mobile UI with sticky counters and HTMX inline saving; school-wide completion dashboard, teacher today view, section date-range reports, early warning concerns (consecutive absences and low rates), school closures management, student profile lazy tab, formula-injection-safe CSV exports, --attendance-demo seed command, and constant query count performance tests. Entire test suite passing. |


---

## 14. UPDATE PROTOCOL

At the conclusion of every development phase, the acting AI agent or developer MUST:
1. Update the **Phase Roadmap** status for the completed phase (e.g., set to `Done`).
2. Move any answered questions from **Open Questions** into the **Decision Log** with date and rationale.
3. Add any newly agreed architectural decisions to the **Decision Log**.
4. Increment the **Document Version** (e.g., bump to `1.1`).
5. Add a corresponding entry to the **Changelog** table.
6. **Never delete historical entries**: Correct history only by adding a new log entry.


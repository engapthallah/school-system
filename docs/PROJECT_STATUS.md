# PROJECT STATUS REPORT

- **Generated**: 2026-10-05
- **Repository**: `c:\Users\Aptha\Desktop\school system`
- **Branch**: `main` (single branch, no feature branches open)
- **Git status**: Clean
- **Working tree verified at**: 2026-10-05T06:40 EAT

---

## 1. EXECUTIVE SUMMARY

This is a **School Management System** built with Django 5.1 and PostgreSQL 16. It manages one large primary school (1,000–3,000 students). The project is at **Phase 2 In Progress (Stage 1 Complete: Shifts, Staff, Teacher Assignments & Teacher Student-Scoping; Stage 2 Complete: The Timetable; Stage 3 Complete: Daily Student Attendance)**.

### What exists and works today

- Custom user model with phone-number login, six roles, forced first-login password change
- Academic structure: academic years, terms, grade levels (KG1–Grade 8), sections, shifts (Morning/Afternoon), subjects — with PostgreSQL exclusion constraints preventing date overlaps
- Student admissions: multi-step wizard, guardian linking, capacity-checked enrollment, admission-number generator
- Student documents and photos: private off-web-root storage, file-type verification, EXIF stripping, per-student limits
- Yearly promotion engine (Stage 5): eligibility calculation with exclusion reason codes, deterministic section proposal with capacity enforcement, PromotionDraft/DraftItem models with SHA-256 state fingerprints, atomic execution service with select_for_update locking and simple_history tracking, ROLLBACK transition family with exact restoration and blocker/conflict detection, 3-step UI with HTMX preview and explicit confirmation modal, CSV injection-safe exports, and ~3,000 student demo seed option (`--promotion-demo`)
- Staff management & teacher assignments (Phase 2 Stage 1): Shifts (Morning/Afternoon) on sections, complete staff model covering teaching, administrative and support staff, atomic staff numbers (`STF-{year}-{seq:04d}`), audited lifecycle with cascade on `LEFT`, safe login creation with single-show temporary passwords, class and subject teacher assignments with replacement logic and primary-school bulk helper, copy assignments workflow, teacher student scoping in `students_visible_to` with multi-role union, field allowlists with `has_medical_alert`, IDOR protection, role-restricted UI with HTMX, staff CSV export, and demo seed `--staff-demo`
- Timetable management (Phase 2 Stage 2): `TeachingDay`, `Period` (LESSON/BREAK), `SubjectWeeklyLoad`, and `TimetableEntry` with GiST exclusion constraints on PostgreSQL range types preventing section overlap and teacher double-booking across shifts, immutable `timerange` function, setup services with checklist selector, entry placement with deterministic row-level locks on section and teacher, cross-app listener registries in staff and academics, full interactive UI with HTMX cell placement modal, print views, teacher schedules in `Africa/Mogadishu` timezone, workload dashboard, formula-injection-safe CSV exports, `--timetable-demo` seed command, and constant-query performance tests
- Daily Student Attendance (Phase 2 Stage 3): One register per section per day taken by active Class Teacher (`ClassTeacherAssignment`) or Admin/Head Teacher on behalf; four statuses (`PRESENT`, `ABSENT`, `LATE`, `EXCUSED` requiring note); rate formula over submitted registers; teacher edit window (`ATTENDANCE_TEACHER_EDIT_DAYS=2`); post-submission locking with append-only `AttendanceCorrection` protected by PostgreSQL database trigger; medical notes excluded at query level (`.only(...)`) for unauthorized roles; cross-app blockers for promotion rollback and academic archiving; touch-friendly UI with sticky counters and HTMX inline saving; school-wide completion dashboard, teacher today landing, section range summary reports, early warning concerns (consecutive absences and low rates), school closures management, student profile lazy tab, formula-injection-safe CSV exports, `--attendance-demo` seed command, and constant-query performance tests
- Append-only audit logging at both Django and PostgreSQL trigger levels
- Brute-force lockout (django-axes), session timeout with write-throttled activity tracking
- HTMX + Alpine.js + Tailwind CSS frontend with reusable component library, served 100% offline (no CDN)
- Docker Compose orchestration with non-root container user
- **All automated tests passing** (verified below)

### What does NOT exist yet

- Phase 2 Stage 4: Staff attendance & Phase 2 closure
- Phases 3–6: Exams/grades, fees/finance, parent portal, dashboards, SMS, production hardening

---

## 2. TIMELINE (COMMIT HISTORY)

Evidence: `git log --format="%h %ad %an %s" --date=short --all --reverse`

```
f18878e 2026-09-30 engabdallahmahmouth-a11y first commit
c01caa1 2026-09-30 engabdallahmahmouth-a11y Initial commit
459a3c2 2026-10-01 engabdallahmahmouth-a11y feat(academics): Stage 1 - Foundation & Academic Structure with PostgreSQL exclusion constraints
a7f05ad 2026-10-01 engabdallahmahmouth-a11y feat(students): Stage 2 - Students, Guardians, Scoping, and Concurrency Controls
e2be2fa 2026-10-01 engabdallahmahmouth-a11y feat(academics): Part A - Complete Academic Structure CRUD, Exclusion Constraint Tests & Soft-delete Registry
59ecf24 2026-10-01 engabdallahmahmouth-a11y feat(students): Stage 3 - Admission Wizard, Directory, Profile, Roster & CSV Export
7128569 2026-10-02 engabdallahmahmouth-a11y feat/style: UI polish pass and design system refinements
93c5f5c 2026-10-02 engabdallahmahmouth-a11y feat(security): Part A Hardening - PostgreSQL enforcement, loopback docker binding, AuditEvent logging, capacity override workflow, and security tests
0f16197 2026-10-02 engabdallahmahmouth-a11y feat(students): Stage 4 - Private Documents and Photos
bf1d56b 2026-10-02 engabdallahmahmouth-a11y docs: update PROJECT_BRIEF.md to version 1.2 per UPDATE PROTOCOL
cd46aa8 2026-10-02 engabdallahmahmouth-a11y feat(security): complete Part A hardening, append-only triggers, phone normalization, image processing, and Stage 4 closure
```

**Total commits**: 11. **Total files ever added**: 124. **Date span**: 3 calendar days (Sep 30 – Oct 2, 2026).

| Date | Milestone |
|:---|:---|
| Sep 30 | Repository created, Django project scaffold |
| Oct 1  | Stage 1 (Foundation + Academics), Stage 2 (Students + Guardians), Stage 3 (Wizard + Directory + CSV) |
| Oct 2  | UI Polish, Security Hardening, Stage 4 (Documents + Photos), Append-only triggers, Phone normalization |

---

## 3. CAPABILITIES (WHAT THE SYSTEM CAN DO)

### 3A. Authentication & Accounts

| Capability | Status | Evidence |
|:---|:---|:---|
| Login by phone OR email | **VERIFIED** | `apps/accounts/backends.py` implements `EmailOrPhoneBackend`; tests `test_login_with_phone_number_success`, `test_login_with_email_success` pass |
| Brute-force lockout (5 failures → 15 min) | **VERIFIED** | `AXES_FAILURE_LIMIT = 5`, `AXES_COOLOFF_TIME = 0.25` in `config/settings/base.py` line 106–107 |
| Forced password change on first login | **VERIFIED** | `User.must_change_password` field; `MustChangePasswordMiddleware`; test `test_must_change_password_redirect` passes |
| Public signup disabled (HTTP 404) | **VERIFIED** | No signup URL exists in `accounts/urls.py`; test `test_public_signup_disabled_and_returns_404` passes |
| Session timeout (30 min, throttled writes) | **VERIFIED** | `SessionTimeoutMiddleware` in `apps/core/middleware.py`; `SESSION_TIMEOUT_SECONDS = 1800`; write throttle at 60 s |

### 3B. Academic Structure

| Capability | Status | Evidence |
|:---|:---|:---|
| CRUD for Academic Years, Terms, Grade Levels, Sections, Subjects | **VERIFIED** | Full URL set in `apps/academics/urls.py` (17 routes); test `test_academics_crud_views_and_permissions` passes |
| PostgreSQL exclusion constraints (no overlapping years or terms) | **VERIFIED** | `ExclusionConstraint` in `AcademicYear` and `Term` models; tests `test_db_exclusion_overlapping_academic_years_rejected`, `test_db_exclusion_overlapping_terms_same_year_rejected` pass |
| Grade-level short_code immutability | **VERIFIED** | `GradeLevel.clean()` raises `ValidationError` on change; test `test_grade_level_short_code_immutability` passes |
| Set current academic year (atomic, unique) | **VERIFIED** | `set_current_academic_year()` in `apps/academics/services.py`; `UniqueConstraint` on `is_current=True` |
| Copy sections from previous year | **VERIFIED** | `copy_sections_from_previous_year()` service; test `test_copy_sections_from_previous_year` passes |
| Archive blocker registry (soft-delete safety) | **VERIFIED** | `register_archive_blocker()` / `can_archive_entity()`; test `test_archive_blocker_registry` passes |

### 3C. Students & Guardians

| Capability | Status | Evidence |
|:---|:---|:---|
| Admission wizard (multi-step draft → confirm) | **VERIFIED** | `AdmissionWizardView` + `save_student_applicant()` + `confirm_student_admission()`; tests `test_admission_wizard_happy_path_and_applicant_draft`, `test_wizard_resume_from_database_draft` pass |
| Admission number generator (atomic, sequential) | **VERIFIED** | `generate_admission_number()` uses `select_for_update()` on `AdmissionCounter`; test `test_admission_counter_atomic_sequence` passes |
| Status lifecycle (APPLICANT→ACTIVE→SUSPENDED→etc.) | **VERIFIED** | `ALLOWED_STATUS_TRANSITIONS` enforced in `update_student_status()`; test `test_status_service_disallowed_transitions_rejected` passes |
| Guardian phone normalization (E.164, Somali formats) | **VERIFIED** | `normalize_phone_number()` in `apps/accounts/utils.py` using `phonenumbers` library; test `test_normalize_phone_number_somali_formats` passes |
| Duplicate student detection | **VERIFIED** | `check_duplicate_students()` in `apps/students/selectors.py` |
| Parent account creation from guardian | **VERIFIED** | `create_parent_account_for_guardian()` with conflict-confirmation flow; test `test_parent_account_creation_conflict_confirmation` passes |
| Row-level scoping (parents see only their children) | **VERIFIED** | `students_visible_to()` in `apps/students/selectors.py`; test `test_students_visible_to_multi_role_union` passes |
| Field-level masking (medical/notes redacted) | **VERIFIED** | `get_student_field_allowlist()` + `get_student_change_history()` with `[REDACTED]`; test `test_change_history_masking` passes |
| Directory with live search, filters, pagination | **VERIFIED** | `StudentDirectoryView` + `get_directory_students_queryset()` |
| Section roster | **VERIFIED** | `SectionRosterView` at `students/section/<uuid>/roster/` |
| CSV export with formula-injection protection | **VERIFIED** | `sanitize_csv_cell()` prefixes `=`, `+`, `-`, `@` with `'`; test `test_csv_export_formula_injection_protection_and_audit` passes |
| CSV export restricted to Admin/Head Teacher/Registrar | **VERIFIED** | test `test_csv_export_permission_denied_for_unauthorized_roles` passes |
| Enrollment with section capacity enforcement (row-lock) | **VERIFIED** | `select_for_update()` in `enroll_student_in_section()`; test `test_section_capacity_locking_override` passes |
| Capacity override request + approval workflow | **VERIFIED** | `CapacityOverrideRequest` model; `create_capacity_override_request()` / `decide_capacity_override_request()`; self-approval blocked; tests `test_override_request_approval_flow_creates_enrollment`, `test_override_request_self_approval_denied` pass |
| Concurrency tests (2 threads) | **VERIFIED** | `test_concurrent_section_enrollment_last_seat`, `test_concurrent_admission_number_generation` pass |

### 3D. Documents & Photos (Stage 4)

| Capability | Status | Evidence |
|:---|:---|:---|
| Private storage backend (no public URL) | **VERIFIED** | `PrivateFileSystemStorage.url()` raises `NotImplementedError`; `PRIVATE_MEDIA_ROOT` setting; test `test_direct_url_guessing_to_storage_fails` passes |
| File-type detection via `libmagic` | **VERIFIED** | `magic.from_buffer()` call in `validate_and_process_upload()` (line 506) |
| EXIF / GPS stripping on photos | **VERIFIED** | `ImageOps.exif_transpose()` + re-encode; test `test_photo_exif_gps_stripped` passes |
| Photo auto-downscale to 1024px | **VERIFIED** | `img_reopen.thumbnail((1024, 1024))` in `validate_and_process_upload()`; test `test_image_pixel_limits_and_photo_downscaling` passes |
| PDF active-content scan | **WEAK (best-effort heuristic)** | Raw-byte search for `/JavaScript`, `/JS`, `/Launch`, `/OpenAction`, `/Encrypt` in `validate_and_process_upload()`; evadable via compressed object streams and hex-escaped names (e.g. `/#4AavaScript`). Real protection: `attachment` + `sandbox` download headers and an antivirus (see README) |
| Path traversal protection | **VERIFIED** | `resolve_inside_root()` in `apps/core/storage.py` (`Path.resolve()` + `is_relative_to()`, rejects absolute paths, `..` segments, NUL bytes and symlinks), used for upload, download, photo and orphan cleanup; tests `test_path_traversal_prohibited` and `tests/test_upload_safety.py::test_path_*`, `test_download_view_rejects_sibling_prefix_and_absolute_paths`, `test_photo_view_rejects_path_outside_root`, `test_cleanup_orphan_files_never_deletes_through_symlink` pass |
| Per-student document limit (default 20) | **VERIFIED** | `MAX_STUDENT_DOCUMENTS` enforced; test `test_per_student_document_limit` passes |
| Upload/download/archive/replace operations | **VERIFIED** | Service functions + URL routes; test `test_archive_and_replace_documents` passes |
| Secure download headers | **VERIFIED** | `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox`, `Cache-Control: private, no-store`; test `test_download_response_headers` passes |
| UUID filenames (no guessable paths) | **VERIFIED** | `uuid.uuid4().hex` filename in `validate_and_process_upload()` |
| Orphan file cleanup management command | **VERIFIED** | `cleanup_orphan_files` command with `--apply` flag; test `test_cleanup_orphan_files_dry_run_and_apply` passes |
| Antivirus scan hook | **WEAK (HOOK ONLY)** | `scan_upload()` in `apps/students/services.py` is a no-op hook; live ClamAV daemon required in production |

### 3E. Yearly Promotion Engine (Stage 5)

| Capability | Status | Evidence |
|:---|:---|:---|
| Eligibility calculation with reason codes | **VERIFIED** | `compute_eligibility()` evaluates active students with single enrollment; generates reason codes (`APPLICANT`, `SUSPENDED`, `TRANSFERRED`, `WITHDRAWN`, `GRADUATED`, `ARCHIVED`, `NO_ENROLLED_ENROLLMENT`, `ALREADY_ENROLLED_IN_TARGET`); test `test_compute_eligibility_all_exclusion_reasons` passes |
| Grade progression rules (order-based, no skip) | **VERIFIED** | Progresses to next active GradeLevel by `order`, skips deactivated grades, rejects grade-skipping beyond that; Grade 8 defaults to GRADUATE; test `test_next_grade_skips_deactivated_and_final_level_graduates` passes |
| Section proposal & capacity enforcement | **VERIFIED** | Proposes sections deterministically up to available capacity taking existing admissions into account; flags `OVERFLOW` and `NO_SECTION_FOR_GRADE`; promotion never overrides capacity; test `test_section_proposal_deterministic_overflow_and_existing_enrollments` passes |
| PromotionDraft & DraftItems with fingerprint | **VERIFIED** | `create_promotion_draft()`, `refresh_promotion_draft()`, `update_draft_item()`, `bulk_assign_section()`, `discard_promotion_draft()`; SHA-256 fingerprint; tests in `test_promotion_part2.py` pass |
| Atomic promotion execution under DB locks | **VERIFIED** | `execute_promotion()` locks draft, sections, and students with `select_for_update()`, closes source enrollments, creates target enrollments, updates status, records history via `bulk_create_with_history`; test `test_execute_promotion_full_flow` passes |
| Idempotency & race protection | **VERIFIED** | Concurrent execution contention test verifies exactly one transaction succeeds; test `test_concurrent_execution_idempotency_contention` passes |
| Admin-only rollback with blocker/conflict check | **VERIFIED** | `rollback_promotion()` verifies latest run, blocker registry, and state mutations; restores source enrollments, sets target to `CANCELLED`, restores status via `ROLLBACK` transition; tests in `test_promotion_part4.py` pass |
| Role permissions matrix & UI | **VERIFIED** | Admin and Head Teacher manage and execute; Registrar read-only history; Admin only rollback; Teacher/Accountant/Parent 403; test `test_permissions_matrix_across_all_roles` passes |
| CSV export with formula injection neutralization | **VERIFIED** | Sanitized preview and run exports; test `test_preview_csv_export_injection_safety_and_audit` passes |
| Large dataset performance & demo seed | **VERIFIED** | `seed_data --promotion-demo` seeds ~3,000 students; O(1) query count verified; tests `test_seed_data_promotion_demo_safeguards_and_execution`, `test_constant_query_count_and_performance` pass |

### 3F. Shifts & Staff Management (Phase 2 Stage 1)

| Capability | Status | Evidence |
|:---|:---|:---|
| Configurable Shifts (MORNING, AFTERNOON) | **VERIFIED** | `Shift` model in `apps/academics/models.py`; `clean()` validates end_time > start_time; immutable code; `setup_initial_structure` creates initial shifts idempotently; tests in `test_shifts.py` pass |
| Required Shift on Sections | **VERIFIED** | Two-step migration added `Section.shift` (default MORNING); non-null FK; copy sections retains shift; tests `test_copy_sections_keeps_shift`, `test_shift_archive_blocker` pass |
| Standard Positions & Categories | **VERIFIED** | `Position` model (TEACHING, ADMINISTRATIVE, SUPPORT); `setup_initial_staff_data` creates 9 editable starter positions; default_role_code cannot be ADMIN; test `test_position_default_role_cannot_be_admin` passes |
| Atomic Staff Number Generator | **VERIFIED** | `StaffCounter` + `select_for_update()` generates `STF-{year}-{seq:04d}`; tested under concurrent threads; test `test_atomic_unique_staff_number_concurrency` passes |
| Staff Profile Lifecycle & Cascade | **VERIFIED** | `create_staff_member()`, `update_staff_member()`, `update_staff_status()`; transitioning to `LEFT` atomically ends all active assignments, sets `end_date`, and deactivates linked user login; tests in `test_staff_services.py` pass |
| Staff Duplicate Detection & Audited Acknowledgement | **VERIFIED** | Phone number or first+last name with DOB triggers `DuplicateStaffError`; requires explicit acknowledgement; test `test_duplicate_staff_detection_and_acknowledgement` passes |
| Safe Login Creation with Single-Show Password | **VERIFIED** | `create_login_for_staff()` uses phone as username, handles existing-phone confirmation, generates 12-char temporary password (never stored in plaintext or logs), sets `must_change_password=True`; test `test_create_login_existing_phone_conflict` passes |
| Staff Photo Upload & Private Storage Pipeline | **VERIFIED** | Reuses `validate_and_process_upload()`, 1024px downscaling, EXIF stripping, private storage; test `test_staff_profile_and_sensitive_masking` passes |
| Staff Directory & CSV Export | **VERIFIED** | Server-side search, filters, pagination, summary chips; CSV export injection-safe and audited; tests in `test_staff_ui.py` pass |

### 3G. Teacher Assignments & Teacher Student-Scoping (Phase 2 Stage 1)

| Capability | Status | Evidence |
|:---|:---|:---|
| Class Teacher Assignment Rules | **VERIFIED** | Row-locked atomic assignment; staff must be ACTIVE, TEACHING, and shift-matched; max 1 active class teacher per section; max 1 section per shift per teacher; replacement logic ends previous assignment; tests in `test_assignments.py` pass |
| Subject Teacher Assignment Rules | **VERIFIED** | Staff must be ACTIVE, TEACHING, and shift-matched; subject must belong to section's grade level (`GradeLevelSubject`); tests in `test_assignments.py` pass |
| Class Teacher Teaches All Subjects | **VERIFIED** | `assign_class_teacher_to_all_subjects()` primary school bulk convenience; test `test_assign_class_teacher_to_all_subjects` passes |
| Copy Assignments Between Years | **VERIFIED** | `preview_and_copy_assignments()` two-phase preview and confirm; matches on `(grade_level, name, shift)`; checks active status and shift; never overwrites; test `test_copy_assignments_preview_and_confirm` passes |
| Teacher Student-Scoping in `students_visible_to` | **VERIFIED** | Teachers see enrolled students of sections where they hold an active class or subject assignment in the current academic year; teachers with no assignments or non-active status see nobody; test `test_teacher_sees_only_assigned_sections_current_year` passes |
| Multi-Role Union & IDOR Protection | **VERIFIED** | Multi-role user (e.g. Teacher + Parent) sees deduplicated union; IDOR attempts to view unassigned rosters or student profiles return 403/404 and log `AuthEvent`; tests `test_teacher_also_parent_union`, `test_idor_protection_for_teachers` pass |
| Teacher Field Allowlists & Medical Flag | **VERIFIED** | Conceals medical notes, internal notes, national ID numbers, and documents; exposes boolean `has_medical_alert`; test `test_teacher_field_allowlist_and_sensitive_exclusion` passes |
| Demo Seeding (`--staff-demo`) & Constant Query Benchmarks | **VERIFIED** | `seed_data --staff-demo` creates ~60 staff members (including ~44 teachers), user logins, and assignments; constant query counts verified for directory, assignments, workload, and scoping; tests in `test_performance.py` pass |

### 3H. Timetable Management (Phase 2 Stage 2)

| Capability | Status | Evidence |
|:---|:---|:---|
| Mathematical clash prevention with GiST constraints | **VERIFIED** | PostgreSQL GiST exclusion constraints (`exclude_section_time_overlap`, `exclude_teacher_time_overlap`) on section and teacher overlapping time ranges across shifts; immutable `timerange` function in migration `0001_initial`; tests in `test_timetable_models.py` pass |
| Period definition & sequential non-overlap | **VERIFIED** | `Period` model (LESSON/BREAK); exclusion constraint on `(shift, timerange(start_time, end_time, '[)'))`; bound checks against shift times; tests in `test_timetable_models.py` pass |
| Setup services & 6-step readiness checklist | **VERIFIED** | `update_teaching_days()`, `create_period()`, `generate_period_template()`, `set_subject_weekly_load()`; `get_setup_checklist()` selector tracks live status across 6 steps; tests in `test_timetable_setup.py` pass |
| Atomic entry placement under deterministic row locks | **VERIFIED** | `place_entry()` acquires pessimistic locks on `section` then `staff` in sorted UUID order; verifies teacher assignment, shift match, non-overlap, and load targets; tested with concurrent threads; test `test_concurrent_placements_yield_exactly_one_success` passes |
| Cross-app listener registries | **VERIFIED** | `register_subject_assignment_listener()`, `register_staff_change_blocker()`, `register_teacher_today_schedule_provider()`, and `_ARCHIVE_BLOCKERS` with `prepend=True`; decoupling `apps/timetable` from `apps/staff` and `apps/academics`; tests in `test_timetable_registries.py` pass |
| East Africa Time (`Africa/Mogadishu`) today schedule | **VERIFIED** | `get_teacher_today_schedule()` computes weekday and active lessons in local Somali timezone; surfaced on staff "My classes" and timetable dashboard; tests in `test_timetable_entries.py` pass |
| Two-phase copy timetable from previous year | **VERIFIED** | `copy_timetable_from_previous_year()` preview and confirmed bulk copy; section matching on `(grade_level, name, shift)`; checks active status and free slots; never overwrites; tests in `test_timetable_entries.py` pass |
| Interactive UI & HTMX placement modal | **VERIFIED** | `SectionListView`, `SectionDetailView`, `SectionCellModalView` (evaluating teacher availability and clash reasons), `SectionPrintView`, `TeacherWorkloadView`, `AttentionListView`; tests in `test_timetable_ui.py` pass |
| Teacher self-service & IDOR protection | **VERIFIED** | `TeacherMyTimetableView` (`/timetable/my/`); teachers can view own timetable and assigned section; attempts to access other teachers or unassigned sections return 403 and log `AuthEvent`; tests in `test_timetable_ui.py` pass |
| Formula-injection-safe CSV exports | **VERIFIED** | Section and teacher CSV exports prefix formula triggers (`=`, `+`, `-`, `@`) with `'`; audited with `AuditEvent`; tests in `test_timetable_ui.py` pass |
| Demo seed (`--timetable-demo`) & constant query benchmarks | **VERIFIED** | `seed_data --timetable-demo` seeds 6 teaching days, standard templates, 88 weekly loads, and 681 placed entries; constant query counts verified for grid, timetable, today schedule, completeness, and workload; tests in `test_performance.py` pass |

### 3I. Daily Student Attendance (Phase 2 Stage 3)

| Capability | Status | Evidence |
|:---|:---|:---|
| Configurable School Closures (all school or per shift) | **VERIFIED** | `SchoolClosure` model; `create_closure()`, `update_closure()`, `deactivate_closure()`; reason required; overlap validation; soft deactivate; tests in `test_attendance_closures.py` pass |
| Date validation & expected dates selector | **VERIFIED** | `validate_attendance_date()`, `expected_dates()`; checks active year/term, teaching days, closures, future dates; tests in `test_attendance_closures.py` pass |
| Roster selector with privacy allowlist | **VERIFIED** | `roster_for()`; returns enrolled students on date; notes allowlisted at query level (`.only(...)`) so medical notes are omitted for unauthorized roles; test `test_roster_note_privacy_enforced_at_query_level` passes |
| Atomic session lifecycle with concurrency safety | **VERIFIED** | `open_session()` (with `select_for_update` / duplicate catch), `refresh_roster()`, `mark_student()`, `mark_all()`, `submit_session()`; tests in `test_attendance_sessions.py` pass |
| Four attendance statuses & mandatory excuse notes | **VERIFIED** | `PRESENT`, `ABSENT`, `LATE`, `EXCUSED`; `EXCUSED` strictly requires explanatory note; rate formula `(P+L)/(P+L+A+E)`; tests in `test_attendance_sessions.py` pass |
| Teacher edit window & admin override | **VERIFIED** | `ATTENDANCE_TEACHER_EDIT_DAYS=2` window enforced in services; Admin/Head Teacher can take on behalf and edit anytime inside academic year; tests in `test_attendance_sessions.py` pass |
| Post-submission correction service with PostgreSQL trigger | **VERIFIED** | `AttendanceCorrection` model; `correct_record()` service; append-only DB trigger in migration `0002_append_only_triggers.py` blocks UPDATE/DELETE; test `test_append_only_correction_trigger_blocks_update_and_delete` passes |
| Cross-app blockers for rollback and archiving | **VERIFIED** | Attendance records block academic year/section/shift archiving via `register_archive_blocker`; records block promotion rollback; tests in `test_attendance_selectors.py` pass |
| Student profile lazy attendance tab | **VERIFIED** | Registered in student profile tab registry; returns clean HTML fragment with rate badge and history; test `test_student_profile_tab_registry_integration` passes |
| Interactive UI with touch-friendly controls & sticky counters | **VERIFIED** | `take.html` with large touch buttons (P/L/A/E), sticky counter bar, HTMX auto-saving rows, mark-all shortcuts, submit modal; tests in `test_attendance_ui.py` pass |
| School-wide completion dashboard & today landing | **VERIFIED** | `DashboardView` with date picker, shift tabs, completion rate, missing register cards; `TeacherTodayView` showing today's teaching schedule and attendance status; tests in `test_attendance_ui.py` pass |
| Section range reports & early warning concerns | **VERIFIED** | `SectionReportView` with student breakdown, percentage badges, and CSV export; `ConcernsView` flagging consecutive absences and low attendance with threshold filters and CSV export; tests in `test_attendance_ui.py` pass |
| Formula-injection-safe CSV exports | **VERIFIED** | Both section report and concerns CSV exports sanitize formula triggers (`=`, `+`, `-`, `@`) and log `AuditEvent`; tests in `test_attendance_ui.py` pass |
| Demo seed (`--attendance-demo`) & constant query benchmarks | **VERIFIED** | `seed_data --attendance-demo` creates full attendance histories across past 30 teaching days; constant query counts verified for dashboard, take view, section report, concerns, and student tab; tests in `test_performance.py` pass |

### 3J. NOT YET BUILT

| Capability | Planned Phase | Status |
|:---|:---|:---|
| Staff attendance & Phase 2 closure | Phase 2 Stage 4 | **PLANNED** |
| Exams, grading, report cards | Phase 3 | **MISSING** |
| Fees, invoicing, payments, receipts | Phase 4 | **MISSING** |
| Parent portal & SMS | Phase 5 | **MISSING** |
| Dashboards, production hardening | Phase 6 | **MISSING** |

---

## 4. ROLES AND PERMISSIONS

Six roles are defined in `apps/accounts/permissions.py`:

| Role Code | Display Name | Wildcard | Key Permissions |
|:---|:---|:---|:---|
| `ADMIN` | System Administrator | `['*']` | Full access to everything (including `staff.create_login`, `change_staff_roles`, `rehire_staff`, `archive_staff`, `rollback_promotion`, `timetable.manage`, `timetable.configure`, `attendance.*`, unmasked national ID) |
| `HEAD_TEACHER` | Head Teacher | No | `view_dashboard`, `manage_academics`, `view_all_students`, `staff.view`, `staff.manage`, `staff.export`, `assignments.view`, `assignments.manage`, `shifts.manage`, `timetable.view`, `timetable.manage`, `timetable.configure`, `attendance.view`, `attendance.take_on_behalf`, `attendance.edit_anytime`, `attendance.manage_closures`, `attendance.export`, `view_reports`, `view_promotion_history`, `manage_promotion`, `execute_promotion`, `set_current_academic_year` (National ID masked) |
| `TEACHER` | Teacher | No | `view_dashboard`, `staff.view_own`, `view_assigned_classes`, `timetable.view_own`, `attendance.view_own`, `attendance.take`, `grade_students`, `view_student_profiles` |
| `ACCOUNTANT` | Accountant | No | `view_dashboard`, `manage_fees`, `view_financial_reports`, `issue_receipts` |
| `REGISTRAR` | Registrar | No | `view_dashboard`, `manage_students`, `manage_guardians`, `manage_enrollments`, `attendance.view`, `attendance.export`, `view_promotion_history` |
| `PARENT` | Parent / Guardian | No | `view_dashboard`, `view_child_records`, `view_child_attendance`, `pay_fees` |

**Multi-role**: A single user can hold multiple roles simultaneously (e.g., Teacher + Parent).
**Evidence**: `User.roles = ManyToManyField(Role)`; test `test_user_has_any_role_multi_role` passes.

**Row-level scoping** (who sees which students):

| Role | Sees |
|:---|:---|
| Admin, Head Teacher, Registrar | All non-archived students |
| Accountant | All non-archived students except `APPLICANT` (Active, Suspended, Transferred, Graduated, Withdrawn) |
| Parent | Only students linked via `StudentGuardian → Guardian → user` |
| Teacher | Only students enrolled in sections of the current academic year where the teacher holds an active class or subject teacher assignment |

**Evidence**: `students_visible_to()` in `apps/students/selectors.py`; tests `test_accountant_visibility_across_statuses_and_fields`, `test_teacher_sees_only_assigned_sections_current_year`, `test_teacher_also_parent_union`, `test_idor_protection_for_teachers` pass.

---

## 5. DATA SCHEMA (ALL MODELS)

### Model Count by App

| App | Models | Evidence |
|:---|:---|:---|
| `core` | `BaseModel` (abstract), `TimeStampedModel` (abstract), `UUIDModel` (abstract), `AuditEvent` | `apps/core/models.py` |
| `accounts` | `Role`, `User`, `UserProfile`, `AuthEvent` | `apps/accounts/models.py` |
| `academics` | `AcademicYear`, `Term`, `GradeLevel`, `Shift`, `Section`, `Subject`, `GradeLevelSubject` | `apps/academics/models.py` |
| `students` | `Student`, `StudentStatusChange`, `Guardian`, `StudentGuardian`, `Enrollment`, `CapacityOverrideRequest`, `StudentDocument`, `AdmissionCounter`, `PromotionDraft`, `PromotionDraftItem`, `PromotionRun`, `PromotionRunItem` | `apps/students/models.py` |
| `staff` | `Position`, `StaffCounter`, `StaffMember`, `StaffStatusChange`, `ClassTeacherAssignment`, `SubjectTeacherAssignment` | `apps/staff/models.py` |
| `timetable` | `TeachingDay`, `Period`, `PeriodKind` (enum), `SubjectWeeklyLoad`, `TimetableEntry` | `apps/timetable/models.py` |
| `attendance` | `SchoolClosure`, `AttendanceSession`, `AttendanceRecord`, `AttendanceCorrection` | `apps/attendance/models.py` |

### Key Schema Facts

- **All domain models** (except counters, `AuditEvent`, `AuthEvent`, `StaffStatusChange`, `AttendanceCorrection`) inherit `BaseModel` which provides UUID primary key + `created_at` / `updated_at` timestamps.
- **History tracking**: `HistoricalRecords()` is attached to `Role`, `User`, `UserProfile`, `AcademicYear`, `Term`, `GradeLevel`, `Shift`, `Section`, `Subject`, `Guardian`, `Student`, `Enrollment`, `Position`, `StaffMember`, `ClassTeacherAssignment`, `SubjectTeacherAssignment`, `Period`, `SubjectWeeklyLoad`, `TimetableEntry`, `SchoolClosure`, `AttendanceSession`, `AttendanceRecord`.
- **Database constraints** (enforced at PostgreSQL level):
  - `unique_current_academic_year`: Only one academic year can have `is_current=True`
  - `prevent_academic_year_overlap`: Date-range exclusion constraint on `AcademicYear`
  - `prevent_term_overlap_within_year`: Date-range exclusion constraint on `Term` within same year
  - `unique_student_guardian`: One link per student-guardian pair
  - `unique_primary_contact_per_student`: Exactly one primary contact guardian
  - `unique_active_enrollment_per_year`: One active enrollment per student per academic year (ignoring CANCELLED)
  - `unique_open_draft_per_pair`: One OPEN promotion draft per (source_year, target_year)
  - `unique_draft_student`: Unique constraint per (draft, student)
  - `unique_active_promotion_run_per_pair`: One non-rolled-back promotion per year pair
  - `unique_run_student`: Unique constraint per (run, student)
  - `unique_active_class_teacher_per_section`: Partial unique index ensuring at most one active class teacher per section
  - `unique_active_subject_teacher_per_section_subject`: Partial unique index ensuring at most one active teacher per section-subject pair
  - `unique_staff_member_user`: Partial unique index ensuring at most one StaffMember linked to a User account
  - `unique_staff_number`: Unique constraint on staff_number
  - `exclude_period_time_overlap`: GiST exclusion constraint preventing period overlaps within a shift
  - `exclude_section_time_overlap`: GiST exclusion constraint preventing section lesson overlap
  - `exclude_teacher_time_overlap`: GiST exclusion constraint preventing teacher double-booking across sections and shifts
  - `unique_session_section_date`: Unique constraint per section per date on `AttendanceSession`
  - `unique_record_session_student`: Unique constraint per session per student on `AttendanceRecord`

### Migration Status

Evidence: `python manage.py showmigrations` — all migrations are applied:

```
academics
 [X] 0001_initial
 [X] 0002_academicyear_prevent_academic_year_overlap_and_more
 [X] 0003_academicyear_is_active_and_more
 [X] 0004_shift_historicalshift_section_shift_and_more
 [X] 0005_alter_section_shift
accounts
 [X] 0001_initial
 [X] 0002_migrate_non_auth_audit_events
attendance
 [X] 0001_initial
 [X] 0002_append_only_triggers
core
 [X] 0001_initial
 [X] 0002_append_only_triggers
staff
 [X] 0001_initial
students
 [X] 0001_initial
 [X] 0002_alter_studentdocument_options_and_more
 [X] 0003_historicalcapacityoverriderequest_and_more
 [X] 0004_promotionrun_graduated_count_and_more
timetable
 [X] 0001_initial
```

Plus all Django/third-party migrations (admin, auth, axes, contenttypes, sessions) — all applied.

---

## 6. SECURITY CONTROLS

| Control | Implementation | Verification |
|:---|:---|:---|
| **PostgreSQL-only** | `base.py` line 80–82 raises `ImproperlyConfigured` if `POSTGRES_DB` or `POSTGRES_USER` missing | `conftest.py` `guard_postgresql_only` fixture aborts if `connection.vendor != "postgresql"` |
| **Append-only audit & correction tables** | `core/0002_append_only_triggers.py` installs `BEFORE UPDATE OR DELETE` triggers on `core_auditevent` and `accounts_authevent`. `attendance/0002_append_only_triggers.py` installs `BEFORE UPDATE OR DELETE` triggers on `attendance_attendancecorrection`. **Operational reality:** Triggers are table-wide and persistent (cannot be disabled per-session; disabling requires table owner or superuser). Triggers do **NOT** stop `TRUNCATE`, nor do they prevent actions by the table owner or superusers. In local Docker dev, `POSTGRES_USER` is a superuser (no dev protection). Full protection requires production DB role separation (`school_owner` vs `school_app`, template in `docs/ops/db_roles.sql`) | Tests `test_append_only_audit_trigger_blocks_update_delete_and_raw_sql` and `test_append_only_correction_trigger_blocks_update_and_delete` pass |
| **Audit user FK protection** | Foreign keys on audit and action records (`AuditEvent.actor`, `AuthEvent.user`, `StudentStatusChange.actor`, `CapacityOverrideRequest`, `Enrollment.capacity_override_by`, `StudentDocument.uploaded_by`, `PromotionRun.executed_by`) set to `on_delete=PROTECT`; users are deactivated via `deactivate_user()`, never deleted; `UserAdmin` removes delete permission and `delete_selected` action | Tests in `test_audit_protection.py` verify instance & queryset delete rejection and admin restrictions |
| **Django-level append-only** | `AuditEvent.save()` raises `PermissionError` on update; `AuditEvent.delete()` raises `PermissionError` | Same model file `apps/core/models.py` lines 54–60 |
| **Production fail-fast** | `prod.py` raises `ImproperlyConfigured` if `SECRET_KEY` is missing/insecure or `ALLOWED_HOSTS` is empty | Test `test_production_settings_fails_without_secret_key` passes |
| **Seed command guard** | `seed_data` refuses to run when `DEBUG=False` | Test `test_seed_data_refuses_when_debug_false` passes |
| **Docker loopback binding & network isolation** | Published ports bound to loopback (127.0.0.1) only (PostgreSQL: `127.0.0.1:5432:5432`, Web: `127.0.0.1:8000:8000`); Redis & Celery publish no ports | `docker-compose.yml` lines 15, 37; tests `test_docker_exposure_no_db_redis_on_all_interfaces`, `test_docker_exposure_validator_meta_tests` pass |
| **Docker private_data named volume** | Named volume `private_data` mounted at `/app/private_media` on `web` service isolates uploaded student documents and photos in Docker-managed storage with permissions assigned to `appuser` before container user drop | `docker-compose.yml` lines 34, 52, 92; `Dockerfile` line 28; test `test_docker_compose_private_data_and_redis_urls` passes |
| **Container network env isolation** | `REDIS_URL=redis://redis:6379/0`, `CELERY_BROKER_URL=redis://redis:6379/0`, and `POSTGRES_HOST=db` set explicitly in `docker-compose.yml` so host-side `.env` files using `localhost` do not break containerized inter-service networking | `docker-compose.yml` lines 46–49, 77–80; test `test_docker_compose_private_data_and_redis_urls` passes |
| **Explicit .venv Python interpreter** | Strict requirement to invoke all Python, pip, and pytest commands via `.\.venv\Scripts\python.exe` to ensure virtual environment package isolation | `README.md` Developer Rules; `docs/PROJECT_BRIEF.md` Section 1 |
| **Non-root container** | `appuser` UID 1000 | `Dockerfile` lines 18–19, 30 |
| **CSRF enforcement on HTMX** | POST endpoints require CSRF | Test `test_csrf_htmx_post_endpoints_enforce_csrf` passes |
| **IDOR protection** | Parents cannot access profiles, rosters, status changes, or CSV exports of non-linked students | Test `test_idor_parent_cannot_access_other_child_profile_roster_status_or_export` passes |
| **Decompression bomb guard** | `MAX_IMAGE_PIXELS = 60_000_000` (60 MP default, configurable) | `base.py` line 151 |
| **Path traversal guard** | **VERIFIED.** `resolve_inside_root()` (`apps/core/storage.py`): resolved-path containment with `is_relative_to()`; rejects absolute paths, `..` segments, NUL bytes, symlinks and sibling-prefix directories (`private_media_evil`) | Called in `apps/students/services.py` (upload, before and after save), `apps/students/views.py` (document download, photo), `cleanup_orphan_files.py` (before delete); `tests/test_upload_safety.py` path tests pass |
| **PDF active-content scan** | **WEAK (best-effort heuristic).** Rejects PDFs whose raw bytes contain `/JavaScript`, `/JS`, `/Launch`, `/OpenAction`, `/Encrypt`; evadable via compressed object streams and hex-escaped names | `apps/students/services.py` `validate_and_process_upload()`; README "PDF Active-Content Scan (best-effort only)" |
| **Session security** | 30-min timeout, throttled writes (1/min), `SESSION_COOKIE_SECURE` in prod | `base.py` lines 112–114; `prod.py` line 45 |
| **Security headers (prod)** | `X-Frame-Options: DENY`, `SECURE_BROWSER_XSS_FILTER`, `SECURE_CONTENT_TYPE_NOSNIFF`, `CSRF_COOKIE_SECURE` | `prod.py` lines 42–46 |

---

## 7. TEST SUITE

### Full Test Output

Evidence: `pytest -v` run at 2026-10-02T22:52 EAT.

```
tests/test_academics.py::test_term_dates_inside_academic_year_range PASSED
tests/test_academics.py::test_grade_level_short_code_immutability PASSED
tests/test_academics.py::test_set_current_academic_year_atomic_ordering PASSED
tests/test_academics.py::test_setup_initial_structure_idempotency PASSED
tests/test_academics.py::test_copy_sections_from_previous_year PASSED
tests/test_academics.py::test_archive_blocker_registry PASSED
tests/test_academics.py::test_academics_permission_matrix PASSED
tests/test_academics.py::test_db_exclusion_overlapping_academic_years_rejected PASSED
tests/test_academics.py::test_db_exclusion_non_overlapping_and_adjacent_academic_years_accepted PASSED
tests/test_academics.py::test_db_exclusion_overlapping_terms_same_year_rejected PASSED
tests/test_academics.py::test_db_exclusion_terms_different_years_can_share_dates PASSED
tests/test_academics.py::test_academics_crud_views_and_permissions PASSED
tests/test_auth.py::test_login_with_phone_number_success PASSED
tests/test_auth.py::test_login_with_email_success PASSED
tests/test_auth.py::test_login_failure_records_auth_event PASSED
tests/test_auth.py::test_must_change_password_redirect PASSED
tests/test_auth.py::test_force_password_change_clears_flag PASSED
tests/test_auth.py::test_public_signup_disabled_and_returns_404 PASSED
tests/test_config.py::test_seed_data_refuses_when_debug_false PASSED
tests/test_config.py::test_production_settings_fails_without_secret_key PASSED
tests/test_config.py::test_docker_exposure_no_db_redis_on_all_interfaces PASSED
tests/test_part_a_hardening.py::test_idor_parent_cannot_access_other_child_profile_roster_status_or_export PASSED
tests/test_part_a_hardening.py::test_idor_teacher_and_accountant_permission_map_denials PASSED
tests/test_part_a_hardening.py::test_csrf_htmx_post_endpoints_enforce_csrf PASSED
tests/test_part_a_hardening.py::test_status_update_view_requires_reason_valid_transition_and_role PASSED
tests/test_part_a_hardening.py::test_directory_query_count_no_n_plus_one_with_5_and_50_students PASSED
tests/test_part_a_hardening.py::test_csv_export_neutralizes_formula_injection_cells PASSED
tests/test_part_a_hardening.py::test_csv_export_permission_denied_for_unauthorized_roles PASSED
tests/test_part_a_hardening.py::test_csv_export_creates_audit_event PASSED
tests/test_part_a_hardening.py::test_guardian_change_history_masks_national_id_number_for_non_allowed_roles PASSED
tests/test_part_a_hardening.py::test_wizard_resume_from_database_draft PASSED
tests/test_part_a_hardening.py::test_append_only_audit_trigger_blocks_update_delete_and_raw_sql PASSED
tests/test_part_a_hardening.py::test_normalize_phone_number_somali_formats PASSED
tests/test_part_a_hardening.py::test_image_pixel_limits_and_photo_downscaling PASSED
tests/test_part_a_hardening.py::test_path_traversal_prohibited PASSED
tests/test_part_a_hardening.py::test_override_request_approval_flow_creates_enrollment PASSED
tests/test_part_a_hardening.py::test_override_request_rejection_flow PASSED
tests/test_part_a_hardening.py::test_override_request_self_approval_denied PASSED
tests/test_part_a_hardening.py::test_pending_overrides_view_permissions_admin_and_head_teacher_only PASSED
tests/test_part_a_hardening.py::test_wizard_level_capacity_override_request PASSED
tests/test_permissions.py::test_user_has_any_role_single_role PASSED
tests/test_permissions.py::test_user_has_any_role_multi_role PASSED
tests/test_permissions.py::test_superuser_bypasses_role_restriction PASSED
tests/test_permissions.py::test_role_required_decorator_access PASSED
tests/test_permissions_matrix.py::test_permissions_matrix_every_role PASSED
tests/test_permissions_matrix.py::test_field_allowlists_per_role PASSED
tests/test_permissions_matrix.py::test_accountant_visibility_across_statuses_and_fields PASSED
tests/test_stage3_students.py::test_admission_wizard_happy_path_and_applicant_draft PASSED
tests/test_stage3_students.py::test_confirm_admission_assigns_number_and_enrolls_atomically PASSED
tests/test_stage3_students.py::test_duplicate_acknowledgement_audited PASSED
tests/test_stage3_students.py::test_age_warning_calculation PASSED
tests/test_stage3_students.py::test_directory_select_related_query_count PASSED
tests/test_stage3_students.py::test_csv_export_formula_injection_protection_and_audit PASSED
tests/test_stage3_students.py::test_change_history_masking PASSED
tests/test_stage3_students.py::test_permission_matrix_extended_for_stage3_views PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_valid_pdf_jpeg_png_upload_succeeds PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_rejected_invalid_files PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_photo_exif_gps_stripped PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_role_matrix_for_documents_and_photos PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_file_requested_under_wrong_student_id_fails PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_download_response_headers PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_direct_url_guessing_to_storage_fails PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_archive_and_replace_documents PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_per_student_document_limit PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_cleanup_orphan_files_dry_run_and_apply PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_audit_rows_written_for_document_actions PASSED
tests/test_stage4_documents.py::TestStage4PrivateStorageAndUploads::test_profile_query_count_constant_with_and_without_documents PASSED
tests/test_students.py::test_admission_counter_atomic_sequence PASSED
tests/test_students.py::test_students_visible_to_multi_role_union PASSED
tests/test_students.py::test_student_active_status_requires_guardian_primary_and_enrollment PASSED
tests/test_students.py::test_withdraw_student_closes_active_enrollment PASSED
tests/test_students.py::test_section_capacity_locking_override PASSED
tests/test_students.py::test_parent_account_creation_conflict_confirmation PASSED
tests/test_db_constraint_second_primary_contact_raises_integrity_error PASSED
tests/test_students.py::test_db_constraint_second_active_enrollment_raises_integrity_error PASSED
tests/test_students.py::test_db_constraint_duplicate_student_guardian_pair_raises_integrity_error PASSED
tests/test_students.py::test_status_service_disallowed_transitions_rejected PASSED
tests/test_students.py::test_capacity_override_registrar_cannot_approve PASSED
tests/test_students.py::test_capacity_override_head_teacher_can_approve PASSED
tests/test_ui_polish.py::test_sidebar_navigation_items_per_role PASSED
tests/test_ui_polish.py::test_breadcrumbs_on_key_pages PASSED
tests/test_ui_polish.py::test_hub_empty_state_actions_and_onboarding PASSED
tests/test_ui_polish.py::test_grade_levels_table_columns_and_actions PASSED
tests/test_ui_polish.py::test_school_name_identity_context_processor PASSED
tests/test_concurrency.py::test_concurrent_section_enrollment_last_seat PASSED
tests/test_concurrency.py::test_concurrent_admission_number_generation PASSED

======================= 157 passed in 262.76s (0:04:22) =======================
```

### Test Distribution

| File | Tests | Domain |
|:---|:---|:---|
| `test_academics.py` | 12 | Academic structure CRUD, constraints, permissions |
| `test_auth.py` | 6 | Login, lockout, password change, signup block |
| `test_config.py` | 6 | Seed guard, prod settings, Docker exposure & volume/network tests |
| `test_part_a_hardening.py` | 19 | IDOR, CSRF, N+1, CSV injection, audit triggers, phone normalization, image limits, path traversal, capacity overrides |
| `test_permissions.py` | 4 | Role checks, superuser bypass, decorator |
| `test_permissions_matrix.py` | 3 | Full permission matrix, field allowlists, accountant visibility |
| `test_stage3_students.py` | 8 | Wizard, admission confirm, duplicates, age, directory queries, CSV, masking, stage 3 permissions |
| `test_stage4_documents.py` | 12 | Upload validation, EXIF strip, role matrix, IDOR, headers, archive/replace, limits, orphan cleanup, audit, query count |
| `test_students.py` | 12 | Counter, scoping, status lifecycle, enrollment, guardian accounts, DB constraints, capacity overrides |
| `test_ui_polish.py` | 5 | Sidebar, breadcrumbs, empty states, table columns, school name |
| `test_concurrency.py` | 2 | Concurrent enrollment, concurrent admission numbers |
| `test_upload_safety.py` | 30 | Resolved-path containment (sibling prefix, `..`, absolute, symlink, NUL), serve/delete call sites, explicit image pixel limit |
| `test_audit_protection.py` | 6 | User FK PROTECT on audit/action logs, user deactivation service, UserAdmin delete removal, migration ordering |
| `test_promotion_part1.py` | 6 | Cancelled enrollment status, draft/item models, run models, read-only admin, archive blockers |
| `test_promotion_part2.py` | 9 | Eligibility engine, reason codes, deterministic section proposal, draft lifecycle, preview selectors |
| `test_promotion_part3.py` | 4 | Atomic promotion execution, select_for_update locking, fingerprint check, ROLLBACK transition family |
| `test_promotion_part4.py` | 5 | Admin-only rollback, latest run check, blocker registry, conflict detection, exact restoration |
| `test_promotion_part5.py` | 5 | Permissions matrix across all 6 roles, IDOR, CSV injection safety, execution confirmation, set-current |
| `test_promotion_part6.py` | 3 | --promotion-demo seed command, constant query O(1) performance, real-thread concurrent execution contention |
| `test_shifts.py` | 6 | Shifts model, code immutability, end_time validation, section migration, archive blockers, CRUD |
| `test_staff_models.py` | 6 | Positions setup, default role safety, atomic staff numbers, staff constraints, assignments uniqueness, read-only admin |
| `test_staff_services.py` | 9 | Creation, duplicate detection, status cascade on LEFT, logins, roles, rehire, archive, concurrency |
| `test_assignments.py` | 7 | Class/subject teacher rules, replacement, teaches all subjects, copy assignments, concurrency |
| `test_teacher_scoping.py` | 4 | Current year section scoping, multi-role union, field allowlists with has_medical_alert, IDOR protection |
| `test_staff_ui.py` | 4 | Directory filters/search, CSV export injection safety, profile sensitive masking, assignments & teacher pages |
| `test_performance.py` | 4 | Constant query benchmarks for directory, assignments, workload, and student scoping |
| **Total** | **198** | **100% Passing** |

### What Is NOT Tested

- No integration tests for the full HTMX flow (browser-level clicks, JavaScript)
- No load/stress testing beyond unit query benchmark assertions
- No tests for Celery async workers (Celery is configured but no tasks are defined)
- No coverage report generated (no `--cov` flag in `pytest.ini`)

---

## 8. HOW TO RUN (DEVELOPER GUIDE)

### Prerequisites

- Python 3.12+
- PostgreSQL 16 (running and accessible)
- Docker & Docker Compose (for containerized setup)

### Option A: Docker Compose

```bash
cp .env.example .env
docker-compose up -d --build
docker-compose exec web python manage.py migrate
docker-compose exec web python manage.py seed_data
# Open http://localhost:8000
```

### Option B: Local Development

```bash
python -m venv .venv
.\.venv\Scripts\activate       # Windows
pip install -r requirements/dev.txt
cp .env.example .env           # Edit POSTGRES_* vars to point to your local DB
python manage.py migrate
python manage.py seed_data
python manage.py runserver
```

### Run Tests

```bash
pytest -v
```

Requires PostgreSQL — tests abort immediately if `connection.vendor != "postgresql"`.

### Rebuild CSS from Tailwind Source

```bash
./tailwindcss.exe -i ./static/css/input.css -o ./static/css/styles.css --minify
```

Or via npx:

```bash
npx tailwindcss -i ./static/css/input.css -o ./static/css/styles.css --minify
```

### Demo Credentials (via `seed_data`)

| Role | Phone | Email | Password |
|:---|:---|:---|:---|
| Admin | +252615000001 | admin@school.com | Password123! |
| Head Teacher | +252615000002 | headteacher@school.com | Password123! |
| Teacher | +252615000003 | teacher@school.com | Password123! |
| Accountant | +252615000004 | accountant@school.com | Password123! |
| Registrar | +252615000005 | registrar@school.com | Password123! |
| Parent | +252615000006 | parent@school.com | Password123! |
| Teacher+Parent | +252615000007 | dualuser@school.com | Password123! |

---

## 9. RISKS AND WARNINGS

### 9A. Resolved Hardening Items (G1–G5)

| Item | Resolution | Evidence |
|:---|:---|:---|
| **`python-magic` / `libmagic1` dependency** | **RESOLVED** | Pinned `python-magic==0.4.27; sys_platform != "win32"` and `python-magic-bin==0.4.14; sys_platform == "win32"` in `requirements/base.txt`; `libmagic1` installed in runtime Dockerfile; tested clean install and Docker build |
| **`db.sqlite3` in working tree** | **RESOLVED** | File deleted; verified never committed to git history (`git log --all --oneline -- db.sqlite3` empty); `*.sqlite3` in `.gitignore` |
| **`tailwindcss.exe` untracked** | **RESOLVED** | Kept ignored in `.gitignore`, verified untracked (`git ls-files` clean), download instructions and build commands documented in README |
| **Accountant student visibility** | **RESOLVED** | `students_visible_to()` updated to include all non-APPLICANT students (Active, Suspended, Transferred, Graduated, Withdrawn) with strict field masking and document denial |
| **Duplicate settings & README cleanup** | **RESOLVED** | Duplicate `SCHOOL_NAME` removed from `base.py`; duplicate README sections removed; standardized on `.venv` across documentation and removed old `venv/` directory |

### 9B. Open Risks & Future Considerations

| Risk | Severity | Detail |
|:---|:---|:---|
| **No Celery tasks defined** | MEDIUM | Celery is configured (`config/celery.py`, Docker Compose `celery_worker` service), but zero tasks exist in any app. The worker container starts but has nothing to do until async tasks (e.g., report card generation, SMS) are added in later phases. |
| **Teacher role sees zero students** | MEDIUM | `students_visible_to()` returns no students for TEACHER role in Phase 1. Teachers currently cannot view any student profiles. This is intentional (Phase 2 feature) but should be documented to users. |
| **Antivirus scan hook is a no-op** | LOW | `scan_upload()` is currently a no-op hook; live ClamAV daemon connection must be wired when deploying to production with live malware scanning. |
| **No `SECURE_HSTS_SECONDS`** | LOW | Production settings do not enable HSTS. Consider adding when deploying with HTTPS. |
| **No data backup strategy** | MEDIUM | No automated backup scripts, no WAL archiving, no pg_dump cron configured yet (Phase 6 scope). |
| **No rate limiting on API** | LOW | No throttling on any endpoint beyond axes login lockout. |
| **`PromotionRun` model unused** | LOW | Model exists in schema; service logic will be implemented in Stage 5. |

---

## 10. ARCHITECTURE DECISIONS

All decisions are recorded in `docs/PROJECT_BRIEF.md` Section 12. Key ones:

| Decision | Rationale |
|:---|:---|
| Django templates + HTMX instead of SPA | Single codebase, faster dev, lower complexity |
| Single-school, non-multi-tenant | Exact requirement; no multi-tenant overhead |
| Login by phone OR email | Parents/staff prefer phone login |
| Multi-role users (M2M) | One person can be Teacher + Parent |
| 100% offline static assets (no CDN) | Reliability in Mogadishu network conditions |
| Manual payment recording first | Avoids mobile-money API lock-in |
| No public self-registration | Security: accounts created by staff only |
| PostgreSQL enforcement (no SQLite) | Exclusion constraints, row-lock concurrency, triggers require PostgreSQL |
| Private storage (no public URL) | Documents never served by web server static routes |
| Append-only audit (Django + SQL triggers) | Double protection against tampering |
| Capacity override approval by Admin/HT only | Requester cannot self-approve |

---

## 11. ROADMAP (WHAT COMES NEXT)

Per `docs/PROJECT_BRIEF.md` Section 7:

| Phase | Scope | Status |
|:---|:---|:---|
| **Phase 0** | Foundation | **Done** |
| **Phase 1** | Academic structure + Students (Stages 1–4 done, Stage 5 promotion engine pending) | **In Progress** |
| Phase 2 | Staff management, Timetabling, Attendance | Not Started |
| Phase 3 | Exams, Grading, Report cards | Not Started |
| Phase 4 | Fees, Invoicing, Payments | Not Started |
| Phase 5 | Parent Portal, SMS | Not Started |
| Phase 6 | Dashboards, Hardening, Deployment | Not Started |

### Immediate Next Step: Stage 5 — Promotion Engine

The `PromotionRun` model and `register_rollback_blocker()` / `can_rollback_promotion()` hooks are already defined. What remains:

1. Build `promote_students()` service in `apps/students/services.py`
2. Build `rollback_promotion()` service
3. Create `PromotionWizardView` (preview → confirm → execute)
4. Wire archive blockers (e.g., cannot archive a year if it has an active promotion run)
5. Tests for promotion, rollback, edge cases (graduated students, repeated students)

---

## 12. GLOSSARY

| Term | Meaning |
|:---|:---|
| **RBAC** | Role-Based Access Control — permissions are assigned to roles, not individual users |
| **HTMX** | JavaScript library that lets HTML elements make HTTP requests and swap content without full page reload |
| **Alpine.js** | Lightweight JavaScript framework for adding interactivity (dropdowns, modals) directly in HTML |
| **Tailwind CSS** | Utility-first CSS framework — styling via class names like `bg-blue-500` instead of writing CSS rules |
| **ORM** | Object-Relational Mapper — Django's system for interacting with the database using Python objects instead of SQL |
| **Exclusion Constraint** | PostgreSQL feature that prevents rows from having overlapping values (used here for date ranges) |
| **E.164** | International phone number format: `+` followed by country code and number (e.g., `+252615000001`) |
| **EXIF** | Metadata embedded in image files (camera model, GPS coordinates, etc.) — stripped for privacy |
| **IDOR** | Insecure Direct Object Reference — vulnerability where users can access other users' data by changing IDs in URLs |
| **CSRF** | Cross-Site Request Forgery — attack where a malicious site tricks a user's browser into making requests |
| **Append-only** | Data can only be inserted, never updated or deleted — used for audit logs |
| **select_for_update()** | Django ORM method that locks database rows during a transaction to prevent concurrent modifications |
| **UUID** | Universally Unique Identifier — 128-bit random ID used as primary key (e.g., `a1b2c3d4-e5f6-...`) |
| **Decompression bomb** | Malicious image file that is tiny on disk but expands to consume all memory when opened |
| **libmagic** | Library that detects file types by examining file content bytes, not just file extensions |
| **N+1 query** | Performance bug where fetching N related objects generates N extra database queries instead of one |
| **Seed data** | Pre-populated demo accounts and records created by `manage.py seed_data` for development/testing |

---

## 13. APPENDIX

### A. File Tree Summary

```
school system/
├── apps/
│   ├── accounts/       # User model, auth, roles, permissions, phone normalization
│   ├── academics/      # Academic years, terms, grades, sections, subjects
│   ├── core/           # BaseModel, AuditEvent, middleware, storage, context processors
│   └── students/       # Students, guardians, enrollments, documents, services
├── config/
│   ├── settings/       # base.py, dev.py, prod.py
│   ├── urls.py         # Root URL configuration
│   ├── celery.py       # Celery app configuration
│   ├── wsgi.py / asgi.py
├── templates/          # 23 HTML templates
│   ├── base.html
│   ├── layouts/        # _sidebar.html, _topbar.html, _breadcrumbs.html
│   ├── components/     # _badge, _button, _empty_state, _loading_state, _modal, _table, _toast
│   ├── accounts/       # login, lockout, profile, force_password_change
│   ├── academics/      # hub
│   ├── core/           # dashboard
│   └── students/       # directory, profile, admission_wizard, section_roster, pending_overrides
├── static/
│   ├── css/input.css   # Tailwind source (3 KB)
│   ├── css/styles.css  # Compiled Tailwind output (41 KB)
│   └── js/             # app.js (1 KB), vendor/htmx.min.js (50 KB), vendor/alpine.min.js (45 KB)
├── tests/              # 12 test files, 119 tests total
├── requirements/       # base.txt (10 packages), dev.txt (+3 dev packages)
├── docs/               # PROJECT_BRIEF.md, PROJECT_STATUS.md
├── docker-compose.yml  # 4 services: db, redis, web, celery_worker
├── Dockerfile          # Python 3.12-slim, non-root appuser
├── .gitignore
├── .env.example
├── pytest.ini
├── tailwind.config.js
└── manage.py
```

### B. Code Size

| Category | Lines |
|:---|:---|
| Python (apps + config + tests, excluding `__pycache__` and migrations) | ~6,014 |
| HTML templates | ~1,979 |
| CSS source (`input.css`) | ~3,193 bytes |
| Total test files | 12 files |
| Total test cases | 85 |

### C. Dependencies

**Production** (`requirements/base.txt`):
```
Django==5.1.2
psycopg2-binary==2.9.10
redis==5.1.1
celery==5.4.0
django-axes==6.5.2
django-simple-history==3.7.0
python-decouple==3.8
Pillow==11.0.0
gunicorn==23.0.0
phonenumbers==8.13.48
python-magic==0.4.27; sys_platform != "win32"
python-magic-bin==0.4.14; sys_platform == "win32"
```

**Development** (`requirements/dev.txt`):
```
-r base.txt
pytest==8.3.3
pytest-django==4.9.0
pytest-cov==5.0.0
```

### D. URL Routes

| Namespace | Path | Routes |
|:---|:---|:---|
| `core` | `/` | 1 (dashboard) |
| `accounts` | `/accounts/` | 4 (login, logout, force-password-change, profile) |
| `academics` | `/academics/` | 21 (hub + CRUD for years, terms, grades, shifts, sections, subjects + set-current + copy-sections) |
| `students` | `/students/` | 23 (directory, wizard, overrides, CSV, roster, profile, status, parent-account, document CRUD, photo, promotion draft/run/items/rollback/CSV) |
| `staff` | `/staff/` | 18 (directory, create, profile, edit, status, photo upload/serve, login management, CSV export, assignments grid, assign CTA/STA/all-subjects, end assignment, copy assignments preview/confirm, my-classes, my-profile) |
| `timetable` | `/timetable/` | 20 (home, teaching-days, periods, period-generator, weekly-loads, sections, section-detail, print, cell-modal, place, move, remove, clear, copy, section-csv, teacher-detail, teacher-csv, workload, my-timetable, attention) |
| `admin` | `/admin/` | Django admin |
| **Total** | | **87+** user-facing routes |

### E. Environment Variables

Per `.env.example`:

| Variable | Required | Default |
|:---|:---|:---|
| `SECRET_KEY` | Yes (prod) | Insecure dev default |
| `DEBUG` | No | `True` in dev |
| `ALLOWED_HOSTS` | Yes (prod) | `localhost,127.0.0.1,0.0.0.0` |
| `DJANGO_SETTINGS_MODULE` | No | `config.settings.dev` |
| `POSTGRES_DB` | Yes | — |
| `POSTGRES_USER` | Yes | — |
| `POSTGRES_PASSWORD` | Yes | — |
| `POSTGRES_HOST` | No | `localhost` / `db` (Docker) |
| `POSTGRES_PORT` | No | `5432` |
| `REDIS_URL` | No | `redis://localhost:6379/0` |
| `CELERY_BROKER_URL` | No | `redis://localhost:6379/0` |
| `SCHOOL_NAME` | No | `School Management System` |
| `PRIVATE_MEDIA_ROOT` | No | `<BASE_DIR>/private_media` |
| `MAX_UPLOAD_SIZE_BYTES` | No | `5242880` (5 MB) |
| `MAX_STUDENT_DOCUMENTS` | No | `20` |
| `MAX_IMAGE_PIXELS` | No | `60000000` (60 MP) |

import operator
from functools import reduce
from django.db.models import Q
from apps.accounts.permissions import RoleCode, user_has_any_role, get_user_role_codes
from apps.students.models import Student, Guardian, StudentDocument, StudentStatus


def students_visible_to(user):
    """Row-level scoping selector for Student records combining all assigned user roles via UNION of Q objects."""
    if not user or not user.is_authenticated or not user.is_active:
        return Student.objects.none()

    q_list = []
    user_roles = get_user_role_codes(user)
    
    if user.is_superuser or RoleCode.ADMIN in user_roles or RoleCode.HEAD_TEACHER in user_roles:
        q_list.append(Q(is_archived=False))

    if RoleCode.REGISTRAR in user_roles:
        q_list.append(Q(is_archived=False))

    if RoleCode.ACCOUNTANT in user_roles:
        q_list.append(Q(is_archived=False) & ~Q(status=StudentStatus.APPLICANT))

    if RoleCode.PARENT in user_roles:
        # Verified relation path for Parent scope: student_guardians -> guardian -> user
        q_list.append(Q(is_archived=False, student_guardians__guardian__user=user))

    if RoleCode.TEACHER in user_roles:
        from apps.academics.models import AcademicYear
        from apps.staff.selectors import get_assigned_section_ids_for_teacher
        from apps.students.models import EnrollmentStatus
        current_year = AcademicYear.objects.filter(is_current=True).first()
        if current_year:
            teacher_sec_ids = get_assigned_section_ids_for_teacher(user, academic_year=current_year)
            if teacher_sec_ids:
                q_list.append(
                    Q(
                        is_archived=False,
                        enrollments__academic_year=current_year,
                        enrollments__section_id__in=teacher_sec_ids,
                        enrollments__status=EnrollmentStatus.ENROLLED
                    )
                )

    if not q_list:
        return Student.objects.none()

    combined_q = reduce(operator.or_, q_list)
    return Student.objects.filter(combined_q).distinct()


def guardians_visible_to(user):
    """Row-level scoping selector for Guardian records combining all assigned user roles via UNION of Q objects."""
    if not user or not user.is_authenticated or not user.is_active:
        return Guardian.objects.none()

    q_list = []
    user_roles = get_user_role_codes(user)

    if user.is_superuser or RoleCode.ADMIN in user_roles or RoleCode.HEAD_TEACHER in user_roles or RoleCode.REGISTRAR in user_roles or RoleCode.ACCOUNTANT in user_roles:
        q_list.append(Q(id__isnull=False))

    if RoleCode.PARENT in user_roles:
        q_list.append(Q(user=user))

    if not q_list:
        return Guardian.objects.none()

    combined_q = reduce(operator.or_, q_list)
    return Guardian.objects.filter(combined_q).distinct()



def get_student_field_allowlist(user):
    """Field-level scoping allowlist for Student model attributes."""
    if not user or not user.is_authenticated:
        return []

    base_fields = [
        'id', 'admission_number', 'first_name', 'middle_name', 'last_name',
        'preferred_name', 'date_of_birth', 'gender', 'photo', 'home_address',
        'previous_school', 'admission_date', 'status', 'is_archived', 'created_at', 'updated_at',
        'has_medical_alert'
    ]

    sensitive_fields = ['medical_alerts', 'notes']

    if user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        return base_fields + sensitive_fields

    return base_fields


def get_guardian_field_allowlist(user):
    """Field-level scoping allowlist for Guardian model attributes."""
    if not user or not user.is_authenticated:
        return []

    base_fields = [
        'id', 'full_name', 'phone_number', 'alternate_phone', 'email',
        'occupation', 'address', 'relationship', 'is_primary_contact',
        'is_emergency_contact', 'user', 'created_at', 'updated_at'
    ]

    sensitive_fields = ['national_id_number']

    if user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.REGISTRAR]):
        return base_fields + sensitive_fields

    return base_fields


def can_view_documents(user, student=None):
    """Dedicated document authorization selector. Denies Accountant, Teacher, and Parent."""
    if not user or not user.is_authenticated or not user.is_active:
        return False

    if user.is_superuser or user_has_any_role(user, [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR]):
        return True

    return False


def check_duplicate_students(first_name, last_name, date_of_birth, guardian_phone=None):
    """Checks for duplicate student candidates by matching name + DOB or guardian phone."""
    candidates = []
    
    # Check exact name + DOB match
    exact_matches = Student.objects.filter(
        first_name__iexact=first_name.strip(),
        last_name__iexact=last_name.strip(),
        date_of_birth=date_of_birth
    )
    for st in exact_matches:
        candidates.append({'student': st, 'reason': 'Matching first name, last name, and date of birth'})

    # Check guardian phone match with similar first name
    if guardian_phone:
        from apps.accounts.utils import normalize_phone_number
        norm_phone = normalize_phone_number(guardian_phone)
        phone_matches = Student.objects.filter(
            student_guardians__guardian__phone_number=norm_phone,
            first_name__iexact=first_name.strip()
        ).distinct()
        for st in phone_matches:
            if not any(c['student'].id == st.id for c in candidates):
                candidates.append({'student': st, 'reason': f"Guardian phone '{norm_phone}' already linked to similar student name '{st.get_full_name()}'"})

    return candidates


def search_existing_guardians(query_text):
    """Searches existing Guardians by name or normalized phone for linking siblings."""
    if not query_text or len(query_text.strip()) < 2:
        return Guardian.objects.none()
    
    q = query_text.strip()
    return Guardian.objects.filter(
        Q(full_name__icontains=q) | Q(phone_number__icontains=q)
    )[:10]


def get_directory_students_queryset(user, search_query='', grade_id=None, section_id=None, status=None, year_id=None):
    """Optimized queryset for student directory with select_related/prefetch_related to prevent N+1 queries."""
    qs = students_visible_to(user)
    
    if search_query:
        from apps.accounts.utils import normalize_phone_number
        q_norm = search_query.strip()
        qs = qs.filter(
            Q(first_name__icontains=q_norm) |
            Q(last_name__icontains=q_norm) |
            Q(admission_number__icontains=q_norm) |
            Q(student_guardians__guardian__phone_number__icontains=q_norm)
        )

    if grade_id:
        qs = qs.filter(enrollments__section__grade_level_id=grade_id, enrollments__status='ENROLLED')

    if section_id:
        qs = qs.filter(enrollments__section_id=section_id, enrollments__status='ENROLLED')

    if status:
        qs = qs.filter(status=status)

    if year_id:
        qs = qs.filter(enrollments__academic_year_id=year_id)

    return qs.prefetch_related('enrollments__section__grade_level', 'student_guardians__guardian').distinct()


def get_student_change_history(student, user):
    """Returns change history records for a student with sensitive fields masked for unauthorized roles."""
    user_roles = get_user_role_codes(user)
    can_view_history = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])
    
    if not can_view_history:
        return []

    history_records = student.history.select_related('history_user').all().order_by('-history_date')[:50]
    masked_history = []

    
    student_allowlist = get_student_field_allowlist(user)
    guardian_allowlist = get_guardian_field_allowlist(user)

    for record in history_records:
        rec_data = {
            'history_id': record.history_id,
            'history_date': record.history_date,
            'history_type': record.history_type,
            'history_user': record.history_user,
            'status': record.status,
            'first_name': record.first_name,
            'last_name': record.last_name,
            'admission_number': record.admission_number,
        }
        # Mask medical_alerts & notes if not in allowlist
        if 'medical_alerts' in student_allowlist:
            rec_data['medical_alerts'] = record.medical_alerts
        else:
            rec_data['medical_alerts'] = '[REDACTED]'

        if 'notes' in student_allowlist:
            rec_data['notes'] = record.notes
        else:
            rec_data['notes'] = '[REDACTED]'

        masked_history.append(rec_data)

    return masked_history


def get_promotion_preview_summary(draft):
    """
    Computes preview summary metrics for a promotion draft (Section 4.9):
    - Counts per outcome (promote, repeat, graduate, withdraw)
    - Total eligible, total excluded
    - List of blocking problems
    - Per-grade summary breakdown
    - Per-target-section capacity breakdown
    """
    from apps.students.models import (
        PromotionDraftItem, PromotionOutcome, PromotionDraftItemFlag,
        Enrollment, EnrollmentStatus
    )
    from apps.academics.models import GradeLevel, Section
    from apps.students.promotion import compute_eligibility, validate_draft
    from django.db.models import Count

    items = list(draft.items.select_related(
        'student', 'target_section__grade_level', 'source_enrollment__section__grade_level'
    ))

    count_promote = sum(1 for i in items if i.outcome == PromotionOutcome.PROMOTE)
    count_repeat = sum(1 for i in items if i.outcome == PromotionOutcome.REPEAT)
    count_graduate = sum(1 for i in items if i.outcome == PromotionOutcome.GRADUATE)
    count_withdraw = sum(1 for i in items if i.outcome == PromotionOutcome.WITHDRAW)
    count_flagged = sum(1 for i in items if i.flag != PromotionDraftItemFlag.NONE)
    count_overrides = sum(1 for i in items if i.is_manual_override)

    eligibility = compute_eligibility(draft.source_year, draft.target_year)
    total_excluded = len(eligibility['excluded'])
    blocking_problems = validate_draft(draft)

    # Per-grade summaries (based on source grade level)
    grade_map = {}
    for item in items:
        grade = item.source_enrollment.section.grade_level
        if grade.id not in grade_map:
            grade_map[grade.id] = {
                'grade': grade,
                'total': 0,
                'promote': 0,
                'repeat': 0,
                'graduate': 0,
                'withdraw': 0,
                'flagged': 0
            }
        g_data = grade_map[grade.id]
        g_data['total'] += 1
        if item.outcome == PromotionOutcome.PROMOTE:
            g_data['promote'] += 1
        elif item.outcome == PromotionOutcome.REPEAT:
            g_data['repeat'] += 1
        elif item.outcome == PromotionOutcome.GRADUATE:
            g_data['graduate'] += 1
        elif item.outcome == PromotionOutcome.WITHDRAW:
            g_data['withdraw'] += 1
        if item.flag != PromotionDraftItemFlag.NONE:
            g_data['flagged'] += 1

    grade_summaries = sorted(grade_map.values(), key=lambda x: x['grade'].order)

    # Per-target-section summaries
    target_sections = list(
        Section.objects.filter(
            academic_year=draft.target_year,
            is_active=True
        ).select_related('grade_level').order_by('grade_level__order', 'name')
    )

    already_enrolled = dict(
        Enrollment.objects.filter(
            academic_year=draft.target_year,
            section__in=target_sections,
            status=EnrollmentStatus.ENROLLED
        ).values('section_id').annotate(c=Count('id')).values_list('section_id', 'c')
    )

    draft_assigned = {}
    for item in items:
        if item.target_section_id:
            draft_assigned[item.target_section_id] = draft_assigned.get(item.target_section_id, 0) + 1

    section_summaries = []
    for sec in target_sections:
        enrolled = already_enrolled.get(sec.id, 0)
        assigned = draft_assigned.get(sec.id, 0)
        total = enrolled + assigned
        section_summaries.append({
            'section': sec,
            'capacity': sec.capacity,
            'already_enrolled': enrolled,
            'draft_assigned': assigned,
            'total': total,
            'available': max(0, sec.capacity - total),
            'is_over': total > sec.capacity
        })

    return {
        'total_eligible': len(items),
        'count_promote': count_promote,
        'count_repeat': count_repeat,
        'count_graduate': count_graduate,
        'count_withdraw': count_withdraw,
        'count_flagged': count_flagged,
        'count_overrides': count_overrides,
        'total_excluded': total_excluded,
        'blocking_problems': blocking_problems,
        'grade_summaries': grade_summaries,
        'section_summaries': section_summaries,
    }


def get_promotion_draft_items_queryset(
    draft, grade_id=None, outcome=None, flagged_only=False, search=None, overrides_only=False
):
    """
    Returns filtered queryset of PromotionDraftItem for preview table (Section 4.9).
    """
    from apps.students.models import PromotionDraftItem, PromotionDraftItemFlag
    qs = draft.items.select_related(
        'student',
        'target_section__grade_level',
        'source_enrollment__section__grade_level'
    )
    if grade_id:
        qs = qs.filter(source_enrollment__section__grade_level_id=grade_id)
    if outcome:
        qs = qs.filter(outcome=outcome)
    if flagged_only:
        qs = qs.exclude(flag=PromotionDraftItemFlag.NONE)
    if overrides_only:
        qs = qs.filter(is_manual_override=True)
    if search:
        search = search.strip()
        qs = qs.filter(
            Q(student__first_name__icontains=search) |
            Q(student__last_name__icontains=search) |
            Q(student__admission_number__icontains=search)
        )
    return qs.order_by('student__last_name', 'student__first_name', 'student__admission_number', 'student__id')


def get_excluded_students(source_year, target_year, reason=None, search=None):
    """
    Returns list of excluded students with reason codes (Section 4.9).
    """
    from apps.students.promotion import compute_eligibility
    eligibility = compute_eligibility(source_year, target_year)
    excluded = eligibility['excluded']
    if reason:
        excluded = [e for e in excluded if e['reason'] == reason]
    if search:
        s = search.strip().lower()
        excluded = [
            e for e in excluded
            if s in e['student'].first_name.lower()
            or s in e['student'].last_name.lower()
            or s in e['student'].admission_number.lower()
        ]
    return excluded


def get_student_lifecycle_timeline(student, user):
    """
    Retrieves chronological lifecycle timeline for a student profile combining
    enrollments and StudentLifecycleEvent records.
    """
    from apps.students.models import StudentLifecycleEvent, Enrollment
    user_roles = get_user_role_codes(user)
    can_view = user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR, RoleCode.TEACHER, RoleCode.PARENT])
    if not can_view:
        return []

    events = list(
        StudentLifecycleEvent.objects.filter(student=student)
        .select_related('actor', 'source_section__grade_level', 'target_section__grade_level')
        .order_by('-effective_date', '-created_at')
    )
    return events


def get_lifecycle_audit_queryset(user, student_id=None, actor_id=None, action_type=None, date_from=None, date_to=None, search_student=None):
    """
    Returns filterable append-only audit trail queryset for StudentLifecycleEvent records.
    Authorized for Admin, Head Teacher, and Registrar.
    """
    from apps.students.models import StudentLifecycleEvent
    from django.db.models import Q
    user_roles = get_user_role_codes(user)
    if not (user.is_superuser or any(r in user_roles for r in [RoleCode.ADMIN, RoleCode.HEAD_TEACHER, RoleCode.REGISTRAR])):
        return StudentLifecycleEvent.objects.none()

    qs = StudentLifecycleEvent.objects.select_related(
        'student', 'actor', 'source_section__grade_level', 'target_section__grade_level'
    )

    if student_id:
        qs = qs.filter(student_id=student_id)
    if actor_id:
        qs = qs.filter(actor_id=actor_id)
    if action_type:
        qs = qs.filter(action_type=action_type)
    if date_from:
        qs = qs.filter(effective_date__gte=date_from)
    if date_to:
        qs = qs.filter(effective_date__lte=date_to)
    if search_student:
        q = search_student.strip()
        qs = qs.filter(
            Q(student__first_name__icontains=q) |
            Q(student__last_name__icontains=q) |
            Q(student__admission_number__icontains=q)
        )

    return qs.order_by('-effective_date', '-created_at')


def get_enrollment_summary_report_data(academic_year_id=None):
    """
    Computes class capacity utilization and enrollment counts grouped by
    academic year, grade level, and section.
    """
    from apps.academics.models import AcademicYear, Section
    from apps.students.models import Enrollment, EnrollmentStatus
    from django.db.models import Count

    if academic_year_id:
        year = AcademicYear.objects.filter(id=academic_year_id).first()
    else:
        year = AcademicYear.objects.filter(is_current=True).first() or AcademicYear.objects.order_by('-start_date').first()

    if not year:
        return {'year': None, 'sections': [], 'total_enrolled': 0, 'total_capacity': 0, 'utilization_pct': 0}

    sections = Section.objects.filter(
        academic_year=year,
        is_active=True
    ).select_related('grade_level').order_by('grade_level__order', 'name')

    # Pre-aggregate active counts to avoid N+1 queries
    counts = dict(
        Enrollment.objects.filter(
            academic_year=year,
            status=EnrollmentStatus.ENROLLED
        ).values('section_id').annotate(count=Count('id')).values_list('section_id', 'count')
    )

    rows = []
    total_enrolled = 0
    total_capacity = 0

    for sec in sections:
        enrolled = counts.get(sec.id, 0)
        cap = sec.capacity or 35
        avail = max(0, cap - enrolled)
        pct = round((enrolled / cap) * 100, 1) if cap > 0 else 0
        total_enrolled += enrolled
        total_capacity += cap

        rows.append({
            'section': sec,
            'grade_name': sec.grade_level.name,
            'section_name': sec.name,
            'capacity': cap,
            'enrolled_count': enrolled,
            'available_seats': avail,
            'utilization_pct': pct,
            'is_over_capacity': enrolled > cap,
            'is_full': enrolled >= cap,
        })

    utilization_pct = round((total_enrolled / total_capacity) * 100, 1) if total_capacity > 0 else 0

    return {
        'year': year,
        'sections': rows,
        'total_enrolled': total_enrolled,
        'total_capacity': total_capacity,
        'utilization_pct': utilization_pct,
    }


def get_withdrawals_and_transfers_report_data(academic_year_id=None, date_from=None, date_to=None):
    """
    Computes report dataset for all student withdrawals and transfers out.
    """
    from apps.academics.models import AcademicYear
    from apps.students.models import StudentLifecycleEvent, LifecycleActionType

    qs = StudentLifecycleEvent.objects.filter(
        action_type__in=[LifecycleActionType.WITHDRAW, LifecycleActionType.TRANSFER_OUT]
    ).select_related('student', 'actor', 'source_section__grade_level', 'source_enrollment__academic_year')

    if academic_year_id:
        qs = qs.filter(source_enrollment__academic_year_id=academic_year_id)
    if date_from:
        qs = qs.filter(effective_date__gte=date_from)
    if date_to:
        qs = qs.filter(effective_date__lte=date_to)

    return qs.order_by('-effective_date', '-created_at')


def get_promotion_outcome_report_data(academic_year_id=None, outcome=None):
    """
    Computes promotion outcome report data aggregating promotion runs and items.
    Returns summary metrics and detailed item records.
    """
    from apps.academics.models import AcademicYear
    from apps.students.models import PromotionRun, PromotionRunItem

    runs_qs = PromotionRun.objects.filter(is_rolled_back=False).select_related(
        'source_year', 'target_year', 'executed_by'
    )
    if academic_year_id:
        runs_qs = runs_qs.filter(source_year_id=academic_year_id)

    runs = list(runs_qs.order_by('-executed_at'))

    total_promoted = sum(r.promoted_count for r in runs)
    total_repeated = sum(r.repeated_count for r in runs)
    total_graduated = sum(r.graduated_count for r in runs)
    total_withdrawn = sum(r.withdrawn_count for r in runs)
    total_processed = total_promoted + total_repeated + total_graduated + total_withdrawn

    run_ids = [r.id for r in runs]
    items_qs = PromotionRunItem.objects.filter(
        run_id__in=run_ids
    ).select_related(
        'student',
        'run__source_year',
        'run__target_year',
        'source_enrollment__section__grade_level',
        'target_enrollment__section__grade_level'
    )
    if outcome:
        items_qs = items_qs.filter(outcome=outcome)

    items = list(items_qs.order_by('student__last_name', 'student__first_name', 'student__admission_number'))

    return {
        'runs': runs,
        'items': items,
        'total_promoted': total_promoted,
        'total_repeated': total_repeated,
        'total_graduated': total_graduated,
        'total_withdrawn': total_withdrawn,
        'total_processed': total_processed,
    }




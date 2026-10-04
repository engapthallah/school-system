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



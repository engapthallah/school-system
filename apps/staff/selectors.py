from django.db.models import Q, Prefetch, Count
from apps.staff.models import (
    Position, StaffMember, StaffStatus, PositionCategory,
    ClassTeacherAssignment, SubjectTeacherAssignment
)
from apps.academics.models import Section, GradeLevelSubject


def get_active_positions():
    """Retrieve all active positions ordered by order, title."""
    return Position.objects.filter(is_active=True).order_by('order', 'title')


def get_all_positions():
    """Retrieve all positions ordered by order, title."""
    return Position.objects.all().order_by('order', 'title')


def get_staff_member_by_id(staff_id):
    """Retrieve staff member by UUID primary key or None."""
    try:
        return StaffMember.objects.select_related('position', 'user').get(pk=staff_id)
    except StaffMember.DoesNotExist:
        return None


def get_staff_member_by_user(user):
    """Retrieve staff member profile linked to the given user or None."""
    if not user or not user.is_authenticated:
        return None
    try:
        return StaffMember.objects.select_related('position').get(user=user)
    except StaffMember.DoesNotExist:
        return None


def get_assigned_section_ids_for_teacher(user, academic_year=None):
    """
    Interface selector called by apps/students scoping without importing staff models directly in views.
    Returns set of section IDs where this teacher is an active class or subject teacher.
    """
    staff = get_staff_member_by_user(user)
    if not staff or staff.status != StaffStatus.ACTIVE or staff.is_archived:
        return set()

    # Class teacher sections
    ct_qs = ClassTeacherAssignment.objects.filter(staff=staff, is_active=True)
    st_qs = SubjectTeacherAssignment.objects.filter(staff=staff, is_active=True)

    if academic_year:
        ct_qs = ct_qs.filter(section__academic_year=academic_year)
        st_qs = st_qs.filter(section__academic_year=academic_year)

    section_ids = set(ct_qs.values_list('section_id', flat=True))
    section_ids.update(st_qs.values_list('section_id', flat=True))
    return section_ids


def get_teacher_workload(academic_year):
    """
    Returns teaching staff workload for the given academic year:
    number of sections as class teacher, number of subject assignments,
    distinct sections, and shifts. Constant O(1) queries.
    """
    cta_prefetch = Prefetch(
        'class_teacher_assignments',
        queryset=ClassTeacherAssignment.objects.filter(
            section__academic_year=academic_year,
            is_active=True
        ).select_related('section__grade_level', 'section__shift'),
        to_attr='year_ctas'
    )
    sta_prefetch = Prefetch(
        'subject_teacher_assignments',
        queryset=SubjectTeacherAssignment.objects.filter(
            section__academic_year=academic_year,
            is_active=True
        ).select_related('section__grade_level', 'section__shift', 'subject'),
        to_attr='year_stas'
    )

    teachers = StaffMember.objects.filter(
        position__category=PositionCategory.TEACHING,
        status=StaffStatus.ACTIVE,
        is_archived=False
    ).select_related('position').prefetch_related(
        'shifts', cta_prefetch, sta_prefetch
    ).order_by('last_name', 'first_name')

    workload = []
    for teacher in teachers:
        ct_sections = [cta.section for cta in teacher.year_ctas]
        st_sections = [sta.section for sta in teacher.year_stas]
        all_sections = list({s.id: s for s in (ct_sections + st_sections)}.values())
        workload.append({
            'staff': teacher,
            'class_teacher_count': len(teacher.year_ctas),
            'class_teacher_sections': ct_sections,
            'subject_teacher_count': len(teacher.year_stas),
            'subject_teacher_assignments': teacher.year_stas,
            'sections': all_sections,
            'shifts': list(teacher.shifts.all()),
            'total_assignments': len(teacher.year_ctas) + len(teacher.year_stas)
        })

    return workload


def get_sections_without_class_teacher(academic_year):
    """Returns active sections in academic_year without an active class teacher."""
    return Section.objects.filter(
        academic_year=academic_year,
        is_active=True
    ).exclude(
        class_teacher_assignments__is_active=True
    ).select_related('grade_level', 'shift').order_by('grade_level__order', 'name')


def get_section_subjects_without_teacher(academic_year):
    """
    Returns list of dicts {'section': section, 'subject': subject} for section-subject pairs
    in the academic year that lack an active teacher. Constant O(1) queries.
    """
    active_sections = list(Section.objects.filter(
        academic_year=academic_year,
        is_active=True
    ).select_related('grade_level', 'shift').order_by('grade_level__order', 'name'))

    if not active_sections:
        return []

    assigned_pairs = set(
        SubjectTeacherAssignment.objects.filter(
            section__academic_year=academic_year,
            is_active=True
        ).values_list('section_id', 'subject_id')
    )

    gl_ids = {s.grade_level_id for s in active_sections}
    gl_subjects = GradeLevelSubject.objects.filter(
        grade_level_id__in=gl_ids,
        subject__is_active=True
    ).select_related('subject')

    gl_subject_map = {}
    for gls in gl_subjects:
        gl_subject_map.setdefault(gls.grade_level_id, []).append(gls.subject)

    missing = []
    for sec in active_sections:
        for subj in gl_subject_map.get(sec.grade_level_id, []):
            if (sec.id, subj.id) not in assigned_pairs:
                missing.append({
                    'section': sec,
                    'subject': subj
                })
    return missing


def get_teacher_classes(user, academic_year=None):
    """
    Returns list of section info dicts for a teacher user:
    {'section': section, 'is_class_teacher': bool, 'subjects': [subject, ...], 'student_count': int}
    """
    staff = get_staff_member_by_user(user)
    if not staff or staff.status != StaffStatus.ACTIVE or staff.is_archived:
        return []

    ct_filter = Q(staff=staff, is_active=True)
    st_filter = Q(staff=staff, is_active=True)
    if academic_year:
        ct_filter &= Q(section__academic_year=academic_year)
        st_filter &= Q(section__academic_year=academic_year)

    ctas = ClassTeacherAssignment.objects.filter(ct_filter).select_related(
        'section__grade_level', 'section__shift', 'section__academic_year'
    )
    stas = SubjectTeacherAssignment.objects.filter(st_filter).select_related(
        'section__grade_level', 'section__shift', 'section__academic_year', 'subject'
    )

    sections_map = {}
    for cta in ctas:
        sec = cta.section
        sections_map[sec.id] = {
            'section': sec,
            'is_class_teacher': True,
            'subjects': [],
        }

    for sta in stas:
        sec = sta.section
        if sec.id not in sections_map:
            sections_map[sec.id] = {
                'section': sec,
                'is_class_teacher': False,
                'subjects': [],
            }
        sections_map[sec.id]['subjects'].append(sta.subject)

    sec_ids = list(sections_map.keys())
    if sec_ids:
        from apps.students.models import Enrollment, EnrollmentStatus
        counts = dict(
            Enrollment.objects.filter(
                section_id__in=sec_ids,
                status=EnrollmentStatus.ENROLLED
            ).values('section_id').annotate(c=Count('id')).values_list('section_id', 'c')
        )
        for sec_id, info in sections_map.items():
            info['student_count'] = counts.get(sec_id, 0)
    else:
        for info in sections_map.values():
            info['student_count'] = 0

    return list(sections_map.values())

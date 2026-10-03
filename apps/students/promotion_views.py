import csv
import io
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError, PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from apps.accounts.decorators import permission_required
from apps.accounts.models import AuthEvent
from apps.accounts.permissions import RoleCode, user_has_permission
from apps.academics.models import AcademicYear, GradeLevel, Section
from apps.academics.services import set_current_academic_year
from apps.core.services import record_audit_event
from apps.students.models import (
    Student, PromotionDraft, PromotionDraftStatus, PromotionDraftItem,
    PromotionDraftItemFlag, PromotionRun, PromotionRunStatus, PromotionOutcome
)
from apps.students.selectors import (
    get_promotion_preview_summary,
    get_promotion_draft_items_queryset,
    get_excluded_students
)
from apps.students.services import (
    compute_eligibility,
    validate_year_rules,
    create_promotion_draft,
    refresh_promotion_draft,
    update_draft_item,
    bulk_assign_section,
    validate_draft,
    discard_promotion_draft,
    execute_promotion,
    rollback_promotion,
    can_rollback_promotion,
    sanitize_csv_cell
)


@permission_required('view_promotion_history')
@require_GET
def promotion_history_view(request):
    """List promotion runs and active drafts."""
    user = request.user
    runs = PromotionRun.objects.all().select_related(
        'source_year', 'target_year', 'executed_by', 'rolled_back_by'
    ).order_by('-executed_at')

    can_manage = user_has_permission(user, 'manage_promotion')
    open_drafts = []
    if can_manage:
        open_drafts = PromotionDraft.objects.filter(
            status=PromotionDraftStatus.OPEN
        ).select_related('source_year', 'target_year', 'created_by').order_by('-created_at')

    return render(request, 'students/promotion/history.html', {
        'runs': runs,
        'open_drafts': open_drafts,
        'can_manage': can_manage,
    })


@permission_required('manage_promotion')
@require_http_methods(['GET', 'POST'])
def promotion_start_view(request):
    """Step 1: Choose source and target academic years to begin promotion draft."""
    active_years = list(AcademicYear.objects.filter(is_active=True).order_by('start_date'))

    if request.method == 'POST':
        source_year_id = request.POST.get('source_year')
        target_year_id = request.POST.get('target_year')

        if not source_year_id or not target_year_id:
            messages.error(request, "Please select both source and target academic years.")
            return render(request, 'students/promotion/start.html', {'active_years': active_years})

        source_year = get_object_or_404(AcademicYear, id=source_year_id)
        target_year = get_object_or_404(AcademicYear, id=target_year_id)

        # Check if open draft already exists
        existing_draft = PromotionDraft.objects.filter(
            source_year=source_year,
            target_year=target_year,
            status=PromotionDraftStatus.OPEN
        ).first()

        if existing_draft:
            messages.info(request, f"An open draft for {source_year.name} -> {target_year.name} already exists.")
            return redirect('students:promotion_draft_preview', draft_id=existing_draft.id)

        try:
            draft = create_promotion_draft(source_year, target_year, actor=request.user)
            messages.success(request, f"Promotion draft created for {source_year.name} -> {target_year.name}.")
            return redirect('students:promotion_draft_preview', draft_id=draft.id)
        except ValidationError as e:
            messages.error(request, str(e))
            return render(request, 'students/promotion/start.html', {
                'active_years': active_years,
                'selected_source': source_year_id,
                'selected_target': target_year_id
            })

    return render(request, 'students/promotion/start.html', {
        'active_years': active_years,
    })


@permission_required('manage_promotion')
@require_GET
def promotion_check_years_htmx(request):
    """HTMX partial validation endpoint checking year rules and eligibility counts."""
    source_year_id = request.GET.get('source_year')
    target_year_id = request.GET.get('target_year')

    if not source_year_id or not target_year_id:
        return render(request, 'students/promotion/partials/_year_check.html', {
            'is_valid': False,
            'message': "Select both source and target years to evaluate eligibility.",
            'eligible_count': None,
            'excluded_count': None
        })

    try:
        source_year = AcademicYear.objects.get(id=source_year_id)
        target_year = AcademicYear.objects.get(id=target_year_id)
    except AcademicYear.DoesNotExist:
        return render(request, 'students/promotion/partials/_year_check.html', {
            'is_valid': False,
            'message': "Invalid academic year selected.",
        })

    # Validate rules 2.4
    try:
        validate_year_rules(source_year, target_year)
    except ValidationError as e:
        return render(request, 'students/promotion/partials/_year_check.html', {
            'is_valid': False,
            'message': str(e),
        })

    # Check existing open draft
    existing_draft = PromotionDraft.objects.filter(
        source_year=source_year,
        target_year=target_year,
        status=PromotionDraftStatus.OPEN
    ).first()

    eligibility = compute_eligibility(source_year, target_year)
    eligible_count = len(eligibility['eligible'])
    excluded_count = len(eligibility['excluded'])

    return render(request, 'students/promotion/partials/_year_check.html', {
        'is_valid': True,
        'source_year': source_year,
        'target_year': target_year,
        'eligible_count': eligible_count,
        'excluded_count': excluded_count,
        'existing_draft': existing_draft
    })


@permission_required('manage_promotion')
@require_GET
def promotion_draft_preview_view(request, draft_id):
    """Step 2: Preview page with summary cards, capacity table, student table, and blocking problems."""
    draft = get_object_or_404(
        PromotionDraft.objects.select_related('source_year', 'target_year', 'created_by'),
        id=draft_id
    )

    if draft.status != PromotionDraftStatus.OPEN:
        messages.info(request, f"Draft is {draft.get_status_display().lower()} and can no longer be edited.")
        if draft.executed_run_id:
            return redirect('students:promotion_run_detail', run_id=draft.executed_run_id)
        return redirect('students:promotion_history')

    summary = get_promotion_preview_summary(draft)

    grade_id = request.GET.get('grade_id')
    outcome = request.GET.get('outcome')
    flagged_only = request.GET.get('flagged_only') == '1'
    overrides_only = request.GET.get('overrides_only') == '1'
    search = request.GET.get('q', '').strip()
    page_number = request.GET.get('page', 1)

    items_qs = get_promotion_draft_items_queryset(
        draft=draft,
        grade_id=grade_id,
        outcome=outcome,
        flagged_only=flagged_only,
        search=search,
        overrides_only=overrides_only
    )

    paginator = Paginator(items_qs, 50)
    page_obj = paginator.get_page(page_number)

    all_grades = GradeLevel.objects.filter(is_active=True).order_by('order')

    # Available target sections grouped by grade level for quick selection
    target_sections = Section.objects.filter(
        academic_year=draft.target_year,
        is_active=True
    ).select_related('grade_level').order_by('grade_level__order', 'name')

    excluded_students = get_excluded_students(draft.source_year, draft.target_year)

    can_execute = user_has_permission(request.user, 'execute_promotion')

    context = {
        'draft': draft,
        'summary': summary,
        'page_obj': page_obj,
        'all_grades': all_grades,
        'target_sections': target_sections,
        'excluded_students': excluded_students,
        'grade_id': grade_id or '',
        'outcome': outcome or '',
        'flagged_only': flagged_only,
        'overrides_only': overrides_only,
        'search': search,
        'can_execute': can_execute,
    }

    if request.headers.get('HX-Request') and request.GET.get('partial') == 'table':
        return render(request, 'students/promotion/partials/_draft_table.html', context)

    return render(request, 'students/promotion/preview.html', context)


@permission_required('manage_promotion')
@require_POST
def promotion_draft_refresh_view(request, draft_id):
    """Refreshes draft proposals against live database state."""
    draft = get_object_or_404(PromotionDraft, id=draft_id)
    if draft.status != PromotionDraftStatus.OPEN:
        messages.error(request, "Only open drafts can be refreshed.")
        return redirect('students:promotion_history')

    res = refresh_promotion_draft(draft, actor=request.user)
    messages.success(
        request,
        f"Preview refreshed: {res['added_count']} added, {res['removed_count']} removed, "
        f"{res['retained_overrides']} overrides kept, {res['dropped_overrides']} dropped."
    )
    return redirect('students:promotion_draft_preview', draft_id=draft.id)


@permission_required('manage_promotion')
@require_POST
def promotion_draft_discard_view(request, draft_id):
    """Discards an open promotion draft."""
    draft = get_object_or_404(PromotionDraft, id=draft_id)
    discard_promotion_draft(draft, actor=request.user)
    messages.success(request, f"Draft for {draft.source_year.name} -> {draft.target_year.name} has been discarded.")
    return redirect('students:promotion_history')


@permission_required('manage_promotion')
@require_POST
def promotion_draft_item_update_htmx(request, draft_id, student_id):
    """HTMX endpoint to update a single student's outcome, target section, or override reason."""
    draft = get_object_or_404(PromotionDraft, id=draft_id)
    if draft.status != PromotionDraftStatus.OPEN:
        return HttpResponse("Draft is closed.", status=400)

    student = get_object_or_404(Student, id=student_id)
    outcome = request.POST.get('outcome')
    target_section_id = request.POST.get('target_section') or None
    reason = request.POST.get('override_reason', '').strip()

    target_section = None
    if target_section_id:
        target_section = get_object_or_404(Section, id=target_section_id)

    try:
        updated_item = update_draft_item(
            draft=draft,
            student=student,
            outcome=outcome,
            target_section=target_section,
            reason=reason,
            actor=request.user
        )
    except ValidationError as e:
        return HttpResponse(f"<span class='text-xs text-rose-400 font-semibold'>{e.message}</span>", status=422)

    # Render updated row with HX-Trigger header to refresh summary cards
    target_sections = Section.objects.filter(
        academic_year=draft.target_year,
        is_active=True
    ).select_related('grade_level').order_by('grade_level__order', 'name')

    response = render(request, 'students/promotion/partials/_draft_item_row.html', {
        'draft': draft,
        'item': updated_item,
        'target_sections': target_sections,
    })
    response['HX-Trigger'] = 'summaryNeedsRefresh'
    return response


@permission_required('manage_promotion')
@require_POST
def promotion_draft_bulk_assign_htmx(request, draft_id):
    """HTMX bulk action to move selected students into one target section."""
    draft = get_object_or_404(PromotionDraft, id=draft_id)
    if draft.status != PromotionDraftStatus.OPEN:
        messages.error(request, "Draft is closed.")
        return redirect('students:promotion_history')

    student_ids = request.POST.getlist('selected_students')
    target_section_id = request.POST.get('target_section')

    if not student_ids:
        messages.warning(request, "No students selected for bulk assignment.")
        return redirect('students:promotion_draft_preview', draft_id=draft.id)

    if not target_section_id:
        messages.warning(request, "No target section selected.")
        return redirect('students:promotion_draft_preview', draft_id=draft.id)

    target_section = get_object_or_404(Section, id=target_section_id)

    try:
        assigned_count = bulk_assign_section(
            draft=draft,
            student_ids=student_ids,
            section=target_section,
            actor=request.user
        )
        messages.success(request, f"Assigned {assigned_count} students to {target_section.name}.")
    except ValidationError as e:
        messages.error(request, str(e))

    return redirect('students:promotion_draft_preview', draft_id=draft.id)


@permission_required('manage_promotion')
@require_GET
def promotion_draft_export_csv_view(request, draft_id):
    """Download preview CSV (safe against formula injection, audited, role-restricted)."""
    draft = get_object_or_404(
        PromotionDraft.objects.select_related('source_year', 'target_year'),
        id=draft_id
    )

    items = draft.items.select_related(
        'student',
        'target_section__grade_level',
        'source_enrollment__section__grade_level'
    ).order_by('student__last_name', 'student__first_name', 'student__admission_number')

    output = io.StringIO()
    writer = csv.writer(output)

    headers = [
        "Admission Number", "First Name", "Last Name", "Current Grade",
        "Current Section", "Proposed Outcome", "Target Grade", "Target Section",
        "Flag", "Manual Override", "Override Reason"
    ]
    writer.writerow([sanitize_csv_cell(h) for h in headers])

    count = 0
    for item in items:
        count += 1
        src_grade = item.source_enrollment.section.grade_level.name if item.source_enrollment else ""
        src_sec = item.source_enrollment.section.name if item.source_enrollment else ""
        tgt_grade = item.target_section.grade_level.name if item.target_section else ""
        tgt_sec = item.target_section.name if item.target_section else ""

        row = [
            item.student.admission_number or "Pending",
            item.student.first_name,
            item.student.last_name,
            src_grade,
            src_sec,
            item.outcome,
            tgt_grade,
            tgt_sec,
            item.flag,
            "YES" if item.is_manual_override else "NO",
            item.override_reason or ""
        ]
        writer.writerow([sanitize_csv_cell(c) for c in row])

    # Record Audit Event
    record_audit_event(
        request=request,
        event_type='PROMOTION_PREVIEW_CSV_EXPORTED',
        actor=request.user,
        object_type='PromotionDraft',
        object_id=draft.id,
        metadata={
            'row_count': count,
            'source_year': draft.source_year.name,
            'target_year': draft.target_year.name,
        }
    )

    response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8')
    filename = f"promotion_preview_{draft.source_year.name.replace('/', '-')}_to_{draft.target_year.name.replace('/', '-')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@permission_required('execute_promotion')
@require_POST
def promotion_draft_execute_view(request, draft_id):
    """Step 3: Confirm and execute promotion draft atomically."""
    draft = get_object_or_404(
        PromotionDraft.objects.select_related('source_year', 'target_year'),
        id=draft_id
    )

    if draft.status != PromotionDraftStatus.OPEN:
        messages.error(request, "This promotion draft has already been executed or discarded.")
        return redirect('students:promotion_history')

    # Confirmation safety: require typing the target year name
    confirmed_year = request.POST.get('confirm_target_year', '').strip()
    if confirmed_year != draft.target_year.name.strip():
        messages.error(
            request,
            f"Confirmation failed: you must type the exact target academic year name ('{draft.target_year.name}')."
        )
        return redirect('students:promotion_draft_preview', draft_id=draft.id)

    try:
        run = execute_promotion(draft.id, actor=request.user)
        messages.success(
            request,
            f"Promotion executed successfully! Promoted: {run.promoted_count}, "
            f"Repeated: {run.repeated_count}, Graduated: {run.graduated_count}, "
            f"Withdrawn: {run.withdrawn_count}."
        )
        return redirect('students:promotion_run_detail', run_id=run.id)
    except ValidationError as e:
        messages.error(request, f"Execution refused: {str(e)}")
        return redirect('students:promotion_draft_preview', draft_id=draft.id)


@permission_required('view_promotion_history')
@require_GET
def promotion_run_detail_view(request, run_id):
    """Run detail page with executor, counts, per-student results table, and rollback action."""
    run = get_object_or_404(
        PromotionRun.objects.select_related('source_year', 'target_year', 'executed_by', 'rolled_back_by'),
        id=run_id
    )

    can_rollback, rollback_blockers = can_rollback_promotion(run)
    is_admin = (request.user.is_superuser or RoleCode.ADMIN in getattr(request.user, '_cached_role_codes', set())
                or request.user.roles.filter(code=RoleCode.ADMIN).exists())

    can_set_current = (
        not run.target_year.is_current
        and not run.is_rolled_back
        and user_has_permission(request.user, 'set_current_academic_year')
    )

    search = request.GET.get('q', '').strip()
    items_qs = run.items.select_related(
        'student',
        'source_enrollment__section__grade_level',
        'target_enrollment__section__grade_level'
    )
    if search:
        items_qs = items_qs.filter(
            Q(student__first_name__icontains=search) |
            Q(student__last_name__icontains=search) |
            Q(student__admission_number__icontains=search)
        )
    items_qs = items_qs.order_by('student__last_name', 'student__first_name', 'student__admission_number')

    paginator = Paginator(items_qs, 50)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    return render(request, 'students/promotion/run_detail.html', {
        'run': run,
        'page_obj': page_obj,
        'search': search,
        'can_rollback': can_rollback,
        'rollback_blockers': rollback_blockers,
        'is_admin': is_admin,
        'can_set_current': can_set_current,
    })


@permission_required('view_promotion_history')
@require_GET
def promotion_run_export_csv_view(request, run_id):
    """Download run results CSV."""
    run = get_object_or_404(
        PromotionRun.objects.select_related('source_year', 'target_year'),
        id=run_id
    )

    items = run.items.select_related(
        'student',
        'source_enrollment__section__grade_level',
        'target_enrollment__section__grade_level'
    ).order_by('student__last_name', 'student__first_name', 'student__admission_number')

    output = io.StringIO()
    writer = csv.writer(output)

    headers = [
        "Admission Number", "First Name", "Last Name", "Outcome",
        "Source Section", "Source Previous Status", "Target Section",
        "Target Status", "Previous Student Status", "New Student Status"
    ]
    writer.writerow([sanitize_csv_cell(h) for h in headers])

    count = 0
    for item in items:
        count += 1
        src_sec = item.source_enrollment.section.name if item.source_enrollment and item.source_enrollment.section else ""
        tgt_sec = item.target_enrollment.section.name if item.target_enrollment and item.target_enrollment.section else ""
        tgt_stat = item.target_enrollment.status if item.target_enrollment else ""

        row = [
            item.student.admission_number or "Pending",
            item.student.first_name,
            item.student.last_name,
            item.outcome,
            src_sec,
            item.source_previous_status,
            tgt_sec,
            tgt_stat,
            item.student_previous_status,
            item.student_new_status
        ]
        writer.writerow([sanitize_csv_cell(c) for c in row])

    # Record Audit Event
    record_audit_event(
        request=request,
        event_type='PROMOTION_RUN_CSV_EXPORTED',
        actor=request.user,
        object_type='PromotionRun',
        object_id=run.id,
        metadata={
            'row_count': count,
            'source_year': run.source_year.name,
            'target_year': run.target_year.name,
        }
    )

    response = HttpResponse(output.getvalue(), content_type='text/csv; charset=utf-8')
    filename = f"promotion_run_{run.source_year.name.replace('/', '-')}_to_{run.target_year.name.replace('/', '-')}.csv"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


@permission_required('set_current_academic_year')
@require_POST
def promotion_run_set_current_view(request, run_id):
    """Explicit action to set target year as current after a promotion run."""
    run = get_object_or_404(PromotionRun.objects.select_related('target_year'), id=run_id)

    if run.is_rolled_back:
        messages.error(request, "Cannot set target year of a rolled-back promotion run as current.")
        return redirect('students:promotion_run_detail', run_id=run.id)

    try:
        set_current_academic_year(run.target_year_id)
        record_audit_event(
            request=request,
            event_type='PROMOTION_SET_CURRENT_YEAR',
            actor=request.user,
            object_type='AcademicYear',
            object_id=run.target_year.id,
            metadata={'run_id': str(run.id), 'target_year': run.target_year.name}
        )
        messages.success(request, f"Academic Year {run.target_year.name} is now set as the active current year.")
    except ValidationError as e:
        messages.error(request, str(e))

    return redirect('students:promotion_run_detail', run_id=run.id)


@permission_required('rollback_promotion')
@require_POST
def promotion_run_rollback_view(request, run_id):
    """Roll back the most recent promotion run (Admin only)."""
    run = get_object_or_404(PromotionRun, id=run_id)
    reason = request.POST.get('rollback_reason', '').strip()

    if not reason:
        messages.error(request, "A reason is strictly required to roll back a promotion run.")
        return redirect('students:promotion_run_detail', run_id=run.id)

    try:
        rollback_promotion(run_id_or_obj=run, actor=request.user, reason=reason, request=request)
        messages.success(
            request,
            f"Promotion run for {run.source_year.name} -> {run.target_year.name} successfully rolled back."
        )
    except ValidationError as e:
        messages.error(request, f"Rollback refused: {str(e)}")

    return redirect('students:promotion_run_detail', run_id=run.id)

from django.urls import path
from .views import (
    StudentDirectoryView, SectionRosterView, StudentProfileView,
    CreateParentAccountView, AdmissionWizardView, StudentStatusUpdateView, ExportStudentsCSVView,
    PendingOverridesView, DecideOverrideRequestView,
    ServeStudentDocumentView, ServeStudentPhotoView,
    UploadStudentDocumentView, ReplaceStudentDocumentView, ArchiveStudentDocumentView,
    UploadStudentPhotoView
)
from . import promotion_views
from . import lifecycle_views

app_name = 'students'

urlpatterns = [
    path('', StudentDirectoryView.as_view(), name='directory'),
    path('admission/wizard/', AdmissionWizardView.as_view(), name='admission_wizard'),
    path('overrides/', PendingOverridesView.as_view(), name='pending_overrides'),
    path('overrides/<uuid:pk>/decide/', DecideOverrideRequestView.as_view(), name='decide_override'),
    path('export/csv/', ExportStudentsCSVView.as_view(), name='export_csv'),
    path('section/<uuid:pk>/roster/', SectionRosterView.as_view(), name='section_roster'),

    # Promotion Engine Routes (Stage 5)
    path('promotion/', promotion_views.promotion_history_view, name='promotion_history'),
    path('promotion/new/', promotion_views.promotion_start_view, name='promotion_start'),
    path('promotion/check-years/', promotion_views.promotion_check_years_htmx, name='promotion_check_years'),
    path('promotion/drafts/<uuid:draft_id>/', promotion_views.promotion_draft_preview_view, name='promotion_draft_preview'),
    path('promotion/drafts/<uuid:draft_id>/refresh/', promotion_views.promotion_draft_refresh_view, name='promotion_draft_refresh'),
    path('promotion/drafts/<uuid:draft_id>/discard/', promotion_views.promotion_draft_discard_view, name='promotion_draft_discard'),
    path('promotion/drafts/<uuid:draft_id>/items/<uuid:student_id>/', promotion_views.promotion_draft_item_update_htmx, name='promotion_draft_item_update'),
    path('promotion/drafts/<uuid:draft_id>/bulk-assign/', promotion_views.promotion_draft_bulk_assign_htmx, name='promotion_draft_bulk_assign'),
    path('promotion/drafts/<uuid:draft_id>/export-csv/', promotion_views.promotion_draft_export_csv_view, name='promotion_draft_export_csv'),
    path('promotion/drafts/<uuid:draft_id>/execute/', promotion_views.promotion_draft_execute_view, name='promotion_draft_execute'),
    path('promotion/runs/<uuid:run_id>/', promotion_views.promotion_run_detail_view, name='promotion_run_detail'),
    path('promotion/runs/<uuid:run_id>/export-csv/', promotion_views.promotion_run_export_csv_view, name='promotion_run_export_csv'),
    path('promotion/runs/<uuid:run_id>/set-current/', promotion_views.promotion_run_set_current_view, name='promotion_run_set_current'),
    path('promotion/runs/<uuid:run_id>/rollback/', promotion_views.promotion_run_rollback_view, name='promotion_run_rollback'),

    # Student Lifecycle & Governance Routes (Stage 6)
    path('audit/', lifecycle_views.StudentAuditLogView.as_view(), name='audit_log'),
    path('audit/export-csv/', lifecycle_views.ExportStudentAuditCSVView.as_view(), name='export_audit_csv'),
    path('reports/', lifecycle_views.LifecycleReportsHubView.as_view(), name='reports_hub'),
    path('reports/export-csv/', lifecycle_views.ExportLifecycleReportCSVView.as_view(), name='export_reports_csv'),
    path('reports/export-pdf/', lifecycle_views.ExportLifecycleReportPDFView.as_view(), name='export_reports_pdf'),
    path('<uuid:pk>/lifecycle-action/', lifecycle_views.StudentLifecycleActionView.as_view(), name='lifecycle_action'),
    path('<uuid:pk>/check-attendance-impact/', lifecycle_views.CheckEffectiveDateAttendanceImpactView.as_view(), name='check_attendance_impact'),

    path('<uuid:pk>/', StudentProfileView.as_view(), name='profile'),
    path('<uuid:pk>/status/', StudentStatusUpdateView.as_view(), name='update_status'),
    path('guardians/<uuid:guardian_id>/create-parent/', CreateParentAccountView.as_view(), name='create_parent_account'),
    path('<uuid:pk>/documents/<uuid:doc_id>/download/', ServeStudentDocumentView.as_view(), name='download_document'),
    path('<uuid:pk>/documents/upload/', UploadStudentDocumentView.as_view(), name='upload_document'),
    path('<uuid:pk>/documents/<uuid:doc_id>/replace/', ReplaceStudentDocumentView.as_view(), name='replace_document'),
    path('<uuid:pk>/documents/<uuid:doc_id>/archive/', ArchiveStudentDocumentView.as_view(), name='archive_document'),
    path('<uuid:pk>/photo/', ServeStudentPhotoView.as_view(), name='serve_photo'),
    path('<uuid:pk>/photo/upload/', UploadStudentPhotoView.as_view(), name='upload_photo'),
]



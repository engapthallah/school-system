from django.urls import path
from .views import (
    StudentDirectoryView, SectionRosterView, StudentProfileView,
    CreateParentAccountView, AdmissionWizardView, StudentStatusUpdateView, ExportStudentsCSVView,
    PendingOverridesView, DecideOverrideRequestView,
    ServeStudentDocumentView, ServeStudentPhotoView,
    UploadStudentDocumentView, ReplaceStudentDocumentView, ArchiveStudentDocumentView,
    UploadStudentPhotoView
)

app_name = 'students'

urlpatterns = [
    path('', StudentDirectoryView.as_view(), name='directory'),
    path('admission/wizard/', AdmissionWizardView.as_view(), name='admission_wizard'),
    path('overrides/', PendingOverridesView.as_view(), name='pending_overrides'),
    path('overrides/<uuid:pk>/decide/', DecideOverrideRequestView.as_view(), name='decide_override'),
    path('export/csv/', ExportStudentsCSVView.as_view(), name='export_csv'),
    path('section/<uuid:pk>/roster/', SectionRosterView.as_view(), name='section_roster'),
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



from django.urls import path
from .views import (
    StudentDirectoryView, SectionRosterView, StudentProfileView,
    CreateParentAccountView, AdmissionWizardView, StudentStatusUpdateView, ExportStudentsCSVView,
    PendingOverridesView, DecideOverrideRequestView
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
]


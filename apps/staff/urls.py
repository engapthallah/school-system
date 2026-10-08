from django.urls import path
from apps.staff import views

app_name = 'staff'

urlpatterns = [
    # Staff Directory & CRUD
    path('', views.StaffDirectoryView.as_view(), name='directory'),
    path('create/', views.StaffCreateView.as_view(), name='create'),
    path('export/csv/', views.StaffExportCSVView.as_view(), name='export_csv'),
    path('<uuid:pk>/', views.StaffProfileView.as_view(), name='profile'),
    path('<uuid:pk>/edit/', views.StaffUpdateView.as_view(), name='edit'),
    path('<uuid:pk>/status/', views.StaffStatusUpdateView.as_view(), name='update_status'),
    path('<uuid:pk>/reinstate/', views.StaffReinstateView.as_view(), name='reinstate'),
    path('<uuid:pk>/photo/', views.ServeStaffPhotoView.as_view(), name='serve_photo'),
    path('<uuid:pk>/photo/upload/', views.UploadStaffPhotoView.as_view(), name='upload_photo'),

    # Staff Documents
    path('<uuid:pk>/documents/upload/', views.UploadStaffDocumentView.as_view(), name='upload_document'),
    path('<uuid:staff_pk>/documents/<uuid:doc_pk>/archive/', views.ArchiveStaffDocumentView.as_view(), name='archive_document'),
    path('<uuid:staff_pk>/documents/<uuid:doc_pk>/download/', views.ServeStaffDocumentView.as_view(), name='serve_document'),

    # Staff Login Account Management
    path('<uuid:pk>/login/create/', views.StaffCreateLoginView.as_view(), name='create_login'),
    path('<uuid:pk>/link-account/', views.LinkStaffUserAccountView.as_view(), name='link_account'),
    path('<uuid:pk>/roles/change/', views.StaffChangeRolesView.as_view(), name='change_roles'),
    path('<uuid:pk>/deactivate-user/', views.StaffDeactivateUserView.as_view(), name='deactivate_user'),

    # Reports
    path('reports/', views.StaffReportsHubView.as_view(), name='reports'),
    path('reports/distribution/csv/', views.ExportDistributionReportCSVView.as_view(), name='export_distribution_csv'),
    path('reports/workload/csv/', views.ExportWorkloadReportCSVView.as_view(), name='export_workload_csv'),
    path('reports/unassigned-sections/csv/', views.ExportUnassignedSectionsReportCSVView.as_view(), name='export_unassigned_sections_csv'),
    path('reports/unassigned/csv/', views.ExportUnassignedSectionsReportCSVView.as_view(), name='export_unassigned_csv'),

    # Assignments
    path('assignments/', views.StaffAssignmentsView.as_view(), name='assignments'),
    path('assignments/assign-class-teacher/', views.AssignClassTeacherView.as_view(), name='assign_class_teacher'),
    path('assignments/assign-subject-teacher/', views.AssignSubjectTeacherView.as_view(), name='assign_subject_teacher'),
    path('assignments/assign-all-subjects/', views.AssignAllSubjectsView.as_view(), name='assign_all_subjects'),
    path('assignments/end/<uuid:pk>/', views.EndAssignmentView.as_view(), name='end_assignment'),
    path('assignments/copy-preview/', views.CopyAssignmentsPreviewView.as_view(), name='copy_assignments_preview'),
    path('assignments/copy-confirm/', views.CopyAssignmentsConfirmView.as_view(), name='copy_assignments_confirm'),

    # Teacher specific pages
    path('my-classes/', views.TeacherMyClassesView.as_view(), name='my_classes'),
    path('my-profile/', views.TeacherMyProfileView.as_view(), name='my_profile'),
]

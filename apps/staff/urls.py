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
    path('<uuid:pk>/photo/', views.ServeStaffPhotoView.as_view(), name='serve_photo'),
    path('<uuid:pk>/photo/upload/', views.UploadStaffPhotoView.as_view(), name='upload_photo'),

    # Staff Login Account Management (Admin only)
    path('<uuid:pk>/login/create/', views.StaffCreateLoginView.as_view(), name='create_login'),
    path('<uuid:pk>/roles/change/', views.StaffChangeRolesView.as_view(), name='change_roles'),
    path('<uuid:pk>/deactivate-user/', views.StaffDeactivateUserView.as_view(), name='deactivate_user'),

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

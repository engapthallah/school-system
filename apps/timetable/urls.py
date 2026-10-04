from django.urls import path
from apps.timetable import views

app_name = 'timetable'

urlpatterns = [
    # Dashboard / Hub
    path('', views.TimetableHomeView.as_view(), name='home'),

    # Setup
    path('setup/teaching-days/', views.TeachingDaysSetupView.as_view(), name='teaching_days'),
    path('setup/periods/', views.PeriodsSetupView.as_view(), name='periods'),
    path('setup/periods/generate/', views.PeriodGeneratorView.as_view(), name='period_generator'),
    path('setup/weekly-loads/', views.WeeklyLoadsSetupView.as_view(), name='weekly_loads'),

    # Sections
    path('sections/', views.SectionListView.as_view(), name='sections'),
    path('section/<uuid:pk>/', views.SectionDetailView.as_view(), name='section_detail'),
    path('section/<uuid:pk>/print/', views.SectionPrintView.as_view(), name='section_print'),
    path('section/<uuid:pk>/cell/<int:weekday>/<uuid:period_id>/', views.SectionCellModalView.as_view(), name='section_cell_modal'),
    path('section/<uuid:pk>/place/', views.SectionPlaceEntryView.as_view(), name='section_place'),
    path('section/<uuid:pk>/move/', views.SectionMoveEntryView.as_view(), name='section_move'),
    path('section/<uuid:pk>/remove/', views.SectionRemoveEntryView.as_view(), name='section_remove'),
    path('section/<uuid:pk>/clear/', views.SectionClearTimetableView.as_view(), name='section_clear'),
    path('section/<uuid:pk>/copy/', views.SectionCopyTimetableView.as_view(), name='section_copy'),
    path('section/<uuid:pk>/export/csv/', views.SectionExportCsvView.as_view(), name='section_export_csv'),

    # Teachers
    path('teacher/<uuid:pk>/', views.TeacherDetailView.as_view(), name='teacher_detail'),
    path('teacher/<uuid:pk>/export/csv/', views.TeacherExportCsvView.as_view(), name='teacher_export_csv'),
    path('teachers/workload/', views.TeacherWorkloadView.as_view(), name='teacher_workload'),

    # My Timetable (Teacher self-service)
    path('my/', views.TeacherMyTimetableView.as_view(), name='my_timetable'),

    # Attention Needed
    path('attention/', views.AttentionListView.as_view(), name='attention'),
]

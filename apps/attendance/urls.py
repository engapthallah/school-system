from django.urls import path
from . import views

app_name = 'attendance'

urlpatterns = [
    path('', views.DashboardView.as_view(), name='dashboard'),
    path('today/', views.TeacherTodayView.as_view(), name='today'),
    path('section/<uuid:section_id>/<str:date_str>/', views.TakeAttendanceView.as_view(), name='take'),
    path('section/<uuid:section_id>/<str:date_str>/mark/', views.MarkStudentHTMXView.as_view(), name='mark_student'),
    path('section/<uuid:section_id>/<str:date_str>/mark-all/', views.MarkAllHTMXView.as_view(), name='mark_all'),
    path('section/<uuid:section_id>/<str:date_str>/refresh-roster/', views.RefreshRosterHTMXView.as_view(), name='refresh_roster'),
    path('section/<uuid:section_id>/<str:date_str>/submit/', views.SubmitAttendanceView.as_view(), name='submit'),
    path('record/<uuid:record_id>/correct/', views.CorrectRecordView.as_view(), name='correct_record'),
    path('section/<uuid:section_id>/report/', views.SectionReportView.as_view(), name='section_report'),
    path('section/<uuid:section_id>/report/csv/', views.SectionReportCSVView.as_view(), name='section_report_csv'),
    path('concerns/', views.ConcernsView.as_view(), name='concerns'),
    path('concerns/csv/', views.ConcernsCSVView.as_view(), name='concerns_csv'),
    path('closures/', views.ClosuresListView.as_view(), name='closures'),
    path('closures/<uuid:closure_id>/deactivate/', views.ClosureDeactivateView.as_view(), name='closure_deactivate'),
    path('student/<uuid:student_id>/tab/', views.StudentAttendanceTabView.as_view(), name='student_attendance_tab'),
    path('student/<uuid:student_id>/attendance-tab/', views.StudentAttendanceTabView.as_view(), name='student_tab'),
]

from .staff_urls import urlpatterns as staff_urlpatterns
urlpatterns += staff_urlpatterns


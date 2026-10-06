from django.urls import path
from . import staff_views

urlpatterns = [
    path('staff/', staff_views.StaffDashboardView.as_view(), name='staff_dashboard'),
    path('staff/special-day/', staff_views.StaffOpenSpecialDayView.as_view(), name='staff_open_special_day'),
    path('staff/report/', staff_views.StaffRangeReportView.as_view(), name='staff_range_report'),
    path('staff/report/csv/', staff_views.StaffRangeReportCSVView.as_view(), name='staff_range_report_csv'),
    path('staff/concerns/', staff_views.StaffConcernsView.as_view(), name='staff_concerns'),
    path('staff/concerns/csv/', staff_views.StaffConcernsCSVView.as_view(), name='staff_concerns_csv'),
    path('staff/member/<uuid:pk>/', staff_views.StaffMemberAttendanceView.as_view(), name='staff_member_attendance'),
    path('staff/member/<uuid:pk>/tab/', staff_views.StaffAttendanceProfileTabView.as_view(), name='staff_member_tab'),
    path('staff/record/<uuid:record_id>/correct/', staff_views.StaffCorrectRecordView.as_view(), name='staff_correct_record'),
    path('staff/<str:date_str>/<uuid:shift_id>/', staff_views.StaffTakeAttendanceView.as_view(), name='staff_take_attendance'),
    path('staff/<str:date_str>/<uuid:shift_id>/mark/<uuid:staff_id>/', staff_views.StaffMarkHTMXView.as_view(), name='staff_mark_htmx'),
    path('staff/<str:date_str>/<uuid:shift_id>/mark-all/', staff_views.StaffMarkAllHTMXView.as_view(), name='staff_mark_all_htmx'),
    path('staff/<str:date_str>/<uuid:shift_id>/refresh-roster/', staff_views.StaffRefreshRosterHTMXView.as_view(), name='staff_refresh_roster_htmx'),
    path('staff/<str:date_str>/<uuid:shift_id>/submit/', staff_views.StaffSubmitView.as_view(), name='staff_submit'),
    path('my/', staff_views.MyAttendanceView.as_view(), name='my_attendance'),
]

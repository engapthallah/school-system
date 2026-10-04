from django.contrib import admin
from django.urls import path, include

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/', include('apps.accounts.urls', namespace='accounts')),
    path('academics/', include('apps.academics.urls', namespace='academics')),
    path('students/', include('apps.students.urls', namespace='students')),
    path('staff/', include('apps.staff.urls', namespace='staff')),
    path('timetable/', include('apps.timetable.urls', namespace='timetable')),
    path('attendance/', include('apps.attendance.urls', namespace='attendance')),
    path('', include('apps.core.urls', namespace='core')),
]

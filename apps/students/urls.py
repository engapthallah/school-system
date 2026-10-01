from django.urls import path
from .views import StudentDirectoryView, SectionRosterView, StudentProfileView, CreateParentAccountView

app_name = 'students'

urlpatterns = [
    path('', StudentDirectoryView.as_view(), name='directory'),
    path('section/<uuid:pk>/roster/', SectionRosterView.as_view(), name='section_roster'),
    path('<uuid:pk>/', StudentProfileView.as_view(), name='profile'),
    path('guardians/<uuid:guardian_id>/create-parent/', CreateParentAccountView.as_view(), name='create_parent_account'),
]

from django.urls import path
from .views import (
    AcademicSetupHubView, SetCurrentYearView, CopySectionsView,
    AcademicYearCreateView, TermCreateView, GradeLevelCreateView, SectionCreateView, SubjectCreateView
)

app_name = 'academics'

urlpatterns = [
    path('', AcademicSetupHubView.as_view(), name='hub'),
    path('years/create/', AcademicYearCreateView.as_view(), name='create_academic_year'),
    path('years/<uuid:year_id>/set-current/', SetCurrentYearView.as_view(), name='set_current_year'),
    path('terms/create/', TermCreateView.as_view(), name='create_term'),
    path('grade-levels/create/', GradeLevelCreateView.as_view(), name='create_grade_level'),
    path('sections/create/', SectionCreateView.as_view(), name='create_section'),
    path('sections/copy/', CopySectionsView.as_view(), name='copy_sections'),
    path('subjects/create/', SubjectCreateView.as_view(), name='create_subject'),
]


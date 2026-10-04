from django.urls import path
from .views import (
    AcademicSetupHubView, SetCurrentYearView, CopySectionsView,
    AcademicYearCreateView, AcademicYearUpdateView, AcademicYearArchiveView,
    TermCreateView, TermUpdateView, TermArchiveView,
    GradeLevelCreateView, GradeLevelUpdateView, GradeLevelArchiveView,
    SectionCreateView, SectionUpdateView, SectionArchiveView,
    SubjectCreateView, SubjectUpdateView, SubjectArchiveView,
    ShiftCreateView, ShiftUpdateView, ShiftArchiveView
)

app_name = 'academics'

urlpatterns = [
    path('', AcademicSetupHubView.as_view(), name='hub'),

    # Academic Years
    path('years/create/', AcademicYearCreateView.as_view(), name='create_academic_year'),
    path('years/<uuid:pk>/edit/', AcademicYearUpdateView.as_view(), name='edit_academic_year'),
    path('years/<uuid:pk>/archive/', AcademicYearArchiveView.as_view(), name='archive_academic_year'),
    path('years/<uuid:year_id>/set-current/', SetCurrentYearView.as_view(), name='set_current_year'),

    # Terms
    path('terms/create/', TermCreateView.as_view(), name='create_term'),
    path('terms/<uuid:pk>/edit/', TermUpdateView.as_view(), name='edit_term'),
    path('terms/<uuid:pk>/archive/', TermArchiveView.as_view(), name='archive_term'),

    # Grade Levels
    path('grade-levels/create/', GradeLevelCreateView.as_view(), name='create_grade_level'),
    path('grade-levels/<uuid:pk>/edit/', GradeLevelUpdateView.as_view(), name='edit_grade_level'),
    path('grade-levels/<uuid:pk>/archive/', GradeLevelArchiveView.as_view(), name='archive_grade_level'),

    # Shifts
    path('shifts/create/', ShiftCreateView.as_view(), name='create_shift'),
    path('shifts/<uuid:pk>/edit/', ShiftUpdateView.as_view(), name='edit_shift'),
    path('shifts/<uuid:pk>/archive/', ShiftArchiveView.as_view(), name='archive_shift'),

    # Sections
    path('sections/create/', SectionCreateView.as_view(), name='create_section'),
    path('sections/<uuid:pk>/edit/', SectionUpdateView.as_view(), name='edit_section'),
    path('sections/<uuid:pk>/archive/', SectionArchiveView.as_view(), name='archive_section'),
    path('sections/copy/', CopySectionsView.as_view(), name='copy_sections'),

    # Subjects
    path('subjects/create/', SubjectCreateView.as_view(), name='create_subject'),
    path('subjects/<uuid:pk>/edit/', SubjectUpdateView.as_view(), name='edit_subject'),
    path('subjects/<uuid:pk>/archive/', SubjectArchiveView.as_view(), name='archive_subject'),
]



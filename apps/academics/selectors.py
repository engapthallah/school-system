from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject, Shift


def get_current_academic_year():
    """Retrieve the currently active AcademicYear or None."""
    return AcademicYear.objects.filter(is_current=True).first()


def get_academic_setup_summary():
    """Retrieve structure summary counts for the Academic Setup Hub (Zero student data)."""
    current_year = get_current_academic_year()
    
    return {
        'total_years': AcademicYear.objects.count(),
        'current_year': current_year,
        'total_terms': Term.objects.filter(academic_year=current_year).count() if current_year else 0,
        'total_grade_levels': GradeLevel.objects.filter(is_active=True).count(),
        'total_sections': Section.objects.filter(academic_year=current_year, is_active=True).count() if current_year else 0,
        'total_subjects': Subject.objects.filter(is_active=True).count(),
        'total_shifts': Shift.objects.filter(is_active=True).count(),
    }


def get_all_academic_years():
    return AcademicYear.objects.all()


def get_all_grade_levels():
    return GradeLevel.objects.all()


def get_all_shifts():
    return Shift.objects.all()


def get_sections_for_year(academic_year):
    return Section.objects.filter(academic_year=academic_year).select_related('grade_level', 'shift')

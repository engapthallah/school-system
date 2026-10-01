from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin
from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject, GradeLevelSubject


@admin.register(AcademicYear)
class AcademicYearAdmin(SimpleHistoryAdmin):
    list_display = ('name', 'start_date', 'end_date', 'is_current')
    list_filter = ('is_current',)
    search_fields = ('name',)


@admin.register(Term)
class TermAdmin(SimpleHistoryAdmin):
    list_display = ('name', 'academic_year', 'order', 'start_date', 'end_date')
    list_filter = ('academic_year',)
    ordering = ('academic_year', 'order')


@admin.register(GradeLevel)
class GradeLevelAdmin(SimpleHistoryAdmin):
    list_display = ('name', 'short_code', 'order', 'is_active', 'is_final_level', 'min_age_years', 'max_age_years')
    list_filter = ('is_active', 'is_final_level')
    ordering = ('order',)

    def get_readonly_fields(self, request, obj=None):
        if obj:  # Editing an existing instance: short_code is immutable
            return self.readonly_fields + ('short_code',)
        return self.readonly_fields


@admin.register(Section)
class SectionAdmin(SimpleHistoryAdmin):
    list_display = ('name', 'grade_level', 'academic_year', 'capacity', 'is_active')
    list_filter = ('academic_year', 'grade_level', 'is_active')
    search_fields = ('name', 'grade_level__name')


@admin.register(Subject)
class SubjectAdmin(SimpleHistoryAdmin):
    list_display = ('name', 'code', 'is_active')
    search_fields = ('name', 'code')


@admin.register(GradeLevelSubject)
class GradeLevelSubjectAdmin(admin.ModelAdmin):
    list_display = ('grade_level', 'subject', 'is_mandatory')
    list_filter = ('grade_level', 'is_mandatory')

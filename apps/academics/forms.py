from django import forms
from apps.academics.models import AcademicYear, Term, GradeLevel, Section, Subject


class AcademicYearForm(forms.ModelForm):
    class Meta:
        model = AcademicYear
        fields = ['name', 'start_date', 'end_date', 'is_current']
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'end_date': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'name': forms.TextInput(attrs={'class': 'input-field'}),
        }


class TermForm(forms.ModelForm):
    class Meta:
        model = Term
        fields = ['academic_year', 'name', 'order', 'start_date', 'end_date']
        widgets = {
            'start_date': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'end_date': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'name': forms.TextInput(attrs={'class': 'input-field'}),
            'order': forms.NumberInput(attrs={'class': 'input-field'}),
            'academic_year': forms.Select(attrs={'class': 'input-field'}),
        }


class GradeLevelForm(forms.ModelForm):
    class Meta:
        model = GradeLevel
        fields = ['name', 'short_code', 'order', 'is_active', 'is_final_level', 'min_age_years', 'max_age_years']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'input-field'}),
            'short_code': forms.TextInput(attrs={'class': 'input-field'}),
            'order': forms.NumberInput(attrs={'class': 'input-field'}),
            'min_age_years': forms.NumberInput(attrs={'class': 'input-field'}),
            'max_age_years': forms.NumberInput(attrs={'class': 'input-field'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            # Exclude short_code from editing once created (immutable short_code rule)
            self.fields['short_code'].widget.attrs['readonly'] = True
            self.fields['short_code'].help_text = "short_code is immutable once created."


class SectionForm(forms.ModelForm):
    class Meta:
        model = Section
        fields = ['grade_level', 'academic_year', 'name', 'capacity', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'input-field'}),
            'capacity': forms.NumberInput(attrs={'class': 'input-field'}),
            'grade_level': forms.Select(attrs={'class': 'input-field'}),
            'academic_year': forms.Select(attrs={'class': 'input-field'}),
        }


class SubjectForm(forms.ModelForm):
    class Meta:
        model = Subject
        fields = ['name', 'code', 'is_active']
        widgets = {
            'name': forms.TextInput(attrs={'class': 'input-field'}),
            'code': forms.TextInput(attrs={'class': 'input-field'}),
        }

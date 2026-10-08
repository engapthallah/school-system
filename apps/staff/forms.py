from django import forms
from django.core.exceptions import ValidationError
from apps.staff.models import (
    StaffMember, Position, StaffEmploymentType, StaffStatus
)
from apps.academics.models import Shift, Subject
from apps.accounts.utils import normalize_phone_number


class StaffMemberForm(forms.ModelForm):
    shifts = forms.ModelMultipleChoiceField(
        queryset=Shift.objects.filter(is_active=True).order_by('order'),
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-checkbox rounded text-indigo-600'}),
        required=False
    )
    specialisations = forms.ModelMultipleChoiceField(
        queryset=Subject.objects.filter(is_active=True).order_by('name'),
        widget=forms.CheckboxSelectMultiple(attrs={'class': 'form-checkbox rounded text-indigo-600'}),
        required=False
    )
    acknowledged_duplicates = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={'class': 'form-checkbox rounded text-amber-600'})
    )

    class Meta:
        model = StaffMember
        fields = [
            'first_name', 'middle_name', 'last_name', 'preferred_name',
            'gender', 'date_of_birth', 'national_id_number',
            'phone_number', 'alternate_phone', 'email', 'home_address',
            'position', 'employment_type', 'hire_date',
            'shifts', 'specialisations', 'qualification',
            'emergency_contact_name', 'emergency_contact_phone', 'emergency_contact_relationship',
            'internal_notes'
        ]
        widgets = {
            'date_of_birth': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'hire_date': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'first_name': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'First Name'}),
            'middle_name': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Middle Name'}),
            'last_name': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Last Name'}),
            'preferred_name': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Preferred Name'}),
            'gender': forms.Select(attrs={'class': 'input-field'}),
            'national_id_number': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'National ID / Passport'}),
            'phone_number': forms.TextInput(attrs={'class': 'input-field', 'placeholder': '+252 61 XXXXXXX'}),
            'alternate_phone': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Alternate phone'}),
            'email': forms.EmailInput(attrs={'class': 'input-field', 'placeholder': 'email@example.com'}),
            'home_address': forms.Textarea(attrs={'class': 'input-field', 'rows': 2, 'placeholder': 'Home Address'}),
            'position': forms.Select(attrs={'class': 'input-field'}),
            'employment_type': forms.Select(attrs={'class': 'input-field'}),
            'qualification': forms.Textarea(attrs={'class': 'input-field', 'rows': 2, 'placeholder': 'Qualifications, degrees, certifications'}),
            'emergency_contact_name': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Full Name'}),
            'emergency_contact_phone': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Phone number'}),
            'emergency_contact_relationship': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'Relationship (e.g. Spouse, Brother)'}),
            'internal_notes': forms.Textarea(attrs={'class': 'input-field', 'rows': 2, 'placeholder': 'Internal administrative notes'}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.phone_warning = None

        self.fields['position'].queryset = Position.objects.filter(is_active=True).order_by('order', 'title')

        # Restrict national_id_number editing to Admin only
        is_admin = user and (user.is_superuser or user.roles.filter(code='ADMIN').exists())
        if not is_admin:
            if 'national_id_number' in self.fields:
                self.fields['national_id_number'].disabled = True

    def clean_phone_number(self):
        import phonenumbers
        phone = self.cleaned_data.get('phone_number', '').strip()
        if not phone:
            raise ValidationError("Phone number is required.")

        from django.conf import settings
        default_region = getattr(settings, 'DEFAULT_PHONE_REGION', 'SO')
        normalized = normalize_phone_number(phone, default_region=default_region)
        try:
            parsed = phonenumbers.parse(normalized, None)
            if not phonenumbers.is_valid_number(parsed) and phonenumbers.is_possible_number(parsed):
                self.phone_warning = "Phone number is possible but failed strict validity check."
        except Exception:
            pass

        return normalized


class StaffStatusChangeForm(forms.Form):
    new_status = forms.ChoiceField(
        choices=StaffStatus.choices,
        widget=forms.Select(attrs={'class': 'input-field'})
    )
    separation_reason = forms.ChoiceField(
        choices=[('', '-- Select Separation Reason --'),
            ('RESIGNED', 'Resigned'),
            ('TERMINATED', 'Terminated'),
            ('RETIRED', 'Retired'),
            ('CONTRACT_ENDED', 'Contract Ended')
        ],
        required=False,
        widget=forms.Select(attrs={'class': 'input-field'})
    )
    effective_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={'type': 'date', 'class': 'input-field'})
    )
    reason = forms.CharField(
        required=True,
        widget=forms.Textarea(attrs={'class': 'input-field', 'rows': 3, 'placeholder': 'Reason for status transition...'})
    )

from django import forms
from apps.students.models import Student, Guardian, StudentGuardian, Enrollment, StudentDocument


class StudentForm(forms.ModelForm):
    class Meta:
        model = Student
        fields = [
            'first_name', 'middle_name', 'last_name', 'preferred_name',
            'date_of_birth', 'gender', 'home_address', 'previous_school',
            'admission_date', 'notes', 'medical_alerts'
        ]
        widgets = {
            'date_of_birth': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'admission_date': forms.DateInput(attrs={'type': 'date', 'class': 'input-field'}),
            'first_name': forms.TextInput(attrs={'class': 'input-field'}),
            'middle_name': forms.TextInput(attrs={'class': 'input-field'}),
            'last_name': forms.TextInput(attrs={'class': 'input-field'}),
            'preferred_name': forms.TextInput(attrs={'class': 'input-field'}),
            'gender': forms.Select(attrs={'class': 'input-field'}),
            'home_address': forms.Textarea(attrs={'class': 'input-field', 'rows': 3}),
            'previous_school': forms.TextInput(attrs={'class': 'input-field'}),
            'notes': forms.Textarea(attrs={'class': 'input-field', 'rows': 2}),
            'medical_alerts': forms.Textarea(attrs={'class': 'input-field', 'rows': 2}),
        }


class GuardianForm(forms.ModelForm):
    class Meta:
        model = Guardian
        fields = ['full_name', 'phone_number', 'alternate_phone', 'email', 'occupation', 'address', 'national_id_number']
        widgets = {
            'full_name': forms.TextInput(attrs={'class': 'input-field'}),
            'phone_number': forms.TextInput(attrs={'class': 'input-field', 'placeholder': 'e.g. +252615000000'}),
            'alternate_phone': forms.TextInput(attrs={'class': 'input-field'}),
            'email': forms.EmailInput(attrs={'class': 'input-field'}),
            'occupation': forms.TextInput(attrs={'class': 'input-field'}),
            'address': forms.Textarea(attrs={'class': 'input-field', 'rows': 2}),
            'national_id_number': forms.TextInput(attrs={'class': 'input-field'}),
        }

    def clean_phone_number(self):
        import phonenumbers
        from apps.accounts.utils import normalize_phone_number
        phone = self.cleaned_data.get('phone_number', '').strip()
        if not phone:
            raise forms.ValidationError("Phone number is required.")
        normalized = normalize_phone_number(phone)
        try:
            parsed = phonenumbers.parse(normalized, None)
            if not phonenumbers.is_valid_number(parsed) and phonenumbers.is_possible_number(parsed):
                self.phone_warning = "Phone number is possible but failed strict validity check."
        except Exception:
            pass
        return normalized

    def clean_alternate_phone(self):
        import phonenumbers
        from apps.accounts.utils import normalize_phone_number
        phone = self.cleaned_data.get('alternate_phone', '').strip()
        if not phone:
            return ""
        normalized = normalize_phone_number(phone)
        try:
            parsed = phonenumbers.parse(normalized, None)
            if not phonenumbers.is_valid_number(parsed) and phonenumbers.is_possible_number(parsed):
                self.alternate_phone_warning = "Alternate phone number is possible but failed strict validity check."
        except Exception:
            pass
        return normalized

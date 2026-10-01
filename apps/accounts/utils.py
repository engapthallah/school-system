import phonenumbers
from django.conf import settings
from django.core.exceptions import ValidationError


def normalize_phone_number(raw_phone):
    """Normalize phone number to E.164 format using phonenumbers library and default region."""
    if not raw_phone:
        return ""
    raw_phone = str(raw_phone).strip()
    default_region = getattr(settings, 'DEFAULT_PHONE_REGION', 'SO')
    try:
        parsed = phonenumbers.parse(raw_phone, default_region)
        if not phonenumbers.is_valid_number(parsed):
            raise ValidationError(f"Invalid phone number format: '{raw_phone}'")
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        raise ValidationError(f"Could not parse phone number: '{raw_phone}'")

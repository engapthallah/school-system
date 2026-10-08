import logging
import phonenumbers
from django.conf import settings
from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)


def mask_phone_number(phone):
    """Mask all but the last 3 digits of a phone number for secure logging."""
    if not phone:
        return ""
    p = str(phone).strip()
    if len(p) <= 3:
        return "***"
    return f"{'*' * (len(p) - 3)}{p[-3:]}"


def normalize_phone_number(raw_phone, default_region=None):
    """Normalize phone number to E.164 format using phonenumbers library and DEFAULT_PHONE_REGION."""
    if not raw_phone:
        return ""

    cleaned = str(raw_phone).strip()
    if cleaned.startswith('00'):
        cleaned = '+' + cleaned[2:]

    region = default_region or getattr(settings, 'DEFAULT_PHONE_REGION', 'SO')

    try:
        parsed = phonenumbers.parse(cleaned, region)
    except phonenumbers.NumberParseException as e:
        masked = mask_phone_number(raw_phone)
        raise ValidationError(f"Could not parse phone number '{masked}': {str(e)}")

    is_valid = phonenumbers.is_valid_number(parsed)
    is_possible = phonenumbers.is_possible_number(parsed)

    if not is_valid:
        if is_possible:
            masked = mask_phone_number(raw_phone)
            logger.warning(f"Phone number '{masked}' is possible but failed strict validity check. Formatting to E.164.")
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        else:
            masked = mask_phone_number(raw_phone)
            raise ValidationError(f"Invalid phone number format: '{masked}'")

    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


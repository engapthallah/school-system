import logging
import phonenumbers
from django.conf import settings
from django.core.exceptions import ValidationError

logger = logging.getLogger(__name__)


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
        raise ValidationError(f"Could not parse phone number '{raw_phone}': {str(e)}")

    is_valid = phonenumbers.is_valid_number(parsed)
    is_possible = phonenumbers.is_possible_number(parsed)

    if not is_valid:
        if is_possible:
            logger.warning(f"Phone number '{raw_phone}' is possible but failed strict validity check. Formatting to E.164.")
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        else:
            raise ValidationError(f"Invalid phone number format: '{raw_phone}'")

    return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)


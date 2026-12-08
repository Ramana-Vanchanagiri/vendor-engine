import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberFormat


def normalize_phone(raw: str, region: str = "IN") -> str | None:
    """Return E.164 (e.g. +919876543210) or None if not a valid number."""
    try:
        n = phonenumbers.parse(raw.strip(), region)
    except NumberParseException:
        return None
    if not phonenumbers.is_valid_number(n) or n.country_code != 91:
        return None  # India-only engine: foreign numbers are not Hyderabad vendors' numbers
    if _looks_placeholder(str(n.national_number)):
        return None
    return phonenumbers.format_number(n, PhoneNumberFormat.E164)


def format_phone_display(e164: str) -> str:
    return phonenumbers.format_number(phonenumbers.parse(e164, None), PhoneNumberFormat.INTERNATIONAL)


def _looks_placeholder(digits: str) -> bool:
    """Template numbers like 9999999999 or 1234567890 that sites leave in themes."""
    if len(set(digits)) <= 2:
        return True
    run = "01234567890123456789"
    return any(digits[i:i + 8] in run or digits[i:i + 8] in run[::-1] for i in range(len(digits) - 7))


_LOCAL_AREAS = {"hyderabad", "secunderabad", "telangana"}


def foreign_landline_area(e164: str) -> str | None:
    """The city of a landline when it is NOT a Hyderabad area code (e.g. Chennai); None for mobiles and local numbers."""
    from phonenumbers import PhoneNumberType, geocoder, number_type
    n = phonenumbers.parse(e164, None)
    if number_type(n) != PhoneNumberType.FIXED_LINE:
        return None
    area = geocoder.description_for_number(n, "en")
    return area if area and not any(a in area.lower() for a in _LOCAL_AREAS) else None

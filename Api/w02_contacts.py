"""Распознавание адресов почты и телефонов в свободных ответах W02."""
import re


_EMAIL_DOMAIN_LABEL = r"\w(?:[\w-]*\w)?"
_PHONE_SEPARATOR = r"[ .\u00a0-]"
_GROUPED_PHONE = (
    r"(?:\+?[0-9]{1,3}[ \u00a0-]?)?"
    rf"(?:\([0-9]{{3}}\)[ \u00a0-]?|[0-9]{{3}}{_PHONE_SEPARATOR})[0-9]{{3}}"
    rf"(?:{_PHONE_SEPARATOR}[0-9]{{2}}{_PHONE_SEPARATOR}[0-9]{{2}}|{_PHONE_SEPARATOR}?[0-9]{{4}})"
)
# Dots may separate digit groups. A dot followed by whitespace ends the number.
_INTERNATIONAL_PHONE = r"\+[0-9](?:(?:[ ()\u00a0-]*|\.)[0-9]){9,14}"
W02_CONTACT = re.compile(
    rf"(?<![\w.+%-])(?P<email>[\w%+~-]+(?:\.[\w%+~-]+)*@(?:{_EMAIL_DOMAIN_LABEL}\.)+{_EMAIL_DOMAIN_LABEL})(?!\w)"
    rf"|(?<![\w+])(?P<phone>{_GROUPED_PHONE}|{_INTERNATIONAL_PHONE})(?!\w)"
)

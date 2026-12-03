"""tel: and WhatsApp links built from the COMPANY_* settings.

Empty settings give empty strings, so templates can simply hide the link.
"""

import re
from urllib.parse import quote

from django.conf import settings


def phone_link():
    """COMPANY_PHONE as a tel: target: digits and a leading + only."""
    phone = settings.COMPANY_PHONE.strip()
    digits = re.sub(r"\D", "", phone)
    if not digits:
        return ""
    return f"+{digits}" if phone.startswith("+") else digits


def whatsapp_url(text=""):
    """https://wa.me/<digits>, optionally with a pre-filled message."""
    digits = re.sub(r"\D", "", settings.COMPANY_WHATSAPP)
    if not digits:
        return ""
    url = f"https://wa.me/{digits}"
    if text:
        url += "?text=" + quote(text, safe="")
    return url

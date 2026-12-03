from datetime import date
from urllib.parse import urlsplit

from django.conf import settings

from .contact_links import phone_link
from .contact_links import whatsapp_url
from .forms import LeadForm
from .forms import ProjectUpdatesForm


def lead_form(request):
    """Blank lead forms on every page, so the request popup and the footer
    "notify me" form render anywhere.

    auto_id=False because a form can appear twice on one page (popup + page
    form), which would otherwise produce duplicate HTML ids.
    """
    return {
        "lead_form": LeadForm(auto_id=False),
        "project_updates_form": ProjectUpdatesForm(auto_id="updates_%s"),
    }


def company(request):
    """Company details from settings (env), as `company` in every template.
    Empty values are meant to be hidden by the templates."""
    return {
        "company": {
            "email": settings.COMPANY_EMAIL,
            "phone": settings.COMPANY_PHONE,
            "phone_link": phone_link(),
            "whatsapp": settings.COMPANY_WHATSAPP,
            "whatsapp_url": whatsapp_url(),
            "address": settings.COMPANY_ADDRESS,
            "maps_url": settings.COMPANY_MAPS_URL,
            "hours": settings.COMPANY_HOURS,
            "languages": settings.COMPANY_LANGUAGES,
            "facebook_url": settings.COMPANY_FACEBOOK_URL,
            "instagram_url": settings.COMPANY_INSTAGRAM_URL,
            "reg_no": settings.COMPANY_REG_NO,
            "registered_address": settings.COMPANY_REGISTERED_ADDRESS,
            "legal_last_updated": _legal_date(settings.LEGAL_LAST_UPDATED),
            "site_url": settings.SITE_URL,
            "site_domain": urlsplit(settings.SITE_URL).netloc,
        },
    }


def _legal_date(value):
    """YYYY-MM-DD becomes a date (formatted by the template); any other
    non-empty text is shown as written, so a typo stays visible, not hidden."""
    try:
        return date.fromisoformat(value)
    except ValueError:
        return value

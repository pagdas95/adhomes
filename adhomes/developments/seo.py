"""SEO helpers (roadmap 4B): canonical URLs, social-share images and
schema.org JSON-LD. Every absolute URL is built from settings.SITE_URL, so a
domain change only needs that setting. Structured data uses real data only:
empty fields are left out, never guessed.
"""

import json

from django.conf import settings
from django.core.files.storage import default_storage
from django.templatetags.static import static
from django.urls import reverse
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from . import images

SITE_NAME = "A.D Homeshelter"
LEGAL_NAME = "A.D Homeshelter Ltd"
LOCALE = "en_GB"

DEFAULT_SOCIAL_IMAGE = "images/social/og-default.jpg"
DEFAULT_SOCIAL_ALT = "A.D Homeshelter — property development in Larnaca, Cyprus"
LOGO_IMAGE = "images/favicons/android-chrome-512x512.png"

# Property.status -> schema.org availability for the Offer.
AVAILABILITY = {
    "available": "https://schema.org/InStock",
    "reserved": "https://schema.org/LimitedAvailability",
    "under_construction": "https://schema.org/PreOrder",
    "sold": "https://schema.org/SoldOut",
}
# Property types that are houses, not apartments.
HOUSE_TYPES = {"house", "villa"}
APARTMENT_TYPES = {"studio", "penthouse"}  # plus any type whose name says "apartment"


def absolute(url):
    """SITE_URL + url, unless `url` is already absolute."""
    if url.startswith(("http://", "https://")):
        return url
    return settings.SITE_URL.rstrip("/") + url


def canonical_url(request=None, path=None):
    """Absolute canonical URL: SITE_URL + clean path. Query strings are
    dropped, except ?page=N (N > 1) on paginated lists."""
    query = ""
    if path is None:
        if request is None:
            return ""
        path = request.path
        page = request.GET.get("page", "")
        if page.isdigit() and int(page) > 1:
            query = f"?page={int(page)}"
    return absolute(path) + query


# ---------------------------------------------------------------------------
# Social-share image (og:image / twitter:image)
# ---------------------------------------------------------------------------
def social_image(obj=None):
    """{'url', 'width', 'height', 'alt'} for a project or property page,
    or the default brand image. Uses the 1200x630 JPEG made from the main
    image (images.generate_social_image); a property without its own image
    falls back to its project's, then to the default."""
    candidates = []
    if obj is not None:
        candidates.append(obj)
        project = getattr(obj, "project", None)
        if project is not None:
            candidates.append(project)
    for item in candidates:
        field = getattr(item, "main_image", None)
        if field and images.social_image_exists(field.name):
            return {
                "url": absolute(default_storage.url(images.social_name(field.name))),
                "width": images.SOCIAL_SIZE[0],
                "height": images.SOCIAL_SIZE[1],
                "alt": item.main_image_alt or item.name,
            }
    return {
        "url": absolute(static(DEFAULT_SOCIAL_IMAGE)),
        "width": images.SOCIAL_SIZE[0],
        "height": images.SOCIAL_SIZE[1],
        "alt": DEFAULT_SOCIAL_ALT,
    }


# ---------------------------------------------------------------------------
# JSON-LD
# ---------------------------------------------------------------------------
_JSON_ESCAPES = {ord(">"): "\\u003E", ord("<"): "\\u003C", ord("&"): "\\u0026"}


def ld_script(data):
    """<script type="application/ld+json"> with the same escaping as Django's
    json_script, so quotes or </script> in descriptions can't break it."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).translate(_JSON_ESCAPES)
    return format_html('<script type="application/ld+json">{}</script>', mark_safe(payload))  # noqa: S308


def organization():
    data = {
        "@context": "https://schema.org",
        "@type": ["Organization", "HomeAndConstructionBusiness"],
        "@id": absolute("/#organization"),
        "name": SITE_NAME,
        "legalName": LEGAL_NAME,
        "url": absolute("/"),
        "logo": absolute(static(LOGO_IMAGE)),
        "image": absolute(static(DEFAULT_SOCIAL_IMAGE)),
    }
    if settings.COMPANY_PHONE:
        data["telephone"] = settings.COMPANY_PHONE
    if settings.COMPANY_EMAIL:
        data["email"] = settings.COMPANY_EMAIL
    address = {"@type": "PostalAddress", "addressLocality": "Larnaca", "addressCountry": "CY"}
    street = street_address(settings.COMPANY_ADDRESS)
    if street:
        address["streetAddress"] = street
    data["address"] = address
    same_as = [url for url in (settings.COMPANY_FACEBOOK_URL, settings.COMPANY_INSTAGRAM_URL) if url]
    if same_as:
        data["sameAs"] = same_as
    return data


def street_address(address):
    """The street part of COMPANY_ADDRESS, or "" if it only names the town
    and country (e.g. "Larnaca, Cyprus"). A street is only assumed when the
    address has three or more comma-separated parts ("Street 6, Town, Cyprus")."""
    parts = [p.strip() for p in (address or "").split(",") if p.strip()]
    return parts[0] if len(parts) >= 3 else ""  # noqa: PLR2004


def breadcrumbs(trail):
    """BreadcrumbList for [(name, path_or_None), ...] after "Home"; the last
    item's path may be None when it is the current page (callers pass it)."""
    items = [("Home", reverse("developments:home")), *trail]
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": i, "name": name, "item": absolute(path)}
            for i, (name, path) in enumerate(items, start=1)
        ],
    }


def _locality(location):
    """'Livadia, Larnaca' -> PostalAddress with locality Livadia, region Larnaca."""
    parts = [p.strip() for p in (location or "").split(",") if p.strip()]
    address = {"@type": "PostalAddress", "addressCountry": "CY"}
    if parts:
        address["addressLocality"] = parts[0]
    if len(parts) > 1:
        address["addressRegion"] = parts[1]
    return address


def project_type(project, units=None):
    """ApartmentComplex when every unit is an apartment type, otherwise Place
    (house and villa developments aren't apartment complexes)."""
    units = list(units if units is not None else project.properties.select_related("property_type"))
    if units and all(_unit_kind(unit) == "Apartment" for unit in units):
        return "ApartmentComplex"
    return "Place"


def _unit_kind(prop):
    property_type = prop.property_type
    if property_type is None:
        return "Accommodation"
    slug, name = property_type.slug, property_type.name.lower()
    if slug in HOUSE_TYPES:
        return "SingleFamilyResidence"
    if slug in APARTMENT_TYPES or "apartment" in name:
        return "Apartment"
    return "Accommodation"


def _description(obj):
    return obj.meta_description or getattr(obj, "short_description", "") or obj.description


def project(project, units=None):
    data = {
        "@context": "https://schema.org",
        "@type": project_type(project, units),
        "@id": absolute(project.get_absolute_url()) + "#place",
        "name": project.name,
        "url": absolute(project.get_absolute_url()),
        "address": _locality(project.location),
    }
    description = _description(project)
    if description:
        data["description"] = description
    if project.main_image:
        data["image"] = absolute(project.main_image.url)
    return data


def property_(prop):
    url = absolute(prop.get_absolute_url())
    data = {
        "@context": "https://schema.org",
        "@type": _unit_kind(prop),
        "name": prop.name,
        "url": url,
        "address": _locality(prop.project.location),
        "containedInPlace": {
            "@type": project_type(prop.project),
            "@id": absolute(prop.project.get_absolute_url()) + "#place",
            "name": prop.project.name,
            "url": absolute(prop.project.get_absolute_url()),
        },
    }
    description = prop.meta_description or prop.description
    if description:
        data["description"] = description
    if prop.main_image:
        data["image"] = absolute(prop.main_image.url)
    if prop.bedrooms:
        data["numberOfRooms"] = prop.bedrooms
    if prop.bathrooms:
        data["numberOfBathroomsTotal"] = prop.bathrooms
    if prop.internal_area:
        data["floorSize"] = {"@type": "QuantitativeValue", "value": _number(prop.internal_area), "unitCode": "MTK"}
    if prop.price is not None and not prop.price_on_request:
        offer = {"@type": "Offer", "price": _number(prop.price), "priceCurrency": "EUR", "url": url}
        if prop.status in AVAILABILITY:
            offer["availability"] = AVAILABILITY[prop.status]
        data["offers"] = offer
    return data


def _number(value):
    """Decimal -> int when whole (250000.00 -> 250000), else float."""
    return int(value) if value == int(value) else float(value)

import logging
from email.utils import formataddr
from email.utils import parseaddr
from urllib.parse import parse_qs
from urllib.parse import urlencode
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.core.mail import EmailMessage
from django.db.models import Case
from django.db.models import IntegerField
from django.db.models import Value
from django.db.models import When
from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from .contact_links import whatsapp_url
from .forms import LeadForm
from .forms import ProjectUpdatesForm
from .forms import PropertyFilterForm
from .models import Lead, Project, Property

logger = logging.getLogger(__name__)


def mobile_bar_context(request, obj, label, *, is_sold=False):
    """Context for the sticky mobile contact bar (includes/mobile_contact_bar.html)
    on project and property pages. The WhatsApp message names the unit and
    links back to this page (absolute URL built from the request)."""
    page_url = request.build_absolute_uri(obj.get_absolute_url())
    wa_url = whatsapp_url(f"Hello, I'm interested in {label} ({page_url})")
    return {
        "enquiry_label": label,
        "enquiry_whatsapp_url": wa_url,
        "enquiry_is_sold": is_sold,
        # Sold units get Call + WhatsApp only; no bar if neither is set.
        "show_mobile_bar": bool(not is_sold or settings.COMPANY_PHONE or wa_url),
    }


def sale_order(queryset):
    """Units still on sale first: Available and Under construction, then
    Reserved, then Sold; within a group by project, then unit name."""
    return queryset.annotate(
        sale_group=Case(
            When(status__in=[Property.Status.AVAILABLE, Property.Status.UNDER_CONSTRUCTION], then=Value(0)),
            When(status=Property.Status.RESERVED, then=Value(1)),
            default=Value(2),
            output_field=IntegerField(),
        ),
    ).order_by("sale_group", "project__order", "project__name", "name")


class HomeView(TemplateView):
    """Homepage. Feeds the three curated showcases, each capped at 5."""

    template_name = "pages/home.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        ctx["hero_projects"] = (
            Project.objects.filter(show_in_hero=True)
            .order_by("order", "-created")[: Project.MAX_HERO]
        )
        ctx["featured_projects"] = (
            Project.objects.filter(show_in_featured=True)
            .order_by("order", "-created")[: Project.MAX_FEATURED]
        )
        # "Choose an apartment": units not sold, in the list's order; units
        # the admin marked featured come first within each group. The
        # section is hidden when every unit is sold.
        unsold = (
            Property.objects.exclude(status=Property.Status.SOLD)
            .select_related("project", "property_type")
        )
        ctx["featured_properties"] = list(
            sale_order(unsold).order_by(
                "sale_group", "-is_featured", "project__order", "project__name", "name",
            )[: Property.MAX_FEATURED],
        )
        return ctx


class PropertyListView(ListView):
    """All properties, with optional GET filters (PropertyFilterForm).
    Units on sale are listed first, sold ones last (sale_order)."""

    model = Property
    template_name = "pages/property_list.html"
    context_object_name = "properties"
    paginate_by = 12

    def get_queryset(self):
        self.filter_form = PropertyFilterForm(self.request.GET)
        queryset = Property.objects.select_related("project", "property_type")
        return sale_order(self.filter_form.filter(queryset))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        active = self.filter_form.active_filters()
        ctx["filter_form"] = self.filter_form
        ctx["filters_active"] = bool(active)
        # Query string of the active filters, for pagination links.
        ctx["filter_query"] = urlencode(active)
        return ctx


class ProjectDetailView(DetailView):
    """A single development, with its units, gallery, progress and amenities."""

    model = Project
    template_name = "pages/project_detail.html"
    context_object_name = "project"

    def get_queryset(self):
        return Project.objects.prefetch_related(
            "images", "amenities", "progress_updates",
            "properties__property_type",
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["units"] = (
            self.object.properties.select_related("property_type")
            .order_by("order", "name")
        )
        ctx.update(mobile_bar_context(self.request, self.object, self.object.name))
        return ctx


class ProjectListView(ListView):
    """All projects (developments). Simple grid, no filtering yet."""

    model = Project
    template_name = "pages/project_list.html"
    context_object_name = "projects"
    paginate_by = 12

    def get_queryset(self):
        return Project.objects.order_by("order", "-created")


class PropertyDetailView(DetailView):
    """A single property/unit, with its gallery and amenities."""

    model = Property
    template_name = "pages/property_detail.html"
    context_object_name = "property"

    def get_queryset(self):
        return Property.objects.select_related(
            "project", "property_type",
        ).prefetch_related("images", "amenities")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        prop = self.object
        ctx.update(mobile_bar_context(
            self.request, prop, f"{prop.name} — {prop.project.name}",
            is_sold=prop.status == Property.Status.SOLD,
        ))
        return ctx


class ContactView(TemplateView):
    """Contact page. Its form (lead_form, from the context processor) posts
    to LeadCreateView like every other lead form on the site."""

    template_name = "pages/contact.html"


class LeadCreateView(View):
    """Single endpoint for every lead form (popup, home, project, contact).

    Saves a Lead and emails it to LEADS_NOTIFY_EMAIL. Background (fetch)
    submissions get JSON for the "thank you" toast; plain posts redirect back
    to `next` with a flash message.

    Spam handling: honeypot / too-fast submissions are dropped silently but
    look successful; more than LEADS_RATE_LIMIT posts per IP per window get a
    friendly "try again later".
    """

    http_method_names = ["post"]

    SUCCESS_MESSAGE = "Thank you — your message has been sent. We'll be in touch shortly."
    UPDATES_SUCCESS_MESSAGE = "Thank you — we'll email you when we launch our next project."
    RATE_LIMIT_MESSAGE = (
        "You've sent several messages in a short time. "
        f"Please try again later, or call us on {settings.COMPANY_PHONE}."
    )
    ERROR_MESSAGE = "Please check the form and try again."

    def post(self, request):
        if self.rate_limited():
            return self.respond(ok=False, message=self.RATE_LIMIT_MESSAGE, status=429)

        # The footer "notify me" form posts source=project_updates.
        if request.POST.get("source") == ProjectUpdatesForm.SOURCE:
            form = ProjectUpdatesForm(request.POST)
            success = self.UPDATES_SUCCESS_MESSAGE
        else:
            form = LeadForm(request.POST)
            success = self.SUCCESS_MESSAGE

        if not form.is_valid():
            errors = {f: [str(e) for e in errs] for f, errs in form.errors.items()}
            return self.respond(ok=False, message=self.ERROR_MESSAGE, errors=errors, status=400)

        if form.is_spam():
            logger.info("Dropped spam lead submission from %s", client_ip(request))
            return self.respond(ok=True, message=success)

        lead = form.save(commit=False)
        lead.source_url, utms = self.source_page()
        for key, value in utms.items():
            setattr(lead, key, value)
        lead.save()
        self.notify(lead)
        return self.respond(ok=True, message=success)

    def rate_limited(self):
        """Fixed-window counter per IP in the cache (Redis in production).
        If the cache is unavailable, let the submission through."""
        key = f"leads:rate:{client_ip(self.request)}"
        try:
            cache.add(key, 0, timeout=settings.LEADS_RATE_WINDOW)
            count = cache.incr(key)
        except Exception:
            logger.warning("Lead rate limit check failed; allowing submission", exc_info=True)
            return False
        return count is not None and count > settings.LEADS_RATE_LIMIT

    def respond(self, *, ok, message, errors=None, status=200):
        if self.request.headers.get("x-requested-with") == "XMLHttpRequest":
            data = {"ok": ok, "message": message}
            if errors:
                data["errors"] = errors
            return JsonResponse(data, status=status)

        if ok:
            messages.success(self.request, message)
        elif errors:
            details = " ".join(e for errs in errors.values() for e in errs)
            messages.error(self.request, f"{message} {details}")
        else:
            messages.error(self.request, message)
        return redirect(self.next_url())

    UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign")

    def source_page(self):
        """(absolute URL, {utm_*: value}) of the page the form was sent from.

        Every form posts `next` = the page's own path + query string, so UTM
        parameters on a landing page are kept. Falls back to the Referer.
        Only same-site URLs are accepted; values are truncated to fit.
        """
        url = ""
        for candidate in (self.request.POST.get("next", ""), self.request.headers.get("referer", "")):
            if candidate and url_has_allowed_host_and_scheme(
                candidate, allowed_hosts={self.request.get_host()},
            ):
                url = self.request.build_absolute_uri(candidate)
                break
        query = parse_qs(urlsplit(url).query)
        utms = {key: query.get(key, [""])[0][:150] for key in self.UTM_KEYS}
        return url[:500], utms

    def next_url(self):
        url = self.request.POST.get("next", "")
        if url_has_allowed_host_and_scheme(
            url,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return url
        return reverse("developments:home")

    def notify(self, lead):
        """Email the lead to the company inbox. The lead is already saved,
        so a mail failure is logged rather than shown to the visitor."""
        about = ""
        if lead.source == Lead.Source.PROJECT_UPDATES:
            subject = f"New project updates sign-up: {lead.email}"
        elif lead.property:
            about = (
                f"Property: {lead.property.name} ({lead.property.project.name})\n"
                f"Link: {self.request.build_absolute_uri(lead.property.get_absolute_url())}\n\n"
            )
            subject = f"Viewing request for {lead.property.name} from {lead.name}"
        elif lead.project:
            about = (
                f"Project: {lead.project.name}\n"
                f"Link: {self.request.build_absolute_uri(lead.project.get_absolute_url())}\n\n"
            )
            subject = f"Enquiry about {lead.project.name} from {lead.name}"
        else:
            subject = f"New contact request from {lead.name}"

        details = ""
        if lead.source == Lead.Source.ENQUIRY:
            viewing = lead.preferred_date.strftime("%d %B %Y") if lead.preferred_date else "-"
            details = (
                f"Preferred contact: {lead.get_contact_method_display()}\n"
                f"Preferred viewing date: {viewing}\n"
            )
        utms = " / ".join(v for v in (lead.utm_source, lead.utm_medium, lead.utm_campaign) if v)
        body = (
            f"{about}"
            f"Source: {lead.get_source_display()}\n"
            f"Name: {lead.name or '-'}\n"
            f"Email: {lead.email}\n"
            f"Phone: {lead.phone or '-'}\n"
            f"{details}\n"
            f"Message:\n{lead.message or '-'}\n\n"
            f"Sent from: {lead.source_url or '-'}\n"
        )
        if utms:
            body += f"UTM (source / medium / campaign): {utms}\n"
        # Header values must be single-line: a newline in a visitor's name (or
        # an admin-entered unit name) would otherwise make the send fail.
        email = EmailMessage(
            subject=header_text(subject),
            body=body,
            from_email=header_address(settings.DEFAULT_FROM_EMAIL),
            to=[settings.LEADS_NOTIFY_EMAIL],
            reply_to=[header_address(lead.email)],
        )
        try:
            email.send()
        except Exception:
            logger.exception("Failed to send lead notification email for lead %s", lead.pk)


def header_text(value):
    """`value` on one line for an email header: CR, LF and any other run of
    whitespace become a single space, so it can neither break the header nor
    add new ones."""
    return " ".join(str(value).split())


def header_address(value):
    """An address header ('Name <a@b.c>' or 'a@b.c') on one line, display
    name included, re-quoted after cleaning."""
    name, address = parseaddr(header_text(value))
    return formataddr((name, address)) if address else header_text(value)


def client_ip(request):
    """Visitor IP. In production Traefik sits in front of Django and appends
    the real client address as the last X-Forwarded-For entry."""
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[-1].strip()
    return request.META.get("REMOTE_ADDR", "")

import time
from datetime import timedelta
from urllib.parse import quote

from django.core import mail
from django.core import signing
from django.core.cache import cache
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from .forms import _TS_SALT
from .forms import MESSAGE_MAX_LENGTH
from .models import Lead
from .models import Project
from .models import Property

FROM = '"A.D Homeshelter" <info@adhomeshelder.com>'


def ts(seconds_ago=10):
    return signing.TimestampSigner(salt=_TS_SALT).sign(str(int(time.time()) - seconds_ago))


@override_settings(
    DEFAULT_FROM_EMAIL=FROM,
    LEADS_NOTIFY_EMAIL="leads@example.com",
    LEADS_RATE_LIMIT=5,
)
class LeadCreateTests(TestCase):
    url = reverse("developments:lead_create")

    def setUp(self):
        cache.clear()
        self.project = Project.objects.create(name="Livadia Apartments")
        self.unit = Property.objects.create(project=self.project, name="Apartment 201")

    def post(self, ajax=False, **overrides):
        data = {
            "name": "John Smith",
            "email": "john@example.com",
            "phone": "99123456",
            "message": "Hello",
            "ts": ts(),
            "website": "",
            "next": "/projects/",
        }
        data.update(overrides)
        headers = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"} if ajax else {}
        return self.client.post(self.url, data, **headers)

    # --- saving + email -------------------------------------------------
    def test_general_enquiry_saves_and_emails(self):
        resp = self.post()
        self.assertRedirects(resp, "/projects/", fetch_redirect_response=False)
        lead = Lead.objects.get()
        self.assertEqual(lead.status, Lead.Status.NEW)
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "New contact request from John Smith")
        self.assertEqual(msg.from_email, FROM)
        self.assertEqual(msg.to, ["leads@example.com"])
        self.assertEqual(msg.reply_to, ["john@example.com"])
        self.assertIn("Phone: 99123456", msg.body)

    def test_property_request_subject_and_link(self):
        self.post(property=self.unit.pk)
        lead = Lead.objects.get()
        self.assertEqual(lead.property, self.unit)
        self.assertEqual(lead.project, self.project)  # filled in from the unit
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "Viewing request for Apartment 201 from John Smith")
        self.assertIn("http://testserver" + self.unit.get_absolute_url(), msg.body)

    def test_project_enquiry_subject(self):
        self.post(project=self.project.pk)
        self.assertEqual(
            mail.outbox[0].subject, "Enquiry about Livadia Apartments from John Smith",
        )

    def test_ajax_returns_json(self):
        resp = self.post(ajax=True)
        self.assertEqual(resp.json()["ok"], True)

    def test_invalid_form_saves_nothing(self):
        resp = self.post(ajax=True, email="not-an-email")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("email", resp.json()["errors"])
        self.assertFalse(Lead.objects.exists())

    def test_email_failure_keeps_lead(self):
        with override_settings(EMAIL_BACKEND="no.such.Backend"):
            resp = self.post()
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(Lead.objects.count(), 1)

    # --- email headers are single-line (quick-ops fix) -------------------
    def assert_single_line_headers(self, msg):
        built = msg.message()  # raises if any header has CR/LF
        for header in ("Subject", "From", "Reply-To"):
            self.assertNotRegex(str(built[header]), r"[\r\n]", header)
        self.assertIsNone(built["Bcc"])
        self.assertEqual(msg.bcc, [])

    def test_newline_in_name_still_sends_clean_email(self):
        self.post(name="John\r\nBcc: victim@example.com\nSmith")
        lead = Lead.objects.get()
        self.assertEqual(lead.name, "John\r\nBcc: victim@example.com\nSmith")  # stored as typed
        self.assertEqual(len(mail.outbox), 1)
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "New contact request from John Bcc: victim@example.com Smith")
        self.assertEqual(msg.to, ["leads@example.com"])
        self.assert_single_line_headers(msg)

    def test_newline_in_unit_name_still_sends_clean_email(self):
        self.unit.name = "Apartment\n201"
        self.unit.save()
        self.post(property=self.unit.pk, name="Jo\nAnn")
        msg = mail.outbox[0]
        self.assertEqual(msg.subject, "Viewing request for Apartment 201 from Jo Ann")
        self.assert_single_line_headers(msg)

    def test_newline_in_from_name_setting_is_cleaned(self):
        with override_settings(DEFAULT_FROM_EMAIL='"A.D\nHomeshelter" <info@adhomeshelder.com>'):
            self.post()
        msg = mail.outbox[0]
        self.assertEqual(msg.from_email, '"A.D Homeshelter" <info@adhomeshelder.com>')
        self.assert_single_line_headers(msg)

    def test_unsafe_next_falls_back_home(self):
        resp = self.post(next="https://evil.example.com/")
        self.assertRedirects(resp, reverse("developments:home"), fetch_redirect_response=False)

    def test_get_not_allowed(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)

    # --- spam protection ------------------------------------------------
    def assert_silently_dropped(self, resp):
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["ok"], True)  # looks like success
        self.assertFalse(Lead.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_honeypot_drops_silently(self):
        self.assert_silently_dropped(self.post(ajax=True, website="http://spam.example"))

    def test_too_fast_drops_silently(self):
        self.assert_silently_dropped(self.post(ajax=True, ts=ts(seconds_ago=1)))

    def test_missing_or_forged_timestamp_drops_silently(self):
        self.assert_silently_dropped(self.post(ajax=True, ts=""))
        self.assert_silently_dropped(self.post(ajax=True, ts="1700000000:forged"))

    def test_rate_limit_per_ip(self):
        for _ in range(5):
            self.assertEqual(self.post(ajax=True).status_code, 200)
        resp = self.post(ajax=True)
        self.assertEqual(resp.status_code, 429)
        self.assertIn("try again later", resp.json()["message"])
        self.assertEqual(Lead.objects.count(), 5)


class LeadFormRenderTests(TestCase):
    def test_every_page_has_protected_form(self):
        for name in ("developments:home", "developments:contact"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn('action="/leads/"', html)
            self.assertIn('name="csrfmiddlewaretoken"', html)
            self.assertIn('name="ts"', html)
            self.assertIn('class="lead-hp"', html)
            self.assertIn('name="next"', html)


# ---------------------------------------------------------------------------
# Phase 1 roadmap items
# ---------------------------------------------------------------------------
@override_settings(LEADS_NOTIFY_EMAIL="leads@example.com", LEADS_RATE_LIMIT=50)
class ProjectUpdatesFormTests(TestCase):
    """1.4: footer "Notify me about new projects" form."""

    url = reverse("developments:lead_create")

    def setUp(self):
        cache.clear()

    def post(self, **overrides):
        data = {"source": "project_updates", "email": "fan@example.com", "ts": ts(), "website": ""}
        data.update(overrides)
        return self.client.post(self.url, data, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def test_valid_signup_saves_project_updates_lead(self):
        resp = self.post()
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["ok"])
        lead = Lead.objects.get()
        self.assertEqual(lead.source, Lead.Source.PROJECT_UPDATES)
        self.assertEqual(lead.email, "fan@example.com")
        self.assertEqual(lead.name, "")
        self.assertEqual(mail.outbox[0].subject, "New project updates sign-up: fan@example.com")

    def test_missing_email_is_rejected(self):
        resp = self.post(email="")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("email", resp.json()["errors"])
        self.assertFalse(Lead.objects.exists())

    def test_honeypot_is_silently_dropped(self):
        resp = self.post(website="http://spam.example")
        self.assertTrue(resp.json()["ok"])
        self.assertFalse(Lead.objects.exists())
        self.assertEqual(len(mail.outbox), 0)

    def test_enquiry_forms_still_default_to_enquiry(self):
        self.post(source="", name="Jo", email="jo@example.com")
        self.assertEqual(Lead.objects.get().source, Lead.Source.ENQUIRY)

    def test_footer_renders_labelled_form(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertIn('name="source" value="project_updates"', html)
        self.assertIn('<label for="updates_email"', html)
        self.assertIn('id="updates_email"', html)
        self.assertNotIn("ARE YOU INTERESTED", html)


class SignupClosedTests(TestCase):
    """1.5: public registration off; staff login unaffected."""

    @override_settings(ACCOUNT_ALLOW_REGISTRATION=False)
    def test_signup_is_closed(self):
        from django.contrib.auth import get_user_model

        resp = self.client.get(reverse("account_signup"))
        self.assertTemplateUsed(resp, "account/signup_closed.html")
        self.client.post(reverse("account_signup"), {
            "email": "x@example.com", "username": "newbie",
            "password1": "a-Strong-pass-123", "password2": "a-Strong-pass-123",
        })
        self.assertFalse(get_user_model().objects.filter(username="newbie").exists())

    @override_settings(ACCOUNT_ALLOW_REGISTRATION=False)
    def test_staff_can_still_log_in(self):
        from allauth.account.models import EmailAddress
        from django.contrib.auth import get_user_model

        user = get_user_model().objects.create_user(
            username="staff", email="staff@example.com", password="a-Strong-pass-123", is_staff=True,
        )
        EmailAddress.objects.create(user=user, email=user.email, verified=True, primary=True)
        resp = self.client.post(reverse("account_login"), {"login": "staff", "password": "a-Strong-pass-123"})
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)


class PropertyDetailTests(TestCase):
    """1.3 floor plan, 1.8 spec values, 1.10 sold units."""

    def setUp(self):
        self.project = Project.objects.create(name="Livadia Apartments")

    def get(self, **fields):
        unit = Property.objects.create(project=self.project, name="Apartment 201", bedrooms=2, **fields)
        return self.client.get(unit.get_absolute_url()).content.decode()

    def test_floor_plan_section_hidden_when_empty(self):
        html = self.get()
        self.assertNotIn("map4", html)
        self.assertNotIn('<span class="text-accent-1">Floor</span>', html)
        self.assertIn("REQUEST A VIEWING", html)  # facts / CTA panel still shown

    def test_floor_plan_shown_when_set(self):
        html = self.get(floor_plan="properties/floorplans/plan.png")
        self.assertIn('<span class="text-accent-1">Floor</span>', html)
        self.assertIn("properties/floorplans/plan.png", html)

    def test_spec_values_are_visible_text(self):
        html = self.get()
        self.assertIn('class="numberCard__number" aria-hidden="true">2<', html)
        self.assertIn('BEDROOMS<span class="numberCard__value">2</span>', html)

    def test_sold_unit_shows_notice_instead_of_viewing(self):
        html = self.get(status=Property.Status.SOLD)
        self.assertNotIn("REQUEST A VIEWING", html)
        self.assertIn("See available units", html)
        # 4.7: the link opens the list filtered to units not yet sold.
        self.assertIn(f'href="{reverse("developments:property_list")}?status=not_sold"', html)


class CompanySettingsTests(TestCase):
    """1.1 email + 1.6 dead links, driven by COMPANY_* settings."""

    @override_settings(COMPANY_EMAIL="hello@example.com", COMPANY_FACEBOOK_URL="", COMPANY_INSTAGRAM_URL="")
    def test_email_mailto_and_empty_socials_are_placeholders(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertIn('href="mailto:hello@example.com"', html)
        self.assertNotIn("adhomeshelter.com", html)
        self.assertNotIn(">Gallery<", html)
        # Icons stay visible (header, menu, footer SOCIAL column) as inert placeholders.
        self.assertRegex(html, r'footer__title[^>]*>\s*SOCIAL\s*<')
        fb = '<a href="#" class="icon-facebook js-social-placeholder" aria-label="A.D Homeshelter on Facebook (coming soon)"></a>'
        ig = '<a href="#" class="icon-instagram js-social-placeholder" aria-label="A.D Homeshelter on Instagram (coming soon)"></a>'
        self.assertEqual(html.count(fb), 2)  # header + menu
        self.assertEqual(html.count(ig), 2)
        self.assertIn('<a href="#" class="js-social-placeholder" aria-label="A.D Homeshelter on Facebook (coming soon)">Facebook</a>', html)
        self.assertIn('<a href="#" class="js-social-placeholder" aria-label="A.D Homeshelter on Instagram (coming soon)">Instagram</a>', html)
        # Every href="#" on the page is one of these six placeholders.
        self.assertEqual(html.count('href="#"'), 6)
        self.assertEqual(html.count("js-social-placeholder"), 6)

    @override_settings(COMPANY_EMAIL="", COMPANY_FACEBOOK_URL="https://facebook.com/adh", COMPANY_INSTAGRAM_URL="")
    def test_empty_email_hidden_and_social_link_rendered(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertNotIn("mailto:", html)
        self.assertEqual(html.count(
            '<a href="https://facebook.com/adh" class="icon-facebook" target="_blank" rel="noopener"'
            ' aria-label="A.D Homeshelter on Facebook (opens in a new tab)"></a>'), 2)
        self.assertIn(
            '<a href="https://facebook.com/adh" target="_blank" rel="noopener"'
            ' aria-label="A.D Homeshelter on Facebook (opens in a new tab)">Facebook</a>', html)
        # Instagram is still empty: placeholder in header, menu and footer.
        self.assertEqual(html.count("js-social-placeholder"), 3)

    @override_settings(COMPANY_EMAIL="hello@example.com", SITE_URL="https://example.org")
    def test_legal_pages_use_settings(self):
        html = self.client.get(reverse("privacy")).content.decode()
        self.assertIn('href="mailto:hello@example.com"', html)
        self.assertIn("This website, example.org,", html)
        self.assertNotIn("adhomeshelder.com", html)


class Phase1FollowUpTests(TestCase):
    """Reg number hidden when unset; no duplicate "Apartment" footer link."""

    @override_settings(COMPANY_REG_NO="", COMPANY_REGISTERED_ADDRESS="1 Test St, Larnaca")
    def test_reg_number_clause_hidden_when_empty(self):
        for name in ("privacy", "terms"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertNotIn("registration number", html)
            self.assertNotIn("PLACEHOLDER: registration", html)
            self.assertIn("registered in Cyprus,", html)

    @override_settings(COMPANY_REG_NO="HE 123456")
    def test_reg_number_shown_when_set(self):
        for name in ("privacy", "terms"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn("registration number HE 123456)", html)

    def test_footer_has_no_apartment_link(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertNotIn(">Apartment<", html)
        self.assertIn(">Properties<", html)


class RegisteredAddressTests(TestCase):
    """Registered office clause follows COMPANY_REGISTERED_ADDRESS."""

    @override_settings(COMPANY_REGISTERED_ADDRESS="", COMPANY_REG_NO="")
    def test_clause_hidden_when_empty(self):
        for name in ("privacy", "terms"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertNotIn("registered office", html)
            self.assertNotIn("PLACEHOLDER: registered address", html)
            self.assertIn("registered in Cyprus.", html)

    @override_settings(COMPANY_REGISTERED_ADDRESS="1 Test St, 6000 Larnaca, Cyprus")
    def test_clause_shown_when_set(self):
        privacy = self.client.get(reverse("privacy")).content.decode()
        self.assertIn("with its registered office at 1 Test St, 6000 Larnaca, Cyprus.", privacy)
        terms = self.client.get(reverse("terms")).content.decode()
        self.assertIn("registered office 1 Test St, 6000 Larnaca, Cyprus. By using", terms)


class LegalLayoutTests(TestCase):
    """"Last updated" follows LEGAL_LAST_UPDATED; no visible review note."""

    @override_settings(LEGAL_LAST_UPDATED="2026-12-03")
    def test_last_updated_shown_and_review_note_hidden(self):
        for name in ("privacy", "cookies", "terms"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertIn("Last updated: 3 December 2026", html)
            self.assertNotIn("legal__note", html)
            self.assertNotIn("must be completed", html)

    @override_settings(LEGAL_LAST_UPDATED="")
    def test_last_updated_hidden_when_empty(self):
        for name in ("privacy", "cookies", "terms"):
            html = self.client.get(reverse(name)).content.decode()
            self.assertNotIn("legal__meta", html)
            self.assertNotIn("Last updated:", html)


class NoPlaceholderTests(TestCase):
    """No unfilled "[PLACEHOLDER" text on any public page."""

    def test_no_placeholders_rendered(self):
        for url in ("/", "/about/", "/contact/", "/projects/", "/properties/",
                    reverse("privacy"), reverse("cookies"), reverse("terms")):
            html = self.client.get(url).content.decode()
            self.assertNotIn("PLACEHOLDER", html, url)

    def test_privacy_providers_filled(self):
        html = self.client.get(reverse("privacy")).content.decode()
        self.assertIn("DigitalOcean, server located in Frankfurt, Germany", html)
        self.assertIn("Network Solutions, for our mailbox and for website notification emails", html)
        self.assertIn("Sentry (EU data region, Germany)", html)
        self.assertIn("24 months after our last contact with you", html)
        self.assertIn("Server logs are kept for 90 days.", html)


# ---------------------------------------------------------------------------
# Phase 2 (2.2 - 2.5)
# ---------------------------------------------------------------------------
@override_settings(
    DEFAULT_FROM_EMAIL=FROM,
    LEADS_NOTIFY_EMAIL="leads@example.com",
    LEADS_RATE_LIMIT=50,
)
class LeadUpgradeTests(TestCase):
    url = reverse("developments:lead_create")

    def setUp(self):
        cache.clear()
        self.project = Project.objects.create(name="Livadia Apartments")
        self.unit = Property.objects.create(project=self.project, name="Apartment 201")
        self.other = Project.objects.create(name="Kiti Houses")

    def post(self, **overrides):
        data = {
            "name": "John Smith", "email": "john@example.com", "phone": "99123456",
            "message": "Hello", "ts": ts(), "website": "",
            "next": self.unit.get_absolute_url(),
        }
        data.update(overrides)
        return self.client.post(self.url, data, HTTP_X_REQUESTED_WITH="XMLHttpRequest")

    def test_property_page_lead_saves_property_and_project(self):
        resp = self.post(property=self.unit.pk, contact_method="phone")
        self.assertEqual(resp.status_code, 200)
        lead = Lead.objects.get()
        self.assertEqual(lead.property, self.unit)
        self.assertEqual(lead.project, self.project)
        self.assertEqual(lead.contact_method, Lead.ContactMethod.PHONE)

    def test_contact_method_defaults_to_whatsapp(self):
        self.post()
        self.assertEqual(Lead.objects.get().contact_method, Lead.ContactMethod.WHATSAPP)

    def test_mismatched_project_and_property_rejected(self):
        resp = self.post(property=self.unit.pk, project=self.other.pk)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("__all__", resp.json()["errors"])
        self.assertFalse(Lead.objects.exists())

    def test_tampered_ids_rejected(self):
        for field in ("property", "project"):
            resp = self.post(**{field: 999999})
            self.assertEqual(resp.status_code, 400, field)
            self.assertIn(field, resp.json()["errors"])
        resp = self.post(property="not-a-number")
        self.assertEqual(resp.status_code, 400)
        self.assertFalse(Lead.objects.exists())

    def test_past_viewing_date_rejected(self):
        yesterday = (timezone.localdate() - timedelta(days=1)).isoformat()
        resp = self.post(property=self.unit.pk, preferred_date=yesterday)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("preferred_date", resp.json()["errors"])
        self.assertFalse(Lead.objects.exists())

    def test_future_viewing_date_saved_and_emailed(self):
        day = timezone.localdate() + timedelta(days=3)
        self.post(property=self.unit.pk, preferred_date=day.isoformat(), contact_method="email")
        self.assertEqual(Lead.objects.get().preferred_date, day)
        body = mail.outbox[0].body
        self.assertIn("Property: Apartment 201 (Livadia Apartments)", body)
        self.assertIn("Preferred contact: Email", body)
        self.assertIn(f"Preferred viewing date: {day.strftime('%d %B %Y')}", body)

    def test_source_url_and_utms_saved(self):
        page = self.unit.get_absolute_url() + "?utm_source=facebook&utm_medium=cpc&utm_campaign=spring"
        self.post(property=self.unit.pk, next=page)
        lead = Lead.objects.get()
        self.assertEqual(lead.source_url, "http://testserver" + page)
        self.assertEqual(
            (lead.utm_source, lead.utm_medium, lead.utm_campaign), ("facebook", "cpc", "spring"),
        )
        self.assertIn("UTM (source / medium / campaign): facebook / cpc / spring", mail.outbox[0].body)

    def test_offsite_next_not_saved_as_source(self):
        self.post(next="https://evil.example/?utm_source=x")
        lead = Lead.objects.get()
        self.assertEqual((lead.source_url, lead.utm_source), ("", ""))

    def test_message_max_length_enforced(self):
        resp = self.post(message="x" * (MESSAGE_MAX_LENGTH + 1))
        self.assertEqual(resp.status_code, 400)
        self.assertIn("message", resp.json()["errors"])


@override_settings(COMPANY_PHONE="+35797570036", COMPANY_WHATSAPP="35797570036")
class MobileBarTests(TestCase):
    def setUp(self):
        self.project = Project.objects.create(name="Livadia Apartments")
        self.unit = Property.objects.create(project=self.project, name="Apartment 201")

    def get(self, url):
        return self.client.get(url).content.decode()

    def test_bar_on_property_page_not_on_home(self):
        html = self.get(self.unit.get_absolute_url())
        self.assertIn('class="mobileBar"', html)
        self.assertIn('class="has-mobileBar"', html)
        self.assertIn("js-toggle-requestForm\" aria-label=\"Enquire about Apartment 201", html)
        home = self.get(reverse("developments:home"))
        self.assertNotIn('class="mobileBar"', home)
        self.assertNotIn("has-mobileBar", home)

    def test_bar_on_project_page(self):
        self.assertIn('class="mobileBar"', self.get(self.project.get_absolute_url()))

    def test_whatsapp_link_has_encoded_unit_and_page_url(self):
        html = self.get(self.unit.get_absolute_url())
        self.assertIn("https://wa.me/35797570036?text=Hello%2C%20I%27m%20interested%20in%20"
                      "Apartment%20201%20%E2%80%94%20Livadia%20Apartments", html)
        self.assertIn(quote("http://testserver" + self.unit.get_absolute_url(), safe=""), html)
        self.assertIn('rel="noopener"', html)

    def test_sold_unit_has_no_enquire_button(self):
        self.unit.status = Property.Status.SOLD
        self.unit.save()
        html = self.get(self.unit.get_absolute_url())
        self.assertIn('class="mobileBar"', html)
        self.assertNotIn("Enquire about Apartment 201", html)

    @override_settings(COMPANY_PHONE="", COMPANY_WHATSAPP="")
    def test_empty_settings_hide_links(self):
        html = self.get(self.unit.get_absolute_url())
        self.assertNotIn("wa.me", html)
        self.assertNotIn('href="tel:', html)
        self.assertNotIn("header__quick", html)
        self.assertIn("Enquire about Apartment 201", html)  # still enquirable
        self.unit.status = Property.Status.SOLD
        self.unit.save()
        self.assertNotIn('class="mobileBar"', self.get(self.unit.get_absolute_url()))

    def test_header_shortcuts(self):
        html = self.get(reverse("developments:home"))
        self.assertIn('href="tel:+35797570036" class="header__quickBtn" aria-label="Call us', html)
        self.assertIn('href="https://wa.me/35797570036" class="header__quickBtn"', html)


class ContactPageTests(TestCase):
    @override_settings(
        COMPANY_PHONE="+35797570036", COMPANY_WHATSAPP="35797570036",
        COMPANY_EMAIL="info@example.com", COMPANY_ADDRESS="1 Main St, Larnaca",
        COMPANY_MAPS_URL="https://maps.google.com/?q=x", COMPANY_HOURS="9-6",
        COMPANY_LANGUAGES="English, Greek",
    )
    def test_details_shown(self):
        html = self.client.get(reverse("developments:contact")).content.decode()
        for text in ("tel:+35797570036", "https://wa.me/35797570036", "mailto:info@example.com",
                     "1 Main St, Larnaca", "View on Google Maps", "9-6", "English, Greek",
                     "We usually reply within one working day."):
            self.assertIn(text, html)
        self.assertEqual(html.count("<h1"), 1)

    @override_settings(
        COMPANY_PHONE="", COMPANY_WHATSAPP="", COMPANY_EMAIL="", COMPANY_ADDRESS="",
        COMPANY_MAPS_URL="", COMPANY_HOURS="", COMPANY_LANGUAGES="",
    )
    def test_empty_details_hidden(self):
        html = self.client.get(reverse("developments:contact")).content.decode()
        for text in ("contactInfo__item", "View on Google Maps", "Languages spoken", "Opening hours"):
            self.assertNotIn(text, html)
        self.assertIn("We usually reply within one working day.", html)

    def test_every_lead_form_has_privacy_notice_and_labels(self):
        project = Project.objects.create(name="Livadia Apartments")
        unit = Property.objects.create(project=project, name="Apartment 201")
        pages = {
            reverse("developments:home"): 3,      # home form + popup + footer
            reverse("developments:contact"): 3,   # contact form + popup + footer
            project.get_absolute_url(): 3,        # project form + popup + footer
            unit.get_absolute_url(): 2,           # popup + footer
        }
        for url, forms in pages.items():
            html = self.client.get(url).content.decode()
            self.assertEqual(html.count('action="/leads/"'), forms, url)
            notices = html.count("leadPrivacy") + html.count("footerForm__privacy")
            self.assertEqual(notices, forms, url)
        html = self.client.get(unit.get_absolute_url()).content.decode()
        self.assertIn("About: <strong>Apartment 201 — Livadia Apartments</strong>", html)
        self.assertIn('type="date" name="preferred_date"', html)
        home = self.client.get(reverse("developments:home")).content.decode()
        self.assertNotIn('name="preferred_date"', home)  # no viewing date off project/unit pages


class NavigationTests(TestCase):
    """Roadmap 3.1 / 3.2: no preloader, accessible main navigation and menu button."""

    def test_no_preloader_markup(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertNotIn("preloader", html)

    def test_main_nav_has_label_and_marks_current_page(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        # Navigation lives in the menu overlay only (no inline desktop nav).
        self.assertNotIn("header__nav", html)
        self.assertEqual(html.count('aria-label="Main"'), 1)
        self.assertIn('<nav class="menuNav js-menuNav" aria-label="Main">', html)
        home = reverse("developments:home")
        self.assertIn(f'<div class="menuNav__item"><a href="{home}" aria-current="page">Home</a></div>', html)
        self.assertEqual(html.count('aria-current="page"'), 1)

    def test_current_page_moves_with_the_page(self):
        contact = reverse("developments:contact")
        html = self.client.get(contact).content.decode()
        self.assertIn(f'<a href="{contact}" aria-current="page">Contact us</a>', html)
        self.assertEqual(html.count('aria-current="page"'), 1)
        self.assertIn(f'<a href="{reverse("developments:home")}">Home</a>', html)

    def test_menu_button_has_expanded_state_and_controls_menu(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertIn(
            '<button type="button" class="header__menuBtn js-menu-button" aria-label="Open menu"'
            ' aria-expanded="false" aria-controls="site-menu">', html,
        )
        self.assertIn('id="site-menu"', html)
        self.assertIn('class="menu__close js-menuClose js-menu-button" aria-label="Close menu"', html)

    def test_footer_menu_lists_projects_in_order(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        footer = html[html.index("<footer"):]
        links = [
            f'<a href="{reverse("developments:home")}">Home</a>',
            f'<a href="{reverse("about")}">About</a>',
            f'<a href="{reverse("developments:project_list")}">Projects</a>',
            f'<a href="{reverse("developments:property_list")}">Properties</a>',
            f'<a href="{reverse("developments:contact")}">Contact Us</a>',
        ]
        positions = [footer.index(link) for link in links]
        self.assertEqual(positions, sorted(positions))


# ---------------------------------------------------------------------------
# Roadmap 4.1 / 4.3: responsive images, upload cap, self-hosted fonts
# ---------------------------------------------------------------------------
def _jpeg(width, height, colour=(120, 90, 60)):
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, "JPEG", quality=90)
    return buffer.getvalue()


class _MediaTestCase(TestCase):
    """Uploads go to a throwaway MEDIA_ROOT; the image-info cache is cleared."""

    def setUp(self):
        import shutil
        import tempfile

        self.media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media_root, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.media_root)
        override.enable()
        self.addCleanup(override.disable)
        cache.clear()

    def upload(self, name, data):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile(name, data, content_type="image/jpeg")


class ResponsiveImageTests(_MediaTestCase):
    def setUp(self):
        super().setUp()
        from .models import ProjectImage

        self.project = Project.objects.create(name="Livadia Apartments")
        with self.captureOnCommitCallbacks(execute=True):
            self.project.main_image = self.upload("hero.jpg", _jpeg(1800, 1200))
            self.project.save()
            ProjectImage.objects.create(project=self.project, image=self.upload("gallery.jpg", _jpeg(1000, 800)))

    def test_copies_created_on_upload(self):
        import os

        from . import images

        name = self.project.main_image.name
        for width in (400, 800, 1200, 1600):
            self.assertTrue(os.path.exists(os.path.join(self.media_root, images.variant_name(name, width))))
        self.assertTrue(os.path.exists(os.path.join(self.media_root, name)))  # original kept

    def test_project_page_hero_is_priority_and_gallery_is_lazy(self):
        html = self.client.get(self.project.get_absolute_url()).content.decode()
        name = self.project.main_image.name.rsplit("/", 1)[-1].replace(".", "_")
        hero = next(tag for tag in html.split("<img")[1:] if 'fetchpriority="high"' in tag)
        self.assertIn(f"resized/projects/{name}-400w.webp 400w", hero)
        self.assertIn("1600w", hero)
        self.assertIn('sizes="100vw"', hero)
        self.assertIn('width="1800" height="1200"', hero)
        self.assertNotIn('loading="lazy"', hero)
        self.assertEqual(html.count('fetchpriority="high"'), 1)
        gallery = next(tag for tag in html.split("<img")[1:] if "gallery_jpg" in tag)
        self.assertIn('loading="lazy" decoding="async"', gallery)
        self.assertIn("gallery_jpg-1000w.webp 1000w", gallery)  # never wider than the original
        self.assertNotIn("1200w", gallery)

    def test_missing_copies_fall_back_to_the_original(self):
        import shutil

        shutil.rmtree(f"{self.media_root}/resized")
        cache.clear()
        html = self.client.get(self.project.get_absolute_url()).content.decode()
        hero = next(tag for tag in html.split("<img")[1:] if 'fetchpriority="high"' in tag)
        self.assertNotIn("srcset", hero)
        self.assertIn(f'src="{self.project.main_image.url}"', hero)
        self.assertIn('width="1800" height="1200"', hero)

    def test_command_is_safe_to_rerun_and_keeps_originals(self):
        from io import StringIO

        from django.core.management import call_command

        path = f"{self.media_root}/{self.project.main_image.name}"
        with open(path, "rb") as fh:
            before = fh.read()
        out = StringIO()
        call_command("generate_image_variants", stdout=out)
        self.assertIn("Copies created: 0.", out.getvalue())
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), before)


class UploadCapTests(_MediaTestCase):
    def test_large_upload_is_scaled_to_2400px(self):
        from PIL import Image

        project = Project.objects.create(name="Kiti", main_image=self.upload("big.jpg", _jpeg(3600, 2400)))
        with Image.open(project.main_image.path) as image:
            self.assertEqual(image.size, (2400, 1600))

    def test_small_upload_is_stored_unchanged(self):
        data = _jpeg(1200, 800)
        project = Project.objects.create(name="Kiti", main_image=self.upload("small.jpg", data))
        with open(project.main_image.path, "rb") as fh:
            self.assertEqual(fh.read(), data)

    def test_floor_plan_links_to_full_size_original(self):
        project = Project.objects.create(name="Livadia Apartments")
        unit = Property.objects.create(
            project=project, name="Apartment 201", floor_plan=self.upload("plan.jpg", _jpeg(1500, 1000)),
        )
        html = self.client.get(unit.get_absolute_url()).content.decode()
        self.assertIn(f'<a href="{unit.floor_plan.url}" class="floorPlan" target="_blank" rel="noopener">', html)
        self.assertIn('alt="Floor plan for Apartment 201"', html)


class StaticImageAndFontTests(TestCase):
    def test_static_page_header_uses_webp_srcset_and_priority(self):
        html = self.client.get(reverse("developments:contact")).content.decode()
        hero = next(tag for tag in html.split("<img")[1:] if "kiti_jpg" in tag)
        self.assertIn("/static/images/optimised/hero/hero-9/kiti_jpg-400w.webp 400w", hero)
        self.assertIn('fetchpriority="high"', hero)
        self.assertNotIn('loading="lazy"', hero)

    def test_home_below_the_fold_images_are_lazy(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        map_img = next(tag for tag in html.split("<img")[1:] if "map4_png" in tag)
        self.assertIn('loading="lazy" decoding="async"', map_img)
        self.assertIn('srcset="', map_img)
        self.assertNotIn("map4.png", html)  # the 1.5 MB original is no longer used
        self.assertEqual(html.count('fetchpriority="high"'), 1)

    def test_fonts_are_self_hosted(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn("fonts.gstatic.com", html)
        self.assertIn('rel="preload"', html)
        self.assertIn("jost-latin.woff2", html)
        privacy = self.client.get(reverse("privacy")).content.decode()
        self.assertNotIn("Google Fonts", privacy)


# ---------------------------------------------------------------------------
# Roadmap 4B: canonical, Open Graph / Twitter, JSON-LD
# ---------------------------------------------------------------------------
def _ld_blocks(html):
    import json
    import re

    return [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]


def _ld(html, type_name):
    return [b for b in _ld_blocks(html) if b["@type"] == type_name or type_name in b["@type"]]


def _meta(html, attr, name):
    import re

    match = re.search(rf'<meta {attr}="{re.escape(name)}" content="([^"]*)">', html)
    return match.group(1) if match else None


@override_settings(SITE_URL="https://example.org")
class CanonicalTests(TestCase):
    def setUp(self):
        from .models import PropertyType

        self.project = Project.objects.create(name="Livadia Apartments", location="Livadia, Larnaca")
        apartment = PropertyType.objects.create(name="2 Bedroom Apartment", slug="2-bedroom-apartment")
        self.unit = Property.objects.create(project=self.project, name="Apartment 201", property_type=apartment)

    def canonical(self, url):
        import re

        html = self.client.get(url).content.decode()
        found = re.findall(r'<link rel="canonical" href="([^"]+)">', html)
        self.assertEqual(len(found), 1, url)
        return found[0], html

    def test_canonical_is_absolute_from_site_url_on_main_pages(self):
        pages = {
            reverse("developments:home"): "https://example.org/",
            self.project.get_absolute_url(): f"https://example.org{self.project.get_absolute_url()}",
            self.unit.get_absolute_url(): f"https://example.org{self.unit.get_absolute_url()}",
            reverse("developments:contact"): "https://example.org/contact/",
            reverse("privacy"): "https://example.org/privacy/",
        }
        for url, expected in pages.items():
            canonical, html = self.canonical(url)
            self.assertEqual(canonical, expected)
            self.assertEqual(_meta(html, "property", "og:url"), expected)  # og:url = canonical

    def test_tracking_parameters_are_dropped_but_page_is_kept(self):
        url = self.unit.get_absolute_url()
        canonical, _ = self.canonical(f"{url}?utm_source=facebook&utm_medium=cpc&fbclid=abc&gclid=x")
        self.assertEqual(canonical, f"https://example.org{url}")
        self.assertNotIn("utm_", canonical)
        canonical, _ = self.canonical(reverse("developments:property_list") + "?page=1&utm_source=x")
        self.assertEqual(canonical, "https://example.org/properties/")

    def test_paginated_list_keeps_page_number(self):
        for i in range(13):  # 12 per page
            Property.objects.create(project=self.project, name=f"Unit {i}")
        canonical, _ = self.canonical(reverse("developments:property_list") + "?page=2&utm_campaign=y")
        self.assertEqual(canonical, "https://example.org/properties/?page=2")

    def test_404_has_no_canonical(self):
        response = self.client.get("/no-such-page/")
        self.assertEqual(response.status_code, 404)
        html = response.content.decode()
        self.assertNotIn('rel="canonical"', html)
        self.assertNotIn("og:url", html)


@override_settings(SITE_URL="https://example.org")
class OpenGraphTests(TestCase):
    def test_tags_match_title_and_description(self):
        html = self.client.get(reverse("developments:contact")).content.decode()
        title = html.split("<title>")[1].split("</title>")[0]
        description = _meta(html, "name", "description")
        self.assertEqual(_meta(html, "property", "og:title"), title)
        self.assertEqual(_meta(html, "name", "twitter:title"), title)
        self.assertEqual(_meta(html, "property", "og:description"), description)
        self.assertEqual(_meta(html, "name", "twitter:description"), description)
        self.assertEqual(_meta(html, "property", "og:site_name"), "A.D Homeshelter")
        self.assertEqual(_meta(html, "property", "og:type"), "website")
        self.assertEqual(_meta(html, "property", "og:locale"), "en_GB")
        self.assertEqual(_meta(html, "name", "twitter:card"), "summary_large_image")

    @override_settings(WHITENOISE_USE_FINDERS=True, WHITENOISE_AUTOREFRESH=True)
    def test_default_og_image_is_absolute_and_served(self):
        from django.test import Client

        html = self.client.get(reverse("developments:home")).content.decode()
        image = _meta(html, "property", "og:image")
        self.assertTrue(image.startswith("https://example.org/static/"), image)
        self.assertEqual(_meta(html, "name", "twitter:image"), image)
        self.assertEqual(_meta(html, "property", "og:image:width"), "1200")
        self.assertEqual(_meta(html, "property", "og:image:height"), "630")
        self.assertTrue(_meta(html, "property", "og:image:alt"))
        response = Client().get(image.removeprefix("https://example.org"))
        self.assertEqual(response.status_code, 200)
        body = b"".join(response.streaming_content) if response.streaming else response.content
        self.assertLess(len(body), 300 * 1024)


@override_settings(SITE_URL="https://example.org")
class SocialImageTests(_MediaTestCase):
    def test_project_page_uses_its_1200x630_jpeg(self):
        from PIL import Image

        from . import images

        project = Project.objects.create(name="Livadia Apartments", main_image_alt="Livadia front")
        with self.captureOnCommitCallbacks(execute=True):
            project.main_image = self.upload("front.jpg", _jpeg(1600, 1200))
            project.save()
        social = images.social_name(project.main_image.name)
        with Image.open(f"{self.media_root}/{social}") as image:
            self.assertEqual((image.format, image.size), ("JPEG", (1200, 630)))
        self.assertLess(len(open(f"{self.media_root}/{social}", "rb").read()), 300 * 1024)  # noqa: PTH123, SIM115

        html = self.client.get(project.get_absolute_url()).content.decode()
        og_image = _meta(html, "property", "og:image")
        self.assertTrue(og_image.endswith("resized/projects/front_jpg-og.jpg"), og_image)
        self.assertTrue(og_image.startswith("http"), og_image)
        self.assertEqual(_meta(html, "property", "og:image:alt"), "Livadia front")

        # A unit without its own photo shares its project's image.
        unit = Property.objects.create(project=project, name="Apartment 201")
        html = self.client.get(unit.get_absolute_url()).content.decode()
        self.assertEqual(_meta(html, "property", "og:image"), og_image)


@override_settings(
    SITE_URL="https://example.org", COMPANY_PHONE="+357 1", COMPANY_EMAIL="hi@example.org",
    COMPANY_ADDRESS="Larnaca, Cyprus", COMPANY_FACEBOOK_URL="https://facebook.com/adh", COMPANY_INSTAGRAM_URL="",
)
class StructuredDataTests(TestCase):
    def setUp(self):
        from .models import PropertyType

        self.apartment = PropertyType.objects.create(name="2 Bedroom Apartment", slug="2-bedroom-apartment")
        self.villa = PropertyType.objects.create(name="Villa", slug="villa")
        self.project = Project.objects.create(
            name="Livadia Apartments", location="Livadia, Larnaca", short_description='A "quiet" street </script>',
        )

    def unit(self, **fields):
        fields.setdefault("property_type", self.apartment)
        return Property.objects.create(project=self.project, name=fields.pop("name", "Apartment 201"), **fields)

    def test_home_has_one_valid_organization(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        orgs = _ld(html, "Organization")
        self.assertEqual(len(orgs), 1)
        org = orgs[0]
        self.assertEqual(org["@type"], ["Organization", "HomeAndConstructionBusiness"])
        self.assertEqual(org["url"], "https://example.org/")
        self.assertTrue(org["logo"].startswith("https://example.org/static/"))
        self.assertEqual(org["telephone"], "+357 1")
        self.assertEqual(org["email"], "hi@example.org")
        self.assertEqual(org["address"], {"@type": "PostalAddress", "addressLocality": "Larnaca", "addressCountry": "CY"})
        self.assertEqual(org["sameAs"], ["https://facebook.com/adh"])  # empty Instagram left out
        self.assertEqual(_ld(html, "BreadcrumbList"), [])  # no breadcrumb on the home page

    def test_project_page_json_ld_parses_and_escapes(self):
        self.unit()
        html = self.client.get(self.project.get_absolute_url()).content.decode()
        self.assertNotIn('</script> "', html)  # the description can't close the script tag
        place = _ld(html, "ApartmentComplex")[0]
        self.assertEqual(place["name"], "Livadia Apartments")
        self.assertEqual(place["description"], 'A "quiet" street </script>')
        self.assertEqual(place["address"]["addressLocality"], "Livadia")
        self.assertEqual(place["url"], f"https://example.org{self.project.get_absolute_url()}")
        crumbs = _ld(html, "BreadcrumbList")[0]["itemListElement"]
        self.assertEqual([c["name"] for c in crumbs], ["Home", "Projects", "Livadia Apartments"])

    def test_property_page_apartment_with_offer(self):
        unit = self.unit(bedrooms=2, bathrooms=1, internal_area=79, price=250000, status=Property.Status.AVAILABLE)
        html = self.client.get(unit.get_absolute_url()).content.decode()
        data = _ld(html, "Apartment")[0]
        self.assertEqual(data["numberOfRooms"], 2)
        self.assertEqual(data["numberOfBathroomsTotal"], 1)
        self.assertEqual(data["floorSize"], {"@type": "QuantitativeValue", "value": 79, "unitCode": "MTK"})
        self.assertEqual(data["containedInPlace"]["name"], "Livadia Apartments")
        self.assertEqual(data["offers"], {
            "@type": "Offer", "price": 250000, "priceCurrency": "EUR",
            "url": f"https://example.org{unit.get_absolute_url()}", "availability": "https://schema.org/InStock",
        })
        crumbs = _ld(html, "BreadcrumbList")[0]["itemListElement"]
        self.assertEqual([c["name"] for c in crumbs], ["Home", "Properties", "Apartment 201"])

    def test_offer_only_for_numeric_prices(self):
        on_request = self.unit(name="A", price=250000, price_on_request=True)
        no_price = self.unit(name="B")
        for unit in (on_request, no_price):
            html = self.client.get(unit.get_absolute_url()).content.decode()
            self.assertNotIn("offers", _ld(html, "Apartment")[0])

    def test_availability_mapping_and_sold_out(self):
        expected = {
            Property.Status.AVAILABLE: "https://schema.org/InStock",
            Property.Status.RESERVED: "https://schema.org/LimitedAvailability",
            Property.Status.UNDER_CONSTRUCTION: "https://schema.org/PreOrder",
            Property.Status.SOLD: "https://schema.org/SoldOut",
        }
        for status, availability in expected.items():
            unit = self.unit(name=f"Unit {status}", price=100000, status=status)
            html = self.client.get(unit.get_absolute_url()).content.decode()
            self.assertEqual(_ld(html, "Apartment")[0]["offers"]["availability"], availability, status)

    def test_houses_and_villas_are_single_family_residences(self):
        house_project = Project.objects.create(name="Aradippou Houses", location="Aradippou, Larnaca")
        villa = Property.objects.create(project=house_project, name="Kalavryton 10", property_type=self.villa)
        html = self.client.get(villa.get_absolute_url()).content.decode()
        self.assertEqual(len(_ld(html, "SingleFamilyResidence")), 1)
        html = self.client.get(house_project.get_absolute_url()).content.decode()
        self.assertEqual(len(_ld(html, "Place")), 1)  # not an apartment complex

    def test_inner_pages_have_matching_breadcrumbs(self):
        expected = {
            reverse("developments:contact"): "Contact Us",
            reverse("about"): "About Us",
            reverse("developments:project_list"): "Projects",
            reverse("developments:property_list"): "Properties",
            reverse("privacy"): "Privacy Policy",
            reverse("cookies"): "Cookie Policy",
            reverse("terms"): "Terms of Use",
        }
        for url, name in expected.items():
            html = self.client.get(url).content.decode()
            crumbs = _ld(html, "BreadcrumbList")[0]["itemListElement"]
            self.assertEqual([c["name"] for c in crumbs], ["Home", name], url)
            self.assertEqual(crumbs[-1]["item"], f"https://example.org{url}")


# ---------------------------------------------------------------------------
# Phase 4B: property filters (4.7)
# ---------------------------------------------------------------------------
@override_settings(SITE_URL="https://example.org")
class PropertyFilterTests(TestCase):
    url = reverse("developments:property_list")

    @classmethod
    def setUpTestData(cls):
        from .models import PropertyType

        apartment = PropertyType.objects.create(name="2 Bedroom Apartment")
        villa = PropertyType.objects.create(name="Villa")
        cls.livadia = Project.objects.create(name="Livadia Apartments")
        cls.aradippou = Project.objects.create(name="Aradippou Houses")
        status = Property.Status

        def unit(project, name, unit_status, bedrooms, unit_type):
            return Property.objects.create(
                project=project, name=name, status=unit_status, bedrooms=bedrooms, property_type=unit_type,
            )

        cls.a1 = unit(cls.livadia, "Apartment 101", status.UNDER_CONSTRUCTION, 2, apartment)
        cls.a2 = unit(cls.livadia, "Apartment 102", status.AVAILABLE, 2, apartment)
        cls.a3 = unit(cls.livadia, "Apartment 103", status.RESERVED, 1, apartment)
        cls.a4 = unit(cls.livadia, "Apartment 104", status.SOLD, 2, apartment)
        cls.b1 = unit(cls.aradippou, "Villa 1", status.SOLD, 4, villa)
        cls.b2 = unit(cls.aradippou, "Villa 2", status.AVAILABLE, 5, villa)

    def names(self, query=""):
        resp = self.client.get(self.url + query)
        self.assertEqual(resp.status_code, 200, query)
        return [p.name for p in resp.context["properties"]]

    def test_project_filter(self):
        self.assertCountEqual(
            self.names("?project=livadia-apartments"),
            ["Apartment 101", "Apartment 102", "Apartment 103", "Apartment 104"],
        )

    def test_bedrooms_filter(self):
        self.assertCountEqual(self.names("?bedrooms=2"), ["Apartment 101", "Apartment 102", "Apartment 104"])
        self.assertEqual(self.names("?bedrooms=1"), ["Apartment 103"])
        # "4" is 4 or more.
        self.assertCountEqual(self.names("?bedrooms=4"), ["Villa 1", "Villa 2"])

    def test_type_filter(self):
        self.assertCountEqual(self.names("?type=villa"), ["Villa 1", "Villa 2"])

    def test_status_filter(self):
        self.assertEqual(self.names("?status=reserved"), ["Apartment 103"])
        self.assertEqual(self.names("?status=under_construction"), ["Apartment 101"])
        self.assertCountEqual(self.names("?status=sold"), ["Apartment 104", "Villa 1"])
        self.assertCountEqual(self.names("?status=available"), ["Apartment 102", "Villa 2"])
        self.assertCountEqual(
            self.names("?status=not_sold"),
            ["Apartment 101", "Apartment 102", "Apartment 103", "Villa 2"],
        )

    def test_combined_filters(self):
        self.assertEqual(self.names("?project=livadia-apartments&bedrooms=2&status=available"), ["Apartment 102"])
        self.assertEqual(self.names("?project=aradippou-houses&type=villa&status=not_sold"), ["Villa 2"])
        self.assertEqual(self.names("?project=aradippou-houses&bedrooms=1"), [])

    def test_invalid_values_are_ignored(self):
        everything = self.names()
        self.assertEqual(len(everything), 6)
        for query in ("?bedrooms=abc", "?project=no-such-project", "?type=castle", "?status=bogus",
                      "?bedrooms=-1&status=%00", "?project=&bedrooms="):
            self.assertEqual(self.names(query), everything, query)
        # A valid filter still applies next to an invalid one.
        self.assertEqual(len(self.names("?project=livadia-apartments&bedrooms=abc")), 4)
        html = self.client.get(self.url + "?bedrooms=abc").content.decode()
        self.assertNotIn('name="robots"', html)

    def test_default_order_on_sale_first_sold_last(self):
        # Available + Under construction (by project, then name), Reserved, Sold.
        self.assertEqual(self.names(), [
            "Villa 2", "Apartment 101", "Apartment 102",
            "Apartment 103",
            "Villa 1", "Apartment 104",
        ])

    def test_results_count_and_clear_link(self):
        html = self.client.get(self.url).content.decode()
        self.assertIn("6 properties", html)
        self.assertNotIn("Clear filters", html)
        html = self.client.get(self.url + "?status=reserved").content.decode()
        self.assertIn("1 property", html)
        self.assertIn("Clear filters", html)
        self.assertIn('<option value="reserved" selected>', html)

    def test_filtered_page_noindex_and_clean_canonical(self):
        html = self.client.get(self.url + "?project=livadia-apartments&utm_source=x").content.decode()
        self.assertIn('<meta name="robots" content="noindex, follow">', html)
        self.assertIn('<link rel="canonical" href="https://example.org/properties/">', html)
        self.assertIn('<meta property="og:url" content="https://example.org/properties/">', html)
        html = self.client.get(self.url).content.decode()
        self.assertNotIn('name="robots"', html)
        self.assertIn('<link rel="canonical" href="https://example.org/properties/">', html)

    def test_pagination_keeps_filters(self):
        for i in range(12):
            Property.objects.create(project=self.livadia, name=f"Extra {i:02}", bedrooms=2)
        html = self.client.get(self.url + "?project=livadia-apartments&utm_source=x").content.decode()
        self.assertIn('href="?project=livadia-apartments&amp;page=2"', html)
        # Only the filters are carried over, not tracking parameters.
        pagination = html.split('class="pagination')[1].split("</section>")[0]
        self.assertNotIn("utm_source", pagination)
        # Page 2 of a filtered view: still noindex, canonical the clean list.
        html = self.client.get(self.url + "?project=livadia-apartments&page=2").content.decode()
        self.assertIn('<link rel="canonical" href="https://example.org/properties/">', html)
        self.assertIn('name="robots" content="noindex, follow"', html)
        # Unfiltered pagination keeps ?page=N as before.
        html = self.client.get(self.url + "?page=2").content.decode()
        self.assertIn('<link rel="canonical" href="https://example.org/properties/?page=2">', html)
        self.assertIn('href="?page=1"', html)
        self.assertNotIn('name="robots"', html)

    def test_sitemap_unchanged(self):
        xml = self.client.get("/sitemap.xml").content.decode()
        self.assertIn("/properties/</loc>", xml)
        self.assertNotIn("?project=", xml)
        self.assertNotIn("?status=", xml)

    def test_homepage_lists_only_unsold_units(self):
        self.a4.is_featured = True
        self.a4.save()
        units = self.client.get("/").context["featured_properties"]
        names = [p.name for p in units]
        self.assertNotIn("Apartment 104", names)
        self.assertNotIn("Villa 1", names)
        self.assertEqual(names, ["Villa 2", "Apartment 101", "Apartment 102", "Apartment 103"])

    def test_homepage_featured_first_within_group(self):
        self.a2.is_featured = True
        self.a2.save()
        names = [p.name for p in self.client.get("/").context["featured_properties"]]
        self.assertEqual(names[0], "Apartment 102")

    def test_homepage_section_hidden_when_all_sold(self):
        Property.objects.update(status=Property.Status.SOLD)
        html = self.client.get("/").content.decode()
        self.assertNotIn("CHOOSE AN</span><br>", html)

    def test_project_page_links_to_its_units(self):
        html = self.client.get(self.livadia.get_absolute_url()).content.decode()
        self.assertIn(
            'href="/properties/?project=livadia-apartments" class="arrowButton',
            html,
        )
        self.assertIn("View all available units in Livadia Apartments", html)


# ---------------------------------------------------------------------------
# Phase 4B: security hardening (4.9)
# ---------------------------------------------------------------------------
class ErrorPageTests(TestCase):
    def test_404_is_friendly_and_has_404_status(self):
        resp = self.client.get("/no-such-page/")
        self.assertEqual(resp.status_code, 404)
        html = resp.content.decode()
        self.assertNotIn("Resolver404", html)
        self.assertIn("Page not found", html)
        for name in ("home", "project_list", "property_list", "contact"):
            self.assertIn(f'href="{reverse("developments:" + name)}"', html)
        self.assertNotIn('rel="canonical"', html)

    def test_404_for_missing_object_hides_exception(self):
        resp = self.client.get("/properties/no-such-unit/")
        self.assertEqual(resp.status_code, 404)
        self.assertNotIn("No property found", resp.content.decode())
        self.assertNotIn("matching the query", resp.content.decode())

    def test_500_template_has_links_and_no_details(self):
        from django.template.loader import render_to_string

        html = render_to_string("500.html")
        self.assertIn("Something went wrong", html)
        self.assertIn(f'href="{reverse("developments:contact")}"', html)


def _production_settings():
    """config.settings.production imported with dummy env values, so the real
    production values (HSTS, CSP, sign-up, DEBUG) are what the tests check."""
    import importlib
    import os
    import sys
    from unittest import mock

    env = {
        "DJANGO_SECRET_KEY": "test-only", "DJANGO_ADMIN_URL": "secret-admin/",
        "EMAIL_HOST": "smtp.example.com", "EMAIL_HOST_USER": "u", "EMAIL_HOST_PASSWORD": "p",
        "SENTRY_DSN": "",
    }
    keep = ("DJANGO_SECURE_HSTS_SECONDS", "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
            "DJANGO_CSP_ENFORCE", "DJANGO_ACCOUNT_ALLOW_REGISTRATION", "DJANGO_DEBUG")
    with mock.patch.dict(os.environ, env):
        for key in keep:
            os.environ.pop(key, None)
        sys.modules.pop("config.settings.production", None)
        module = importlib.import_module("config.settings.production")
    sys.modules.pop("config.settings.production", None)
    return module


class SecurityHeaderTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.prod = _production_settings()

    def prod_settings(self):
        return override_settings(
            SECURE_HSTS_SECONDS=self.prod.SECURE_HSTS_SECONDS,
            SECURE_HSTS_INCLUDE_SUBDOMAINS=self.prod.SECURE_HSTS_INCLUDE_SUBDOMAINS,
            SECURE_HSTS_PRELOAD=self.prod.SECURE_HSTS_PRELOAD,
            SECURE_CONTENT_TYPE_NOSNIFF=self.prod.SECURE_CONTENT_TYPE_NOSNIFF,
            SECURE_CSP=getattr(self.prod, "SECURE_CSP", {}),
            SECURE_CSP_REPORT_ONLY=getattr(self.prod, "SECURE_CSP_REPORT_ONLY", {}),
        )

    def test_production_values(self):
        self.assertEqual(self.prod.SECURE_HSTS_SECONDS, 31536000)
        self.assertFalse(self.prod.SECURE_HSTS_INCLUDE_SUBDOMAINS)
        self.assertFalse(self.prod.SECURE_HSTS_PRELOAD)
        self.assertFalse(self.prod.DEBUG)
        self.assertFalse(self.prod.ACCOUNT_ALLOW_REGISTRATION)
        self.assertNotEqual(self.prod.ADMIN_URL, "admin/")
        # Report-only until switched to enforcing.
        self.assertFalse(getattr(self.prod, "SECURE_CSP", {}))
        self.assertTrue(self.prod.SECURE_CSP_REPORT_ONLY)

    def test_headers_on_pages(self):
        with self.prod_settings():
            resp = self.client.get("/", secure=True)
        self.assertEqual(resp.headers["Strict-Transport-Security"], "max-age=31536000")
        self.assertEqual(resp.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(resp.headers["Referrer-Policy"], "same-origin")
        self.assertEqual(resp.headers["X-Frame-Options"], "DENY")
        self.assertEqual(
            resp.headers["Permissions-Policy"],
            "camera=(), microphone=(), geolocation=(), payment=(), usb=(), browsing-topics=()",
        )
        self.assertNotIn("Content-Security-Policy", resp.headers)
        csp = resp.headers["Content-Security-Policy-Report-Only"]
        self.assertIn("default-src 'self'", csp)
        self.assertIn("style-src 'self' 'unsafe-inline'", csp)
        self.assertIn("img-src 'self' data:", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("unsafe-eval", csp)

    def test_inline_script_carries_the_csp_nonce(self):
        import re

        with self.prod_settings():
            resp = self.client.get("/", secure=True)
        nonce = re.search(r"script-src 'self' 'nonce-([^']+)'", resp.headers["Content-Security-Policy-Report-Only"])
        self.assertIsNotNone(nonce)
        self.assertIn(f'<script nonce="{nonce.group(1)}">', resp.content.decode())

    def test_enforcing_switch(self):
        import os
        from unittest import mock

        with mock.patch.dict(os.environ, {"DJANGO_CSP_ENFORCE": "True"}):
            prod = _production_settings_enforced()
        self.assertTrue(prod.SECURE_CSP)
        self.assertFalse(getattr(prod, "SECURE_CSP_REPORT_ONLY", {}))

    def test_signup_closed(self):
        with override_settings(ACCOUNT_ALLOW_REGISTRATION=self.prod.ACCOUNT_ALLOW_REGISTRATION):
            html = self.client.get(reverse("account_signup")).content.decode()
        self.assertNotIn('name="password1"', html)


def _production_settings_enforced():
    """Like _production_settings() but keeps DJANGO_CSP_ENFORCE from the env."""
    import importlib
    import os
    import sys
    from unittest import mock

    env = {
        "DJANGO_SECRET_KEY": "test-only", "DJANGO_ADMIN_URL": "secret-admin/",
        "EMAIL_HOST": "smtp.example.com", "EMAIL_HOST_USER": "u", "EMAIL_HOST_PASSWORD": "p",
        "SENTRY_DSN": "",
    }
    with mock.patch.dict(os.environ, env):
        sys.modules.pop("config.settings.production", None)
        module = importlib.import_module("config.settings.production")
    sys.modules.pop("config.settings.production", None)
    return module

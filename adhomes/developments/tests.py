import time

from django.core import mail
from django.core import signing
from django.core.cache import cache
from django.test import TestCase
from django.test import override_settings
from django.urls import reverse

from .forms import _TS_SALT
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
        self.assertIn(f'href="{reverse("developments:property_list")}"', html)


class CompanySettingsTests(TestCase):
    """1.1 email + 1.6 dead links, driven by COMPANY_* settings."""

    @override_settings(COMPANY_EMAIL="hello@example.com", COMPANY_FACEBOOK_URL="", COMPANY_INSTAGRAM_URL="")
    def test_email_mailto_and_empty_socials_hidden(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertIn('href="mailto:hello@example.com"', html)
        self.assertNotIn("adhomeshelter.com", html)
        self.assertNotIn("icon-facebook", html)
        self.assertNotIn(">Facebook<", html)
        self.assertNotIn('href="#"', html)
        self.assertNotIn(">Gallery<", html)

    @override_settings(COMPANY_EMAIL="", COMPANY_FACEBOOK_URL="https://facebook.com/adh")
    def test_empty_email_hidden_and_social_link_rendered(self):
        html = self.client.get(reverse("developments:home")).content.decode()
        self.assertNotIn("mailto:", html)
        self.assertIn('href="https://facebook.com/adh" class="icon-facebook" target="_blank" rel="noopener"', html)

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

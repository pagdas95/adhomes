import time

from django import forms
from django.core import signing
from django.utils import timezone

from .models import Lead

# Submissions faster than this after the form was rendered are treated as bots.
MIN_SUBMIT_SECONDS = 3
MESSAGE_MAX_LENGTH = 2000
_TS_SALT = "developments.leadform.ts"


class ProtectedLeadForm(forms.ModelForm):
    """Base for the public lead forms, all posted to the lead_create view.

    Spam protection (both invisible to real visitors):
    - `website` is a honeypot: hidden off-screen, so only bots fill it in.
    - `ts` is a signed render timestamp: instant submissions are bots.
    """

    website = forms.CharField(required=False)
    ts = forms.CharField(required=False, widget=forms.HiddenInput())

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["website"].widget.attrs.update(
            {"tabindex": "-1", "autocomplete": "off"},
        )
        if not self.is_bound:
            self.initial["ts"] = signing.TimestampSigner(salt=_TS_SALT).sign(
                str(int(time.time())),
            )

    def is_spam(self):
        """True if the honeypot was filled or the form came back too fast.

        Call after is_valid(). A missing or tampered timestamp counts as spam:
        every real form carries one from the server-side render.
        """
        if self.cleaned_data.get("website"):
            return True
        try:
            rendered = int(
                signing.TimestampSigner(salt=_TS_SALT).unsign(
                    self.cleaned_data.get("ts") or "",
                ),
            )
        except (signing.BadSignature, ValueError):
            return True
        return time.time() - rendered < MIN_SUBMIT_SECONDS


class LeadForm(ProtectedLeadForm):
    """Public contact / viewing-request form -> saves a Lead.

    Rendered on every page (see context_processors.lead_form). `project` /
    `property` arrive as hidden fields so the email says which development or
    unit the visitor was looking at; clean() checks they belong together.
    """

    UNAVAILABLE = "This project or property is no longer available. Please refresh the page and try again."
    MISMATCH = "The selected property does not belong to this project. Please refresh the page and try again."
    PAST_DATE = "Please choose today or a later date for the viewing."

    message = forms.CharField(
        required=False,
        max_length=MESSAGE_MAX_LENGTH,
        widget=forms.Textarea(attrs={"rows": 3}),
    )

    class Meta:
        model = Lead
        fields = [
            "name", "email", "phone", "contact_method", "message",
            "preferred_date", "project", "property",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"autocomplete": "name"}),
            "email": forms.EmailInput(attrs={"autocomplete": "email"}),
            "phone": forms.TextInput(attrs={"type": "tel", "autocomplete": "tel"}),
            "contact_method": forms.RadioSelect(),
            "preferred_date": forms.DateInput(attrs={"type": "date"}),
            "project": forms.HiddenInput(),
            "property": forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Email + name are required by the model; the rest is optional.
        self.fields["phone"].required = False
        # Older pages may not send it; clean_contact_method falls back to the default.
        self.fields["contact_method"].required = False
        for name in ("project", "property"):
            self.fields[name].error_messages["invalid_choice"] = self.UNAVAILABLE
        self.fields["preferred_date"].widget.attrs["min"] = timezone.localdate().isoformat()

    def clean_contact_method(self):
        return self.cleaned_data.get("contact_method") or Lead.ContactMethod.WHATSAPP

    def clean_preferred_date(self):
        value = self.cleaned_data.get("preferred_date")
        if value and value < timezone.localdate():
            raise forms.ValidationError(self.PAST_DATE)
        return value

    def clean(self):
        cleaned = super().clean()
        prop = cleaned.get("property")
        project = cleaned.get("project")
        if prop and project and prop.project_id != project.pk:
            raise forms.ValidationError(self.MISMATCH)
        # A viewing request for a unit also belongs to that unit's project.
        if prop and not project:
            cleaned["project"] = prop.project
        # Viewing dates only make sense for a project or a unit.
        if not (prop or project):
            cleaned["preferred_date"] = None
        return cleaned


class ProjectUpdatesForm(ProtectedLeadForm):
    """Footer "Notify me about new projects" form: email only.

    Saved as a Lead with source=project_updates so these sign-ups can be
    filtered in the admin. Posted with source=project_updates so the view
    picks this form.
    """

    SOURCE = Lead.Source.PROJECT_UPDATES

    class Meta:
        model = Lead
        fields = ["email"]
        widgets = {
            "email": forms.EmailInput(
                attrs={"placeholder": "you@example.com", "autocomplete": "email"},
            ),
        }

    def save(self, commit=True):
        lead = super().save(commit=False)
        lead.source = self.SOURCE
        if commit:
            lead.save()
        return lead

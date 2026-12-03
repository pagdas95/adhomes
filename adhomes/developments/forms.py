import time

from django import forms
from django.core import signing

from .models import Lead

# Submissions faster than this after the form was rendered are treated as bots.
MIN_SUBMIT_SECONDS = 3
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
    unit the visitor was looking at.
    """

    class Meta:
        model = Lead
        fields = [
            "name", "email", "phone", "message",
            "preferred_date", "project", "property",
        ]
        widgets = {
            "name": forms.TextInput(),
            "email": forms.EmailInput(),
            "phone": forms.TextInput(attrs={"type": "tel"}),
            "message": forms.Textarea(attrs={"rows": 3}),
            "preferred_date": forms.DateInput(attrs={"type": "date"}),
            "project": forms.HiddenInput(),
            "property": forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Email + name are required by the model; the rest is optional.
        self.fields["message"].required = False
        self.fields["phone"].required = False

    def clean(self):
        cleaned = super().clean()
        # A viewing request for a unit also belongs to that unit's project.
        prop = cleaned.get("property")
        if prop and not cleaned.get("project"):
            cleaned["project"] = prop.project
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

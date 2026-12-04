import time

from django import forms
from django.core import signing
from django.utils import timezone

from .models import Lead
from .models import Project
from .models import Property
from .models import PropertyType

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


class PropertyFilterForm(forms.Form):
    """GET filters on /properties/ (roadmap 4.7). Every field is optional; a
    field with an invalid value (?bedrooms=abc, an unknown project) is simply
    ignored, so a bad URL never errors."""

    # "Not sold" backs the sold-unit page's "See available units" link: units
    # still on sale are mostly "Under construction", not "Available".
    NOT_SOLD = "not_sold"
    STATUS_CHOICES = [
        ("", "Any"),
        (NOT_SOLD, "Not sold"),
        (Property.Status.AVAILABLE, "Available"),
        (Property.Status.RESERVED, "Reserved"),
        (Property.Status.UNDER_CONSTRUCTION, "Under construction"),
        (Property.Status.SOLD, "Sold"),
    ]
    BEDROOM_CHOICES = [("", "Any"), ("1", "1"), ("2", "2"), ("3", "3"), ("4", "4+")]
    BEDROOMS_OR_MORE = 4  # "4" means 4 or more

    project = forms.ModelChoiceField(
        queryset=Project.objects.none(), to_field_name="slug",
        required=False, empty_label="Any",
    )
    bedrooms = forms.ChoiceField(choices=BEDROOM_CHOICES, required=False)
    type = forms.ModelChoiceField(
        queryset=PropertyType.objects.none(), to_field_name="slug",
        required=False, empty_label="Any", label="Property type",
    )
    status = forms.ChoiceField(choices=STATUS_CHOICES, required=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Only projects and types that have units, so no option is a dead end.
        self.fields["project"].queryset = (
            Project.objects.filter(properties__isnull=False).distinct().order_by("order", "name")
        )
        self.fields["type"].queryset = (
            PropertyType.objects.filter(properties__isnull=False).distinct().order_by("order", "name")
        )

    def valid_data(self):
        """Cleaned values of the fields that validated; invalid ones are dropped."""
        self.is_valid()
        return {k: v for k, v in self.cleaned_data.items() if v not in (None, "")}

    def active_filters(self):
        """{field: submitted value} of the valid, non-empty filters, in field
        order (used to rebuild pagination links)."""
        valid = self.valid_data()
        return {name: self.data[name] for name in self.fields if name in valid}

    def filter(self, queryset):
        data = self.valid_data()
        if "project" in data:
            queryset = queryset.filter(project=data["project"])
        if "type" in data:
            queryset = queryset.filter(property_type=data["type"])
        if "bedrooms" in data:
            bedrooms = int(data["bedrooms"])
            if bedrooms >= self.BEDROOMS_OR_MORE:
                queryset = queryset.filter(bedrooms__gte=bedrooms)
            else:
                queryset = queryset.filter(bedrooms=bedrooms)
        status = data.get("status")
        if status == self.NOT_SOLD:
            queryset = queryset.exclude(status=Property.Status.SOLD)
        elif status:
            queryset = queryset.filter(status=status)
        return queryset

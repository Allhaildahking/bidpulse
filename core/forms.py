from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError
import unicodedata
from datetime import date

from core.models import ClientProfile, Feedback, ProfileFilter, User


class SignUpForm(UserCreationForm):
    email = forms.EmailField()
    timezone = forms.CharField(initial="America/New_York", help_text="Filled in from your device. Change it if it is wrong.")

    def clean_email(self):
        email = self.cleaned_data["email"].strip()
        if User.objects.filter(email__iexact=email).exists():
            raise ValidationError("An account with this email address already exists.")
        return email

    class Meta:
        model = User
        fields = ("username", "email", "timezone")

    def clean_timezone(self):
        from core.models import validate_timezone
        value = self.cleaned_data["timezone"].strip()
        validate_timezone(value)
        return value


class ClientProfileForm(forms.ModelForm):
    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user or getattr(self.instance, "user", None)

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        if self.user and ClientProfile.objects.filter(
            user=self.user, archived_at__isnull=True, name__iexact=name
        ).exclude(pk=self.instance.pk).exists():
            raise ValidationError("A profile with this name already exists.")
        return name

    class Meta:
        model = ClientProfile
        fields = ("name", "description", "is_active")
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class ProfileFilterForm(forms.ModelForm):
    def __init__(self, *args, profile=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile or getattr(self.instance, "profile", None)
        # Model validation compares the two deadline bounds, so it needs the profile.
        if profile:
            self.instance.profile = profile

    def clean_value(self):
        value = " ".join(self.cleaned_data["value"].split())
        filter_type = self.cleaned_data.get("filter_type")
        if filter_type in {
            ProfileFilter.FilterType.DEADLINE_FROM,
            ProfileFilter.FilterType.DEADLINE_TO,
        }:
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ValidationError("Deadline filters must use a real date in YYYY-MM-DD format.")
        return value

    def clean(self):
        cleaned = super().clean()
        filter_type = cleaned.get("filter_type")
        value = cleaned.get("value")
        if self.profile and filter_type and value:
            normalized = unicodedata.normalize("NFKC", " ".join(value.split())).casefold()
            duplicate = self.profile.filters.filter(
                filter_type=filter_type, normalized_value=normalized
            ).exclude(pk=self.instance.pk).exists()
            if duplicate:
                self.add_error("value", "This filter already exists for this profile.")
            elif filter_type in {
                ProfileFilter.FilterType.DEADLINE_FROM, ProfileFilter.FilterType.DEADLINE_TO
            } and self.profile.filters.filter(filter_type=filter_type).exclude(pk=self.instance.pk).exists():
                self.add_error("value", "You already have this deadline filter. Remove it first, then add the new date.")
        return cleaned

    class Meta:
        model = ProfileFilter
        fields = ("filter_type", "value")
        widgets = {
            "filter_type": forms.Select(),
            "value": forms.TextInput(attrs={"placeholder": "e.g. 541512 or IT support"}),
        }


class AccountSettingsForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["email"].required = True

    def clean_notification_email(self):
        address = (self.cleaned_data.get("notification_email") or "").strip()
        account_email = (self.cleaned_data.get("email") or "").strip()
        if address and address.casefold() != account_email.casefold():
            raise ValidationError(
                "Use your verified account email for alerts. Secondary address verification is not available yet."
            )
        return address

    class Meta:
        model = User
        fields = ("email", "notification_email", "email_notifications_enabled", "timezone")


class FeedbackForm(forms.ModelForm):
    class Meta:
        model = Feedback
        fields = ("kind", "message")
        labels = {"kind": "What is it about?", "message": "Your message"}
        widgets = {"message": forms.Textarea(attrs={"rows": 5})}


class ReplyForm(forms.Form):
    reply = forms.CharField(max_length=2000, widget=forms.Textarea(attrs={"rows": 4}))

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.core.exceptions import ValidationError

from core.models import ClientProfile, ProfileFilter, User


class SignUpForm(UserCreationForm):
    email = forms.EmailField()
    timezone = forms.CharField(initial="America/New_York", help_text="IANA timezone, e.g. America/New_York.")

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
    class Meta:
        model = ClientProfile
        fields = ("name", "description", "is_active")
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}


class ProfileFilterForm(forms.ModelForm):
    class Meta:
        model = ProfileFilter
        fields = ("filter_type", "value")
        widgets = {
            "filter_type": forms.Select(),
            "value": forms.TextInput(attrs={"placeholder": "e.g. 541512 or IT support"}),
        }


class AccountSettingsForm(forms.ModelForm):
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

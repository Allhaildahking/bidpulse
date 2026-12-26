from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import (
    Alert,
    AlertItem,
    ClientProfile,
    IngestionRun,
    Match,
    Notice,
    NoticeVersion,
    PollingState,
    ProfileBackfillRun,
    ProfileFilter,
    Subscription,
    User,
)


@admin.register(User)
class BrassfernUserAdmin(UserAdmin):
    fieldsets = UserAdmin.fieldsets + (
        ("Brassfern preferences", {"fields": ("timezone", "notification_email", "email_notifications_enabled")}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Brassfern preferences", {"fields": ("timezone", "notification_email", "email_notifications_enabled")}),
    )


admin.site.register(Subscription)
admin.site.register(ClientProfile)
admin.site.register(ProfileFilter)
admin.site.register(Notice)
admin.site.register(NoticeVersion)
admin.site.register(Match)
admin.site.register(Alert)
admin.site.register(AlertItem)
admin.site.register(IngestionRun)
admin.site.register(ProfileBackfillRun)
admin.site.register(PollingState)

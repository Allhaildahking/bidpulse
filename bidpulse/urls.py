from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import path

from core import support, views
from core.verification import verify_email

urlpatterns = [
    path("healthz/", views.healthz, name="healthz"),
    path("admin/", admin.site.urls),
    path("accounts/signup/", views.signup, name="signup"),
    path("accounts/login/", auth_views.LoginView.as_view(template_name="core/login.html"), name="login"),
    path("accounts/logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("accounts/password-reset/", auth_views.PasswordResetView.as_view(
        template_name="core/password_reset.html",
        email_template_name="core/password_reset_email.txt",
        subject_template_name="core/password_reset_subject.txt",
        success_url="/accounts/password-reset/done/",
    ), name="password_reset"),
    path("accounts/password-reset/done/", auth_views.PasswordResetDoneView.as_view(
        template_name="core/password_reset_done.html"
    ), name="password_reset_done"),
    path("accounts/reset/<uidb64>/<token>/", auth_views.PasswordResetConfirmView.as_view(
        template_name="core/password_reset_confirm.html",
        success_url="/accounts/reset/complete/",
    ), name="password_reset_confirm"),
    path("accounts/reset/complete/", auth_views.PasswordResetCompleteView.as_view(
        template_name="core/password_reset_complete.html"
    ), name="password_reset_complete"),
    path("privacy/", views.legal_page, {"name": "privacy"}, name="privacy"),
    path("terms/", views.legal_page, {"name": "terms"}, name="terms"),
    path("help/", support.feedback, name="feedback"),
    path("owner/", support.owner_home, name="owner_home"),
    path("owner/reply/<int:feedback_id>/", support.owner_reply, name="owner_reply"),
    path("owner/users/<int:user_id>/", support.owner_user, name="owner_user"),
    path("owner/users/<int:user_id>/action/", support.owner_user_action, name="owner_user_action"),
    path("", views.dashboard, name="dashboard"),
    path("profiles/new/", views.profile_create, name="profile_create"),
    path("profiles/<int:profile_id>/", views.profile_detail, name="profile_detail"),
    path("profiles/<int:profile_id>/backfill/retry/", views.profile_backfill_retry, name="profile_backfill_retry"),
    path("profiles/<int:profile_id>/edit/", views.profile_edit, name="profile_edit"),
    path("profiles/<int:profile_id>/archive/", views.profile_archive, name="profile_archive"),
    path("profiles/<int:profile_id>/filters/<int:filter_id>/delete/", views.filter_delete, name="filter_delete"),
    path("unsubscribe/<str:token>/", views.unsubscribe, name="unsubscribe"),
    path("unsubscribe/<str:token>/one-click/", views.unsubscribe_one_click, name="unsubscribe_one_click"),
    path("verify-email/<str:token>/", verify_email, name="verify_email"),
    path("settings/resend-verification/", views.resend_verification, name="resend_verification"),
    path("settings/", views.account_settings, name="account_settings"),
    path("settings/delete-account/", views.account_delete, name="account_delete"),
]

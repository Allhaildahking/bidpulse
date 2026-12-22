from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from core.matching import reevaluate_profile_matches
from core.models import ClientProfile, ProfileFilter


def _reevaluate(profile_id):
    try:
        profile = ClientProfile.objects.get(pk=profile_id)
    except ClientProfile.DoesNotExist:
        return
    reevaluate_profile_matches(profile)


@receiver(post_save, sender=ProfileFilter)
def profile_filter_saved(sender, instance, **kwargs):
    _reevaluate(instance.profile_id)


@receiver(post_delete, sender=ProfileFilter)
def profile_filter_deleted(sender, instance, **kwargs):
    _reevaluate(instance.profile_id)

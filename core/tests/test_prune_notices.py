from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from core.models import ClientProfile, Match, Notice, NoticeVersion, User


class PruneOldNoticesTests(TestCase):
    def add(self, key, posted_days, deadline_days=None, **fields):
        now = timezone.now()
        return Notice.objects.create(
            sam_notice_id=key, title=key, notice_type="Solicitation",
            posted_date=now.date() - timedelta(days=posted_days),
            response_deadline=None if deadline_days is None else now + timedelta(days=deadline_days),
            **fields,
        )

    def test_only_old_closed_unmatched_notices_are_deleted(self):
        gone = self.add("OLD-CLOSED", 200, -60)
        NoticeVersion.objects.create(notice=gone, fingerprint="x", material_data={}, raw_payload={})
        self.add("OLD-UNDATED-INACTIVE", 200, is_active=False)
        self.add("YEAR-OLD-UNDATED", 400)
        keep = {
            "RECENT-CLOSED": self.add("RECENT-CLOSED", 100, -60),
            "JUST-CLOSED": self.add("JUST-CLOSED", 200, -10),
            "STILL-OPEN": self.add("STILL-OPEN", 200, 10),
            "UNDATED-ACTIVE": self.add("UNDATED-ACTIVE", 200),
            "MATCHED": self.add("MATCHED", 200, -60),
        }
        user = User.objects.create_user(username="p", password="Prune-strong-password-1!")
        profile = ClientProfile.objects.create(user=user, name="Client")
        Match.objects.create(profile=profile, notice=keep["MATCHED"], status=Match.Status.EXPIRED)

        out = StringIO()
        call_command("prune_old_notices", "--dry-run", stdout=out)
        self.assertIn("would_delete=3", out.getvalue())
        self.assertEqual(Notice.objects.count(), 8)

        call_command("prune_old_notices", stdout=out)
        self.assertEqual(set(Notice.objects.values_list("sam_notice_id", flat=True)), set(keep))
        self.assertFalse(NoticeVersion.objects.exists())

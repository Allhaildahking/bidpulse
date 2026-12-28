import tempfile
from datetime import datetime, timezone as dt_timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand, CommandError

from core.sam_csv import SamCsvError, import_file

FILE_URL = (
    "https://sam.gov/api/prod/fileextractservices/v1/api/download/"
    "Contract%20Opportunities/datagov/ContractOpportunitiesFullCSV.csv?privacy=Public"
)


def download(target, opener=urlopen):
    """Download the whole file first; an incomplete download changes nothing."""
    request = Request(FILE_URL, headers={"User-Agent": "Brassfern/1.0"})
    with opener(request, timeout=60) as response:
        expected = int(response.headers.get("Content-Length") or 0)
        modified = response.headers.get("Last-Modified")
        received = 0
        with open(target, "wb") as handle:
            while chunk := response.read(1024 * 1024):
                received += len(chunk)
                handle.write(chunk)
    if not expected or received != expected:
        raise SamCsvError(f"Incomplete download: received {received} of {expected or 'unknown'} bytes.")
    if not modified:
        raise SamCsvError("Download has no Last-Modified time.")
    return parsedate_to_datetime(modified)


class Command(BaseCommand):
    help = "Import SAM.gov's public daily Contract Opportunities file."

    def add_arguments(self, parser):
        parser.add_argument("--file", help="Import a local CSV instead of downloading.")
        parser.add_argument("--snapshot-at", help="ISO time the local file was published.")

    def handle(self, *args, **options):
        try:
            if options["file"]:
                if not options["snapshot_at"]:
                    raise CommandError("--file needs --snapshot-at.")
                snapshot = datetime.fromisoformat(options["snapshot_at"])
                if snapshot.tzinfo is None:
                    snapshot = snapshot.replace(tzinfo=dt_timezone.utc)
                stats = import_file(Path(options["file"]), snapshot_at=snapshot)
            else:
                with tempfile.TemporaryDirectory() as directory:
                    target = Path(directory) / "opportunities.csv"
                    snapshot = download(target)
                    stats = import_file(target, snapshot_at=snapshot)
        except (SamCsvError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("Daily file imported: " + ", ".join(f"{k}={v}" for k, v in stats.items()))

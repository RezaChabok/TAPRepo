from django.core.management.base import BaseCommand, CommandError

from VihIntegration.models import VihArchiveReceipt, VihArticle, VihArticleRevision


class Command(BaseCommand):
    help = "Report VIH disk thresholds and archive receipts without changing data."

    def add_arguments(self, parser):
        parser.add_argument("--account-used-bytes", type=int, required=True)
        parser.add_argument("--account-quota-bytes", type=int, required=True)

    def handle(self, *args, **options):
        used = options["account_used_bytes"]
        quota = options["account_quota_bytes"]
        if used < 0 or quota <= 0:
            raise CommandError("Invalid account usage or quota")
        ratio = used / quota
        state = "stop_bulk_ingest" if ratio >= 0.9 else "warning" if ratio >= 0.8 else "normal"
        self.stdout.write(f"Account usage {ratio:.1%}, status {state}")
        self.stdout.write(f"VIH articles {VihArticle.objects.count()}")
        self.stdout.write(f"VIH prior revisions {VihArticleRevision.objects.count()}")
        self.stdout.write(f"Verified archive receipts {VihArchiveReceipt.objects.count()}")
        self.stdout.write("Eligible for deletion 0 (independent backups have not been attested)")

from django.core.management.base import BaseCommand, CommandError

from VihIntegration.ingest import VihRAGStoreError, rebuild_fts_index


class Command(BaseCommand):
    help = "Rebuild the central VIH SQLite FTS5 index during maintenance."

    def handle(self, *args, **options):
        try:
            rebuild_fts_index()
        except VihRAGStoreError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS("VIH index rebuilt"))

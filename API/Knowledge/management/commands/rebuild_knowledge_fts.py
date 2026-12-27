from django.core.management.base import BaseCommand, CommandError

from Knowledge.services import rebuild_lexical_index


class Command(BaseCommand):
    help = "Rebuild the Knowledge SQLite FTS5 index during maintenance."

    def handle(self, *args, **options):
        result = rebuild_lexical_index()
        if not result["available"]:
            raise CommandError("Knowledge FTS5 index could not be rebuilt.")
        self.stdout.write(self.style.SUCCESS(f"Indexed {result['indexed']} documents"))

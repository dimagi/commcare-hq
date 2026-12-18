from django.core.management import BaseCommand

from corehq.apps.cleanup.utils import confirm_destructive_operation
from corehq.apps.es.client import manager


class Command(BaseCommand):
    """
    Delete every Elasticsearch index.
    """
    def add_arguments(self, parser):
        parser.add_argument(
            '--commit',
            action='store_true',
            dest='commit',
            default=False,
        )

    def handle(self, *args, **options):
        confirm_destructive_operation()

        wipe_es(options['commit'])
        if not options['commit']:
            print("You need to run with --commit for the deletion to happen.")


def wipe_es(commit=False):
    """Delete every index in the cluster, except system (``.``) indexes."""
    for index in sorted(manager.indices_info()):
        print(f"Deleting {index}" if commit else f"Would delete {index}")
        if commit:
            manager.index_delete(index)

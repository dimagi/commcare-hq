from django.core.management.base import BaseCommand
from corehq.apps.es.client import ElasticManageAdapter
from corehq.util.markup import SimpleTableWriter, TableRowFormatter


class Command(BaseCommand):
    help = ("Prints the ES version with which each index was created")

    def add_arguments(self, parser):
        parser.add_argument(
            '--only-older-version-indexes',
            default=False,
            action='store_true',
            help="""Would only print indexes that were created with an
            older major version than the running ES""",
        )

    def handle(self, only_older_version_indexes, **options):
        es_manager = ElasticManageAdapter()
        indices = es_manager.get_indices()
        current_major = int(es_manager.info()['version']['number'].split('.')[0])

        rows = []
        for index_name, index_info in indices.items():
            created = index_info["settings"]["index"]["version"]["created"]
            aliases = list(index_info["aliases"].keys())
            alias = aliases[0] if aliases else "--"
            if only_older_version_indexes and created_major_version(created) >= current_major:
                continue
            rows.append([index_name, alias, format_created_version(created)])
        self.print_table(rows)

    def print_table(self, rows):
        row_formatter = TableRowFormatter(
            [60, 20, 30]
        )
        SimpleTableWriter(self.stdout, row_formatter).write_table(
            ['Index Name', 'Alias', 'ES Version'], rows=rows
        )


def created_major_version(created):
    """Return the major version from an index's ``index.version.created``.

    Up to 7.x the value encodes the release (``6082399`` is 6.8.23). From 8.0
    it is an index version id that no longer maps to a release, but its
    millions digit is still the major version (``9111002`` is 9).

    >>> created_major_version("6082399")
    6
    >>> created_major_version("9111002")
    9
    """
    return int(created) // 1_000_000


def format_created_version(created):
    """
    >>> format_created_version("6082399")
    '6.8.23'
    >>> format_created_version("9111002")
    '9.x (index version 9111002)'
    """
    created = int(created)
    major = created // 1_000_000
    if major >= 8:
        return f"{major}.x (index version {created})"
    return f"{major}.{created // 10_000 % 100}.{created // 100 % 100}"

from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand

from pillowtop.models import str_to_kafka_seq
from pillowtop.utils import get_all_pillow_instances

from corehq.apps.hqadmin.models import HistoricalPillowCheckpoint
from corehq.apps.es.client import manager

DEFAULT_EMPTY_CHECKPOINT_SEQUENCE_FOR_RESTORE = {
    'text': '0',
    'json': {}
}


class Command(BaseCommand):
    help = ("Restores full ES cluster or specific index from snapshot. "
            "Index arguments are optional and it will default to a full "
            "cluster restore if none are specified")

    def add_arguments(self, parser):
        parser.add_argument(
            'days_ago',
        )
        parser.add_argument(
            'indices',
            metavar='index',
            nargs='*',
        )

    def handle(self, days_ago, indices, **options):
        print("Restoring ES indices from snapshot")
        date = self.get_date(days_ago)
        indices = self.get_indices(indices)
        confirm = input("This command will close the following es indices to reads and writes "
                            "for its duration: {}. Are you sure "
                            "you wish to continue? (y/n)".format(indices))
        if confirm.lower() != "y":
            return
        pillows = input("Have you stopped all pillows? (y/n)")
        if pillows.lower() != "y":
            return
        manager.indices_close(indices)
        try:
            self.restore_snapshot(date, indices)
        except:  # noqa: E722
            manager.indices_open(indices)
        self.rewind_pillows(date)

    @staticmethod
    def get_date(days_ago):
        days_ago = int(days_ago)
        restore_date = (date.today() - timedelta(days=days_ago))
        return restore_date

    @staticmethod
    def get_indices(indices):
        if indices:
            return ','.join(indices)
        else:
            return '_all'

    @staticmethod
    def restore_snapshot(date, indices):
        env = settings.SERVER_ENVIRONMENT
        repo_name = '{}_es_snapshot'.format(env)
        kwargs = {}
        if indices != '_all':
            kwargs['body'] = {'indices': indices}
        snapshot = f'{repo_name}_{date.year}_{date.month}_{date.day}'
        manager.snapshot_restore(repo_name, snapshot, wait_for_completion=True, **kwargs)

    @staticmethod
    def rewind_pillows(date):
        for pillow in get_all_pillow_instances():
            checkpoint = pillow.checkpoint
            try:
                checkpoint = HistoricalPillowCheckpoint.objects.get(checkpoint_id=checkpoint.checkpoint_id,
                                                                    date_updated=date)
                if pillow.checkpoint.sequence_format == 'json':
                    seq = str_to_kafka_seq(checkpoint.seq)
                else:
                    seq = checkpoint.seq
            except HistoricalPillowCheckpoint.DoesNotExist:
                seq = DEFAULT_EMPTY_CHECKPOINT_SEQUENCE_FOR_RESTORE[pillow.checkpoint.sequence_format]

            pillow.checkpoint.update_to(seq)

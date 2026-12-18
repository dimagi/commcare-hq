import logging
import time
import gevent
from datetime import datetime, timedelta, timezone

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from corehq.apps.es import canonical_name_adapter_map

import corehq.apps.es.const as es_consts
from corehq.apps.es.client import (
    ElasticMultiplexAdapter,
    configured_clusters,
    get_manager,
    remote_reindex_source,
    secondary_index_cluster,
)
from corehq.apps.es.client import manager as es_manager
from corehq.apps.es.exceptions import (
    IndexAlreadySwappedException,
    IndexMultiplexedException,
    IndexNotMultiplexedException,
    IndexNotSubindexException,
    TaskMissing,
)
from corehq.apps.es.index.settings import render_index_tuning_settings
from corehq.apps.es.transient_util import (
    doc_adapter_from_cname,
    iter_index_cnames,
)
from corehq.apps.es.utils import check_task_progress
from corehq.util.markup import SimpleTableWriter, TableRowFormatter
from pillowtop.checkpoints.manager import KafkaPillowCheckpoint
from pillowtop.utils import get_all_pillow_instances

logger = logging.getLogger('elastic_sync_multiplexed')


class ESSyncUtil:

    """
    This class contains methods to support the reindex process of multiplexed indices in HQ.

    ** NOTE ** If this util is used somewhere else in future it should be moved to ES utils
    rather than importing it from this management command.
    """

    def start_reindex(self, cname, reindex_batch_size=1000, requests_per_second=None, purge_ids=False):

        adapter = doc_adapter_from_cname(cname)

        if not isinstance(adapter, ElasticMultiplexAdapter):
            raise IndexNotMultiplexedException("""Index not multiplexed!
            Sync can only be run on multiplexed indices""")

        source_index, destination_index = self._get_source_destination_indexes(adapter)
        # The reindex runs on the destination's cluster. When the source is
        # on another cluster (an upgrade to a new Elasticsearch major
        # version), the destination pulls from it with a remote reindex.
        dest_manager = adapter.secondary.manager
        remote = self._remote_for(adapter.primary, adapter.secondary)

        logger.info(f"Preparing index {destination_index} for reindex")
        self._prepare_index_for_reindex(destination_index, dest_manager)

        logger.info("Starting ReIndex process")
        task_id = dest_manager.reindex(
            source_index, destination_index,
            requests_per_second=requests_per_second, batch_size=reindex_batch_size, purge_ids=purge_ids,
            remote=remote,
        )
        logger.info(f"Copying docs from index {source_index} to index {destination_index}")
        task_number = task_id.split(':')[1]
        print("\n\n\n")
        logger.info("-----------------IMPORTANT-----------------")
        logger.info(f"TASK NUMBER - {task_number}")
        logger.info("-------------------------------------------")
        logger.info("Save this Task Number, You will need it later for verifying your reindex process")
        print("\n\n\n")
        # This would display progress untill reindex process is completed
        check_task_progress(task_id, manager=dest_manager)

        print("\n\n")

        self.display_source_destination_doc_count(adapter)

        logger.info(f"Verify this reindex process from elasticsearch logs using task id - {task_id}")
        print("\n\n")
        logger.info("You can use commcare-cloud to extract reindex logs from cluster")
        print("\n\t"
            + f"cchq {settings.SERVER_ENVIRONMENT} run-shell-command elasticsearch "
            + f"\"grep '{task_number}.*ReindexResponse' /opt/data/elasticsearch*/logs/*.log\""
            + "\n\n")

    def backfill_subindex(self, subindex_cname, domain):
        destination_adapter = doc_adapter_from_cname(subindex_cname)
        if not destination_adapter.parent_index_cname:
            raise IndexNotSubindexException(f"Adapter for {subindex_cname} does not have parent_index_cname set.")

        source_adapter = doc_adapter_from_cname(destination_adapter.parent_index_cname)
        source_index = source_adapter.index_name
        destination_index = destination_adapter.index_name

        logger.info("Starting process to backfill subindex")
        task_id = es_manager.reindex(source_index, destination_index, query={"domain": domain})

        logger.info(f"Copying docs from index {source_index} to subindex {destination_index} for {domain}")
        task_number = task_id.split(':')[1]
        print("\n\n\n")
        logger.info("-----------------IMPORTANT-----------------")
        logger.info(f"TASK NUMBER - {task_number}")
        logger.info("-------------------------------------------")
        logger.info("Save this Task Number, You will need it later for verifying your backfill process")
        print("\n\n\n")
        # This would display progress untill backfill process is completed
        check_task_progress(task_id)

        print("\n\n")

        self.display_backfill_subindex_doc_counts_for_domain(source_adapter, destination_adapter, domain)

        logger.info(f"Verify this backfill subindex process from elasticsearch logs using task id - {task_id}")
        print("\n\n")
        logger.info("You can use commcare-cloud to extract logs from cluster")
        print("\n\t"
            + f"cchq {settings.SERVER_ENVIRONMENT} run-shell-command elasticsearch "
            + f"\"grep '{task_number}' /opt/data/elasticsearch*/logs/*.log\""
            + "\n\n")

    def _get_source_destination_indexes(self, adapter):
        return adapter.primary.index_name, adapter.secondary.index_name

    @staticmethod
    def _remote_for(source_adapter, destination_adapter):
        """Return the ``source.remote`` of a reindex between the adapters'
        indexes, or ``None`` if they live on the same cluster.
        """
        if source_adapter.cluster == destination_adapter.cluster:
            return None
        remote = remote_reindex_source(source_adapter.cluster)
        logger.info(f"Reindexing across clusters: the {destination_adapter.cluster} cluster "
                    f"pulls from {remote['host']}")
        return remote

    @staticmethod
    def _task_manager():
        """The manager of the cluster that runs reindex tasks: the cluster
        that secondary indexes live on.
        """
        return get_manager(secondary_index_cluster())

    def _prepare_index_for_reindex(self, index_name, manager):
        manager.cluster_routing(enabled=True)
        manager.index_configure_for_reindex(index_name)
        manager.index_set_replicas(index_name, 0)
        self._wait_for_index_to_get_healthy(index_name, manager)
        manager.cluster_routing(enabled=False)

    def _wait_for_index_to_get_healthy(self, index_name, manager):
        for i in range(10):
            health = manager.cluster_health(index=index_name)
            status = health["status"]
            if status == "green":
                return True

            print(f"\tWaiting for index status to be green. Current status: '{status}'")
            time.sleep(min(2 ** i, 30))

    def _prepare_index_for_normal_usage(self, secondary_adapter):
        manager = secondary_adapter.manager
        manager.cluster_routing(enabled=True)
        tuning_settings = render_index_tuning_settings(secondary_adapter.settings_key)
        logger.info(f"Setting replica count to {tuning_settings['number_of_replicas']}")
        manager.index_set_replicas(secondary_adapter.index_name, tuning_settings['number_of_replicas'])
        manager.index_configure_for_standard_ops(secondary_adapter.index_name)
        is_index_healthy = self._wait_for_index_to_get_healthy(secondary_adapter.index_name, manager)
        if not is_index_healthy:
            logger.info(f"""Index {secondary_adapter.index_name} did not become healthy within timeout.
                        Replica shards are still assigning. You can check status manually by running
                        ./manage.py elastic_sync_multiplexed display_shard_info""")
            return
        logger.info("All replicas successfully assigned. Index is prepared for normal usage.")

    def display_source_destination_doc_count(self, adapter):
        """
        Displays source and destination index doc count. In order to ensure that count is most accurate
            - Both source and destination indices are refreshed.
            - Tombstones are removed from both the indices.
            - Count query is issued in parallel to try to avoid unequal counts in high frequency write indices.
            There are still chances that count may be off by few docs.
        """
        adapter.primary.manager.index_refresh(adapter.primary.index_name)
        adapter.secondary.manager.index_refresh(adapter.secondary.index_name)
        self.perform_cleanup(adapter)

        def get_doc_count(_adapter):
            return {_adapter.index_name: _adapter.count({})}

        greenlets = gevent.joinall([
            gevent.spawn(get_doc_count, adapter.primary),
            gevent.spawn(get_doc_count, adapter.secondary)
        ])
        counts = {}
        for greenlet in greenlets:
            counts.update(greenlet.get())

        print(f"\nDoc Count In Old Index '{adapter.primary.index_name}' - {counts[adapter.primary.index_name]}")
        print(
            f"\nDoc Count In New Index '{adapter.secondary.index_name}' - {counts[adapter.secondary.index_name]}\n"
        )

    def display_backfill_subindex_doc_counts_for_domain(self, source_adapter, destination_adapter, domain):
        if not destination_adapter.parent_index_cname:
            raise IndexNotSubindexException(
                f"Adapter for {destination_adapter.index_cname} does not have parent_index_cname set."
            )

        es_manager.index_refresh(destination_adapter.index_name)
        es_manager.index_refresh(source_adapter.index_name)

        query = {"query": {"term": {"domain": domain}}}
        source_count = source_adapter.count(query)
        destination_count = destination_adapter.count(query)

        print(f"\nDoc Count In Source Index '{source_adapter.index_name}' in domain '{domain}' - {source_count}")  # noqa: E501
        print(f"\nDoc Count In Partial Index '{destination_adapter.index_name}' in domain '{domain}' - {destination_count}\n")  # noqa: E501

    def perform_cleanup(self, adapter):
        logger.info("Performing required cleanup!")
        if isinstance(adapter, ElasticMultiplexAdapter):
            logger.info("Deleting Tombstones From Secondary Index")
            adapter.secondary.delete_tombstones()
        else:
            logger.info("Deleting Tombstones From Primary Index")
            adapter.delete_tombstones()

    def cancel_reindex(self, task_id):
        try:
            task_info = self._task_manager().cancel_task(task_id)
        except TaskMissing:
            raise CommandError(f"No Reindex process with {task_id} found")

        start_time = datetime.fromtimestamp(task_info['start_time_in_millis'] / 1000, tz=timezone.utc)
        running_duration_seconds = task_info['running_time_in_nanos'] / 10**9
        duration = timedelta(running_duration_seconds)

        logger.info(f"Reindex task {task_id} cancelled!")
        logger.info(f"Task was started at {start_time} and ran for {duration}")

    def reindex_status(self, task_id):
        check_task_progress(task_id, just_once=True, manager=self._task_manager())

    def delete_index(self, cname):
        """Deletes the older index after reindexing

        This should be used during the reindex process to delete the older index.
        The function assumes that reindex process is successful, multiplexes is turned off
        and indexes have been swapped.

        """
        adapter = doc_adapter_from_cname(cname)
        current_index, older_index = self._get_current_and_older_index_name(cname)
        if isinstance(adapter, ElasticMultiplexAdapter):
            raise IndexMultiplexedException(f"""A multiplexed index cannot be deleted.
            Make sure you have set ES_{cname.upper()}_INDEX_MULTIPLEXED to False """)

        assert adapter.index_name == current_index, f"""Indexes not swapped yet.
        Make sure after reindexing set ES_{cname.upper()}_INDEX_SWAPPED to True"""

        older_doc_adapter = adapter.__class__(older_index, adapter.type)

        older_index_count = older_doc_adapter.count({})
        newer_index_count = adapter.count({})

        print(f"Docs in older index - {older_index_count}")
        print(f"Docs in newer index - {newer_index_count}")

        print("\nDocs in new index should be greater than or equals to in older index")

        print(f"Are you sure you want to delete the older index - {older_index}?")
        print("WARNING: - This step can't be un-done.")
        user_confirmation = input(f"Enter '{cname}' to continue, any other key to cancel\n")
        if user_confirmation != cname:
            raise CommandError("Exiting Index Deletion Process")
        print(f"Deleting Index - {older_index}")

        es_manager.index_delete(older_index)

    def _get_current_and_older_index_name(cls, cname):
        """
        Returns a tuple of current index name and older index name related to the given cname.
        Older index refers to the source index during reindex process
        Current index refers to the destination index
        """
        current_index = getattr(es_consts, f"HQ_{cname.upper()}_SECONDARY_INDEX_NAME")
        older_index = getattr(es_consts, f"HQ_{cname.upper()}_INDEX_NAME")
        return (current_index, older_index)

    def _has_new_index(self, cname):
        current_index_name, older_index_name = self._get_current_and_older_index_name(cname)
        if not current_index_name:
            print(f"Skipping {cname}: it has no new index.")
        return bool(current_index_name)

    def set_checkpoints_for_new_index(self, cnames):
        """
        Takes in a list of index cnames and creates a new checkpoint for all pillows that use the older index name
        for that cname.
        If the list of cnames contains 'all', checkpoints will be copied for all indices.
        Can only be performed before the indexes are swapped.
        When we swap the indexes, the primary index changes which updates the checkpoint names.
        We should stop the pillows and copy the checkpoint to the new checkpoint ids, swap the indexes
        and then start the pillows.

        The indexes need not be multiplexed: when the new index is rebuilt from
        the primary databases instead (``ptop_preindex``), its pillows must
        still start from the old index's checkpoints, not from the start of
        the change feed.
        """
        all_pillows = get_all_pillow_instances()
        if 'all' in cnames:
            assert len(cnames) == 1, f"Unexpected cnames provided with 'all': {cnames}"
            cnames = [cname for cname in iter_index_cnames() if self._has_new_index(cname)]
        for cname in cnames:
            current_index_name, older_index_name = self._get_current_and_older_index_name(cname)
            if not current_index_name:
                raise CommandError(
                    f"HQ_{cname.upper()}_SECONDARY_INDEX_NAME is not set: there is no new index to copy "
                    "checkpoints to."
                )

            if getattr(es_consts, f'ES_{cname.upper()}_INDEX_SWAPPED'):
                raise IndexAlreadySwappedException(
                    f"""Checkpoints can only be copied before swapping indexes.
                    Make sure you have set ES_{cname.upper()}_INDEX_SWAPPED to False."""
                )

        for pillow in all_pillows:
            old_checkpoint_id = pillow.checkpoint.checkpoint_id
            new_checkpoint_id = old_checkpoint_id
            checkpoint_updated = False
            for cname in cnames:
                current_index_name, older_index_name = self._get_current_and_older_index_name(cname)
                if older_index_name in old_checkpoint_id:
                    assert new_checkpoint_id.count(older_index_name) == 1, (new_checkpoint_id, older_index_name)
                    new_checkpoint_id = new_checkpoint_id.replace(older_index_name, current_index_name)
                    checkpoint_updated = True
            if checkpoint_updated:
                print(f"Copying checkpoints of Checkpoint ID -  [{old_checkpoint_id}] to [{new_checkpoint_id}]")
                self._copy_checkpoints(pillow, new_checkpoint_id)

    def _copy_checkpoints(self, pillow, new_checkpoint_id):
        last_known_checkpoint = pillow.checkpoint.get_current_sequence_as_dict()
        new_checkpoint = KafkaPillowCheckpoint(new_checkpoint_id, topics=pillow.topics)
        new_checkpoint.update_to(last_known_checkpoint)

    def estimate_disk_space_for_reindex(self, stdout=None):
        indices_info = es_manager.indices_info()
        index_cname_map = self._get_index_name_cname_map(ignore_subindices=True)
        index_size_rows = []
        total_size = 0
        for index_name in index_cname_map.keys():
            meta = indices_info[index_name]
            index_size_rows.append([
                index_cname_map[index_name],
                index_name,
                self._format_bytes(int(meta['size_on_disk'])),
                meta['doc_count']
            ])
            total_size += int(meta['size_on_disk'])
        self._print_table(index_size_rows, output=stdout)
        recommended_disk = self._format_bytes(total_size * 1.2)  # 20% more that what is used
        print("\n\n")
        print(f"Minimum free disk space recommended before starting the reindex: {recommended_disk}")

    def _get_index_name_cname_map(self, ignore_subindices=False):
        index_name_cname_map = {}
        for cname, adapter in canonical_name_adapter_map().items():
            if ignore_subindices and adapter.parent_index_cname:
                continue
            index_name_cname_map[adapter.index_name] = cname
        return index_name_cname_map

    def _format_bytes(self, size):
        units = ['B', 'KB', 'MB', 'GB', 'TB']
        index = 0

        while size >= 1024 and index < len(units) - 1:
            size /= 1024
            index += 1
        return '{:.2f} {}'.format(size, units[index])

    def _print_table(self, rows, output):
        row_formatter = TableRowFormatter(
            [20, 30, 20, 30]
        )
        SimpleTableWriter(output=output, row_formatter=row_formatter).write_table(
            ["Index CName", "Index Name", "Size on Disk", "Doc Count"], rows=rows
        )

    def set_replicas_for_secondary_index(self, cname):
        adapter = doc_adapter_from_cname(cname)

        if not getattr(es_consts, f'ES_{cname.upper()}_INDEX_MULTIPLEXED'):
            raise IndexNotMultiplexedException("""This command supports setting replicas
                                               only in secondary index of multiplexed Indices.""")
        if getattr(es_consts, f'ES_{cname.upper()}_INDEX_SWAPPED'):
            raise IndexAlreadySwappedException("Replicas can only be set before swapping indexes.")
        self._prepare_index_for_normal_usage(adapter.secondary)
        logger.info(f"Successfully set replicas for index {adapter.secondary.index_name}")

    def remove_residual_indices(self):
        """
        Remove the residual indices that are not used by HQ
        """
        known_indices = self._get_all_known_index_names()
        deleted_indices = []
        for cluster in configured_clusters():
            manager = get_manager(cluster)
            existing_indices = manager.indices_info()
            for index_name in sorted(existing_indices.keys()):
                if index_name not in known_indices:
                    print(f"Trying to delete residual index: {index_name} ({cluster} cluster)")
                    user_confirmation = input(f"Enter '{index_name}' to continue, any other key to cancel\n")
                    if user_confirmation != index_name:
                        raise CommandError(f"Input {user_confirmation} did not match index name {index_name}. "
                                           "Index deletion aborted")
                    manager.index_delete(index_name)
                    deleted_indices.append(index_name)
        if deleted_indices:
            print(f"Successfully Deleted {deleted_indices}")
        else:
            print("No residual indices found on the environment")

    def _get_all_known_index_names(self):
        # get index name from canonical_name_adapter_map()
        known_indices = set()
        for cname in canonical_name_adapter_map().keys():
            known_indices.update(self._get_current_and_older_index_name(cname))
        return [index for index in known_indices if index]

    def display_shard_info(self):
        # Print the status of the shards in each Elasticsearch cluster
        for cluster in configured_clusters():
            if len(configured_clusters()) > 1:
                print(f"\n{cluster.capitalize()} cluster")
            self._display_shard_info(get_manager(cluster))

    def _display_shard_info(self, manager):
        cluster_status = manager.cluster_health()
        print(f"Cluster Status: {cluster_status['status']}")
        print(f"Active Shards Count: {cluster_status['active_shards']}")
        print(f"Initializing Shards: {cluster_status['initializing_shards']}")
        print(f"Unassigned Shards Count: {cluster_status['unassigned_shards']}")
        print(f"Relocating Shards: {cluster_status['relocating_shards']}")
        print(f"Active Shard Percentage: {int(cluster_status['active_shards_percent_as_number'])}%")


class Command(BaseCommand):
    """
    ES sync management command. It can be used to manage reindex processes on HQ indices.
    The command requires the index to be multiplexed before the reindex is started.
    This management command currently supports following subcommands

    For starting a reindex -
        ```bash
        ./manage.py elastic_sync_multiplexed start <index_cname>
        ```

        You can also specify batch size for the reindex command -

        ```bash
        ./manage.py elastic_sync_multiplexed start <index_cname> --batch_size <batch size>
        ```

        If reindex fails with `MapperParsingException[Field [_id] is a metadata field
        and cannot be added inside a document.Use the index API request parameters.]`

        The error can be fixed by

        ```
        ./manage.py elastic_sync_multiplexed start <index_cname> --purge-ids
        ```

    For removing tombstones from a index -
        ```bash
        ./manage.py elastic_sync_multiplexed cleanup <index_cname>
        ```

    For deleting an older CommcareHQ index after reindex is done.
        ```bash
        ./manage.py elastic_sync_multiplexed delete <index_cname>
        ```

    <index_cname> is the hq cannoical name for an index like forms, cases

    For cancelling an ongoing reindex -
        ```bash
        ./manage.py elastic_sync_multiplexed cancel <task_id>
        ```

    For getting status of existing reindex
        ```bash
        ./manage.py elastic_sync_multiplexed status <task_id>
        ```

    <task_id> is the reindex operation id that would be printed by start command.
    It would look like 'XDke_N9TQQCGqL-aEQNR7Q:1808229'

    For getting estimated disk space required for reindex operations -
        ```bash
        ./manage.py elastic_sync_multiplexed estimated_size_for_reindex
        ```

    For copying checkpoints from source index checkpoint ids to destination index checkpoint ids-
        ```bash
        ./manage.py elastic_sync_multiplexed copy_checkpoints <index_cname>
        ```

    After reindex is successful the following command can be run to set replicas on secondary index
        ```bash
        ./manage.py elastic_sync_multiplexed set_replicas <index_cname>
        ```

    For deleting all the indices that are not used in HQ
        ```bash
        ./manage.py elastic_sync_multiplexed remove_residual_indices
        ```

    For getting current count of both the indices
        ```bash
        ./manage.py elastic_sync_multiplexed display_doc_counts <index_cname>
        ```

    For getting current shard allocation status for the cluster
        ```bash
        /manage.py elastic_sync_multiplexed display_shard_info
        ```
    """

    help = ("Reindex management command to sync Multiplexed HQ indices")

    es_helper = ESSyncUtil()

    def add_arguments(self, parser):

        INDEXES = list(iter_index_cnames())

        # Setup subparsers
        subparsers = parser.add_subparsers(required=True, dest="sub_command")

        # Start Reindex Process
        start_cmd = subparsers.add_parser("start")
        start_cmd.set_defaults(func=self.es_helper.start_reindex)
        start_cmd.add_argument(
            'index_cname',
            choices=INDEXES,
            help="""Cannonical Name of the index that need to be synced""",
        )
        start_cmd.add_argument(
            '--batch_size',
            type=int,
            default=1000,  # This is default batch size used by ES for reindex
            help="Reindex batch size"
        )

        start_cmd.add_argument(
            "--purge-ids",
            action="store_true",
            default=False,
            help="Add reindex script to remove ids from doc source. This slows down the reindex substantially,"
                 "but is necessary if existings docs contain _ids in the source, as it is now a reserved property."
        )

        start_cmd.add_argument(
            "--requests_per_second",
            default=None,
            type=int,
            help="""throttles rate at which reindex issues batches of
                    index operations by padding each batch with a wait time"""
        )

        # Get ReIndex Process Status
        status_cmd = subparsers.add_parser("status")
        status_cmd.set_defaults(func=self.es_helper.reindex_status)
        status_cmd.add_argument(
            "task_id",
            help="""Check the status of active reindex process.
            """
        )

        # Cancel Reindex Process
        cancel_cmd = subparsers.add_parser("cancel")
        cancel_cmd.set_defaults(func=self.es_helper.cancel_reindex)
        cancel_cmd.add_argument(
            "task_id",
            help="""Cancels an ongoing reindex process""",
        )

        clean_up_cmd = subparsers.add_parser("cleanup")
        clean_up_cmd.set_defaults(func=self.es_helper.perform_cleanup)
        clean_up_cmd.add_argument(
            'index_cname',
            choices=INDEXES,
            help="""Cannonical Name of the index where tombstones will be cleared""",
        )

        delete_index_cmd = subparsers.add_parser("delete")
        delete_index_cmd.set_defaults(func=self.es_helper.delete_index)
        delete_index_cmd.add_argument(
            'index_cname',
            choices=INDEXES,
            help="""Cannonical Name of the index whose older index should be deleted""",
        )

        estimate_size_cmd = subparsers.add_parser("estimated_size_for_reindex")
        estimate_size_cmd.set_defaults(func=self.es_helper.estimate_disk_space_for_reindex)

        # Copy checkpoints
        copy_checkpoint_cmd = subparsers.add_parser("copy_checkpoints")
        copy_checkpoint_cmd.set_defaults(func=self.es_helper.set_checkpoints_for_new_index)
        copy_checkpoint_cmd.add_argument(
            'index_cname',
            nargs='+',
            choices=INDEXES + ['all'],
            help="""Cannonical Names of the indices whose checkpoints are to be copied""",
        )

        # Set replicas for secondary index
        set_replicas_cmd = subparsers.add_parser("set_replicas")
        set_replicas_cmd.set_defaults(func=self.es_helper.set_replicas_for_secondary_index)
        set_replicas_cmd.add_argument(
            'index_cname',
            choices=INDEXES,
            help="""Cannonical Name of the index whose replicas are to be set"""
        )

        # Delete residual indices
        remove_residual_indices_cmd = subparsers.add_parser("remove_residual_indices")
        remove_residual_indices_cmd.set_defaults(func=self.es_helper.remove_residual_indices)

        # Get count of docs in primary and secondary index
        display_doc_count_cmd = subparsers.add_parser("display_doc_counts")
        display_doc_count_cmd.set_defaults(func=self.es_helper.display_source_destination_doc_count)
        display_doc_count_cmd.add_argument(
            'index_cname',
            choices=INDEXES,
            help="""Cannonical Name of the index whose replicas are to be set"""
        )

        # Print shard status
        display_shard_info_cmd = subparsers.add_parser("display_shard_info")
        display_shard_info_cmd.set_defaults(func=self.es_helper.display_shard_info)

        # Backfill subindex
        backfill_subindex_cmd = subparsers.add_parser("backfill_subindex")
        backfill_subindex_cmd.set_defaults(func=self.es_helper.backfill_subindex)
        backfill_subindex_cmd.add_argument(
            'index_cname',
            choices=INDEXES,
            help="""Cannonical Name of the index""",
        )
        backfill_subindex_cmd.add_argument(
            'domain',
            help="""Only includes documents from this domain""",
        )

    def handle(self, **options):
        sub_cmd = options['sub_command']
        cmd_func = options.get('func')
        if sub_cmd == 'start':
            cmd_func(
                options['index_cname'],
                options['batch_size'],
                options['requests_per_second'],
                options['purge_ids']
            )
        elif sub_cmd == 'delete':
            cmd_func(options['index_cname'])
        elif sub_cmd == 'cleanup' or sub_cmd == 'display_doc_counts':
            cmd_func(doc_adapter_from_cname(options['index_cname']))
        elif sub_cmd == 'cancel' or sub_cmd == 'status':
            cmd_func(options['task_id'])
        elif sub_cmd == 'estimated_size_for_reindex':
            cmd_func(stdout=self.stdout)
        elif sub_cmd == 'copy_checkpoints':
            cmd_func(options['index_cname'])
        elif sub_cmd == 'set_replicas':
            cmd_func(options["index_cname"])
        elif sub_cmd == 'backfill_subindex':
            cmd_func(options["index_cname"], options["domain"])
        elif sub_cmd in ['remove_residual_indices', 'display_shard_info']:
            cmd_func()

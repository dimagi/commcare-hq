from corehq.apps.es.client import DEFAULT_CLUSTER, get_manager


def check_es_cluster_health(cluster=DEFAULT_CLUSTER):
    """Get an indicator of how the ElasticSearch cluster is running

    The color state of the cluster health is just a simple indicator for
    how a cluster is running. It'll mainly be useful for finding out if
    shards are in good/bad state (red).

    There are better realtime tools for monitoring ES clusters which
    should probably be looked at. specifically paramedic or bigdesk
    """
    return get_manager(cluster).cluster_health()["status"]

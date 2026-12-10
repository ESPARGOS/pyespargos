import threading

from espargos.delivery.cluster import SensorCluster
from espargos.wifi import transceiver
from espargos.wifi.transceiver import WiFiTransceiver


class Cluster(SensorCluster):
    frame_key = None

    def add_message(self, board, message):
        return True


def test_complete_reference_clusters_are_held_for_one_turn_of_the_sequence_counter(monkeypatch):
    monkeypatch.setattr(transceiver, "_CALIBRATION_CACHE_CLUSTERS", 5)
    receiver = WiFiTransceiver.__new__(WiFiTransceiver)
    receiver._cluster_lock = threading.Lock()
    receiver._ota_cache_timeout = 0
    receiver._association_index = {}
    receiver._cluster_caches = {"calibration": {}}
    for i in range(12):
        cluster = Cluster([None])
        cluster._completion[:] = True
        cluster.frame_key = i
        cluster._restart_age = lambda: None
        receiver._cluster_caches["calibration"][i] = cluster
        receiver._on_cluster_cached("calibration", i, cluster)
    receiver._expire_cluster_caches()
    assert list(receiver._cluster_caches["calibration"]) == [7, 8, 9, 10, 11]

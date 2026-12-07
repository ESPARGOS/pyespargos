"""Subscriptions to clusters assembled from sensor reports."""

from weakref import WeakKeyDictionary
import warnings

import numpy as np


def deprecated(old, new):
    warnings.warn(f"{old} is deprecated. Use {new} instead.", DeprecationWarning, stacklevel=3)


class ClusterSource:
    """One kind of measurement produced by a receiver."""

    def __init__(self, receiver, cluster_type):
        self.receiver = receiver
        self.cluster_type = cluster_type

    def subscribe(self, callback, *, antennas=None, predicate=None, delivery="final"):
        """Deliver stable snapshots on first match, on updates, or at finalization.

        The callback receives a cluster snapshot. Once its predicate matches,
        an updates subscription receives each subsequent revision. Treat
        snapshots as read-only because subscribers may share them.
        Antenna selections preserve the pool's board/row/column indexing.
        """
        if delivery not in ("first", "updates", "final"):
            raise ValueError("delivery must be first, updates, or final")
        mask = None
        if antennas is not None:
            if antennas._pool is not self.receiver._owner:
                raise ValueError("Antenna selection belongs to another pool")
            mask = np.zeros(self.receiver.shape, bool)
            for antenna in antennas.antennas:
                b = self.receiver._owner.hosts.index(antenna.host)
                mask[(b, *self.receiver.board_revisions[b].antenna_id_to_row_col(antenna.antid))] = True
        return self.receiver._subscribe(self.cluster_type, callback, predicate, delivery, mask)


class Subscription:
    """A non-owning subscription. Close it explicitly or use a with statement."""

    def __init__(self, receiver, cluster_type, callback, predicate, delivery, mask):
        if not callable(callback) or predicate is not None and not callable(predicate):
            raise TypeError("callback and predicate must be callable")
        self._receiver = receiver
        self._type = cluster_type
        self._callback = callback
        self.predicate = predicate
        self._delivery = delivery
        self._mask = mask
        self._selection_key = None if mask is None else mask.tobytes()
        self._seen = WeakKeyDictionary()

    def close(self):
        return self._receiver._unsubscribe(self)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _offer(self, cluster, final, snapshots, *, legacy=True):
        if not isinstance(cluster, self._type):
            return
        previous = self._seen.get(cluster)
        if previous is not None and (self._delivery != "updates" or previous == cluster.revision):
            return
        if self._delivery == "legacy":
            if not legacy:
                return
            delivered = cluster
        else:
            if self._delivery == "final" and not final:
                return
            key = self._selection_key
            if key not in snapshots:
                if self._mask is None or np.any(cluster.completion & self._mask):
                    snapshots[key] = cluster.snapshot(self._mask, self._receiver._expected_for(cluster))
                else:
                    snapshots[key] = None
            delivered = snapshots[key]
            if delivered is None:
                return
        if previous is None and self.predicate is not None and not self.predicate(delivered):
            return
        self._seen[cluster] = cluster.revision
        self._callback(delivered)

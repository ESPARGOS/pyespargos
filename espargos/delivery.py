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

    def subscribe(self, on_final=None, *, on_first=None, on_update=None, antennas=None, accept_when=None):
        """Subscribe to one or more events for each accepted acquisition.

        on_first runs once on admission. on_update receives every accepted
        revision, including the first. on_final runs once at completion or
        timeout, even if the last revision was already delivered. Callbacks
        for coincident events run in that order and share a read-only snapshot.
        Passing just a positional callback subscribes it to final snapshots.
        """
        mask = None
        if antennas is not None:
            if antennas._pool is not self.receiver._owner:
                raise ValueError("Antenna selection belongs to another pool")
            mask = np.zeros(self.receiver.shape, bool)
            for antenna in antennas.antennas:
                b = self.receiver._owner.hosts.index(antenna.host)
                mask[(b, *self.receiver.board_revisions[b].antenna_id_to_row_col(antenna.antid))] = True
        return self.receiver._register_subscription(Subscription(self.receiver, self.cluster_type, accept_when, mask, on_first=on_first, on_update=on_update, on_final=on_final))


class Subscription:
    """A non-owning subscription. Close it explicitly or use a with statement."""

    def __init__(self, receiver, cluster_type, accept_when, mask, *, on_first=None, on_update=None, on_final=None, legacy=False):
        callbacks = [cb for cb in (on_first, on_update, on_final) if cb is not None]
        if not callbacks or not all(callable(cb) for cb in callbacks) or (accept_when is not None and not callable(accept_when)):
            raise TypeError("Supply at least one callable event handler and a callable admission predicate")
        self._receiver = receiver
        self._type = cluster_type
        self._first = on_first
        self._update = on_update
        self._final = on_final
        self._legacy = legacy
        self.accept_when = accept_when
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
        previous, finalized = self._seen.get(cluster, (None, False))
        first = self._first if previous is None else None
        update = self._update if previous != cluster.revision else None
        finish = self._final if final and not finalized else None
        if first is None and update is None and finish is None:
            return
        if self._legacy:
            if not legacy:
                return
            delivered = cluster
        else:
            key = self._selection_key
            if key not in snapshots:
                if self._mask is None or np.any(cluster.completion & self._mask):
                    snapshots[key] = cluster.snapshot(self._mask, self._receiver._expected_for(cluster))
                else:
                    snapshots[key] = None
            delivered = snapshots[key]
            if delivered is None:
                return
        if previous is None and self.accept_when is not None and not self.accept_when(delivered):
            return
        self._seen[cluster] = (cluster.revision, finalized or final)
        for callback in (first, update, finish):
            if callback is not None:
                callback(delivered)

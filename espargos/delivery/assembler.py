#!/usr/bin/env python

"""Queue sensor messages, assemble related measurements and dispatch callbacks.

Pool.run() drains the queue in bounded batches. Subclasses define cluster keys
and caches, such as separate CSI caches for ordinary and reference packets.
"""

from abc import ABC, abstractmethod
from collections.abc import Callable, Hashable
from .subscriptions import Subscription
import logging
import threading
import time

import numpy as np

from espargos import board
from .buffer import ReceiverBuffer, BufferPolicy, BufferStats
from espargos import constants
from espargos.hardware import sensor
from .cluster import ClusterCollisionError, SensorCluster

__all__ = ["ClusterAssembler"]

_DEFAULT_RUN_TIMEOUT = 0.005
_CLUSTER_COLLISION_WARNING_INTERVAL = 5.0
# Minimum time between partial updates of one cluster, to limit the computation
# spent on them. The value is a compromise, not a hardware constraint.
_PARTIAL_UPDATE_INTERVAL = 0.02


class ClusterAssembler(ABC):
    """Queue sensor messages, assemble clusters, and dispatch callbacks.

    The owning Pool manages connections and processing. Closing an assembler
    only detaches its subscriptions.
    """

    def __init__(self, owner):
        self._owner = owner
        boards = owner.boards
        module_name = type(self).__module__.removeprefix("espargos.")
        self._logger = logging.getLogger(f"pyespargos.{module_name}")
        self.boards = list(boards)
        self.board_revisions = tuple(board_obj.revision for board_obj in self.boards)

        self._input_queue = ReceiverBuffer()
        self._run_lock = threading.Lock()
        self._cluster_lock = threading.Lock()
        self._cluster_caches: dict[str, dict[Hashable, SensorCluster]] = {}
        self._sensor_message_subscriptions: list[tuple[board.Board, board.SensorMessageSubscription]] = []
        self._cluster_collisions_since_warning = 0
        self._last_cluster_collision_warning: float | None = None
        self._callback_error = None
        self._cluster_callbacks: list[Subscription] = []
        self._cluster_callbacks_lock = threading.Lock()
        self._deferred_updates: dict[int, SensorCluster] = {}
        self._logger.info(f"Created new {type(self).__name__} with {len(self.boards)} board(s)")

    def _subscribe_sensor_messages(
        self,
        board_index: int,
        packet_type,
        *,
        accept: Callable[[sensor.SensorMessage], bool] | None = None,
    ) -> None:
        """Queue one board's messages of a packet class for processing, optionally only those that ``accept`` passes."""

        def enqueue(sensor_message: sensor.SensorMessage):
            if accept is None or accept(sensor_message):
                self._input_queue.put_nowait((board_index, sensor_message))

        source = self.boards[board_index]
        self._sensor_message_subscriptions.append((source, source.subscribe(packet_type, enqueue)))

    def _close(self):
        """Detach this receiver from its boards without stopping the boards."""

        self._input_queue.close()
        with self._cluster_callbacks_lock:
            self._cluster_callbacks.clear()
        subscriptions = self._sensor_message_subscriptions
        self._sensor_message_subscriptions = []
        for source, subscription in subscriptions:
            source.unsubscribe(subscription)

    def configure_buffering(self, policy: BufferPolicy) -> None:
        """Set pending-report retention without changing hardware or callbacks."""
        self._input_queue.configure(policy)

    @property
    def buffer_policy(self) -> BufferPolicy:
        return self._input_queue.policy

    @property
    def buffer_stats(self) -> BufferStats:
        """Snapshot pending reports, overflow loss, age expiry and high watermark."""
        return self._input_queue.stats

    def _sensor_modes_read(self, sensor_mode, tables):
        """Record which sensors are in this endpoint's mode, from each board's mode table."""
        expected = np.zeros((len(self.boards), 2, 4), dtype=bool)
        for i, (board_obj, table) in enumerate(zip(self.boards, tables)):
            for sensor_index, mode in enumerate(table):
                expected[i, *board_obj.revision.sensor_index_to_row_col(sensor_index)] = mode == sensor_mode
        self._expected = expected

    def modes_changed(self, board_index, before, after) -> None:
        """Notify a receiver after an attempted sensor-role change.

        Receivers with mode-sensitive calibration override this hook. Configuration
        of their own radio settings remains their responsibility.
        """

    @property
    def processing(self) -> bool:
        """Whether the owning pool is processing incoming data."""
        return self._owner.processing

    def _register_subscription(self, handle):
        with self._cluster_callbacks_lock:
            self._cluster_callbacks.append(handle)
        return handle

    def _unsubscribe(self, handle):
        with self._cluster_callbacks_lock:
            if handle not in self._cluster_callbacks:
                return False
            self._cluster_callbacks.remove(handle)
            return True

    def _expected_for(self, cluster):
        return self._expected

    def _try_callbacks(self, cluster, *, final=False, expired=False):
        now = time.perf_counter()
        if not expired:
            cluster.revision += 1
            cluster._last_report_at = now
        if final:
            self._deferred_updates.pop(id(cluster), None)
        elif id(cluster) in self._deferred_updates:
            return
        elif cluster._offered_at is not None and now - cluster._offered_at < _PARTIAL_UPDATE_INTERVAL:
            # Later reports join this update. _run delivers it once it is due.
            self._deferred_updates[id(cluster)] = cluster
            return
        cluster._offered_at = now
        snapshots = {}
        with self._cluster_callbacks_lock:
            callbacks = tuple(self._cluster_callbacks)
        for callback in callbacks:
            # A timeout can follow a mode switch by several seconds. Only
            # subscribers present for a report should receive its expiry.
            if expired and cluster._last_report_at < callback._subscribed_at:
                continue
            callback._offer(cluster, final, snapshots)

    def _flush_deferred_updates(self):
        """Deliver the partial updates that waited for further reports."""
        if not self._deferred_updates:
            return
        due = time.perf_counter() - _PARTIAL_UPDATE_INTERVAL
        for key, cluster in tuple(self._deferred_updates.items()):
            if cluster._offered_at <= due and self._deferred_updates.pop(key, None) is not None:
                self._try_callbacks(cluster, expired=True)

    def _invoke_callback(self, callback, snapshot):
        """Keep user exceptions out of cluster completion and eviction decisions."""
        try:
            return callback(snapshot)
        except Exception as error:
            if self._callback_error is None:
                self._callback_error = error
            return None

    @property
    def shape(self) -> tuple[int, int, int]:
        """Return the logical ``(board, row, column)`` sensor-array shape."""

        return (
            len(self.boards),
            constants.ROWS_PER_BOARD,
            constants.ANTENNAS_PER_ROW,
        )

    def _run(self, timeout: float | None = _DEFAULT_RUN_TIMEOUT) -> int:
        """Process one bounded batch of pending sensor messages.

        Wait up to timeout for input, then process at most the configured batch
        size. This keeps a busy receiver from monopolizing the shared worker.
        Retention limits and drop counts are exposed through the buffering API.
        Calls must not overlap.

        :return: Number of sensor messages processed.
        """

        if timeout is not None and timeout < 0:
            raise ValueError("timeout must be non-negative or None")
        if not self._run_lock.acquire(blocking=False):
            raise RuntimeError("Receiver processing must not be called concurrently or reentrantly")

        try:
            messages = self._input_queue.take(timeout)
            # A cluster commonly receives several sensor messages in one
            # batch. Coalesce those updates by object identity so the
            # subclass's completion checks run only once, without repeatedly
            # hashing potentially structured cluster keys.
            updated_clusters: dict[int, tuple[str, Hashable, SensorCluster]] = {}
            for board_index, sensor_message in messages:
                updated = self._add_sensor_message(board_index, sensor_message)
                if updated is not None:
                    cache_name, cluster_key, sensor_cluster = updated
                    updated_clusters[id(sensor_cluster)] = updated

            for cache_name, cluster_key, sensor_cluster in updated_clusters.values():
                # A later report in the batch can invalidate earlier packets
                # (for example after a receiver restart or settings change).
                if not self._is_cached(cache_name, cluster_key, sensor_cluster):
                    continue
                if self._on_cluster_updated(cache_name, cluster_key, sensor_cluster):
                    self._remove_cluster_if_current(cache_name, cluster_key, sensor_cluster)

            self._expire_cluster_caches()
            self._flush_deferred_updates()
            if self._callback_error is not None:
                raise self._callback_error
            return len(messages)
        finally:
            self._callback_error = None
            self._run_lock.release()

    def _add_sensor_message(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> tuple[str, Hashable, SensorCluster] | None:
        cache_name = self._get_cluster_cache_name(board_index, sensor_message)
        cluster_key = self._get_cluster_key(board_index, sensor_message)
        if cluster_key is None:
            return None

        collision = None
        with self._cluster_lock:
            cache = self._cluster_caches.setdefault(cache_name, {})
            cluster_key = self._resolve_cluster_key(
                cache_name,
                cluster_key,
                cache,
                board_index,
                sensor_message,
            )
            if cluster_key is None:
                return None
            sensor_cluster = cache.get(cluster_key)
            if sensor_cluster is None:
                sensor_cluster = self._create_cluster(
                    cache_name,
                    cluster_key,
                    board_index,
                    sensor_message,
                )
                cache[cluster_key] = sensor_cluster
                self._on_cluster_cached(cache_name, cluster_key, sensor_cluster)

            try:
                changed = sensor_cluster.add_message(board_index, sensor_message)
            except ClusterCollisionError as error:
                collision = error

        if collision is not None:
            self._warn_cluster_collision(cache_name, cluster_key, collision)
            return None
        if not changed:
            return None
        return cache_name, cluster_key, sensor_cluster

    def _is_cached(self, cache_name, key, cluster):
        with self._cluster_lock:
            return self._cluster_caches[cache_name].get(key) is cluster

    def _remove_cluster_if_current(
        self,
        cache_name: str,
        cluster_key: Hashable,
        sensor_cluster: SensorCluster,
    ) -> None:
        with self._cluster_lock:
            cache = self._cluster_caches.get(cache_name)
            if cache is not None and cache.get(cluster_key) is sensor_cluster:
                cache.pop(cluster_key)
                self._on_cluster_removed(cache_name, cluster_key, sensor_cluster)

    def _expire_cluster_caches(self) -> None:
        expired: list[tuple[str, Hashable, SensorCluster]] = []
        with self._cluster_lock:
            for name, cache in self._cluster_caches.items():
                timeout = self._get_cluster_cache_timeout(name)
                if timeout is None:
                    continue
                # Clusters enter in creation order. A retained cluster moves
                # to the end when its timeout restarts, so the first live
                # entry also tells us that all subsequent entries are live.
                for key, cluster in cache.items():
                    if cluster.age < timeout:
                        break
                    expired.append((name, key, cluster))

        # Notify outside the cluster lock: the hook may offer the cluster to
        # consumer callbacks, which are free to call back into the pool. Most
        # clusters are then evicted. A subclass may retain the same object for
        # one fresh timeout interval when late transport repair must add to it.
        for cache_name, cluster_key, sensor_cluster in expired:
            if not self._is_cached(cache_name, cluster_key, sensor_cluster):
                continue
            retain = self._on_cluster_expired(cache_name, cluster_key, sensor_cluster)
            if retain:
                with self._cluster_lock:
                    cache = self._cluster_caches.get(cache_name)
                    if cache is not None and cache.get(cluster_key) is sensor_cluster:
                        sensor_cluster._restart_age()
                        cache[cluster_key] = cache.pop(cluster_key)
            else:
                self._remove_cluster_if_current(cache_name, cluster_key, sensor_cluster)

    def _clear_cluster_cache(self, cache_name: str, *, matching: Callable[[SensorCluster], bool] | None = None) -> None:
        """Discard matching clusters and their pending callbacks, leaving other measurements alone."""
        with self._cluster_lock:
            cache = self._cluster_caches.get(cache_name)
            if cache is None:
                return
            if matching is None:
                for cluster in cache.values():
                    self._deferred_updates.pop(id(cluster), None)
                cache.clear()
                self._on_cluster_cache_cleared(cache_name)
            else:
                for key in [key for key, cluster in cache.items() if matching(cluster)]:
                    cluster = cache.pop(key)
                    self._deferred_updates.pop(id(cluster), None)
                    self._on_cluster_removed(cache_name, key, cluster)

    def _get_cluster_cache_snapshot(self, cache_name: str) -> list[SensorCluster]:
        """Return a stable list of clusters currently in a named cache."""

        with self._cluster_lock:
            return list(self._cluster_caches.get(cache_name, {}).values())

    def _warn_cluster_collision(
        self,
        cache_name: str,
        cluster_key: Hashable,
        collision: ClusterCollisionError,
    ) -> None:
        self._cluster_collisions_since_warning += 1
        now = time.perf_counter()
        if self._last_cluster_collision_warning is not None and now - self._last_cluster_collision_warning < _CLUSTER_COLLISION_WARNING_INTERVAL:
            return

        self._logger.warning(
            "Cluster-key collision in cache %r for %r: %s; dropping the incoming "
            "message and retaining the existing cluster. This can happen when a "
            "transmitter does not advance its sequence number as intended. "
            "(%d collision(s) since the previous warning)",
            cache_name,
            cluster_key,
            collision,
            self._cluster_collisions_since_warning,
        )
        self._cluster_collisions_since_warning = 0
        self._last_cluster_collision_warning = now

    @abstractmethod
    def _get_cluster_cache_name(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> str:
        """Return the named cache that should receive a message."""

    @abstractmethod
    def _get_cluster_key(
        self,
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> Hashable | None:
        """Return the logical-observation key, or ``None`` to drop a message."""

    def _resolve_cluster_key(
        self,
        cache_name: str,
        proposed_key: Hashable,
        cache: dict[Hashable, SensorCluster],
        board_index: int,
        sensor_message: sensor.SensorMessage,
    ) -> Hashable | None:
        """Resolve a proposed key against the cache while holding its lock.

        Exact-key clustering uses the proposed key unchanged.  Subclasses may
        override this to select among several open instances of a repeatable
        signature, as CSI control-frame timestamp association does.  Returning
        ``None`` conservatively drops an ambiguous observation.
        """

        return proposed_key

    def _on_cluster_cached(
        self,
        cache_name: str,
        cluster_key: Hashable,
        sensor_cluster: SensorCluster,
    ) -> None:
        """Called after a cluster is inserted, with the cache lock held."""

    def _on_cluster_removed(
        self,
        cache_name: str,
        cluster_key: Hashable,
        sensor_cluster: SensorCluster,
    ) -> None:
        """Called after a cluster is removed, with the cache lock held."""

    def _on_cluster_cache_cleared(self, cache_name: str) -> None:
        """Called after a cache is cleared, with the cache lock held."""

    @abstractmethod
    def _create_cluster(
        self,
        cache_name: str,
        cluster_key: Hashable,
        board_index: int,
        first_message: sensor.SensorMessage,
    ) -> SensorCluster:
        """Create a cluster for a previously unseen key."""

    @abstractmethod
    def _on_cluster_updated(
        self,
        cache_name: str,
        cluster_key: Hashable,
        sensor_cluster: SensorCluster,
    ) -> bool:
        """Process an updated cluster and return whether it can be removed."""

    def _get_cluster_cache_timeout(self, cache_name: str) -> float | None:
        """Return a cache timeout in seconds, or ``None`` to retain clusters."""

        return None

    def _on_cluster_expired(
        self,
        cache_name: str,
        cluster_key: Hashable,
        sensor_cluster: SensorCluster,
    ) -> bool:
        """Handle a cluster that reached its cache timeout.

        The default silently discards stale incomplete measurements. A
        subclass whose consumers also want partial measurements can override
        this and offer the cluster to callbacks via :meth:`_try_callbacks`.
        Return true to retain the same object for one fresh timeout interval,
        allowing a bounded late repair to add missing positions. False/None
        evicts it. Runs on the :meth:`run` caller's thread, like ordinary
        completion callbacks.
        """

        return False

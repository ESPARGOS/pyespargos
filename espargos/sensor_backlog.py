#!/usr/bin/env python

"""Store completed array-wide sensor measurements in a ring buffer.

Backlogs for different sensor message types need the same storage mechanics:
a bounded and thread-safe history, selectable fields, sensor-array dimensions,
missing-value handling, and update callbacks. They differ in how messages are
clustered and interpreted, which fields they provide, and whether filtering or
calibration is required. Keeping the shared mechanics in
:class:`SensorBacklog` avoids duplicating the ring-buffer implementation while
keeping it independent of any particular sensor message format.

A format-specific backlog supplies the field descriptions and converts each
completed cluster into a mapping passed to
:meth:`SensorBacklog.append_datapoint`. For WiFi packets, for example,
:class:`.CSIBacklog` subscribes to completed CSI clusters, extracts CSI and
packet metadata, and handles CSI-specific calibration before appending a
datapoint. Fields omitted from a datapoint receive their declared fill value,
so partially available measurements cannot leave stale data behind when the
ring buffer wraps.

The filter-chain mechanics are also generic: :class:`BacklogFilter` instances
registered with :meth:`SensorBacklog.add_filter` decide whether a completed
measurement enters the backlog. What a filter inspects (e.g., a CSI cluster,
a gain table report) is defined by the format-specific backlog, which consults
the chain via :meth:`SensorBacklog._passes_filters` before appending.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
import logging
import threading
from weakref import WeakKeyDictionary

from .delivery import deprecated

import numpy as np

__all__ = ["BacklogField", "BacklogFilter", "SensorBacklog"]


@dataclass(frozen=True)
class BacklogField:
    """Describe one named value stored for every backlog datapoint.

    ``shape`` is the value shape after any sensor-array dimensions.
    ``per_sensor`` prepends the backlog's ``(board, row, column)`` shape.
    ``fill_value`` represents data that is unavailable for one datapoint.
    """

    shape: tuple[int, ...]
    dtype: Any
    per_sensor: bool
    fill_value: Any


class BacklogFilter(object):
    """Base class for filters that decide whether a measurement enters a backlog.

    The object passed to :meth:`matches` is whatever the format-specific
    backlog collects, for example a completed CSI cluster.
    """

    def __call__(self, measurement):
        return self.matches(measurement)

    def matches(self, measurement):
        """Return whether a completed measurement should enter the backlog."""

        raise NotImplementedError("BacklogFilter subclasses must implement matches()")


class SensorBacklog:
    """Thread-safe ring buffer for named values from sensor clusters."""

    def __init__(
        self,
        sensor_shape: tuple[int, int, int],
        field_specs: Mapping[str, BacklogField],
        fields=None,
        size: int = 100,
        logger: logging.Logger | None = None,
    ):
        self._logger = logger or logging.getLogger("pyespargos.sensor_backlog")
        self._sensor_shape = tuple(sensor_shape)
        if len(self._sensor_shape) != 3 or any(dimension < 0 for dimension in self._sensor_shape):
            raise ValueError("sensor_shape must contain three non-negative dimensions")

        self._field_specs = dict(field_specs)
        if not self._field_specs:
            raise ValueError("field_specs must not be empty")
        for name, spec in self._field_specs.items():
            if not isinstance(name, str) or not name:
                raise ValueError("backlog field names must be non-empty strings")
            if not isinstance(spec, BacklogField):
                raise TypeError(f"field specification for {name!r} must be a BacklogField")

        self._storage_lock = threading.Lock()
        self._callbacks_lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []
        self._filters_lock = threading.Lock()
        self._filters: list[BacklogFilter] = []
        self._storage: dict[str, np.ndarray] = {}
        self._fields: set[str] = set()
        self._size = 0
        self._head = 0
        self._latest: int | None = None
        self._fill_level = 0

        self._cluster_rows = WeakKeyDictionary()
        self.version = 0
        self._total_appended = 0
        selected_fields = set(self._field_specs) if fields is None else set(fields)
        self._initialize_storage(size=size, fields=selected_fields)

    def _attach(self, source, callback, *, receiver_argument, accept_when, antennas, delivery, callback_predicate, include_partial=False):
        legacy = receiver_argument and accept_when is None and antennas is None and delivery is None
        if legacy or callback_predicate is not None or include_partial:
            deprecated("Receiver-based backlog registration or callback_predicate", "a measurement source with accept_when and delivery")
            if accept_when is not None:
                raise ValueError("Supply only one accept_when")
            accept_when = callback_predicate if callback_predicate is not None or include_partial else lambda c: c.expected_sensors_present
            delivery = "final" if include_partial and callback_predicate is None else "first"
        if delivery not in (None, "first", "updates", "final"):
            raise ValueError("Backlog delivery must be first, updates, or final")
        self._callback_handle = source.subscribe(
            on_first=callback if delivery == "first" else None,
            on_update=callback if delivery in (None, "updates") else None,
            on_final=callback if delivery == "final" else None,
            accept_when=accept_when,
            antennas=antennas,
        )

    def close(self):
        """Detach this consumer from the receiver."""
        if self._callback_handle is not None:
            self._callback_handle.close()
            self._callback_handle = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _validate_size(self, size: int) -> int:
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            raise ValueError("backlog size must be a positive integer")
        return size

    def _validate_fields(self, fields) -> set[str]:
        selected_fields = set(fields)
        unknown_fields = selected_fields - self._field_specs.keys()
        if unknown_fields:
            unknown = ", ".join(sorted(unknown_fields))
            raise ValueError(f"Unknown backlog field(s): {unknown}")
        return selected_fields

    def _field_shape(self, spec: BacklogField) -> tuple[int, ...]:
        value_shape = tuple(spec.shape)
        return self._sensor_shape + value_shape if spec.per_sensor else value_shape

    def _allocate_field(self, size: int, spec: BacklogField) -> np.ndarray:
        return np.full(
            (size,) + self._field_shape(spec),
            fill_value=spec.fill_value,
            dtype=np.dtype(spec.dtype),
        )

    def _copy_recent(self, key: str, count: int) -> np.ndarray:
        """Copy the last count rows in insertion order with the storage lock held."""
        storage = self._storage[key]
        if count <= self._head:
            return storage[self._head - count : self._head].copy()
        first = len(storage) + self._head - count
        if self._head == 0:
            return storage[first:].copy()
        return np.concatenate((storage[first:], storage[: self._head]), axis=0)

    def _initialize_storage(self, size=None, fields=None) -> None:
        """Reallocate storage while preserving the newest existing datapoints."""

        with self._storage_lock:
            size = self._size if size is None else self._validate_size(size)
            fields = self._fields if fields is None else self._validate_fields(fields)
            if size == self._size and fields == self._fields:
                return

            keep_count = min(self._fill_level, size)
            storage = {}
            for key in fields:
                # The extra row lets append finish every field before evicting the oldest measurement.
                storage[key] = self._allocate_field(size + 1, self._field_specs[key])
                if keep_count and key in self._storage:
                    storage[key][:keep_count] = self._copy_recent(key, keep_count)

            self._storage, self._fields, self._size = storage, fields, size
            self._fill_level = keep_count
            self.version += 1
            self._head = keep_count
            self._latest = keep_count - 1 if keep_count else None

    def append_datapoint(self, values: Mapping[str, Any], *, cluster=None) -> None:
        """Atomically append one datapoint.

        Values may be supplied for any known field. Disabled fields are
        ignored, and enabled fields not supplied are reset to their fill value.
        """

        unknown_fields = set(values) - self._field_specs.keys()
        if unknown_fields:
            unknown = ", ".join(sorted(unknown_fields))
            raise ValueError(f"Unknown backlog field(s): {unknown}")

        with self._storage_lock:
            serial = self._cluster_rows.get(cluster.id) if cluster is not None else None
            if serial is not None and serial <= self._total_appended - self._fill_level:
                return
            destination = self._head
            for key in self._fields:
                self._storage[key][destination] = values.get(key, self._field_specs[key].fill_value)

            if serial is None:
                self._total_appended += 1
                if cluster is not None:
                    self._cluster_rows[cluster.id] = self._total_appended
                self._latest = destination
                self._head = (destination + 1) % (self._size + 1)
                self._fill_level = min(self._fill_level + 1, self._size)
            else:
                # The spare row stages all fields before replacing a visible row.
                slot = (self._head - 1 - (self._total_appended - serial)) % (self._size + 1)
                for storage in self._storage.values():
                    storage[slot] = storage[destination]
            self.version += 1

        with self._callbacks_lock:
            callbacks = tuple(self._callbacks)
        for callback in callbacks:
            callback()

    def add_update_callback(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a callback invoked after a datapoint is appended."""

        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._callbacks_lock:
            self._callbacks.append(callback)
        return callback

    def remove_update_callback(self, callback: Callable[[], None]) -> bool:
        """Remove a callback returned by :meth:`add_update_callback`."""

        with self._callbacks_lock:
            try:
                self._callbacks.remove(callback)
                return True
            except ValueError:
                return False

    def add_filter(self, backlog_filter) -> None:
        """Add a measurement filter."""

        if not callable(backlog_filter):
            raise TypeError("backlog_filter must be callable")
        with self._filters_lock:
            if backlog_filter not in self._filters:
                self._filters.append(backlog_filter)

    def remove_filter(self, backlog_filter) -> None:
        """Remove a measurement filter."""

        with self._filters_lock:
            if backlog_filter in self._filters:
                self._filters.remove(backlog_filter)

    def clear_filters(self) -> None:
        """Remove all measurement filters."""

        with self._filters_lock:
            self._filters.clear()

    @property
    def filters(self):
        """Return the currently active measurement filters."""

        with self._filters_lock:
            return list(self._filters)

    def _passes_filters(self, measurement) -> bool:
        """Return whether a completed measurement passes every active filter."""

        with self._filters_lock:
            filters = tuple(self._filters)
        return all(backlog_filter(measurement) for backlog_filter in filters)

    def get(self, key: str) -> np.ndarray:
        """Return one field for all stored datapoints, oldest first."""

        return self.get_multiple((key,))[0]

    def get_multiple(self, keys) -> tuple[np.ndarray, ...]:
        """Return several fields from one consistent backlog snapshot."""

        return self.get_since(keys, 0)[1]

    @property
    def total_appended(self) -> int:
        """Number of rows appended over this backlog's lifetime, including discarded rows."""
        with self._storage_lock:
            return self._total_appended

    def get_since(self, keys, cursor: int) -> tuple[int, tuple[np.ndarray, ...]]:
        """Copy retained rows appended after a previous read from this backlog.

        Start with cursor zero or use :attr:`total_appended` to start at the
        next row. Pass the returned cursor on the next call. If the ring
        wrapped between reads, only the rows still in the backlog are returned.
        """
        keys = tuple(keys)
        with self._storage_lock:
            if not isinstance(cursor, int) or not 0 <= cursor <= self._total_appended:
                raise ValueError("Invalid cursor for this backlog")
            count = min(self._fill_level, self._total_appended - cursor)
            for key in keys:
                if key not in self._fields:
                    raise ValueError(f"Requested key {key!r} not in backlog fields")
            return self._total_appended, tuple(self._copy_recent(key, count) for key in keys)

    def get_latest(self, key: str):
        """Return the latest stored value for a field, or ``None``."""

        with self._storage_lock:
            if key not in self._fields:
                raise ValueError(f"Requested key {key!r} not in backlog fields")
            if self._latest is None:
                return None
            return np.array(self._storage[key][self._latest], copy=True)

    def clear(self) -> None:
        """Discard every stored datapoint."""

        with self._storage_lock:
            self.version += 1
            self._head = 0
            self._latest = None
            self._fill_level = 0

    def count_valid_datapoints(
        self,
        key: str,
        allow_incomplete: bool = False,
    ) -> int:
        """Count datapoints with finite values for the requested field."""

        data = self.get(key)
        if data.size == 0:
            return 0

        finite = np.isfinite(data.reshape(data.shape[0], -1))
        valid = np.any(finite, axis=1) if allow_incomplete else np.all(finite, axis=1)
        return int(np.count_nonzero(valid))

    @property
    def has_data(self) -> bool:
        """Return whether the backlog contains at least one datapoint."""

        with self._storage_lock:
            return self._latest is not None

    @property
    def size(self) -> int:
        """Return the ring-buffer capacity."""

        with self._storage_lock:
            return self._size

    @size.setter
    def size(self, new_size: int) -> None:
        """Resize the ring buffer, preserving its newest datapoints."""

        self._initialize_storage(size=new_size)

    @property
    def available_fields(self) -> frozenset[str]:
        """Fields this receiver can store, including currently disabled fields."""
        return frozenset(self._field_specs)

    @property
    def fields(self) -> set[str]:
        """Return the enabled field names."""

        with self._storage_lock:
            return set(self._fields)

    @fields.setter
    def fields(self, new_fields) -> None:
        """Enable a new field set while preserving the current timeline."""

        self._initialize_storage(fields=new_fields)

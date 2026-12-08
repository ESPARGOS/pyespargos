"""Integration windows for spatial measurements."""

from dataclasses import dataclass, replace
from functools import cached_property
import math
from threading import RLock
import time

from .measurements import ComplexField, CovarianceEstimate


@dataclass(frozen=True)
class _Observation:
    field: ComplexField | None
    covariance: CovarianceEstimate | None
    revision: int

    @property
    def estimate(self):
        return self.covariance if self.covariance is not None else self.field.covariance

    @cached_property
    def same_feed(self):
        return self.estimate.same_feed()


@dataclass
class _Event:
    acquired_at: float
    observation: _Observation
    block: int
    chunks: set | None = None


class BeamformingHistory:
    """Recent acquisitions from one calibrated group, ordered by acquisition time.

    Use a separate history for each source you want to locate independently.
    A window counts whole acquisitions, even when a burst arrives in chunks.
    Optional age limits use monotonic seconds by default. Offline callers can
    supply a clock in the same time base as their acquisition timestamps.
    """

    _BLOCK_SIZE = 16

    def __init__(self, size=16, max_age=None, *, clock=None):
        self._clock = clock if clock is not None else time.monotonic
        self._lock = RLock()
        self.clear()
        self.size = size
        self.max_age = max_age

    @property
    def size(self):
        """Maximum retained acquisitions. Reducing the limit keeps the newest."""
        return self._size

    @size.setter
    def size(self, size):
        if type(size) is not int or size < 1:
            raise ValueError("History size must be a positive integer")
        with self._lock:
            self._size = size
            if len(self._events) > size:
                oldest = sorted(self._events, key=lambda key: self._events[key].acquired_at)
                for key in oldest[:-size]:
                    self._discard(key)

    @property
    def max_age(self):
        """Maximum acquisition age in seconds, or None to retain by count alone."""
        return self._max_age

    @max_age.setter
    def max_age(self, seconds):
        if seconds is not None and not (math.isfinite(seconds) and seconds > 0):
            raise ValueError("Maximum history age must be positive")
        with self._lock:
            self._max_age = seconds
            self._expire()

    def clear(self):
        with self._lock:
            self._axes = None
            self._events = {}
            self._insertions = 0
            self._block_sums = {}

    def _expire(self):
        if self.max_age is not None:
            cutoff = self._clock() - self.max_age
            for key in [key for key, event in self._events.items() if event.acquired_at <= cutoff]:
                self._discard(key)

    def _discard(self, key):
        self._block_sums.pop(self._events.pop(key).block, None)

    def _store(self, key, observation, acquired_at, chunk=None):
        axes = (observation.field or observation.covariance).axes
        stamp = self._clock() if acquired_at is None else acquired_at
        if not math.isfinite(stamp):
            raise ValueError("Acquisition time must be finite")
        with self._lock:
            self._expire()
            if self._axes is not None and self._axes != axes:
                raise ValueError("Antenna order, frequency and calibrated phase domain must match")
            if self.max_age is not None and stamp <= self._clock() - self.max_age:
                return False
            event = self._events.get(key)
            if event is not None:
                if (chunk is None) != (event.chunks is None):
                    raise ValueError("Use either whole-event revisions or independent chunks for an acquisition")
                if chunk is None:
                    if observation.revision <= event.observation.revision:
                        return False
                else:
                    if chunk in event.chunks:
                        return False
                    covariance = CovarianceEstimate.combine((event.observation.covariance, observation.covariance))
                    observation = _Observation(None, covariance, 0)
                    event.chunks.add(chunk)
                event.observation = observation
                self._block_sums.pop(event.block, None)
            else:
                if len(self._events) == self.size:
                    oldest = min(self._events, key=lambda k: self._events[k].acquired_at)
                    if self._events[oldest].acquired_at > stamp:
                        return False
                    self._discard(oldest)
                block = self._insertions // self._BLOCK_SIZE
                self._events[key] = _Event(stamp, observation, block, None if chunk is None else {chunk})
                self._insertions += 1
            self._axes = axes
            return True

    def put(self, event, *, field=None, covariance=None, revision=0, acquired_at=None):
        """Store an acquisition or replace it when more antennas report a newer revision.

        Supply its original acquisition time on late delivery. Returns False for
        duplicate, superseded or expired observations. A covariance can accompany
        a field when the waveform contains more information than its phase summary.
        """
        if field is None and covariance is None:
            raise ValueError("Supply a field, covariance, or both")
        if type(revision) is not int or revision < 0:
            raise ValueError("Revision must be a nonnegative integer")
        if field is not None and covariance is not None:
            if field.axes != covariance.axes:
                raise ValueError("Field and covariance axes differ")
            if covariance.feeds is None and field.feeds is not None:
                covariance = replace(covariance, feeds=field.feeds)
            elif field.feeds is not None and tuple(field.feeds) != covariance.feeds:
                raise ValueError("Field and covariance feeds differ")
        return self._store(event, _Observation(field, covariance, revision), acquired_at)

    def add_chunk(self, event, chunk, covariance, *, acquired_at=None):
        """Add a distinct IQ chunk to a burst. Repeated chunks contribute only once.

        The history retains one summed covariance per burst and its chunk IDs.
        """
        if chunk is None:
            raise ValueError("Each chunk needs an identifier")
        return self._store(event, _Observation(None, covariance, 0), acquired_at, chunk)

    def __len__(self):
        with self._lock:
            self._expire()
            return len(self._events)

    def _recent_events(self, count):
        if count is not None and (type(count) is not int or count < 1):
            raise ValueError("Window size must be a positive integer")
        self._expire()
        # For acquisitions sharing one clock tick, the later insertion is newer.
        events = sorted(reversed(self._events.values()), key=lambda event: event.acquired_at, reverse=True)
        return events[:count]

    def _recent(self, count=None):
        with self._lock:
            return tuple(event.observation for event in self._recent_events(count))

    def fields(self, count=None):
        """Return the retained complex fields, newest event first."""
        return tuple(o.field for o in self._recent(count) if o.field is not None)

    def covariance(self, count=None, *, feeds="fixed"):
        """Combine cached spatial sums over the most recent acquisitions.

        With fixed feeds, retain every measured pair and require consistent
        feed assignments. Use "same" to keep pairs on the same antenna feed
        in each acquisition, or "separate" for one channel per antenna/feed.
        """
        if feeds not in ("fixed", "same", "separate"):
            raise ValueError("Choose fixed, same or separate antenna feeds")
        with self._lock:
            events = self._recent_events(count)
            return self._combine_events(events, feeds)

    def _for_beamforming(self, count, use_feeds):
        with self._lock:
            events = self._recent_events(count)
            if use_feeds and any((e.observation.covariance or e.observation.field).feeds is not None for e in events):
                return tuple(e.observation for e in events)
            covariance = self._combine_events(events, "same")
            return () if covariance is None else (_Observation(None, covariance, 0),)

    def _combine_events(self, events, feeds):
        if not events:
            return None
        if feeds == "separate":
            return CovarianceEstimate.combine(e.observation.estimate.by_feed() for e in events)

        def estimates(members):
            if feeds == "same":
                return (e.observation.same_feed for e in members)
            return (e.observation.estimate for e in members)

        if len(events) < 2 * self._BLOCK_SIZE:
            return CovarianceEstimate.combine(estimates(events))

        # Consecutive windows usually share most of their acquisitions.
        # Sum stable blocks once. Using positive sums throughout avoids
        # cancellation when a strong burst leaves a weak signal's window.
        blocks = {}
        for event in events:
            blocks.setdefault(event.block, []).append(event)
        totals = []
        for block, members in blocks.items():
            if len(members) < self._BLOCK_SIZE:
                totals.extend(estimates(members))
            else:
                cache = self._block_sums.setdefault(block, {})
                if feeds not in cache:
                    cache[feeds] = CovarianceEstimate.combine(estimates(members))
                totals.append(cache[feeds])
        return CovarianceEstimate.combine(totals)

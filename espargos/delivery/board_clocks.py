"""Offsets between the timestamp counters of different boards.

Every board stamps its reports with its own counter, which starts when the
controller boots. The counters of two boards differ by hours and drift
against each other. A packet that two boards identify beyond doubt shows the
offset between their counters at that moment. Once two such packets agree,
the offset tells whether two reports of different boards can belong to the
same packet.
"""

import threading
import time

__all__ = ["BoardClocks"]


class BoardClocks:
    """Pairwise counter offsets in microseconds, each with the time it was last confirmed.

    An offset is trusted once enough observations agree on it. A packet that
    names its transmission, such as a WiFi frame with a sequence number, is a
    certain observation, and two of them suffice. A packet that an advertiser
    repeats unchanged can pair with the wrong repetition. Such observations
    are votes: an offset needs three, and two more than any other offset.
    """

    def __init__(self, tolerance_us=300.0, drift=200e-6, lifetime_s=20.0, memory_s=5.0):
        self.tolerance_us = tolerance_us
        self.drift = drift
        self.lifetime_s = lifetime_s
        self.memory_s = memory_s
        self._trusted = {}
        self._candidates = {}
        self._lock = threading.Lock()

    def _window(self, age_s):
        return self.tolerance_us + self.drift * age_s * 1e6

    def observe(self, a, time_a, b, time_b, *, certain=True, now=None):
        """Record that board ``a`` at ``time_a`` and board ``b`` at ``time_b`` may have reported the same packet."""
        if a == b:
            return
        if a > b:
            a, time_a, b, time_b = b, time_b, a, time_a
        now = time.monotonic() if now is None else now
        offset = time_b - time_a
        with self._lock:
            trusted = self._trusted.get((a, b))
            if trusted is not None and abs(offset - trusted[0]) <= self._window(now - trusted[1]):
                if certain:
                    self._trusted[a, b] = offset, now
                return
            candidates = [c for c in self._candidates.get((a, b), ()) if now - c[1] <= self.memory_s][-63:]
            for candidate in candidates:
                if abs(offset - candidate[0]) <= self._window(now - candidate[1]):
                    candidate[:] = offset, now, candidate[2] + (2 if certain else 1), candidate[3] or certain
                    break
            else:
                candidate = [offset, now, 2 if certain else 1, certain]
                candidates.append(candidate)
            support = candidate[2]
            rivals = max((c[2] for c in candidates if c is not candidate), default=0)
            # Two certain observations suffice. Votes must clearly outnumber every other offset.
            if (candidate[3] and support >= 4) or (support >= 3 and support >= rivals + 2):
                self._trusted[a, b] = offset, now
                candidates = []
            self._candidates[a, b] = candidates

    def difference(self, a, time_a, b, time_b, now=None):
        """How far two reports are apart beyond the known offset, as ``(microseconds, window)``, or None while it is unknown."""
        sign = 1
        if a > b:
            a, time_a, b, time_b, sign = b, time_b, a, time_a, -1
        now = time.monotonic() if now is None else now
        with self._lock:
            trusted = self._trusted.get((a, b))
            if trusted is None:
                return None
            age = now - trusted[1]
            if age > self.lifetime_s:
                del self._trusted[a, b]
                return None
        return sign * (time_b - time_a - trusted[0]), self._window(age)

    def forget(self, board):
        """Drop what is known about a board whose counter restarted."""
        with self._lock:
            for known in (self._trusted, self._candidates):
                for pair in [pair for pair in known if board in pair]:
                    del known[pair]

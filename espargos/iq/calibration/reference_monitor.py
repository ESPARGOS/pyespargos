"""Burst reception from a controller's reference input."""

from collections import deque
from operator import index
import math
import struct
import threading
import time
import numpy as np
from espargos.hardware.packet_iq import complex_samples
from espargos.iq.tx.control import _rpc

_HEADER = struct.Struct("<16I")


class ReferenceMonitor:
    def __init__(self, board):
        self.board, self.host = board, board.host
        self.latest, self.error = None, None
        self.changed = threading.Condition()
        self.bursts = deque(maxlen=24)
        self.parts = {}
        self.closed = False
        self.subscription = board.subscribe_controller_messages(0x314D5149, self.receive)

    def receive(self, data):
        if len(data) < _HEADER.size or self.closed:
            return
        h = _HEADER.unpack_from(data)
        total, offset, count = h[7:10]
        if not (256 <= total <= 8188 and offset < total and offset % 256 == 0 and count == min(256, total - offset) and len(data) == _HEADER.size + 4 * count):
            return
        capture, generation, rate = h[1:4]
        key = capture, generation, rate, total, h[12], h[13]
        # UDP fragments can be interleaved or repeated. Keep incomplete
        # bursts packed and unpack the IQ only once all offsets are present.
        if key not in self.parts and len(self.parts) == 4:
            del self.parts[next(iter(self.parts))]
        parts = self.parts.setdefault(key, {})
        parts[offset] = data[_HEADER.size :]
        if len(parts) != (total + 255) // 256:
            return
        del self.parts[key]
        payload = b"".join(parts[k] for k in range(0, total, 256))
        samples = complex_samples(np.frombuffer(payload, dtype="<u4"), conjugate=True, dtype=np.complex128)
        with self.changed:
            if not self.closed:
                self.latest = samples
                self.bursts.append((generation, capture, rate, samples))
                self.changed.notify_all()

    def collect(self, count=6, timeout=10):
        """Wait for complete, fresh bursts from the current monitor configuration."""
        count = index(count)
        if count < 1 or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("count and timeout must be positive")
        config = _rpc(self.board, "iq/monitor")
        if not config["enabled"]:
            raise RuntimeError("Reference monitor is disabled")
        deadline = time.monotonic() + timeout
        frames = []
        last = config["captures"]
        with self.changed:
            while not self.closed:
                for generation, capture, rate, samples in self.bursts:
                    if generation != config["generation"] or rate != config["sample_rate_hz"]:
                        continue
                    if 0 < (capture - last) % (1 << 32) < (1 << 31):
                        frames.append(samples)
                        last = capture
                        if len(frames) == count:
                            return frames
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("Controller monitor capture timed out")
                self.changed.wait(left)
        raise RuntimeError("Reference monitor was closed")

    def close(self):
        self.board.unsubscribe_controller_messages(self.subscription)
        with self.changed:
            self.closed = True
            self.changed.notify_all()

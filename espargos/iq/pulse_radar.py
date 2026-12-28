"""Calibration and coherent range profiles for one eight-sensor pulse radar.

The reference measurement and reciprocal links must be taken without changing
the pulse schedule. All delays here are in 40 MSa/s receiver samples. Only
the final transmitter correction uses the 80 MSa/s replay clock.
"""

import itertools
import time
from collections import deque

import numpy as np

from espargos.steering import Bartlett, Beamspace
from . import control
from .rx.packet import IQAccumPacket, IQChunkPacket
from .tx.control import _rpc
from .tx.transmitter import _sensor_layout

NFFT = 512
FREQ = np.fft.fftfreq(NFFT)
BAND = (abs(FREQ) < 0.35) & (abs(FREQ) > 0.0025)
STEP = 6
RATE = 40_000_000


def phase_delay(spectrum, weights=None):
    """Fit a constant phase and linear phase slope without unwrapping noisy bins."""
    z = spectrum[BAND]
    w = abs(z) if weights is None else weights[BAND]
    f = FREQ[BAND]
    valid = np.isfinite(z) & np.isfinite(w) & (w > 0) & (abs(z) > 0)
    if valid.sum() < 32:
        raise ValueError("Too few usable calibration frequencies")
    z, w, f = z[valid], w[valid], f[valid]
    z = z / abs(z) * w
    # Zero padding interpolates the correlation peak to 1/16 sample.
    grid = np.zeros(16 * NFFT, complex)
    grid[np.rint(f * NFFT).astype(int)] = z
    offsets = np.arange(-256, 257)
    delay = offsets[np.argmax(abs(np.fft.ifft(grid)[offsets]))] / 16
    for _ in range(4):
        rotated = z * np.exp(2j * np.pi * f * delay)
        phase = np.angle(rotated.sum())
        residual = np.angle(rotated * np.exp(-1j * phase))
        delay -= (w * f * residual).sum() / (w * f**2).sum() / (2 * np.pi)
    return phase, delay


def reciprocal_corrections(links, receivers):
    """Recover transmitter phase and delay relative to sensor 0 from reciprocal paths."""
    pairs = list(itertools.combinations(range(8), 2))
    differences = np.array([np.eye(8)[i] - np.eye(8)[j] for i, j in pairs])
    phase, delay = np.array(
        [phase_delay(links[i, j] * links[j, i].conj(), np.minimum(abs(links[i, j]), abs(links[j, i])) ** 2) for i, j in pairs]
    ).T
    # Initialize on the seven direct links to 0, then fit all 28 wrapped differences.
    angles = np.r_[0, -phase[:7]]
    for _ in range(4):
        errors = np.angle(np.exp(1j * (phase - differences @ angles)))
        angles[1:] += np.linalg.lstsq(differences[:, 1:], errors, rcond=None)[0]
    delays = np.r_[0, np.linalg.lstsq(differences[:, 1:], delay, rcond=None)[0]]
    return np.column_stack((np.angle(np.exp(1j * (angles + receivers[:, 0]))), delays + receivers[:, 1]))


def complete_windows(messages):
    """Discard suspect records and require identical pulse coverage across all sensors."""
    windows = {}
    for antenna, packet in messages:
        if not isinstance(packet, IQAccumPacket) or packet.is_partial or packet.deadline_aborted:
            continue
        if not packet.accumulated_chunks or packet.accumulated_chunks != packet.nominal_chunks:
            continue
        key = (packet.config_generation, packet.source_chunk_start, packet.coverage_hash, packet.nominal_chunks)
        windows.setdefault(key, {})[antenna] = packet
    return np.asarray([[row[i].decode_iq() for i in range(8)] for row in windows.values() if len(row) == 8])


def _average(rows):
    if len(rows) < 4:
        raise RuntimeError("Not enough common pulses to calibrate")
    rows = np.asarray(rows)
    center = np.median(rows.real, axis=0) + 1j * np.median(rows.imag, axis=0)
    error = (abs(rows - center) ** 2).sum(axis=-1)
    return rows[error <= 2.5 * np.median(error)].mean(axis=0)


class PulseScan:
    """One-board measurement session. Start with IQ RX, calibrate, then scan while synchronized."""

    def __init__(self, pool, frequency_hz, gain=42, *, rf_gain=(6, 5), feed="antenna_r", stop_event=None):
        if len(pool.boards) != 1:
            raise ValueError("PulseScan operates on one board")
        self.pool = pool
        self.board = pool.boards[0]
        self.frequency = frequency_hz
        self.gain = gain
        self.rf_gain = rf_gain
        self.feed = feed
        self.stop_event = stop_event
        self.calibrated = False

    def _wait(self, seconds):
        if self.stop_event is None:
            time.sleep(seconds)
        elif self.stop_event.wait(seconds):
            raise InterruptedError("Pulse scan stopped")

    def _capture(self, seconds, packet_type=IQAccumPacket):
        # A live radar can continue on the pool's measurement stream
        # without retaining a second copy of every accumulated packet.
        self._wait(0.35)
        messages = deque(maxlen=20000)
        subscription = self.board.subscribe(packet_type, lambda m: messages.append((m.sensor_index, m.payload)))
        try:
            self._wait(seconds)
        finally:
            self.board.unsubscribe(subscription)
        return messages.copy()

    def _interval(self, seconds=0.6):
        pulses = [{} for _ in range(8)]
        for antenna, packet in self._capture(seconds, IQChunkPacket):
            if isinstance(packet, IQChunkPacket):
                pulses[antenna][packet.source_chunk_index // STEP] = packet.decode_iq()
        return pulses

    def _reference(self, gain):
        control.set_all_receivers(self.board, gain_mode="manual", rx_gain=gain)
        control.set_reference(self.board, "iq", self.frequency, 0)
        try:
            pulses = self._interval()
        finally:
            control.set_reference(self.board)
        common = sorted(set.intersection(*(set(row) for row in pulses)))
        if len(common) < 4:
            raise RuntimeError("Missing simultaneous reference captures")
        x = np.array([[row[k][48:248] for row in pulses] for k in common])
        y = np.fft.fft(x - x.mean(axis=-1, keepdims=True), NFFT)
        cross = y * y[:, :1].conj()
        receivers = np.array([phase_delay(_average(cross[:, i])) for i in range(8)])
        # The reference distribution traces are absent from antenna paths.
        # Remove their relative propagation before the reciprocal TX fit
        # and before computing RX weights, in firmware sensor order.
        revision = self.board.revision
        paths = np.asarray(revision.sensor_values_to_index_list(revision.calib_trace_delays))
        relative = paths - paths[0]
        receivers[:, 0] += 2 * np.pi * self.frequency * relative
        receivers[:, 1] -= RATE * relative
        return receivers

    def _links(self):
        links = np.zeros((8, 8, NFFT), complex)
        try:
            for i in range(8):
                # Starting a subset preserves other active transmitters.
                # Mute first so only the selected sensor emits a chirp.
                self.pool.stop_transmission()
                self._wait(0)
                self.pool.select(sensors=[i]).start_transmission(amplitude=0.05)
                for j, row in enumerate(self._interval()):
                    if i != j:
                        pulse = _average([(x - row[k + 1]) / 2 for k, x in row.items() if not k % 2 and k + 1 in row])
                        # Reject the initial transient and the disturbance at samples
                        # 30–38. Keep the ADC time origin for the range matched filter.
                        reference = np.zeros_like(pulse[:30])
                        reference[4:] = pulse[4:30]
                        links[i, j] = np.fft.fft(reference, NFFT)
        finally:
            self.pool.stop_transmission()
        return links

    def __enter__(self):
        if not self.board.transmit_authorized:
            raise PermissionError("PulseScan needs transmit authorization")
        if _rpc(self.board, "stream/status")["transport"] == "none":
            raise RuntimeError("Open the pool before scanning")
        try:
            _rpc(self.board, "iq/tx", {"muted": True})
            self.pool.configure(
                mode="iq_rx",
                frequency_hz=self.frequency,
                sample_rate_hz=RATE,
                capture_path="wifi",
                rx_gain=30,
                trigger={"mode": "interval", "interval_chunks": 2048, "burst_chunks": 4},
            )
            self.pool.calibrate()
            self.pool.configure(
                mode="pulse_radar",
                period_chunks=STEP,
                shape="nonlinear",
                chirp_samples=48,
                start_hz=-20000000,
                stop_hz=20000000,
                schedule_offset_ns=[0] * 8,
                feed="reference",
                trigger={"mode": "interval", "interval_chunks": 4092, "burst_chunks": 48, "offset_chunks": 0},
            )
            positions, _, _ = _sensor_layout(self.pool, self.pool.boards)
            if positions is None or not np.isfinite(positions).all():
                raise ValueError("A scan requires an array layout with all eight antennas")
            self.positions = positions[0]
            _rpc(self.board, "iq/tx", {"rf_gain": {"a": self.rf_gain[0], "b": self.rf_gain[1]}})
            return self
        except BaseException:
            self.close()
            raise

    def close(self):
        self.calibrated = False
        try:
            _rpc(self.board, "iq/tx", {"muted": True})
        finally:
            control.set_reference(self.board)

    def __exit__(self, *exc):
        self.close()

    def calibrate(self):
        """Apply and verify reciprocal TX correction, then measure RX at the operating gain."""
        self.calibrated = False
        self.pool.configure(
            mode="pulse_radar",
            feed="reference",
            trigger={"mode": "interval", "interval_chunks": 4092, "burst_chunks": 48, "offset_chunks": 0},
        )
        _rpc(
            self.board,
            "iq/tx",
            {
                "calibration": {"phase_deg": [0] * 8, "delay_samples": [0] * 8},
                "steering": {"phase_deg": [0] * 8, "delay_samples": [0] * 8},
            },
        )
        receivers = self._reference(15)
        correction = reciprocal_corrections(self._links(), receivers)
        delay = -2 * correction[:, 1]
        _rpc(
            self.board,
            "iq/tx",
            {
                "calibration": {
                    "phase_deg": (-np.degrees(correction[:, 0])).tolist(),
                    "delay_samples": (delay - delay.max()).tolist(),
                }
            },
        )
        receivers = self._reference(15)
        links = self._links()
        residual = reciprocal_corrections(links, receivers)
        phase_error = np.max(abs(np.degrees(residual[:, 0])))
        delay_error = np.max(abs(residual[:, 1]))
        if not np.isfinite(residual).all() or phase_error > 10 or delay_error > 0.25:
            raise RuntimeError(
                f"Unreliable TX calibration ({phase_error:.1f} degrees, {delay_error:.3f} samples). Repeat calibration."
            )
        reference = links[0, 1]
        aligned = [z * np.exp(-1j * np.angle(np.vdot(reference, z))) for z in links[~np.eye(8, dtype=bool)]]
        template = np.mean(aligned, axis=0)
        self.matched = template.conj() / np.sqrt(np.mean(abs(template) ** 2))
        rx = self._reference(self.gain)
        self.correction = np.exp(-1j * rx[:, :1] + 2j * np.pi * FREQ * rx[:, 1:])
        self.pool.configure(
            mode="pulse_radar", feed=self.feed, trigger={"mode": "accumulate", "interval_chunks": 1800, "offset_chunks": 0}
        )
        self.calibrated = True
        return np.degrees(residual[:, 0]), residual[:, 1]

    def steer(self, azimuth_deg):
        """Apply TX steering and return the corresponding receive weights."""
        if not self.calibrated:
            raise RuntimeError("Calibrate before scanning")
        if not -90 <= azimuth_deg <= 90:
            raise ValueError("Azimuth must lie between -90 and 90 degrees")
        weights = Bartlett(Beamspace.from_angles(azimuth_deg)).weights(self.positions, self.frequency)
        _rpc(self.board, "iq/tx", {"steering": {"phase_deg": np.degrees(np.angle(weights)).tolist(), "delay_samples": [0] * 8}})
        return weights

    def measure(self, azimuth_deg, seconds=1, amplitude=0.1, *, blank_samples=56, remove_static=False):
        """Steer both paths and return one power profile per complete window.

        Zero the first ``blank_samples`` receiver samples before matching.
        Set ``remove_static`` to subtract the dwell mean from each complex
        channel. This suppresses both fixed leakage and stationary targets.
        """
        if not self.calibrated:
            raise RuntimeError("Calibrate before scanning")
        if not 0 < seconds <= 10 or not 0 < amplitude <= 1:
            raise ValueError("Expected 0 < seconds <= 10 and 0 < amplitude <= 1")
        if type(blank_samples) is not int or not 0 <= blank_samples < 256:
            raise ValueError("Blank between 0 and 255 samples")
        weights = self.steer(azimuth_deg)
        try:
            self.pool.start_transmission(amplitude=amplitude)
            windows = complete_windows(self._capture(seconds))
        finally:
            self.pool.stop_transmission()
        if not len(windows):
            raise RuntimeError("No complete eight-sensor windows. Check clock synchronization and pulse period.")
        # Discard switching transient and local leakage before correlating.
        windows[:, :, :blank_samples] = 0
        if remove_static:
            if len(windows) < 2:
                raise RuntimeError("Removing static echoes requires at least two complete windows")
            windows -= windows.mean(axis=0)
        beam = (np.fft.fft(windows, NFFT) * self.correction * weights[:, None]).sum(axis=1)
        return abs(np.fft.ifft(beam * self.matched)[:, :256]) ** 2

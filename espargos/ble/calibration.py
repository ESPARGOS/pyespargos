"""Reference acquisition and validity for narrowband BLE phase measurements."""

from contextlib import ExitStack
from time import monotonic
import threading
import re
import numpy as np

from .packet import CLOCK_HZ, CLOCK_PERIOD, channel_frequency
from .iq import align_packet_iq, channel_response
from espargos.calibration import CalibrationGroup, CalibrationState, Sensor, SensorCorrection
from espargos.sensor_calibration import compute_reference_path_delays
from espargos.ble import control as ble_control

_STATES = {}


def state_of(host, sensor_index, packet):
    """The calibration state of one sensor's BLE capture.

    Binds the channel, PHY, both hardware epochs and the receiver settings
    reported in the packet header, so a retune, relock or reboot never matches
    an earlier reference.
    """
    key = host, sensor_index, packet.channel, getattr(packet, "capture_phy", packet.phy), packet.clock_epoch, packet.receiver_epoch, packet.generation, packet.settings
    state = _STATES.get(key)
    if state is None:
        if len(_STATES) > 4096:
            _STATES.clear()
        state = _STATES[key] = CalibrationState(
            Sensor(host, sensor_index), "ble", channel_frequency(packet.channel), 2e6 if key[3] == 1 else 1e6, packet.clock_epoch, packet.receiver_epoch, (("generation", packet.generation), ("settings", packet.settings))
        )
    return state


class DenseResponse:
    """Array-shaped view of one calibration group for sample-domain correction."""

    def __init__(self, shape, positions):
        self.sensor_shape = tuple(shape)
        self._positions = tuple(positions)
        self.clock_offsets = {}

    @classmethod
    def of(cls, group, hosts, revisions):
        from .receiver import BLECalibrationError

        if any(c.state.sensor not in group.sample_clock_offsets_s for c in group.corrections):
            raise BLECalibrationError("BLE sample clocks have no common reference. Calibrate the participating sensors together.")
        index = {host: i for i, host in enumerate(hosts)}
        positions = []
        for correction in group.corrections:
            sensor = correction.state.sensor
            b = index[sensor.host]
            positions.append(((b, *revisions[b].sensor_index_to_row_col(sensor.index)), correction))
        model = cls((len(hosts), 2, 4), positions)
        model.clock_offsets = {(index[sensor.host], sensor.index): seconds * CLOCK_HZ for sensor, seconds in group.sample_clock_offsets_s.items() if sensor.host in index}
        return model

    def phase_time_correction(self, frequencies):
        """Correction of shape ``sensor_shape + (frequencies,)``, NaN where the group has no sensor."""
        frequencies = np.asarray(frequencies, dtype=np.float64)
        result = np.full((*self.sensor_shape, len(frequencies)), np.nan + 1j * np.nan, np.complex64)
        for position, correction in self._positions:
            result[position] = correction.response(frequencies)
        return result


def calibrate(receiver, clock, selection, samples, timeout, reference_address):
    """Measure the selected sensors of one clock group on the same reference advertisements.

    ``selection`` maps board indices to sensor indices. The result is one group.
    """
    from espargos.calibration import selected_receivers
    from espargos.hardware.controller_reference import MANUAL, prepare_packet_reference, reference_policy, select_reference_mode
    from .receiver import BLECalibrationError

    if not isinstance(samples, int) or samples < 2 or not np.isfinite(timeout) or timeout <= 0:
        raise ValueError("Calibration requires at least two samples and a positive timeout")
    indices = sorted(selection)
    boards = {b: receiver.boards[b] for b in indices}
    with receiver._control_lock, ExitStack() as restore:
        configs = {b: ble_control.get_config(board) for b, board in boards.items()}
        if any(config["phy"] not in ("LE1M", "LE2M") for config in configs.values()):
            raise BLECalibrationError("BLE phase calibration requires LE1M or LE2M")
        tuning = {(config["channel"], config["phy"]) for config in configs.values()}
        if len(tuning) != 1:
            raise BLECalibrationError(f"BLE calibration needs one channel and PHY within a clock group, the selected boards use {sorted(tuning)}")
        channel, phy = tuning.pop()
        expected = np.zeros(receiver.shape, bool)
        for b in indices:
            expected[b] = selected_receivers(receiver, b, selection[b])
        anchor = tuple(np.argwhere(expected)[0])
        controller = receiver._owner.master_for(clock) if reference_address is None else None
        # With the manual policy the generator is switched on for the measurement. Otherwise a board
        # that measures only its own sensors starts it by selecting the reference input.
        if controller is not None and (any(board is not controller for board in boards.values()) or reference_policy(controller, "ble") == MANUAL):
            if phy != "LE1M":
                raise BLECalibrationError("The controller reference transmitter uses LE1M")
            reference_address = prepare_packet_reference(restore, controller, "ble", channel)
        if reference_address is None:
            config = configs[indices[0]]
            if config["reference_source"] not in (0, 1):  # Only internal and master controllers generate REF.
                raise BLECalibrationError("Specify reference_address for an external BLE reference transmitter")
            reference_address = config.get("reference_address")
        if not isinstance(reference_address, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", reference_address):
            raise ValueError("A BLE reference advertiser address is required (xx:xx:xx:xx:xx:xx)")
        reference_address = reference_address.lower()
        for b, board in boards.items():
            config = configs[b]
            if phy == "LE1M" and config["reference_source"] in (0, 1) and config["reference_mode"]:
                # Selecting REF starts the local generator and can switch the
                # controller radio. Return it to the caller's role after capture.
                select_reference_mode(restore, board, "ble")
        ready = threading.Event()
        lock = threading.Lock()
        epochs, responses = {}, []
        clock_samples = {}
        phase_sum = np.zeros(receiver.shape, complex)
        counts = np.zeros(receiver.shape, int)
        generations = {}

        def collect(cluster):
            if ready.is_set() or not cluster.is_calibration:
                return
            # REF routing does not identify the source. Antenna leakage still
            # delivers valid packets from unrelated nearby BLE transmitters.
            packet = cluster.packet
            if not packet.is_advertisement or packet.advertiser != reference_address:
                return
            measured = np.zeros(receiver.shape, bool)
            for b in cluster.boards:
                measured[b] = b in generations and cluster._contexts[b][1] == generations[b]
            iq = align_packet_iq(cluster)
            phase = iq.phase()
            valid = phase.valid & expected & measured
            if not valid[anchor]:
                return
            context = {}
            origins = {}
            for b in indices:
                for a in range(8):
                    p = cluster.get_packet(b, a)
                    pos = cluster.get_sensor_position(b, a)
                    if p is None or p.sample_ticks is None:
                        valid[pos] = False
                    elif valid[pos]:
                        context[b, a] = p.clock_epoch, p.receiver_epoch
                        origins[pos] = p.sample_ticks + iq.delays[pos] * CLOCK_HZ / iq.sample_rate
            if anchor not in origins:
                return
            with lock:
                if ready.is_set():
                    return
                if any(key in epochs and epochs[key] != epoch for key, epoch in context.items()):
                    counts.fill(0)
                    phase_sum.fill(0)
                    responses.clear()
                    clock_samples.clear()
                    epochs.clear()
                if not np.any(valid & (counts < samples)):
                    return
                epochs.update(context)
                for pos, ticks in origins.items():
                    clock_samples.setdefault(pos, []).append(ticks - origins[anchor])
                vector = phase.relative_phasors
                phase_sum[valid] += vector[valid] * vector[anchor].conj()
                counts[valid] += 1
                responses.append(channel_response(iq))
                if np.all(counts[expected] >= samples):
                    ready.set()

        handle = receiver.measurements.subscribe(collect)
        probes, restored = {}, {}
        try:
            with receiver._state_lock:
                for b, board in boards.items():
                    config = configs[b]
                    # Expert words can select a different analog signal path.
                    # Measure it with those same words on the reference input.
                    gain_mode = "expert" if config["gain_mode"] == "expert" else "manual"
                    probe = {"rf_switch": 1, "gain_mode": gain_mode}
                    if gain_mode == "manual" and config["reference_source"] in (1, 2):
                        # A cabled master drives the splitter well above typical antenna levels.
                        probe["rx_gain"] = 24
                    probes[b] = probe
                    receiver._invalidate_board(b)
                    generations[b] = ble_control.set_config(board, probe)["generation"]
                    receiver._generations[b] = generations[b]
                receiver._epochs = {k: v for k, v in receiver._epochs.items() if k[0] not in boards}
            deadline = monotonic() + timeout
            while not ready.is_set() and (remaining := deadline - monotonic()) > 0:
                if receiver.processing:
                    ready.wait(remaining)
                else:
                    receiver._owner.run(timeout=min(remaining, 0.05))
            if not ready.is_set():
                with lock:
                    observed = {board.host: counts[b].tolist() for b, board in boards.items()}
                raise BLECalibrationError(
                    f"Insufficient BLE reference measurements (usable packets by board and row: {observed}, need {samples} per antenna). " "Check reference generation and routing, or supply reference_address for an external generator"
                )
            with lock:
                mean = phase_sum[expected] / counts[expected]
                if np.min(abs(mean)) < 0.85:
                    raise BLECalibrationError("BLE reference phase is unstable. Check the reference path and receiver gain")
                timing, phases = fit_reference_response(responses, expected)
        finally:
            handle.close()
            with receiver._state_lock:
                for b, probe in probes.items():
                    receiver._invalidate_board(b)
                    restored[b] = ble_control.set_config(boards[b], {key: configs[b][key] for key in probe})
                    receiver._generations[b] = restored[b]["generation"]
                receiver._epochs = {k: v for k, v in receiver._epochs.items() if k[0] not in boards}
        if any((state["channel"], state["phy"]) != (channel, phy) for state in restored.values()):
            raise BLECalibrationError("BLE receiver tuning changed during calibration")
        restore.close()
        # Returning the controller radio to its role can advance a board's configuration counter once more.
        for b, board in boards.items():
            restored[b] = ble_control.get_config(board)
            receiver._generations[b] = restored[b]["generation"]
        frequency = channel_frequency(channel)
        cables = receiver._owner.reference_cables
        paths = compute_reference_path_delays(receiver.boards, cables["cable_lengths"], cables["cable_velocity_factors"])
        corrections, removed, offsets = [], {}, {}
        for b, a in sorted(epochs):
            board = boards[b]
            position = (b, *board.revision.sensor_index_to_row_col(a))
            if not expected[position]:
                continue
            settings = ble_control.packet_settings(restored[b])
            word = settings[a] if isinstance(settings, tuple) else settings
            state = CalibrationState(Sensor(board.host, a), "ble", frequency, 1e6 if phy == "LE1M" else 2e6, epochs[b, a][0], epochs[b, a][1], (("generation", restored[b]["generation"]), ("settings", word)))
            path = float(paths[position])
            # The dense model removes exp(j*(phase - 2π(f - f0)τ + 2π·f·path)); express it as phase and delay at f0.
            corrections.append(SensorCorrection(state, float(-phases[position] - 2 * np.pi * frequency * path), float(path - timing[position])))
            removed[state.sensor] = path
            values = clock_samples.get(position, ())
            if len(values) >= 2:
                # The ring may wrap between two observations or between antennas.
                delta = (np.asarray(values) - values[0] + CLOCK_PERIOD / 2) % CLOCK_PERIOD - CLOCK_PERIOD / 2
                offsets[state.sensor] = float((values[0] + np.median(delta)) % CLOCK_PERIOD) / CLOCK_HZ
        return CalibrationGroup(tuple(corrections), clock_group=clock, method="ble-reference", reference_path_s=removed, sample_clock_offsets_s=offsets)


def fit_reference_response(responses, expected=None):
    """Fit the residual REF phase and slope after packet timing alignment.

    The sample clock aligns capture origins. This fit measures the remaining
    phase and delay of the analog paths within the selected BLE channel.
    """
    offsets = responses[0].offsets_hz
    shape = responses[0].response.shape[:-1]
    expected = np.ones(shape, bool) if expected is None else expected
    anchor_pos = tuple(np.argwhere(expected)[0])
    timing, phases = np.full(shape, np.nan), np.full(shape, np.nan)
    for position in np.ndindex(shape):
        if not expected[position]:
            continue
        values, weights = [], []
        usable_packets = 0
        for response in responses:
            if not np.array_equal(response.offsets_hz, offsets):
                raise ValueError("Reference frequency grids must agree")
            # Remove the packet gauge even if its reference antenna changed.
            anchor = response.response[anchor_pos]
            h = np.divide(response.response[position], anchor, out=np.full(anchor.shape, np.nan + 1j * np.nan), where=np.isfinite(anchor) & (abs(anchor) > 0))
            weight = response.coherence[position] * response.coherence[anchor_pos]
            valid = np.isfinite(h) & (abs(h) > 0) & (weight > 0.8)
            usable_packets += bool(np.any(valid))
            values.append(np.divide(h, abs(h), out=np.zeros_like(h), where=valid))
            weights.append(np.where(valid, weight, 0))
        weight = np.sum(weights, axis=0)
        mean = np.sum(np.asarray(values) * weights, axis=0)
        valid = (weight > usable_packets * 0.5) & (abs(mean) > weight * 0.8)
        if np.count_nonzero(valid) < 4:
            raise ValueError("Insufficient coherent BLE reference bandwidth")
        f, w = offsets[valid], weight[valid]
        phase = np.unwrap(np.angle(mean[valid]))
        center = np.average(f, weights=w)
        slope = np.sum(w * (f - center) * (phase - np.average(phase, weights=w))) / np.sum(w * (f - center) ** 2)
        timing[position] = -slope / (2 * np.pi)
        phases[position] = np.angle(np.sum(mean[valid] * np.exp(-1j * slope * f)))
    return timing, phases

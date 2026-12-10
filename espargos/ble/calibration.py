"""Reference acquisition and validity for narrowband BLE phase measurements."""

from contextlib import ExitStack
from time import monotonic
import threading
import re
import numpy as np

from .packet import channel_frequency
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

    @classmethod
    def of(cls, group, hosts, revisions):
        index = {host: i for i, host in enumerate(hosts)}
        positions = []
        for correction in group.corrections:
            sensor = correction.state.sensor
            b = index[sensor.host]
            positions.append(((b, *revisions[b].sensor_index_to_row_col(sensor.index)), correction))
        return cls((len(hosts), 2, 4), positions)

    def phase_time_correction(self, frequencies):
        """Correction of shape ``sensor_shape + (frequencies,)``, NaN where the group has no sensor."""
        frequencies = np.asarray(frequencies, dtype=np.float64)
        result = np.full((*self.sensor_shape, len(frequencies)), np.nan + 1j * np.nan, np.complex64)
        for position, correction in self._positions:
            result[position] = correction.response(frequencies)
        return result


def calibrate(receiver, board_index, samples, timeout, reference_address, sensors):
    from espargos.calibration import selected_receivers
    from .receiver import BLECalibrationError

    if not isinstance(samples, int) or samples < 2 or not np.isfinite(timeout) or timeout <= 0:
        raise ValueError("Calibration requires at least two samples and a positive timeout")
    board = receiver.boards[board_index]
    with receiver._control_lock, ExitStack() as restore:
        config = ble_control.get_config(board)
        if config["phy"] not in ("LE1M", "LE2M"):
            raise BLECalibrationError("BLE phase calibration requires LE1M or LE2M")
        expected = selected_receivers(receiver, board_index, sensors)
        anchor = tuple(np.argwhere(expected)[0])
        controller = receiver._owner.master_for(receiver._owner._clock_by_host[board.host]) if reference_address is None else None
        if controller is not None and controller is not board:
            from espargos.hardware.controller_reference import prepare_packet_reference

            if config["phy"] != "LE1M":
                raise BLECalibrationError("The controller reference transmitter uses LE1M")
            reference_address = prepare_packet_reference(restore, controller, "ble", config["channel"])
        if reference_address is None:
            if config["reference_source"] not in (0, 1):  # Only internal and master controllers generate REF.
                raise BLECalibrationError("Specify reference_address for an external BLE reference transmitter")
            reference_address = config.get("reference_address")
        if not isinstance(reference_address, str) or not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", reference_address):
            raise ValueError("A BLE reference advertiser address is required (xx:xx:xx:xx:xx:xx)")
        reference_address = reference_address.lower()
        if config["phy"] == "LE1M" and config["reference_source"] in (0, 1) and config["reference_mode"]:
            # Selecting REF starts the local generator and can switch the
            # controller radio. Return it to the caller's role after capture.
            from espargos.hardware.controller_reference import select_reference_mode

            select_reference_mode(restore, board, "ble")
        ready = threading.Event()
        lock = threading.Lock()
        epochs, responses = {}, []
        phase_sum = np.zeros(receiver.shape[1:], complex)
        counts = np.zeros(receiver.shape[1:], int)
        generation = None

        def collect(cluster):
            if ready.is_set() or cluster.board_index != board_index or not cluster.is_calibration or cluster.packet.generation != generation:
                return
            # REF routing does not identify the source. Antenna leakage still
            # delivers valid packets from unrelated nearby BLE transmitters.
            packet = cluster.packet
            if not packet.is_advertisement or packet.advertiser != reference_address:
                return
            iq = align_packet_iq(cluster)
            phase = iq.phase()
            valid = phase.valid[board_index] & expected
            if not valid[anchor]:
                return
            context = {a: (p.clock_epoch, p.receiver_epoch) for a in range(8) if expected[board.revision.sensor_index_to_row_col(a)] and (p := cluster.get_packet(board_index, a)) is not None}
            with lock:
                if ready.is_set():
                    return
                if any(a in epochs and epochs[a] != epoch for a, epoch in context.items()):
                    counts.fill(0)
                    phase_sum.fill(0)
                    responses.clear()
                    epochs.clear()
                if not np.any(valid & (counts < samples)):
                    return
                epochs.update(context)
                vector = phase.relative_phasors[board_index]
                phase_sum[valid] += vector[valid] * vector[anchor].conj()
                counts[valid] += 1
                responses.append(channel_response(iq))
                if np.all(counts[expected] >= samples):
                    ready.set()

        # Expert words can select a different analog signal path.
        # Measure it with those same words on the reference input.
        gain_mode = "expert" if config["gain_mode"] == "expert" else "manual"
        probe = {"rf_switch": 1, "gain_mode": gain_mode}
        if gain_mode == "manual" and config["reference_source"] in (1, 2):
            # A cabled master drives the splitter well above typical antenna levels.
            probe["rx_gain"] = 24
        handle = receiver.measurements.subscribe(collect)
        try:
            with receiver._state_lock:
                receiver._invalidate_board(board_index)
                state = ble_control.set_config(board, probe)
                generation = state["generation"]
                receiver._generations[board_index] = generation
                receiver._epochs = {k: v for k, v in receiver._epochs.items() if k[0] != board_index}
            deadline = monotonic() + timeout
            while not ready.is_set() and (remaining := deadline - monotonic()) > 0:
                if receiver.processing:
                    ready.wait(remaining)
                else:
                    receiver._owner.run(timeout=min(remaining, 0.05))
            if not ready.is_set():
                with lock:
                    observed = counts.tolist()
                raise BLECalibrationError(f"Insufficient BLE reference measurements on {board.host} " f"(usable packets by row: {observed}, need {samples} per antenna). " "Check reference generation and routing")
            with lock:
                mean = phase_sum[expected] / counts[expected]
                if np.min(abs(mean)) < 0.85:
                    raise BLECalibrationError(f"BLE reference phase is unstable on {board.host}. Check the reference path and receiver gain")
                timing, phases = fit_reference_response(responses, board_index, expected)
        finally:
            handle.close()
            with receiver._state_lock:
                receiver._invalidate_board(board_index)
                restored = ble_control.set_config(board, {key: config[key] for key in probe})
                receiver._generations[board_index] = restored["generation"]
                receiver._epochs = {k: v for k, v in receiver._epochs.items() if k[0] != board_index}
        if (restored["channel"], restored["phy"]) != (state["channel"], state["phy"]):
            raise BLECalibrationError("BLE receiver tuning changed during calibration")
        restore.close()
        settings = ble_control.packet_settings(restored)
        frequency = channel_frequency(config["channel"])
        paths = compute_reference_path_delays(receiver.boards)
        clock = receiver._owner._clock_by_host[board.host]
        corrections, removed = [], {}
        for a in sorted(epochs):
            position = (board_index, *board.revision.sensor_index_to_row_col(a))
            if not expected[position[1:]]:
                continue
            word = settings[a] if isinstance(settings, tuple) else settings
            state = CalibrationState(Sensor(board.host, a), "ble", frequency, 1e6 if config["phy"] == "LE1M" else 2e6, epochs[a][0], epochs[a][1], (("generation", restored["generation"]), ("settings", word)))
            path = float(paths[position])
            # The dense model removes exp(j*(phase - 2π(f - f0)τ + 2π·f·path)); express it as phase and delay at f0.
            corrections.append(SensorCorrection(state, float(-phases[position] - 2 * np.pi * frequency * path), float(path - timing[position])))
            removed[state.sensor] = path
        return CalibrationGroup(tuple(corrections), clock_group=clock, method="ble-reference", reference_path_s=removed)


def fit_reference_response(responses, board_index, expected=None):
    """Fit the residual REF phase and slope after packet timing alignment.

    Like WiFi calibration, remove the timing slope before estimating constant
    phase. Unlike WiFi, BLE event timestamps are not FFT/sample-origin timestamps
    and cannot anchor timing. This model therefore describes only the residual
    aligned response within this BLE channel, not a reusable wideband delay.
    """
    offsets = responses[0].offsets_hz
    shape = responses[0].response.shape[:-1]
    expected = np.ones(shape[1:], bool) if expected is None else expected
    anchor_pos = board_index, *np.argwhere(expected)[0]
    timing, phases = np.full(shape, np.nan), np.full(shape, np.nan)
    for position in np.ndindex(shape):
        if position[0] != board_index or not expected[position[1:]]:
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

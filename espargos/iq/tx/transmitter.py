"""IQ transmission, aperture steering and waveform sources, independent of Qt."""

__all__ = ["IQTransmitter"]

import concurrent.futures
from contextlib import contextmanager
import secrets
import struct
import zlib

import numpy as np

from .sources import Stream
from espargos.hardware.control_legacy import iq_tx_settings
from espargos.calibration import Sensor
from .protocol import Uplink
from .control import TXStatus, _SensorTXError, _rpc, _waveform
from .waveforms import IQSamples
from .signals import TXSignal, TXSignals
from espargos.iq import control as iq_control


def _sensor_layout(owner, boards):
    """Sensor positions by board and antenna ID, from every aperture of the pool.

    Returns positions in each sensor's own aperture (boards, 8, 2), the index
    of that aperture (boards, 8, -1 for none) and world positions
    (boards, 8, 3). Unknown entries are NaN. Positions are None when the
    pool has no layout at all.
    """
    geometries = [a.geometry for a in owner.apertures.values()] or [owner.geometry]
    geometries = [g for g in geometries if g is not None and g.indices is not None]
    if not geometries:
        return None, None, None
    positions = np.full((len(boards), 8, 2), np.nan)
    world = np.full((len(boards), 8, 3), np.nan)
    ids = np.full((len(boards), 8), -1)
    for index, geometry in enumerate(geometries):
        local = geometry.positions(boards)
        present = np.isfinite(local).all(axis=-1)
        positions[present] = local[present]
        ids[present] = index
        if geometry.pose is not None:
            world[present] = geometry.sensor_world_positions(boards)[present]
    return positions, ids, world


class IQTransmitter:
    """Serialized TX operations on each board. Independent boards run in parallel.

    Obtain it through ``pool.iq_tx``. It uses the pool's connections and IQ
    receiver. Closing it mutes TX without closing those connections.
    """

    def __init__(self, owner):
        self.closed = False
        self.owner = owner
        self.geometry = owner.geometry if len(owner.apertures) <= 1 else None
        self.boards = []
        self.receiver = self.capture = None
        self.uploaded = {}
        self._stream = None
        self._steering_runs = {}
        self._steering_uplink = None
        self._stream_scene = {}
        self.signals = TXSignals(self)
        self.workers = concurrent.futures.ThreadPoolExecutor(max_workers=len(owner.hosts))
        try:
            self.boards = list(owner.boards)
            self.positions, self.aperture_ids, self.world_positions = _sensor_layout(owner, self.boards)
            self.capture = TXStatus(self.boards)
            self.uplink = Uplink(self.boards)
            self.receiver = owner.iq_rx
            self.authorization = self.authorized()
            self._parallel(lambda i, b: _rpc(b, "iq/tx", {"muted": True}) if self.authorization[i] else None)
            self.states = self.read()
        except Exception as error:
            try:
                self.close()
            except Exception as cleanup_error:
                error.add_note(str(cleanup_error))
            raise

    # The pool treats every endpoint alike: this one has no received data to process.
    def _run(self, timeout=0):
        return 0

    def _close(self):
        self.close()

    def modes_changed(self, board_index, before, after) -> None:
        pass

    def _sensor_modes_read(self, sensor_mode, tables):
        self.read()

    def _parallel(self, fn, boards=None):
        futures = []
        try:
            for i, board in enumerate(self.boards):
                if boards is None or board in boards:
                    futures.append(self.workers.submit(fn, i, board))
            return [future.result() for future in futures]
        finally:
            # Even on interruption, finish outstanding writes before sending cancellation.
            concurrent.futures.wait(futures)

    def read(self) -> list[dict]:
        self.states = self._parallel(lambda i, b: _rpc(b, "iq/tx"))
        self.sensor_modes = self._parallel(lambda i, b: b.sensor_modes())
        if self._steering_uplink is not None:
            self._steering_uplink.refresh(self.boards, self.states)
        return self.states

    def steer(self, changes, *, at_sample=None):
        """Stream new directions for selected beams, optionally at a shared DAC sample.

        changes maps TXSignal objects to a beamformer or Weights. Without a timestamp
        each sensor applies the update at its earliest available bank boundary.
        Call wait() on the returned receipt when confirmation is needed.

        :rtype: espargos.iq.tx.schedule.SteeringUpdate
        """
        from .schedule import SteeringUplink

        with self.owner._lock:
            if self.closed or self.signals._editing:
                raise RuntimeError("Finish preparing the transmitter before steering")
            if self._steering_uplink is None:
                self._steering_uplink = SteeringUplink()
            return self._steering_uplink.send(self, changes, at_sample)

    def prepare_steering(self, steps):
        """Upload (dwell_samples, {signal: steering}) rows to the participating sensors.

        :rtype: espargos.iq.tx.schedule.SteeringProgram
        """
        from .schedule import SteeringProgram

        with self.owner._lock:
            return SteeringProgram(self, steps)

    @property
    def stream(self) -> TXSignal | None:
        """The configured live beam, or None when only cyclic beams are configured."""
        return self.signals._stream_beam

    def configure_stream(self, source, *, amplitude=0.1, sensors=None, steering=None) -> TXSignal | None:
        """Prepare the separate live input. Pass None to remove it."""
        if source is not None and not isinstance(source, Stream):
            raise TypeError("Choose a Stream source or None")
        with self.owner._lock:
            live = self.stream
            if source is None:
                if live is not None:
                    live.remove()
                return None
            if live is None:
                return self.signals._add(source, amplitude, sensors, steering)
            live.update(waveform=source, amplitude=amplitude, sensors=sensors, steering=steering)
            return live

    def open_stream(self, *, signal):
        """Open the live source of a prepared signal.

        :rtype: espargos.iq.tx.stream.IQTxStream
        """
        with self.owner._lock:
            if signal is not self.stream or signal is None:
                raise ValueError("Select a beam with a Stream source on this transmitter")
            source = signal.waveform
            return self._open_writer(
                signal=signal,
                scene=self._stream_scene,
                mode=source.mode,
                sample_rate_hz=source.sample_rate_hz,
                modulation=source.modulation,
                packet_gap_us=source.packet_gap_us,
                amplitude=signal.amplitude,
                steering=signal.steering,
                sensors=signal.sensors,
            )

    def _open_writer(self, *, signal=None, **settings):
        from .stream import IQTxStream

        if self.closed or self.signals._editing:
            raise RuntimeError("Finish preparing the transmitter before opening a stream")
        if self._stream is not None and not self._stream.closed:
            raise RuntimeError("Close the current stream before opening another")
        sensors = settings["sensors"]
        if len({a.host for a in sensors}) > 1:
            self.owner.master_for(self.owner._selected_clock(sensors))
        self._stream = IQTxStream(self, **settings)
        self._stream.signal = signal
        return self._stream

    def open_configured_stream(self):
        """Open the prepared Stream beam using the controllers' live modulation settings.

        :rtype: espargos.iq.tx.stream.IQTxStream
        """
        from espargos.steering import Weights
        from .sources import SingleCarrier, GFSK

        with self.owner._lock:
            profiles = [_rpc(board, "iq/tx/stream") for board in self.boards]
            self.read()
            first = next((p for p in profiles if p.get("beam", {}).get("antennas")), None)
            if first is None:
                raise ValueError("No sensors are configured for streaming. Turn TX Streaming on in IQ Transmission and prepare the live stream beam.")
            sensors, values, scene = [], {}, {}
            for bi, (board, profile) in enumerate(zip(self.boards, profiles)):
                beam = profile.get("beam", {})
                if not beam.get("antennas"):
                    continue
                if any(profile.get(k) != first.get(k) for k in ("mode", "sample_rate_hz", "table_hex")):
                    raise ValueError("Select matching stream modulation settings on every controller")
                if not beam.get("ready"):
                    raise ValueError(f"{board.host}: the Stream beam is configured but is not ready. Check its preparation status on IQ Transmission, then retry.")
                ids = beam["antennas"]
                if len(set(ids)) != len(ids) or any(not isinstance(a, int) or not 0 <= a < 8 for a in ids):
                    raise ValueError("Invalid prepared stream antenna selection")
                for key in ("real", "imag", "boot_id", "crc32", "samples"):
                    if len(beam.get(key, [])) != 8:
                        raise ValueError("Incomplete prepared stream beam")
                for a in ids:
                    state = self.states[bi]["sensors"][a]
                    if any(state.get(k) != beam[k][a] for k in ("boot_id", "crc32", "samples")):
                        raise ValueError(f"{board.host}/{a}: the prepared waveform or sensor boot ID changed. Prepare the live stream beam again and retry.")
                    antenna = Sensor(board.host, a)
                    sensors.append(antenna)
                    scene[antenna] = (beam["boot_id"][a], beam["crc32"][a])
                    values[antenna] = complex(beam["real"][a], beam["imag"][a])
            modulation = {"single_carrier": SingleCarrier, "gfsk": GFSK}[first["mode"]].from_payload(bytes.fromhex(first["table_hex"])) if first["mode"] != "cs8" else None
            peak = max(abs(value) for value in values.values())
            stream = self._open_writer(
                scene=scene,
                mode=first["mode"],
                sample_rate_hz=first["sample_rate_hz"],
                modulation=modulation,
                # The controller stores effective weights. Use their peak as
                # the gain budget when a new direction replaces those weights.
                amplitude=min(1.0, peak),
                sensors=sensors,
                steering=Weights({a: v / peak if peak else 0 for a, v in values.items()}),
                **({"packet_gap_us": first.get("ui", {}).get("gfsk_gap", 20000)} if first["mode"] == "gfsk" else {}),
            )
            return stream

    def authorized(self):
        return self._parallel(lambda i, b: _rpc(b, "config/transmit-authorization")["authorized"])

    def reconnect(self) -> list[dict]:
        """Recover lost streams and device state, always leaving TX muted."""
        self.authorization = self.authorized()
        self.mute(True)
        with self.capture.changed:
            self.capture.status = {b: [None] * 8 for b in self.boards}

        self._steering_uplink = None
        self.owner.reconnect()
        self.uploaded.clear()
        return self.read()

    def mute(self, muted) -> None:
        stream_error = None
        if muted and self._stream is not None and not self._stream.closed:
            try:
                self._stream.close()
            except Exception as error:
                stream_error = error
        if not muted:
            self.read()
            self.signals._check_beam_calibration()
        try:

            def apply(i, b):
                # Authorization can change in the web interface at any time. The
                # value read at connection time must never keep a mute from a board.
                known = getattr(self, "authorization", None)
                if known is not None and not known[i]:
                    known[i] = bool(_rpc(b, "config/transmit-authorization")["authorized"])
                    if not known[i]:
                        if muted:
                            return
                        raise PermissionError(f"{b.host}: enable transmit authorization in controller Settings")
                settings = _rpc(b, "iq/tx", {"muted": muted})
                if self.capture is None:
                    return
                targets = {a: 0 if muted else sensor["amplitude"] for a, sensor in enumerate(settings["sensors"]) if muted or sensor.get("enabled")}

                def applied(state):
                    for a, amplitude in targets.items():
                        sensor = state["sensors"][a]
                        if not sensor.get("enabled"):
                            if muted:
                                continue
                            return False
                        if abs(sensor["applied_amplitude"] - amplitude) > 1e-7:
                            return False
                    return True

                # Unmuting a long waveform can take time to render. Wait for
                # the sensors before starting an upload on the same UART.
                if not applied(settings):
                    self.capture.wait(b, applied, 10)

            self._parallel(apply)
            if stream_error is not None:
                raise stream_error
        except Exception:
            if not muted:
                self._parallel(lambda i, b: _rpc(b, "iq/tx", {"muted": True}))
            raise

    def settings(self, payload) -> list[dict]:
        if self._stream is not None and not self._stream.closed:
            raise RuntimeError("Close the stream before changing TX settings")
        if "sample_rate_hz" in payload:
            updates = {board: iq_tx_settings(board.api_version, status, payload) for board, status in zip(self.boards, self.states)}
            self._parallel(lambda i, b: _rpc(b, "iq/tx", updates[b]), boards={b for b, settings in updates.items() if settings})
        else:
            self._parallel(lambda i, b: _rpc(b, "iq/tx", payload))
        return self.read()

    def modes(self, modes) -> list[dict]:
        """Mute every board and switch its sensors to the given modes, one list of eight per board."""
        if self._stream is not None and not self._stream.closed:
            raise RuntimeError("Close the stream before changing sensor modes")

        def apply(i, b):
            _rpc(b, "iq/tx", {"muted": True})
            b.set_sensor_modes(dict(enumerate(modes[i])))

        self._parallel(apply)
        return self.read()

    def _upload(self, board_index, slot, words, sensors):
        samples = len(words)
        crc = zlib.crc32(words.tobytes())
        board = self.boards[board_index]
        boots = tuple(self.states[board_index]["sensors"][a]["boot_id"] for a in sensors)
        signatures = {(board_index, a, slot): (crc, samples, boot) for a, boot in zip(sensors, boots)}
        if all(self.uploaded.get(key) == value for key, value in signatures.items()):
            return crc
        for attempt in range(2):
            generation = secrets.randbits(32) or 1
            try:
                for offset in range(0, samples, 1000):
                    part = words[offset : offset + 1000]
                    header = struct.pack("<IBBBB7I", 0x31585449, 3, 7, sum(1 << a for a in sensors), slot, generation, offset, samples, crc, len(part), 0xFFFFFFFF, 0xFFFFFFFF)
                    board.api.upload(header.ljust(68, b"\0") + part.tobytes())
                # A lost final chunk leaves the old generation in status.
                # Retry promptly, keeping the full timeout for the last attempt.
                self._wait_generation(board, generation, sensors, timeout=10 if attempt else 1)
                break
            except (ConnectionError, TimeoutError, _SensorTXError) as error:
                # Restart an interrupted transfer once. A missing UART chunk
                # reports INVALID_STATE; live replay uses its own copy.
                if attempt or isinstance(error, _SensorTXError) and error.code != 0x103:
                    raise
        self.uploaded.update(signatures)
        return crc

    def _wait_generation(self, board, generation, sensors, timeout=10):
        def done(state):
            for a in sensors:
                sensor = state["sensors"][a]
                if sensor["generation"] == generation and sensor["error"]:
                    raise _SensorTXError(board, a, sensor["error"])
            return all(state["sensors"][a]["generation"] == generation for a in sensors)

        return self.capture.wait(board, done, timeout)

    @contextmanager
    def _edit_replay(self, board, sensors, modes, resize):
        if not resize:
            yield
            return

        # Resizing requires the replay engine to release both sample banks.
        # The applied RX role acknowledges this even when no IQ is delivered.
        try:
            _rpc(board, "iq/tx", {"muted": True})
            board.set_sensor_modes(dict.fromkeys(sensors, "iq_rx"), timeout=None)
            self.capture.wait(board, lambda s: all(s["sensors"][a]["applied_mode"] == "iq_rx" and not s["sensors"][a]["enabled"] for a in sensors), 10)
            yield
        finally:
            board.set_sensor_modes({a: modes[a] for a in sensors}, timeout=None)
            self.capture.wait(board, lambda s: all(s["sensors"][a]["applied_mode"] == "iq_tx" for a in sensors), 10)

    @property
    def samples(self):
        """Shared replay length in complex samples at the configured transmit rate."""
        return self.signals._samples

    @samples.setter
    def samples(self, value):
        with self.update(samples=value):
            pass

    def update(self, *, samples=None, start_sample=None):
        """Batch signal edits, optionally scheduling them on a replay boundary.

        Without a boundary, edits apply as soon as each sensor is ready. A
        scheduled update requires synchronized running TX and an unchanged
        replay length. Failed hardware updates mute transmission.
        """
        return self.signals.update(samples=samples, start_sample=start_sample)

    def _apply_signals(self, plans, start_sample):
        samples = self.samples
        if start_sample is not None:
            scheduled = [Sensor(self.boards[i].host, a) for i, groups in enumerate(plans) for sensors, _ in groups for a in sensors]
            if scheduled:
                self.owner.master_for(self.owner._selected_clock(scheduled))
            self.read()
        resize_groups = set()
        for i, groups in enumerate(plans):
            sensor_states = self.states[i]["sensors"]
            for sensors, _ in groups:
                if any(not sensor_states[a]["enabled"] or sensor_states[a]["samples"] != samples for a in sensors):
                    resize_groups.add((i, tuple(sensors)))
        if resize_groups:
            if start_sample is not None:
                raise ValueError("Scheduled updates require running TX with unchanged replay length")
            # Resizing restarts these sensors. Invalidate all affected corrections
            # together before the controller workers start changing modes.
            # A different replay origin leaves physical switch delays unchanged.
            affected = [Sensor(self.boards[i].host, a) for i, sensors in resize_groups for a in sensors]
            self.owner.calibrations.update(lambda c: c.without(affected, keep_blanking=True))

        def apply_board(i, board):
            scene = {}

            def remember(state, sensors):
                for a in sensors:
                    sensor = state["sensors"][a]
                    scene[Sensor(board.host, a)] = (sensor["boot_id"], sensor["crc32"])

            scheduled = []
            for sensors, sources in plans[i]:
                modes = self.sensor_modes[i]
                resize = (i, tuple(sensors)) in resize_groups
                with self._edit_replay(board, sensors, modes, resize):
                    payload = {"beams": []}
                    file_slot = 0
                    for source, record in sources:
                        recipe = record["waveform"]
                        if isinstance(source, IQSamples):
                            recipe.update(slot=file_slot, crc32=self._upload(i, file_slot, source._words, sensors))
                            file_slot += 1
                        if isinstance(source, Stream):
                            payload["stream"] = record
                        else:
                            payload["beams"].append(record)
                    if start_sample is not None:
                        payload.update(start_sample=start_sample, epoch=self.states[i]["schedule_epoch"])
                    if start_sample is None:
                        state = _waveform(board, payload, 10, wait=self.capture.wait)
                        if "stream" in payload:
                            remember(state, sensors)
                    else:
                        # Queue every disjoint sensor group before waiting for
                        # the shared boundary; waiting here would make later groups late.
                        generation = _rpc(board, "iq/tx/synthesize", payload)["generation"]
                        scheduled.append((generation, sensors, "stream" in payload))
                if resize:
                    self.capture.wait(board, lambda s: all(s["sensors"][a]["enabled"] and s["sensors"][a]["applied_mode"] == "iq_tx" for a in sensors), 10)
                for a in sensors:
                    self.states[i]["sensors"][a].update(samples=samples, enabled=True)
            for generation, sensors, has_stream in scheduled:
                state = self._wait_generation(board, generation, sensors)
                if has_stream:
                    remember(state, sensors)
            return scene

        try:
            scenes = self._parallel(apply_board)
            self._stream_scene = {a: identity for scene in scenes for a, identity in scene.items()}
        except Exception:
            self.mute(True)
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.close()
        except Exception as cleanup_error:
            if exc is None:
                raise
            exc.add_note(f"TX shutdown also failed: {cleanup_error}")

    def close(self) -> None:
        with self.owner._lock:
            if self.closed:
                return
            self.closed = True
            schedules = set(self._steering_runs.values())
        errors = []
        if self.boards:
            try:
                self.mute(True)
            except Exception as error:
                errors.append(error)
        for schedule in schedules:
            try:
                schedule.close()
            except Exception as error:
                errors.append(error)
        try:
            if self.capture:
                self.capture.close()
        except Exception as error:
            errors.append(error)
        finally:
            self.workers.shutdown(wait=True)
        if errors:
            raise ExceptionGroup("Could not confirm TX shutdown", errors)

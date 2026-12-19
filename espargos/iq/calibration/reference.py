"""Broadband reference acquisition shared by IQ synchronization and calibration."""

import threading
import time
from contextlib import ExitStack, contextmanager
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from espargos.board import EspargosHTTPStatusError
from espargos.iq.rx.packet import IQChunkPacket, IQ_CHUNK_TYPE_HEADER, IQ_CHUNK_FLAG_REFERENCE, IQ_CHUNK_FLAG_REFERENCE_READY
from espargos.wifi.native import control as wifi_control
from espargos.iq import control as iq_control

REFERENCE = IQ_CHUNK_FLAG_REFERENCE
READY = IQ_CHUNK_FLAG_REFERENCE_READY

# Reduce antenna leakage, using a stronger wired reference for a clear onset.
BLUETOOTH_TIMING_CENTER_HZ = 2440000000
REFERENCE_RX_GAIN = 30
REFERENCE_EXTERNAL_RX_GAIN = 42
REFERENCE_THRESHOLD = 48
REFERENCE_BACKOFF = 0


def _map(function, values):
    """Independent controller operations, joined before returning or raising."""
    values = list(values)
    with ThreadPoolExecutor(max_workers=max(1, len(values))) as executor:
        return list(executor.map(function, values))


def transfer_delay(timing_seconds, old_origin_ns, new_origin_ns, reference):
    """Transfer a full-rate delay fit to a new, timestamped sample grid."""
    delta = (np.asarray(new_origin_ns, dtype=np.int64) - np.asarray(old_origin_ns, dtype=np.int64)).reshape(-1)
    delta -= delta[reference]
    # All supported rates have wrap periods that are multiples of the
    # 24-bit chunk-index wrap at 80 MS/s. Remove only those whole wraps.
    wrap_ns = 53687091200
    delta = (delta + wrap_ns // 2) % wrap_ns - wrap_ns // 2
    return np.asarray(timing_seconds) + delta * 1e-9


def _timing_samples(samples):
    """Remove DC and dominant narrow carriers before estimating broadband delay."""
    x = np.asarray(samples) - np.mean(samples)
    n = len(x)
    original = np.vdot(x, x).real
    energy = original
    if not energy:
        return x
    # Strip only lines accounting for >=10% of the remaining energy. A pair
    # of carriers can yield a convincing but arbitrary lag after removing
    # just the strongest. Bound the work even on a line-only recording.
    for _ in range(5):
        power = np.abs(np.fft.fft(x, 4 * n)) ** 2
        peak = int(np.argmax(power))
        if power[peak] < 0.1 * n * energy:
            break
        left, top, right = power.take([peak - 1, peak, peak + 1], mode="wrap")
        delta = 0.5 * (left - right) / (left + right - 2 * top)
        carrier = np.exp(2j * np.pi * (peak + delta) * np.arange(n) / len(power))
        x = x - carrier * (np.vdot(carrier, x) / n)
        energy = np.vdot(x, x).real
        if energy < 0.01 * original:
            raise RuntimeError("Reference snapshot contains insufficient broadband energy for timing")
    return x


def relative_lag(samples, reference, expected_lag=None):
    """Sample in ``samples`` coincident with reference[0], plus confidence."""
    x = _timing_samples(samples)
    y = _timing_samples(reference)
    n = len(y)
    lags = np.arange(-n + 1, len(x))
    cross = np.correlate(x, y, mode="full")
    power = np.correlate(np.abs(x) ** 2, np.ones(n), mode="full")
    refpower = np.correlate(np.ones(len(x)), np.abs(y) ** 2, mode="full")
    score = np.abs(cross) / np.sqrt(np.maximum(power * refpower, 1e-20))
    score[np.abs(lags) > n - 256] = 0
    if expected_lag is not None:
        # Try near the measured edge first. The edge is relative to a chunk,
        # so receivers choosing different onset chunks need the full search.
        nearby = np.where(np.abs(lags - expected_lag) <= 96, score, 0)
        if np.max(nearby) >= 0.65:
            score = nearby
    best = np.argmax(score)
    if expected_lag is not None:
        ties = np.flatnonzero(score >= score[best] - 1e-5)
        best = ties[np.argmin(np.abs(lags[ties] - expected_lag))]
    if score[best] < 0.65:
        raise RuntimeError(f"reference snapshots do not overlap coherently (correlation {score[best]:.3f})")
    return int(lags[best]), float(score[best])


def reference_gain(pool, gain):
    if gain is not None:
        return gain
    external = wifi_control.get_config(pool.master_board)["calib-source"] != 0
    return REFERENCE_EXTERNAL_RX_GAIN if external else REFERENCE_RX_GAIN


@contextmanager
def reference_session(pool, center_hz=None, rx_gain=None, scope=None, keep_bluetooth_epoch=False):
    if not pool._reference_lock.acquire(blocking=False):
        raise RuntimeError("Synchronization or calibration is already running")
    try:
        board = pool.master_board
        previous_mode = board.api.read("roles/controller")
        with ExitStack() as cleanup:
            if previous_mode["mode"] != "iq":
                board.api.post("roles/controller", {"mode": "iq"})
                cleanup.callback(board.api.post, "roles/controller", previous_mode)
            else:
                monitor = board.api.read("iq/monitor")
                if monitor["enabled"]:
                    board.api.post("iq/monitor", {"enabled": False})
                    cleanup.callback(board.api.post, "iq/monitor", {"enabled": True})
                reference = iq_control.get_reference(board)
                if reference["mode"] != "off":
                    if reference.get("gate_open") is False:
                        cleanup.callback(board.api.command, "reference/iq/gate", {"open": False})
                    settings = {k: reference[k] for k in ("mode", "freq_khz", "backoff_qdb", "cw_tuning") if k in reference}
                    cleanup.callback(board.api.post, "reference/iq", settings)
            with _reference_session(pool, center_hz, rx_gain, scope, keep_bluetooth_epoch) as state:
                yield state
    finally:
        pool._reference_lock.release()


def configure_timing_capture(scope, center, gain):
    """Switch trigger and radio path together, including on a downsample retry."""
    scope.apply_rx(
        {
            "mode": "iq",
            "capture_path": "wifi",
            "adc_source_sel": 15,
            "loopback": 0,
            "tx_tone_enable": 0,
            "adc_decimation": 1,
            "rf_switch": 1,
            "gain_mode": "manual",
            "rx_gain": gain,
            "rf_freq_hz": center,
            "trigger": {"mode": "interval", "interval_chunks": 16384, "burst_chunks": 1},
        }
    )


@contextmanager
def _reference_session(pool, center_hz=None, rx_gain=None, scope=None, keep_bluetooth_epoch=False):
    """Restore each board's settings on every exit, including failed acquisition."""
    from .scope import CalibrationScope

    scope = scope or CalibrationScope(pool)
    saved = _map(lambda b: iq_control.get_config(b), pool.boards)
    roles = scope.roles()
    bi, a = scope.pairs[0]
    center = int(center_hz or saved[bi]["receivers"][a]["rf_freq_hz"])
    from espargos.iq.rx.stream import receive_sample_rate

    fs = receive_sample_rate(saved[bi])
    if not 2310e6 <= center <= 2640e6:
        raise ValueError("Broadband reference requires a center frequency from 2310 to 2640 MHz")
    if any(receive_sample_rate(saved[bi]) != fs for bi in scope.active):
        raise ValueError("All boards must use the same IQ sample rate")
    if any(saved[bi]["receivers"][a]["rf_freq_hz"] != center for bi, a in scope.pairs) and center_hz is None:
        raise ValueError("All receivers must use the same center frequency")
    if any(saved[i].get("capture_path") != "bluetooth" and saved[i].get("loopback") for i in scope.active):
        raise ValueError("Turn off internal loopback to calibrate against REF")
    timing_center = BLUETOOTH_TIMING_CENTER_HZ if saved[bi].get("capture_path") == "bluetooth" else center
    rx_gain = reference_gain(pool, rx_gain)
    from espargos.iq.tx.control import _rpc, _wait

    muted_by_session = []
    pool._calibrating = True
    try:

        def silence(bi):
            board = pool.boards[bi]
            if "iq_tx" in roles[bi] and not _rpc(board, "iq/tx")["muted"]:
                _rpc(board, "iq/tx", {"muted": True})
                muted_by_session.append(board)
            _wait(board, lambda state: all(not x["enabled"] or abs(x["applied_amplitude"]) < 1e-8 for x in state["sensors"]), 3)

            scope.suspend_blanking(bi, saved[bi])

        _map(silence, scope.active)
        iq_control.set_reference(pool.master_board)
        if keep_bluetooth_epoch:
            # The independent pilot measurements below require synchronized
            # samples. Reuse the live PLL and ADC until a new grid is needed.
            scope.apply_rx({"mode": "iq", "rf_switch": 1})
        else:
            configure_timing_capture(scope, timing_center, rx_gain)
        _map(lambda bi: _wait(pool.boards[bi], lambda state: all(state["sensors"][a]["applied_mode"] == "iq_rx" for a in scope.ids[bi]), 3), scope.active)
        yield center, fs
    finally:
        try:
            iq_control.set_reference(pool.master_board)
        finally:
            errors = []

            def restore_board(pair):
                bi, config = pair
                board = pool.boards[bi]
                restore = {k: config[k] for k in ("rf_switch", "trigger", "adc_decimation", "adc_source_sel", "loopback", "tx_tone_enable") if k in config}
                if "capture_path" in config:
                    restore["capture_path"] = config["capture_path"]
                restore["receivers"] = [config["receivers"][a] for a in scope.ids[bi]]
                # An explicitly requested calibration retune becomes the new operating frequency.
                if center_hz is not None:
                    restore["receivers"] = [dict(r, rf_freq_hz=center) for r in restore["receivers"]]
                try:
                    iq_control.set_config(board, restore)
                except Exception as error:
                    errors.append(error)

            _map(restore_board, [(bi, saved[bi]) for bi in scope.active])
            pool._calibrating = False
            for board in muted_by_session:
                try:
                    _rpc(board, "iq/tx", {"muted": False})
                except Exception as error:
                    errors.append(error)
            if errors:
                raise RuntimeError(f"Failed to restore reference session settings: {errors}") from errors[0]


class _ReferenceOnsetMismatch(RuntimeError):
    """At least one receiver captured a different waveform at the trigger."""


def acquire_grid(pool, center, timeout=3.0, scope=None):
    """Acquire the wideband onset, then restore the operating receive filters.

    The firmware onset qualifier distinguishes REF from WiFi by its energy
    near the edges of the 36 MHz reference band. A narrow analog filter
    prevents that qualifier from firing even when REF has ample amplitude.
    Restore filters before collecting the fine phase/delay calibration so
    that its response is measured in the user's operating configuration.
    """
    from .scope import CalibrationScope

    scope = scope or CalibrationScope(pool)
    changed = []
    try:
        for bi in scope.active:
            board = pool.boards[bi]
            bandwidth = iq_control.get_config(board).get("filter_bw_mhz", 0)
            if 0 < bandwidth < 40:
                changed.append((board, bandwidth))
                iq_control.set_config(board, {"filter_bw_mhz": 40})
        try:
            return _acquire_grid(pool, center, timeout, scope)
        except _ReferenceOnsetMismatch as error:
            # An antenna signal leaking through the RF switch can arm one
            # receiver before the wired REF gate opens. Retry at a higher
            # trigger level, keeping the same timing and validation criteria.
            pool._logger.info("Retrying with a higher REF onset threshold: %s", error)
            return _acquire_grid(pool, center, timeout, scope, threshold=2 * REFERENCE_THRESHOLD)
    finally:
        errors = []
        for board, bandwidth in changed:
            try:
                iq_control.set_config(board, {"filter_bw_mhz": bandwidth})
            except Exception as error:
                errors.append(error)
        if errors:
            raise RuntimeError(f"Failed to restore analog filters after synchronization: {errors}")


def _acquire_grid(pool, center, timeout=3.0, scope=None, *, threshold=REFERENCE_THRESHOLD):
    """Capture one common RF onset without prior synchronization or WiFi."""
    from .scope import CalibrationScope

    scope = scope or CalibrationScope(pool)
    count = len(pool.boards)
    ready, snapshots, generations = {}, {}, {}
    changed = threading.Condition()
    subscriptions = []

    def receive(board_index, message):
        try:
            p = IQChunkPacket(message.payload)
        except ValueError:
            return
        if not p.flags & (REFERENCE | READY):
            return
        key = (board_index, message.sensor_index)
        with changed:
            if p.flags & READY:
                ready[key] = p.config_generation
            elif p.capture_chunk_offset < 4:
                snapshots.setdefault((key, p.config_generation), {})[p.capture_chunk_offset] = p
            changed.notify_all()

    def wait(predicate, detail):
        deadline = time.monotonic() + timeout
        with changed:
            while not predicate():
                left = deadline - time.monotonic()
                if left <= 0:
                    missing = [(bi, a) for bi, a in scope.pairs if ready.get((bi, a)) != generations.get(bi)]
                    captured = [(bi, a, generation) for (bi, a), generation in snapshots]
                    pool._logger.debug("REF timeout: generations=%s, ready=%s, captured=%s", generations, ready, captured)
                    if not missing:
                        missing = [(bi, a) for bi, a in scope.pairs if len(snapshots.get(((bi, a), generations.get(bi)), {})) != 4]
                    sensors = ", ".join(f"{pool.boards[bi].host}/{a}" for bi, a in missing)
                    raise RuntimeError(f"Broadband sync timed out waiting for {detail}: {sensors}")
                changed.wait(left)

    try:
        for bi in scope.active:
            board = pool.boards[bi]
            subscriptions.append((board, board.subscribe_sensor_messages(IQ_CHUNK_TYPE_HEADER, lambda m, bi=bi: receive(bi, m))))
        iq_control.set_reference(pool.master_board, "iq", center, REFERENCE_BACKOFF)
        pool.master_board.api.command("reference/iq/gate", {"open": False})
        scope.apply_rx({"adc_decimation": 1, "trigger": {"mode": "reference", "threshold": threshold}})
        configs = dict(zip(scope.active, _map(lambda i: iq_control.get_config(pool.boards[i]), scope.active)))
        generations = {i: cfg["config_generation"] for i, cfg in configs.items()}
        wait(lambda: all(ready.get((bi, a)) == generations[bi] for bi, a in scope.pairs), "quiet REF readiness")
        boots = {i: iq_control.get_rx_status(pool.boards[i])["boot_ids"] for i, cfg in configs.items() if cfg.get("format_version", 0) >= 4}
        pool.master_board.api.command("reference/iq/gate", {"open": True})
        wait(lambda: all(len(snapshots.get(((bi, a), generations[bi]), {})) == 4 for bi, a in scope.pairs), "reference onset snapshots")
        ref_bi, ref_a = scope.pairs[0]
        ref_packets = snapshots[((ref_bi, ref_a), generations[ref_bi])]
        reference = np.concatenate([ref_packets[k].decode_iq() for k in range(4)])
        ref_edge = ref_packets[0].producer_wake_write_ptr
        anchors, scores = [], []
        for bi in scope.active:
            values = [0] * 8
            for a in scope.ids[bi]:
                packets = snapshots[((bi, a), generations[bi])]
                samples = np.concatenate([packets[k].decode_iq() for k in range(4)])
                try:
                    lag, score = relative_lag(samples, reference, packets[0].producer_wake_write_ptr - ref_edge)
                except RuntimeError as error:
                    raise _ReferenceOnsetMismatch(f"{pool.boards[bi].host} antenna {a} at {center / 1e6:g} MHz: {error}") from error
                values[a] = packets[0].fire_time_ns + round(lag * 1e9 / 80e6)
                scores.append(score)
            anchors.append(values)
        # One sequence names this grid across every board in the pool.
        pool._reference_sequence = (pool._reference_sequence + 1) & 0xFFFFFFFF or 1

        def set_anchor(pair):
            i, values = pair
            expected = {"boot_ids": boots[i]} if i in boots else {}
            try:
                iq_control.set_sync_anchor(pool.boards[i], values, seq=pool._reference_sequence, **expected)
            except EspargosHTTPStatusError as error:
                if error.status != 409:
                    raise
                raise RuntimeError(f"{pool.boards[i].host}: receiver changed during reference acquisition") from error

        _map(set_anchor, zip(scope.active, anchors))
        scope.apply_rx({"trigger": {"mode": "interval", "interval_chunks": 4096, "burst_chunks": 4}})
        pool.clear_chunks()
        pool._logger.info("Broadband onset correlation min %.3f", min(scores))
        return [pool._reference_sequence] * count
    finally:
        # Restore reference routing even when acquisition or transport fails.
        try:
            pool.master_board.api.command("reference/iq/gate", {"open": True})
        finally:
            for board, handle in subscriptions:
                board.unsubscribe_sensor_messages(handle)


def collect(pool, count=16, timeout=3.0, seqs=None, mask=None):
    """Wait on useful data, not a fixed dwell or diagnostic polling loop."""
    mask = np.ones(pool.shape, bool) if mask is None else mask
    clusters = []
    rejected = dict(configuration=0, weak=0, clipped=0, sync=0)
    event = threading.Event()
    generations = np.array(_map(lambda b: iq_control.get_config(b)["config_generation"], pool.boards))[:, None, None]

    def cb(c):
        if event.is_set():
            return
        if not np.all((c.config_generation == generations)[mask]):
            rejected["configuration"] += 1
            return
        # Discard quiet/startup data already in transport when TX became ready.
        ac = c.iq[mask] - np.mean(c.iq[mask], axis=-1, keepdims=True)
        if np.min(np.mean(np.abs(ac) ** 2, axis=-1)) < 100:
            rejected["weak"] += 1
            return
        # Phase correction rotates I/Q, so only raw components reveal ADC clipping.
        if np.max(c.adc_peak[mask]) >= 510:
            rejected["clipped"] += 1
            return
        if not np.all(c.sync_info[mask] & (1 << 16)):
            rejected["sync"] += 1
            return
        if seqs is None and len(np.unique(c.sync_info[mask] & 0xFFFF)) != 1:
            rejected["sync"] += 1
            return
        if seqs is not None and not np.all(((c.sync_info & 0xFFFF) == (np.asarray(seqs)[:, None, None] & 0xFFFF))[mask]):
            rejected["sync"] += 1
            return
        if clusters and not np.array_equal(c.fire_time_ns[mask], clusters[0].fire_time_ns[mask]):
            clusters.clear()
        clusters.append(c)
        if len(clusters) >= count:
            event.set()

    handle = pool.measurements["interval"].subscribe(on_first=cb, accept_when=lambda c: np.all(c.completion[mask]))
    try:
        deadline = time.monotonic() + timeout
        while not event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                detail = ", ".join(f"{n} {reason}" for reason, n in rejected.items() if n)
                detail = f"; rejected captures: {detail}" if detail else ""
                raise RuntimeError(f"Only {len(clusters)}/{count} synchronized broadband snapshots received{detail}")
            if pool.processing:
                event.wait(remaining)
            else:
                pool._run(timeout=min(0.05, remaining))
        return clusters[:count]
    finally:
        handle.close()


def fit(clusters, ref_flat, mask=None):
    """Coherence-selected cross-spectral phase and delay, in sample units."""
    x = np.stack([c.iq.reshape(-1, 256) for c in clusters])
    selected = np.ones(x.shape[1], bool) if mask is None else np.asarray(mask).reshape(-1)
    x -= np.mean(x, axis=-1, keepdims=True)
    F = np.fft.fftshift(np.fft.fft(x * np.hanning(256), axis=-1), axes=-1)
    cross = np.mean(F * np.conj(F[:, ref_flat : ref_flat + 1]), axis=0)
    power = np.mean(np.abs(F) ** 2, axis=0)
    coherence = np.abs(cross) ** 2 / np.maximum(power * power[ref_flat], 1e-20)
    f = np.fft.fftshift(np.fft.fftfreq(256))
    taus, phases, qualities = [], [], []
    for a, z in enumerate(cross):
        if not selected[a]:
            taus.append(np.nan)
            phases.append(np.nan)
            qualities.append(np.nan)
            continue
        valid = (coherence[a] > 0.75) & (power[a] > np.max(power[a]) * 0.01) & (np.abs(f) > 2 / 256)
        if np.count_nonzero(valid) < 8 or np.ptp(f[valid]) < 0.08:
            raise RuntimeError(f"Sensor {a}: insufficient coherent reference bandwidth")
        zz, ff = z[valid], f[valid]
        # Estimate the slope from the closest coherent frequency pairs, then
        # remove it before unwrapping across gaps (including excluded DC).
        spacing = np.diff(ff)
        nearest = spacing == spacing.min()
        tau0 = np.angle(np.sum(zz[1:][nearest] * np.conj(zz[:-1][nearest]))) / (2 * np.pi * spacing.min())
        phase = np.unwrap(np.angle(zz * np.exp(-2j * np.pi * ff * tau0)))
        slope, _ = np.polyfit(ff, phase, 1, w=np.sqrt(np.abs(zz)))
        tau = tau0 + slope / (2 * np.pi)
        response = np.sum(zz * np.exp(-2j * np.pi * ff * tau))
        quality = abs(response) / np.sum(np.abs(zz))
        if quality < 0.95 or abs(tau) > 31.5:
            raise RuntimeError(f"Sensor {a}: reference delay fit failed (delay {tau:.2f}, coherence {quality:.3f})")
        taus.append(tau)
        phases.append(np.angle(response))
        qualities.append(quality)
    return np.array(taus), np.array(phases), np.array(qualities)

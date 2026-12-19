import importlib.util
import pathlib
import sys
import threading
from types import SimpleNamespace

import numpy as np

from espargos.iq.rx.accum_cluster import IQAccumCluster

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class _Revision:
    @staticmethod
    def sensor_index_to_row_col(sensor_index):
        return divmod(sensor_index, 4)


def _load_demo(name, relative_path):
    path = REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def _packet(lane, sensor_index):
    value = 100 * sensor_index + lane
    return SimpleNamespace(
        fire_time_ns=1000000,
        window_index=9,
        source_chunk_start=8193,
        source_chunk_end=16385,
        vector_chunks=4,
        vector_chunk_index=lane,
        nominal_chunks=2048,
        accumulated_chunks=50 + sensor_index,
        coverage_hash=1000 + lane + sensor_index,
        deadline_aborts=0,
        adc_decimation=1,
        sample_rate_hz=80_000_000,
        center_freq_hz=2_437_000_000,
        rx_gain=60,
        gain_mode=1,
        config_generation=5,
        flags=1,
        decode_iq=lambda: np.full(256, value + 1j * value, dtype=np.complex64),
        sample_rx_gain=lambda: np.full(256, 60, dtype=np.uint8),
    )


def _cluster():
    cluster = IQAccumCluster(_packet(0, 0), [_Revision()])
    for sensor_index in range(8):
        for lane in range(4):
            packet = _packet(lane, sensor_index)
            cluster.add_message(0, SimpleNamespace(sensor_index=sensor_index, payload=packet))
    assert cluster.complete
    return cluster


def test_signal_analyzer_splits_accumulation_into_display_sections():
    module = _load_demo("iq_signal_analyzer_test", "demos/iq/signal-analyzer/main.py")
    fake = SimpleNamespace(
        fft_size=1024,
        _pending_lock=threading.Lock(),
        _pending_clusters={0: (0.0, _cluster())},
        display_mode="power",
        _display_epoch=None,
        _display_epoch_time=0.0,
        active_board=0,
        receiver=SimpleNamespace(boards=[SimpleNamespace(revision=_Revision())]),
    )

    sets = module.EspargosSignalAnalyzer._drain_sets(fake)

    # Even with an unaligned start, the four sections must fill one FFT row.
    assert [divmod(index, 4) for index, _per in sets] == [(8193, lane) for lane in range(4)]
    for lane, (_index, per) in enumerate(sets):
        assert set(per) == set(range(8))
        for sensor_index in range(8):
            np.testing.assert_array_equal(per[sensor_index], 100 * sensor_index + lane + 1j * (100 * sensor_index + lane))


def test_delayed_stream_block_keeps_the_current_spectrum_axis():
    from collections import deque
    from espargos import IQStreamCluster

    module = _load_demo("iq_signal_analyzer_rate_test", "demos/iq/signal-analyzer/main.py")
    demo = SimpleNamespace(
        active_board=0,
        display_mode="spectrum",
        _display_epoch=None,
        _display_epoch_time=-1,
        _stream_epochs=deque(maxlen=8),
        _pending_lock=threading.Lock(),
        _sample_window_lock=threading.Lock(),
        receiver=SimpleNamespace(boards=[SimpleNamespace(revision=_Revision())]),
    )
    for generation, rate in ((8, 16000), (9, 32000), (8, 16000)):
        packet = SimpleNamespace(
            sync_info=7, first_sample=0, sample_rate_hz=rate, center_freq_hz=2437000000, synchronized=True, SAMPLE_COUNT=128, fire_time_ns=1, grid_origin_ns=1, config_generation=generation, decode_iq=lambda: np.zeros(128, dtype=np.complex64)
        )
        cluster = IQStreamCluster(packet, [_Revision()])
        cluster.add_message(0, SimpleNamespace(sensor_index=0, payload=packet))
        demo._pending_clusters = {cluster.id: (0.0, cluster)}
        sets = module.EspargosSignalAnalyzer._drain_sets(demo)

    assert not sets
    assert demo._spectrum_sample_rate_hz == 32000

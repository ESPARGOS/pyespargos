from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from demos.wifi.common.instantaneous_csi import InstantaneousCSI
from demo_settings import config_manager


@pytest.mark.parametrize(("fmt", "count", "edge"), [("ht20", 57, 1), ("ht40", 117, 2), ("he20", 245, 2)])
def test_frequency_plot_fills_dc_after_removing_packet_timing(fmt, count, edge):
    # A pure delay with opposite phases at the two measured gap edges.
    indices = np.arange(count) - count // 2
    spectrum = np.exp(1j * np.pi * indices / (2 * edge))
    spectrum[np.abs(indices) < edge] = 0
    csi = spectrum.reshape(1, 1, 1, 1, count)
    power, _ = frequency_plot(fmt, csi, [["board"]], align=True)
    np.testing.assert_allclose(power, 0, atol=1e-3)


def frequency_plot(fmt, csi, groups, align):
    feeds = np.zeros(csi.shape[:-1])
    demo = SimpleNamespace(
        appconfig=config_manager(InstantaneousCSI, display={"align_clock_groups": align, "relative_phase": False}),
        pool=SimpleNamespace(hosts=sum(groups, []), clock_groups=[SimpleNamespace(hosts=group) for group in groups]),
        backlog=SimpleNamespace(has_data=True),
        _read_channel_fields=lambda *_: (fmt, [csi, feeds]),
        _interpolate_gaps=InstantaneousCSI._interpolate_gaps,
        last_preamble_format=fmt,
        level_fields=(),
        scale_channel=lambda values, _: values,
        stable_power_minimum=None,
        stable_power_maximum=None,
    )
    for name in ("get_backlog_csi", "_reference_antennas", "_interpolate_axis_range"):
        setattr(demo, name, getattr(InstantaneousCSI, name).__get__(demo))

    power = [Mock() for _ in range(csi.shape[1])]
    phase = [Mock() for _ in power]
    InstantaneousCSI.updateCSI(demo, power, phase, Mock(), Mock())

    def values(series):
        return np.array([[point.y() for point in curve.replace.call_args.args[0]] for curve in series])

    return values(power), values(phase)


@pytest.mark.parametrize("align", [True, False])
def test_dc_and_relative_phase_across_clock_groups(align):
    # A and B share a clock. C has independent packet timing and phase.
    indices = np.arange(-28, 29)
    slopes = np.array([[1.5, 1.5, -0.8], [-0.9, -0.9, 1.4]])
    phases = np.array([[0.1, 0.8, 1.1], [1.0, 1.7, -0.4]])
    spectrum = np.exp(1j * (phases[..., None] + slopes[..., None] * indices))
    spectrum[..., 28] = 0
    power, phase = frequency_plot("ht20", spectrum[:, :, None, None, :], [["A", "B"], ["C"]], align)
    np.testing.assert_allclose(power, 0, atol=1e-3)
    np.testing.assert_allclose(np.exp(1j * (phase[1] - phase[0])), np.exp(0.7j), atol=1e-6)
    if align:
        np.testing.assert_allclose(np.exp(1j * np.diff(phase, axis=1)), 1, atol=1e-6)
    else:
        expected = phases[-1, 2] - phases[-1, 0] + (slopes[-1, 2] - slopes[-1, 0]) * indices
        np.testing.assert_allclose(np.exp(1j * (phase[2] - phase[0])), np.exp(1j * expected), atol=1e-6)

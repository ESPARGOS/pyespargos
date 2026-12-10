"""Exercise both reference CW tuning paths through the pool's reference radio."""

from unittest.mock import Mock

import pytest

from espargos.iq.calibration import tone as iq_tone
from espargos.hardware.control_legacy import LegacyControllerResources
from espargos.iq import control as iq_control
from conftest import bound_controls


@pytest.fixture
def reference():
    master = Mock()
    master.api_version = (4, 4)
    master.api = LegacyControllerResources(master.control)
    master.iq = bound_controls(iq_control, master)
    from clock_group_helpers import connected_pool

    master.host = "master"
    return connected_pool([master]).reference


@pytest.mark.parametrize("hz", [2310e6, 2350.125e6, 2437e6, 2497e6])
def test_exact_tone_frequency_sent_in_khz(reference, hz):
    reference.configure("tone", frequency_hz=hz)
    reference.board.control.post_json.assert_called_once_with("set_iq_reference", {"mode": "cw", "freq_khz": round(hz / 1000), "backoff_qdb": 30})


@pytest.mark.parametrize("hz,approximate", [(2600e6, False), (2670e6, True)])
def test_high_band_uses_nearest_measured_cap(reference, hz, approximate):
    reference.configure("tone", frequency_hz=hz, backoff_db=6)
    table = iq_tone.HIGHBAND_CAP_FREQ_EDGE_MHZ if approximate else iq_tone.HIGHBAND_CAP_FREQ_MHZ
    cap = reference.board.control.post_json.call_args.args[1]["cw_tuning"]["cap"]
    mhz = table[cap]
    assert reference._highband == {"frequency_hz": mhz * 1e6, "approximate": approximate}
    assert abs(mhz - hz / 1e6) == min(abs(f - hz / 1e6) for f in table.values())
    reference.board.control.post_json.assert_called_once_with("set_iq_reference", {"mode": "cw", "freq_khz": round(iq_tone.HIGHBAND_TONE_CODE_HZ / 1000), "backoff_qdb": 24, "cw_tuning": {"cbw": iq_tone.HIGHBAND_TONE_CBW, "cap": cap}})


def test_signal_arguments_are_checked_before_any_write(reference):
    with pytest.raises(ValueError, match="frequency_hz"):
        reference.configure("tone")
    with pytest.raises(ValueError, match="signal"):
        reference.configure("carrier", frequency_hz=2437e6)
    with pytest.raises(ValueError, match="packets"):
        reference.configure("packets", mode="iq_rx")
    reference.board.control.post_json.assert_not_called()

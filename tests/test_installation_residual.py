"""The layout's per-sensor installation residual is added to measured receive corrections."""

import importlib.util
import math
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from espargos import CalibrationGroup, CalibrationState, Sensor, SensorCorrection
from espargos.calibration import fit_phase_delay
from espargos.layout import Layout
from clock_group_helpers import connected_pool

F = 2.462e9


def group(mode="wifi", frequency=F):
    states = [CalibrationState(Sensor("a", i), mode, frequency, 20e6, 1, 1) for i in range(8)]
    return CalibrationGroup(tuple(SensorCorrection(s, 0.1 * i, 1e-9 * i) for i, s in enumerate(states)), reference_id="r", method="test")


def layout(**residual):
    return {"boards": {"left": {"host": "a"}}, "installation_residual": {"left": {"frequency_hz": F, "phase_rad": [0.5] * 8, "delay_s": [2e-9] * 8, **residual}}}


def test_layout_reads_residual_by_board_name():
    assert Layout(layout()).installation_residual == {"a": (F, (0.5,) * 8, (2e-9,) * 8)}
    for bad in (dict(phase_rad=[0.0] * 7), dict(delay_s=[float("nan")] * 8), dict(frequency_hz=0)):
        with pytest.raises(ValueError, match="installation residual"):
            Layout(layout(**bad))
    with pytest.raises(ValueError, match="installation residual"):
        Layout({"boards": {"left": {"host": "a"}}, "installation_residual": {"right": {}}})


def test_publication_adds_residual_once_and_refers_phase_to_the_measured_frequency():
    pool = connected_pool([Mock(host="a")])
    pool.installation_residual = {"a": (F, (0.5,) * 8, (2e-9,) * 8)}
    stored = pool._publish_calibration(group(frequency=F + 10e6))
    for i, c in enumerate(stored.corrections):
        assert c.delay_s == pytest.approx(1e-9 * i + 2e-9)
        assert c.phase_rad == pytest.approx(0.1 * i + 0.5 - 2 * math.pi * 10e6 * 2e-9)
    assert pool.calibrations.groups[0].corrections == stored.corrections
    again = pool._publish_calibration(stored)
    assert again.corrections == stored.corrections


def test_transmit_corrections_and_unlisted_boards_are_unchanged():
    pool = connected_pool([Mock(host="a")])
    pool.installation_residual = {"a": (F, (0.5,) * 8, (2e-9,) * 8)}
    measured = group(mode="iq_tx")
    assert pool._publish_calibration(measured).corrections == measured.corrections
    pool.installation_residual = {"b": (F, (0.5,) * 8, (2e-9,) * 8)}
    assert pool._publish_calibration(group()).corrections == group().corrections


def test_fit_phase_delay_recovers_a_weighted_linear_phase():
    offsets = np.arange(-26, 27) * 312.5e3
    response = (1 + 0.3 * np.cos(offsets / 1e6)) * np.exp(1j * (0.7 - 2 * np.pi * offsets * 35e-9))
    response[26] = 0
    phase, delay = fit_phase_delay(response, offsets)
    assert phase == pytest.approx(0.7, abs=1e-9) and delay == pytest.approx(35e-9, rel=1e-9)
    with pytest.raises(ValueError):
        fit_phase_delay([1, np.nan], [0, 1])


def test_demo_residual_flattens_the_observed_response():
    path = Path(__file__).parents[1] / "demos/wifi/combined-array-calibration/main.py"
    source = path.read_text().split("class EspargosDemoCombinedArrayCalibration")[0].split("import PyQt6")[0] + path.read_text().split("from demos.common.config_manager import ConfigManager")[1].split("class EspargosDemoCombinedArrayCalibration")[0]
    module = {}
    exec(compile(source.replace("sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))", ""), str(path), "exec"), module)
    from espargos.revisions import EspargosOne

    rng = np.random.default_rng(4)
    subcarriers = np.arange(-26, 27)
    phases, delays = rng.uniform(-1, 1, (1, 2, 4)), rng.uniform(-3e-9, 3e-9, (1, 2, 4))
    delays -= delays.mean()
    observed = np.exp(1j * (phases[..., None] - 2 * np.pi * subcarriers * 312.5e3 * delays[..., None]))
    revision = EspargosOne() if isinstance(EspargosOne, type) else EspargosOne
    residual = module["installation_residual"](observed, F, subcarriers, ["left"], ["a"], [revision])["left"]
    pool = connected_pool([Mock(host="a")])
    pool.installation_residual = {"a": (residual["frequency_hz"], residual["phase_rad"], residual["delay_s"])}
    states = [CalibrationState(Sensor("a", i), "wifi", F, 20e6, 1, 1) for i in range(8)]
    stored = pool._publish_calibration(CalibrationGroup(tuple(SensorCorrection(s, 0.0, 0.0) for s in states), reference_id="r", method="test"))
    grid = F + subcarriers * 312.5e3
    for index, correction in enumerate(stored.corrections):
        row, column = revision.sensor_index_to_row_col(index)
        flat = observed[0, row, column] * correction.response(grid)
        reference = observed[0, 0, 0, 26] * stored.corrections[[revision.sensor_index_to_row_col(i) for i in range(8)].index((0, 0))].response(grid)[26]
        assert np.allclose(flat, reference, atol=2e-4)

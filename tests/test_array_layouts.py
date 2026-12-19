from types import SimpleNamespace

import numpy as np
import pytest

from espargos import ClockGroup, Pool
from espargos.array_geometry import AntennaOrientation
from espargos.constants import ANTENNA_SEPARATION


def panel_config(placements):
    return {"boards": {name: {"host": name} for name in placements}, "apertures": {"panel": {"boards": placements}}}


def test_layout_from_utf8_file_with_windows_bom(tmp_path):
    path = tmp_path / "layout.yaml"
    path.write_text("boards:\n  Süd: {host: 'uart:COM5'}\nclock_groups:\n  - boards: [Süd]\n", encoding="utf-8-sig")
    pool = Pool.from_config(path)
    assert list(pool.hosts) == ["uart:COM5"]


@pytest.mark.parametrize("angle,orientation", [(0, AntennaOrientation.N), (90, AntennaOrientation.W), (180, AntennaOrientation.S), (270, AntennaOrientation.E)])
def test_rotation_preserves_board_indices_and_feed_orientation(angle, orientation):
    pool = Pool.from_config(panel_config({"a": {"top_left": [0, 0], "rotation_deg": angle}}))
    tile = np.rot90(np.arange(8).reshape(2, 4), -angle // 90)
    np.testing.assert_array_equal(pool.indexing_matrix, tile)
    assert (pool.antenna_orientations == orientation).all()


@pytest.mark.parametrize("dtype", [np.complex128, np.uint8])
def test_gap_is_neither_a_sample_nor_a_physical_antenna(dtype):
    layout = panel_config({"left": {"top_left": [0, 0]}, "right": {"top_left": [0, 5], "rotation_deg": 180}})
    layout["clock_groups"] = [{"boards": ["right"]}, {"boards": ["left"], "master": "left"}]
    pool = Pool.from_config(layout)
    assert pool.clock_groups == (ClockGroup(["right"]), ClockGroup(["left"], master="left"))
    assert pool.indexing_matrix.shape == (2, 9)
    assert pool.occupancy_mask.sum() == 16
    assert all(value is None for value in pool.antenna_orientations[:, 4])
    data = np.arange(2 * 16 * 3, dtype=dtype).reshape(2, 2, 2, 4, 3)
    grid = pool.geometry.to_grid(data)
    np.testing.assert_array_equal(pool.geometry.to_grid(data, fill=0), grid.filled(0))
    np.testing.assert_array_equal(pool.geometry.in_grid_order(data), grid[:, pool.occupancy_mask])
    assert grid.mask[:, :, 4].all()
    assert not grid.mask[:, pool.occupancy_mask].any()
    np.testing.assert_array_equal(grid[:, :, :4], data[:, 0])
    np.testing.assert_array_equal(grid[:, :, 5:], data[:, 1, ::-1, ::-1])
    revision = SimpleNamespace(sensor_index_to_row_col=lambda a: divmod(a, 4))
    xy = pool.geometry.positions([SimpleNamespace(revision=revision)] * 2)
    np.testing.assert_allclose(xy[:, 0], ANTENNA_SEPARATION * np.array([[4, 0.5], [-4, -0.5]]))


@pytest.mark.parametrize("placement", [{"top_left": [1, 3]}, {"top_left": [-1, 4]}, {"top_left": [2, 0], "rotation_deg": 45}, {"top_left": [2, 0], "reference_cable": {"length_m": -1}}])
def test_invalid_placements(placement):
    with pytest.raises(ValueError, match="right"):
        Pool.from_config(panel_config({"left": {"top_left": [0, 0]}, "right": placement}))


def test_clock_group_members_must_be_a_list():
    with pytest.raises(ValueError, match="list of board names"):
        Pool.from_config({"boards": {"a": {"host": "a"}}, "clock_groups": [{"boards": "a"}]})


def test_music_azimuth_handles_rows_with_different_occupied_columns():
    from importlib import import_module

    processing = import_module("demos.wifi.music-spectrum.processing")
    occupied = np.zeros((4, 9), bool)
    occupied[:2, :4] = occupied[:2, 5:] = occupied[2:, :4] = True
    angles = np.radians(np.arange(-60, 61))
    steering = processing.steering_vectors(9, angles, 2437e6)
    target = 78
    samples = np.broadcast_to(steering[:, target][None, None, :, None], (3, 4, 9, 8)).copy()
    samples[:, ~occupied] = np.nan
    spectrum = processing.music_spectrum_db(samples, steering, occupied=occupied)
    assert np.isfinite(spectrum).all()
    assert spectrum.argmax() == target


def test_two_panels_share_clock_and_grid_coordinates_with_unplaced_master():
    config = {
        "boards": {name: {"host": name} for name in ("master", "left", "right")},
        "clock_groups": [{"boards": ["right", "master", "left"], "master": "master", "reference_cables": {"right": {"length_m": 2, "velocity_factor": 0.75}}}],
        "apertures": {
            "a": {"boards": {"right": {"top_left": [0, 1], "rotation_deg": 90}}, "pose": {"position": [3, 5, 7], "column_direction": [0, 1e250, 0], "row_direction": [0, 0, -2e-250]}},
            "b": {"boards": {"left": {"top_left": [0, 1]}}},
        },
    }
    pool = Pool.from_config(config)
    assert len(pool.sensors) == 24
    assert {ant.host for ant in pool.apertures["a"].sensors} == {"right"}
    assert pool.clock_groups[0].master_host == "master"
    np.testing.assert_array_equal(pool.reference_cables["cable_lengths"], [0, 0, 2])
    with pytest.raises(ValueError, match="named aperture"):
        _ = pool.geometry
    with pytest.raises(ValueError, match="no world pose"):
        pool.apertures["b"].geometry.world_positions()
    geom = pool.apertures["a"].geometry
    samples = np.arange(24).reshape(1, 3, 2, 4)
    np.testing.assert_array_equal(geom.to_grid(samples)[0, :, 1:], np.rot90(samples[0, 2], -1))
    coords = geom.world_positions()
    assert np.isnan(coords[:, 0]).all()
    np.testing.assert_allclose(coords[1, 1], [3, 5.06, 6.94])
    np.testing.assert_allclose(geom.world_axes()[0, 1], [[0, 0, -1], [0, -1, 0], [1, 0, 0]])
    config["apertures"]["b"]["boards"]["right"] = {"top_left": [1, 9]}
    with pytest.raises(ValueError, match="only one aperture"):
        Pool.from_config(config)


@pytest.mark.parametrize("direction", [[0, 0, 0], [0, 1, 0], [1, 1, 0], [np.nan, 0, 1]])
def test_pose_rejects_invalid_axes(direction):
    layout = panel_config({"a": {"top_left": [0, 0]}})
    layout["apertures"]["panel"]["pose"] = dict(position=[0, 0, 0], column_direction=[0, 1, 0], row_direction=direction)
    with pytest.raises(ValueError):
        Pool.from_config(layout)

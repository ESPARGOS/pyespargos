import numpy as np
import pytest

pytest.importorskip("PyQt6")
from demos.wifi.polarization.main import ellipse_points
from espargos.array_geometry import AntennaOrientation
from espargos.polarization import inverse_jones_response, jones_response

FREQUENCY = np.array([2442e6])


def measured_jones(right, up, orientation):
    """Receive a field given as seen from behind the array with a board in any orientation."""
    orientations = np.array([[orientation]])
    # H and V point right and up seen from the antenna side.
    feeds = jones_response(orientations, FREQUENCY)[0, 0, 0] @ np.array([-right, up])
    return inverse_jones_response(orientations, FREQUENCY)[0, 0, 0] @ feeds


@pytest.mark.parametrize("orientation", AntennaOrientation)
@pytest.mark.parametrize("tilt", [0, 30, 60, 90, 120, 150])
def test_ellipse_has_the_tilt_seen_from_behind_the_array(tilt, orientation):
    angle = np.radians(tilt)
    x, y = ellipse_points(measured_jones(np.cos(angle), np.sin(angle), orientation))
    seen = 0.5 * np.degrees(np.arctan2(2 * (x * y).sum(), (x**2 - y**2).sum()))
    assert (seen - tilt + 90) % 180 - 90 == pytest.approx(0, abs=1e-6)


@pytest.mark.parametrize("orientation", AntennaOrientation)
@pytest.mark.parametrize("sense", [1, -1], ids=["counterclockwise", "clockwise"])
def test_ellipse_turns_the_way_seen_from_behind_the_array(sense, orientation):
    # Re((x, y) exp(jwt)) with y = -j * sense turns counterclockwise for sense = 1.
    x, y = ellipse_points(measured_jones(1, -1j * sense, orientation))
    assert np.sign(x[0] * y[1] - y[0] * x[1]) == sense

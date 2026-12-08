"""Camera overlays for fitted arrival directions and polarizations."""

import numpy as np
from espargos.algorithms.beamforming import direction_cosine_axis
from espargos.polarization import polarization_ellipse


def path_marker(u, v, direction, width):
    """Gaussian marker on horizontal and vertical direction-cosine axes."""
    x, y = direction
    horizontal = np.exp(-0.5 * ((u - x) / width) ** 2)
    vertical = np.exp(-0.5 * ((v - y) / width) ** 2)
    return horizontal[:, None] * vertical


def render_estimate(result, shape, *, path_polarization):
    """Use the measured maps where available and draw fitted paths where requested."""
    power, field = result.spectrum, result.jones
    fit_field = path_polarization and result.path_jones is not None
    if power is not None and not fit_field:
        return power, field

    u, v = map(direction_cosine_axis, shape)
    draw_power = power is None
    if draw_power:
        power = np.zeros(shape)
    if fit_field:
        coherency = np.zeros((*shape, 2, 2), complex)
    for i, (direction, strength) in enumerate(zip(result.directions, result.strengths)):
        weight = strength * path_marker(u, v, direction, 0.025)
        if draw_power:
            power += weight
        if fit_field:
            jones = result.path_jones[i]
            coherency += weight[..., None, None] * np.outer(jones, jones.conj())
    if draw_power:
        power /= max(np.max(result.strengths, initial=0), 1e-30)
    if fit_field:
        field = polarization_ellipse(coherency)
    return power, field

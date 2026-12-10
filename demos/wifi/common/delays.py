"""Delay estimation helpers shared by the WiFi demos."""

import numpy as np

import espargos
from espargos.delays import DelayEstimator


def baseband_frequencies(csi_format, count):
    """Baseband frequency of every CSI subcarrier of a format, in Hz."""
    try:
        frequencies, _ = espargos.wifi.processing.get_csi_sto_correction_frequencies(csi_format)
    except ValueError:
        frequencies = None
    if frequencies is None or len(frequencies) != count:
        frequencies = (np.arange(count) - count // 2) * espargos.constants.WIFI_SUBCARRIER_SPACING
    return frequencies


class DelayEstimators:
    """One estimator per CSI format and settings, created on first use."""

    def __init__(self):
        self._estimators = {}

    def get(self, csi_format, count, **settings):
        key = (csi_format, count, tuple(sorted(settings.items())))
        if key not in self._estimators:
            self._estimators[key] = DelayEstimator(baseband_frequencies(csi_format, count), **settings)
        return self._estimators[key]

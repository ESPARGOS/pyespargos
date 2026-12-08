"""Shared Jones correction for CSI polarization demos."""

import numpy as np

import espargos.wifi.processing
from espargos._antenna_response import FREQUENCIES
from espargos.polarization import inverse_jones_response, jones_response


def csi_frequencies(csi_format, channel, secondary):
    if csi_format == "ht40":
        if secondary not in (1, 2):
            raise ValueError("HT40 Jones correction requires an above/below secondary channel")
        secondary_channel = channel + (4 if secondary == 1 else -4)
        frequencies = espargos.wifi.processing.get_frequencies_ht40(channel, secondary_channel)
    elif csi_format == "dsss":
        frequencies = espargos.wifi.processing.get_frequencies_lltf(channel)[9:-9]
    else:
        functions = {"lltf": espargos.wifi.processing.get_frequencies_lltf, "ht20": espargos.wifi.processing.get_frequencies_ht20, "he20": espargos.wifi.processing.get_frequencies_he20}
        if csi_format not in functions:
            raise ValueError(f"Unsupported CSI format: {csi_format}")
        frequencies = functions[csi_format](channel)
    return frequencies


class PolarizationMixin:
    def _polarization_channels(self):
        config = self.pooldrawer.configManager()
        return int(config.get("channel")), int(config.get("secondary_channel"))

    def _center_frequency(self, csi_format):
        channel, secondary = self._polarization_channels()
        secondary_channel = channel + (4 if secondary == 1 else -4) if csi_format == "ht40" and secondary in (1, 2) else None
        return espargos.wifi.processing.get_center_frequency(channel, secondary_channel)

    def _jones_response(self, csi_format, *, inverse):
        channel, secondary = self._polarization_channels()
        key = (csi_format, channel, secondary, inverse)
        if getattr(self, "_polarization_frequency_key", None) != key:
            frequencies = csi_frequencies(csi_format, channel, secondary)
            # Some channel 14 subcarriers extend beyond the measured antenna response.
            covered = (frequencies >= FREQUENCIES[0]) & (frequencies <= FREQUENCIES[-1])
            matrices = np.zeros((*self.antenna_orientations.shape, len(frequencies), 2, 2), complex)
            response = inverse_jones_response if inverse else jones_response
            matrices[:, :, covered] = response(self.antenna_orientations, frequencies[covered])
            self._polarization_response = frequencies, matrices
            self._polarization_frequency_key = key
        return self._polarization_response

    def correct_polarization(self, csi, csi_format):
        """Correct (..., rows, columns, subcarriers, feeds) CSI into global H/V."""
        _, inverse = self._jones_response(csi_format, inverse=True)
        if inverse.shape[2] != csi.shape[-2]:
            raise ValueError("CSI subcarrier count does not match the antenna response grid")
        return np.einsum("...mnsf,mnspf->...mnsp", csi, inverse)

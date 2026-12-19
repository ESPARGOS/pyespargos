#!/usr/bin/env python

"""Prepare CSI arrays for analysis.

Operations that know the WiFi preamble formats or the ESPARGOS receiver:
gain compensation, subcarrier-gap interpolation, format extraction and
subcarrier frequency grids, calibration derivation, timing conditioning,
coherent combining of repeated CSI snapshots, and RF-switch feed separation.
"""

import numpy as np

from espargos import constants
from .native import packet as csi_packet
from espargos.hardware import sensor
from espargos.beamforming.feeds import _align_fields, _paired_packet_group

__all__ = [
    "csi_interp_eigenvec",
    "csi_interp_eigenvec_per_subcarrier",
    "coherent_average_csi",
    "apply_phase_slope",
    "csi_interp_iterative_by_array",
    "estimate_phase_time_offsets",
    "extract_ht20_subcarriers_from_ht40",
    "extract_lltf_subcarriers_from_ht20",
    "extract_lltf_subcarriers_from_ht40",
    "fit_complex_sinusoid",
    "get_center_frequency",
    "get_csi_sto_correction_frequencies",
    "get_frequencies_he20",
    "get_frequencies_ht20",
    "get_frequencies_ht40",
    "get_frequencies_lltf",
    "interpolate_he20ltf_gaps",
    "interpolate_ht20ltf_gap",
    "interpolate_ht40ltf_gap",
    "interpolate_lltf_gap",
    "mask_csi_by_feed",
    "estimate_channel_by_feed",
    "remove_mean_sto",
    "scale_csi_by_reported_gain",
    "separate_feeds",
    "shift_to_firstpeak_sync",
]


def scale_csi_by_reported_gain(csi_data: np.ndarray, rx_gain: np.ndarray, fft_gain: np.ndarray) -> np.ndarray:
    """
    Compensate CSI amplitudes for the receiver gain reported by the ESP32.

    The ESP32 reports RX gain in 1 dB units and FFT gain in 0.25 dB units.
    Since these are receiver-side gains, this helper divides raw CSI amplitudes
    by the reported gain factor. The scaling is valid for both automatic and
    manual gain mode, because the reported values are always meaningful.
    """
    rx_gain = _reported_gain_to_signed(rx_gain)
    fft_gain = _reported_gain_to_signed(fft_gain)
    gain_db = constants.RX_GAIN_DB_PER_UNIT * rx_gain + constants.FFT_GAIN_DB_PER_UNIT * fft_gain
    scale = (10.0 ** (-gain_db / 20.0)).astype(np.float32, copy=False)
    return csi_data * scale[..., np.newaxis]


def _reported_gain_to_signed(gain: np.ndarray) -> np.ndarray:
    gain = np.asarray(gain, dtype=np.float32)
    return np.where((gain >= 128.0) & (gain <= 255.0), gain - 256.0, gain)


def interpolate_lltf_gap(csi_lltf: np.ndarray) -> None:
    """
    Fill the L-LTF DC subcarrier by linear interpolation in place.

    :param csi_lltf: Complex L-LTF CSI array. The last dimension must contain
        :data:`espargos.wifi.native.packet.LEGACY_COEFFICIENTS_PER_CHANNEL` subcarriers
        in ascending order ``-26..26``. Any leading dimensions are preserved.
    """
    dc_index = csi_packet.LEGACY_COEFFICIENTS_PER_CHANNEL // 2
    csi_lltf[..., dc_index] = 0.5 * (csi_lltf[..., dc_index - 1] + csi_lltf[..., dc_index + 1])


def interpolate_ht20ltf_gap(csi_ht20: np.ndarray) -> None:
    """
    Fill the HT20-LTF DC subcarrier by linear interpolation in place.

    :param csi_ht20: Complex HT20-LTF CSI array. The last dimension must contain
        :data:`espargos.wifi.native.packet.HT_COEFFICIENTS_PER_CHANNEL` subcarriers in
        ascending order ``-28..28``. Any leading dimensions are preserved.
    """
    dc_index = csi_packet.HT_COEFFICIENTS_PER_CHANNEL // 2
    csi_ht20[..., dc_index] = 0.5 * (csi_ht20[..., dc_index - 1] + csi_ht20[..., dc_index + 1])


def interpolate_ht40ltf_gap(csi_ht40: np.ndarray) -> None:
    """
    Fill the three HT40 gap subcarriers between primary and secondary channel in place.

    :param csi_ht40: Complex HT40-LTF CSI array. The last dimension must contain
        ``2 * HT_COEFFICIENTS_PER_CHANNEL + HT40_GAP_SUBCARRIERS`` subcarriers
        in ascending order ``-58..58``. Any leading dimensions are preserved.
    """
    index_left = csi_packet.HT_COEFFICIENTS_PER_CHANNEL - 1
    index_right = csi_packet.HT_COEFFICIENTS_PER_CHANNEL + csi_packet.HT40_GAP_SUBCARRIERS
    missing_indices = np.arange(index_left + 1, index_right)
    left = csi_ht40[..., index_left]
    right = csi_ht40[..., index_right]
    interp = (missing_indices - index_left) / (index_right - index_left)
    csi_ht40[..., missing_indices] = interp * right[..., np.newaxis] + (1 - interp) * left[..., np.newaxis]


def interpolate_he20ltf_gaps(csi_he20: np.ndarray) -> None:
    """
    Fill the HE20 invalid subcarriers ``-1, 0, 1`` by linear interpolation in place.

    :param csi_he20: Complex HE20-LTF CSI array. The last dimension must contain
        :data:`espargos.wifi.native.packet.HE20_COEFFICIENTS_PER_CHANNEL` subcarriers in
        ascending order ``-122..122``. Any leading dimensions are preserved.
    """
    center_index = csi_packet.HE20_COEFFICIENTS_PER_CHANNEL // 2
    index_left = center_index - 2
    index_right = center_index + 2
    missing_indices = np.arange(index_left + 1, index_right)
    left = csi_he20[..., index_left]
    right = csi_he20[..., index_right]
    interp = (missing_indices - index_left) / (index_right - index_left)
    csi_he20[..., missing_indices] = interp * right[..., np.newaxis] + (1 - interp) * left[..., np.newaxis]


def extract_lltf_subcarriers_from_ht40(csi_ht40: np.ndarray, secondary_channel_relative: int) -> np.ndarray:
    """
    Extract the LLTF subcarriers from HT40 CSI data.

    :param csi_ht40: The HT40 CSI data. Complex-valued NumPy array with shape (..., subcarriers).
    :param secondary_channel_relative: The relative position of the secondary channel to the primary channel. -1 for below, +1 for above.

    :return: The extracted LLTF CSI data. Complex-valued NumPy array with shape (datapoints, arrays, rows, columns, subcarriers).
    """
    base_offset = (csi_packet.HT_COEFFICIENTS_PER_CHANNEL - csi_packet.LEGACY_COEFFICIENTS_PER_CHANNEL) // 2
    primary = extract_ht20_subcarriers_from_ht40(csi_ht40, secondary_channel_relative)
    return primary[..., base_offset : base_offset + csi_packet.LEGACY_COEFFICIENTS_PER_CHANNEL]


def extract_ht20_subcarriers_from_ht40(csi_ht40: np.ndarray, secondary_channel_relative: int) -> np.ndarray:
    """
    Extract the HT20 subcarriers from HT40 CSI data.

    :param csi_ht40: The HT40 CSI data. Complex-valued NumPy array with shape (..., subcarriers).
    :param secondary_channel_relative: The relative position of the secondary channel to the primary channel. -1 for below, +1 for above.

    :return: The extracted HT20 CSI data. Complex-valued NumPy array with shape (datapoints, arrays, rows, columns, subcarriers).
    """
    # The primary channel is centered 32 tones from the bonded LO. Its outer
    # two tones lie beyond the measured HT40 range and stay zero.
    csi_ht40 = np.asarray(csi_ht40)
    count = csi_packet.HT_COEFFICIENTS_PER_CHANNEL
    primary = np.zeros(csi_ht40.shape[:-1] + (count,), dtype=csi_ht40.dtype)
    if secondary_channel_relative == -1:
        # Secondary channel is below primary channel
        primary[..., :-2] = csi_ht40[..., -(count - 2) :]
    else:
        # Secondary channel is above primary channel
        primary[..., 2:] = csi_ht40[..., : count - 2]
    return primary


def extract_lltf_subcarriers_from_ht20(csi_ht20: np.ndarray) -> np.ndarray:
    """
    Extract the LLTF subcarriers from HT20 CSI data.

    :param csi_ht20: The HT20 CSI data. Complex-valued NumPy array with shape (..., subcarriers).

    :return: The extracted LLTF CSI data. Complex-valued NumPy array with shape (datapoints, arrays, rows, columns, subcarriers).
    """
    start_index = (csi_packet.HT_COEFFICIENTS_PER_CHANNEL - csi_packet.LEGACY_COEFFICIENTS_PER_CHANNEL) // 2

    return csi_ht20[..., start_index : start_index + csi_packet.LEGACY_COEFFICIENTS_PER_CHANNEL]


def get_frequencies_ht40(primary_channel: int, secondary_channel: int) -> np.ndarray:
    """
    Returns the frequencies of the subcarriers in an HT40 2.4GHz WiFi channel.
    :param primary_channel: The primary channel number.
    :param secondary_channel: The secondary channel number.
    :return: The frequencies of the subcarriers, in Hz, NumPy array.
    """
    center_ht40 = get_center_frequency(primary_channel, secondary_channel)
    return center_ht40 + csi_packet.get_csi_format_subcarrier_indices("ht40") * constants.WIFI_SUBCARRIER_SPACING


def get_center_frequency(primary_channel: int, secondary_channel: int | None = None):
    """
    Returns the RF center frequency for the provided WiFi channel configuration.

    If only ``primary_channel`` is given, this returns the center frequency of that
    20 MHz channel. If ``secondary_channel`` is also given, this returns the center
    frequency halfway between primary and secondary, which corresponds to the HT40 LO.

    :param primary_channel: The primary WiFi channel number.
    :param secondary_channel: The secondary WiFi channel number. If omitted or equal
        to ``primary_channel``, the 20 MHz channel center is returned.
    :return: Center frequency in Hz.
    """
    if secondary_channel is not None and secondary_channel != primary_channel:
        # The secondary channel lies 20 MHz from the primary. Channel 14 has no bonded neighbour, so the number only gives the side.
        return get_center_frequency(primary_channel) + (10e6 if secondary_channel > primary_channel else -10e6)
    # Channel 14 is 12 MHz above channel 13.
    if primary_channel == 14:
        return 2484e6
    return constants.WIFI_CHANNEL1_FREQUENCY + constants.WIFI_CHANNEL_SPACING * (primary_channel - 1)


def get_frequencies_ht20(channel: int) -> np.ndarray:
    """
    Returns the frequencies of the subcarriers in an 2.4GHz 802.11n 20MHz wide WiFi channel.

    :param primary_channel: The primary channel number (= primary channel, but there is only one channel).
    :return: The frequencies of the subcarriers, in Hz, NumPy array.
    """
    center_ht20 = get_center_frequency(channel)
    return center_ht20 + csi_packet.get_csi_format_subcarrier_indices("ht20") * constants.WIFI_SUBCARRIER_SPACING


def get_frequencies_he20(channel: int) -> np.ndarray:
    """
    Returns the frequencies of the subcarriers in a 2.4 GHz 802.11ax HE20 channel.

    The raw HE-LTF reported by the ESP32-C61 covers subcarrier indices ``-122..122``,
    where ``-1, 0, 1`` are invalid / null tones.

    :param channel: The primary channel number.
    :return: The frequencies of the HE20 subcarriers, in Hz, NumPy array.
    """
    center_he20 = get_center_frequency(channel)
    return center_he20 + csi_packet.get_csi_format_subcarrier_indices("he20").astype(np.float64) * (constants.WIFI_SUBCARRIER_SPACING / 4.0)


def get_frequencies_lltf(channel: int) -> np.ndarray:
    """
    Returns the frequencies of the subcarriers in an 2.4GHz 802.11g 20MHz wide WiFi channel.

    :param primary_channel: The primary channel number (= primary channel, but there is only one channel).
    :return: The frequencies of the subcarriers, in Hz, NumPy array.
    """
    center_lltf = get_center_frequency(channel)
    return center_lltf + csi_packet.get_csi_format_subcarrier_indices("lltf") * constants.WIFI_SUBCARRIER_SPACING


def get_csi_sto_correction_frequencies(csi_format: str, secondary_channel_relative: int = 0) -> tuple[np.ndarray, np.ndarray]:
    """
    Return the baseband frequency grid on which CSI of a format is STO-corrected.

    :meth:`CSICluster.deserialize_csi_*` applies its timestamp-based STO
    correction on a format-specific baseband subcarrier grid. Any code that
    estimates or synthesizes per-antenna phase slopes on deserialized CSI (in
    particular :func:`estimate_phase_time_offsets`) must use the exact same
    grid. For L-LTF and HT20 the grid is referenced to the receiver LO center
    (the HT40 mid-frequency in 40 MHz mode) and HT40 is natively LO-centered.
    HE20 uses a primary-channel-centered grid. Since HE20 cannot be received
    with channel bonding, that always coincides with the LO center.

    :param csi_format: One of ``"lltf"``, ``"ht20"``, ``"ht40"``, ``"he20"``.
    :param secondary_channel_relative: Relative position of the secondary
        channel: ``-1`` for HT40 below, ``+1`` for HT40 above, ``0`` for none.
    :return: Tuple of baseband frequencies in Hz (one per subcarrier) and a
        boolean validity mask (False for gap / invalid subcarriers that carry
        no usable CSI, e.g. the HT40 gap).
    """
    indices = csi_packet.get_csi_format_subcarrier_indices(csi_format).astype(np.float64)
    valid = np.ones(len(indices), dtype=bool)

    if csi_format in ("lltf", "ht20"):
        indices = indices - secondary_channel_relative * int(2 * constants.WIFI_CHANNEL_SPACING / constants.WIFI_SUBCARRIER_SPACING)
        frequencies = indices * constants.WIFI_SUBCARRIER_SPACING
    elif csi_format == "ht40":
        frequencies = indices * constants.WIFI_SUBCARRIER_SPACING
        gap_start = csi_packet.HT_COEFFICIENTS_PER_CHANNEL
        valid[gap_start : gap_start + csi_packet.HT40_GAP_SUBCARRIERS] = False
    elif csi_format == "he20":
        if secondary_channel_relative != 0:
            raise ValueError("HE20 CSI is not available with channel bonding")
        frequencies = indices * (constants.WIFI_SUBCARRIER_SPACING / 4.0)
        valid[np.isin(indices, (-1.0, 0.0, 1.0))] = False
    else:
        raise ValueError(f"Unknown CSI format {csi_format!r}")

    return frequencies, valid


def estimate_phase_time_offsets(
    complete_clusters: np.ndarray,
    complete_cluster_timestamps: np.ndarray,
    subcarrier_frequencies: np.ndarray,
    valid_subcarriers: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Estimate per-antenna timing and phase offsets from calibration CSI clusters.

    This is the "first principles" view of calibration: after the receivers
    have locked, each antenna differs from the reference antenna only by a
    baseband timing offset and a constant phase offset. Both are estimated
    separately:

    1. Undo the timestamp-based STO correction that deserialization applied,
       recovering the raw per-antenna responses, and determine the STO of each
       cluster from their phase slopes across the subcarrier grid.
    2. Anchor the slopes to the hardware timestamps: the per-antenna timing
       offsets are the mean differences of the recovered packet times relative
       to the reference antenna. This makes them absolute, so they stay
       unambiguous when projected onto denser subcarrier grids (e.g. HE20)
       than the one they were measured on.
    3. Estimate the constant per-antenna phase offsets from the STO-corrected
       responses (which are stable over clusters), after removing the phase
       slope that the timing offsets explain. The timestamp epochs contained
       in the timing offsets make the raw responses rotate rapidly across
       subcarriers, so the phase must be estimated in this slope-free domain.

    The function is format-agnostic: it accepts deserialized clusters of any
    CSI format together with that format's STO-correction grid, obtained from
    :func:`get_csi_sto_correction_frequencies`. Estimating from the widest
    available band yields the most accurate timing offsets.

    :param complete_clusters: Complete calibration CSI clusters as a
        complex-valued NumPy array with shape
        ``(clusters, boards, rows, columns, subcarriers)``. These values are
        expected to come from :meth:`CSICluster.deserialize_csi_*` and are
        therefore already STO-corrected using the forwarded hardware
        timestamps.
    :param complete_cluster_timestamps: Per-sensor timestamps corresponding to
        ``complete_clusters``, in seconds, as a NumPy array with shape
        ``(clusters, boards, rows, columns)``.
    :param subcarrier_frequencies: The baseband frequency grid the clusters
        were STO-corrected on, in Hz, one entry per subcarrier. Must be
        uniformly spaced across the valid subcarriers.
    :param valid_subcarriers: Optional boolean mask marking subcarriers that
        carry usable CSI. Gap / invalid subcarriers are excluded from the
        estimation. If None, all subcarriers are used.
    :return: Tuple of per-antenna timing offsets (in seconds, real-valued) and
        phase offsets (as complex values on the unit circle), both of shape
        ``(boards, rows, columns)``, relative to antenna ``(0, 0, 0)``.
    """
    csi_sto_corrected = np.asarray(complete_clusters, dtype=np.complex64)
    frequencies = np.asarray(subcarrier_frequencies, dtype=np.float64)
    valid = np.ones(len(frequencies), dtype=bool) if valid_subcarriers is None else np.asarray(valid_subcarriers, dtype=bool)

    pair_valid = valid[:-1] & valid[1:]
    spacings = np.diff(frequencies)[pair_valid]
    spacing = float(np.mean(spacings))
    if not np.allclose(spacings, spacing, rtol=1e-6, atol=1e-3):
        raise ValueError("subcarrier_frequencies must be uniformly spaced across valid subcarriers")

    # Undo the timestamp-based STO correction from deserialization
    sto_delay_correction = np.exp(1.0j * 2 * np.pi * complete_cluster_timestamps[:, :, :, :, np.newaxis] * frequencies)
    csi_raw = np.einsum("cbras,cbras->cbras", csi_sto_corrected, sto_delay_correction)

    # Determine the STO of each cluster from the raw phase slope across the grid
    incr = (csi_raw[..., 1:] * np.conj(csi_raw[..., :-1]))[..., pair_valid]
    sto = np.angle(np.sum(incr, axis=-1)) / (2.0 * np.pi * spacing)  # in seconds

    # Now we can compute absolute timing for each cluster; anchoring the slope to
    # the hardware timestamps makes the per-antenna timing offsets absolute
    packet_times = complete_cluster_timestamps - sto

    rx_baseband_sto = packet_times[:, :, :, :] - packet_times[:, 0:1, 0:1, 0:1]
    mean_rx_baseband_sto = np.mean(rx_baseband_sto, axis=0)

    # Constant per-antenna phase offsets in the slope-free domain
    mean_response = csi_interp_eigenvec_per_subcarrier(csi_sto_corrected[..., valid])
    timing_slope = np.exp(-1.0j * 2.0 * np.pi * mean_rx_baseband_sto[..., np.newaxis] * frequencies[valid])
    residual = mean_response * np.conj(timing_slope)
    residual_sum = np.sum(residual, axis=-1)
    antenna_phase_offsets = residual_sum / np.maximum(np.abs(residual_sum), 1e-12)
    antenna_phase_offsets = antenna_phase_offsets * np.conj(antenna_phase_offsets[0:1, 0:1, 0:1] / np.abs(antenna_phase_offsets[0:1, 0:1, 0:1]))

    return mean_rx_baseband_sto, antenna_phase_offsets


def apply_phase_slope(csi_datapoints: np.ndarray, phase_slope: np.ndarray) -> None:
    """
    Adds a linear phase over the subcarriers to every datapoint, in place. A slope of
    ``-2π · subcarrier spacing · delay`` delays the datapoint, and the negated result of
    :func:`remove_mean_sto` puts the removed timing offset back.

    :param csi_datapoints: Frequency-domain CSI. The first dimension is the datapoint dimension and the last one the subcarrier dimension.
    :param phase_slope: Phase change per subcarrier in radians, one value per datapoint. The phase at the center subcarrier stays as it is.
    """
    subcarrier_range = np.arange(-csi_datapoints.shape[-1] // 2, csi_datapoints.shape[-1] // 2) + 1
    rotation = np.exp(1.0j * np.reshape(phase_slope, (-1, 1)) * subcarrier_range.reshape(1, -1))
    csi_datapoints *= rotation.reshape((csi_datapoints.shape[0],) + (1,) * (csi_datapoints.ndim - 2) + (subcarrier_range.shape[0],))


def remove_mean_sto(csi_datapoints: np.ndarray) -> np.ndarray:
    """
    Removes the mean symbol timing offset (STO) from the CSI data by estimating the STO from the phase slope across subcarriers.
    All datapoints are corrected separately.

    :param csi_datapoints: The CSI data (multiple datapoints) to remove the mean STO from, frequency-domain.
                           Complex-valued NumPy array with arbitrary shape as long as the first dimension
                           is the datapoint dimension and the last dimension is the subcarrier dimension.
    :return: The removed phase slope of every datapoint in radians per subcarrier.
             :func:`apply_phase_slope` with these values restores the timing.
    """
    # Sum over all axes except the first (datapoints) to get one phase slope per datapoint
    sum_axes = tuple(range(1, csi_datapoints.ndim))
    phase_slope = np.angle(
        np.nansum(
            csi_datapoints[..., 1:] * np.conj(csi_datapoints[..., :-1]),
            axis=sum_axes,
        )
    )
    apply_phase_slope(csi_datapoints, -phase_slope)
    return phase_slope


def shift_to_firstpeak_sync(
    csi_datapoints: np.ndarray,
    max_delay_taps=3,
    search_resolution=40,
    peak_threshold=0.1,
) -> np.ndarray:
    """
    Shifts the CSI data so that the first peak of the channel impulse response is at time 0.
    All CSI datapoints are shifted by the same amount, i.e., requires synchronized CSI.

    :param csi_datapoints: The CSI data to shift, frequency-domain. Complex-valued NumPy array with shape (datapoints, arrays, rows, columns, subcarriers).
    :param max_delay_taps: The maximum number of time taps to shift the CSI data by.
    :param search_resolution: The number of search points (granularity) to use for the time shift.
    :param peak_threshold: The threshold for the peak detection, as a fraction of the maximum peak power.

    :return: The frequency-domain CSI data with the first peak of the channel impulse response at time 0.
    """
    # Time-shift all collected CSI so that first "peak" is at time 0
    # CSI datapoints has shape (datapoints, arrays, rows, columns, subcarriers)
    shifts = np.linspace(-max_delay_taps, 0, search_resolution)
    subcarrier_range = np.arange(-csi_datapoints.shape[-1] // 2, csi_datapoints.shape[-1] // 2) + 1
    shift_vectors = np.exp(1.0j * np.outer(shifts, 2 * np.pi * subcarrier_range / csi_datapoints.shape[-1]))
    powers_by_delay = np.sum(
        np.abs(np.einsum("lbrms,ds->lbrmd", csi_datapoints, shift_vectors)) ** 2,
        axis=(1, 2, 3),
    )
    max_peaks = np.max(powers_by_delay, axis=-1)
    first_peak = np.argmax(powers_by_delay > peak_threshold * max_peaks[:, np.newaxis], axis=-1)
    shift_to_firstpeak = shift_vectors[first_peak]

    return shift_to_firstpeak[:, np.newaxis, np.newaxis, np.newaxis, :] * csi_datapoints


def coherent_average_csi(csi: np.ndarray, weights: np.ndarray = None, iterations=10, reference: int | None = None) -> np.ndarray:
    """
    Coherently combines repeated CSI observations by iteratively phase-aligning them.

    Each CSI snapshot is assumed to differ from the others mainly by a single
    global phase rotation. The algorithm alternates between two steps:
    estimating a combined CSI from the current phase offsets, and updating the
    phase offset of each snapshot to best match that combined CSI.
    The result retains relative antenna and subcarrier phases. Without
    ``reference``, its common phase depends on the packet that the algorithm
    happens to start from.

    Averages of sensors without a common clock, such as two clock groups, are
    only comparable when they are taken separately with the same ``reference``
    packet. Each result then carries the phase that its sensors measured for
    that one packet.

    :param csi: Repeated CSI observations. Complex-valued NumPy array. Can be an array with arbitrary dimensions, but the first dimension must be the number of CSI datapoints.
    :param weights: The weights to use for each CSI datapoint. If None, all datapoints are weighted equally.
    :param iterations: The number of iterations to perform. Default is 10.
    :param reference: Index of the datapoint whose common phase the result keeps. It must contain data.

    :return: A phase-aligned weighted average of the input CSI data, with the
             same shape as one CSI datapoint.
    """
    csi = np.asarray(csi)
    if csi.dtype.kind in "iu":
        csi = csi.astype(float)
    if not len(csi) or iterations < 1:
        raise ValueError("Phase alignment requires at least one packet and one iteration")
    if weights is None:
        weights = np.full(len(csi), 1 / len(csi), dtype=np.result_type(csi.real.dtype, np.float32))
    samples = csi.reshape(len(csi), -1)
    # Start on a measured packet. Averaging unaligned packets first can
    # cancel a real signal when two packets happen to have opposite phase.
    peaks = np.argmax(abs(samples), axis=1)
    strongest = samples[np.arange(len(samples)), peaks]
    anchor = np.argmax(abs(weights * strongest))
    field = samples[anchor]
    # A packet with no overlap has no relative phase measurement. Give it
    # a local reference so its arbitrary packet phase never enters the mean.
    local_phase = np.angle(strongest) - np.angle(strongest[anchor])
    for _ in range(iterations):
        overlap = np.einsum("nd,d->n", samples, field.conj())
        phases = np.where(overlap != 0, np.angle(overlap), local_phase)
        field = np.einsum("n,nd->d", weights * np.exp(-1j * phases), samples)
    if reference is not None:
        overlap = np.vdot(field, samples[reference])
        if overlap == 0:
            raise ValueError("The reference datapoint contains no data")
        field = field * (overlap / abs(overlap))
    return field.reshape(csi.shape[1:])


def csi_interp_iterative_by_array(csi: np.ndarray, weights: np.ndarray = None, iterations=10) -> np.ndarray:
    """
    Interpolates CSI data (frequency-domain or time-domain) using an iterative algorithm.
    Same as :func:`coherent_average_csi`, but assumes that second dimension of :code:`csi` is the antenna array dimension and performs the interpolation for each antenna array separately.
    """
    csi_interp = np.zeros((csi.shape[1], *csi.shape[2:]), dtype=csi.dtype)

    for b in range(csi.shape[1]):
        csi_interp[b] = coherent_average_csi(csi[:, b], weights=weights, iterations=iterations)

    return csi_interp


def csi_interp_eigenvec_per_subcarrier(csi: np.ndarray) -> np.ndarray:
    """
    Interpolates CSI data by finding the principal eigenvector of the per-subcarrier covariance matrix.
    Unlike :func:`csi_interp_eigenvec`, this function computes a separate covariance matrix for each
    subcarrier (last dimension), which preserves the frequency-domain structure of the CSI data.

    The result is scaled by the square root of the principal eigenvalue and phase-referenced to the
    first antenna element (index 0).

    :param csi: Complex-valued CSI data with shape ``(n_samples, *antenna_shape, n_subcarriers)``.
                The first dimension is the number of CSI datapoints (e.g., calibration clusters),
                the last dimension is the number of subcarriers, and any intermediate dimensions
                describe the antenna array geometry.
    :return: Interpolated CSI data with shape ``(*antenna_shape, n_subcarriers)``.
    """
    antenna_shape = csi.shape[1:-1]
    n_subcarriers = csi.shape[-1]

    # Flatten antenna dimensions: (n_samples, n_antennas, n_subcarriers)
    csi_flat = csi.reshape(csi.shape[0], -1, n_subcarriers)

    # Per-subcarrier covariance matrix: (n_subcarriers, n_antennas, n_antennas)
    R = np.einsum("nas,nbs->sab", csi_flat, np.conj(csi_flat))

    # Eigendecomposition, sort by eigenvalue magnitude (descending)
    eigvals, eigvecs = np.linalg.eig(R)
    idx = np.argsort(np.abs(eigvals), axis=1)[:, ::-1]
    eigvals = np.take_along_axis(eigvals, idx, axis=1)
    eigvecs = np.take_along_axis(eigvecs, idx[:, np.newaxis, :], axis=2)

    # Extract principal eigenvector and eigenvalue
    principal_eigenvectors = eigvecs[:, :, 0]
    principal_eigenvalues = eigvals[:, 0]

    # Scale by sqrt of eigenvalue and use antenna 0 as phase reference
    result_flat = np.sqrt(principal_eigenvalues)[:, np.newaxis] * principal_eigenvectors * np.exp(-1.0j * np.angle(principal_eigenvectors[:, 0][:, np.newaxis]))

    # Swap from (n_subcarriers, n_antennas) to (n_antennas, n_subcarriers) and reshape
    result_flat = np.swapaxes(result_flat, 0, 1)
    return result_flat.reshape(antenna_shape + (n_subcarriers,))


def csi_interp_eigenvec(csi: np.ndarray, weights: np.ndarray = None) -> np.ndarray:
    """
    Interpolates CSI data (frequency-domain or time-domain) by finding the principal eigenvector of the covariance matrix.

    :param csi: Repeated CSI observations. Complex-valued NumPy array. Can be an array with arbitrary dimensions, but the first dimension must be the number of CSI datapoints.
    :param weights: The weights to use for each CSI datapoint. If None, all datapoints are weighted equally.
    """
    if weights is None:
        weights = np.ones(len(csi)) / len(csi)

    csi_shape = csi.shape[1:]
    csi = np.reshape(csi, (csi.shape[0], -1))
    R = np.einsum("n,na,nb->ab", weights, csi, np.conj(csi))

    # eig is faster than eigh for small matrices like the one here
    w, v = np.linalg.eig(R)
    principal = np.argmax(w)

    return np.reshape(v[:, principal], csi_shape)


def fit_complex_sinusoid(csi_data: np.ndarray) -> np.ndarray:
    r"""
    Fit a complex sinusoid (amplitude, phase offset, and linear phase slope) to CSI data
    along the subcarrier axis (last dimension).

    Each antenna's frequency response over a reference channel is modeled as:

    .. math::

        H[k] = A \cdot \exp\!\bigl(j\,(\varphi_0 + \omega \, k)\bigr)

    where *k* is the subcarrier index, *A* is the amplitude, :math:`\varphi_0` is the
    phase offset, and :math:`\omega` is the phase slope (proportional to propagation delay).

    The function estimates the parameters per antenna element and returns the
    reconstructed (fitted) complex sinusoid evaluated at every subcarrier index.

    :param csi_data: Complex-valued CSI array with arbitrary leading dimensions
                     (e.g. antenna geometry) and subcarriers as the last dimension.
                     Shape ``(*antenna_shape, n_subcarriers)``.
    :return: Fitted complex sinusoid with the same shape as *csi_data*.
    """
    n_subcarriers = csi_data.shape[-1]
    k = np.arange(n_subcarriers)

    # Estimate phase slope from mean phase increment between adjacent subcarriers
    phase_diff = csi_data[..., 1:] * np.conj(csi_data[..., :-1])
    omega = np.angle(np.sum(phase_diff, axis=-1))  # (*antenna_shape,)

    # Remove phase slope to estimate amplitude and phase offset
    derotated = csi_data * np.exp(-1.0j * omega[..., np.newaxis] * k)
    complex_amplitude = np.mean(derotated, axis=-1)  # A * exp(j * phi_0)

    # Reconstruct fitted sinusoid
    fitted = complex_amplitude[..., np.newaxis] * np.exp(1.0j * omega[..., np.newaxis] * k)
    return fitted


def mask_csi_by_feed(csi_data: np.ndarray, rf_switch_states: np.ndarray, desired_feed: sensor.RFSwitchState) -> np.ndarray | None:
    """
    Mask the CSI data by the RF switch state, i.e., set the CSI data to 0 for all datapoints where the RF switch state is not the desired feed.
    Also applies scaling to the remaining datapoints to account for the fact that only a fraction of the datapoints are kept, so that the overall power level is preserved.

    :param csi_data: The CSI data to mask. Complex-valued NumPy array with shape (datapoints, ..., subcarriers), usually (datapoints, arrays, rows, columns, subcarriers).
    :param rf_switch_states: The RF switch states for each antenna and datapoint. NumPy array with shape (datapoints, ...), usually (datapoints, arrays, rows, columns).
    :param desired_feed: The desired RF switch state to keep.

    :return: The masked CSI data. Complex-valued NumPy array with the same shape as the input CSI data. Returns None if no datapoints have the desired RF switch state for any antenna.
    """
    mask = rf_switch_states == desired_feed
    mask_count = np.sum(mask, axis=0)
    datapoint_count = csi_data.shape[0]
    if np.any(mask_count == 0):
        return None
    return csi_data * mask[..., np.newaxis] * datapoint_count / mask_count[np.newaxis, ..., np.newaxis]


def estimate_channel_by_feed(csi_data, rf_switch_state, *, iterations=5) -> np.ndarray | None:
    """Align repeated CSI packets and return both feeds per antenna.

    Packet phase is common across subcarriers after correcting timing. A
    single-feed antenna can help align packets, even though its own H/V
    field cannot be recovered. The result is zero on unpaired antennas,
    or None if no connected group covers both feeds on at least two antennas.
    """
    present = np.any(np.isfinite(csi_data) & (csi_data != 0), axis=-1)
    routes = (rf_switch_state[..., None] == (2, 3)) & present[..., None]
    group = _paired_packet_group(routes.reshape(len(routes), -1))
    if group is None:
        return None
    packets, paired = group
    if not packets.all():
        routes, csi_data = routes[packets], csi_data[packets]
    valid = routes[..., None, :] & np.isfinite(csi_data[..., None])
    separated = np.where(valid, csi_data[..., None], 0)
    field, _ = _align_fields(separated.reshape(len(routes), -1), valid.reshape(len(routes), -1), fit_gain=False, iterations=iterations)
    averaged = field.reshape(separated.shape[1:])
    averaged.reshape(len(paired), -1)[~paired] = 0
    return averaged


def separate_feeds(csi_data: np.ndarray, rf_switch_state: np.ndarray) -> np.ndarray | None:
    """
    Separate the CSI data by antenna feeds (R/L) based on the RF switch states.
    Also takes care of scaling the CSI data for each feed to account for the fact that only a fraction of the datapoints are kept for each feed, so that the overall power level is preserved.
    Missing measurements for a feed (i.e., half of all measurements) are filled with zeros.

    :param csi_data: The CSI data to separate. Complex-valued NumPy array with shape (datapoints, ..., subcarriers), usually (datapoints, arrays, rows, columns, subcarriers).
    :param rf_switch_state: The RF switch states for each antenna and datapoint. NumPy array with shape (datapoints, ...), usually (datapoints, arrays, rows, columns).

    :return: The separated CSI data. Complex-valued NumPy array with shape (datapoints, ..., subcarriers, 2), where the last dimension corresponds to the R/L feeds. Returns None if no datapoints have the desired RF switch state for any antenna.
    """
    csi_r = mask_csi_by_feed(csi_data, rf_switch_state, sensor.RFSwitchState.SENSOR_RFSWITCH_ANTENNA_R)
    csi_l = mask_csi_by_feed(csi_data, rf_switch_state, sensor.RFSwitchState.SENSOR_RFSWITCH_ANTENNA_L)

    if csi_r is None or csi_l is None:
        return None

    # Separate CSI by feed using element-wise multiplication (zeros where mask is False)
    return np.stack([csi_r, csi_l], axis=-1)  # (D, ..., S, 2), usually (D, B, M, N, S, 2)

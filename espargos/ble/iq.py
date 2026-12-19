"""Aligned packet IQ and relative channel response across the BLE bandwidth.

BLE carries no OFDM subcarriers. Frequency bins here estimate the channel ratio
against a received copy of the same packet. They are not decoded WiFi-like CSI.
"""

from dataclasses import dataclass
import numpy as np
from .processing import BLEPhase, waveform, align_waveforms, _interpolate
from .packet import CLOCK_HZ, CLOCK_PERIOD, channel_frequency
from espargos.hardware import gain_phase_calibration


@dataclass(frozen=True)
class BLEPacketIQ:
    """Full usable packet samples in (board, row, column, sample) order.

    Each antenna's complex waveform in ``samples`` shares a time axis at
    ``sample_rate`` samples per second. Missing samples are NaN. Phase is
    relative within a packet and can change between packets.

    ``reference_position`` gives the (board, row, column) used for alignment.
    ``delays`` gives each antenna's offset in samples and ``coherence`` measures
    its waveform agreement with the reference. Frequencies are in hertz.
    """

    samples: np.ndarray
    sample_rate: float
    frequency: float
    if_hz: float
    delays: np.ndarray
    coherence: np.ndarray
    reference_position: tuple
    bandwidth: float = 1e6

    @property
    def valid(self) -> np.ndarray:
        """Boolean mask of antennas with at least one usable sample."""
        return np.any(np.isfinite(self.samples), axis=-1)

    def corrected(self, model) -> "BLEPacketIQ":
        """Apply the shared receiver phase/delay and PCB reference-path model.

        The native taps were conjugated, so an FFT bin at f corresponds to RF
        frequency center-f. Zero padding avoids wrapping delayed edge samples.
        """
        from dataclasses import replace

        samples = np.full_like(self.samples, np.nan + 1j * np.nan)
        corrections = {}
        for position in np.ndindex(self.samples.shape[:-1]):
            indices = np.flatnonzero(np.isfinite(self.samples[position]))
            if not len(indices):
                continue
            start, end = indices[0], indices[-1] + 1
            nfft = 1 << int(end - start + 32).bit_length()
            if nfft not in corrections:
                frequencies = self.frequency - np.fft.fftfreq(nfft, 1 / self.sample_rate)
                corrections[nfft] = model.phase_time_correction(frequencies)
            correction = corrections[nfft][position]
            padded = np.pad(self.samples[position][start:end], (16, nfft - (end - start) - 16))
            values = np.fft.ifft(np.fft.fft(padded) * correction)[16 : 16 + end - start]
            samples[position][start:end] = values
        return replace(self, samples=samples)

    def channel_response(self, nfft=128, *, correct_timing=True) -> "BLEChannelResponse":
        """Estimate relative channel response across the occupied BLE bandwidth."""
        return channel_response(self, nfft, correct_timing=correct_timing)

    def phase(self) -> BLEPhase:
        """Estimate relative phase and RMS amplitude per antenna from the aligned packet."""

        reference = self.samples[self.reference_position]
        overlap = np.isfinite(self.samples) & np.isfinite(reference)
        products = np.sum(np.where(overlap, self.samples * reference.conj(), 0), axis=-1)
        valid = self.valid & (abs(products) > 0)
        vector = np.divide(products, abs(products), out=np.full(products.shape, np.nan + 1j * np.nan), where=valid)
        if np.any(valid):
            vector *= np.conj(vector[valid][0])
        power = np.sum(np.where(np.isfinite(self.samples), abs(self.samples) ** 2, 0), axis=-1)
        count = np.sum(np.isfinite(self.samples), axis=-1)
        amplitude = np.sqrt(np.divide(power, count, out=np.full(count.shape, np.nan), where=count > 0))
        return BLEPhase(vector, self.coherence, valid, amplitude)

    def covariance(self) -> tuple[np.ndarray, np.ndarray]:
        """Spatial second moments and sample counts, retaining every usable pair.

        Rows and columns follow the sensors in board, row and column order.
        """
        samples = self.samples.reshape(np.prod(self.samples.shape[:-1]), self.samples.shape[-1])
        from espargos.beamforming import SpatialMeasurement, MeasurementAxes

        axes = MeasurementAxes(range(len(samples)), (self.frequency,), 0)
        estimate = SpatialMeasurement.from_samples(axes, samples[None])
        counts = estimate.pair_counts[0]
        return np.nan_to_num(estimate.covariance()[0]), counts.copy()


@dataclass(frozen=True)
class BLEChannelResponse:
    """Channel estimates relative to the reference antenna for one packet.

    The last axis of ``response`` and ``coherence`` indexes ``offsets_hz``
    relative to the channel center. The first three axes are board, row
    and column. Bins with insufficient reference power have a NaN response.
    ``sample_counts`` gives the overlap with the reference in samples per antenna.
    """

    offsets_hz: np.ndarray
    response: np.ndarray
    coherence: np.ndarray
    sample_counts: np.ndarray

    def group_delay(self, *, minimum_coherence=0.8, window=5) -> np.ndarray:
        """Relative group delay in seconds from a local phase-slope fit.

        Unwrap only contiguous supported bins. Missing/low-coherence bins stay
        NaN rather than joining unrelated phase branches across spectral nulls.
        The received reference defines zero delay, not absolute time of flight.
        """
        if window < 3 or window % 2 != 1:
            raise ValueError("Group-delay window must be odd and at least three")
        result = np.full(self.response.shape, np.nan)
        for position in np.ndindex(self.response.shape[:-1]):
            h, quality = self.response[position], self.coherence[position]
            valid = np.isfinite(h) & (abs(h) > 0) & (quality >= minimum_coherence)
            indices = np.flatnonzero(valid)
            for run in np.split(indices, np.flatnonzero(np.diff(indices) != 1) + 1):
                if len(run) < 3:
                    continue
                phase = np.unwrap(np.angle(h[run]))
                for j, index in enumerate(run):
                    section = slice(max(0, j - window // 2), min(len(run), j + window // 2 + 1))
                    bins = run[section]
                    if len(bins) < 3:
                        continue
                    f, w = self.offsets_hz[bins], quality[bins]
                    f = f - np.average(f, weights=w)
                    result[position][index] = -np.sum(w * f * phase[section]) / (2 * np.pi * np.sum(w * f * f))
        return result


def _clock_delay(reference, other, offsets, anchor, key, sps):
    ticks = offsets[key] - offsets[anchor] - (other.sample_ticks - reference.sample_ticks)
    ticks = (ticks + CLOCK_PERIOD / 2) % CLOCK_PERIOD - CLOCK_PERIOD / 2
    return ticks * (sps * 1e6 / CLOCK_HZ)


def align_packet_iq(cluster, clock_offsets=None) -> BLEPacketIQ:
    """Align each capture once and retain its full valid packet interval."""
    packets = {(b, a): p for b in range(cluster.shape[0]) for a in range(8) if (p := cluster.get_packet(b, a)) is not None}
    if clock_offsets is not None:
        packets = {key: p for key, p in packets.items() if key in clock_offsets and p.sample_ticks is not None}
    anchors = sorted(key for key, p in packets.items() if p.qualified and p.rx_gain is not None)
    if not anchors:
        packet = cluster.packet
        return BLEPacketIQ(
            np.full((*cluster.shape, 0), np.nan + 1j * np.nan, np.complex64),
            packet.sample_rate,
            channel_frequency(packet.channel),
            packet.if_hz,
            np.full(cluster.shape, np.nan),
            np.full(cluster.shape, np.nan),
            (0, 0, 0),
            2e6 if packet.phy == 1 else 1e6,
        )
    anchor = anchors[0]
    packet = packets[anchor]
    if packet.phy not in (0, 1, 2):
        raise ValueError("BLE packet IQ processing supports LE1M, LE2M and LE Coded")
    length = packet.prefix[1]
    waves = {key: waveform(p, packet.phy, length, coding=getattr(packet, "coding", 0)) for key, p in packets.items() if p.rx_gain is not None}
    usable = [key for key in anchors if waves[key].end > waves[key].begin]
    if usable:
        anchor = usable[0]
    reference = waves[anchor]
    if reference.end <= reference.begin:
        return BLEPacketIQ(
            np.full((*cluster.shape, 0), np.nan + 1j * np.nan, np.complex64),
            reference.sps * 1e6,
            channel_frequency(packet.channel),
            reference.if_hz,
            np.full(cluster.shape, np.nan),
            np.full(cluster.shape, np.nan),
            cluster.get_sensor_position(*anchor),
            2e6 if packet.phy == 1 else 1e6,
        )

    def fit_to(anchor):
        reference = waves[anchor]
        fits = {anchor: (0.0, 1.0)}
        for key, wave in waves.items():
            if key != anchor:
                fit = align_waveforms(reference, wave, recovery=not packets[key].crc_valid)
                if fit is not None:
                    fits[key] = (fit.delay, fit.coherence)
        return fits

    if clock_offsets is None:
        fits = fit_to(anchor)
    else:
        fits = {anchor: (0.0, 1.0)}
        for key, wave in waves.items():
            if key == anchor or wave.end <= wave.begin or wave.sps != reference.sps:
                continue
            d = _clock_delay(packets[anchor], packets[key], clock_offsets, anchor, key, reference.sps)
            if max(reference.begin, wave.begin - d) < min(reference.end, wave.end - d):
                fits[key] = (d, np.nan)
    if clock_offsets is None and len(fits) == 1 and len(usable) >= 3:
        # Occasionally the first sensor captures an unrelated burst in its IQ
        # window. Try one qualified alternative near the typical packet end.
        candidates = [key for key in usable if key != anchor]
        median_end = np.median([waves[key].end for key in candidates])
        backup = min(candidates, key=lambda key: abs(waves[key].end - median_end))
        alternative = fit_to(backup)
        if len(alternative) > 1:
            anchor, fits = backup, alternative
            reference = waves[anchor]
    delays = np.full(cluster.shape, np.nan)
    coherence = np.full(cluster.shape, np.nan)
    # Union of usable intervals. Pairwise covariance uses each pair's actual
    # overlap, so a late trigger on one sensor does not trim every other sensor.
    start = min(int(np.ceil(max(waves[key].begin, 8) - d)) for key, (d, _) in fits.items())
    end = max(int(np.floor(min(waves[key].end, len(waves[key].samples) - 9) - d)) for key, (d, _) in fits.items())
    grid = np.arange(start, end)
    samples = np.full((*cluster.shape, len(grid)), np.nan + 1j * np.nan, np.complex64)
    rate = reference.sps * 1e6
    for key, (delay, quality) in fits.items():
        position = cluster.get_sensor_position(*key)
        delays[position], coherence[position] = delay, quality
        wave = waves[key]
        p = packets[key]
        t = grid + delay
        mask = (t >= max(wave.begin, 8)) & (t < min(wave.end, len(wave.samples) - 9))
        if not mask.any():
            continue
        aligned = _interpolate(wave.samples, t[mask][0], np.count_nonzero(mask))
        aligned *= np.exp(2j * np.pi * wave.if_hz / rate * delay)
        aligned = gain_phase_calibration.apply(aligned.conj(), p.rx_gain) * 10 ** (-p.rx_gain / 20)
        samples[position][mask] = aligned
    if clock_offsets is not None:
        # Measure coherence on the aligned samples themselves. Timing never
        # depends on the signal strength or on an optimization over trial lags.
        ref = samples[cluster.get_sensor_position(*anchor)]
        for key in fits:
            if key == anchor:
                continue
            pos = cluster.get_sensor_position(*key)
            other = samples[pos]
            common = np.isfinite(ref) & np.isfinite(other)
            x, y = ref[common], other[common]
            norm = np.sqrt(np.vdot(x, x).real * np.vdot(y, y).real)
            coherence[pos] = abs(np.vdot(x, y)) / norm if norm > 0 else 0
            if len(x) < 48 * reference.sps or coherence[pos] < (0.85 if packets[key].crc_valid else 0.9):
                samples[pos] = np.nan
    return BLEPacketIQ(samples, rate, channel_frequency(packet.channel), reference.if_hz, delays, coherence, cluster.get_sensor_position(*anchor), 2e6 if packet.phy == 1 else 1e6)


def channel_response(iq, nfft=128, *, correct_timing=True) -> BLEChannelResponse:
    """Welch cross-spectral channel ratio over the occupied BLE band.

    Every usable sample belongs to a segment, including the final short segment.
    Empty spectrum bins stay NaN. Turning timing correction off restores capture
    delay slopes and the associated IF phase for diagnosis, not beamforming.
    """
    if type(nfft) is not int or nfft < 32 or nfft & (nfft - 1):
        raise ValueError("nfft must be a power of two of at least 32")
    x = iq.samples
    reference = x[iq.reference_position]
    shape = x.shape[:-1]
    cross = np.zeros((*shape, nfft), complex)
    auto = np.zeros((*shape, nfft))
    refpower = np.zeros((*shape, nfft))
    counts = np.zeros(shape, int)
    full_window = np.hamming(nfft)
    for position in np.ndindex(shape):
        valid = np.isfinite(x[position]) & np.isfinite(reference)
        indices = np.flatnonzero(valid)
        if len(indices) < 32:
            continue
        # Both valid intervals are contiguous by construction.
        start = indices[0]
        length = indices[-1] - start + 1
        full, tail = divmod(length, nfft)
        if tail == 1:  # A single trailing sample cannot provide a spectrum.
            length -= 1
            tail = 0
        segments = np.zeros((2, full + bool(tail), nfft), complex)
        for windows, samples in zip(segments, (x[position], reference)):
            windows.ravel()[:length] = samples[start : start + length]
        segments[:, :full] *= full_window
        if tail:
            segments[:, -1, :tail] *= np.hamming(tail)
        a, r = np.fft.fft(segments, axis=-1)
        cross[position] = np.sum(a * r.conj(), axis=0)
        auto[position] = np.sum(abs(a) ** 2, axis=0)
        refpower[position] = np.sum(abs(r) ** 2, axis=0)
        counts[position] = length
    offsets = -np.fft.fftshift(np.fft.fftfreq(nfft, 1 / iq.sample_rate))[::-1]
    keep = abs(offsets) <= iq.bandwidth / 2
    cross, auto, refpower = (np.fft.fftshift(a, axes=-1)[..., ::-1][..., keep] for a in (cross, auto, refpower))
    supported = refpower > np.max(refpower, axis=-1, keepdims=True) * 0.01
    response = np.divide(cross, refpower, out=np.full(cross.shape, np.nan + 1j * np.nan), where=supported & (refpower > 0))
    quality = np.divide(abs(cross) ** 2, auto * refpower, out=np.zeros(auto.shape), where=auto * refpower > 0)
    if not correct_timing:
        response *= np.exp(2j * np.pi * (iq.if_hz + offsets[keep]) * iq.delays[..., None] / iq.sample_rate)
    return BLEChannelResponse(offsets[keep], response, np.clip(quality, 0, 1), counts)

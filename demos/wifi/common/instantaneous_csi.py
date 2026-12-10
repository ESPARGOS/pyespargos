"""Plots shared by the native WiFi and WiFi IQ CSI demos."""

from demos.wifi.common.application import CSIApplication, CSIBacklogMixin, SingleCSIFormatMixin
from demos.wifi.common.delays import DelayEstimators, baseband_frequencies

from espargos.hardware.sensor import RFSwitchState
import numpy as np
import espargos
import argparse

import PyQt6.QtCharts
import PyQt6.QtCore

_DELAY_ESTIMATORS = DelayEstimators()


class InstantaneousCSI(CSIBacklogMixin, SingleCSIFormatMixin, CSIApplication):
    # Re-declare base class signal so it's visible to notify= in pyqtProperty decorators
    preambleFormatChanged = PyQt6.QtCore.pyqtSignal()

    displayModeChanged = PyQt6.QtCore.pyqtSignal()
    oversamplingChanged = PyQt6.QtCore.pyqtSignal()
    requiredAntennasChanged = PyQt6.QtCore.pyqtSignal()
    relativePhaseChanged = PyQt6.QtCore.pyqtSignal()
    delayAxisLimitChanged = PyQt6.QtCore.pyqtSignal()

    DEFAULT_CONFIG = {
        "display_mode": "frequency",  # "frequency", "timedomain", "constellation", "music", "mvdr"
        "oversampling": 4,
        "feed_filter": "all",
        "required_antennas": None,
        "relative_phase": True,
        # Remove the packet timing and reference the phase separately in every clock group.
        # Otherwise all boards share one timing and phase reference, which shows the drift between the groups.
        "align_clock_groups": True,
    }

    level_fields = ()

    def __init__(self, argv):
        # Parse command line arguments
        parser = argparse.ArgumentParser(
            description="ESPARGOS Demo: Show instantaneous CSI over subcarrier index",
            add_help=False,
        )
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(
            argv,
            argparse_parent=parser,
        )

        # Set up ESPARGOS pool and backlog
        self.initialize_pool(calibrate=not self.args.no_calib, backlog_cb_predicate=self._cluster_predicate)

        # Value range handling
        self.stable_power_minimum = None
        self.stable_power_maximum = None
        self.last_preamble_format = self._configured_preamble_format()

        self.initialize_qml(
            self.qml_file,
        )

    def _on_update_app_state(self, newcfg):
        # Handle display mode changes
        if "display_mode" in newcfg:
            self.stable_power_minimum = None
            self.stable_power_maximum = None
            self.displayModeChanged.emit()

        # Handle oversampling changes
        if "oversampling" in newcfg:
            self.stable_power_minimum = None
            self.stable_power_maximum = None
            self.oversamplingChanged.emit()

        if "required_antennas" in newcfg:
            self.requiredAntennasChanged.emit()

        if "relative_phase" in newcfg:
            self.relativePhaseChanged.emit()

        if "align_clock_groups" in newcfg:
            self.delayAxisLimitChanged.emit()

        super()._on_update_app_state(newcfg)

    def _finalize_pool_init(self, backlog_cb_predicate, calibrate):
        if self.appconfig.get("required_antennas") is None:
            self.appconfig.set({"required_antennas": int(np.prod(self.receiver.shape))})
        super()._finalize_pool_init(backlog_cb_predicate, calibrate)

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def sensorCount(self):
        return int(np.prod(self.receiver.shape))

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=requiredAntennasChanged)
    def requiredAntennas(self):
        configured = self.appconfig.get("required_antennas")
        return int(self.sensorCount if configured is None else configured)

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=delayAxisLimitChanged)
    def delayAxisLimit(self):
        """Half width of the delay axis in taps. Unaligned clock groups can be anywhere in the unambiguous range."""
        if len(self.pool.clock_groups) > 1 and not self.appconfig.get("align_clock_groups"):
            return self.subcarrierCount // 2
        return 7

    def _reference_antennas(self, valid_antennas, board_groups):
        """For every antenna, the index of the antenna that its phase is shown against: the first one of its group with data."""
        per_board = valid_antennas.size // len(self.pool.hosts)
        references = np.arange(valid_antennas.size)
        for boards in board_groups:
            members = np.concatenate([np.arange(board * per_board, (board + 1) * per_board) for board in boards])
            observed = members[valid_antennas[members]]
            if observed.size:
                references[members] = observed[0]
        return references

    def _cluster_predicate(self, cluster):
        completion = cluster.completion
        return bool(np.sum(completion) >= self.requiredAntennas)

    @PyQt6.QtCore.pyqtProperty(str, constant=False, notify=displayModeChanged)
    def displayMode(self):
        return self.appconfig.get("display_mode")

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=oversamplingChanged)
    def oversampling(self):
        return self.appconfig.get("oversampling")

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=relativePhaseChanged)
    def relativePhase(self):
        return bool(self.appconfig.get("relative_phase"))

    # Mapping from config string to RFSwitchState
    FEED_FILTER_MAP = {
        "R": RFSwitchState.SENSOR_RFSWITCH_ANTENNA_R,
        "L": RFSwitchState.SENSOR_RFSWITCH_ANTENNA_L,
        "ref": RFSwitchState.SENSOR_RFSWITCH_REFERENCE,
        "iso": RFSwitchState.SENSOR_RFSWITCH_ISOLATION,
    }

    @PyQt6.QtCore.pyqtProperty(int, constant=False, notify=preambleFormatChanged)
    def subcarrierCount(self):
        return espargos.wifi.native.packet.get_csi_format_subcarrier_count(self.last_preamble_format)

    def _interpolate_axis_range(self, previous, new):
        if previous is None:
            return new
        else:
            return previous * 0.97 + new * 0.03

    # list parameters contain PyQt6.QtCharts.QLineSeries / QScatterSeries
    @PyQt6.QtCore.pyqtSlot(list, list, PyQt6.QtCharts.QValueAxis, PyQt6.QtCharts.QValueAxis)
    def updateCSI(self, powerSeries, phaseSeries, subcarrierAxis, axis):
        align = bool(self.appconfig.get("align_clock_groups"))
        if (result := self.get_backlog_csi("rf_switch_state", *self.level_fields, allow_incomplete=True, remove_global_sto=False, interpolate_gaps=False, return_format=True)) is None:
            for series in (*powerSeries, *phaseSeries):
                if series.count():
                    series.clear()
            return

        csi_key, csi_backlog, rfswitch_state, *levels = result
        if csi_key != self.last_preamble_format:
            self.last_preamble_format = csi_key
            self.preambleFormatChanged.emit()
            self.delayAxisLimitChanged.emit()

        valid_samples = np.any(np.isfinite(csi_backlog), axis=-1)
        for level in levels:
            valid_samples &= np.isfinite(level)

        display_mode = self.appconfig.get("display_mode")
        relative_phase = self.appconfig.get("relative_phase")

        # Apply feed filter if not "all"
        feed_filter = self.appconfig.get("feed_filter")
        if feed_filter != "all" and feed_filter in self.FEED_FILTER_MAP:
            target_state = self.FEED_FILTER_MAP[feed_filter]
            valid_samples &= rfswitch_state == target_state

        valid_antennas = np.any(valid_samples, axis=0).reshape(-1)
        if not np.any(valid_antennas):
            for pwr_series, phase_series in zip(powerSeries, phaseSeries):
                pwr_series.replace([])
                phase_series.replace([])
            return

        # Keep missing antennas/samples out of the coherent average while preserving
        # the original antenna layout so existing chart series keep their identity.
        csi_backlog = np.where(valid_samples[..., np.newaxis], csi_backlog, np.nan + 1.0j * np.nan)

        # Clock groups have no common phase or time base, so every group is averaged on its own.
        # The timing of each packet is removed per group and remembered.
        board_rows = [[self.pool.hosts.index(host) for host in group.hosts] for group in self.pool.clock_groups]
        packet_slopes = []
        for rows in board_rows:
            group = csi_backlog[:, rows]
            packet_slopes.append(espargos.wifi.processing.remove_mean_sto(group))
            csi_backlog[:, rows] = group

        # A packet timing offset can rotate the tones on opposite sides of DC into cancellation.
        self._interpolate_gaps(csi_key, csi_backlog)

        # Unaligned, the groups are shown as one array. Their averages are only comparable when
        # each carries the timing and phase of the same packet: the newest one that all groups received.
        received_by_all = np.all([valid_samples[:, rows].reshape(len(valid_samples), -1).any(axis=1) for rows in board_rows], axis=0)
        anchor = int(np.flatnonzero(received_by_all)[-1]) if not align and len(board_rows) > 1 and received_by_all.any() else None
        reference_antennas = self._reference_antennas(valid_antennas, board_rows if anchor is None else [list(range(len(self.pool.hosts)))])

        if display_mode == "constellation":
            axis_limit = self._constellation_axis_limit(csi_key, csi_backlog, levels)
            subcarrierAxis.setMin(-axis_limit)
            subcarrierAxis.setMax(axis_limit - 1)
            axis.setMin(-axis_limit)
            axis.setMax(axis_limit - 1)

            if relative_phase:
                for rows in board_rows:
                    observed = np.flatnonzero(valid_samples[:, rows].any(axis=0))
                    if not observed.size:
                        continue
                    group = csi_backlog[:, rows]
                    flat = group.reshape(len(group), -1, group.shape[-1])
                    reference = flat[:, observed[0], flat.shape[-1] // 2]
                    phase = np.where(np.isfinite(reference), np.angle(reference), 0)
                    csi_backlog[:, rows] = group * np.exp(-1j * phase).reshape((-1,) + (1,) * (group.ndim - 1))

            finite_samples = np.isfinite(csi_backlog)
            csi_sample_count = np.sum(finite_samples, axis=0)
            csi_constellation = np.divide(
                np.nansum(csi_backlog, axis=0),
                csi_sample_count,
                out=np.full(csi_backlog.shape[1:], np.nan + 1.0j * np.nan, dtype=csi_backlog.dtype),
                where=csi_sample_count > 0,
            )
            csi_flat = np.reshape(csi_constellation, (-1, csi_constellation.shape[-1]))
            for series, ant_csi in zip(powerSeries, csi_flat):
                series.replace([PyQt6.QtCore.QPointF(float(np.real(v)), float(np.imag(v))) for v in ant_csi if np.isfinite(v)])
            return

        filtered_datapoint_count = np.sum(valid_samples, axis=0)
        scaling = np.divide(
            csi_backlog.shape[0],
            filtered_datapoint_count,
            out=np.zeros_like(filtered_datapoint_count, dtype=np.float32),
            where=filtered_datapoint_count > 0,
        )
        csi_backlog *= scaling[..., np.newaxis]

        csi_backlog = np.nan_to_num(csi_backlog, nan=0.0)
        csi_backlog = self.scale_channel(csi_backlog, levels)

        csi_interp = np.empty_like(csi_backlog[0])
        for rows, slopes in zip(board_rows, packet_slopes):
            average = espargos.wifi.processing.coherent_average_csi(csi_backlog[:, rows], iterations=5, reference=anchor)[np.newaxis]
            if anchor is not None:
                espargos.wifi.processing.apply_phase_slope(average, slopes[anchor : anchor + 1])
            csi_interp[rows] = average[0]
        # Delay of every antenna's clock group against the common timing reference, in taps.
        group_delays = np.zeros(csi_interp.shape[:3])
        if anchor is not None:
            # One common timing reference for all boards leaves the offsets between the groups in place.
            together = csi_interp[np.newaxis]
            common_slope = espargos.wifi.processing.remove_mean_sto(together)[0]
            csi_interp = together[0]
            for rows, slopes in zip(board_rows, packet_slopes):
                group_delays[rows] = -(slopes[anchor] - common_slope) * csi_interp.shape[-1] / (2 * np.pi)
        group_delays = group_delays.reshape(-1)
        csi_flat = np.reshape(csi_interp, (-1, csi_interp.shape[-1]))

        oversampling = self.appconfig.get("oversampling")

        if display_mode in ["mvdr", "music"]:
            # The delay axis uses the same taps as the time-domain view: one tap is the inverse of the bandwidth.
            subcarriers = csi_backlog.shape[-1]
            frequencies = baseband_frequencies(csi_key, subcarriers)
            tap_s = 1 / (subcarriers * (frequencies[1] - frequencies[0]))
            estimator = _DELAY_ESTIMATORS.get(csi_key, subcarriers, method="MUSIC" if display_mode == "music" else "MVDR", resolution=200, delay_range_s=(-7 * tap_s, 7 * tap_s))
            superres_delays = estimator.delay_axis / tap_s
            # Every packet in the backlog is one look at the paths of an antenna.
            looks = np.moveaxis(csi_backlog, 0, -2).reshape(-1, csi_backlog.shape[0], subcarriers)
            superres_pdps_flat = np.zeros((len(looks), len(superres_delays)))
            for index in np.flatnonzero(valid_antennas):
                spectrum = estimator.estimate(looks[index]).spectrum
                if spectrum is not None:
                    superres_pdps_flat[index] = spectrum
            superres_pdps_flat_active = superres_pdps_flat[valid_antennas]

            power_max = np.max(superres_pdps_flat_active)
            if power_max <= 0:
                return
            superres_pdps_flat = superres_pdps_flat / power_max
            self.stable_power_minimum = 0
            self.stable_power_maximum = 1.1

            # The spectra are computed with the packet timing removed per clock group. Unaligned,
            # every group is drawn at its delay against the common reference, within the unambiguous range.
            for is_valid, pwr_series, phase_series, mvdr_pdp, group_delay in zip(valid_antennas, powerSeries, phaseSeries, superres_pdps_flat, group_delays):
                if is_valid:
                    delays = (superres_delays + group_delay + subcarriers / 2) % subcarriers - subcarriers / 2
                    order = np.argsort(delays)
                    pwr_series.replace([PyQt6.QtCore.QPointF(s, p) for s, p in zip(delays[order], mvdr_pdp[order])])
                else:
                    pwr_series.replace([])
                phase_series.replace([])
        elif display_mode == "timedomain":
            csi_flat_zeropadded = np.zeros(
                (csi_flat.shape[0], csi_flat.shape[1] * oversampling),
                dtype=np.complex64,
            )
            subcarriers = csi_flat.shape[1]
            subcarriers_zp = csi_flat_zeropadded.shape[1]
            csi_flat_zeropadded[
                :,
                subcarriers_zp // 2 - subcarriers // 2 : subcarriers_zp // 2 + subcarriers // 2 + 1,
            ] = csi_flat
            csi_flat_zeropadded = np.fft.fftshift(
                np.fft.ifft(np.fft.ifftshift(csi_flat_zeropadded, axes=-1), axis=-1),
                axes=-1,
            )
            subcarrier_range_zeropadded = (np.arange(csi_flat_zeropadded.shape[-1]) - csi_flat_zeropadded.shape[-1] // 2) / oversampling
            csi_power = csi_flat_zeropadded.shape[1] * np.abs(csi_flat_zeropadded) ** 2
            csi_power_active = csi_power[valid_antennas]
            self.stable_power_minimum = 0
            self.stable_power_maximum = self._interpolate_axis_range(self.stable_power_maximum, np.max(csi_power_active) * 1.1)

            if relative_phase:
                csi_phase_reference = csi_flat_zeropadded[reference_antennas, csi_flat_zeropadded.shape[-1] // 2]
                csi_phase = np.angle(csi_flat_zeropadded * np.exp(-1.0j * np.angle(csi_phase_reference))[:, np.newaxis])
            else:
                csi_phase = np.angle(csi_flat_zeropadded)

            for is_valid, pwr_series, phase_series, ant_pwr, ant_phase in zip(valid_antennas, powerSeries, phaseSeries, csi_power, csi_phase):
                if is_valid:
                    pwr_series.replace([PyQt6.QtCore.QPointF(s, p) for s, p in zip(subcarrier_range_zeropadded, ant_pwr)])
                    phase_series.replace([PyQt6.QtCore.QPointF(s, p) for s, p in zip(subcarrier_range_zeropadded, ant_phase)])
                else:
                    pwr_series.replace([])
                    phase_series.replace([])
        else:
            csi_power = 20 * np.log10(np.abs(csi_flat) + 0.00001)
            csi_power_active = csi_power[valid_antennas]
            self.stable_power_minimum = self._interpolate_axis_range(self.stable_power_minimum, np.min(csi_power_active) - 3)
            self.stable_power_maximum = self._interpolate_axis_range(self.stable_power_maximum, np.max(csi_power_active) + 3)
            if relative_phase:
                csi_phase_reference = csi_flat[reference_antennas, csi_flat.shape[1] // 2]
                csi_phase = np.angle(csi_flat * np.exp(-1.0j * np.angle(csi_phase_reference))[:, np.newaxis])
            else:
                csi_phase = np.angle(csi_flat)

            subcarrier_range = espargos.wifi.native.packet.get_csi_format_subcarrier_indices(csi_key)

            for is_valid, pwr_series, phase_series, ant_pwr, ant_phase in zip(valid_antennas, powerSeries, phaseSeries, csi_power, csi_phase):
                if is_valid:
                    pwr_series.replace([PyQt6.QtCore.QPointF(s, p) for s, p in zip(subcarrier_range, ant_pwr)])
                    phase_series.replace([PyQt6.QtCore.QPointF(s, p) for s, p in zip(subcarrier_range, ant_phase)])
                else:
                    pwr_series.replace([])
                    phase_series.replace([])

        axis.setMin(self.stable_power_minimum)
        axis.setMax(self.stable_power_maximum)

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=displayModeChanged)
    def timeDomain(self):
        return self.appconfig.get("display_mode") == "timedomain"

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=displayModeChanged)
    def superResolution(self):
        return self.appconfig.get("display_mode") in ["mvdr", "music"]

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=displayModeChanged)
    def constellation(self):
        return self.appconfig.get("display_mode") == "constellation"

#!/usr/bin/env python

import PyQt6.QtCore

import espargos.wifi.processing

import numpy as np

from demos.common.settings import EXPERT, Choice, Group, Number, Switch
from demos.wifi.common.wifi_transceiver_drawer import RECEIVER_SETTINGS, WiFiTransceiverDrawer
from demos.common.application import ESPARGOSApplication
from espargos.wifi.native import control as wifi_control


class CSIApplication(ESPARGOSApplication):
    """Shared configuration and format selection for applications that consume CSI."""

    preambleFormatChanged = PyQt6.QtCore.pyqtSignal()

    def _read_channel_fields(self, additional_keys, allow_incomplete):
        key = self._resolve_backlog_preamble_format(allow_incomplete=allow_incomplete)
        if key == "ht40" and self.receiverconfig.get("secondary_channel") == 0:
            self.backlog.clear()
            return None
        return key, list(self.backlog.get_multiple([key, *additional_keys]))

    def _uses_backlog(self):
        """Check if this class uses the CSIBacklogMixin."""
        return isinstance(self, CSIBacklogMixin)

    def _uses_single_csi_format(self):
        """Check if this class uses the SingleCSIFormatMixin."""
        return isinstance(self, SingleCSIFormatMixin)

    def _on_update_app_state(self, newcfg):
        if "format" in newcfg.get("packets", {}):
            if self._uses_single_csi_format():
                self._ensure_backlog_fields_for_preamble_format()
            self.preambleFormatChanged.emit()
        super()._on_update_app_state(newcfg)


class ESPARGOSWiFiApplication(CSIApplication):
    """Native WiFi CSI acquisition, receiver controls and calibration."""

    CONTROLLER_MODE = SENSOR_MODE = "wifi"

    # Formats are ordered by priority: the first format wins if sample counts tie.
    CSI_FORMATS = ("ht40", "ht20", "he20", "lltf")

    SETTINGS = {"receiver": RECEIVER_SETTINGS}

    def _create_receiver(self, owner: espargos.Pool) -> espargos.WiFiTransceiver:
        # A previous IQ demo may have left sensors outside WiFi mode.
        self.request_mode(owner)
        for board in owner.boards:
            if board.api_version[0] >= 4:
                # These demos use one channel per board. Clear overrides left
                # by an application using independently tuned sensors. A common
                # channel is kept: it is what the receiver drawer last selected.
                channels = wifi_control.get_channel_overrides(board)
                if channels["override_active"] and len(set(zip(channels["channel-primary"], channels["channel-secondary"]))) > 1:
                    wifi_control.set_channel_overrides(board, {"override_active": False})
        pool = owner.wifi
        pool.gain_phase_compensation = self.get_initial_config("receiver", "gain_phase_compensation")
        return pool

    def _create_pool_drawer(self):
        pooldrawer = WiFiTransceiverDrawer(self.pool, self.receiverconfig, self.chosen_receiver_settings(), self.schema.receiver_settings, parent=self)
        pooldrawer.settingsTakenOver.connect(self.show_note)
        pooldrawer.calibrationStarted.connect(self._on_pool_calibration_started)
        pooldrawer.calibrationFinished.connect(self._on_pool_calibration_finished)
        return pooldrawer

    def _calibrate_pool(self, calibrate: bool, additional_calibrate_args: dict) -> bool:
        complete = super()._calibrate_pool(calibrate=calibrate, additional_calibrate_args=additional_calibrate_args)
        if not calibrate:
            return complete

        try:
            self._measure_reference(duration=2)
        except espargos.CalibrationError as exc:
            error_message = str(exc)
            self.logger.error(error_message)
            self.receiverconfig.emitShowError("Initialization failed", error_message)
            return False

        return complete

    def _measure_reference(self, **settings):
        self._measuring_reference = True
        self.progressChanged.emit()
        try:
            self.pool.calibrate(espargos.WiFiReference(**settings))
        finally:
            self._measuring_reference = False
            self.progressChanged.emit()

    def _calibration_message(self):
        drawer = getattr(self, "pooldrawer", None)
        if getattr(self, "_measuring_reference", False) or (drawer and drawer.calibration_running):
            return "Measuring WiFi reference packets…"
        return ""

    def _on_pool_calibration_started(self):
        self.progressChanged.emit()
        if hasattr(self, "backlog"):
            self.backlog.apply_calibration = False
            self.backlog.clear()

    def _on_pool_calibration_finished(self, success: bool, _error_message: str):
        self.progressChanged.emit()
        if hasattr(self, "backlog"):
            self.backlog.apply_calibration = bool(success)
            self.backlog.clear()


class CSIBacklogMixin:
    """Create the CSI backlog and expose its settings to the demo."""

    backlog_delivery = "updates"

    # Values to store with every packet, besides the channel estimates
    additional_backlog_fields = ()

    storedFormatsChanged = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {
        "packets": Group(
            "Packets",
            "Which packets the demo uses, and how many it combines",
            backlog_size=Number(20, "Packets to combine", "More packets reduce noise, but react more slowly", range=(1, 128), step=1),
            exclude_11b=Switch(True, "Ignore 802.11b packets", "These slow packets have no training field for channel estimation", level=EXPERT),
        ),
    }

    def _on_update_app_state(self, newcfg):
        packets = newcfg.get("packets", {})
        if hasattr(self, "backlog"):
            if "backlog_size" in packets:
                self.backlog.size = packets["backlog_size"]
            if "exclude_11b" in packets:
                self._exclude_11b(packets["exclude_11b"])
        super()._on_update_app_state(newcfg)

    def _exclude_11b(self, exclude):
        if exclude:
            self.backlog.add_filter(espargos.exclude_11b)
        else:
            self.backlog.remove_filter(espargos.exclude_11b)

    def _stored_csi_formats(self):
        """Channel estimates that the backlog keeps of every packet."""
        if self._uses_single_csi_format():
            selected = self._preamble_format()
            return set(self.CSI_FORMATS) if selected == "auto" else {selected}
        return {"lltf", "dsss"}.intersection(self.CSI_FORMATS)

    @PyQt6.QtCore.pyqtProperty(list, notify=storedFormatsChanged)
    def storedFormats(self):
        fields = self.backlog.fields if hasattr(self, "backlog") else self._stored_csi_formats()
        return [name for name in self.CSI_FORMATS if name in fields]

    @PyQt6.QtCore.pyqtSlot(str, bool)
    def storeFormat(self, name, enabled):
        if hasattr(self, "backlog") and name in self.CSI_FORMATS:
            fields = {*self.backlog.fields, name} if enabled else {*self.backlog.fields} - {name}
            self.backlog.fields = fields.intersection(self.backlog.available_fields)
        self.storedFormatsChanged.emit()

    def _finalize_pool_init(self, backlog_cb_predicate, calibrate):
        super()._finalize_pool_init(backlog_cb_predicate, calibrate)
        fields = {*espargos.CSIBacklog.default_fields_for(self.receiver), *self.additional_backlog_fields}.difference(self.CSI_FORMATS) | self._stored_csi_formats()
        self.backlog = espargos.CSIBacklog(
            self.receiver.measurements,
            delivery=self.backlog_delivery,
            fields=fields.intersection(espargos.CSIBacklog.fields_for(self.receiver)),
            size=self.appconfig.get("packets", "backlog_size"),
            accept_when=backlog_cb_predicate,
            apply_calibration=calibrate,
        )
        if self.appconfig.get("packets", "exclude_11b"):
            self._exclude_11b(True)
        self.storedFormatsChanged.emit()
        self.pool.start_processing()


class MinAntennasMixin:
    """Use only the packets that enough antennas have received."""

    minAntennasChanged = PyQt6.QtCore.pyqtSignal()

    SETTINGS = {
        "packets": Group(
            "Packets",
            "Which packets the demo uses",
            min_antennas=Number(None, "Antennas required", "Ignore packets that fewer antennas have received", range=(1, 64), step=1, none="All antennas"),
        ),
    }

    @PyQt6.QtCore.pyqtProperty(int, constant=True)
    def sensorCount(self):
        return int(np.prod(self.receiver.shape))

    @PyQt6.QtCore.pyqtProperty(int, notify=minAntennasChanged)
    def minAntennas(self):
        chosen = self.appconfig.get("packets", "min_antennas")
        return self.sensorCount if chosen is None else min(chosen, self.sensorCount)

    def _received_by_enough(self, cluster):
        return bool(np.sum(cluster.completion) >= self.minAntennas)

    def _on_update_app_state(self, newcfg):
        if "min_antennas" in newcfg.get("packets", {}):
            self.minAntennasChanged.emit()
        super()._on_update_app_state(newcfg)


class SingleCSIFormatMixin:
    """Read the configured CSI format or select one from the available measurements."""

    SETTINGS = {
        "packets": Group(
            "Packets",
            "Which packets the demo uses",
            format=Choice(
                "auto",
                "Training field",
                "The part of the packet that the channel is measured on. Automatic uses what most packets have",
                options={"auto": "Automatic", "lltf": "L-LTF (all OFDM packets)", "ht20": "HT20 (802.11n)", "ht40": "HT40 (802.11n, 40 MHz)", "he20": "HE20 (802.11ax)"},
            ),
        ),
    }

    def _preamble_format(self):
        return self.appconfig.get("packets", "format") or "auto"

    def _ensure_backlog_fields_for_preamble_format(self):
        if not self._uses_backlog() or not hasattr(self, "backlog"):
            return

        preamble_format = self._preamble_format()
        fields = set(self.backlog.fields)
        if preamble_format == "auto":
            fields.update(self.CSI_FORMATS)
        elif preamble_format in self.CSI_FORMATS:
            fields.add(preamble_format)
        fields.intersection_update(self.backlog.available_fields)
        if fields != self.backlog.fields:
            self.backlog.fields = fields
            self.storedFormatsChanged.emit()

    def _configured_preamble_format(self, default: str = "lltf") -> str:
        preamble_format = self._preamble_format()
        return default if preamble_format == "auto" else preamble_format

    def _resolve_backlog_preamble_format(self, allow_incomplete: bool = False, default: str = "lltf") -> str:
        preamble_format = self._preamble_format()
        if preamble_format != "auto":
            return preamble_format
        if not hasattr(self, "backlog"):
            return default

        if "dsss" in self.CSI_FORMATS and "dsss" in self.backlog.fields:
            latest = self.backlog.get_latest("dsss")
            return "dsss" if latest is not None and np.isfinite(latest).any() else "lltf"

        counts = {}
        for fmt in self.CSI_FORMATS:
            try:
                count = self.backlog.count_valid_datapoints(fmt, allow_incomplete=allow_incomplete)
            except ValueError:
                count = 0
            counts[fmt] = count

        best_format = max(self.CSI_FORMATS, key=counts.get)
        return best_format if counts[best_format] > 0 else default

    @staticmethod
    def _interpolate_gaps(csi_key, csi_backlog):
        if csi_key == "ht40":
            espargos.wifi.processing.interpolate_ht40ltf_gap(csi_backlog)
        elif csi_key == "ht20":
            espargos.wifi.processing.interpolate_ht20ltf_gap(csi_backlog)
        elif csi_key == "he20":
            espargos.wifi.processing.interpolate_he20ltf_gaps(csi_backlog)

    def get_backlog_csi(self, *additional_keys: str, allow_incomplete: bool = False, remove_global_sto=True, interpolate_gaps: bool = True, return_format: bool = False) -> np.ndarray | tuple[np.ndarray, ...] | None:
        """
        Retrieve latest CSI datapoints from backlog for the selected preamble format.

        Returns None if backlog does not exist (yet), is empty, or data is otherwise unavailable.
        By default, interpolates gaps for HT20, HT40 and HE20.

        :param additional_keys: Additional backlog keys to retrieve alongside the CSI data.
        :param allow_incomplete: If True, keep CSI datapoints with at least one antenna with valid CSI and
            leave missing antennas as NaN. Otherwise only datapoints with CSI from every antenna are returned.
            Additional returned backlog fields are filtered to the same datapoints. Useful when
            the CSI cluster predicate can create incomplete clusters (timeout or accepting non-full completion state).
        :param remove_global_sto: If True, remove global STO from CSI data by re-centering the cluster on the mean STO.
            This should be true unless you want to do processing across multiple subsequent CSI datapoints where the global STO would be relevant.
        :param interpolate_gaps: Disable when the caller will interpolate after its own timing correction.
        :param return_format: If true, include the concrete preamble format used
            for this readback as the first returned tuple element.
        :return: CSI array if no additional keys, tuple of (csi, *additional) if keys specified,
                 tuple of (format, csi, *additional) if return_format is true, or None if unavailable.
        """
        if not hasattr(self, "backlog") or not self.backlog.has_data:
            return None

        try:
            snapshot = self._read_channel_fields(additional_keys, allow_incomplete)
        except ValueError as exc:
            self.logger.warning("Cannot read CSI backlog: %s", exc)
            return None
        if snapshot is None:
            return None
        csi_key, results = snapshot

        csi_backlog = results[0]

        # Apply STO removal if requested
        if remove_global_sto:
            groups = [[self.pool.hosts.index(host) for host in group.hosts] for group in self.pool.clock_groups]
            if len(groups) == 1:
                espargos.wifi.processing.remove_mean_sto(csi_backlog)
            else:
                # Independent clock groups detect a packet at different instants, so each has its own timing offset.
                for boards in groups:
                    part = csi_backlog[:, boards]
                    espargos.wifi.processing.remove_mean_sto(part)
                    csi_backlog[:, boards] = part

        if interpolate_gaps:
            self._interpolate_gaps(csi_key, csi_backlog)

        # Handle data containing NaN values (from incomplete CSI clusters)
        if np.any(np.isnan(csi_backlog)):
            # The backlog fills a packet's row as its sensors report, and a sensor can miss a packet.
            # Such rows are left out. One of them must not hold back the complete packets around it.
            finite = np.isfinite(csi_backlog.reshape(csi_backlog.shape[0], -1))
            valid_datapoints = np.any(finite, axis=1) if allow_incomplete else np.all(finite, axis=1)
            if not np.any(valid_datapoints):
                return None
            results = [result[valid_datapoints] for result in results]
            csi_backlog = results[0]

        if return_format:
            return (csi_key, *results)
        if additional_keys:
            return tuple(results)
        return csi_backlog

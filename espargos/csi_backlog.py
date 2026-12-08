#!/usr/bin/env python

"""Store selected values from completed CSI clusters.

The generic ring-buffer and filter-chain mechanics live in
:mod:`espargos.sensor_backlog`. This module describes the fields available for
CSI and translates each completed :class:`.CSICluster` into one backlog
datapoint. CSI deserialization, calibration, WiFi transmit metadata, and the concrete
packet filters remain CSI-specific.
"""

import logging
import re

import numpy as np

from .delivery import ClusterSource, deprecated
from . import csi_packet
from .sensor_backlog import BacklogField, BacklogFilter, SensorBacklog

__all__ = ["CSIBacklog", "CSIBacklogFilter", "Exclude11bFilter", "MACFilter", "source_mac_matches"]


class CSIBacklogFilter(BacklogFilter):
    """Base class for filters applied to completed CSI clusters."""

    def matches(self, clustered_csi):
        """Return whether a CSI cluster should enter the backlog."""

        raise NotImplementedError("CSIBacklogFilter subclasses must implement matches()")


def source_mac_matches(pattern):
    """Build a host accept_when matching the source MAC (hex digits without separators)."""
    return MACFilter(pattern)


class MACFilter(CSIBacklogFilter):
    """Match source MAC addresses against a regular expression."""

    def __init__(self, filter_regex):
        self._compiled_pattern = re.compile(filter_regex)

    def matches(self, clustered_csi):
        return clustered_csi.source_mac is not None and self._compiled_pattern.match(clustered_csi.source_mac) is not None


class Exclude11bFilter(CSIBacklogFilter):
    """Drop 802.11b DSSS packets."""

    def matches(self, clustered_csi):
        return not clustered_csi.is_11b


class CSIBacklog(SensorBacklog):
    """Ring buffer containing selected fields from completed CSI clusters.

    Rows follow callback order. The ``host_timestamp`` field records when the
    first antenna reported each packet, so a late antenna can make consecutive
    rows appear out of time order.

    :param receiver: CSI receiver from which clusters are collected
    :param fields: Fields to store, or ``None`` for all available fields
    :param apply_calibration: Whether to apply the receiver's CSI calibration
    :param accept_when: Select which frames enter the backlog.
    :param size: Number of datapoints retained
    """

    FIELD_SPECS = {
        "lltf": BacklogField(
            (csi_packet.LEGACY_COEFFICIENTS_PER_CHANNEL,),
            np.complex64,
            per_sensor=True,
            fill_value=np.nan,
        ),
        "ht20": BacklogField(
            (csi_packet.HT_COEFFICIENTS_PER_CHANNEL,),
            np.complex64,
            per_sensor=True,
            fill_value=np.nan,
        ),
        "ht40": BacklogField(
            (csi_packet.HT_COEFFICIENTS_PER_CHANNEL + csi_packet.HT40_GAP_SUBCARRIERS + csi_packet.HT_COEFFICIENTS_PER_CHANNEL,),
            np.complex64,
            per_sensor=True,
            fill_value=np.nan,
        ),
        "he20": BacklogField(
            (csi_packet.HE20_COEFFICIENTS_PER_CHANNEL,),
            np.complex64,
            per_sensor=True,
            fill_value=np.nan,
        ),
        "rssi": BacklogField((), np.float32, per_sensor=True, fill_value=np.nan),
        "rx_gain": BacklogField((), np.float32, per_sensor=True, fill_value=np.nan),
        "fft_gain": BacklogField((), np.float32, per_sensor=True, fill_value=np.nan),
        "cfo": BacklogField((), np.float32, per_sensor=True, fill_value=np.nan),
        "lltf_8bit_mode": BacklogField(
            (),
            np.bool_,
            per_sensor=True,
            fill_value=False,
        ),
        "rf_switch_state": BacklogField(
            (),
            np.uint8,
            per_sensor=True,
            fill_value=0,
        ),
        "timestamp": BacklogField(
            (),
            np.float64,
            per_sensor=True,
            fill_value=np.nan,
        ),
        "host_timestamp": BacklogField(
            (),
            np.float64,
            per_sensor=False,
            fill_value=np.nan,
        ),
        "mac": BacklogField(
            (6,),
            np.uint8,
            per_sensor=False,
            fill_value=0,
        ),
        "tx_timestamp": BacklogField(
            (),
            np.float64,
            per_sensor=False,
            fill_value=np.nan,
        ),
        "tx_index": BacklogField(
            (),
            np.int16,
            per_sensor=False,
            fill_value=-1,
        ),
        "tx_power": BacklogField(
            (),
            np.int16,
            per_sensor=False,
            fill_value=-1,
        ),
        "tx_rf_switch_state": BacklogField(
            (),
            np.uint8,
            per_sensor=False,
            fill_value=0,
        ),
    }

    # Retain the established metadata view for callers that enumerate fields.
    DATA_FORMATS = {
        name: {
            "shape": spec.shape,
            "per_sensor": spec.per_sensor,
            "dtype": spec.dtype,
        }
        for name, spec in FIELD_SPECS.items()
    }

    def __init__(
        self,
        receiver,
        fields=None,
        apply_calibration=True,
        callback_predicate=None,
        size=100,
        *,
        accept_when=None,
        antennas=None,
        delivery=None,
    ):
        source = receiver if isinstance(receiver, ClusterSource) else receiver.frames
        self._receiver = source.receiver
        self._apply_calibration = bool(apply_calibration)
        self._missing_calibration_warned = False
        self._callback_handle = None

        super().__init__(
            sensor_shape=source.receiver.shape,
            field_specs=self.fields_for(source.receiver),
            fields=self.default_fields_for(source.receiver) if fields is None else fields,
            size=size,
            logger=logging.getLogger("pyespargos.csi_backlog"),
        )
        self._attach(source, self._on_new_csi, receiver_argument=source is not receiver, accept_when=accept_when, antennas=antennas, delivery=delivery, callback_predicate=callback_predicate)

    @property
    def apply_calibration(self) -> bool:
        """Return whether newly received CSI is calibrated before storage."""

        return self._apply_calibration

    @apply_calibration.setter
    def apply_calibration(self, enabled: bool) -> None:
        """Enable or disable calibration of newly received CSI."""

        self._apply_calibration = bool(enabled)
        if not self._apply_calibration:
            self._missing_calibration_warned = False

    def set_callback_predicate(self, callback_predicate=None) -> None:
        deprecated("set_callback_predicate", "backlog.accept_when")
        self.accept_when = callback_predicate or (lambda c: c.expected_sensors_present)

    @property
    def accept_when(self):
        return self._callback_handle.accept_when

    @accept_when.setter
    def accept_when(self, value):
        self._callback_handle.accept_when = value

    def _deserialize_csi_field(
        self,
        clustered_csi,
        field,
        enabled_fields,
        available_property,
        deserialize_method,
        calibration_method,
        calibration,
        values,
    ) -> None:
        if field not in enabled_fields:
            return
        if not getattr(clustered_csi, available_property):
            self._logger.debug(
                "Received a CSI cluster without %s even though that backlog field is enabled",
                field,
            )
            return

        csi = getattr(clustered_csi, deserialize_method)()
        if calibration is not None:
            csi = getattr(calibration, calibration_method)(csi)
        values[field] = csi

    @classmethod
    def default_fields_for(cls, receiver):
        return getattr(type(receiver), "backlog_fields", cls.FIELD_SPECS)

    @classmethod
    def fields_for(cls, receiver):
        """Fields supplied by this CSI source."""
        fields = {k: v for k, v in cls.FIELD_SPECS.items() if k in cls.default_fields_for(receiver)}
        return fields | getattr(type(receiver), "extra_backlog_fields", {})

    def _on_new_csi(self, clustered_csi):
        """Translate one accepted CSI cluster into a backlog datapoint."""

        if not clustered_csi.completion.any() or not self._passes_filters(clustered_csi):
            return

        calibration = None
        if self._apply_calibration:
            if hasattr(self._receiver, "calibration_for"):
                calibration = self._receiver.calibration_for(clustered_csi)
                if calibration is None:
                    return
            else:
                calibration = self._receiver.calibration
        if self._apply_calibration and calibration is None:
            if not self._missing_calibration_warned:
                self._logger.warning("Skipping CSI backlog datapoints while calibration is enabled but the receiver has no calibration")
                self._missing_calibration_warned = True
            return
        self._missing_calibration_warned = False

        fields = self.fields
        values = {}

        if "timestamp" in fields:
            values["timestamp"] = clustered_csi.sensor_timestamps
        if "host_timestamp" in fields:
            values["host_timestamp"] = clustered_csi.host_timestamp

        if "lltf" in fields and (lltf := clustered_csi.lltf).valid_count:
            coefficients = lltf.coefficients
            values["lltf"] = calibration.apply_lltf(coefficients) if calibration is not None else coefficients
        self._deserialize_csi_field(
            clustered_csi,
            "ht20",
            fields,
            "has_ht20ltf",
            "deserialize_csi_ht20ltf",
            "apply_ht20",
            calibration,
            values,
        )
        self._deserialize_csi_field(
            clustered_csi,
            "ht40",
            fields,
            "has_ht40ltf",
            "deserialize_csi_ht40ltf",
            "apply_ht40",
            calibration,
            values,
        )
        self._deserialize_csi_field(
            clustered_csi,
            "he20",
            fields,
            "has_he20ltf",
            "deserialize_csi_he20ltf",
            "apply_he20",
            calibration,
            values,
        )

        metadata_properties = {
            "rssi": "rssi",
            "rx_gain": "rx_gain",
            "fft_gain": "fft_gain",
            "cfo": "cfo",
            "lltf_8bit_mode": "lltf_8bit_mode",
            "rf_switch_state": "rf_switch_state",
        }
        for field, property_name in metadata_properties.items():
            if field in fields:
                values[field] = getattr(clustered_csi, property_name)

        if "mac" in fields and clustered_csi.source_mac is not None:
            mac_string = clustered_csi.source_mac
            mac = np.asarray(
                [int(mac_string[index : index + 2], 16) for index in range(0, len(mac_string), 2)],
                dtype=np.uint8,
            )
            if mac.shape != (6,):
                raise ValueError(f"Unexpected CSI source MAC {mac_string!r}")
            values["mac"] = mac

        tx_fields = {
            "tx_timestamp",
            "tx_index",
            "tx_power",
            "tx_rf_switch_state",
        }
        if fields & tx_fields and clustered_csi.has_tx_report:
            tx_report = clustered_csi.tx_report
            if "tx_timestamp" in fields:
                values["tx_timestamp"] = tx_report.get_hardware_tx_timestamp_ns() / 1e9
            if "tx_index" in fields:
                values["tx_index"] = clustered_csi.tx_index
            if "tx_power" in fields:
                values["tx_power"] = tx_report.tx_power
            if "tx_rf_switch_state" in fields:
                values["tx_rf_switch_state"] = tx_report.rf_switch_state

        self._deserialize_csi_field(clustered_csi, "dsss", fields, "is_11b", "deserialize_csi_dsss", "apply_dsss", calibration, values)
        if "spatial_csi" in fields:
            measurement = clustered_csi.spatial_csi
            if measurement is not None:
                values["spatial_csi"] = calibration.apply_spatial(measurement) if calibration else measurement
        if "iq_packets" in fields:
            values["iq_packets"] = clustered_csi.iq_packets

        self.append_datapoint(values, cluster=clustered_csi)

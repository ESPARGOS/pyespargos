#!/usr/bin/env python

"""Store synchronized IQ chunk clusters in a ring buffer.

The generic ring-buffer and filter-chain mechanics live in
:mod:`espargos.delivery.backlog`. This module describes the fields available for
IQ snapshots and translates each delivered :class:`.IQCluster` into one
backlog datapoint, the IQ counterpart of :class:`espargos.CSIBacklog`.

The raw time-domain samples are stored uncalibrated. The calibration is a
per-frequency correction. Apply it to a delivered cluster with
:meth:`espargos.iq.rx.receiver.IQReceiver.apply_calibration`.
"""

import logging

import numpy as np

from espargos.delivery.backlog import BacklogField, SensorBacklog

from .cluster import CHUNK_SAMPLES, IQCluster

__all__ = ["IQBacklog"]


class IQBacklog(SensorBacklog):
    """Ring buffer containing selected fields from delivered IQ clusters.

    :param source: IQ receiver from which clusters are collected
    :param fields: Fields to store, or ``None`` for all available fields
    :param accept_when: Select which IQ clusters enter the backlog.
    :param size: Number of datapoints retained
    """

    FIELD_SPECS = {
        "iq": BacklogField(
            (CHUNK_SAMPLES,),
            np.complex64,
            per_sensor=True,
            fill_value=np.nan,
        ),
        "chunk_index": BacklogField((), np.int64, per_sensor=False, fill_value=-1),
        "host_timestamp": BacklogField((), np.float64, per_sensor=False, fill_value=np.nan),
        "sample_rx_gain": BacklogField((CHUNK_SAMPLES,), np.uint8, per_sensor=True, fill_value=0xFF),
    }

    def __init__(
        self,
        source,
        fields=None,
        *,
        size=100,
        accept_when=None,
        sensors=None,
        delivery="updates",
    ):
        if source.cluster_type is not IQCluster:
            raise ValueError('IQBacklog stores chunks. Use measurements["interval"] or measurements["signal"].chunks')
        super().__init__(
            sensor_shape=source.receiver.shape,
            field_specs=self.FIELD_SPECS,
            fields=fields,
            size=size,
            logger=logging.getLogger("pyespargos.iq.rx.backlog"),
        )
        self._attach(source, self._on_new_cluster, accept_when=accept_when, sensors=sensors, delivery=delivery)

    def _on_new_cluster(self, iq_cluster):
        """Translate one delivered IQ cluster into a backlog datapoint."""

        if not self._passes_filters(iq_cluster):
            return

        fields = self.fields
        values = {}
        if "iq" in fields:
            values["iq"] = iq_cluster.iq
        if "chunk_index" in fields:
            # Chunks of a Signal capture are associated by a wide synthetic key. Its low word is the chunk's offset in the capture.
            index = iq_cluster.chunk_index
            values["chunk_index"] = index if index < 1 << 63 else index & 0xFFFFFFFF
        if "host_timestamp" in fields:
            values["host_timestamp"] = iq_cluster.host_timestamp
        if "sample_rx_gain" in fields:
            values["sample_rx_gain"] = iq_cluster.sample_rx_gain
        self.append_datapoint(values, cluster=iq_cluster)

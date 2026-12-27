#!/usr/bin/env python
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from dataclasses import replace

from PyQt6.QtCore import QPointF, pyqtSlot
from espargos.wifi.iq import gain_normalized_csi
from espargos.wifi.iq.symbols import symbol_constellation
from demos.common.settings import Group
from demos.wifi.common.instantaneous_csi import InstantaneousCSI
from demos.wifi_iq.common.application import ESPARGOSWiFiIQApplication


class WiFiIQInstantaneousCSI(InstantaneousCSI, ESPARGOSWiFiIQApplication):
    SETTINGS = {
        "display": Group(
            mode=replace(
                InstantaneousCSI.SETTINGS["display"].members["mode"],
                options={**InstantaneousCSI.SETTINGS["display"].members["mode"].options, "constellation": "Constellation of the channel", "symbols": "Constellation of the data"},
            ),
        ),
    }
    DEFAULTS = {"packets": {"min_antennas": 1}}
    additional_backlog_fields = ("iq_packets",)
    qml_file = Path(__file__).with_name("Main.qml").resolve()

    def _read_channel_fields(self, additional_keys, allow_incomplete):
        snapshot = super()._read_channel_fields((*additional_keys, "rx_gain"), allow_incomplete)
        if snapshot is None:
            return None
        phy, (csi, *extra, gain) = snapshot
        return phy, [gain_normalized_csi(csi, gain), *extra]

    def scale_channel(self, csi, levels):
        return self.adc_normalized_channel(csi)

    def _constellation_axis_limit(self, csi_key, csi_backlog, levels):
        # Fixed scale in ADC counts.
        return 2048

    @pyqtSlot(list)
    def updateSymbols(self, series):
        backlog = getattr(self, "backlog", None)
        latest = backlog.get_latest("iq_packets") if backlog and "iq_packets" in backlog.fields else None
        feed = self.FEED_FILTER_MAP.get(self.appconfig.get("display", "feed_filter"))
        packets = tuple(p for p in latest if feed is None or p.rf_switch == feed) if latest is not None else ()
        if packets == getattr(self, "_symbol_packets", None) and series[0] is getattr(self, "_symbol_series", None):
            return
        self._symbol_packets, self._symbol_series = packets, series[0]
        points = symbol_constellation(packets)
        for curve in series:
            curve.replace([QPointF(z.real, z.imag) for z in points[curve.name()]])


if __name__ == "__main__":
    sys.exit(WiFiIQInstantaneousCSI(sys.argv).exec())

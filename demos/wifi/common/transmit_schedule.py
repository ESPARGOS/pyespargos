"""WiFi packets that the sensors send in turns, for demos that receive their own transmissions."""

import numpy as np

import espargos
from espargos.wifi.frames import WiFiPhyMode, WiFiPhyRate, WiFiTxPower

from demos.common import shared_settings as shared
from demos.common.settings import Choice, Group, Number


class TransmitScheduleMixin:
    SETTINGS = {
        "transmitter": Group(
            "Transmitter",
            "The sensors send WiFi packets in turns",
            period_s=Number(0.08, "Period", "Time until a sensor sends its next packet", range=(0.001, 1), step=0.001, unit="ms", scale=1e-3),
            start_s=Number(0.01, "Start", "Time from the beginning of a period to the first packet", range=(0, 0.2), step=0.0005, unit="ms", scale=1e-3),
            slot_s=Number(0.01, "Slot", "Time between two sensors", range=(0.0001, 0.1), step=0.0005, unit="ms", scale=1e-3),
            power_dbm=Choice(16.5, "Power", options={power: f"{power:g} dBm" for power in (2, 5, 7, 8.5, 11, 13, 14, 15, 16.5, 18, 20)}),
            feed=shared.feed(label="RF output", feeds=shared.FIXED_FEEDS),
        ),
    }

    def _transmit_in_turns(self):
        """Start the schedule. Returns the time and the MAC address of every sensor in it, and the period."""
        settings = self.appconfig.get("transmitter")
        # The clock of every sensor has to reach the start time after zero
        earliest = max(0.0, -float(np.nanmin(self.receiver.calibration.timing_offsets))) + 1e-6
        if settings["start_s"] < earliest:
            settings["start_s"] = float(np.ceil(earliest * 1e6) / 1e6)
            self.appconfig.set({"transmitter": {"start_s": settings["start_s"]}})
        # Every board transmits in the same slots, ordered by the position of the sensors.
        offsets, macs = {}, {}
        for board_index, board in enumerate(self.pool.boards):
            for sensor_index in range(espargos.constants.ANTENNAS_PER_BOARD):
                row, column = board.revision.sensor_index_to_row_col(sensor_index)
                sensor = espargos.Sensor(board.host, sensor_index)
                offsets[sensor] = settings["start_s"] + (row * espargos.constants.ANTENNAS_PER_ROW + column) * settings["slot_s"]
                macs[sensor] = f"72:61:64:61:{board_index:02x}:{sensor_index:02x}"
        self.pool.configure(
            tx_schedule={
                "period_s": settings["period_s"],
                "offset_s": offsets,
                "mac": macs,
                "power": WiFiTxPower(int(settings["power_dbm"] * 4)),
                "phy": WiFiPhyMode(settings.get("phy_mode", WiFiPhyMode.WIFI_PHY_MODE_11G)),
                "rate": WiFiPhyRate(settings.get("rate", WiFiPhyRate.WIFI_PHY_RATE_6M)),
                "feed": settings["feed"],
            }
        )
        self.pool.start_transmission()
        return offsets, macs, settings["period_s"]

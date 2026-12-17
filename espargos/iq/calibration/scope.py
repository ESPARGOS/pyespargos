"""Antenna selection for IQ calibration and its board-wide capture controls."""

from concurrent.futures import ThreadPoolExecutor

import numpy as np

from espargos.calibration import Sensor
from espargos.iq import control as iq_control


def request_modes(board, modes):
    """Request the given eight sensor modes on one board, without waiting for the sensors."""
    current = board.sensor_modes()
    # Unchanged sensors are left out, so their configuration is not issued anew.
    board.set_sensor_modes({a: mode for a, mode in enumerate(modes) if mode != current[a]}, timeout=None)


class CalibrationScope:
    def __init__(self, receiver, sensors=None):
        self.receiver = receiver
        self.boards = receiver.boards
        available = {Sensor(b.host, a) for b in self.boards for a in range(8)}
        self.sensors = available if sensors is None else set(sensors)
        if not self.sensors or not self.sensors <= available:
            raise ValueError("Select IQ sensors belonging to this pool")
        self.ids = [[a for a in range(8) if Sensor(b.host, a) in self.sensors] for b in self.boards]
        self.active = [bi for bi, ids in enumerate(self.ids) if ids]
        self.pairs = [(bi, a) for bi in self.active for a in self.ids[bi]]
        self.mask = np.zeros((len(self.boards), 2, 4), bool)
        for bi, a in self.pairs:
            self.mask[bi, *self.boards[bi].revision.sensor_index_to_row_col(a)] = True

    def modes(self, bi, saved, mode="iq_rx"):
        return [mode if a in self.ids[bi] else m for a, m in enumerate(saved)]

    def roles(self):
        """The sensor modes of every board of the pool, one tuple of eight per board."""
        with ThreadPoolExecutor(max_workers=max(1, len(self.boards))) as executor:
            return list(executor.map(lambda board: board.sensor_modes(), self.boards))

    def suspend_blanking(self, bi, saved):
        """The normal receiver restore also reinstates these schedules."""
        affected = [dict(antid=a, blanking=None) for a in self.ids[bi] if saved["receivers"][a].get("blanking")]
        if affected:
            iq_control.set_config(self.boards[bi], {"receivers": affected})

    def apply_rx(self, config):
        """Apply receiver settings only to selected sensors on participating boards."""
        config = dict(config)
        settings = {k: config.pop(k) for k in ("rf_freq_hz", "gain_mode", "rx_gain") if k in config}
        mode = config.pop("mode", None)

        def apply(bi):
            payload = dict(config)
            if settings:
                payload["receivers"] = [dict(antid=a, **settings) for a in self.ids[bi]]
            if payload:
                iq_control.set_config(self.boards[bi], payload)
            if mode is not None:
                # The tuning goes first, so a sensor enters the mode with the settings of this measurement.
                self.boards[bi].set_sensor_modes(dict.fromkeys(self.ids[bi], "iq_rx"), timeout=None)

        # The boards are independent, so they are configured at the same time.
        with ThreadPoolExecutor(max_workers=max(1, len(self.active))) as executor:
            list(executor.map(apply, self.active))

    def has_grid(self, configs):
        """Whether every selected receiver still has a boot-matched grid anchor."""
        return all(configs[bi].get("coarse_synced") or all(configs[bi].get("coarse_synced_mask", 0) & (1 << a) for a in self.ids[bi]) for bi in self.active)

    def check_sync(self, configs, roles):
        """Reuse established grids when unrelated IQ sensors share a board.

        Firmware synchronization is board-wide and cannot run alongside TX.
        Do not silently recruit unselected sensors to acquire a new grid.
        """
        outside = any(roles[bi][a] in ("iq_rx", "iq_tx") for bi in self.active for a in range(8) if a not in self.ids[bi])
        if outside:
            if not self.has_grid(configs):
                raise ValueError("Subgroup calibration requires an existing synchronized grid. Calibrate all IQ sensors on the participating boards once first.")
            if any(configs[bi].get("capture_path") == "bluetooth" or configs[bi]["adc_decimation"] != 1 for bi in self.active):
                raise ValueError("Subgroup calibration sharing a board with other IQ sensors requires 80 MSa/s to preserve their sample timing")
        return outside

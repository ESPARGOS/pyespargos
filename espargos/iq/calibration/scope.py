"""Antenna selection for IQ calibration and its board-wide capture controls."""

from concurrent.futures import ThreadPoolExecutor

import numpy as np

from espargos.calibration import Sensor
from espargos.iq import control as iq_control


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

    def apply_rx(self, config):
        """Apply receiver settings only to selected sensors on participating boards."""
        config = dict(config)
        settings = {k: config.pop(k) for k in ("rf_freq_hz", "gain_mode", "rx_gain") if k in config}
        mode = config.pop("mode", None)

        def apply(bi):
            payload = dict(config)
            if settings:
                payload["receivers"] = [dict(antid=a, **settings) for a in self.ids[bi]]
            if mode is not None:
                # The measurement enters its mode together with its tuning, so no sensor runs with the settings of another one.
                payload["modes"] = self.modes(bi, iq_control.get_config(self.boards[bi])["modes"])
            iq_control.set_config(self.boards[bi], payload)

        # The boards are independent, so they are configured at the same time.
        with ThreadPoolExecutor(max_workers=max(1, len(self.active))) as executor:
            list(executor.map(apply, self.active))

    def has_grid(self, configs):
        """Whether every selected receiver still has a boot-matched grid anchor."""
        return all(configs[bi].get("coarse_synced") or all(configs[bi].get("coarse_synced_mask", 0) & (1 << a) for a in self.ids[bi]) for bi in self.active)

    def check_sync(self, configs):
        """Reuse established grids when unrelated IQ sensors share a board.

        Firmware synchronization is board-wide and cannot run alongside TX.
        Do not silently recruit unselected sensors to acquire a new grid.
        """
        outside = any(c["modes"][a] in ("iq_rx", "iq_tx") for bi, c in enumerate(configs) if bi in self.active for a in range(8) if a not in self.ids[bi])
        if outside:
            if not self.has_grid(configs):
                raise ValueError("Subgroup calibration requires an existing synchronized grid. Calibrate all IQ sensors on the participating boards once first.")
            if any(configs[bi].get("capture_path") == "bluetooth" or configs[bi]["adc_decimation"] != 1 for bi in self.active):
                raise ValueError("Subgroup calibration sharing a board with other IQ sensors requires 80 MSa/s to preserve their sample timing")
        return outside

"""Match a capture's participating receivers to a single measured reference."""

import numpy as np


class IQGroupResponse:
    def __init__(self, group, boards):
        first = group.corrections[0].state
        self.center = first.frequency_hz
        self.rate = first.sample_rate_hz
        self.reference_id = group.reference_id
        shape = len(boards), 2, 4
        self.epochs = np.zeros(shape, np.uint64)
        self.phase = np.full(shape, np.nan)
        self.delay = np.full(shape, np.nan)
        by_host = {board.host: (i, board.revision) for i, board in enumerate(boards)}
        for correction in group.corrections:
            state = correction.state
            bi, revision = by_host[state.antenna.host]
            pos = bi, *revision.antenna_id_to_row_col(state.antenna.antid)
            self.epochs[pos] = state.epoch
            self.phase[pos] = correction.phase_rad
            self.delay[pos] = correction.delay_s
        self._weights = None

    def matches(self, capture, rows):
        present = capture.completion
        epochs = self.epochs[rows]
        if not present.any() or epochs.shape != present.shape:
            return False
        valid = np.isfinite(self.phase[rows]) & (epochs == capture.fire_time_ns) & (capture.center_freq_hz == self.center) & (capture.sample_rate_hz == self.rate)
        return bool(np.all(valid | ~present))

    def weights(self, size):
        if self._weights is None or self._weights.shape[-1] != size:
            offsets = (np.arange(size) - size // 2) * (self.rate / size)
            weights = np.exp(1j * self.phase[..., None] - 2j * np.pi * self.delay[..., None] * offsets).astype(np.complex64)
            weights.flags.writeable = False
            self._weights = weights
            return weights
        return self._weights


def group_responses(calibration, boards):
    by_clock = {}
    for group in calibration.groups:
        state = group.corrections[0].state
        if state.direction == "rx" and state.sample_origin_ns is not None:
            by_clock.setdefault(group.clock_group, []).append(IQGroupResponse(group, boards))
    return {clock: tuple(groups) for clock, groups in by_clock.items()}

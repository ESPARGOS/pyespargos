"""Match a capture's participating receivers to a single measured reference."""

import numpy as np


class IQGroupResponse:
    def __init__(self, group, boards):
        first = group.corrections[0].state
        self.group = group
        self.center = first.frequency_hz
        self.rate = first.sample_rate_hz
        self.reference_id = group.reference_id
        shape = len(boards), 2, 4
        self.epochs = np.zeros(shape, np.uint64)
        self.phase = np.full(shape, np.nan)
        self.delay = np.full(shape, np.nan)
        by_host = {board.host: (i, board.revision) for i, board in enumerate(boards)}
        self.generations = None
        for correction in group.corrections:
            state = correction.state
            bi, revision = by_host[state.antenna.host]
            pos = bi, *revision.sensor_index_to_row_col(state.antenna.index)
            self.epochs[pos] = state.epoch
            self.phase[pos] = correction.phase_rad
            self.delay[pos] = correction.delay_s
            # Exclude buffered captures from before the reference input was restored.
            if state.valid_from_generation is not None:
                if self.generations is None:
                    self.generations = np.full(shape, -1, np.int64)
                self.generations[pos] = state.valid_from_generation
        self._weights = None

    def matches(self, capture, rows):
        present = capture.completion
        epochs = self.epochs[rows]
        if not present.any() or epochs.shape != present.shape:
            return False
        valid = np.isfinite(self.phase[rows]) & (epochs == capture.fire_time_ns) & (capture.center_freq_hz == self.center) & (capture.sample_rate_hz == self.rate)
        if self.generations is not None:
            start = self.generations[rows]
            distance = (np.asarray(capture.config_generation, np.int64) - start) & 0xFFFFFFFF
            valid &= (start < 0) | (distance < 0x80000000)
        return bool(np.all(valid | ~present))

    def weights(self, size):
        cached = self._weights
        if cached is None or cached.shape[-1] != size:
            offsets = (np.arange(size) - size // 2) * (self.rate / size)
            weights = np.exp(1j * self.phase[..., None] - 2j * np.pi * self.delay[..., None] * offsets).astype(np.complex64)
            weights.flags.writeable = False
            self._weights = weights
            return weights
        return cached


def group_responses(calibration, boards, *, states=None):
    from dataclasses import replace

    by_clock = {}
    for group in calibration.phase_delay_groups:
        state = group.corrections[0].state
        if state.direction == "rx" and state.sample_origin_ns is not None:
            if states is not None:
                members = tuple(c for c in group.corrections if c.state in states)
                if not members:
                    continue
                group = replace(group, corrections=members)
            by_clock.setdefault(group.clock_group, []).append(IQGroupResponse(group, boards))
    return {clock: tuple(groups) for clock, groups in by_clock.items()}

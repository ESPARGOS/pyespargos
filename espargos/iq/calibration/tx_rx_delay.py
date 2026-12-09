"""TX–RX timing from a known coupling path, after relative calibration of the sensors."""

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType

import numpy as np

from espargos.calibration import Sensor, Calibration


@dataclass(frozen=True)
class TxRxDelayCalibration:
    """Per-transmitter hardware delay relative to one coherent receiver group.

    Measured by ``pool.calibrate_tx_rx_delay()`` with its own probes.
    ``calibration`` records the corrections used during the measurement. For
    IQ these are an RX and a TX group. For WiFi it is the RX group alone,
    because every sensor both transmits and receives.
    The result corrects timing but leaves the common TX–RX phase unknown.
    """

    calibration: Calibration
    delays_s: Mapping[Sensor, float]
    #: Largest disagreement between the links of each transmitter, where the measurement reports it.
    spread_s: Mapping[Sensor, float] | None = None

    @property
    def reference_ids(self):
        """The references of the RX and TX groups this record relates. It lives in the store as long as both do."""
        return tuple(sorted(g.reference_id for g in self.calibration.groups))

    def for_calibration(self, calibration):
        """Return this record bound to a retimed calibration of the same groups, so that range zero stays valid.

        Use the calibration returned by the pool after a mode switch.
        The original RX/TX measurements must still cover these sensors.
        """
        groups = {}
        for g in calibration.groups:
            groups.setdefault(g.reference_id, []).extend(g.corrections)
        retained = []
        for group in self.calibration.groups:
            current = groups.get(group.reference_id)
            if current is None:
                raise ValueError("TX–RX timing requires the original calibration groups")
            states = {c.state.sensor: c.state for c in current}
            for c in group.corrections:
                old = c.state
                new = states.get(old.sensor)
                if new is None or (old.direction, old.frequency_hz, old.sample_rate_hz, old.boot_id, old.settings) != (new.direction, new.frequency_hz, new.sample_rate_hz, new.boot_id, new.settings):
                    raise ValueError("TX–RX timing no longer covers these sensors")
            selected = {c.state.sensor for c in group.corrections}
            retained.append(replace(group, corrections=tuple(c for c in current if c.state.sensor in selected)))
        return replace(self, calibration=Calibration(tuple(retained), calibration.diagnostics))

    def __post_init__(self):
        delays = dict(self.delays_s)
        if not all(math.isfinite(v) for v in delays.values()):
            raise ValueError("TX–RX delays must be finite")
        groups = self.calibration.groups
        directions = sorted(g.corrections[0].state.direction for g in groups)
        if directions == ["rx"] and groups[0].mode == "wifi":
            if not set(delays) <= {c.state.sensor for c in groups[0].corrections}:
                raise ValueError("WiFi TX–RX delays need calibrated sensors")
        else:
            if directions != ["rx", "tx"]:
                raise ValueError("Select one coherent RX group and one coherent TX group")
            transmitters = {c.state.sensor for g in self.calibration.select(direction="tx").groups for c in g.corrections}
            if set(delays) != transmitters:
                raise ValueError("Provide a delay for each calibrated transmitter")
        object.__setattr__(self, "delays_s", MappingProxyType(delays))
        if len({c.state.frequency_hz for g in groups for c in g.corrections}) != 1:
            raise ValueError("TX–RX timing requires one carrier frequency")

    @classmethod
    def from_reference(cls, calibration, *, measured_delay_s, reference_delay_s=0.0):
        """Store hardware delay from a measured path with known propagation time.

        Apply RX/TX corrections before measuring and resolve any delay ambiguity.
        Select the groups used for the measurement. ``reference_delay_s`` is
        the known propagation time through the cable or antenna path.
        """
        if not math.isfinite(measured_delay_s) or not math.isfinite(reference_delay_s) or reference_delay_s < 0:
            raise ValueError("Reference delays must be finite, with nonnegative propagation time")
        transmitters = {c.state.sensor for g in calibration.select(direction="tx").groups for c in g.corrections}
        return cls(calibration, {a: float(measured_delay_s - reference_delay_s) for a in transmitters})

    def response(self, transmitter, frequencies_hz):
        """Remove hardware delay at absolute RF frequencies, without shifting carrier phase."""
        center = self.calibration.groups[0].corrections[0].state.frequency_hz
        return self.correction(transmitter, np.asarray(frequencies_hz) - center)

    def correction(self, transmitter, baseband_frequencies_hz):
        """Remove hardware delay at frequency offsets relative to the carrier."""
        return np.exp(2j * np.pi * np.asarray(baseband_frequencies_hz) * self.delays_s[transmitter])

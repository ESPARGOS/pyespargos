"""WiFi packet IQ capture, channel estimation and array reception."""

from .packet import WiFiIQPacket, gain_normalized_csi
from .capability import WiFiIQCapability
from .receiver import WiFiIQCluster, WiFiIQReceiver

__all__ = ["WiFiIQPacket", "WiFiIQCapability", "WiFiIQCluster", "WiFiIQReceiver", "apply_calibration", "gain_normalized_csi"]


def apply_calibration(capture, calibration=None, csi_format=None):
    """Correct a WiFi IQ packet's channel without a pool, for recorded captures and saved calibrations.

    ``calibration`` defaults to the one that was active when the packet was received.
    """
    from espargos.calibration import CalibrationError
    from .receiver import _PhaseCorrection

    calibration = capture.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
    groups = calibration.partition(capture.states.values()) if calibration is not None and capture.frame.rf_switch != 1 else ()
    correction = _PhaseCorrection(groups[0], capture._hosts, capture.board_revisions).for_cluster(capture) if len(groups) == 1 else None
    if correction is None:
        raise CalibrationError("No matching WiFi IQ reference for this packet")
    return correction.apply(capture, csi_format)

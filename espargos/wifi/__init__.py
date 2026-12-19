"""802.11 frames, CSI measurement delivery and scheduled transmission."""


def apply_calibration(capture, calibration=None, csi_format="lltf"):
    """Correct a WiFi packet without a pool, for recorded captures and saved calibrations.

    ``calibration`` is a :class:`Calibration <espargos.calibration.Calibration>`
    (for example loaded from a file). It defaults to the one that was active
    when the packet was received. Sensors without a correction contain NaN.

    :rtype: numpy.ndarray
    """
    from types import SimpleNamespace
    from espargos.calibration import CalibrationError
    from .native.scoped_calibration import WiFiPacketCalibrations

    formats = {"lltf": "lltf", "ht20": "ht20ltf", "ht40": "ht40ltf", "he20": "he20ltf"}
    if csi_format not in formats or not getattr(capture, "has_" + formats[csi_format]):
        raise ValueError(f"Packet does not contain {csi_format} CSI")
    calibration = capture.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
    boards = [SimpleNamespace(host=host, revision=revision) for host, revision in zip(capture._hosts, capture.board_revisions)]
    correction = WiFiPacketCalibrations(boards, calibration, capture.states).for_cluster(capture) if calibration is not None else None
    if correction is None:
        raise CalibrationError("No common WiFi calibration for the reporting sensors on this channel")
    return correction.apply(csi_format, getattr(capture, "deserialize_csi_" + formats[csi_format])())

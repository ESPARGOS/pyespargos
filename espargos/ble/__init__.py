"""Bluetooth LE packet reception, calibration and channel measurements."""


def apply_calibration(capture, calibration=None):
    """Time-align a BLE packet and correct its IQ without a pool, for recorded captures and saved calibrations.

    ``calibration`` defaults to the one that was active when the packet was received.

    :rtype: espargos.ble.iq.BLEPacketIQ
    """
    from espargos.calibration import CalibrationError
    from .calibration import DenseResponse
    from .iq import align_packet_iq

    calibration = capture.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
    try:
        group = calibration.resolve(capture.states.values())
    except (AttributeError, KeyError, ValueError) as error:
        raise CalibrationError("No matching BLE reference for this packet’s settings and receiver epochs") from error
    model = DenseResponse.of(group, capture._hosts, capture.board_revisions)
    return align_packet_iq(capture, model.clock_offsets).corrected(model)

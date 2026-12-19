"""Raw IQ reception, transmission and calibration."""


def apply_calibration(capture, calibration=None, *, spectrum=None):
    """Correct IQ samples (or a supplied FFT-shifted spectrum) without a pool.

    For recorded captures and saved calibrations. ``calibration`` defaults to
    the one that was active when the samples were received. The first three
    axes are boards, rows and columns.

    :rtype: numpy.ndarray
    """
    from types import SimpleNamespace
    import numpy as np
    from espargos.calibration import CalibrationError
    from .calibration.response import group_responses

    calibration = capture.calibration if calibration is None else getattr(calibration, "snapshot", calibration)
    time_domain = spectrum is None
    values = capture.iq if time_domain else np.asarray(spectrum)
    if values.ndim < 4 or values.shape[:3] != capture.completion.shape:
        raise ValueError("Expected board, row and column axes followed by samples or frequency bins")
    boards = [SimpleNamespace(host=host, revision=revision) for host, revision in zip(capture._hosts, capture.board_revisions)]
    candidates = [r for responses in group_responses(calibration, boards).values() for r in responses] if calibration is not None else []
    match = next((r for r in candidates if r.matches(capture, slice(None))), None)
    if match is None:
        raise CalibrationError("No common IQ calibration for the reporting sensors at this frequency, sample rate and capture epoch")
    weights = match.weights(values.shape[-1])
    if time_domain:
        values = np.fft.fftshift(np.fft.fft(values, axis=-1), axes=-1)
    corrected = values * weights.reshape((*weights.shape[:3], *((1,) * (values.ndim - 4)), weights.shape[-1]))
    return np.fft.ifft(np.fft.ifftshift(corrected, axes=-1), axis=-1) if time_domain else corrected

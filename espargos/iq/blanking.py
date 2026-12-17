"""Timing constraints shared by IQ blanking settings and calibration records."""


def validate_durations(blank_ns, active_ns):
    """Return the period of a representable pair of RF switch durations."""
    if any(type(t) is not int or t <= 0 or t % 25 for t in (blank_ns, active_ns)):
        raise ValueError("Specify blank_ns and active_ns as positive multiples of 25 ns")
    period = blank_ns + active_ns
    if period > 65535 * 25:
        raise ValueError("Blanking period must be at most 1638375 ns")
    return period

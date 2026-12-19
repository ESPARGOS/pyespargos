"""RF switch timing on the controller's 40 MHz clock."""

TICK_NS = 25
MAX_PERIOD_NS = 65535 * TICK_NS


def round_to_tick(ns):
    return TICK_NS * round(ns / TICK_NS)


def validate_durations(blank_ns, active_ns):
    """Check command durations and return the period in nanoseconds."""
    if any(type(t) is not int or t <= 0 or t % TICK_NS for t in (blank_ns, active_ns)):
        raise ValueError(f"Specify blank_ns and active_ns as positive multiples of {TICK_NS} ns")
    period = blank_ns + active_ns
    if period > MAX_PERIOD_NS:
        raise ValueError(f"Blanking period must be at most {MAX_PERIOD_NS} ns")
    return period

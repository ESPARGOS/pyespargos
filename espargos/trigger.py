"""Board-wide trigger selection. Only a client knows the full acquisition group."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager


def resolve_source(states, requested="auto"):
    """Use the network only if every selected board sees exactly this many sensors."""
    if requested == "legacy":
        return "legacy"
    network = states[0].get("network") if states else None
    if network and network.get("id") and network.get("participants") == 8 * len(states) and all(s.get("network") == network for s in states):
        return "network"
    if requested == "network":
        raise ValueError("The trigger network must cover exactly the selected arrays")
    return "legacy"


@contextmanager
def trigger_setup(pool, plans, requested):
    """Select the line once, then let each board stop discovery as it changes roles."""
    rows = [(i, board, before, updates) for i, board, _, before, _, updates in plans if requested is not None or any(u.trigger_endpoint for u in updates)]
    if not rows:
        yield
        return

    states = [b.trigger_config() if tuple(b.api_version) >= (6, 6) else {} for _, b, _, _ in rows]
    source = resolve_source(states, requested or "auto")
    shared = source == "network" and len(rows) > 1
    endpoints = []
    changed = []
    try:
        if shared:
            for i, _, _, updates in rows:
                for u in updates:
                    if u.trigger_endpoint:
                        receiver = pool.open_endpoint(u.trigger_endpoint)
                        if receiver is not None:
                            endpoints.append(receiver)
                            receiver._trigger_transition.add(i)
        for (_, board, _, _), state in zip(rows, states):
            if state and state["source"] != source:
                changed.append((board, state["source"]))
                board.set_trigger_source(source)
        yield
        # The mode writes have waited for every sensor. Retire any snapshots
        # caused by discovery edges before accepting shared Signal events.
        rearm = [u.rearm for _, _, _, updates in rows for u in updates if u.rearm]
        if shared and rearm:
            with ThreadPoolExecutor(max_workers=len(rearm)) as executor:
                list(executor.map(lambda fn: fn(), rearm))
    except Exception as error:
        failures = []
        if shared:
            for _, board, before, _ in rows:
                try:
                    if board.sensor_modes() != before:
                        board.set_sensor_modes(dict(enumerate(before)))
                except Exception as exc:
                    failures.append(exc)
        for board, old in reversed(changed):
            try:
                board.set_trigger_source(old)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise ExceptionGroup("Trigger startup and rollback failed", [error, *failures])
        raise
    finally:
        for receiver in endpoints:
            receiver._trigger_transition.clear()

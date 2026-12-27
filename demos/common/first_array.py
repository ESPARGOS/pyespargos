"""Arrays that are set up differently take over the settings of the first one."""

from .settings import Setting


def take_over(rows, settings, chosen):
    """
    Find out which settings the other arrays need to match the first one.

    Settings that have no effect at the moment may differ, such as a gain
    while the gain is automatic. So may those on which the sensors of the
    first array do not agree.

    :param rows: ``{Sensor: {name: value}}``, beginning with the first array
    :param settings: Descriptions of the settings by name
    :param chosen: ``{name: value}`` of what the user chose, which replaces the settings of all arrays
    :return: ``{name: value}`` to write to all arrays, and a text that tells the user what changes
    """
    hosts = list(dict.fromkeys(sensor.host for sensor in rows))
    values = {host: [row for sensor, row in rows.items() if sensor.host == host] for host in hosts}
    own = values[hosts[0]]
    first = {name: value for name, value in own[0].items() if all(name in row and row[name] == value for row in own)}
    if first.get("gain_mode") not in ("auto", "manual"):
        # The sensors differ, or another program has set the single amplifiers, which the demos cannot do
        first.pop("gain_mode", None)
    state = {**first, **chosen}
    taken, changes = {}, {}
    for name, value in first.items():
        setting = settings.get(name) or Setting(None, name)
        conditions = {other.removeprefix("receiver."): allowed for other, allowed in setting.when.items()}
        if name in chosen or any(state.get(other) not in allowed for other, allowed in conditions.items() if other in state or other in own[0]):
            continue
        for host in hosts[1:]:
            before = [row[name] for row in values[host] if name in row]
            if any(other != value for other in before):
                taken[name] = value
                same = all(other == before[0] for other in before)
                changes.setdefault(host, []).append(f"{setting.label}: {setting.text(before[0]) if same else 'different values'} → {setting.text(value)}")
    if not taken:
        return {}, ""
    return taken, "\n".join([f"The arrays had different settings. All of them now use those of {hosts[0]}.", *(f"{host}:  {',  '.join(lines)}" for host, lines in changes.items())])

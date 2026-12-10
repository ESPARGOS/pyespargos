"""Solve chain delays and phases from every stored measurement.

Each sensor has a receive chain and a transmit chain, and each chain adds a
delay and a phase. A measurement never sees one chain alone. A reference
measurement of a group gives every member's chain relative to the group's
reference. A one-way measurement over a known path gives a transmit chain
plus a receive chain. A two-way pilot exchange gives the transmit-minus-receive
chain of one sensor relative to another. All of these are linear equations in
the chains' delays and phases.

:class:`CalibrationSystem` collects the equations of a
:class:`Calibration <espargos.calibration.records.Calibration>`, solves them
by weighted least squares, and answers two questions about any linear
combination of chains: is it determined by the measurements, and what is its
value. Corrections and calibration levels are such combinations.
"""

import math

import numpy as np

__all__ = ["CalibrationSystem", "LEVELS", "parse_levels"]

#: Calibration levels, see :doc:`calibration-methods`. ``F-delay`` is ``F`` for delay only.
LEVELS = ("FR", "FT", "R", "F-delay", "F")

# Used to weight measurements that carry no standard deviation.
_DEFAULT_STD = {"delay": 0.1e-9, "phase": 0.05}
# Delays are solved in nanoseconds to keep the equations well conditioned.
_SCALE = {"delay": 1e9, "phase": 1.0}


def parse_levels(levels):
    """``"FR+FT"`` or an iterable of level names as a frozenset. Unknown names raise ValueError."""
    names = [n.strip() for n in levels.split("+")] if isinstance(levels, str) else list(levels)
    unknown = [n for n in names if n not in LEVELS]
    if not names or unknown:
        raise ValueError(f"Calibration levels are {', '.join(LEVELS)}, joined by '+'. Got {levels!r}")
    return frozenset(names)


def node(state, role=None):
    """The chain of a sensor in ``state``: its receive chain, or its transmit chain for ``role="tx"``."""
    return ("node", state, state.sample_origin_ns, role or state.direction)


class _Solved:
    """One quantity (delay or phase) of a calibration, solved per connected component."""

    def __init__(self, calibration, quantity):
        self.quantity = quantity
        self.index = {}
        equations = []  # (columns, coefficients, value, std, period)

        def column(key):
            return self.index.setdefault(key, len(self.index))

        scale, default = _SCALE[quantity], _DEFAULT_STD[quantity]
        for gi, group in enumerate(calibration.groups):
            frame = column(("frame", gi))
            for c in group.corrections:
                value, std = (c.delay_s, c.delay_std_s) if quantity == "delay" else (c.phase_rad, c.phase_std_rad)
                equations.append(((column(node(c.state)), frame), (1.0, -1.0), -value * scale, (default if std is None else max(std, default / 100)) * scale, None if quantity == "delay" else 2 * math.pi))
        for r in calibration.relations:
            if quantity == "phase" and r.phase_rad is None:
                continue
            value, std = (r.delay_s, r.delay_std_s) if quantity == "delay" else (r.phase_rad, r.phase_std_rad)
            period = (None if r.delay_period_s is None else r.delay_period_s * scale) if quantity == "delay" else 2 * math.pi
            equations.append((tuple(column(node(state, role)) for state, role, _ in r.terms), tuple(float(k) for _, _, k in r.terms), value * scale, (default if std is None else max(std, default / 100)) * scale, period))
        self.equations = equations
        count = len(self.index)
        self.keys = [None] * count
        for key, i in self.index.items():
            self.keys[i] = key
        # Connected components of the unknowns.
        parent = list(range(count))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for columns, *_ in equations:
            for other in columns[1:]:
                parent[find(other)] = find(columns[0])
        self.component = [find(i) for i in range(count)]
        self.x = np.zeros(count)
        self._null = {}
        self._covariance = {}
        self._local = {}
        self.residual = {}
        members, rows = {}, {}
        for i in range(count):
            members.setdefault(self.component[i], []).append(i)
        for e, (columns, *_) in enumerate(equations):
            rows.setdefault(self.component[columns[0]], []).append(e)
        for root, unknowns in members.items():
            self._solve(root, unknowns, rows.get(root, []))

    def _solve(self, root, unknowns, rows):
        local = {i: j for j, i in enumerate(unknowns)}
        self._local[root] = local
        equations = [self.equations[e] for e in rows]
        matrix = np.zeros((len(equations), len(unknowns)))
        for e, (columns, coefficients, *_) in enumerate(equations):
            for i, k in zip(columns, coefficients):
                matrix[e, local[i]] = k
        # Start values by propagation: fix the oldest unknown, then solve every equation that has one unknown left.
        # Group references come first, so a single group keeps its own reference.
        start = {}
        order = sorted(unknowns, key=lambda i: (self.keys[i][0] != "frame", i))
        fixed = []
        while len(start) < len(unknowns):
            gauge = next(i for i in order if i not in start)
            start[gauge] = 0.0
            fixed.append(gauge)
            progress = True
            while progress:
                progress = False
                for columns, coefficients, value, _, _ in equations:
                    open_terms = [(i, k) for i, k in zip(columns, coefficients) if i not in start]
                    if len(open_terms) == 1:
                        i, k = open_terms[0]
                        start[i] = (value - sum(k2 * start[i2] for i2, k2 in zip(columns, coefficients) if i2 != i)) / k
                        progress = True
        guess = np.array([start[i] for i in unknowns])
        values = np.array([value for _, _, value, _, _ in equations])
        # Values known modulo a period are moved to the branch next to the start values.
        for e, (_, _, _, _, period) in enumerate(equations):
            if period:
                values[e] -= period * round((values[e] - matrix[e] @ guess) / period)
        weights = np.array([1 / std for _, _, _, std, _ in equations])
        free = [local[i] for i in unknowns if i not in fixed]
        solution = np.zeros(len(unknowns))
        if free and len(equations):
            solution[free] = np.linalg.lstsq(matrix[:, free] * weights[:, None], values * weights, rcond=None)[0]
        # What the measurements leave open: directions in which all equations are unchanged.
        if len(equations):
            _, singular, vt = np.linalg.svd(matrix, full_matrices=True)
            rank = int(np.sum(singular > 1e-9 * max(singular.max(), 1.0)))
            null = vt[rank:].T
        else:
            null = np.eye(len(unknowns))
        self._null[root] = null
        normal = (matrix * weights[:, None]).T @ (matrix * weights[:, None])
        self._covariance[root] = np.linalg.pinv(normal) if len(equations) else np.zeros((len(unknowns),) * 2)
        self.residual[root] = float(np.max(np.abs(matrix @ solution - values))) / _SCALE[self.quantity] if len(equations) else 0.0
        for i in unknowns:
            self.x[i] = solution[local[i]]

    def _vectors(self, terms):
        """Per component: the coefficient vector of a combination. Unknown chains raise KeyError."""
        vectors = {}
        for key, k in terms:
            i = self.index[key]
            root = self.component[i]
            vectors.setdefault(root, np.zeros(len(self._local[root])))[self._local[root][i]] += k
        return vectors

    def determined(self, terms):
        try:
            vectors = self._vectors(terms)
        except KeyError:
            return False
        return all(np.linalg.norm(vector @ self._null[root]) <= 1e-6 * max(np.linalg.norm(vector), 1.0) for root, vector in vectors.items())

    def value(self, terms):
        """``(value, standard deviation)`` of a determined combination."""
        vectors = self._vectors(terms)
        total, variance = 0.0, 0.0
        for root, vector in vectors.items():
            unknowns = sorted(self._local[root], key=self._local[root].get)
            total += float(vector @ self.x[unknowns])
            variance += float(vector @ self._covariance[root] @ vector)
        return total / _SCALE[self.quantity], math.sqrt(max(variance, 0.0)) / _SCALE[self.quantity]


class CalibrationSystem:
    """All measurements of a calibration as one system of equations, solved for delay and phase.

    Combinations are given as ``[(chain, coefficient), ...]`` where a chain is
    ``node(state)`` or ``node(state, "tx")``, or ``("frame", group_index)``
    for the reference of a group.
    """

    def __init__(self, calibration):
        self.calibration = calibration
        self.delay = _Solved(calibration, "delay")
        self.phase = _Solved(calibration, "phase")

    def has(self, state, role=None):
        return node(state, role) in self.delay.index

    def determined(self, terms, *, phase=True):
        """Whether the measurements fix this combination, in delay and (unless ``phase=False``) in phase."""
        return self.delay.determined(terms) and (not phase or self.phase.determined(terms))

    def delay_of(self, terms):
        return self.delay.value(terms)

    def phase_of(self, terms):
        value, std = self.phase.value(terms)
        return (value + math.pi) % (2 * math.pi) - math.pi, std

    def residual(self, keys):
        """Largest deviation of a measurement from the solution, in the parts of the system that hold these chains."""
        result = {}
        for name, solved in (("phase_rad", self.phase), ("delay_s", self.delay)):
            roots = {solved.component[solved.index[key]] for key in keys if key in solved.index}
            result[name] = max((solved.residual[root] for root in roots), default=0.0)
        return result

    # -- calibration levels -----------------------------------------------------------

    def _chains(self, states):
        """The chains the stored measurements know for sensors in these states, by role."""
        receive, transmit = [], []
        for state in states:
            for role, chains in (("rx", receive), ("tx", transmit)):
                if role == state.direction or self.has(state, role):
                    chains.append(node(state, role))
        return receive, transmit

    def _aligned(self, chains, *, phase=True):
        return bool(chains) and all(key in self.delay.index for key in chains) and all(self.determined([(key, 1), (chains[0], -1)], phase=phase) for key in chains[1:])

    def _linked(self, receive, transmit, *, phase):
        return bool(receive) and bool(transmit) and all(self.determined([(t, 1), (r, 1)], phase=phase) for t in transmit for r in receive)

    def _other_chain(self, state):
        """A stored chain of the same sensor and frequency in the other direction, newest first."""
        role = "tx" if state.direction == "rx" else "rx"
        if self.has(state, role):
            return node(state, role)
        for group in reversed(self.calibration.groups):
            for c in group.corrections:
                if c.state.sensor == state.sensor and c.state.direction == role and c.state.frequency_hz == state.frequency_hz:
                    return node(c.state)
        for relation in reversed(self.calibration.relations):
            for other, other_role, _ in relation.terms:
                if other.sensor == state.sensor and other_role == role and other.frequency_hz == state.frequency_hz:
                    return node(other, other_role)
        return None

    def missing(self, states, level):
        """Why ``level`` is not provided for sensors in ``states``, or ``None`` when it is.

        A level that cannot apply to these sensors at all, such as ``FT``
        without a transmitting sensor, raises ValueError.
        """
        states = tuple(states)
        if not states:
            raise ValueError("No sensors selected")
        receive, transmit = self._chains(states)

        def names(chains):
            return ", ".join(sorted({f"{key[1].sensor.host}/{key[1].sensor.index}" for key in chains}))

        def unmeasured(chains, phase=True):
            # A chain that only a delay-only relation names has a delay, and no phase.
            return [key for key in chains if key not in self.delay.index or (phase and key not in self.phase.index)]

        if level == "FR":
            if not receive:
                raise ValueError("FR calibration applies to receiving sensors, and none is selected")
            if unmeasured(receive):
                return f"no receive calibration for {names(unmeasured(receive))}"
            return None if self._aligned(receive) else "the receiving sensors have no common reference: " + self._separate(receive)
        if level == "FT":
            sending = [key for key in transmit if key[1].direction == "tx"]
            if not sending:
                raise ValueError("FT calibration applies to transmitting sensors, and none is selected")
            if unmeasured(sending):
                return f"no transmit calibration for {names(unmeasured(sending))}"
            return None if self._aligned(sending) else "the transmitting sensors have no common reference: " + self._separate(sending)
        if level == "R":
            pairs = []
            for state in states:
                other = self._other_chain(state)
                if other is None:
                    return f"{state.sensor.host}/{state.sensor.index} has no measurement of its other direction"
                own = node(state)
                pairs.append((own, other) if state.direction == "tx" else (other, own))
            first = pairs[0]
            for transmit_chain, receive_chain in pairs[1:]:
                if not self.determined([(transmit_chain, 1), (receive_chain, -1), (first[0], -1), (first[1], 1)]):
                    return "the transmit-to-receive relation of the sensors is not measured against a common reference"
            return None
        if level in ("F-delay", "F"):
            if not receive or not transmit:
                raise ValueError(f"{level} calibration relates transmitting and receiving sensors, and the selection has only one kind")
            full = level == "F"
            for chains, kind in ((receive, "receive"), (transmit, "transmit")):
                if unmeasured(chains, full):
                    return f"no {kind} calibration for {names(unmeasured(chains, full))}"
            if full and not self._aligned(receive):
                return "the receiving sensors have no common reference"
            if full and not self._aligned(transmit):
                return "the transmitting sensors have no common phase reference"
            if self._linked(receive, transmit, phase=full):
                return None
            if full and self._linked(receive, transmit, phase=False):
                return "the transmit and receive side are related in delay only: the phase of the measured path is not known"
            return "the transmit and receive side are not related. Measure a transmitter and a receiver over a known path"
        raise ValueError(f"Unknown calibration level {level!r}")

    def _separate(self, chains):
        """Name the independent references among these chains."""
        parts = {}
        for key in chains:
            parts.setdefault((self.delay.component[self.delay.index[key]], self.phase.component[self.phase.index[key]]), []).append(key)
        if len(parts) < 2:
            return "their measurements do not connect"
        return " | ".join(", ".join(sorted(f"{key[1].sensor.host}/{key[1].sensor.index}" for key in members)) for members in parts.values())

    def provides(self, states):
        """The calibration levels that hold for sensors in ``states``."""
        states = tuple(states)
        levels = set()
        for level in LEVELS:
            try:
                if states and self.missing(states, level) is None:
                    levels.add(level)
            except ValueError:
                pass
        return frozenset(levels)

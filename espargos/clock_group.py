"""Declared wiring and reference-source discovery for one clock network."""

from dataclasses import dataclass

from .board import Board


def _address(board):
    host = board.host if isinstance(board, Board) else board
    if not isinstance(host, str) or not host.strip():
        raise ValueError("A clock group needs board addresses or Board objects")
    return host


@dataclass(frozen=True)
class ClockGroup:
    """Measurement boards sharing one clock, with an optional expected master.

    A master outside the measurement boards contributes only its controller.
    The ordering of boards is preserved.
    """

    boards: tuple[str | Board, ...]
    master: str | Board | None = None

    def __init__(self, boards, *, master=None):
        items = (boards,) if isinstance(boards, (str, Board)) else tuple(boards)
        hosts = [_address(b) for b in items]
        if not hosts or len(hosts) != len(set(hosts)):
            raise ValueError("A clock group needs distinct measurement boards")
        if master is not None:
            _address(master)
        object.__setattr__(self, "boards", items)
        object.__setattr__(self, "master", master)

    @property
    def hosts(self):
        return tuple(_address(b) for b in self.boards)

    @property
    def master_host(self):
        return None if self.master is None else _address(self.master)

    def _resolve_master(self, sources):
        hosts = self.hosts
        if self.master_host is not None and self.master_host not in hosts:
            hosts += (self.master_host,)
        masters = [h for h in hosts if sources[h] == 1 or (len(hosts) == 1 and sources[h] == 0)]
        if len(masters) == 1:
            master = masters[0]
            if self.master_host in (None, master) and all(sources[h] == 2 for h in hosts if h != master):
                return master
        names = {0: "Internal", 1: "Master", 2: "Slave"}
        roles = ", ".join(f"{h}={names.get(sources[h], 'unknown')}" for h in hosts)
        expected = f" (expected master {self.master_host})" if self.master_host else ""
        raise ValueError(f"Clock group requires exactly one clock source{expected}: {roles}")

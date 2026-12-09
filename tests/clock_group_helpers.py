"""Small connected pools for receiver tests that inject sensor reports directly."""

from unittest.mock import Mock, patch

from espargos import ClockGroup, Pool
from espargos.iq.rx.receiver import IQReceiver


def connected_pool(boards, groups=None):
    hosts = [board.host for board in boards]
    pool = Pool(clock_groups=groups or [ClockGroup(hosts)])
    pool.boards = boards
    pool._opened = True
    pool._masters = {g: next(b for b in boards if b.host == (g.master_host or g.hosts[0])) for g in pool.clock_groups}
    return pool


def iq_receiver(count=1, **options):
    boards = [Mock(host=f"board{i}") for i in range(count)]
    for board in boards:
        board.revision.sensor_index_to_row_col.side_effect = lambda a: divmod(a, 4)
    with patch("espargos.iq.rx.receiver._BoardSignalTransport.start_watchdog"):
        return IQReceiver(connected_pool(boards), **options)

"""The choice of an advertiser at the start of a Bluetooth demo."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from demos.ble.common.advertisers import Advertisers
from demos.ble.common.application import ESPARGOSBluetoothApplication

RARE, BUSY = "88:13:bf:ad:a8:9e", "c8:12:0b:62:de:49"


class Application:
    """The parts of the application that take part in the choice."""

    LISTEN_BEFORE_SELECTION_MS = 30
    _observe = ESPARGOSBluetoothApplication._observe
    _select_most_active = ESPARGOSBluetoothApplication._select_most_active

    def __init__(self, *advertisers):
        self.app = QApplication.instance() or QApplication([])
        self._closing = False
        self._selects_most_active = not advertisers
        self.advertisers = Advertisers(selected=advertisers, several=False)

    def hear(self, *addresses):
        for index, address in enumerate(addresses):
            self._observe(dict(identity="public:" + address, address=address, addressType="public", name="", clock=0, time=index * 100000))


@pytest.mark.parametrize("chosen, expected", [([], {"public:" + BUSY}), ([RARE], {"public:" + RARE})])
def test_the_most_active_advertiser_is_selected_unless_told_otherwise(chosen, expected):
    application = Application(*chosen)
    application.hear(RARE, BUSY, BUSY, BUSY)
    QTest.qWait(80)
    assert application.advertisers.selected == expected


def test_a_choice_by_hand_stays():
    application = Application()
    application.hear(RARE, BUSY, BUSY)
    application.advertisers.selectOnly("public:" + RARE)
    QTest.qWait(80)
    assert application.advertisers.selected == {"public:" + RARE}

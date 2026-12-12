#!/usr/bin/env python
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication
from demos.wifi.common.tdoas import TDOAsOverTime


class EspargosDemoTDOAOverTime(TDOAsOverTime, ESPARGOSWiFiApplication):
    qml_file = Path(__file__).with_name("Main.qml").resolve()


if __name__ == "__main__":
    sys.exit(EspargosDemoTDOAOverTime(sys.argv).exec())

#!/usr/bin/env python
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from demos.wifi_iq.common.application import ESPARGOSWiFiIQApplication
from demos.wifi.common.tdoas import TDOAsOverTime


class EspargosDemoTDOAOverTime(TDOAsOverTime, ESPARGOSWiFiIQApplication):
    qml_file = Path(__file__).with_name("Main.qml").resolve()


if __name__ == "__main__":
    sys.exit(EspargosDemoTDOAOverTime(sys.argv).exec())

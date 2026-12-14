#!/usr/bin/env python3
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from demos.iq.radar.application import RadarApplication, run
from mimo_processing import MIMOProcessor


class MIMORadar(RadarApplication):
    processor_type = MIMOProcessor


if __name__ == "__main__":
    run(MIMORadar)

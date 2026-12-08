#!/usr/bin/env python

from . import board
from . import constants
from . import csi_compression
from . import csi_calibration
from . import csi_association
from . import csi_backlog
from . import csi_packet
from . import csi_cluster
from . import wifi_transceiver
from . import wifi_tx
from . import wifi_tx_packet
from . import sensor
from . import sensor_backlog
from . import sensor_cluster
from . import algorithms, array_processing
from .array_geometry import AperturePose, ArrayGeometry, AntennaOrientation
from . import polarization
from . import csi_processing
from . import delay_estimation
from . import pool
from . import revisions
from . import sensor_calibration
from . import gain_phase_calibration
from . import uart
from . import wifi
from . import board_wifi_rx
from . import board_wifi_tx
from .board import (
    Board,
    BoardCapability,
    BoardControl,
    EspargosAPIVersionError,
    EspargosHTTPStatusError,
    EspargosStreamConnectionError,
    EspargosUnexpectedResponseError,
    SensorMessageSubscription,
)
from .csi_backlog import CSIBacklog, CSIBacklogFilter, Exclude11bFilter, MACFilter
from .csi_calibration import CSICalibration
from .csi_cluster import CSICluster
from .csi_association import FrameIdentity, FrameIdentityMatch, FrameSignature
from .csi_packet import CSIPacket
from .wifi_transceiver import WiFiTransceiver, CalibrationError
from .wifi_tx import WiFiTxConfig
from .wifi_tx_packet import WiFiTxReportPacket
from .revisions import BoardRevision, BoardRevisionDensiflorus
from .sensor import (
    RFSwitchState,
    SensorFragment,
    SensorFragmentHeader,
    SensorMessage,
    SensorMessageReassembler,
    SensorPacket,
)
from .sensor_backlog import BacklogField, BacklogFilter, SensorBacklog
from .sensor_calibration import ClockReferenceScope, SensorCalibration
from .calibration import Antenna, CalibrationState, AntennaCorrection, CalibrationGroup, Calibration
from . import waveforms, steering
from .sensor_cluster import ClusterCollisionError, SensorCluster
from .wifi import (
    FrameControl,
    SequenceControl,
    WiFiFrameKey,
    WiFiPhyMode,
    WiFiPhyRate,
    WiFiTxPower,
)
from . import board_iq
from .board_iq import IQCapability
from .iq_backlog import IQBacklog, IQBacklogFilter
from .iq_cluster import CHUNK_SAMPLES, IQCluster
from .iq_rx_stream import IQStreamBlock, IQStreamPacket
from .iq_accum_cluster import IQAccumCluster
from .iq_packet import (
    IQ_ACCUM_TYPE_HEADER,
    IQ_CHUNK_TYPE_HEADER,
    IQ_CHUNK_SAMPLE_WORDS,
    IQ_CHUNK_FLAG_SIGNAL_CAPTURE,
    IQ_CHUNK_FLAG_SIGNAL_FIRST,
    IQ_CHUNK_FLAG_SIGNAL_LAST,
    IQAccumPacket,
    IQChunkPacket,
)
from .iq_signal_capture import (
    IQ_SIGNAL_BANK_CHUNKS,
    IQ_SIGNAL_MAX_CAPTURE_CHUNKS,
    IQSignalAssembler,
    IQSignalCapture,
)
from .iq_receiver import DECIM_TO_FS, SENSOR_COUNT, IQCalibrationError, IQReceiver, iq_receiver_config
from .iq_transmitter import IQTransmitter
from .clock_group import ClockGroup
from .pool import Pool, Aperture, AntennaSelection
import logging as _logging
import sys as _sys

board.Board.register_capability("wifi_rx", board_wifi_rx.WiFiRxCapability)
board.Board.register_capability("wifi_tx", board_wifi_tx.WiFiTxCapability)
board.Board.register_capability("iq", board_iq.IQCapability)

from .wifi_iq import WiFiIQPacket, WiFiIQCapability, WiFiIQReceiver
from .board_ble import BLECapability
from .ble_packet import BLEPacket
from .ble_cluster import BLECluster
from .ble_backlog import BLEBacklog
from .delivery import ClusterSource, Subscription
from .ble_phase_history import BLEPhaseHistory
from .ble_receiver import BLEReceiver, BLECalibrationError
from .ble_calibration import BLECalibration
from .ble_processing import BLEPhase
from .ble_iq import BLEPacketIQ, BLEChannelResponse
from .ble_beamforming import BLEBeamformer, BLEBeamformingConfig, BLEBeamformingResult
from .beamforming import Beamformer, beamform, beamform_snapshots, SnapshotBeamformer, BeamformingHistory, BeamformingResult, ComplexField, CovarianceEstimate, MeasurementAxes, fit_polarized_wave
from .receiver_buffer import BufferPolicy, BufferStats
from .configuration import ConfigurationContext, ConfigurationUpdate

board.Board.register_capability("wifi_iq", WiFiIQCapability)
Pool.register_receiver("wifi_iq", WiFiIQReceiver, sensor_mode="wifi_iq")
board.Board.register_capability("ble", BLECapability)
Pool.register_receiver("wifi", WiFiTransceiver, sensor_mode="wifi")
Pool.register_receiver("iq", IQReceiver, sensor_mode="iq_rx")
Pool.register_receiver("ble", BLEReceiver, sensor_mode="ble")

__version__ = "0.2.0"
__title__ = "pyespargos"
__description__ = "Python library for working with the ESPARGOS WiFi channel sounder"
__uri__ = "http://github.com/ESPARGOS/pyespargos"


class ColorFormatter(_logging.Formatter):
    """Formatter that adds ANSI colors based on log level."""

    RESET = "\033[0m"
    COLORS = {
        _logging.DEBUG: "\033[37m",  # white
        _logging.INFO: "\033[32m",  # green
        _logging.WARNING: "\033[33m",  # yellow
        _logging.ERROR: "\033[31m",  # red
        _logging.CRITICAL: "\033[31m",  # red
    }

    def __init__(self, fmt=None, **kwargs):
        super().__init__(fmt, **kwargs)

    def format(self, record):
        color = self.COLORS.get(record.levelno, self.RESET)
        msg = super().format(record)
        return f"{color}{msg}{self.RESET}"


class Logger:
    """
    Logger class for pyespargos. This class is a singleton and should be used to modify the logging level of the library.
    """

    _logger = _logging.getLogger("pyespargos")
    _stderr_handler = _logging.StreamHandler(_sys.stderr)
    _stderr_handler.setFormatter(ColorFormatter("[%(name)-20s] %(message)s"))
    _logger.addHandler(_stderr_handler)
    _logger.setLevel(level=_logging.INFO)

    @classmethod
    def get_level(cls):
        """
        Returns the current logging level of the logger.
        """
        return cls._logger.getEffectiveLevel()

    @classmethod
    def set_level(cls, level):
        """
        Sets the logging level of the logger.
        """
        cls._logger.setLevel(level=level)


def _load_addons():
    """
    Load ESPARGOS addon packages.

    Addons extend pyespargos on import, e.g. by registering additional Board
    capabilities or application modalities. Two discovery mechanisms are
    supported:

    - Addon checkouts in the ``addons/`` directory of a pyespargos repository
      checkout: every package named ``espargos_*`` inside a subdirectory of
      ``addons/`` is imported automatically.
    - Installed addon packages that declare an entry point in the
      ``espargos.addons`` group.

    A failing addon import is logged but never prevents pyespargos itself
    from loading. Safe to call more than once. Already-imported addons are
    skipped.
    """
    import importlib
    import importlib.metadata
    import pathlib

    addons_dir = pathlib.Path(__file__).resolve().parents[1] / "addons"
    if addons_dir.is_dir():
        for package_init in sorted(addons_dir.glob("*/espargos_*/__init__.py")):
            package_name = package_init.parent.name
            # IQ is built in; ignore obsolete addon checkouts on upgrade.
            if package_name == "espargos_iqsampling":
                continue
            if package_name in _sys.modules:
                continue
            checkout_dir = str(package_init.parents[1])
            if checkout_dir not in _sys.path:
                _sys.path.insert(0, checkout_dir)
            try:
                importlib.import_module(package_name)
                Logger._logger.info(f"Loaded ESPARGOS addon {package_name!r} from {checkout_dir}")
            except Exception:
                Logger._logger.exception(f"Failed to load ESPARGOS addon {package_name!r}")

    try:
        addon_entry_points = importlib.metadata.entry_points(group="espargos.addons")
    except Exception:
        addon_entry_points = ()
    for entry_point in addon_entry_points:
        package_name = entry_point.value.partition(":")[0]
        if package_name == "espargos_iqsampling":
            continue
        if package_name in _sys.modules:
            continue
        try:
            entry_point.load()
            Logger._logger.info(f"Loaded ESPARGOS addon {entry_point.name!r}")
        except Exception:
            Logger._logger.exception(f"Failed to load ESPARGOS addon {entry_point.name!r}")


_load_addons()

"""SDK for operating ESPARGOS arrays."""

import logging as _logging
import sys as _sys

from . import algorithms, polarization, steering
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
from .pool import Pool, Aperture, SensorSelection
from .clock_group import ClockGroup
from .array_geometry import AperturePose, ArrayGeometry, AntennaOrientation
from .calibration import Sensor, CalibrationState, SensorCorrection, CalibrationGroup, Calibration, CalibrationError, CalibrationStore, fit_phase_delay
from .delivery.assembler import ClusterAssembler
from .sensor_calibration import ClockReferenceScope, SensorCalibration
from .configuration import ConfigurationContext, ConfigurationUpdate
from .revisions import BoardRevision, BoardRevisionDensiflorus, EspargosOne
from .hardware.sensor import (
    RFSwitchState,
    SensorFragment,
    SensorFragmentHeader,
    SensorMessage,
    SensorMessageReassembler,
    SensorPacket,
)
from .delivery.backlog import BacklogField, SensorBacklog
from .delivery.buffer import BufferPolicy, BufferStats
from .delivery.cluster import ClusterCollisionError, SensorCluster
from .delivery.subscriptions import ClusterSource, Subscription
from .wifi.association import FrameCandidate, FrameMatch, FrameSignature
from .wifi.backlog import CSIBacklog, exclude_11b, source_mac_matches
from .wifi.frames import (
    FrameControl,
    SequenceControl,
    WiFiFrameKey,
    WiFiPhyMode,
    WiFiPhyRate,
    WiFiTxPower,
)
from .wifi.iq import WiFiIQPacket, WiFiIQCapability, WiFiIQReceiver, WiFiIQCluster
from .wifi.native.calibration import CSICalibration
from .wifi.native.capability import WiFiRxCapability
from .wifi.native.cluster import CSICluster
from .wifi.native.packet import CSIPacket
from .wifi.transceiver import WiFiTransceiver
from .wifi.tx.capability import WiFiTxCapability
from .wifi.tx.packet import WiFiTxReportPacket
from .wifi.tx.schedule import WiFiTxConfig
from .ble.backlog import BLEBacklog
from .ble.capability import BLECapability
from .ble.cluster import BLECluster
from .ble.iq import BLEPacketIQ, BLEChannelResponse
from .ble.packet import BLEPacket
from .ble.processing import BLEPhase
from .ble.receiver import BLEReceiver, BLECalibrationError
from .iq.capability import IQCapability
from .iq.rx.accum_cluster import IQAccumCluster
from .iq.rx.backlog import IQBacklog
from .iq.rx.cluster import CHUNK_SAMPLES, IQCluster
from .iq.rx.measurements import IQMeasurements
from .iq.rx.packet import (
    IQ_ACCUM_TYPE_HEADER,
    IQ_CHUNK_TYPE_HEADER,
    IQ_CHUNK_SAMPLE_WORDS,
    IQ_CHUNK_FLAG_SIGNAL_CAPTURE,
    IQ_CHUNK_FLAG_SIGNAL_FIRST,
    IQ_CHUNK_FLAG_SIGNAL_LAST,
    IQAccumPacket,
    IQChunkPacket,
)
from .iq.rx.receiver import DECIM_TO_FS, SENSOR_COUNT, IQCalibrationError, IQReceiver, iq_receiver_config
from .iq.rx.signal_capture import (
    IQ_SIGNAL_BANK_CHUNKS,
    IQ_SIGNAL_MAX_CAPTURE_CHUNKS,
    IQSignalAssembler,
    IQSignalCluster,
)
from .iq.rx.stream import IQStreamCluster, IQStreamPacket
from .iq.tx.transmitter import IQTransmitter
from .beamforming import DirectionEstimator, BeamformingHistory, DirectionEstimate, SpatialMeasurement, MeasurementAxes, fit_polarized_wave

from .modes import Mode, CalibrationContext, register_mode, registered_modes, get_mode
from .reference import Reference
from . import configuration as _configuration
from .iq.calibration import orchestration as _iq_calibration
from .wifi.native import scoped_calibration as _wifi_calibration

# Registration order is calibration order: IQ first (it re-locks its sensors), then the packet modes.
register_mode(
    Mode(
        "iq_rx",
        receiver=IQReceiver,
        configure=_configuration._iq_rx,
        configuration=_configuration._read_iq_rx,
        plan_calibration=_iq_calibration.plan,
        calibrates=("iq_rx", "iq_tx"),
        calibration_options={"iq_rx": {}, "iq_tx": {"method": "reciprocity", "path": "reference"}},
        check_calibration_options=_iq_calibration.check_options,
        capabilities={"iq": IQCapability},
    )
)
register_mode(Mode("iq_tx", configure=_configuration._iq_tx, configuration=_configuration._read_iq_tx))
register_mode(
    Mode(
        "wifi",
        receiver=WiFiTransceiver,
        configure=_configuration._wifi,
        configuration=_configuration._read_wifi,
        plan_calibration=_wifi_calibration.plan,
        calibration_options={"wifi": {"duration": 2}},
        check_calibration_options=_wifi_calibration.check_options,
        capabilities={"wifi_rx": WiFiRxCapability, "wifi_tx": WiFiTxCapability},
    )
)
register_mode(
    Mode(
        "ble",
        receiver=BLEReceiver,
        configure=_configuration._ble,
        configuration=_configuration._read_ble,
        plan_calibration=lambda context, sensors: lambda: context.pool.ble._calibrate(sensors, **context.options["ble"]),
        calibration_options={"ble": {"samples": 8, "timeout": 8.0, "reference_address": None}},
        capabilities={"ble": BLECapability},
    )
)
register_mode(
    Mode(
        "wifi_iq",
        receiver=WiFiIQReceiver,
        configure=_configuration._wifi_iq,
        configuration=_configuration._read_wifi_iq,
        plan_calibration=lambda context, sensors: lambda: context.pool.wifi_iq._calibrate(sensors, **context.options["wifi_iq"]),
        calibration_options={"wifi_iq": {"timeout": 10}},
        capabilities={"wifi_iq": WiFiIQCapability},
    )
)

# The supported developer API. Other names in this module (wire constants, packet and
# capability classes) stay importable for low-level work but may change between releases.
__all__ = [
    # system
    "Pool",
    "SensorSelection",
    "Aperture",
    "ClockGroup",
    "Sensor",
    "Reference",
    "Board",
    "Logger",
    # modes
    "Mode",
    "register_mode",
    "registered_modes",
    "get_mode",
    "CalibrationContext",
    "ConfigurationContext",
    "ConfigurationUpdate",
    "BoardCapability",
    # mode handles
    "WiFiTransceiver",
    "WiFiIQReceiver",
    "BLEReceiver",
    "IQReceiver",
    "IQTransmitter",
    # captures and their delivery
    "ClusterAssembler",
    "SensorCluster",
    "CSICluster",
    "WiFiIQCluster",
    "BLECluster",
    "IQCluster",
    "IQAccumCluster",
    "IQStreamCluster",
    "IQSignalCluster",
    "ClusterSource",
    "Subscription",
    "SensorBacklog",
    "BacklogField",
    "CSIBacklog",
    "BLEBacklog",
    "IQBacklog",
    "BufferPolicy",
    "BufferStats",
    # calibration
    "Calibration",
    "CalibrationGroup",
    "CalibrationState",
    "SensorCorrection",
    "CalibrationStore",
    "CalibrationError",
    "fit_phase_delay",
    "BLECalibrationError",
    "IQCalibrationError",
    # geometry and direction finding
    "ArrayGeometry",
    "AperturePose",
    "AntennaOrientation",
    "DirectionEstimator",
    "DirectionEstimate",
    "BeamformingHistory",
    "SpatialMeasurement",
    "MeasurementAxes",
    "fit_polarized_wave",
    "algorithms",
    "polarization",
    "steering",
    # errors
    "EspargosAPIVersionError",
    "EspargosHTTPStatusError",
    "EspargosStreamConnectionError",
    "EspargosUnexpectedResponseError",
    "ClusterCollisionError",
]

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

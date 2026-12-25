#!/usr/bin/env python

import PyQt6.QtWidgets
import PyQt6.QtCore
import PyQt6.QtQml

import espargos

import re
import signal
import subprocess
import json
import os
import sys
import threading
import argparse
import copy
import yaml
import logging

from . import limit_math_threads
from .config_manager import ConfigManager, deep_update
from .settings import MAC_ADDRESS, Group, Schema, SettingsError, Switch, Text, flatten, nested


class ESPARGOSApplication(PyQt6.QtWidgets.QApplication):
    """
    Generic base class for ESPARGOS demo applications.

    This class provides the functionality shared by all ESPARGOS demos:
    - Command-line argument parsing (config file support)
    - YAML configuration loading
    - QML engine initialization
    - Pool lifecycle management (creation, start-up, calibration, teardown)

    The concrete sensing modality is supplied by a subclass such as
    :class:`.ESPARGOSWiFiApplication`, which implements the pool factory
    (:meth:`_create_receiver`) and may provide a receiver-drawer backend
    (:meth:`_create_pool_drawer`) and a calibration procedure
    (:meth:`_calibrate_pool`).

    Optional features are added through cooperative mixins that a demo
    combines as needed, for example :class:`CombinedArrayMixin` or the
    CSI-specific mixins from :mod:`demos.wifi.common.application`.
    """

    REQUIRES_LAYOUT = False

    # Every class can declare settings, and override the defaults of settings that it inherits.
    # See demos/common/settings.py.
    SETTINGS = {
        "generic": Group(
            "Window",
            kiosk_mode=Switch(False, "Kiosk mode", "Fill the screen, for public displays"),
        ),
    }
    DEFAULTS = {}

    # The "receiver" settings have a panel of their own, which applies them to the array
    RECEIVER_PANEL = True

    # Sections of a configuration file that describe the array instead of the demo
    LAYOUT_SECTIONS = ("boards", "clock_groups", "apertures", "installation_residual", "array", "combined-array", "reference_controller")

    startupErrorChanged = PyQt6.QtCore.pyqtSignal()
    progressChanged = PyQt6.QtCore.pyqtSignal()
    initComplete = PyQt6.QtCore.pyqtSignal()
    appConfigChanged = PyQt6.QtCore.pyqtSignal(dict)  # Emitted when app config changes, with the changed keys

    settingGroupsChanged = PyQt6.QtCore.pyqtSignal()
    noteChanged = PyQt6.QtCore.pyqtSignal()

    def __init__(
        self,
        argv: list[str],
        argparse_parent: argparse.ArgumentParser = None,
    ):
        self.schema = Schema.of(type(self))
        if "--describe-settings" in argv:
            print(json.dumps(self.schema.describe()))
            sys.exit()
        limit_math_threads()
        # On Windows the threaded Qt Quick loop can stall popup transitions
        # and chart redraws even while acquisition continues. Keep the GPU
        # renderer and run the scene graph on the GUI thread by default.
        if sys.platform == "win32":
            os.environ.setdefault("QSG_RENDER_LOOP", "basic")
        # Shared controls must use the same Material style as the demo shell.
        os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Material")
        super().__init__(argv)

        # Basic app initialization
        self.ready = False
        self._startup_error = ""
        self._note = ""
        self.initComplete.connect(self.progressChanged)
        self.engine = PyQt6.QtQml.QQmlApplicationEngine()
        self.logger = logging.getLogger(f"demo.{type(self).__name__}")

        demo_logger = logging.getLogger("demo")
        if not demo_logger.handlers:
            handler = logging.StreamHandler(sys.stderr)
            handler.setFormatter(espargos.ColorFormatter("[%(tag)s] %(message)s"))
            demo_logger.addHandler(handler)
            demo_logger.setLevel(logging.INFO)
        self.aboutToQuit.connect(self._tear_down)
        # Ctrl+C ends the event loop like closing the window does, so the pool
        # is closed. Python only notices the signal while it runs, hence the
        # idle timer. quit() is queued because the handler can run inside any slot.
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, lambda *_: PyQt6.QtCore.QMetaObject.invokeMethod(self, "quit", PyQt6.QtCore.Qt.ConnectionType.QueuedConnection))
            self._interrupt_timer = PyQt6.QtCore.QTimer(self)
            self._interrupt_timer.timeout.connect(lambda: None)
            self._interrupt_timer.start(200)
        self._qml_ok = True

        # Parse command-line arguments
        parser = argparse.ArgumentParser(
            parents=[argparse_parent] if argparse_parent else [],
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog="Settings for -o/--option (on the command line) or -c/--config (in a YAML file):\n" + self.schema.help(),
        )
        self._add_config_arguments(parser)
        parser.add_argument(
            "-o",
            "--option",
            action="append",
            default=[],
            metavar="KEY=VALUE",
            help="Change a setting, e.g. -o generic.kiosk_mode=true. Can be repeated, and takes precedence over the configuration file",
        )
        parser.add_argument("--describe-settings", action="store_true", help="Print all settings as JSON and exit")
        parser.add_argument("--from-launcher", action="store_true", help=argparse.SUPPRESS)  # leaving kiosk mode leads back to it

        # Let mixins add their arguments
        self._add_argparse_arguments(parser)

        self.args = parser.parse_args(argv[1:])

        # The settings with their values, next to the layout of the array
        self.initial_config = {"pool": {"hosts": []}, **self.schema.defaults()}
        # Only what the user chose, as {full name: value}
        self.chosen_settings = {}
        try:
            if self.args.config is not None:
                with open(self.args.config, encoding="utf-8-sig") as config_file:
                    config = yaml.safe_load(config_file)
                if not isinstance(config, dict):
                    raise SettingsError(f"{self.args.config} must contain a YAML object at the root")
                self._load(config)
            for option in self.args.option:
                self._load(self._parse_option(option))
            # A gain only has an effect in manual mode, so choosing one also chooses the mode
            if {"receiver.rx_gain", "receiver.fft_gain"} & self.chosen_settings.keys() and "receiver.gain_mode" in self.schema.settings.keys() - self.chosen_settings.keys():
                self._load({"receiver": {"gain_mode": "manual"}})
        except SettingsError as error:
            parser.error(str(error))

        if getattr(self.args, "clock_group", None) and (self.initial_config.get("boards") or getattr(self.args, "single_array", None)):
            parser.error("Choose either --clock-group or an array layout (-c or -s)")

        # Let mixins process their arguments and update config
        try:
            deep_update(self.initial_config, self.schema.adapt(self.initial_config, self.chosen_settings))
            self._process_args()
        except SettingsError as error:
            parser.error(str(error))

        # Configuration managers
        self._init_config_managers()

    def _load(self, config):
        """Take over a configuration from the user, which can also contain the layout of the array."""
        config = copy.deepcopy(config)
        layout = {name: config.pop(name) for name in self.LAYOUT_SECTIONS if name in config}
        if isinstance(config.get("pool"), dict) and "hosts" in config["pool"]:
            layout["pool"] = {"hosts": config["pool"].pop("hosts")}
            if not config["pool"]:
                del config["pool"]
        chosen = self.schema.check(config)
        self.chosen_settings.update(chosen)
        deep_update(self.initial_config, layout)
        deep_update(self.initial_config, nested(chosen))

    def _parse_option(self, option):
        name, separator, value = option.partition("=")
        if not separator:
            raise SettingsError(f"Expected KEY=VALUE instead of {option!r}")
        # Values are written as in a YAML file, except that YAML reads a MAC address made of digits as a base-60 number
        if not re.fullmatch(MAC_ADDRESS, value):
            try:
                parsed = yaml.safe_load(value)
            except yaml.YAMLError:
                parsed = value
            if parsed is None or not isinstance(self.schema.settings.get(name), Text) or isinstance(parsed, (str, list)):
                value = parsed
        if name == "pool.hosts" and isinstance(value, str):
            value = [host.strip() for host in value.split(",")]
        return nested({name: value})

    def chosen_receiver_settings(self):
        """Receiver settings to apply at the start. The array decides about all others."""
        return {name: value for name, value in self.initial_config["receiver"].items() if value is not None}

    def change_setting(self, name, **details):
        """Adapt the description of a setting to what the connected array can do, for example the ``range`` of a number."""
        setting = self.schema.settings[name]
        if any(getattr(setting, detail) != value for detail, value in details.items()):
            vars(setting).update(details)
            self.settingGroupsChanged.emit()

    @PyQt6.QtCore.pyqtProperty("QVariantList", notify=settingGroupsChanged)
    def settingGroups(self):
        return self.schema.describe(running=True)

    @PyQt6.QtCore.pyqtSlot()
    def copySettings(self):
        """Put the settings that differ from the defaults on the clipboard, as a configuration file for -c."""
        self.clipboard().setText(self.settings_as_yaml())

    def settings_as_yaml(self):
        """What the user chose at the start or in the panels. Everything else stays up to the demo and the array."""
        current = flatten(self.appconfig.get())
        chosen = {*self.chosen_settings, *self.appconfig.chosen}
        if self.RECEIVER_PANEL:
            current.update(flatten(self.receiverconfig.get(), "receiver."))
            chosen.update("receiver." + name for name in self.receiverconfig.chosen)
        settings = {name: current[name] for name, setting in self.schema.settings.items() if name in chosen & current.keys() and (setting.stored or current[name] != setting.default)}
        return yaml.safe_dump(nested(settings), sort_keys=False)

    def _on_update_app_state(self, newcfg):
        """
        Handler for app configuration changes.
        Override in subclasses to handle specific config changes, then call super()._on_update_app_state(newcfg).
        """
        self.appConfigChanged.emit(newcfg)
        self.appconfig.updateAppStateHandled.emit()

    def _on_generic_config_updated(self, newcfg):
        """
        Handler for generic configuration changes.
        Override in subclasses to handle specific config changes, then call super()._on_generic_config_updated(newcfg).
        """
        self.genericconfig.updateAppStateHandled.emit()

    def _add_config_arguments(self, parser):
        parser.add_argument("-c", "--config", help="Path to YAML configuration file to load")

    def _add_argparse_arguments(self, parser):
        """
        Hook for mixins to add command-line arguments.
        Override in mixins and call super()._add_argparse_arguments(parser).
        """
        if not self.REQUIRES_LAYOUT:
            source = parser.add_mutually_exclusive_group()
            source.add_argument("hosts", nargs="?", help="Comma-separated board addresses sharing one clock")
            source.add_argument(
                "-g",
                "--clock-group",
                action="append",
                type=self._parse_clock_group,
                metavar="HOST[,HOST...]",
                help="Boards sharing one clock. Repeat for each independent clock.",
            )

    @staticmethod
    def _parse_clock_group(value):
        try:
            return espargos.ClockGroup([host.strip() for host in value.split(",")])
        except ValueError as error:
            raise argparse.ArgumentTypeError(str(error)) from error

    def _process_args(self):
        """
        Hook for mixins to process command-line arguments.
        Override in mixins and call super()._process_args().
        """
        # If hosts are provided on command line, override pool config
        if getattr(self.args, "clock_group", None):
            self.initial_config["pool"]["hosts"] = [host for group in self.args.clock_group for host in group.hosts]
        elif getattr(self.args, "hosts", None):
            hosts = self.args.hosts.split(",")
            self.initial_config["pool"]["hosts"] = hosts

    def _init_config_managers(self):
        """
        Create the managers that connect the settings to their panels.
        Override in mixins and call super()._init_config_managers().
        """
        sections = {name: self.initial_config[name] for name in self.schema.root.members}
        self.genericconfig = ConfigManager(sections.pop("generic"), parent=self)
        self.genericconfig.updateAppState.connect(self._on_generic_config_updated)
        if self.RECEIVER_PANEL:
            self.receiverconfig = ConfigManager(sections.pop("receiver", {}), parent=self)
        self.appconfig = ConfigManager(sections, parent=self)
        self.appconfig.updateAppState.connect(self._on_update_app_state)

    def get_initial_config(self, *path, default=None):
        """
        Retrieve initial configuration value for given path.

        Examples:
            * self.get_initial_config("pool", "hosts", default=[])
            * self.get_initial_config("boards")

        Path can be either a sequence of keys, or a single key.
        """
        cfg = self.initial_config
        for key in path if isinstance(path, tuple) else (path,):
            if key in cfg:
                cfg = cfg[key]
            else:
                return default

        return cfg

    def initialize_qml(self, qml_file, context_props: dict | None = None):
        context = self.engine.rootContext()

        # Let mixins set up their context properties
        self._setup_qml_context(context)

        # Generic app config manager
        context.setContextProperty("genericconfig", self.genericconfig)

        # Provide backend and optional additional context properties
        context.setContextProperty("backend", self)
        context.setContextProperty("appconfig", self.appconfig)
        if self.RECEIVER_PANEL:
            context.setContextProperty("receiverconfig", self.receiverconfig)

        for key, value in (context_props or {}).items():
            if key not in ("backend", "appconfig"):
                context.setContextProperty(key, value)

        qml_url = qml_file.resolve().as_uri() if hasattr(qml_file, "as_uri") else qml_file
        self.engine.load(qml_url)

    def _setup_qml_context(self, context):
        """
        Hook for mixins to set up QML context properties.
        Override in mixins and call super()._setup_qml_context(context).
        """
        pass

    @classmethod
    def request_mode(cls, pool, *, boards=None):
        """Select this demo's controller profile and, for uniform arrays, sensor roles.

        Mixed-role IQ demos assign their own sensors after selecting the IQ controller.
        A dedicated reference controller is managed by calibration.
        """
        boards = pool.boards if boards is None else boards
        for board in boards:
            if board.api_version >= (4, 4):
                board.set_controller_mode(cls.CONTROLLER_MODE)
        if cls.SENSOR_MODE is None:
            return
        # Older WiFi-only boards already run CSI and have no sensor mode endpoint.
        hosts = [b.host for b in boards if cls.SENSOR_MODE != "wifi" or b.api_version[0] >= 4]
        if hosts:
            selection = pool if len(hosts) == len(pool.boards) else pool.select(boards=hosts)
            selection.configure(mode=cls.SENSOR_MODE)

    def _make_pool(self, *, layout=None, hosts=None):
        """Construct the SDK pool without opening hardware connections."""
        if getattr(self.args, "clock_group", None):
            return espargos.Pool(clock_groups=self.args.clock_group)
        if hosts is None:
            hosts = self.get_initial_config("pool", "hosts")
        if layout or self.get_initial_config("boards"):
            pool = espargos.Pool.from_config(layout or self.initial_config, hosts=hosts or None)
            if isinstance(self, CombinedArrayMixin):
                self._require_aperture(pool, coherent=self.REQUIRES_SHARED_CLOCK)
            return pool
        return espargos.Pool(hosts)

    @staticmethod
    def _require_aperture(pool, *, coherent=True):
        if len(pool.apertures) > 1 or pool.indexing_matrix is None or pool.occupancy_mask.sum() != len(pool.sensors):
            raise ValueError("This demo needs one aperture covering all boards in the pool")
        if coherent and len(pool.clock_groups) != 1:
            raise ValueError("This demo needs one shared clock group")

    @staticmethod
    def _default_tx_calibration(pool):
        # A splitter can distribute the reference without a return path to the master.
        if len(pool.hosts) == 1 and pool.clock_groups[0].master_host in (None, pool.hosts[0]):
            return "monitor"
        return "reciprocity"

    def initialize_pool(
        self,
        backlog_cb_predicate=None,
        additional_calibrate_args: dict = {},
        calibrate: bool = True,
    ):
        """
        Initialize the ESPARGOS pool for this application's sensing modality.

        Creates the boards and the modality's pool (:meth:`_create_receiver`) and,
        if the modality provides one, its receiver-drawer backend
        (:meth:`_create_pool_drawer`). On a background thread, the pool is
        then started and calibrated (:meth:`_calibrate_pool`); once the
        mixins' :meth:`_finalize_pool_init` hooks have completed as well, the
        application becomes ready and emits :code:`initComplete`.
        """
        # Let mixins prepare pool initialization
        additional_calibrate_args = self._prepare_pool_init(additional_calibrate_args)

        if not hasattr(self, "pool"):
            self.pool = self._make_pool()
        try:
            self.pool.open()
            self.receiver = self._create_receiver(self.pool)
            self.pooldrawer = self._create_pool_drawer()
        except Exception as error:
            try:
                self.pool.close()
            except Exception as cleanup:
                error.add_note(str(cleanup))
            raise

        def startup_failed(reason):
            self._startup_error = reason
            self.progressChanged.emit()
            self.startupErrorChanged.emit()

        def config_applied():
            def _init_worker():
                try:
                    complete = self._calibrate_pool(calibrate=calibrate, additional_calibrate_args=additional_calibrate_args)
                    self._finalize_pool_init(backlog_cb_predicate, calibrate and complete)
                except Exception as error:
                    self.logger.exception("Array initialization failed")
                    startup_failed(str(error) or type(error).__name__)
                    return

                self.ready = True
                self.initComplete.emit()

            threading.Thread(target=_init_worker, daemon=True).start()

        # If the modality provides a drawer backend, wait for its initial
        # configuration to be applied before starting the pool.
        if self.pooldrawer is not None:
            self.pooldrawer.initComplete.connect(config_applied)
            if hasattr(self.pooldrawer, "initFailed"):
                self.pooldrawer.initFailed.connect(lambda reason: (self.logger.error(reason), startup_failed(reason)))
        else:
            config_applied()

    def _create_receiver(self, owner: espargos.Pool) -> espargos.Pool:
        """
        Return this application's shared pool from the Pool owner.

        Must be implemented by a modality subclass such as
        :class:`.ESPARGOSWiFiApplication`.
        """
        raise NotImplementedError("ESPARGOSApplication does not implement a sensing modality; subclass e.g. ESPARGOSWiFiApplication instead")

    def _create_pool_drawer(self):
        """
        Create the receiver-drawer backend for this application's modality, or return None.

        A returned backend must provide a :code:`configManager()` accessor and
        an :code:`initComplete` signal that fires once its initial
        configuration has been applied; pool start-up and calibration are
        deferred until then.
        """
        return None

    def _calibrate_pool(self, calibrate: bool, additional_calibrate_args: dict) -> bool:
        """
        Perform the modality's calibration procedure on a background thread.

        Called after sensor-message reception has been started, before the
        application becomes ready. The default implementation does nothing.
        Modality subclasses override this with their calibration procedure and
        return False if the pool came up in a degraded state (calibration
        failed); feature mixins then finalize without calibration.
        """
        return True

    def _prepare_pool_init(self, additional_calibrate_args):
        """
        Hook for mixins to prepare pool initialization.
        Override in mixins and call super()._prepare_pool_init(additional_calibrate_args).
        Returns the (possibly modified) additional_calibrate_args.
        """
        return additional_calibrate_args

    def _finalize_pool_init(self, backlog_cb_predicate, calibrate):
        """
        Hook for mixins to finalize pool initialization.
        Override in mixins and call super()._finalize_pool_init(backlog_cb_predicate, calibrate).
        """
        pass

    def _tear_down(self):
        """Run the quit handler once. An exception that leaves a slot would abort the process."""
        if getattr(self, "_torn_down", False):
            return
        self._torn_down = True
        try:
            self.onAboutToQuit()
        except Exception:
            self.logger.exception("Shutdown did not complete")

    def onAboutToQuit(self):
        try:
            if hasattr(self, "backlog"):
                self.backlog.close()
        finally:
            try:
                if hasattr(self, "pool"):
                    self.pool.close()
            finally:
                if hasattr(self, "engine"):
                    self.engine.deleteLater()

    def exec(self):
        if not self._qml_ok:
            return -1
        return super().exec()

    @PyQt6.QtCore.pyqtProperty(str, notify=startupErrorChanged)
    def startupError(self):
        return self._startup_error

    def show_note(self, text):
        """Tell the user something that needs no answer, from any thread."""
        self.logger.warning(text)
        self._note = text
        self.noteChanged.emit()

    @PyQt6.QtCore.pyqtProperty(str, notify=noteChanged)
    def note(self):
        return self._note

    @PyQt6.QtCore.pyqtSlot()
    def closeNote(self):
        self._note = ""
        self.noteChanged.emit()

    @PyQt6.QtCore.pyqtProperty(bool, notify=progressChanged)
    def startupPending(self):
        return self._startup_pending()

    def _startup_pending(self):
        return not self.ready and not self._startup_error

    @PyQt6.QtCore.pyqtProperty(str, notify=progressChanged)
    def calibrationMessage(self):
        return self._calibration_message()

    def _calibration_message(self):
        return ""

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=initComplete)
    def initializing(self):
        return not self.ready

    @PyQt6.QtCore.pyqtProperty(bool, constant=False, notify=initComplete)
    def hasBacklog(self):
        return hasattr(self, "backlog")

    @PyQt6.QtCore.pyqtProperty(bool, constant=True)
    def kioskMode(self):
        return bool(self.genericconfig.get("kiosk_mode"))

    @PyQt6.QtCore.pyqtProperty(bool, constant=True)
    def returnToLauncher(self):
        return self.args.from_launcher

    @PyQt6.QtCore.pyqtSlot()
    def shutdownComputer(self):
        self._tear_down()
        subprocess.Popen(["systemctl", "poweroff"])
        self.quit()


class CombinedArrayMixin:
    """
    Mixin that adds combined array configuration support to an ESPARGOSApplication.

    Provides:
    - Single-array command-line argument (-s/--single-array)
    - Combined array configuration parsing
    - Automatic host extraction from combined array config
    - Cable length calibration support
    """

    REQUIRES_LAYOUT = True
    REQUIRES_SHARED_CLOCK = True

    def _add_argparse_arguments(self, parser):
        super()._add_argparse_arguments(parser)
        parser.add_argument(
            "-s",
            "--single-array",
            type=self._single_array_host,
            metavar="HOST",
            default="",
            help="Array consists of a single ESPARGOS device in horizontal orientation, specify host address (IP or hostname) of device",
        )

    @staticmethod
    def _single_array_host(value):
        if value.lower().endswith((".yml", ".yaml")) and not value.startswith("uart:"):
            raise argparse.ArgumentTypeError(f"use -c {value} to load an array configuration")
        return value

    def _process_args(self):
        super()._process_args()
        # In single-array mode, auto-generate combined array config
        if getattr(self.args, "single_array", None):
            host = self.args.single_array

            self.initial_config["boards"] = {"arr": {"host": host}}
            for key in ("apertures", "clock_groups"):
                self.initial_config.pop(key, None)

    def _prepare_pool_init(self, additional_calibrate_args):
        additional_calibrate_args = super()._prepare_pool_init(additional_calibrate_args)

        if not self.get_initial_config("boards"):
            raise ValueError("Provide an array layout with -c or a single board address with -s")

        self.pool = self._make_pool(layout=self.initial_config)
        self.indexing_matrix = self.pool.indexing_matrix
        self.n_rows, self.n_cols = self.indexing_matrix.shape
        self.antenna_orientations = self.pool.antenna_orientations
        self.initial_config["pool"]["hosts"] = self.pool.hosts

        return additional_calibrate_args

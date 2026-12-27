The common demo application framework
=====================================

The demo applications in ``demos/`` are Qt programs with a QML user
interface. They share one framework for the things every demo needs:
command-line options, the connection to the boards, a settings drawer,
calibration and error display. This page describes that framework for
readers who want to write a demo of their own or change an existing one.

The WiFi and WiFi IQ cameras show the same scene from two different
measurements. The WiFi camera reads CSI from the modem. The WiFi IQ camera
estimates CSI from the packet waveform. Each has its own receiver controls,
but both feed a CSI backlog into the same beamformer, camera overlay and QML
window. When writing a demo, start with the application that supplies
your measurement. You can reuse its controls even if your plot looks nothing
like a camera.

The framework lives in the checkout under ``demos/``. For a recorder or
another application without a Qt interface, use :class:`Pool <espargos.pool.Pool>` directly.

Choose a starting point
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 27 43 30

   * - Measurement
     - Application code
     - Example in ``demos/``
   * - Modem WiFi CSI
     - ``ESPARGOSWiFiApplication`` in ``wifi/common/application.py``
     - ``wifi/instantaneous-csi``
   * - CSI from WiFi packet IQ
     - ``ESPARGOSWiFiIQApplication`` in ``wifi_iq/common/application.py``
     - ``wifi_iq/camera``, ``wifi_iq/instantaneous-csi``
   * - BLE packet IQ
     - ``ESPARGOSBluetoothApplication`` in ``ble/common/application.py``
     - ``ble/phases-by-antenna``
   * - Raw IQ receive, transmit, or both
     - ``ESPARGOSIQApplication`` in ``iq/common/application.py``
     - ``iq/signal-analyzer``, ``iq/transmit-beamforming``, ``iq/mimo-radar``

Each application selects the controller profile on its sensing boards at
startup. WiFi, WiFi IQ and Bluetooth demos also request the corresponding
sensor mode. IQ demos share the ``iq`` controller profile and assign sensor
roles for the measurement. For example, the MIMO radar assigns its two corner
transmitters to ``iq_tx`` and its receiving sensors to ``iq_rx``.

Packet backlog controls
-----------------------

BLE, WiFi and WiFi IQ packet demos place **Packet backlog** at the top of
the App drawer. Use **Packets** to set the window size. Demos with an age
cutoff or a packet admission threshold also show **Max age** or **Min. antennas**.
WiFi storage and format filters appear below these controls.

Use ``common/BacklogWindowSettings.qml`` to bind these controls to a demo's
existing settings. CSI demos use ``wifi/common/CSIBacklogSettings.qml``,
which binds the packet count and storage filters to the CSI backlog. The
mixins in ``wifi/common/application.py`` declare the settings behind them.
Both WiFi demos subscribe to ``receiver.measurements``. When another sensor
reports a displayed packet, its existing backlog row gains that CSI.
Use ``backlog.version`` to detect such changes between redraws.

A pool for the whole application
--------------------------------

``ESPARGOSApplication`` reads the configuration and owns the Qt window and
shutdown hooks. Receive demos call ``initialize_pool()`` to open the pool and
set up their receiver. The application keeps both: ``self.pool`` takes
hardware settings, calibration and transmission control, and ``self.receiver``
delivers and corrects the data. The receiver, settings drawer and backlog use
the same board connections. When a demo needs antenna positions, ``CombinedArrayMixin``
loads the layout and cable lengths. Pass ``-c FILE`` for an assembled array or
``-s HOST`` for one board in its standard orientation.

Instantaneous CSI accepts boards from several apertures or clock groups.
The WiFi CSI and raw IQ cameras use one aperture on a shared clock.
The WiFi IQ camera does the same. The BLE camera estimates
a direction on each board and combines the resulting power maps, so its
boards can have independent clocks. See
:doc:`array-layouts` for layouts and :doc:`combined-arrays` for wiring.

CSI plots and cameras
---------------------

Both WiFi applications derive from ``CSIApplication``. Add ``CSIBacklogMixin``
to keep recent packets in ``self.backlog`` and ``SingleCSIFormatMixin`` to
read a training field with ``get_backlog_csi()``. Put the mixins before the
receiver application in the inheritance list. The WiFi IQ demos can use
the 802.11b channel estimate, OFDM common preamble, or training for a
selected spatial stream. The modem receiver exposes its L-LTF, HT and
HE training fields.

The two camera entry points are ``wifi/camera/main.py`` and
``wifi_iq/camera/main.py``. To change how both display CSI, edit
``wifi/camera/backend.py`` or ``wifi/camera/CSIWindow.qml``. To change WiFi IQ
acquisition or calibration, edit ``wifi_iq/common/``. Its drawer controls the
channel, automatic or manual gain, antenna feed and shared trigger. Selecting a transmitter
by MAC filters the backlog. Both instantaneous CSI demos share the plot code
in ``wifi/common/instantaneous_csi.py`` and the same chart window.

For example, run the WiFi IQ camera on channel 5 with the video input disabled::

   python demos/wifi_iq/camera/main.py -s 192.168.1.3 --no-camera \
       -o receiver.channel=5 -o receiver.rx_gain=30

All four radio cameras use the video and overlay components in
``demos/common/camera``. Their receiver-specific calculations stay with the
corresponding WiFi, BLE or IQ demo.

Drawers and workers
-------------------

The shared QML window accepts ``receiverDrawerComponent`` on the left and
``appDrawerComponent`` on the right. An omitted drawer has no button.
Each demo lays out its own controls. A ``Common.ConfigManager`` connects them to
the settings of the demo (see :ref:`demo-settings`) by their ``configKey``, such as ``"display.smoothing"``. ``initialize_qml()`` exposes the application as
``backend`` and the settings as ``appconfig`` and ``receiverconfig``. Pass additional objects in
``context_props``. For example, both CSI cameras use the same window and each
assigns a different receiver drawer in its own ``Main.qml``.

* **BLE.** ``BLEController`` handles tuning, reference acquisition and restoring
  receiver settings. ``ESPARGOSBluetoothApplication`` provides advertiser
  selection and a ``process_cluster()`` hook. Slow display processing runs on a
  worker that keeps the newest pending measurement per advertiser. The BLE
  camera uses the same discovery and worker lifecycle for multi-advertiser beamforming.
* **Raw IQ.** ``IQCaptureApplication`` selects receive roles and starts the receiver's processing worker.
  Use ``create_iq_controller()`` for a drawer that controls capture and
  synchronization. The signal analyzer uses the same time and spectrum displays
  for triggered IQ and :doc:`iq-receive-streaming`.
* **IQ transmission.** The beamforming demo exposes its worker as ``txcontrol``.
  It connects after QML loads, prepares the sensors, calibrates and starts
  playback. The window calls ``txcontrol.close()`` so the worker can mute the
  transmitters before Qt exits. The default calibration method is monitor for
  a standalone board and reciprocity for multiple boards or a dedicated
  master. Use ``-o calibration.method=monitor`` or ``reciprocity`` to choose the
  method for your wiring.

.. _demo-settings:

Settings
--------

A demo describes each of its settings once, in ``SETTINGS``. The command line,
the configuration file and the launcher all use this description, and the
controls in the drawers refer to its names::

   from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, Number, Switch

   class MyDemo(CSIBacklogMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
       SETTINGS = {
           "display": Group(
               "Display",
               mode=Choice("power", "View", options={"power": "Power", "phase": "Phase"}, level=ESSENTIAL),
               smoothing=Number(0.5, "Smoothing", "Average over this time", range=(0, 5), step=0.1, unit="s"),
               grid=Switch(True, "Show the grid", level=EXPERT),
           ),
       }
       DEFAULTS = {"packets": {"backlog_size": 32}}

Base classes and mixins contribute groups of their own. Groups with the same
name are merged, and ``DEFAULTS`` changes defaults that a base class
chose. The **level** decides how prominent a setting is. The launcher shows
essential settings first, and expert settings are hidden until somebody asks for them.
``when`` greys out a setting that has no effect because of another one, such as
the manual gain while the gain is automatic. A setting that only developers
would change should not be a setting at all, but a constant in the code.

``self.appconfig.get("display", "smoothing")`` returns the current value.
Override ``_on_update_app_state()`` to react to changes from the drawers. If
the program itself changes a setting, use ``self.appconfig.set()``, which updates the drawers, too.

To see all settings of a demo with their defaults, run it with ``--help``.
Choose a value at the start with ``-o``, or write several into a YAML file for ``-c``::

   python demos/wifi/camera/main.py -s 192.168.1.2 -o camera.enable=false -o packets.backlog_size=64

.. code-block:: yaml

   boards:
     array: {host: 192.168.1.2}
   apertures:
     panel: {boards: {array: {top_left: [0, 0]}}}
   camera:
     enable: false
   packets:
     backlog_size: 64

A command-line option wins over the file. Unknown names and values outside
the valid range end the program with an explanation. **Copy YAML** in the settings
of a demo in the launcher puts the settings that you changed on the clipboard in this format.

Demos in the launcher
~~~~~~~~~~~~~~~~~~~~~

A demo appears in the launcher if its directory contains a ``demo.yml`` and an ``icon.svg``.
Set ``transmits: true`` for demos that need transmit authorization and ``usb: true`` for those
that work over USB. ``separate_places: true`` means that the demo also works with arrays that do
not form one aperture, and ``separate_clocks: true`` that they do not need a shared clock.
Settings under ``options`` are passed on like those of ``-o``.

Settings stored on the array
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The array stores the settings of its WiFi receiver itself, such as the
channel. You can also change them in the web interface. If you do not choose
a value, the array's own value applies. The demo reads it and shows it in the RX
drawer, but does not write it. A value that you choose with ``-o``, in a file, in
the launcher or in the drawer is written to all boards of the array and stays there after the demo
ends. ``-o receiver.channel=null`` or **As set on the array** in the launcher returns to the array's value.

Several arrays, or the boards of a kit, can have different settings. The first one
then decides: the demo writes its settings to all others and shows a note about
the changes. Settings that you choose still replace those of all arrays. The RF
input stays as it is on each array, and so do settings without effect, such as a
fixed gain while the gain is automatic. Outside of the demos, the library never
changes an array to match another one. ``pool.configuration()`` raises an error instead.

Declare such a setting with ``stored=True``. Its default is only what the
launcher suggests first. The WiFi and WiFi IQ demos, the signal analyzer
and the transmit beams use settings from the array. The Bluetooth demos, the
IQ camera and the radars always start with their own settings, because they
only work with suitable ones.

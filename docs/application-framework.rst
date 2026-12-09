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
which binds the packet count and storage filters to the CSI backlog.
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
The WiFi IQ camera also accepts boards without a shared clock. Each board
measures a packet against its own phase reference, so the boards add to the
image without a common phase. The BLE camera estimates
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
       -o wifi_iq.channel=5 -o wifi_iq.rx_gain=30

All four radio cameras use the video and overlay components in
``demos/common/camera``. Their receiver-specific calculations stay with the
corresponding WiFi, BLE or IQ demo.

Drawers and workers
-------------------

The shared QML window accepts ``receiverDrawerComponent`` on the left and
``appDrawerComponent`` on the right. An omitted drawer has no button.
``initialize_qml()`` exposes the application as ``backend`` and the settings
as ``appconfig`` and ``genericconfig``. Pass additional objects in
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
  master. Use ``--tx-calibration`` to choose the method for your wiring.

Configuration
-------------

A demo declares its ``app`` settings and their defaults in ``DEFAULT_CONFIG``. The framework merges
these defaults with the YAML file passed via ``-c``, then applies each dotted
``-o KEY=VALUE`` override. Values use YAML types. Run a demo with ``--help`` to see its settings and defaults.

For instance, to keep a longer history in a CSI demo, use
``-o backlog.size=64``. To turn off video, pass
``-o app.camera.enable=false`` or use the equivalent YAML::

   app:
     camera:
       enable: false

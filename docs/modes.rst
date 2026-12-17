Sensor and controller modes
===========================

The radios on an ESPARGOS board can do several different jobs. They can
report WiFi channel measurements, record Bluetooth LE packets, capture raw
samples or transmit. A radio does one of these at a time, and the job it
currently does is its mode. This page lists the modes, their settings and
the rules for using different modes side by side.

Each board has eight sensor radios and a separate radio on the
controller. Choose a sensor mode based on what you want to measure or
transmit. Choose a controller mode based on the reference signal you need.
The controller continues to forward sensor data in every mode.

Sensor modes
------------

**WiFi**
   Measure the channel state information (CSI) that the WiFi modem reports
   for received packets. The same mode can also send scheduled WiFi packets
   and receive between transmissions. See :doc:`wifi-reception` and
   :doc:`wifi-transmission`.

**WiFi IQ**
   Capture the IQ waveform around a detected WiFi packet. Use
   ``pool.wifi_iq`` to estimate CSI from training symbols or subscribe on
   the board for the original samples. See :doc:`wifi-iq-reception`.

**BLE**
   Capture IQ samples of Bluetooth LE packets on one selected channel per
   board. Use the captures to identify packets or compare their phase across
   sensors. See :doc:`ble-reception`.

**IQ RX**
   Capture a waveform at a chosen center frequency without requiring a WiFi
   or BLE packet. Use this for signals with an unknown or custom modulation,
   or when you want to choose the capture trigger yourself. See :doc:`iq-reception`
   for triggered wideband captures and :doc:`iq-receive-streaming` for
   continuous narrowband samples.

**IQ TX**
   Transmit a waveform from a repeating buffer or a live stream. A sensor
   enters this mode muted. Both beamforming and streamed BLE transmission
   use IQ TX. See :doc:`iq-transmission` and :doc:`iq-transmit-streaming`.

.. _controller-modes:

Controller modes
----------------

The controller has one radio to generate a reference for the sensors or to
monitor a signal on the reference path. Its mode can differ from theirs.
For example, the controller can send WiFi packets while the sensors record
them in IQ RX.

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Controller mode
     - What the radio can do
   * - WiFi
     - Send reference packets on the configured WiFi channel and bandwidth.
   * - WiFi IQ
     - Send 20 MHz WiFi reference packets on the channel selected for WiFi IQ capture.
   * - BLE
     - Send LE 1M reference advertisements for BLE measurements.
   * - IQ
     - Generate a continuous tone or wideband noise, or receive IQ on the reference path. Monitoring and generation use the same radio and cannot run together.

Selecting a mode makes the corresponding reference available. Whether it
transmits depends on the reference settings. In Python, read the current
selection with ``board.get_controller_mode()`` and change it with
``board.set_controller_mode("wifi_iq")``.
The other values are ``wifi``, ``ble`` and ``iq``.

A controller can supply the reference even if none of its sensors participate.
See :ref:`choosing-the-clock-master` for the pool configuration and
:doc:`controller-radio` for generating a tone, noise or reference packets
and for monitoring the reference path from Python.

Sensor settings
---------------

Modes and their settings are written with one method.
:meth:`pool.configure() <espargos.pool.SensorSelection.configure>` assigns a mode to all sensors, and
``selection.configure()`` changes only a subset. The signature is
``configure(mode=None, **settings)``. Sensor modes are
``wifi``, ``wifi_iq``, ``ble``, ``iq_rx`` and ``iq_tx``. A mode rejects names it does not know with ``ValueError``. All boards are
validated before the first write.

Settings belong to a mode. A call can only change settings of the mode the
selected sensors are in, or of the mode it switches them to::

   pool.configure(mode="iq_rx", frequency_hz=2.45e9, rx_gain=30)
   pool.configure(rx_gain=40)                 # the sensors are in iq_rx
   pool.configure(tx_schedule={...})          # ValueError: not an iq_rx setting
   pool.configure(mode="wifi", tx_schedule={...})

You cannot prepare settings for a mode the sensors are not in. Pass them
together with ``mode`` when you switch. Naming the mode the sensors already
have is allowed and makes the call self-explanatory. When the selected
sensors are in different modes, every one of these modes must accept the
settings, so select the sensors of one mode first.

:meth:`selection.configuration() <espargos.pool.SensorSelection.configuration>`
returns the settings of the selected sensors under the same names, plus
``"mode"``. The values are plain and JSON-serializable, and ``configure()``
accepts them back. With ``per_sensor=True`` it returns ``{Sensor: settings}``.
Otherwise it raises ``ValueError`` when the selected sensors differ.

Settings shared by several modes keep one name:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Setting
     - Meaning
   * - ``frequency_hz``
     - Center frequency in Hz. In ``wifi``, ``wifi_iq`` and ``ble`` it must
       match a channel center.
   * - ``channel``
     - WiFi primary channel 1–14 or BLE channel 0–39.
   * - ``sample_rate_hz``
     - Complex sample rate in Sa/s.
   * - ``rx_gain``
     - Receive gain index. Setting it selects manual gain unless
       ``gain_mode`` is given.
   * - ``gain_mode``
     - ``"manual"``, ``"auto"`` or ``"expert"``.
   * - ``bandwidth_hz``
     - Analog filter bandwidth in Hz.
   * - ``feed``
     - The RF path of a sensor, for receiving and transmitting alike:
       ``"antenna_r"``, ``"antenna_l"``, ``"reference"`` or ``"isolated"``.
       Packet receivers (``wifi``, ``wifi_iq``, ``ble``) also accept
       ``"random"``.

The board-wide ``trigger_source`` applies to both shared WiFi IQ and Signal
capture. The pool resolves ``"auto"`` at shared capture startup. Set ``"network"``
to require the complete connected group or ``"legacy"`` for one trigger per board.

Each mode accepts these settings:

.. list-table::
   :header-rows: 1
   :widths: 12 88

   * - Mode
     - Settings
   * - ``wifi``
     - ``channel``, ``secondary_channel`` (-1, 0 or 1), ``frequency_hz``,
       ``feed``, ``mac_filter`` (a MAC address, a filter dictionary or
       ``False``), ``csi_acquisition`` (dictionary), ``cfo_correction_hz``
       (``"auto"`` or a value in Hz), ``gain`` (dictionary), ``tx_schedule``
       (dictionary with ``period_s``, ``offset_s``, ``mac``, ``power``,
       ``phy``, ``rate``, ``feed``, see :doc:`wifi-transmission`)
   * - ``ble``
     - ``channel``, ``frequency_hz``, ``rx_gain``, ``gain_mode``, ``feed``,
       ``phy``, ``decimation``, ``sensor_filter``,
       ``expert_gain_words``
   * - ``wifi_iq``
     - ``channel``, ``frequency_hz``, ``sample_rate_hz`` (20 MSa/s),
       ``rx_gain`` (0–76), ``gain_mode``, ``feed``, ``shared_trigger``, and the
       capture settings ``deadline_us``, ``ofdm_words``, ``dsss_words``,
       ``max_pps``, ``filter_bw_mhz``, ``trigger_mask``,
       ``expert_gain_words``
   * - ``iq_rx``
     - ``frequency_hz``, ``sample_rate_hz``, ``rx_gain``, ``gain_mode``,
       ``feed``, ``capture_path`` (``"wifi"`` or ``"bluetooth"``),
       ``bandwidth_hz``, ``bluetooth_filter_mode`` (``"centered"`` or
       ``"low_if"``), ``trigger`` (dictionary, see :doc:`iq-reception`),
       ``expert_gain_words``, ``dc_tracking``, and the sampling settings
       ``adc_source_sel``, ``bw_mhz``, ``second_chan``, ``loopback``,
       ``tx_tone_enable``, ``tx_tone0_step``, ``loopback_tx_gain``,
       ``loopback_rx_gain``, ``loopback_bb_gain``
   * - ``iq_tx``
     - ``frequency_hz``, ``sample_rate_hz`` (80, 40, 32 or 16 MSa/s),
       ``rf_gain``, ``bandwidth_hz``, ``feed``

Some settings apply to the whole board. Changing them requires selecting
every sensor of the board that is in that mode:

* ``wifi``: ``mac_filter``, ``csi_acquisition``, ``cfo_correction_hz`` and ``gain``.
* ``ble``: every setting except ``feed``.
* ``wifi_iq``: every setting except ``feed``, ``rx_gain`` and ``gain_mode``.
* ``iq_rx``: ``sample_rate_hz``, ``capture_path``, ``bandwidth_hz``,
  ``bluetooth_filter_mode``, ``trigger``, ``dc_tracking`` and the sampling settings.
* ``iq_tx``: ``sample_rate_hz``.

Sensors in other modes keep their settings.

``configure()`` forgets the calibration of sensors whose change invalidates
it, such as a retune, a sample-rate change or a switch between WiFi and IQ.
Gain and feed changes keep it. See :doc:`calibration`.

Antenna feeds
-------------

Each antenna of the board has two feeds with different polarizations,
slanted at +45° and −45°. A sensor uses one of them at a time. The ``feed``
setting selects the path, for reception and for IQ transmission alike:

.. list-table::
   :header-rows: 1
   :widths: 24 76

   * - Value
     - Path
   * - ``"antenna_r"``, ``"antenna_l"``
     - One of the two antenna feeds.
   * - ``"reference"``
     - The reference network of the board. The sensor receives the
       controller's reference signal and nothing from the antenna.
   * - ``"isolated"``
     - No connection.
   * - ``"random"``
     - Packet receivers only (``wifi``, ``wifi_iq``, ``ble``). The sensor
       picks one of the two antenna feeds for each packet, which lets you
       measure both polarizations over time.

Each sensor has its own feed, and you can change it while collecting
data. A change keeps the calibration::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi_iq", channel=11, feed="antenna_r")
       pool.select(sensors=[1, 3, 5, 7]).configure(feed="antenna_l")

A WiFi sensor can transmit its scheduled packets on one feed, the ``feed``
of its ``tx_schedule``, and receive on another between packets. See
:doc:`wifi-transmission`.

Mixing roles
------------

For example, to receive WiFi CSI on sensor 1 of each board in an 8×4
aperture kit and raw IQ on the other 28 sensors::

   from espargos import Pool

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6, sample_rate_hz=80e6)
       pool.select(sensors=[1]).configure(mode="wifi", channel=6)

       pool.iq_rx.measurements["interval"].subscribe(handle_iq)
       pool.wifi.measurements.subscribe(handle_csi)
       pool.start_processing()
       input("Press Enter to stop\n")

Here ``handle_iq`` and ``handle_csi`` are your measurement callbacks. By
default, each receiver waits for the sensors in its own mode. Results keep
the pool's sensor layout, with gaps for sensors that did not contribute.
To calibrate both groups across the kit, call ``pool.calibrate()``
after assigning the modes. See :doc:`calibration-procedures` for how the pool calibrates each role.

Each sensor has one role at a time. If two selections overlap, the later
mode change takes effect on the shared sensors. With mixed roles,
``pool.configuration()`` raises ``ValueError``. Read each role's selection or
pass ``per_sensor=True``.

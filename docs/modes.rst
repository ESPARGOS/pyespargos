Sensor and controller modes
===========================

Each ESPARGOS board has eight sensor radios and a separate radio on the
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
See :ref:`choosing-the-clock-master` for the pool configuration.

.. _reference-radio:

The reference radio
~~~~~~~~~~~~~~~~~~~

:attr:`pool.reference <espargos.pool.SensorSelection.reference>` is the
:class:`Reference <espargos.reference.Reference>` radio of the pool's clock
group: the controller that distributes the clock and generates the cabled
reference signal. In a pool with several clock groups, use
``selection.reference`` on a selection within one group.
``calibrate()`` prepares and restores the reference on its own. Use this
object to drive it explicitly, for example to look at a tone::

   pool.reference.configure("tone", frequency_hz=2437e6, backoff_db=10)
   print(pool.reference.configuration())
   pool.reference.configure("off")

``configure(signal=None, **settings)`` selects what the controller sends on
the reference path. Sensor settings are not touched, and ``None`` leaves a
setting unchanged.

.. list-table::
   :header-rows: 1
   :widths: 16 30 54

   * - ``signal``
     - Settings
     - Effect
   * - ``"tone"``
     - ``frequency_hz``, ``backoff_db``
     - A continuous tone, attenuated by ``backoff_db``. Above 2515 MHz the
       controller uses its high-band oscillator range, where the frequency
       is approximate.
   * - ``"noise"``
     - ``frequency_hz``, ``backoff_db``
     - Broadband noise around ``frequency_hz``.
   * - ``"packets"``
     - ``mode``, ``channel``, and for WiFi ``secondary_channel``, ``power``,
       ``interval_s``
     - Reference packets of packet mode ``"wifi"``, ``"ble"`` or
       ``"wifi_iq"``. Ends a tone or noise.
   * - ``"off"``
     - none
     - Ends a tone or noise and lets reference packets resume.

``configuration()`` returns the state under the same names: ``signal``,
``mode``, and the settings that apply. For a high-band tone it reports the
actual ``frequency_hz`` and ``approximate``. ``details`` holds the
controller's own report. ``pool.reference.board`` is the controller board.
Closing the pool ends a tone or noise that it started.

Sensor settings
---------------

Use :meth:`pool.configure() <espargos.pool.SensorSelection.configure>` to assign a mode to all sensors, or
``selection.configure()`` to change only a subset. The signature is
``configure(mode=None, **settings)``. Sensor modes are
``wifi``, ``wifi_iq``, ``ble``, ``iq_rx`` and ``iq_tx``. Settings belong to
the mode the sensors are in or switch to. A mode rejects names it does not
know with ``ValueError``. All boards are validated before the first write.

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
       (``"auto"`` or a value in Hz), ``gain`` (dictionary), ``schedule``
       (dictionary with ``period_s``, ``offset_s``, ``mac``, ``power``,
       ``phy``, ``rate``, ``feed``, see :doc:`wifi-transmission`)
   * - ``ble``
     - ``channel``, ``frequency_hz``, ``rx_gain``, ``gain_mode``, ``feed``,
       ``phy``, ``decimation``, ``capture_samples``, ``sensor_filter``,
       ``expert_gain_words``
   * - ``wifi_iq``
     - ``channel``, ``frequency_hz``, ``sample_rate_hz`` (20 MSa/s),
       ``rx_gain`` (0–76), ``gain_mode``, ``feed``, ``boot_sync``, and the
       capture settings ``deadline_us``, ``ofdm_words``, ``dsss_words``,
       ``max_pps``, ``filter_bw_mhz``, ``boot_trigger_mask``,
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
after assigning the modes. See :doc:`calibration` for how the pool calibrates each role.

Each sensor has one role at a time. If two selections overlap, the later
mode change takes effect on the shared sensors. With mixed roles,
``pool.configuration()`` raises ``ValueError``. Read each role's selection or
pass ``per_sensor=True``.

Antenna feeds
-------------

Each sensor connects to one of two antenna feeds, to the reference network
or to neither. The ``feed`` setting selects that path for reception and
for IQ transmission. A WiFi sensor can use one feed to transmit a scheduled
packet (the ``feed`` of its ``schedule``) and another to receive between
packets. On API 6 controllers you can change individual feeds while
collecting data::

   from espargos import Pool

   with Pool(["192.168.1.2"]) as pool:
       pool.configure(mode="wifi_iq", channel=11, feed="antenna_r")
       pool.select(sensors=[1, 3, 5, 7]).configure(feed="antenna_l")

The same selection works for WiFi CSI, BLE, raw IQ reception and IQ
transmission. On an older controller the feed is board-wide: select all
eight sensors of the board to change it.
See :doc:`control-api` for the wire format and WiFi packet transmission settings.

Adding a mode
-------------

The pool itself names no mode. Each mode is one registration,
:func:`espargos.register_mode() <espargos.register_mode>` with a
:class:`Mode <espargos.modes.Mode>`. The mode's name is the value passed to
``configure(mode=...)``, the name of its receiver on the pool
(``pool.<name>``) and the key of its options in ``calibrate(...)``. The five
built-in modes are registered the same way when ``espargos`` is imported.

An add-on registers its mode on import. Registration never changes
hardware. Registering the same ``Mode`` again is allowed. A different one
under an existing name raises ``ValueError``:

.. code-block:: python

   from espargos import ConfigurationUpdate, Mode, register_mode

   def plan_settings(context, settings):
       unknown = settings.keys() - {"channel", "feed"}
       if unknown:
           raise ValueError(f"Unsupported zigbee settings: {sorted(unknown)}")

       def apply():
           context.board.zigbee.set_config(settings)

       return ConfigurationUpdate(before_modes=apply if settings else None)

   def read_settings(context):
       config = context.board.zigbee.get_config()
       return {index: {"channel": config["channel"], "feed": config["feed"]}
               for index in context.sensors}

   def plan_calibration(context, sensors):
       timeout = context.options["zigbee"]["timeout"]

       def measure():
           measured = measure_zigbee_reference(context.pool, sensors, timeout)
           context.pool.calibrations.publish(measured)
           return measured

       return measure

   register_mode(Mode(
       "zigbee",
       receiver=ZigbeeReceiver,
       configure=plan_settings,
       configuration=read_settings,
       plan_calibration=plan_calibration,
       calibration_options={"zigbee": {"timeout": 5.0}},
       capabilities={"zigbee": ZigbeeCapability},
   ))

``ZigbeeReceiver``, ``ZigbeeCapability`` and ``measure_zigbee_reference`` stand for
the add-on's own code. The controller firmware must support the mode name.
The fields of ``Mode`` are:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Field
     - Purpose
   * - ``name``
     - The mode name, a public Python identifier.
   * - ``receiver``
     - ``factory(pool)`` returning the mode's receiver, a
       ``espargos.delivery.assembler.ClusterAssembler``.
       It becomes ``pool.<name>``. Omit it for modes without received data,
       such as ``iq_tx``.
   * - ``sensor_mode``
     - The mode whose sensors feed the receiver. It defaults to this mode.
       Set it for an additional receiver of another mode's data.
   * - ``configure``
     - ``planner(context, settings)`` returning a
       :class:`ConfigurationUpdate <espargos.configuration.ConfigurationUpdate>`.
       It owns the mode's settings and must reject unknown names. It may
       read hardware but must not write it. The writes go into the update's
       ``before_modes`` and ``after_modes`` actions, which run before and
       after the board's mode change. List the sensors whose calibration
       the change invalidates in ``invalidated``.
   * - ``configuration``
     - ``reader(context)`` returning ``{sensor_index: settings}`` for
       ``context.sensors`` as plain values that ``configure`` accepts back.
   * - ``plan_calibration``
     - ``planner(context, sensors)``. It validates without changing
       hardware and returns a function that measures, publishes to
       ``pool.calibrations`` and returns a
       :class:`Calibration <espargos.calibration.Calibration>`.
   * - ``calibrates``
     - The modes measured together by ``plan_calibration``. It defaults to
       this mode. ``iq_rx`` calibrates ``iq_rx`` and ``iq_tx`` in one
       measurement.
   * - ``calibration_options``
     - Default options per calibrated mode, such as
       ``{"wifi": {"duration": 2}}``. They define which options
       ``calibrate()`` accepts.
   * - ``check_calibration_options``
     - ``check(options)`` raising ``ValueError`` for bad values before the
       pool touches any hardware.
   * - ``capabilities``
     - Board capabilities the mode needs, as ``{name: BoardCapability subclass}``.
       Each becomes ``board.<name>``.

The settings planner and reader receive a
:class:`ConfigurationContext <espargos.configuration.ConfigurationContext>`
for one board: ``pool``, ``board``, ``board_index``, ``sensors`` (the
indices of the selected sensors in this mode), the sensor modes ``before``
and after the call (``modes``), and ``snapshot``, the board's IQ
configuration read at the start. The calibration planner receives a
:class:`CalibrationContext <espargos.modes.CalibrationContext>`: ``pool``,
the boards' ``configs``, ``roles`` (the mode of every sensor in the pool),
the ``clock_group`` being calibrated and ``options``, completed with each
mode's defaults.

:func:`espargos.registered_modes() <espargos.registered_modes>` lists
the modes in registration order, which is also the order of calibration.
:func:`espargos.get_mode(name) <espargos.get_mode>` returns one.

Boards, pools and sensors
=========================

Every program that uses ESPARGOS starts by creating a pool. The pool
connects to your boards, and you use it to choose sensors, change their
settings, calibrate them and receive or transmit. This page goes through
these tasks in that order.

In Python, a :class:`Board <espargos.board.Board>` represents one ESPARGOS array and a
:class:`Pool <espargos.pool.Pool>` groups one or more boards and owns their connections.
The boards need not form a regular arrangement.
Use the pool as a context manager so that streams are closed and transmissions
stopped when your program leaves the block:

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6)
       calibration = pool.calibrate()

You can also pass existing boards. The pool uses those exact objects and closes
them when it exits::

   from espargos import Board, Pool

   with Pool([Board("192.168.1.2"), Board("192.168.1.3")]) as pool:
       pool.configure(mode="wifi", channel=6)

.. raw:: html

   <span id="clock-groups"></span><span id="pool-clock-groups"></span>

Passing a list of boards declares that they share a clock. If the pool contains
independently clocked arrays, declare their :doc:`clock-groups` explicitly.

A pool built from addresses knows nothing about where the boards are
mounted. That is enough for reception and for transmission with explicit
per-sensor weights. For an aperture kit, load its layout file instead:

.. code-block:: python

   pool = Pool.from_config("config/aperture-kit-8x4.yml")

The file lists the boards with their names, the clock wiring and the
apertures, see :doc:`array-layouts`. Select the sensors of a panel with
``pool.apertures["panel"]``. Loading the file does not connect to hardware,
change modes or enable transmission.

Selecting sensors
-----------------

Each board has eight sensors with the hardware indices 0–7, and
:class:`Sensor(host, index) <espargos.calibration.Sensor>` identifies one of
them. The pool itself stands for all sensors of all its boards.
:meth:`pool.select() <espargos.pool.SensorSelection.select>` returns a
selection of some of them. A selection is a view of the same hardware. It
neither opens new connections nor owns a separate lifetime, and it has the
same methods as the pool.

To select all sensors of particular boards, name the boards. A board is
given as its name from the configuration file, its address or its
:class:`Board <espargos.board.Board>` object:

.. code-block:: python

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       one_board = pool.select(boards="ba1")
       receivers = pool.select(boards=["ba3", "ba4"])

To select the same sensors on several boards, pass their indices. These are
hardware indices, not row and column positions. They apply to every selected
board, which is every board of the pool when ``boards`` is left out:

.. code-block:: python

   first_on_each_board = pool.select(sensors=[0])
   three_on_one_board = pool.select(boards="ba1", sensors=[0, 2, 5])

To select different sensors on different boards, pass a mapping from board
to indices:

.. code-block:: python

   pair = pool.select(sensors={"ba1": [0], "ba2": [5]})

Selections of one pool combine with ``|``, which is useful when the parts
come from different places:

.. code-block:: python

   transmitters = pool.select(boards="ba1", sensors=[0]) | pool.apertures["panel"]

``selection.sensors`` lists the selected
:class:`Sensor <espargos.calibration.Sensor>` identities in pool order, and
``sensors=`` also accepts such a list. Calling ``select()`` on a selection
narrows it further and never adds sensors. ``pool.apertures[name]`` is a
selection too.

Configuring sensors
-------------------

:meth:`selection.configure(mode=None, **settings) <espargos.pool.SensorSelection.configure>`
is the one place hardware settings are written. ``mode`` switches the
selected sensors to that mode. Settings belong to a mode. A call can only
change settings of the mode the selected sensors are in, or of the mode it
switches them to. Any other setting raises ``ValueError``. Only the named
settings change, and ``None`` leaves a setting unchanged. The call validates everything on every board before the
first write and returns the selection.

:meth:`selection.configuration() <espargos.pool.SensorSelection.configuration>`
reads the settings back as a dictionary with the same names plus ``"mode"``.
``configure(**settings)`` accepts it again. It raises ``ValueError`` naming
the differing settings when the selected sensors disagree. Pass
``per_sensor=True`` for a ``{Sensor: settings}`` mapping instead::

   settings = pool.configuration()
   print(settings["mode"], settings["frequency_hz"], settings["feed"])
   for sensor, row in pool.configuration(per_sensor=True).items():
       print(sensor.host, sensor.index, row["mode"])

See :doc:`modes` for the settings of each mode, board-wide settings and an
example of mixing roles.

``configure()`` forgets the calibration that a change invalidates and keeps
the rest. Gain and feed changes preserve calibration. A failed mode change can
invalidate calibration for the entire selection, including boards that the
pool had yet to update. Recalibrate the affected selection before using its
phase corrections again.

Receiving
---------

:attr:`pool.wifi <espargos.pool.Pool.wifi>`, :attr:`pool.wifi_iq <espargos.pool.Pool.wifi_iq>`,
:attr:`pool.ble <espargos.pool.Pool.ble>` and :attr:`pool.iq_rx <espargos.pool.Pool.iq_rx>`
are the receivers of the four receiving modes. They share the pool's board
connections, and the pool manages their lifetime. Subscribe a callback to
``receiver.measurements`` and let the pool process incoming data::

   def handle(packet):
       print(packet.completion.sum(), "sensors reported")

   pool.wifi.measurements.subscribe(handle)
   pool.start_processing()

:doc:`receiving-measurements` describes subscriptions, partial results and
backlogs. :doc:`wifi-reception`, :doc:`wifi-iq-reception`,
:doc:`ble-reception` and :doc:`iq-reception` describe what each receiver
delivers. ``pool.get_endpoint("wifi")`` returns the same receiver by mode
name.

Transmitting
------------

WiFi packet transmission also uses :attr:`pool.wifi <espargos.pool.Pool.wifi>`, as described in
:doc:`wifi-transmission`.

:attr:`pool.iq_tx <espargos.pool.Pool.iq_tx>` provides waveform and beam controls, described in
:doc:`iq-transmission`. For live sources, see :doc:`iq-transmit-streaming`.
Both use the pool's connections and IQ receiver.
Beamformers across boards require geometry from :meth:`from_config() <espargos.pool.Pool.from_config>`.
A :class:`Pool <espargos.pool.Pool>` built from addresses alone supports explicit per-sensor
complex weights.
Creating these TX controls mutes transmission. Preparing a waveform or a
WiFi schedule does not start it.

:meth:`selection.start_transmission() <espargos.pool.SensorSelection.start_transmission>` starts what is
prepared on the selected sensors, and
:meth:`selection.stop_transmission() <espargos.pool.SensorSelection.stop_transmission>` stops it.
Both act on each selected sensor according to its mode:

.. list-table::
   :header-rows: 1
   :widths: 14 43 43

   * - Mode
     - ``start_transmission(amplitude=1.0)``
     - ``stop_transmission()``
   * - ``iq_tx``
     - Replays the prepared waveform, scaled by ``amplitude``.
     - Sends silence while replay continues, preserving calibration.
   * - ``wifi``
     - Sends the schedule prepared with ``configure(tx_schedule={...})``.
     - Pauses the schedule. The sensor keeps receiving.

Starting requires transmit authorization on each board and raises
``PermissionError`` without it. You enable it in the Settings of the
controller's web interface, and ``board.transmit_authorized`` reads the
current state::

   for board in pool.boards:
       print(board.host, board.transmit_authorized)

``start_transmission()`` raises ``ValueError`` when an IQ TX sensor
has no prepared waveform, when a WiFi sensor has no schedule, or when a
selected sensor is in a mode that does not transmit. ``amplitude`` applies
to IQ TX only. Sensors outside the selection keep their state. Closing the
pool mutes IQ TX and deactivates the WiFi schedules on the boards where this
pool started transmission.

Calibrating
-----------

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` calibrates every selected sensor in the mode it
is in. That is reception for WiFi, WiFi IQ, BLE and IQ RX sensors and transmission for IQ TX sensors. It returns a
:class:`Calibration <espargos.calibration.Calibration>`. :meth:`selection.calibrate() <espargos.pool.SensorSelection.calibrate>` returns only the requested sensor
coverage. To choose the measurements and their options, pass
:ref:`calibration procedures <calibration-procedures>`, for example
``pool.calibrate(espargos.WiFiReference(duration=4))``.
Results are stored in :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`, the store for the
measurements of every mode.
:meth:`selection.require_calibration("FR") <espargos.pool.SensorSelection.require_calibration>`
raises unless the selected receivers share a reference at the moment, and
:meth:`selection.calibration_provides() <espargos.pool.SensorSelection.calibration_provides>`
returns the levels a selection reaches. :attr:`pool.calibrating <espargos.pool.Pool.calibrating>`
tells whether a measurement is running.

:attr:`pool.reference <espargos.pool.SensorSelection.reference>` controls the reference signal that the
clock master's controller generates. ``calibrate()`` prepares and restores it
on its own. See :doc:`controller-radio`.

See :doc:`calibration` for measuring, applying and when to recalibrate,
:doc:`calibration-procedures` for the choice of measurements and
:doc:`calibration-groups` for sensor subsets.

Opening, closing and reconnecting
---------------------------------

Entering ``with pool:`` opens the connections and leaving it closes them.
For a GUI, call :meth:`pool.open() <espargos.pool.Pool.open>` and
:meth:`pool.close() <espargos.pool.Pool.close>` explicitly from its hardware
worker. A pool cannot be reopened after closing it.

The calls on this page are blocking. GUI applications should serialize
hardware operations on a worker thread, as the demos do. Do not close
individual boards or shared receivers while other parts of your application
are using the pool.

After a board lost power or its network connection, call
:meth:`pool.reconnect() <espargos.pool.Pool.reconnect>` to restart the
streams. :meth:`pool.reboot() <espargos.pool.Pool.reboot>` restarts every
board. Wait until the boards answer again, then reconnect. A reboot ends
every calibration::

   pool.reboot()
   time.sleep(20)
   pool.reconnect()
   pool.configure(mode="wifi", channel=6)
   pool.calibrate()

Errors and logging
------------------

Connection problems raise one of four exceptions that you can import from
``espargos``:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Exception
     - Raised when
   * - ``EspargosHTTPStatusError``
     - The controller answers a request with an error status. ``status``,
       ``path`` and ``body`` hold the details.
   * - ``EspargosUnexpectedResponseError``
     - The device at this address does not answer like an ESPARGOS
       controller.
   * - ``EspargosAPIVersionError``
     - The controller firmware uses an API version that this SDK does not
       support.
   * - ``EspargosStreamConnectionError``
     - The stream of sensor data could not be established.

Invalid settings raise ``ValueError`` before anything is written. Failed
calibrations raise :class:`CalibrationError <espargos.calibration.CalibrationError>`,
see :doc:`calibration`.

The SDK logs to the ``pyespargos`` logger at level ``INFO``. Change the
level with :class:`espargos.Logger`::

   import logging
   import espargos

   espargos.Logger.set_level(logging.WARNING)

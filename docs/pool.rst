Boards and pools
=====================

:class:`Board <espargos.board.Board>` represents one ESPARGOS array. :class:`Pool <espargos.pool.Pool>` groups one or more boards
and owns their connections. The boards need not form a regular arrangement.
Use it as a context manager so that streams are closed and transmissions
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

No geometry is needed for reception or explicit per-sensor TX weights.
For an aperture kit, load the existing configuration file instead:

.. code-block:: python

   pool = Pool.from_config("config/aperture-kit-8x4.yml")

:doc:`array-layouts` describes board inventory, clock wiring and named apertures.
Select a panel with ``pool.apertures["panel"]``. Loading it does not connect to hardware, change modes or enable
transmission. Entering ``with pool:`` opens the connections. For a GUI, call
:meth:`pool.open() <espargos.pool.Pool.open>` and :meth:`pool.close() <espargos.pool.Pool.close>` explicitly from its hardware worker.
A pool cannot be reopened after closing it.

.. raw:: html

   <span id="clock-groups"></span><span id="pool-clock-groups"></span>

Passing a list of boards declares that they share a clock. If the pool contains
independently clocked arrays, declare their :doc:`clock-groups` explicitly.

Choose sensors, then configure them
-----------------------------------

A selection is a view of the same hardware. It neither opens new connections
nor owns a separate lifetime. Select boards by object, address, or the names
from the configuration file:

.. code-block:: python

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       receivers = pool.select(boards=["ba3", "ba4"])
       receivers.configure(mode="iq_rx", frequency_hz=2437e6)

Choose individual sensors with hardware indices 0–7, rather than row/column
indices. The indices apply to each board in the selection:

.. code-block:: python

   selected = pool.select(boards="ba1", sensors=[0, 2, 5])
   selected.configure(mode="iq_rx", frequency_hz=2412e6)

Nested selections can only narrow the selected set. For different sensor
lists on different boards, pass explicit :class:`Sensor(host, index) <espargos.calibration.Sensor>` identities.
``pool``, ``pool.select(...)`` and ``pool.apertures[name]`` are all selections
with the same methods. ``selection.sensors`` lists the selected identities.

:meth:`selection.configure(mode=None, **settings) <espargos.pool.SensorSelection.configure>`
is the one place hardware settings are written. ``mode`` switches the
selected sensors to that mode. The settings belong to the mode the sensors
are in or switch to. Only the named settings change, and ``None`` leaves a
setting unchanged. The call validates everything on every board before the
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

Receive and transmit
---------------------

:attr:`pool.iq_rx <espargos.pool.Pool.iq_rx>`, :attr:`pool.wifi <espargos.pool.Pool.wifi>`,
:attr:`pool.wifi_iq <espargos.pool.Pool.wifi_iq>` and
:attr:`pool.ble <espargos.pool.Pool.ble>` provide shared receivers.
Use their callbacks and backlogs, with :class:`Pool <espargos.pool.Pool>` driving processing, as described in
:doc:`iq-reception`, :doc:`wifi-reception`, :doc:`wifi-iq-reception` and :doc:`ble-reception`. They use the same board connections,
and :class:`Pool <espargos.pool.Pool>` manages their lifetime.

WiFi packet transmission also uses :attr:`pool.wifi <espargos.pool.Pool.wifi>`, as described in
:doc:`wifi-transmission`.

:attr:`pool.iq_tx <espargos.pool.Pool.iq_tx>` provides waveform and beam controls, described in
:doc:`iq-transmission`. For live sources, see :doc:`iq-transmit-streaming`.
Both use the pool's connections and IQ receiver.
Beamspace steering across boards requires geometry from :meth:`from_config() <espargos.pool.Pool.from_config>`.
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
     - Sends the schedule prepared with ``configure(schedule={...})``.
     - Pauses the schedule. The sensor keeps receiving.

Starting requires transmit authorization on each board and raises
``PermissionError`` without it. It raises ``ValueError`` when an IQ TX sensor
has no prepared waveform, when a WiFi sensor has no schedule, or when a
selected sensor is in a mode that does not transmit. ``amplitude`` applies
to IQ TX only. Sensors outside the selection keep their state. Closing the
pool mutes IQ TX and deactivates the WiFi schedules on the boards where this
pool started transmission.

These calls are blocking. GUI applications should serialize hardware operations
on a worker thread, as the demos do. Do not close individual boards or shared
receivers while other parts of your application are using the pool.

Calibrate the configured roles
------------------------------

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` calibrates every selected sensor in the mode it
is in: reception for WiFi, WiFi IQ, BLE and IQ RX sensors and transmission for IQ TX sensors. It returns a
:class:`Calibration <espargos.calibration.Calibration>`. :meth:`selection.calibrate() <espargos.pool.SensorSelection.calibrate>` returns only the requested sensor
coverage. Options are keyed by mode, for example ``pool.calibrate(wifi={"duration": 4})``.
Results are published to :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`, the store for the
calibrations of every mode. ``pool.calibrations.covers(selection)`` tells whether a selection
can be corrected at the moment, and :attr:`pool.calibrating <espargos.pool.Pool.calibrating>`
whether a measurement is running.

:attr:`pool.reference <espargos.pool.SensorSelection.reference>` controls the reference signal that the
clock master's controller generates. ``calibrate()`` prepares and restores it
on its own. See :ref:`reference-radio`.

See :doc:`calibration` for sensor selection, measurement methods and when to recalibrate.

Reports and measurements
------------------------

Subscribe on a board if you want to inspect one sensor's capture as soon
as it arrives. For example, ``board.ble.subscribe_packets()`` gives you each
sensor's samples and metadata separately. Subscribe on the pool receiver
when you need the sensors that observed the same event. For direction
finding, that grouping keeps a late report from one packet from being
mistaken for part of the next.

.. figure:: _static/measurement-flow.svg
   :target: _static/measurement-flow.svg
   :alt: Individual sensor reports for events A and B arrive interleaved. A pool receiver groups the reports and shows event B is missing sensor 2.
   :align: center

   Reports for two events arrive interleaved. The pool groups them by
   event and keeps a gap for the sensor that missed event B.

Choose a source for the data you want. Each receiver exposes its captures as ``receiver.measurements``. Select a trigger mode with
``pool.iq_rx.measurements["interval"]``, for example, or subscribe to all modes.

For example, to display CSI as soon as four sensors hear a packet::

    with pool.wifi.measurements.subscribe(on_update=display, accept_when=lambda p: p.completion.sum() >= 4):
        pool.start_processing()
        input("Press Enter to stop. ")

The callback receives a CSI cluster. Its first snapshot can contain four sensors.
Treat it as read-only. When more reports arrive,
the callback receives another snapshot with the same ``id`` and a higher
``revision``. The earlier snapshot retains its original measurements.
Pass ``on_first`` to receive the first accepted snapshot, or ``on_final`` to
receive the snapshot at completion or timeout. You can register both callbacks
and ``on_update`` in one subscription. A positional callback receives the final snapshot.

A final snapshot can have missing sensors. Pass ``sensors=pool.select(...)``
to restrict delivery to a selection. The snapshot keeps the pool's board, row
and column indices. Use ``expected_sensors_present`` to check whether every
expected sensor in that selection reported. Use ``complete`` when you need
a measurement from every sensor in the pool.

A subscription works without a backlog. A backlog using updates replaces
the existing packet's row while it remains in the buffer. Its ``version``
changes on replacement and its ``total_appended`` counts distinct rows.
Keep callbacks short because receivers share a worker. For a slow recorder,
inspect ``buffer_stats.dropped`` and ``buffer_stats.expired`` on its receiver.

To receive one callback when the predicate first passes, use
``source.subscribe(on_first=callback, accept_when=predicate)``. For example,
to wait for all WiFi receivers::

    subscription = pool.wifi.measurements.subscribe(
        on_first=receive_csi, accept_when=lambda frame: frame.expected_sensors_present,
    )

Call ``subscription.close()`` to unsubscribe. For a live plot that should
fill in as more sensors report, choose ``on_update`` instead.

Connection ownership
--------------------

Only :class:`Pool <espargos.pool.Pool>` starts, reconnects and closes board streams. Its registered
receivers assemble incoming messages. :meth:`pool.start_processing() <espargos.pool.Pool.start_processing>` runs their
callbacks on one shared worker, including receivers first accessed after the
worker starts. :meth:`pool.stop_processing() <espargos.pool.Pool.stop_processing>` stops that worker without closing
connections. Receivers have no independent start, stop or close operation.
Backlog ``close()`` only removes its callback. The calibration groups of every mode live in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.

Hardware settings are read and written through the pool or a selection, not
through the receivers. ``selection.configuration()`` raises ``ValueError``
when the selected sensors disagree and never changes settings. Pass
``per_sensor=True`` or select fewer sensors when different settings are
intentional.

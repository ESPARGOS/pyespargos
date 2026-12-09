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

No geometry is needed for reception or explicit per-antenna TX weights.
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

Choose antennas, then configure them
------------------------------------

A selection is a view of the same hardware. It neither opens new connections
nor owns a separate lifetime. Select boards by object, address, or the names
from the configuration file:

.. code-block:: python

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       receivers = pool.select(boards=["ba3", "ba4"])
       receivers.configure(mode="iq_rx", frequency_hz=2437e6)

Choose individual antennas with hardware IDs 0–7, rather than row/column
indices. IDs apply to each board in the selection:

.. code-block:: python

   selected = pool.select(boards="ba1", sensors=[0, 2, 5])
   selected.configure(mode="iq_rx", frequency_hz=2412e6)

Nested selections can only narrow the selected set. For different antenna
lists on different boards, pass explicit :class:`Sensor(host, antid) <espargos.calibration.Sensor>` identities.

:meth:`configure() <espargos.pool.SensorSelection.configure>` changes the supplied fields on selected antennas. See :doc:`modes` for
the available roles, board-wide settings and an example of mixing roles.

Gain-only IQ receiver updates preserve calibration. A failed mode change can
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
A :class:`Pool <espargos.pool.Pool>` built from addresses alone supports explicit per-antenna
complex weights.
Creating these TX controls mutes transmission. Preparing a waveform does not
start it. Use :meth:`selection.start_transmission() <espargos.pool.SensorSelection.start_transmission>` and
:meth:`selection.stop_transmission() <espargos.pool.SensorSelection.stop_transmission>` to control selected transmitters. Stop sends
silence while replay continues, preserving calibration.

These calls are blocking. GUI applications should serialize hardware operations
on a worker thread, as the demos do. Do not close individual boards or shared
receivers while other parts of your application are using the pool.

Calibrate the configured roles
------------------------------

:meth:`pool.calibrate() <espargos.pool.Pool.calibrate>` examines the current modes. It calibrates reception for
WiFi/IQ RX antennas and transmission for IQ TX antennas, returning a
:class:`Calibration <espargos.calibration.Calibration>`. :meth:`selection.calibrate() <espargos.pool.SensorSelection.calibrate>` returns only the requested antenna
coverage. Recalibration must include each overlapping calibration group in
full. Using a subset without recalibrating is always allowed.
Successful results are also merged into :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.

See :doc:`calibration` for sensor selection, measurement methods and when to recalibrate.

Reports and measurements
------------------------

Subscribe on a board if you want to inspect one antenna's capture as soon
as it arrives. For example, ``board.ble.subscribe_packets()`` gives you each
sensor's samples and metadata separately. Subscribe on the pool receiver
when you need the antennas that observed the same event. For direction
finding, that grouping keeps a late report from one packet from being
mistaken for part of the next.

.. figure:: _static/measurement-flow.svg
   :target: _static/measurement-flow.svg
   :alt: Individual sensor reports for events A and B arrive interleaved. A pool receiver groups the reports and shows event B is missing sensor 2.
   :align: center

   Reports for two events arrive interleaved. The pool groups them by
   event and keeps a gap for the sensor that missed event B.

Choose a source for the data you want. WiFi and WiFi IQ each expose
``frames``, BLE exposes ``packets``, and IQ exposes ``measurements``. Select a trigger mode with
``pool.iq_rx.measurements["interval"]``, for example, or subscribe to all modes.

For example, to display CSI as soon as four antennas hear a packet::

    with pool.wifi.measurements.subscribe(on_update=display, accept_when=lambda p: p.completion.sum() >= 4):
        pool.start_processing()
        input("Press Enter to stop. ")

The callback receives a CSI cluster. Its first snapshot can contain four antennas.
Treat it as read-only. When more reports arrive,
the callback receives another snapshot with the same ``id`` and a higher
``revision``. The earlier snapshot retains its original measurements.
Pass ``on_first`` to receive the first accepted snapshot, or ``on_final`` to
receive the snapshot at completion or timeout. You can register both callbacks
and ``on_update`` in one subscription. A positional callback receives the final snapshot.

A final snapshot can have missing antennas. Pass ``sensors=pool.select(...)``
to restrict delivery to a selection. The snapshot keeps the pool's board, row
and column indices. Use ``expected_sensors_present`` to check whether every
expected antenna in that selection reported. Use ``complete`` when you need
a measurement from every sensor in the pool.

A subscription works without a backlog. A backlog using updates replaces
the existing packet's row while it remains in the buffer. Its ``version``
changes on replacement and its ``total_appended`` counts distinct rows.
Keep callbacks short because receivers share a worker. For a slow recorder,
inspect ``buffer_stats.dropped`` and ``buffer_stats.expired`` on its receiver.

When updating code that used ``receiver.add_callback(callback, predicate)``,
use ``source.subscribe(on_first=callback, accept_when=predicate)`` to keep
receiving one callback when the predicate first passes. For example, the
former default of waiting for all WiFi receivers is::

    subscription = pool.wifi.measurements.subscribe(
        on_first=receive_csi, accept_when=lambda frame: frame.expected_sensors_present,
    )

Call ``subscription.close()`` to unsubscribe. For a live plot that should
fill in as more antennas report, choose ``on_update`` instead.

Connection ownership
--------------------

Only :class:`Pool <espargos.pool.Pool>` starts, reconnects and closes board streams. Its registered
receivers assemble incoming messages. :meth:`pool.start_processing() <espargos.pool.Pool.start_processing>` runs their
callbacks on one shared worker, including receivers first accessed after the
worker starts. :meth:`pool.stop_processing() <espargos.pool.Pool.stop_processing>` stops that worker without closing
connections. Receivers have no independent start, stop or close operation.
Backlog ``close()`` only removes its callback. IQ/WiFi calibration groups live in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`. Narrowband BLE phase
calibration is managed by ``pool.ble``, as described in :doc:`ble-reception`.

CSI getters that return one pool-wide value raise ``ValueError`` when boards
disagree. They never change settings. Read individual :class:`Board <espargos.board.Board>` capabilities
when different settings are intentional, or explicitly set a common value.

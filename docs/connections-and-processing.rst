Connections and processing
==========================

Each ESPARGOS board sends the measurements of its sensors to your computer
as a continuous stream of network packets, over UDP or a WebSocket. The
:class:`Pool <espargos.pool.Pool>` opens one such stream per board. The
receivers of the pool, such as ``pool.wifi``, sort the incoming messages
into clusters, and a worker thread calls your callbacks with the results.

Most programs never deal with these layers directly. This page describes
them for the cases where you do: when an application needs control over
its threads, or when you want the reports of single sensors before they
are grouped.

Who owns what
-------------

The pool owns the streams. Only the pool starts, reconnects and closes
them. The receivers assemble the incoming messages and have no start, stop
or close operation of their own.
:meth:`pool.start_processing() <espargos.pool.Pool.start_processing>` runs the
callbacks of all receivers on one shared worker. This includes receivers
that you first access after the worker has started.
:meth:`pool.stop_processing() <espargos.pool.Pool.stop_processing>` stops
that worker without closing connections. Closing a backlog only removes
its callback. The calibration groups of every mode live in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.

Hardware settings are read and written through the pool or a selection, not
through the receivers. ``selection.configuration()`` never changes settings.
It raises ``ValueError`` when the selected sensors disagree. In that case,
pass ``per_sensor=True`` or select fewer sensors.

Processing on your own thread
-----------------------------

Without :meth:`pool.start_processing() <espargos.pool.Pool.start_processing>`,
nothing is delivered until you call
:meth:`pool.run(timeout) <espargos.pool.Pool.run>`. Each call waits up to
``timeout`` seconds for data, handles one batch and returns. Callbacks then
run on the calling thread, which suits scripts and tests::

   while not done:
       pool.run(timeout=0.05)

:attr:`pool.processing <espargos.pool.Pool.processing>` tells whether the
worker is running.

Messages from one board
-----------------------

A board delivers the reports of its sensors before the pool groups them
into clusters. Each mode has a capability object on the board with its own
subscribe method:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Capability
     - Subscribe methods
   * - ``board.wifi_rx``
     - ``subscribe_csi(callback)``
   * - ``board.wifi_tx``
     - ``subscribe_reports(callback)``
   * - ``board.wifi_iq``, ``board.ble``
     - ``subscribe_packets(callback)``
   * - ``board.iq``
     - ``subscribe_chunks(callback)``, ``subscribe_accumulations(callback)``,
       ``subscribe_stream(callback)``

Each method returns a handle. Pass it to the capability's ``unsubscribe()``
to stop. The callbacks run on the
board's dispatch thread, so return quickly. Settings written through a
capability bypass the pool's calibration tracking, so configure through
the pool. ``board.is_stream_connected`` reports whether the stream is up::

   for board in pool.boards:
       print(board.host, board.is_stream_connected, board.transmit_authorized)

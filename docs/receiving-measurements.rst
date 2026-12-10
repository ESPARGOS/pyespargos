Receiving measurements
======================

The sensors of an array report independently, even when they measured the
same event. A receiver on the pool, such as ``pool.wifi``, groups the
reports that belong together into one cluster and delivers it to your
callback. For direction finding, that grouping keeps a late report from
one packet from being mistaken for part of the next.

Subscribe on a board instead if you want to inspect one sensor's capture
as soon as it arrives. For example, ``board.subscribe(BLEPacket, callback)`` gives
you each sensor's samples and metadata separately.

.. figure:: _static/measurement-flow.svg
   :target: _static/measurement-flow.svg
   :alt: Individual sensor reports for events A and B arrive interleaved. A pool receiver groups the reports and shows event B is missing sensor 2.
   :align: center

   Reports for two events arrive interleaved. The pool groups them by
   event and keeps a gap for the sensor that missed event B.

Subscribe to a receiver
-----------------------

Each receiver exposes its captures as ``receiver.measurements``, a
:class:`ClusterSource <espargos.delivery.subscriptions.ClusterSource>`.
The IQ receiver has one source per trigger mode. Select one with
``pool.iq_rx.measurements["interval"]``, for example, or subscribe to
``pool.iq_rx.measurements`` for all of them.

``subscribe()`` registers your callbacks and returns a
:class:`Subscription <espargos.delivery.subscriptions.Subscription>`.
Nothing is delivered until the pool processes incoming data. Either call
:meth:`pool.start_processing() <espargos.pool.Pool.start_processing>`,
which runs the callbacks on a worker thread, or call
:meth:`pool.run() <espargos.pool.Pool.run>` in your own loop::

   def receive(packet):
       print(packet.completion.sum(), "sensors reported")

   subscription = pool.wifi.measurements.subscribe(receive)
   for _ in range(1000):
       pool.run(timeout=0.05)
   subscription.close()

A subscription is also a context manager. For example, to display CSI as
soon as four sensors hear a packet::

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

Partial and complete results
----------------------------

A cluster fills up as the reports of the sensors arrive, so you can choose
at which point your callback runs. To receive one callback when the predicate first passes, use
``source.subscribe(on_first=callback, accept_when=predicate)``. For example,
to wait for all WiFi receivers::

    subscription = pool.wifi.measurements.subscribe(
        on_first=receive_csi, accept_when=lambda frame: frame.expected_sensors_present,
    )

Call ``subscription.close()`` to unsubscribe. For a live plot that should
fill in as more sensors report, choose ``on_update`` instead.

What each receiver delivers
---------------------------

Every cluster class derives from
:class:`SensorCluster <espargos.delivery.cluster.SensorCluster>`. All of
them have ``completion``, a boolean array over ``(board, row, column)``
that marks the sensors that reported, as well as ``expected_sensors_present``,
``sensors`` and ``age``. The data itself depends on the receiver:

.. list-table::
   :header-rows: 1
   :widths: 30 34 36

   * - Source
     - Cluster class
     - Described in
   * - ``pool.wifi.measurements``
     - :class:`CSICluster <espargos.wifi.native.cluster.CSICluster>`
     - :doc:`wifi-reception`
   * - ``pool.wifi_iq.measurements``
     - :class:`WiFiIQCluster <espargos.wifi.iq.receiver.WiFiIQCluster>`
     - :doc:`wifi-iq-reception`
   * - ``pool.ble.measurements``
     - :class:`BLECluster <espargos.ble.cluster.BLECluster>`
     - :doc:`ble-reception`
   * - ``pool.iq_rx.measurements["interval"]``
     - :class:`IQCluster <espargos.iq.rx.cluster.IQCluster>`
     - :doc:`iq-reception`
   * - ``pool.iq_rx.measurements["signal"]``
     - :class:`IQSignalCluster <espargos.iq.rx.signal_capture.IQSignalCluster>`
     - :doc:`iq-reception`
   * - ``pool.iq_rx.measurements["accumulate"]``
     - :class:`IQAccumCluster <espargos.iq.rx.accum_cluster.IQAccumCluster>`
     - :doc:`iq-reception`
   * - ``pool.iq_rx.measurements["downsample"]``
     - :class:`IQStreamCluster <espargos.iq.rx.stream.IQStreamCluster>`
     - :doc:`iq-receive-streaming`

``pool.iq_rx.measurements`` without a mode name delivers all four kinds, so
check the type in the callback::

   from espargos import IQCluster

   def receive(capture):
       if isinstance(capture, IQCluster):
           print(capture.iq.shape)

   pool.iq_rx.measurements.subscribe(receive)

Keep a history in a backlog
---------------------------

A backlog subscribes for you and keeps selected values of the most recent
clusters in a ring buffer. Use it when you process a window of packets,
for example to average over the last second. There is one per kind of
data: :class:`CSIBacklog <espargos.wifi.backlog.CSIBacklog>` for
``pool.wifi`` and ``pool.wifi_iq``,
:class:`BLEBacklog <espargos.ble.backlog.BLEBacklog>` for ``pool.ble`` and
:class:`IQBacklog <espargos.iq.rx.backlog.IQBacklog>` for ``pool.iq_rx``::

   from espargos import CSIBacklog

   backlog = CSIBacklog(pool.wifi.measurements, fields=["lltf", "rssi"], size=200)
   pool.start_processing()
   time.sleep(2)

   if backlog.has_data:
       csi, rssi = backlog.get_multiple(["lltf", "rssi"])
       print(csi.shape)        # (packets, boards, rows, columns, subcarriers)
       print(backlog.get_latest("rssi"))
   backlog.close()

``fields`` names the values to store, and ``backlog.available_fields``
lists the choices. ``size`` is the number of clusters kept. A
``CSIBacklog`` stores calibrated CSI unless you pass
``apply_calibration=False``. The arrays are ordered oldest first, and
sensors that did not report hold NaN.

.. list-table::
   :header-rows: 1
   :widths: 36 64

   * - Member
     - Purpose
   * - ``get(key)``, ``get_multiple(keys)``
     - Copies of the stored values. ``get_multiple`` reads several fields
       from the same moment.
   * - ``get_latest(key)``
     - The newest value of a field, or ``None`` while the backlog is empty.
   * - ``get_since(keys, cursor)``
     - The rows appended since an earlier read. It returns a new cursor and
       the values. Start with cursor ``0``.
   * - ``has_data``, ``total_appended``
     - Whether a row is stored, and how many were appended in total.
   * - ``count_valid_datapoints(key)``
     - The number of rows in which every sensor reported this field.
   * - ``add_update_callback(callback)``
     - Calls ``callback()`` after each change. ``remove_update_callback``
       removes it again.
   * - ``add_filter(predicate)``
     - Stores only the clusters for which ``predicate(cluster)`` is true.
       ``remove_filter`` and ``clear_filters`` undo it.
   * - ``size``, ``fields``
     - Assign to change the length or the stored fields. The newest rows
       are kept.
   * - ``clear()``, ``close()``
     - Discard the rows, or end the subscription.

A row appears with the first sensor report of a cluster and fills in as the
other sensors report. Create the backlog with ``delivery="final"`` to store
each cluster once, when it is complete or expires. To process each row once,
poll such a backlog with a cursor::

   cursor = backlog.total_appended
   while True:
       time.sleep(0.1)
       cursor, (csi,) = backlog.get_since(["lltf"], cursor)
       for row in csi:
           process(row)

A filter restricts a backlog to one transmitter, for example
``backlog.add_filter(espargos.source_mac_matches("3cdc75888801$"))``.

Buffering and loss
------------------

Reports wait in a buffer on each receiver until the pool processes them.
When your callbacks are too slow, the buffer fills up and the oldest
reports are dropped. ``receiver.buffer_stats`` counts what happened::

   stats = pool.wifi.buffer_stats
   print(stats.pending, stats.received, stats.dropped, stats.expired)

Change the limits with a
:class:`BufferPolicy <espargos.delivery.buffer.BufferPolicy>`. This
example keeps up to 20000 reports and discards those older than two
seconds::

   from espargos import BufferPolicy

   pool.wifi.configure_buffering(BufferPolicy(capacity=20000, max_age=2.0))

``capacity=None`` removes the limit for a recording that must not lose
data. ``overflow="newest"`` drops incoming reports instead of the oldest
ones, and ``batch_size`` limits how many reports one processing turn
handles. ``receiver.buffer_policy`` returns the current policy.

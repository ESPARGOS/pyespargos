WiFi Reception
==============

ESPARGOS measures channel state information (CSI) from received WiFi packets.
We collect the measurements from all selected sensors into a cluster, then
apply calibration to compare their phases.

:attr:`pool.wifi <espargos.pool.Pool.wifi>` handles both reception and transmission in the same ``wifi``
sensor mode. A sensor cannot receive while it is actively transmitting a
packet, but receives again between transmissions. Enabling a periodic TX
schedule does not disable reception for the whole schedule. See
:doc:`wifi-transmission` for sending packets.

For CSI estimated in Python from packet waveforms, see :doc:`wifi-iq-reception`.
Both receivers use the same CSI backlog. To deliver packets from one transmitter
to a host callback, pass ``accept_when=espargos.source_mac_matches("3cdc75888801$")``
when subscribing. The pattern matches lowercase hexadecimal digits without separators.
In regular WiFi mode, ``pool.configure(mac_filter="3c:dc:75:88:88:01")`` also filters
on the sensors to reduce traffic to the host. ``mac_filter=False`` removes the filter.

WiFi Settings
-------------

The examples use sensors in WiFi mode and an internal reference on a single
board. Use ``pool.configure(mode="wifi", channel=6)`` to select the transmitter's
channel. Set the internal reference to generate packets during calibration. Reference transmission
requires transmit authorization. For a shared reference across boards, see
:doc:`combined-arrays`.

All WiFi settings are arguments of
:meth:`selection.configure() <espargos.pool.SensorSelection.configure>`, and
:meth:`selection.configuration() <espargos.pool.SensorSelection.configuration>`
returns them under the same names:

.. list-table::
   :header-rows: 1
   :widths: 26 74

   * - Setting
     - Meaning
   * - ``channel``, ``secondary_channel``
     - Primary channel 1–14 and the position of the secondary channel:
       ``0`` for 20 MHz, ``1`` above or ``-1`` below the primary channel.
   * - ``frequency_hz``
     - Center frequency of the primary channel, as an alternative to ``channel``.
   * - ``feed``
     - ``"antenna_r"``, ``"antenna_l"``, ``"reference"``, ``"isolated"`` or
       ``"random"``.
   * - ``mac_filter``
     - A MAC address, a filter dictionary, or ``False`` for no filter.
   * - ``csi_acquisition``
     - Dictionary of CSI acquisition options, such as
       ``{"acquire_csi_force_lltf": True}``.
   * - ``cfo_correction_hz``
     - ``"auto"`` or a fixed correction in Hz.
   * - ``gain``
     - Dictionary of receiver gain settings.
   * - ``schedule``
     - Scheduled packet transmission. See :doc:`wifi-transmission`.

``mac_filter``, ``csi_acquisition``, ``cfo_correction_hz`` and ``gain`` apply
to a whole board. Select every WiFi sensor of the board to change them.
Channel and feed can differ between sensors::

   pool.configure(mode="wifi", channel=6, mac_filter=False, cfo_correction_hz="auto")
   print(pool.configuration()["channel"])

Different channels within a pool
----------------------------------

We can tune subsets of sensors to different WiFi channels. For example:

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).configure(channel=1)
       calibration = pool.calibrate()

Each clock group has a separate RX calibration for each channel in use.
When sensors use different channels, use a :ref:`callback predicate <wifi-packet-matching>`
that waits for receivers on the packet’s channel.

Minimal Example
---------------

The following code example receives clustered CSI from one ESPARGOS device:

.. code-block:: python

   import espargos

   with espargos.Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", csi_acquisition={"acquire_csi_force_lltf": True})
       receiver = pool.wifi
       pool.calibrate(wifi={"duration": 2})

       def handle_csi(cluster):
           calibrated = receiver.apply_calibration(cluster, "lltf")
           print("Got channel coefficients with shape:", calibrated.shape)

       receiver.measurements.subscribe(
           handle_csi,
           accept_when=lambda c: c.expected_sensors_present and c.has_lltf,
       )
       while True:
           pool.run()

The example requests L-LTF estimates for all supported OFDM packet formats.
The callback skips packets without L-LTF CSI, such as 802.11b packets.
To estimate direction from several packets, group the calibrated CSI by
transmitter and clock group. See :doc:`beamforming` for how to combine
measurements with missing sensors or different antenna feeds.

:class:`Pool <espargos.pool.Pool>` manages connections and cleanup. :attr:`pool.wifi <espargos.pool.Pool.wifi>` supplies a shared
:class:`WiFiTransceiver <espargos.wifi.transceiver.WiFiTransceiver>` for packet processing. For sensor selections, combined arrays and
mixed RX/TX operation, see :doc:`pool`.

.. _wifi-packet-matching:

WiFi CSI from independently clocked boards
------------------------------------------

A WiFi CSI callback can receive observations of one transmission from **any
of the pool's clock groups**. For example, we can compare received power at
three locations without first calibrating them. Matching the packet and
deciding when to call the application are two separate decisions.

The receiver uses WiFi frame information, such as transmitter address and
sequence number, to associate reports from different groups. Within a group
it can also use aligned timestamps to distinguish
repeated transmissions. If an observation could belong to two transmissions, the receiver skips it. This matters for frames such as ACKs that
can look identical each time. A callback predicate decides when the
observations already associated with a packet suffice for that application.

To require all configured WiFi receivers across the pool, subscribe with
``accept_when=lambda packet: packet.expected_sensors_present``. To accept a packet as soon as at
least one sensor in each of the three locations has reported CSI::

   def heard_at_all_locations(packet):
       seen = packet.completion  # axes: board, row, column
       return seen[:4].any() and seen[4].any() and seen[5].any()

   pool.wifi.measurements.subscribe(on_first=receive_csi, accept_when=heard_at_all_locations)


Processing CSI reports
----------------------

The lower-level classes remain available for custom integrations:

**The** :class:`Board <espargos.board.Board>` **class** represents one ESPARGOS controller.
It connects to the controller and receives measurements from its sensors over Ethernet or USB.
Individual CSI messages and the board-level WiFi reception interface are available through ``board.wifi_rx``.
The ``board.wifi_tx`` interface is the board-level counterpart for scheduled WiFi transmissions.
Settings written on a board directly bypass the pool's calibration tracking, so prefer ``pool.configure()``.
Most CSI applications use :class:`WiFiTransceiver <espargos.wifi.transceiver.WiFiTransceiver>`, even when working with only one ESPARGOS device.

Obtain receivers through :attr:`pool.wifi <espargos.pool.Pool.wifi>` or :attr:`pool.iq_rx <espargos.pool.Pool.iq_rx>`. They share the connections
and processing lifecycle owned by the pool. Receivers deliver and correct data.
Hardware settings, calibration and transmission belong to the pool.
Call :meth:`pool.start_processing() <espargos.pool.Pool.start_processing>` to run callbacks in the background, or call
:meth:`pool.run() <espargos.pool.Pool.run>` regularly from your own loop. Backlogs collect data through
callbacks and do not own a worker thread.
Each call waits briefly for the first message and then processes one bounded batch of queued messages.
Use ``timeout=0`` when integrating with a GUI or another event loop that must never block. A dedicated worker may use a longer timeout such as ``timeout=0.5``.

With CSI Backlog
----------------
Use :class:`CSIBacklog <espargos.wifi.backlog.CSIBacklog>` when you need a window of recent packets. It stores
the fields you select, such as CSI, timestamps or RSSI, up to the number of
packets given by ``size``.

.. code-block:: python

  import espargos
  import time

  with espargos.Pool("192.168.1.2") as pool:
      pool.configure(mode="wifi", csi_acquisition={"acquire_csi_force_lltf": True})
      receiver = pool.wifi
      pool.calibrate(wifi={"duration": 2})
      backlog = espargos.CSIBacklog(
          receiver.measurements,
          fields=["lltf"],
          size=20,
      )
      backlog.add_filter(espargos.exclude_11b)
      try:
          pool.start_processing()

          # Collect a few seconds of WiFi packets.
          time.sleep(4)

          csi_lltf = backlog.get("lltf")
          print("Received CSI:", csi_lltf)
      finally:
          backlog.close()

The backlog supports multiple data fields that can be retrieved using the :meth:`~espargos.delivery.backlog.SensorBacklog.get` method:

* ``lltf`` - L-LTF CSI data
* ``ht20`` - CSI on the primary 20 MHz channel. For an HT40 packet the two
  outermost tones on the band edge fall outside the training field and are zero.
* ``ht40`` - CSI across both channels of an HT40 packet
* ``he20`` - HE-LTF CSI from a 20 MHz 802.11ax packet
* ``rssi`` - RSSI values
* ``timestamp`` - Sensor timestamps
* ``host_timestamp`` - Host timestamps
* ``mac`` - Source MAC addresses

You can also use :meth:`~espargos.delivery.backlog.SensorBacklog.get_multiple` to retrieve multiple fields atomically.

Advanced Usage
--------------
Check out the source code of our `demo applications <https://github.com/ESPARGOS/pyespargos/tree/main/demos>`_ to learn how to use *pyespargos* in a real-time application.

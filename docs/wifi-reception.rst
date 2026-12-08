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
In regular WiFi mode, ``pool.wifi.set_mac_filter(...)`` also lets you filter
on the sensors to reduce traffic to the host.

WiFi Settings
-------------

The examples use sensors in WiFi mode and an internal reference on a single
board. Use ``pool.configure(mode="wifi", channel=6)`` to select the transmitter's
channel. Set the internal reference to generate packets during calibration. Reference transmission
requires transmit authorization. For a shared reference across boards, see
:doc:`combined-arrays`.

Different channels within a pool
----------------------------------

We can tune subsets of sensors to different WiFi channels. For example:

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       pool.select(antennas=[0, 1, 2, 3]).configure(channel=1)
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
       pool.configure(mode="wifi")
       receiver = pool.wifi
       receiver.set_csi_acquisition_config({"acquire_csi_force_lltf": True})
       calibration = pool.calibrate(duration=2)
       states = receiver.get_calibration_states()

       def handle_csi(cluster):
           calibrated = receiver.apply_calibration(cluster, "lltf",
                                                   calibration=calibration, states=states)
           print("Got channel coefficients with shape:", calibrated.shape)

       receiver.frames.subscribe(
           handle_csi,
           accept_when=lambda c: c.expected_sensors_present and c.has_lltf,
       )
       while True:
           pool.run()

The example requests L-LTF estimates for all supported OFDM packet formats.
The callback skips packets without L-LTF CSI, such as 802.11b packets.
To estimate direction from several packets, group the calibrated CSI by
transmitter and clock group. See :doc:`beamforming` for how to combine
measurements with missing antennas or different antenna feeds.

:class:`Pool <espargos.pool.Pool>` manages connections and cleanup. :attr:`pool.wifi <espargos.pool.Pool.wifi>` supplies a shared
:class:`WiFiTransceiver <espargos.wifi_transceiver.WiFiTransceiver>` for packet processing. For antenna selections, combined arrays and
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
least one antenna in each of the three locations has reported CSI::

   def heard_at_all_locations(packet):
       seen = packet.completion  # axes: board, row, column
       return seen[:4].any() and seen[4].any() and seen[5].any()

   pool.wifi.frames.subscribe(on_first=receive_csi, accept_when=heard_at_all_locations)


Processing CSI reports
----------------------

The lower-level classes remain available for custom integrations:

**The** :class:`.Board` **class** represents one ESPARGOS controller.
It connects to the controller and receives measurements from its sensors over Ethernet or USB.
WiFi reception settings and individual CSI messages are available through :attr:`~espargos.board.Board.wifi_rx`.
The optional :attr:`~espargos.board.Board.wifi_tx` interface controls scheduled WiFi transmissions.
Most CSI applications use :class:`.WiFiTransceiver`, even when working with only one ESPARGOS device.

Obtain receivers through :attr:`pool.wifi <espargos.pool.Pool.wifi>` or :attr:`pool.iq <espargos.pool.Pool.iq>`. They share the connections
and processing lifecycle owned by the pool.
Call :meth:`pool.start_processing() <espargos.pool.Pool.start_processing>` to run callbacks in the background, or call
:meth:`pool.run() <espargos.pool.Pool.run>` regularly from your own loop. Backlogs collect data through
callbacks and do not own a worker thread.
Each call waits briefly for the first message and then processes one bounded batch of queued messages.
Use ``timeout=0`` when integrating with a GUI or another event loop that must never block. A dedicated worker may use a longer timeout such as ``timeout=0.5``.

With CSI Backlog
----------------
Use :class:`.CSIBacklog` when you need a window of recent packets. It stores
the fields you select, such as CSI, timestamps or RSSI, up to the number of
packets given by ``size``.

.. code-block:: python

  import espargos
  import time

  with espargos.Pool("192.168.1.2") as pool:
      pool.configure(mode="wifi")
      receiver = pool.wifi
      receiver.set_csi_acquisition_config({"acquire_csi_force_lltf": True})
      pool.calibrate(duration=2)
      backlog = espargos.CSIBacklog(
          receiver.frames,
          fields=["lltf"],
          size=20,
      )
      backlog.add_filter(espargos.Exclude11bFilter())
      try:
          pool.start_processing()

          # Collect a few seconds of WiFi packets.
          time.sleep(4)

          csi_lltf = backlog.get("lltf")
          print("Received CSI:", csi_lltf)
      finally:
          backlog.close()

The backlog supports multiple data fields that can be retrieved using the :meth:`~espargos.csi_backlog.CSIBacklog.get` method:

* ``lltf`` - L-LTF CSI data
* ``ht20`` - CSI on the primary 20 MHz channel. For an HT40 packet the two
  outermost tones on the band edge fall outside the training field and are zero.
* ``ht40`` - CSI across both channels of an HT40 packet
* ``he20`` - HE-LTF CSI from a 20 MHz 802.11ax packet
* ``rssi`` - RSSI values
* ``timestamp`` - Sensor timestamps
* ``host_timestamp`` - Host timestamps
* ``mac`` - Source MAC addresses

You can also use :meth:`~espargos.csi_backlog.CSIBacklog.get_multiple` to retrieve multiple fields atomically.

Advanced Usage
--------------
Check out the source code of our `demo applications <https://github.com/ESPARGOS/pyespargos/tree/main/demos>`_ to learn how to use *pyespargos* in a real-time application.

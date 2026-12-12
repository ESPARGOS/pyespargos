WiFi reception
==============

Every WiFi packet starts with a training sequence that the receiver knows
in advance. By comparing what it received with what was sent, a WiFi radio
estimates how the radio channel changed the signal. The result is the
channel state information (CSI), one complex number per subcarrier. Its
phase depends on the length of the path from the transmitter to the antenna.

In ``wifi`` mode, each ESPARGOS sensor reports the CSI of the packets it
receives. The pool collects the reports of all sensors for one packet into
a cluster. After calibration, the phase differences between the sensors
show the direction the packet came from.

:attr:`pool.wifi <espargos.pool.Pool.wifi>` handles both reception and transmission in the same ``wifi``
sensor mode. A sensor cannot receive while it is actively transmitting a
packet, but receives again between transmissions. Enabling a periodic TX
schedule does not disable reception for the whole schedule. See
:doc:`wifi-transmission` for sending packets.

For CSI estimated in Python from packet waveforms, see :doc:`wifi-iq-reception`.
Both receivers use the same CSI backlog.

Receive your first packets
--------------------------

The following code example receives clustered CSI from one ESPARGOS device:

.. code-block:: python

   import espargos

   with espargos.Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", csi_acquisition={"acquire_csi_force_lltf": True})
       receiver = pool.wifi
       pool.calibrate(espargos.WiFiReference(duration=2))

       def handle_csi(cluster):
           calibrated = receiver.apply_calibration(cluster, "lltf")
           print("Got channel coefficients with shape:", calibrated.shape)

       receiver.measurements.subscribe(
           handle_csi,
           accept_when=lambda c: c.expected_sensors_present and c.has_lltf,
       )
       while True:
           pool.run()

Calibration uses reference packets from the controller. They reach the
sensors over the wired reference path, so receiving and calibrating need no transmit
authorization.

The example requests estimates from the legacy long training field (L-LTF)
for all supported OFDM packet formats.
The callback skips packets without L-LTF CSI, such as 802.11b packets.
To estimate direction from several packets, group the calibrated CSI by
transmitter and clock group. See :doc:`beamforming` for how to combine
measurements with missing sensors or different antenna feeds.

:class:`Pool <espargos.pool.Pool>` manages connections and cleanup. :attr:`pool.wifi <espargos.pool.Pool.wifi>` supplies a shared
:class:`WiFiTransceiver <espargos.wifi.transceiver.WiFiTransceiver>` for packet processing. For sensor selections, combined arrays and
mixed RX/TX operation, see :doc:`pool`.

WiFi settings
-------------

The examples use sensors in WiFi mode and the internal reference of a single
board. Use ``pool.configure(mode="wifi", channel=6)`` to select the transmitter's
channel. For a shared reference across boards, see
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
   * - ``tx_schedule``
     - Scheduled packet transmission. See :doc:`wifi-transmission`.

``mac_filter``, ``csi_acquisition``, ``cfo_correction_hz`` and ``gain`` apply
to a whole board. Select every WiFi sensor of the board to change them.
Channel and feed can differ between sensors::

   pool.configure(mode="wifi", channel=6, mac_filter=False, cfo_correction_hz="auto")
   pool.select(sensors=[0, 1, 2, 3]).configure(feed="antenna_l")
   print(pool.configuration(per_sensor=True))

To deliver packets from one transmitter
to a host callback, pass ``accept_when=espargos.source_mac_matches("3cdc75888801$")``
when subscribing. The pattern matches lowercase hexadecimal digits without separators.
In regular WiFi mode, ``pool.configure(mac_filter="3c:dc:75:88:88:01")`` also filters
on the sensors to reduce traffic to the host. ``mac_filter=False`` removes the filter.

Different channels within a pool
--------------------------------

We can tune subsets of sensors to different WiFi channels. For example:

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).configure(channel=1)
       calibration = pool.calibrate()

Each clock group has a separate RX calibration for each channel in use.
When sensors use different channels, use a :ref:`callback predicate <wifi-packet-matching>`
that waits for receivers on the packet's channel.

.. _wifi-packet-matching:

WiFi CSI from independently clocked boards
------------------------------------------

A WiFi CSI callback can receive observations of one transmission from **any
of the pool's clock groups**. For example, we can compare received power at
three locations without first calibrating them. Matching the packet and
deciding when to call the application are two separate decisions.

The receiver uses WiFi frame information, such as transmitter address and
sequence number, to associate reports from different groups. Within a group
it can also use aligned timestamps to distinguish repeated transmissions.
If an observation could belong to two transmissions, the receiver skips it.
This matters for frames such as ACKs that can look identical each time.
A callback predicate decides when the observations already associated with
a packet suffice for that application.

To require all configured WiFi receivers across the pool, subscribe with
``accept_when=lambda packet: packet.expected_sensors_present``. To accept a packet as soon as at
least one sensor in each of the three locations has reported CSI::

   def heard_at_all_locations(packet):
       seen = packet.completion  # axes: board, row, column
       return seen[:4].any() and seen[4].any() and seen[5].any()

   pool.wifi.measurements.subscribe(on_first=receive_csi, accept_when=heard_at_all_locations)

What a CSI cluster contains
---------------------------

Each callback receives a :class:`CSICluster <espargos.wifi.native.cluster.CSICluster>`.
It holds what the sensors reported about one packet. Arrays have the axes
``(board, row, column)``, followed by a subcarrier axis for CSI.

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Member
     - Content
   * - ``has_lltf``, ``has_ht20ltf``, ``has_ht40ltf``, ``has_he20ltf``
     - Whether the packet carries CSI from that training field.
   * - ``completion``, ``expected_sensors_present``
     - Which sensors reported, and whether all configured sensors did.
   * - ``source_mac``, ``primary_channel``, ``is_11b``
     - Sender address and packet format.
   * - ``rssi``, ``noise_floor``, ``cfo``, ``rf_switch_state``
     - Per-sensor signal level, noise floor, frequency offset and antenna feed.
   * - ``sensor_timestamps``, ``host_timestamp``
     - Reception time on each sensor and arrival time on the host.
   * - ``is_calibration``, ``is_scheduled_tx``, ``tx_report``
     - Marks reference packets and packets sent by the array itself.

For time differences of arrival, subtract ``cluster.clock_offsets`` from
``cluster.sensor_timestamps``. See :ref:`wifi-packet-arrival` for an example
that works with both WiFi receivers.

Read the CSI through the receiver, which also applies the calibration::

   csi = pool.wifi.apply_calibration(cluster, "lltf")   # or "ht20", "ht40", "he20"

Sensors that did not report are NaN. To get the uncalibrated values, call
``cluster.deserialize_csi_lltf()`` or its ``ht20ltf``, ``ht40ltf`` and
``he20ltf`` counterparts.

Keep a history of packets
-------------------------

A :class:`CSIBacklog <espargos.wifi.backlog.CSIBacklog>` keeps a window of recent packets. It stores
the fields you select, such as CSI, timestamps or RSSI, up to the number of
packets given by ``size``.

.. code-block:: python

  import espargos
  import time

  with espargos.Pool("192.168.1.2") as pool:
      pool.configure(mode="wifi", csi_acquisition={"acquire_csi_force_lltf": True})
      receiver = pool.wifi
      pool.calibrate(espargos.WiFiReference(duration=2))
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

The backlog stores the following fields. Retrieve one with
:meth:`~espargos.delivery.backlog.SensorBacklog.get`, or several from the
same moment with :meth:`~espargos.delivery.backlog.SensorBacklog.get_multiple`.

* ``lltf`` is the L-LTF CSI.
* ``ht20`` is the CSI on the primary 20 MHz channel. For an HT40 packet the two
  outermost tones on the band edge fall outside the training field and are zero.
* ``ht40`` is the CSI across both channels of an HT40 packet.
* ``he20`` is the HE-LTF CSI from a 20 MHz 802.11ax packet.
* ``rssi`` holds the RSSI values.
* ``timestamp`` and ``host_timestamp`` hold the sensor and host timestamps.
* ``mac`` holds the source MAC addresses.

:doc:`receiving-measurements` describes backlogs in general, including
polling for new rows and filters.

Receiver options
----------------

:attr:`pool.wifi <espargos.pool.Pool.wifi>` is a
:class:`WiFiTransceiver <espargos.wifi.transceiver.WiFiTransceiver>`. It
delivers and corrects data. Hardware settings, calibration and transmission
belong to the pool. A few options change what the receiver delivers:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Member
     - Purpose
   * - ``gain_phase_compensation``
     - The sensors change their receiver gain from packet to packet, and
       each gain step shifts the phase. With this option on, the receiver
       removes the shift from new CSI. Changing it invalidates the
       calibration.
   * - ``emit_calibration_csi``
     - Set to ``True`` to also receive the reference packets in your
       callbacks. They have ``cluster.is_calibration`` set.
   * - ``association_stats``
     - Counters for how reports from different clock groups were matched
       to packets, such as ``observations_matched`` and
       ``dropped_ambiguous``.
   * - ``timestamp_association_available``
     - Whether the calibration gives all sensors of the pool one common
       clock, so that timestamps can help match reports.
   * - ``invalidate_calibration(sensors=None)``
     - Discards the WiFi corrections, for all sensors or for some.

.. code-block:: python

   pool.wifi.emit_calibration_csi = True
   print(pool.wifi.association_stats)

For real-time applications, see the source code of our
`demo applications <https://github.com/ESPARGOS/pyespargos/tree/main/demos>`_.
:doc:`connections-and-processing` explains the board connections below the
receivers.

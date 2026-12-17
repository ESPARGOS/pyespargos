WiFi IQ reception
=================

.. warning::

   WiFi IQ reception is experimental and under development.
   The associated demos are unstable, and the API will change without notice.

The WiFi modem can report a channel estimate for a packet it decodes.
Sometimes the measurement you need is missing from that report. WiFi IQ
records the received waveform at each sensor at 20 or 40 MSa/s, so you can work
with the training signal itself. Three cases are particularly useful:

* **802.11b.** These packets use a spread-spectrum preamble and have no OFDM
  long training field. To measure the channel, compare the received preamble
  with its known chip sequence. The SDK stores this estimate in the ``dsss`` backlog field.
* **Multiple transmit streams.** The legacy preamble gives a common channel
  estimate even on HT or HE packets carrying multiple spatial streams. To
  distinguish the transmit streams, you need the stream-specific training
  fields later in the packet. The SDK estimates each transmit-to-receive
  channel from those fields on HT20, HT40 and HE SU20 packets.
* **Weak packets.** A packet may reach one sensor clearly and be too weak
  to trigger another. Shared triggering is on by default. A detection on one
  sensor can trigger captures on its peers. Those samples are available for
  joint analysis even when a peer cannot identify the transmitter. In the
  CSI backlog, a sensor contributes only when the receiver can associate
  its capture with the frame and validate the training.

Choosing the bandwidth
----------------------

If the access point uses a 40 MHz channel, it can still send 20 MHz packets
on its primary channel. Set the primary channel as usual and tell the
receiver which side the secondary channel is on. For example, for primary
channel 6 and secondary channel 10, use::

   pool.configure(mode="wifi_iq", channel=6, secondary_channel=1,
                  ofdm_words=4096, dsss_words=4096)

Use ``-1`` for a secondary channel below the primary (channel 2 in this
example) or ``0`` for 20 MHz reception. Channel bonding requires firmware
API 6.4 or newer. The capture lengths count complex samples, so 4096 samples
at 40 MSa/s cover the same 102.4 µs as 2048 samples at 20 MSa/s.
On a bonded channel the sensors capture 4096 samples with shared triggering
and at least 3072 samples (76.8 µs) with independent triggering. The extra
time lets the receiver capture HE20 data after the training fields.

The receiver extracts the primary channel for 802.11b, legacy OFDM, HT20
and HE20 packets. It uses the full capture for HT40 spatial training and
payload symbols. A valid PHY header can provide CSI even when the modem
does not report a source MAC address. This is common for HE20 packets
during 40 MHz reception. A source MAC filter excludes those measurements.

Start with shared triggering when you need all eight antennas to capture
the same transmission. On a busy channel, try independent triggering
(``shared_trigger=False``) for a higher packet rate. The first few measurements
can contain just one antenna while the SDK aligns the sample counters.

A capture may include the training fields but end before the payload starts.
For example, the long 802.11b preamble and header take 192 µs. A 102.4 µs
capture can give you a channel estimate even when it misses the payload.

Capture packets
---------------

The lowest level of access is a subscription on a board. It delivers each sensor's report, including captures
without a decoded transmitter address. The callback runs on the board's
dispatch thread. Copy or queue the reports you want to process later::

   from queue import Empty, Queue
   from espargos import Pool, WiFiIQPacket

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi_iq", channel=6)
       board = pool.boards[0]
       reports = Queue()
       board.subscribe(WiFiIQPacket, reports.put)
       try:
           report = reports.get(timeout=5)
       except Empty:
           print("No packets on channel 6")
       else:
           packet = report.payload
           print(report.sensor_index, packet.source_mac, packet.samples.shape)

``samples`` contains complex ADC counts. A metadata-only report has no
samples. To use :doc:`packet-decoders` directly, pass
``packet.primary.raw`` to the 20 MHz decoder. The original ADC words are in
``packet.raw``. A shared trigger
can produce separate waveform and modem reports for the same packet.
The WiFi IQ settings are arguments of ``selection.configure()``, and
``selection.configuration()`` returns them: ``channel``, ``secondary_channel``, ``frequency_hz``,
``rx_gain`` (0–76), ``gain_mode`` (``"manual"``, ``"auto"`` or ``"expert"``),
``feed``, ``shared_trigger`` (the shared trigger) and the capture settings
``deadline_us``, ``ofdm_words``, ``dsss_words``, ``max_pps``, ``filter_bw_mhz``,
``trigger_mask`` and ``expert_gain_words``. The secondary channel determines the sample rate. All WiFi IQ receivers on a board share a channel and trigger, so
select every WiFi IQ sensor of the board to change those. Gain and feed
are set per sensor. For
example, to set manual gain on sensors 1 and 3 while leaving the other six
alone::

   pool.select(sensors=[1]).configure(rx_gain=20)
   pool.select(sensors=[3]).configure(rx_gain=32)

Setting ``rx_gain`` selects manual gain unless ``gain_mode`` is given.

Shared trigger discovery
------------------------

In WiFi mode, each sensor announces its identity over the trigger network at 460800 baud.
Read the last network ID and participant count in antenna order with
``board.trigger_networks()``. The count includes the sensor itself. A missing
report or an older controller gives ``None``. The MAC table stays on the sensor.
Membership expires after five seconds of discovery time. BLE, IQ RX, IQ TX
and WiFi IQ suspend discovery across the board and freeze its last result.

Use one pool for the entire connected trigger network. Wait for discovery
to converge in WiFi mode before starting a shared capture::

   with Pool(["192.168.1.3", "192.168.1.4", "192.168.1.5", "192.168.1.6"]) as pool:
       for board in pool.boards:
           print(board.host, board.trigger_networks())
       try:
           pool.configure(mode="wifi_iq", shared_trigger=True, trigger_source="auto")
           # Collect measurements here.
       finally:
           pool.configure(mode="wifi")

The default ``"auto"`` uses the trigger network when all selected boards report the same
stable network covering exactly those boards. Otherwise it uses the legacy trigger, which synchronizes only sensors on the same board. An extra
unmanaged board could still send discovery frames during capture.
Use ``"network"`` to require the trigger network or ``"legacy"`` to force the legacy line.
``shared_trigger=False`` disables shared synchronization. The browser can select Network
on an Internal array when it sees exactly its eight sensors. The WiFi IQ
buttons are Independent, Legacy and Network. Independent leaves the board's
physical source unchanged. Read ``board.trigger_config()`` for the configured
source, active source and any common discovery result. The controller accepts
only physical choices through ``board.set_trigger_source("network")`` or
``board.set_trigger_source("legacy")``.

The pool checks membership before switching modes. Each board independently
stops discovery on entering capture and resumes it when all eight sensors
return to WiFi. The receiver discards packets arriving during shared startup.
In the web interface, Master and Slave arrays use Legacy single-array.
Use a pool to share triggers across these arrays. Keep the wiring and powered
boards unchanged during capture. If a board restarts, stop the capture
and let the entire pool rediscover the network before restarting.

Collect channel estimates
-------------------------

The native WiFi and WiFi IQ receivers use the same ``CSIBacklog`` and MAC
filters. Use ``pool.wifi_iq`` for CSI estimated from packet IQ::

   from espargos import CSIBacklog, source_mac_matches, Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi_iq", channel=6)
       log = CSIBacklog(pool.wifi_iq.measurements, fields=["lltf", "dsss", "mac", "host_timestamp"],
                        apply_calibration=False, size=32)
       # Optional: select one transmitter using its 12 hexadecimal digits.
       # log.add_filter(source_mac_matches("3cdc75888801$"))
       pool.start_processing()
       input("Press Enter to inspect the captures\n")
       ofdm, dsss, addresses, times = log.get_multiple(["lltf", "dsss", "mac", "host_timestamp"])

The ``lltf`` estimate uses the two repeated legacy long training symbols (L-LTF)
of an OFDM packet. The 53 entries cover subcarriers -26 through +26,
with the untransmitted DC bin interpolated. HT and HE packets also carry
this legacy field. It measures their common preamble, not the individual
spatial streams. For 802.11b, the receiver fits the known Barker pulse to the
captured SYNC symbols. The ``dsss`` estimate has 35 frequency bins spaced
312.5 kHz apart, from -5.3125 to +5.3125 MHz relative to the channel center.
Bins outside the training signal's main lobe are omitted. For each packet,
the field belonging to the other PHY contains NaNs.

For OFDM, set ``pool.wifi_iq.estimator`` to choose the waveform fields. The SDK default,
``"training"``, uses the L-LTF alone. With ``"headers"``, a sensor can also
use L-SIG and HT-SIG when their codewords pass validation. With ``"payload"``,
at least three sensors can use each other's symbol decisions to refine a
legacy OFDM or single-stream HT20 estimate. If the capture ends early or
the extra symbols are unreliable, the earlier fields still provide CSI.

Each sensor locates the training field independently. Moving the FFT window
by one sample adds a phase slope equivalent to 50 ns of delay. The SDK uses
the ADC ring positions reported by the sensors to put their FFT windows on
a common timebase. This preserves differences in propagation delay between
sensors. The modem timestamp helps locate the training field but its jitter
would introduce phase slopes if used alone to choose the FFT window.

The pool groups the reports of one packet into one cluster across all its
boards, by transmitter, frame identity and training time. The timestamp
counters of two boards are unrelated, so across boards the SDK goes by the
transmitter address and sequence number. From packets that two boards both
identified it learns the offset between their counters, which then confirms
later matches. A packet that one board could not identify stays in a cluster
of its own.

Some antennas may decode only the PHY header while others recover the
transmitter address as well. Two successive packets can have identical
PHY headers, so the SDK checks when the training arrived before grouping
these reports. With shared triggering it measures arrival time relative
to the common trigger edge. With independent triggering it compares the
sample counters. It learns their relative offsets from packets with
verified MAC addresses or from repeated, consistent matches between
CRC-checked PHY headers.

Until the timing is known, the SDK keeps unidentified reports separate.
Once a report joins an identified packet, its channel estimate is available
even when you filter by the transmitter's MAC address.

The default callback waits for all sensors assigned to WiFi IQ on that board.
Pass a callback predicate to accept partial measurements.
Missing channels remain NaN in the pool's usual board, row, column layout.

Measuring multiple transmit streams
-----------------------------------

One receiving sensor can measure two transmit streams because the transmitter
sends a different combination of those streams in each training symbol. With
eight receiving sensors and a two-stream packet, each measured frequency
can therefore have an eight-by-two channel matrix. The columns describe the
transmitter's spatial mapping, including any cyclic shifts it applied.

For one sensor report, use ``packet.spatial_csi``. For an array measurement,
subscribe to the WiFi IQ receiver::

   from espargos import Pool

   def channels(cluster):
       measurement = cluster.spatial_csi
       if measurement is None or measurement.spatial_streams < 2:
           return
       # board, row, column, space-time stream, frequency
       print(measurement.phy, measurement.mcs, measurement.coefficients.shape)
       print(measurement.frequencies_hz)

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi_iq", channel=11, ofdm_words=2048, shared_trigger=True)
       receiver = pool.wifi_iq
       receiver.measurements.subscribe(channels)
       pool.start_processing()
       input("Press Enter to stop receiving\n")

The frequency offsets are relative to the center of the packet. Add
``measurement.center_offset_hz`` to express them relative to the primary
channel. HT40 provides 114 measured tones and HT20 provides 56. For example, an 802.11n MCS 15 downlink gives a
coefficient array of shape ``(1, 2, 4, 2, 56)`` when all eight sensors on
one board receive it. The shared trigger gives the sensors the best chance
of capturing the same packet. For HE SU20, the spacing depends on the training format.
Pilots shared between streams are omitted. Missing sensors have NaN
coefficients. A capture that ends before all training symbols arrive has no
spatial estimate. Use the ``spatial_csi`` backlog field to retain successive
measurements. With calibration enabled, only frequencies covered by the
reference measurement have calibrated coefficients.

Phase calibration
-----------------

For direction finding, calibrate at the frequency you want to measure. The
selected sensors of a :doc:`clock group <clock-groups>` receive the same
reference packets from its master and form one calibration group, so a
shared-clock kit is calibrated as one array. The boards of a clock group
need the same channel for this.
With the **Manual** :ref:`reference policy <reference-policy>`, run::

   from espargos import WiFiIQReference

   pool.configure(mode="wifi_iq", channel=6, rx_gain=30,
                  feed="antenna_r")
   pool.calibrate(WiFiIQReference(timeout=10))
   log = CSIBacklog(pool.wifi_iq.measurements, fields=["lltf", "mac"])
   pool.start_processing()

``timeout`` is the time in seconds to wait for reference packets in each
clock group. To calibrate one board of a pool, call
``pool.select(boards=[host]).calibrate()``. The result is stored in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`, and
``pool.calibrations.covers(selection)`` tells whether the selected sensors
have a current correction.

Calibration temporarily routes the sensors to the reference input, measures
their relative phase at a fixed gain, then restores each sensor's feed and gain.
During reception, the SDK uses the gain recorded during each packet's training
field to correct for gain-dependent phase shifts. A sensor whose gain changed
during training is left out of the calibrated estimate. Use ``selection.configure()`` to change settings during reception.
Recalibrate after changing the primary or secondary channel. Analog bandwidth changes preserve calibration. Each clock group has its own phase reference.

``pool.wifi_iq.apply_calibration(cluster)`` returns the corrected common
training field. Pass ``"spatial"`` as the second argument for the spatial
streams. ``pool.wifi_iq.reference_id(cluster)`` returns the phase reference
of the packet, or ``None`` without a matching calibration. Packets received
through the reference feed have no correction.

.. _wifi-packet-arrival:

Packet arrival times
--------------------

For time differences of arrival (TDoA), compare the times at which the
**same packet** reached different antennas. Each sensor has its own counter,
so subtract the clock offsets measured during reference calibration first.
This callback works with either ``pool.wifi_iq`` or ``pool.wifi``::

   import numpy as np
   from espargos import Pool

   def show_delays(packet):
       offsets = packet.clock_offsets
       if offsets is None:
           return
       times = packet.sensor_timestamps - offsets
       if np.isfinite(times[0, 0, 0]) and np.isfinite(times).sum() >= 2:
           print((times - times[0, 0, 0]) * 1e9)  # ns relative to the first antenna

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi_iq", channel=6)
       pool.calibrate()
       pool.wifi_iq.measurements.subscribe(show_delays)
       pool.start_processing()
       input("Press Enter to stop. ")

The modem reports time in 12.5 ns steps. Its packet detector can vary by
several steps even on a fixed path. Use the phase slope across subcarriers
to resolve smaller differences. Only compare sensors calibrated together
on a shared clock.

A sensor can record a waveform without decoding the packet itself.
Its CSI can still be useful, but its hardware timestamp is NaN. Older
firmware without the timestamp field also gives NaN. For the approximate
training time inferred from the IQ window, use ``packet.capture_timestamps``.
The host's ``host_timestamp`` includes transport delay.

In a CSI backlog, request ``timestamp`` for the local modem times or
``calibrated_timestamp`` for times with the offsets already subtracted.
Both fields are in seconds. Use ``delivery="updates"`` to include modem
reports that arrive after the raw samples.

Demos
-----

The demos share an **RX** drawer. Choose the channel, antenna feed,
gain mode and analog filter there. Select **Automatic** to let each sensor set its gain, or **Manual** to set
a common **RX Gain**. Under **Packet capture**, select the
capture duration, packet rate limit and which sensors can trigger a shared capture.
Edits take effect immediately. **Waveform fields** selects the estimator and defaults to training plus header. After a channel change, **Trigger Calibration** turns red.
Press it to measure a new reference. The demo calibrates automatically only at startup. The MAC
filter selects a transmitter from the received packets and can be changed
without recalibrating.

Camera demo
~~~~~~~~~~~

The demos use the array's current WiFi IQ settings, including channel, gain, feed and shared trigger. To start with fixed gain instead, pass e.g. ``-o wifi_iq.rx_gain=30``. To select a channel at startup, pass it on the command line::

   python demos/wifi_iq/camera/main.py -s 192.168.1.2 -o wifi_iq.channel=6

The camera calibrates one array, then overlays the directions of received
802.11b and OFDM packets on the video. It uses the same beamformers and camera
alignment controls as the native CSI camera. Add ``--no-camera`` to view the
radio overlay alone.

The camera and instantaneous CSI demos default to **Spatial stream → Auto**.
When most packets in the backlog are HT40, the demos use the first stream's
HT training field across both channels. Otherwise they use the common
preamble on the primary channel. Choose **Common preamble** to compare
packets with different PHY formats, or **Stream 1** through **Stream 8**
to keep only packets with that stream. On the command line, use
``-o csi.space_time_stream=0`` for the common preamble or, for example,
``-o csi.space_time_stream=2`` for the second stream.

Both demos refer CSI amplitudes to RX gain index 20,
using each sensor's gain during the selected training field. This also applies
to manual gain. The camera's receiver power readout stays in dBFS so it still
shows the level at the ADC. For the same amplitude correction in SDK code,
use ``espargos.wifi.iq.gain_normalized_csi(csi, rx_gain)``. For spatial CSI,
pass the measurement's own ``rx_gain``. A sensor with an unknown gain or a
custom expert gain table has no calibrated amplitude and yields NaN.
For an example of estimating direction and polarization from calibrated
sensor measurements in Python, see :doc:`beamforming`.

Instantaneous CSI demo
~~~~~~~~~~~~~~~~~~~~~~

To inspect the channel on each sensor, run::

   python demos/wifi_iq/instantaneous-csi/main.py 192.168.1.2 -o wifi_iq.channel=6

For a 40 MHz transmitter on channel 5 with the secondary channel above, run::

   python demos/wifi_iq/instantaneous-csi/main.py 192.168.1.2 -o wifi_iq.channel=5 -o wifi_iq.secondary_channel=1

The HT40 plot spans subcarrier indices −58 to +58 around the bonded center
frequency. The three central nulls are interpolated for display. The common
OFDM preamble spans −26 to +26 around the primary channel instead. By default a packet
can appear even if only one sensor has usable training. Increase **App → Packet backlog → Min. antennas**
when you need the same packet on several sensors.
Use the settings drawer to switch to the impulse response, MUSIC or MVDR delay
profile. **Channel constellation** plots the complex channel coefficients on
fixed I and Q axes from -2048 to 2047, so changes in gain remain visible.

**Data symbol constellation** shows one received packet at a time. For 802.11b it shows
differential preamble symbols and, when captured, payload symbols or CCK chips.
For OFDM, the colors distinguish preamble, signaling, pilots and payload. The points are
equalized measurements, so their spread shows up in the plot. Payload points
require a complete data symbol and its training field. For a spatially
multiplexed packet, at least as many sensors as transmitted streams must
capture the symbol, and their channels must be sufficiently independent.
The receiver can separate up to four HT20 streams or eight HE SU20 streams.
A single sensor can still measure each stream's training channel. If the
capture ends during training, try a longer window in the RX drawer.


Time difference of arrival
~~~~~~~~~~~~~~~~~~~~~~~~~~

Compare the hardware timestamps with estimates from the channel response::

   python demos/wifi_iq/tdoas-over-time/main.py 192.168.1.2 -o wifi_iq.channel=6

Choose **Sensor Timestamp** to plot delays relative to the first antenna.
A missing timestamp leaves that antenna out of the plot for this packet.

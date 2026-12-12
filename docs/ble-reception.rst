BLE reception
=============

.. warning::

   Bluetooth reception is experimental and under development.
   The associated demos are unstable, and the API will change without notice.

Bluetooth LE devices such as beacons, trackers and phones announce
themselves with short advertising packets on three fixed channels. In
``ble`` mode, the sensors listen on one channel and record the waveform of
each packet as raw IQ samples. The SDK decodes the packets on your
computer and aligns the recordings of the sensors in time.

Use this mode to discover nearby advertisers, record Bluetooth LE packet
waveforms, or estimate where a packet came from.

.. figure:: _static/ble-capture-alignment.svg
   :target: _static/ble-capture-alignment.svg
   :alt: Several ESPARGOS sensors received the same Bluetooth LE advertisement at different offsets in their capture windows. A missing capture stays empty when the other traces are aligned.
   :align: center

   One advertisement captured on channel 37 at 4 MSa/s. The highlighted
   interval occurs about 2.2 µs later in one capture than another.
   Alignment puts it at the same time on all three traces. Sensor 0
   returned no report. The traces show normalized baseband I.

What the array can receive
--------------------------

* **Advertising and connection packets.** Receivers can identify packets
  with arbitrary valid access addresses. Advertising CRCs can be checked
  using the known initializer. For connection packets with an unknown
  initializer, the array reports the access address and packet prefix with
  the CRC unverified. It does not join connections or decrypt payloads.
* **One channel per board.** All its BLE sensors listen on the selected
  channel. The array stays there until you retune it. It does not follow
  connection hopping or the secondary-channel pointers in extended
  advertisements.
* **LE 1M, LE 2M and LE Coded.** Use the PHY setting **LE 1M / Coded** for LE 1M
  and LE Coded S=2 or S=8, and **LE 2M** for the faster PHY. A packet must
  fit in the capture window for full CRC verification.
* **Direction from ordinary packets.** A transmitter does not need a
  Constant Tone Extension (CTE) or a special tag. ESPARGOS compares the
  modulated waveforms from the same packet across calibrated sensors.
  One board can estimate direction of arrival. Finding a position
  requires additional measurements or known geometry.

How raw IQ capture works
------------------------

In BLE mode, the radio stays tuned to one channel while each sensor
keeps a rolling history of raw I/Q samples at a 2 MHz intermediate
frequency, before packet demodulation. A burst detector saves a window
around a candidate packet. The sensor uses the BLE modem for automatic gain
control. Its IQ recorder detects bursts independently of the modem's
advertising address match.

The sensor normally checks that the waveform looks like BLE before
reporting its samples, timestamps and gain. The controller forwards those
packet-sized reports to your computer. In Python, ``board.subscribe(BLEPacket, callback)``
delivers each sensor's reports, and ``pool.ble`` groups matching packet fields and
capture times into a ``BLECluster``. One qualified report can identify a
packet. For direction finding, use the cluster to compare the same
transmission across sensors.

Find nearby advertisers
-----------------------

In the controller's web interface, select array mode **BLE** and open
**Bluetooth LE**. Select **LE 1M / Coded** and one of the primary
advertising channels (37, 38 or 39). Use an antenna feed for over-the-air
packets.

Leave the sample rate on Auto to start. It uses 4 MSa/s for
**LE 1M / Coded** and 8 MSa/s for **LE 2M**. This Python example listens
on channel 37 and prints the address and name of each advertiser it sees.

.. code-block:: python

   from espargos import Pool

   def show_advertiser(cluster):
       packet = cluster.packet
       if packet.is_advertisement and not cluster.is_calibration:
           print(packet.advertiser, packet.name)

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="ble", channel=37, feed="antenna_r",
                      phy="LE1M", decimation=0)  # decimation 0: automatic sample rate
       receiver = pool.ble
       receiver.measurements.subscribe(
           on_first=show_advertiser
       )
       pool.start_processing()
       input("Listening for BLE advertisements. Press Enter to stop. ")

Discovery receives the first report for each event. Use the default final delivery to collect the other sensors that heard it. Closing the pool ends the subscription. The
configured radio settings remain in place.

Packet reports and CRCs
-----------------------

For LE 1M and LE 2M, Python uses the identity and CRC result that the sensor
reports. For LE Coded, the sensor recognizes the preamble and Python decodes
the packet from its IQ. To inspect bursts that fail the sensor's packet check,
use ``pool.configure(sensor_filter=False)``. To save the original sensor record for later, use ``bytes(packet)``.
See :doc:`packet-decoders` to call the decoder directly.

Use ``packet.samples`` for the complex ADC samples in capture order.
``packet.sample_rate`` and ``packet.if_hz`` describe the recording. Use
``receiver.packet_iq(cluster)`` when you need samples aligned across sensors.

* ``packet.qualified`` means the receiver found a packet it could identify.
  Check ``packet.crc_valid`` separately to confirm its CRC. The record keeps up
  to 32 decoded bytes, so the advertising name may be absent or incomplete.
* A cluster holds the captures of one transmission from every board that
  received it. ``cluster.boards`` lists the indices of those boards, and
  ``cluster.get_packet(board_index, sensor_index)`` returns one sensor's
  packet or ``None``.
* An advertiser repeats the same packet every advertising interval, and the
  timestamp counters of two boards are unrelated. The SDK therefore learns
  the offset between the counters before it joins the captures of two
  boards. It takes the offset on which several packets agree. This needs a
  few packets after the pool starts, and until then each board's captures
  form a cluster of their own. Advertisers delay each advertisement by a
  random time, which tells their repetitions apart. With a single
  transmitter that repeats one packet at exactly constant intervals, the
  offset stays undecided and the boards keep separate clusters.
* ``board.subscribe(BLEPacket, callback)`` delivers
  ``SensorMessage[BLEPacket]`` records, including received candidates that
  could not be decoded. Keep its handle and pass it to
  ``board.unsubscribe(handle)`` to detach.

For a bounded recording, create a ``BLEBacklog`` before processing starts::

   from espargos import BLEBacklog

   backlog = BLEBacklog(receiver.measurements, fields=["packets", "completion"],
                        delivery="updates", size=100)

Then run pool processing as in the discovery example.
``backlog.get("packets")`` returns a snapshot, with ``None`` for missing
sensor reports. Call ``backlog.close()`` when you are done recording.

Sample rate and packet length
-----------------------------

.. figure:: _static/ble-capture-window.svg
   :target: _static/ble-capture-window.svg
   :alt: The 16,384-sample buffer covers 4.096 ms at 4 MSa/s, 2.048 ms at 8 MSa/s and 1.024 ms at 16 MSa/s. A 40-byte LE Coded S=8 payload needs 3.28 ms on air.
   :align: center

   The example coded packet fits at 4 MSa/s. At 8 or 16 MSa/s, its
   airtime alone exceeds the capture window.

Long packets can outlast the capture after allowing for margins. This matters
most for LE Coded, where CRC verification needs the entire coded packet,
including the FEC termination. The **LE 1M / Coded** setting captures both
1 Msymbol/s formats. ``packet.phy`` identifies the decoded PHY,
``packet.coding`` gives the coding factor (0, 2 or 8), and ``packet.capture_phy``
identifies the modem setting used during capture.

Phase and calibration
---------------------

Calibration measures the difference between the sensors’ sample clocks
using the same reference advertisements on every input. Each receiver
then timestamps the first sample of every capture. The SDK uses those
timestamps to line up the samples directly, even when the receivers start
recording at different times. A missing timestamp excludes that sensor
from the calibrated measurement.

For uncalibrated phase, call ``receiver.packet_iq(cluster).phase()``.
Without a matching calibration the SDK estimates timing from the waveforms.
The result contains unit phasors, coherence and a validity mask in array order.
Use the mask to exclude sensors with insufficient or incoherent waveform
data. With automatic gain, calibrated phase also needs a stable measured
gain for each packet.

To use the built-in LE 1M reference, choose **LE 1M / Coded** and select
the **Manual** :ref:`reference policy <reference-policy>` for Bluetooth LE.
Put the participating sensors in BLE mode, then calibrate them
through the pool or a selection::

   from espargos import BLEReference

   pool.calibrate()
   # One board, with explicit options:
   pool.select(boards=["192.168.1.2"]).calibrate(BLEReference(samples=8, timeout=8.0))

The selected sensors of a :doc:`clock group <clock-groups>` receive the same
reference advertisements from its master and form one calibration group in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`, so a shared-clock
kit is calibrated as one array. The boards of a clock group need the same
channel and PHY for this. The call uses the REF input, then restores the original input. Automatic gain switches
to manual during the measurement. Expert gain keeps the selected gain words.
Each sensor needs ``samples`` advertisements in common with the reference sensor
within ``timeout`` seconds. Different sensors can use different advertisements.
A failed measurement raises ``espargos.BLECalibrationError``. If calibration times out at
16 MSa/s, try the automatic sample rate and calibrate again.

For LE 2M calibration, feed an external LE 2M advertisement to the
reference network on the selected channel. Pass its advertiser MAC as
``pool.calibrate(BLEReference(reference_address="aa:bb:cc:dd:ee:ff"))``.
See :doc:`combined-arrays` for reference cabling.

``pool.calibrations.covers(selection)`` tells whether the selected sensors
have a current correction. ``receiver.reference_id(cluster)`` returns the
phase reference of one packet, or ``None`` when no calibration matches it.
Packets with equal IDs can be combined coherently.

Use ``selection.configure()`` for live changes. The BLE settings are
``channel``, ``frequency_hz``, ``rx_gain``, ``gain_mode``, ``feed``, ``phy``,
``decimation``, ``sensor_filter`` and ``expert_gain_words``. All except
``feed`` apply to every BLE sensor of a board. Ordinary gain changes, feed
changes and changes to sample rate preserve a compatible correction.
Channel, PHY, expert gain settings and receiver or clock restarts require a
fresh calibration. Direct board changes bypass this check. After one, call
``pool.calibrations.forget(selection.sensors, mode="ble")`` and calibrate
again before using corrected phase.

Alignment and beamforming
-------------------------

The offsets in the figure at the top of this page describe where the packet
lands in each capture window. The direction estimate uses RF phase after
compensating for those offsets. Call ``receiver.packet_iq(cluster)`` for
aligned samples, or ``receiver.apply_calibration(cluster)`` to apply the
measured phase and delay as well. Missing or poorly aligned captures stay
out of the phase estimate.

``iq.covariance()`` uses the overlap for each sensor pair. This preserves
samples from longer captures even if a third sensor captured less of the
packet. To combine measurements from several packets, combine their
covariances. Each packet can have a different common phase::

   iq = receiver.apply_calibration(cluster)
   phase = iq.phase()
   covariance, sample_counts = iq.covariance()

* Use ``iq.channel_response()`` for relative response across
  the BLE band. ``group_delay()`` estimates a phase slope where the
  waveform has enough power and coherence. The result is useful for
  comparing paths and is too narrowband for precision ranging.
* With ``feed="random"``, read the actual feed for each sensor from
  ``cluster.rf_switch_state``. A single mixed-feed packet can constrain the
  direction and polarization of a plane wave. Several packets with overlapping
  feed measurements can also recover the field at each sensor position, including
  reflections. See :doc:`beamforming` for the SDK interface.

The BLE demos under ``demos/ble`` show discovery, phase by sensor and
relative channel response. The demos treat each board as an array of its
own: the camera locates each advertiser separately on each board, then
combines their power maps. Boards mounted in the same plane can therefore
share a camera layout even when they have independent clocks.

BLE reception
=============

.. warning::

   Bluetooth reception is experimental and under development.
   The associated demos are unstable, and the API will change without notice.

ESPARGOS records Bluetooth LE packets as raw IQ samples at each antenna.
A single sensor can identify a nearby beacon. A calibrated array can
also estimate its direction from the phase differences between antennas.
This works with ordinary advertisements, even without a Constant Tone
Extension (CTE).

Each board listens on one channel at a time. It can receive advertisements
and connection packets on that channel, but it doesn't follow frequency
hops or decrypt payloads.

Find nearby advertisers
-----------------------

The three primary advertising channels are 37, 38 and 39. This example
listens on channel 37 and prints advertiser addresses and names as
packets arrive. Discovery works without calibration.

.. code-block:: python

   from espargos import Pool

   def show_advertiser(cluster):
       packet = cluster.packet
       if packet.is_advertisement and not cluster.is_calibration:
           print(packet.advertiser, packet.name)

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="ble", channel=37, feed="antenna_r",
                      phy="LE1M", decimation=0)
       receiver = pool.ble
       receiver.measurements.subscribe(on_first=show_advertiser)
       pool.start_processing()
       input("Listening for BLE advertisements. Press Enter to stop. ")

The SDK groups reports of the same transmission into a ``BLECluster``.
With ``on_first``, the callback runs as soon as the first report arrives.
For measurements across antennas, ``receiver.measurements.subscribe(callback)``
gives the other sensors time to report.

Packet reports and raw IQ
-------------------------

Each sensor keeps a rolling buffer of IQ samples at a 2 MHz intermediate
frequency. When it detects a burst, it saves the samples around the burst
and timestamps the first sample. The detector works independently of the
BLE modem's advertising address filter.

``cluster.get_packet(board_index, sensor_index)`` returns a sensor's
``BLEPacket``, or ``None`` if that sensor didn't report the packet.

* ``packet.samples`` contains the complex samples in capture order.
  ``packet.sample_rate`` and ``packet.if_hz`` describe the recording.
* ``packet.qualified`` means the receiver could identify the packet.
  ``packet.crc_valid`` tells you whether the CRC passed. For connection
  packets, the CRC often remains unverified because its initial value
  is unknown.
* The report includes up to 32 decoded bytes. An advertiser's name
  may be missing or truncated.

For LE 1M and LE 2M, the sensor reports the packet identity and CRC result.
For LE Coded, the sensor detects the preamble and Python decodes the IQ.
With ``pool.configure(sensor_filter=False)``, even bursts that fail the
sensor's packet check reach ``board.subscribe(BLEPacket, callback)``.
See :doc:`packet-decoders` for decoding recordings directly.

A ``BLEBacklog`` keeps a rolling record of recent packets. In the example
above, it can replace the subscription before ``pool.start_processing()``::

   from espargos import BLEBacklog

   backlog = BLEBacklog(receiver.measurements, fields=["packets", "completion"],
                        delivery="updates", size=100)

``backlog.get("packets")`` returns a snapshot with ``None`` for missing
reports. ``backlog.close()`` stops recording.

Sample rate and packet length
-----------------------------

With ``decimation=0``, the receiver chooses 4 MSa/s for LE 1M and LE Coded
(S=2 or S=8), and 8 MSa/s for LE 2M. The ``"LE1M"`` setting covers both
LE 1M and LE Coded. ``packet.phy`` identifies the PHY actually received.

A higher sample rate shortens the time covered by the 16,384-sample
buffer. The entire packet must fit for CRC verification.

.. figure:: _static/ble-capture-window.svg
   :target: _static/ble-capture-window.svg
   :alt: The 16,384-sample buffer covers 4.096 ms at 4 MSa/s, 2.048 ms at 8 MSa/s and 1.024 ms at 16 MSa/s. A 40-byte LE Coded S=8 payload needs 3.28 ms on air.
   :align: center

   The LE Coded packet shown here fits at 4 MSa/s. At 8 MSa/s the
   recording ends before the packet does.

Phase and calibration
---------------------

Each sensor detects bursts independently, so capture windows can start
at different times. To compare phases across antennas, the SDK needs
samples from the same instant.

.. figure:: _static/ble-capture-alignment.svg
   :target: _static/ble-capture-alignment.svg
   :alt: Three recordings of one BLE advertisement before and after timing alignment. The trace for sensor 0 stays empty.
   :align: center

   The highlighted segment of one advertisement appears about 2.2 µs
   farther into one recording than another. The traces show the in-phase
   component on channel 37 at 4 MSa/s. Sensor 0 didn't report this packet.

During calibration, the SDK compares reference advertisements to measure
the offsets between the sensors' sample clocks. For subsequent packets,
it aligns the recordings using those offsets and the timestamps of the
first samples. There's no need to correlate the waveforms again.

The built-in reference transmits LE 1M advertisements. It works with
the settings in the discovery example and the **Manual** Bluetooth LE
:ref:`reference policy <reference-policy>`. Calling ``pool.calibrate()``
switches the receivers to REF for the measurement, then restores their
inputs and gain settings.

Boards in the same :doc:`clock group <clock-groups>` can calibrate together
on the same channel and PHY. This example limits calibration to one board::

   from espargos import BLEReference

   selection = pool.select(boards=["192.168.1.2"])
   selection.calibrate(BLEReference(samples=8, timeout=8.0))

LE 2M requires an external LE 2M advertiser on the selected channel,
connected to the :doc:`reference network <combined-arrays>`. Its address
identifies the reference packets::

   pool.calibrate(BLEReference(reference_address="aa:bb:cc:dd:ee:ff"))

Channel, PHY or expert gain changes and receiver or clock restarts
require a fresh calibration. Ordinary gain, antenna feed and sample rate
changes through ``selection.configure()`` preserve the calibration.

Direction finding
-----------------

In a measurement callback, ``receiver.apply_calibration(cluster)`` returns a
:class:`~espargos.ble.iq.BLEPacketIQ` with the recordings aligned and the
receiver phase and delay corrected::

   iq = receiver.apply_calibration(cluster)
   phase = iq.phase()
   covariance, sample_counts = iq.covariance()

``phase.valid`` marks the usable entries in ``phase.relative_phasors``.
A missing sample timestamp excludes that sensor. If no calibration
matches the cluster, ``apply_calibration()`` raises ``espargos.BLECalibrationError``.

For aligned IQ without phase and delay correction,
``receiver.packet_iq(cluster)`` uses the same timestamps when a calibration
matches. Otherwise it estimates timing by correlating the waveforms.

For a frequency-dependent estimate, ``iq.channel_response()`` returns a
:class:`~espargos.ble.iq.BLEChannelResponse` relative to the reference antenna.

The covariance uses the overlapping samples of each antenna pair.
Each packet's common phase cancels out, so you can average covariances
from the same transmitter with the same feeds and phase reference.
The :doc:`beamforming` guide covers direction and polarization estimates.
The examples in ``demos/ble`` show both in practice.

Rapid IQ beam steering
======================

.. warning::

   Rapid IQ beam steering is experimental and under development.
   Its API may change without notice.

When several sensors transmit the same waveform with suitable phases, the
signals add up in one direction and form a beam. Changing the phases moves
the beam without moving the array. This page is about moving it quickly
and at exact times, for example to scan a room.

Use :ref:`beam.steering <iq-transmission-beam-direction>` to set the initial
direction of a :doc:`cyclic beam <iq-transmission>` or move it occasionally.
For faster changes, precise timing or a repeating sweep, choose one of two
ways to steer the beam while its waveform plays.

* **Interactive updates.** Call ``tx.steer({beam: direction})`` whenever you
  have another direction, for example to follow a moving receiver. Updates
  travel over the pool's UDP or WebSocket connection. You can give an update
  a playback timestamp to synchronize it across sensors in one :ref:`clock group <pool-clock-groups>`.
* **Prepared scans.** Upload directions and dwell times once with
  ``tx.prepare_steering()``. The sensors can repeat the scan on their own,
  for example while you measure received power at each angle.

A steering value is a beamformer such as :class:`~espargos.steering.Bartlett`
or :class:`~espargos.steering.MVDR`, or explicit per-sensor
:class:`~espargos.steering.Weights`. The SDK calculates the weights of
every table row on the computer, so all of them work in prepared scans. The live stream has its own
beam. See :ref:`steering the streamed beam <iq-stream-beam-direction>`.

.. _iq-loop-steering-clock:

Example: Hold one radar beam on a target while a second scans
-------------------------------------------------------------

The first beam points at the presumed target direction (20° azimuth, 10°
elevation). The second sweeps left to right across one row, moves up 5°,
then sweeps right to left across the next. At the top it retraces its path.
The scan covers 325 directions. At 10 ms per step, a round trip takes 6.48 s.

.. figure:: _static/iq-raster-scan.png
   :alt: Rows alternate direction across ±60° azimuth and ±30° elevation. The scan starts at the lower left and reverses at the upper right. A star marks the fixed beam.

   Each dot is a commanded direction. The arrows show the outward sweep.
   The return follows the same rows in reverse. The 5° spacing describes
   the scan grid, not the width of either beam.

Both beams sweep from −35 to +35 MHz relative to the carrier. At 80 MSa/s,
each chirp lasts 16 samples (0.2 µs). The fixed beam transmits at the start
of the 256-sample buffer and the scanning beam transmits halfway through,
1.6 µs later. The buffer repeats every 3.2 µs. Only the scanning beam
appears in the steering table, so the first beam holds its direction throughout.

With an open pool configured for 80 MSa/s IQ transmission::

   from espargos.steering import Bartlett, Beamspace
   from espargos import IQReciprocity
   from espargos.iq.tx.waveforms import LFM

   tx = pool.iq_tx
   with tx.update(samples=256):
       tx.signals.add(waveform=LFM(-35e6, 35e6, duration_s=0.2e-6), amplitude=0.05,
                      steering=Bartlett(Beamspace.from_angles(20, 10)))
       scanning = tx.signals.add(waveform=LFM(-35e6, 35e6, duration_s=0.2e-6, delay_s=1.6e-6),
                                 amplitude=0.05)
   pool.calibrate(IQReciprocity(path="reference"))

   azimuths = range(-60, 61, 5)
   sweep = []
   for row, el in enumerate(range(-30, 31, 5)):
       angles = azimuths if row % 2 == 0 else reversed(azimuths)
       sweep.extend(Bartlett(Beamspace.from_angles(az, el)) for az in angles)

   # The outward sweep ends at the far corner. The next pass starts at the first corner.
   # On the way back, visit only the points between them, in reverse order.
   return_path = list(reversed(sweep[1:-1]))
   round_trip = sweep + return_path
   dwell_samples = 800_000  # 10 ms at 80 MSa/s
   scan = tx.prepare_steering([(dwell_samples, {scanning: point}) for point in round_trip])
   pool.start_transmission()
   try:
       run = scan.start(passes=None)
       input("Scanning. Press Enter to stop.")
       run.stop()
   finally:
       pool.stop_transmission()

Each row is ``(dwell_samples, changes)``. The first row selects the signals
controlled by the table and gives their initial values. Later rows can omit
any of those signals to carry its weight forward. An empty mapping holds the
previous state. Each pass begins with the complete first row. Signals absent
from the table keep their weights. A dwell is a positive integer measured in
**DAC playback samples**, including the dwell in the last row.

``prepare_steering()`` returns once every participating sensor acknowledges the
complete table. A table can contain up to 16,384 rows if each participating
sensor has enough free memory. If a table is too large, shorten the scan
or reduce the number of beams it controls.
Preparing another table replaces the resident table on its participating
sensors. Stop an active run before replacing its table.

``scan.start()`` plays one pass. ``passes=10`` runs the same stored rows ten
times. ``passes=None`` repeats until stopped. The sensor advances its cursor
on the DAC clock and repeats the scan without further commands. The default start leaves a delivery margin
on the shared clock. The SDK arms the participating boards concurrently and
checks each sensor's acknowledgement. If one board fails to arm, the SDK
requests cancellation across the participants and reports the failure.
Pass ``at_sample=t`` to use a particular future sample.
``run.start_sample`` records the chosen start. ``run.wait()`` checks
completion through the final dwell. The last weights stay in effect.
For a repeating sweep, call ``run.check()`` periodically to check each
sensor for playback errors while the sweep continues.
``run.stop()`` holds the last applied weights and leaves the table available
for another start. Closing the pool shuts down its transmission.

Interactive changes
-------------------

``tx.steer({beam: direction})`` sends a single update on the active UDP or
WebSocket connection. Without a timestamp each sensor applies it at its
earliest available playback boundary. For a change that should take effect
on the same sample across an aperture, pass ``at_sample=t`` and allow delivery
and rendering time. The return value is a receipt. Call ``receipt.wait()`` to
confirm that specific update before sending another, or omit the wait for a
continuous stream of updates. UDP delivery is best effort. If a datagram is lost, the next update can still take effect. Once a newer
update has played, the sensor can only confirm that newer update.

A running sweep controls the cyclic beams named in its table. You can steer
another cyclic beam on the same sensors while the sweep continues. Stop
the sweep before steering a beam in its table. For timed interactive updates,
wait for the receipt before sending another update to the same sensors.

Rapid changes apply during playback. Preparing the waveforms again restores
the signal's configured direction and per-sensor delays.
Prepare another table after replacing a waveform or changing beam assignments.
Sequence uploads, starts, stops and completion checks use HTTP. Interactive
receipts use sensor status from the open connection and recover missing
reports over HTTP. A prepared sequence needs no host stream during playback.

Per-sensor weights
------------------

An explicit coefficient multiplies the signal's configured amplitude. A
missing sensor in a ``Weights`` mapping has unit weight. A zero silences that
sensor's contribution to the signal. Sensor objects identify both board
and sensor, including when several boards use the same sensor index.

.. code-block:: python

   from espargos.steering import Weights

   a0, a1 = pool.select(boards="left", sensors=[0, 1]).sensors
   tx.steer({beam: Weights({a0: 0, a1: 0.5j})}).wait()
   tx.steer({beam: Weights({})}).wait()

Prepared weights are stored as signed 16-bit I and Q values. Every addressed
sensor checks the combined magnitude budget of its beams. Its calibrated
waveform synthesis and fixed per-sensor delays are shared by the prepared
and interactive paths.

Independent arrays
------------------

.. figure:: _static/iq-steering-independent.svg
   :alt: Two arrays have their own beams, with different directions and dwell times.
   :width: 430px
   :align: center

Signals assigned to disjoint sensors can use independent programs. For
example, after configuring ``left`` and ``right`` on separate boards::

   left_scan = tx.prepare_steering([
       (800_000, {left: Bartlett(Beamspace.from_angles(azimuth_deg=a))}) for a in (-30, 0, 30)
   ])
   right_scan = tx.prepare_steering([
       (1_600_000, {right: Bartlett(Beamspace.from_angles(azimuth_deg=a))}) for a in (20, 0, -20)
   ])
   left_run = left_scan.start(passes=4)
   right_run = right_scan.start(passes=2)
   left_run.wait()
   right_run.wait()

For a synchronized change to both beams, include them in the same row on a common calibrated
clock. For different clocks, start the disjoint programs separately.

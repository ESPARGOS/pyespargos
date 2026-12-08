Direction finding from received signals
=======================================

If you can receive WiFi packets from a transmitter, you can estimate its
bearing from the channel estimates in a single packet. For a signal such as
an LTE carrier, use raw IQ and combine several bursts. Both examples below
use one calibrated array. Replace the IP address with that of your board.

Direction from a received WiFi packet
-------------------------------------

Choose a channel with WiFi traffic. This example listens for ten seconds
and prints a bearing for each arrival that MUSIC can resolve. It uses the
internal calibration reference described in :doc:`wifi-reception`.

.. code-block:: python

   from time import monotonic
   from espargos import DirectionEstimator, Pool
   from espargos.csi_processing import get_frequencies_lltf, scale_csi_by_reported_gain

   channel = 5
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=channel, secondary_channel=0)
       rx = pool.wifi
       rx.set_csi_acquisition_config({"acquire_csi_force_lltf": True})
       calibration = pool.calibrate(duration=2)
       states = rx.get_calibration_states()
       estimator = DirectionEstimator(pool.geometry, method="MUSIC")
       frequencies = get_frequencies_lltf(channel)

       def receive(packet):
           csi = rx.apply_calibration(packet, "lltf", calibration=calibration, states=states)
           csi = scale_csi_by_reported_gain(csi, packet.rx_gain, packet.fft_gain)
           # Grid order follows the physical rows and columns of the aperture.
           packet_csi = pool.geometry.in_grid_order(csi[None])[0].T  # (subcarriers, antennas)
           feeds = pool.geometry.in_grid_order(packet.rf_switch_state[None])[0]
           result = estimator.estimate_packets(packet_csi, feeds=feeds, frequencies_hz=frequencies)
           for u, v in result.directions:
               print(f"Horizontal {u:+.2f}, vertical {v:+.2f}")

       rx.frames.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf and not p.is_calibration)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

Each bearing is a pair of normalized *beamspace coordinates* ``(u, v)`` along
the array's horizontal and vertical axes. Broadside is ``(0, 0)`` and visible
directions satisfy :math:`u^2 + v^2 \leq 1`. In the phase coordinates of a
planar array, :math:`\psi_x = (2\pi d_x/\lambda)u` and
:math:`\psi_y = (2\pi d_y/\lambda)v`, where :math:`d_x, d_y` are the antenna
spacings. Normalization gives the same bearing at every frequency. To steer a
transmit beam in that direction, use ``steering.Beamspace.from_coordinates(u, v)``.
If you already have angles, use ``steering.Beamspace.from_angles(azimuth_deg=..., elevation_deg=...)``.

The estimator returns a ``DirectionEstimate``. A reflection can give a second bearing. If MUSIC finds no
unique bearing, inspect ``result.spectrum`` to see which directions fit.

Pass the feed each antenna actually used, especially with random polarization
switching. When the feed selections give enough information to distinguish
horizontal and vertical polarization, ``result.jones`` contains both
components across the scan. To combine several packets from one transmitter,
pass CSI in ``(packets, subcarriers, antennas)`` order and feeds in
``(packets, antennas)`` order to the same estimator.

To keep the calibrated channel for later estimates, wrap it in a
``SpatialMeasurement``. Its ``channel_response`` has one row per RF
frequency and one column per antenna. For example, inside ``receive`` above::

   from espargos import SpatialMeasurement

   measurement = SpatialMeasurement.from_frequency_response(
       packet_csi, frequencies_hz=frequencies, feeds=feeds,
   )
   result = estimator.estimate(measurement, band=0)

Here ``band=0`` selects the first subcarrier. For aligned time-domain IQ,
use ``SpatialMeasurement.from_iq`` as in the burst example below. It keeps
the covariance across antennas. If you also measured a channel response for
the burst, pass it as ``channel_response`` to keep both.

How the array finds a direction
-------------------------------

A wave arriving from a particular direction produces a predictable pattern
of relative phases across the antennas. That pattern is its *steering vector*.
As the trial bearing changes, the tip of the vector traces the *array manifold*.

With two independent transmitters, each snapshot is a different mixture of
two fixed steering vectors. All those mixtures lie in a plane, even when the
array has many antennas. The two leading eigenvectors of the measured
covariance estimate that plane, the *signal subspace*. To recover the
bearings, look for steering vectors that lie close to it.

.. figure:: _static/direction-finding.svg
   :alt: The snapshot cloud lies near a plane. The steering-vector curve crosses it near −16° and +16°. A dotted segment shows how far a trial vector lies above the plane.

   Two simulated arrivals on a three-antenna row. Viewed edge-on, the fitted
   plane becomes a line and the scatter from receiver noise is visible.
   The green dots mark the true bearings. All three scans use the same
   measurements and each curve is scaled to its own peak.

* **Bartlett** measures the average power after aligning the antennas for
  each trial direction. The two arrivals here produce one broad peak.
* **MUSIC** looks for steering vectors with the smallest component
  perpendicular to the plane. The dotted segment is that component.
  It nearly vanishes at both bearings.
* **MVDR (Capon)** weights each component of the trial vector by the inverse
  power of its covariance mode. Components in the quiet noise modes carry
  a large penalty, without requiring an explicit choice of signal rank.

MUSIC estimates the source count by default. If you know how many arrivals to
fit, pass ``source_count`` to ``DirectionEstimator``. Independently,
``spatial_smoothing=False`` disables averaging over translated subarrays.
Smoothing can separate coherent reflections at the cost of a smaller aperture.

On a filled rectangular array, try ``method="Root-MUSIC"`` in the WiFi
example. It fits bearings between grid points and returns their relative
powers in ``result.strengths``. Missing antennas are fine if the remaining
measurements cover a rectangle of at least two rows and two columns.
Root-MUSIC pools the CSI at one representative frequency. If the steering
phase varies appreciably across the band on a large aperture, pass a narrower
slice of both ``packet_csi`` and ``frequencies``.

Averaging raw IQ bursts
-----------------------

Tune to a transmitter at your site and set the gain for its signal level.
This example uses Bartlett to find the strongest direction across the
capture bandwidth. It keeps 32 bursts and estimates the direction from the
latest eight. Those eight bursts form the *covariance window*. Each antenna pair contributes
up to eight bursts of 256 simultaneous samples to one estimate.

.. code-block:: python

   from time import monotonic
   import numpy as np
   from espargos import DirectionEstimator, BeamformingHistory, SpatialMeasurement, Pool

   frequency = 2630e6
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=frequency, sample_rate_hz=20e6,
                      rx_gain=64, output="antenna_r", capture_path="wifi")
       rx = pool.iq
       rx.apply_config({"trigger": {"mode": "interval", "interval_chunks": 16384, "burst_chunks": 1}})
       pool.calibrate()
       correction = rx.cal_correction(256)
       estimator = DirectionEstimator(pool.geometry, method="Bartlett")
       history = BeamformingHistory(size=32)
       u, v = estimator.beamspace_axes
       visible = u[:, None] ** 2 + v[None, :] ** 2 <= 1

       def receive(burst):
           if not rx.calibration_applies_to(burst):
               return
           # The phase and delay correction is tabulated in FFT-shifted bin order.
           spectrum = np.fft.fftshift(np.fft.fft(burst.iq, axis=-1), axes=-1)
           aligned = np.fft.ifft(np.fft.ifftshift(spectrum * correction, axes=-1), axis=-1)
           samples = pool.geometry.in_grid_order(aligned[None])[0]
           measurement = SpatialMeasurement.from_iq(samples, frequency_hz=frequency, phase_reference_id=burst.clock_group)
           history.put(int(burst.source_chunk_index.flat[0]), measurement)
           result = estimator.estimate(history, count=8)
           if result.spectrum is not None:
               power = np.where(visible, result.spectrum, -np.inf)
               i, j = np.unravel_index(power.argmax(), power.shape)
               print(f"Strongest direction: ({u[i]:+.2f}, {v[j]:+.2f})")

       rx.measurements["interval"].subscribe(receive, accept_when=lambda burst: burst.expected_sensors_present)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

Increase ``count`` for a weak stationary source. Averaging the sample
products between antenna pairs reduces the contribution of independent
receiver noise in the cross-correlations while preserving the signal's relative phase. Reduce
``count`` to follow a moving source. Even a noise-only map has a maximum, so a peak alone is insufficient
to detect a transmitter.

If two transmitters occupy different parts of the band, select the bins
for the one you want. For example, to keep baseband offsets from +1 to
+3 MHz at the 20 MSa/s rate above, insert these lines just before computing
``aligned``::

   offsets = np.fft.fftshift(np.fft.fftfreq(spectrum.shape[-1], d=1 / 20e6))
   spectrum[..., (offsets < 1e6) | (offsets > 3e6)] = 0

Use the selected band's RF center (``frequency + 2e6`` here) for
``SpatialMeasurement.from_iq``. Keep a separate history for each clock group
and start a fresh one after recalibrating. For packet measurements, also keep
separate histories for the transmitters you want to locate, as the
:doc:`BLE camera <ble-reception>` does for each advertiser.

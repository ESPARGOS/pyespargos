Direction finding from received signals
=======================================

For WiFi, the array can estimate a bearing from the channel measured in a
single packet. Raw IQ lets you locate signals even when you don’t know their
modulation or packet format. You might be looking for an LTE downlink, a
drone’s FPV video signal, or interference from a microwave oven. If the
signal falls within the array’s receive band, you can compare the waveforms
at several antennas to estimate where it comes from.

Use :ref:`direction-wifi` if you have packet CSI, or :ref:`direction-iq`
for raw samples. Both examples use one ESPARGOS board with its internal
calibration reference enabled. Replace the board address and choose a
channel or frequency with activity at your site.

How the array finds a direction
-------------------------------

At one frequency, a plane wave from a given direction has a predictable
relative phase at each antenna. Those antenna responses form its *steering
vector*. The collection of steering vectors for all trial directions is
the *array manifold*.

Imagine two transmitters sending independent signals. Each simultaneous
sample across the array is a mixture of their two steering vectors. As the
transmitted values change, the mixture changes, but it stays in the plane
spanned by those vectors. Receiver noise scatters the samples around that
plane. The two leading eigenvectors of their covariance estimate the plane,
also called the *signal subspace*.

.. figure:: _static/direction-finding.svg
   :alt: Noisy snapshots lie near a plane. The steering-vector curve crosses that plane at two bearings. MUSIC separates the two peaks that Bartlett merges.

   Two simulated signals arrive at −16° and +16° on a three-antenna row.
   The edge-on view shows the scatter about the fitted plane. In the middle
   panel, the dotted segment measures how far a trial steering vector lies
   from the plane. The right panel shows the resulting peaks, with each
   curve scaled to its own maximum.

* **Bartlett** aligns the antennas for each trial direction and measures
  their combined power. Here its beam is wide enough to cover both arrivals.
* **MUSIC** looks for directions where the steering vector lies close to
  the estimated subspace. The dotted segment becomes short at both bearings.
  **Root-MUSIC** uses the same principle but solves for bearings directly,
  between grid points. It requires a filled rectangular layout with at least
  two rows and two columns.
* **MVDR (Capon)** forms a beam with unit gain in the trial direction and
  minimizes its output power. Away from the sources it can suppress both.
  Looking towards a source forces the beam to pass it, producing a peak.
  Computing the spectrum requires no source count.

With enough independent observations, MUSIC and Root-MUSIC can estimate
how many signal components rise above the noise. Set ``source_count=1`` to fit one arrival. An echo
that stays in a fixed ratio to the direct signal can look like just one
component however many packets you average. Spatial smoothing can help
by comparing shifted copies of a smaller subarray. The SDK enables smoothing
where supported by default. Pass ``spatial_smoothing=False`` to keep the
measured aperture, as the camera demos do. Their **Multipath** switch controls
only source-count estimation.

.. _direction-wifi:

Direction from a WiFi packet
----------------------------

This example requests the legacy long training field (L-LTF) and listens
for ten seconds. For each packet,
:meth:`~espargos.beamforming.DirectionEstimator.estimate_packets` uses the
subcarriers to estimate a bearing. The calibration and reported gain
corrections put the antenna phases and amplitudes on a common scale.

.. code-block:: python

   from time import monotonic
   from espargos import DirectionEstimator, Pool
   from espargos.csi_processing import get_frequencies_lltf, scale_csi_by_reported_gain

   channel = 5
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=channel, secondary_channel=0, input="right")
       rx = pool.wifi
       rx.set_csi_acquisition_config({"acquire_csi_force_lltf": True})
       calibration = pool.calibrate(duration=2)
       states = rx.get_calibration_states()
       estimator = DirectionEstimator(pool.geometry, method="MUSIC", spatial_smoothing=False)
       frequencies = get_frequencies_lltf(channel)

       def receive(packet):
           csi = rx.apply_calibration(packet, "lltf", calibration=calibration, states=states)
           csi = scale_csi_by_reported_gain(csi, packet.rx_gain, packet.fft_gain)
           # Put CSI and feed IDs in the same physical antenna order.
           channel_response = pool.geometry.in_grid_order(csi[None])[0].T
           feeds = pool.geometry.in_grid_order(packet.rf_switch_state[None])[0]
           result = estimator.estimate_packets(channel_response, feeds=feeds, frequencies_hz=frequencies)
           for u, v in result.directions:
               print(f"Horizontal {u:+.2f}, vertical {v:+.2f}")

       rx.frames.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf and not p.is_calibration)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

**Reading the result.** Each bearing in
:class:`~espargos.beamforming.DirectionEstimate` is a pair of normalized
*beamspace coordinates* ``(u, v)``. Broadside is ``(0, 0)``. The front
hemisphere maps to the disk u² + v² ≤ 1. For example, ``(0.5, 0)`` is 30°
from broadside at zero elevation. A planar aperture alone cannot distinguish
the corresponding front and back directions. MUSIC can return a spectrum
with no unique peak. In that case ``result.directions`` is empty and you can
inspect ``result.spectrum``. Root-MUSIC returns fitted directions and their
relative strengths.

**Using several packets.** For one packet the CSI shape is
``(subcarriers, antennas)``, with one feed ID per antenna. For a window, pass CSI as ``(packets, subcarriers, antennas)``
and feed IDs as ``(packets, antennas)`` to ``estimate_packets()``. Group
packets by transmitter and calibrated clock group. Use NaN for missing CSI
and keep each antenna in its original column. MUSIC and MVDR evaluate each
subcarrier at its own RF frequency and combine the directional evidence.
Root-MUSIC pools subcarriers into one covariance at a representative
frequency. On a large aperture, choose a narrower slice if the steering
phase changes appreciably across the band.

For a scan of just one training tone, keep the calibrated channel in a
:class:`~espargos.beamforming.SpatialMeasurement`. Inside the callback, a
Bartlett estimate at the first positive-frequency offset would use::

   from espargos import SpatialMeasurement

   measurement = SpatialMeasurement.from_frequency_response(
       channel_response, frequencies_hz=frequencies, feeds=feeds,
   )
   result = bartlett.estimate(measurement, band=len(frequencies) // 2 + 1)

Create ``bartlett = DirectionEstimator(pool.geometry, method="Bartlett")``
once before subscribing.

**Polarization.** One fixed feed measures only one polarization component on
an upright board. With random feeds, antennas can sample both components
across a run of packets. Overlap matters. If all antennas switch feeds
together, no packet measures the relative phase between the feeds. When
the observations sufficiently constrain the polarization, ``result.jones``
gives the relative
horizontal and vertical complex amplitudes at each scan direction.

.. _direction-iq:

Direction from raw IQ bursts
----------------------------

For a weak stationary source, accumulate the products of simultaneous
samples at pairs of antennas. The common phase of a burst cancels in
each product, so the bursts can have gaps between them. Independent
receiver noise averages down in the cross-correlations. A longer history
helps with a weak signal but also includes older positions of a moving source.

Set ``frequency`` to the RF center of the signal you want to locate. The
example prints the strongest direction in the selected bandwidth.
Each interval burst contains one chunk of 256 samples per antenna. A
:class:`~espargos.beamforming.BeamformingHistory`
with room for eight bursts contributes up to 2048 sample pairs to each entry
of the covariance matrix.

.. code-block:: python

   from time import monotonic
   import numpy as np
   from espargos import BeamformingHistory, DirectionEstimator, Pool, SpatialMeasurement

   frequency = 2450e6
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", capture_path="wifi", frequency_hz=frequency,
                      sample_rate_hz=20e6, rx_gain=64, input="right")
       rx = pool.iq
       rx.apply_config({"trigger": {"mode": "interval", "interval_chunks": 16384, "burst_chunks": 1}})
       pool.calibrate()
       correction = rx.cal_correction(256)
       estimator = DirectionEstimator(pool.geometry, method="Bartlett")
       history = BeamformingHistory(size=8)
       u, v = estimator.beamspace_axes
       visible = u[:, None] ** 2 + v[None, :] ** 2 <= 1

       def receive(burst):
           if not rx.calibration_applies_to(burst):
               return
           # The phase and delay correction uses FFT-shifted bin order.
           spectrum = np.fft.fftshift(np.fft.fft(burst.iq, axis=-1), axes=-1)
           aligned = np.fft.ifft(np.fft.ifftshift(spectrum * correction, axes=-1), axis=-1)
           samples = pool.geometry.in_grid_order(aligned[None])[0]
           measurement = SpatialMeasurement.from_iq(samples, frequency_hz=frequency,
                                                    phase_reference_id=burst.clock_group)
           history.put(burst.id, measurement)
           result = estimator.estimate(history)
           if result.spectrum is not None:
               power = np.where(visible, result.spectrum, -np.inf)
               i, j = np.unravel_index(power.argmax(), power.shape)
               print(f"Strongest direction: ({u[i]:+.2f}, {v[j]:+.2f})")

       rx.measurements["interval"].subscribe(receive, accept_when=lambda b: b.expected_sensors_present)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

A map of receiver noise also has a strongest pixel. Look for a bearing that
persists across independent captures. A reflection can have a stable bearing
of its own, and diffuse emissions may spread power over several directions. To compare integration times using the
same data, call ``estimator.estimate(history, count=2)`` for the newest two
bursts and ``estimator.estimate(history)`` for all eight.

If another transmitter dominates part of the capture bandwidth, select the
frequencies of interest before forming the covariance. For example, to keep
only +1 to +3 MHz relative to the tuned frequency, insert the following lines
before computing ``aligned`` and use ``frequency + 2e6`` as the RF frequency
in ``from_iq()``::

   offsets = np.fft.fftshift(np.fft.fftfreq(spectrum.shape[-1], d=1 / 20e6))
   spectrum[..., (offsets < 1e6) | (offsets > 3e6)] = 0

Start a fresh history after retuning or recalibrating. With multiple boards,
combine complex measurements only within one calibrated :doc:`clock group
<clock-groups>`. Two independent arrays can still estimate bearings from the
same transmitter separately.

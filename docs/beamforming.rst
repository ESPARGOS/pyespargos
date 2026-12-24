Direction finding
=================

A radio wave reaches the antennas of an array at slightly different times.
The time differences depend on the direction the wave comes from, and they
show up as phase differences between the antennas. Direction finding works
backwards from the measured phases to the direction.

ESPARGOS gives you two kinds of data for this. In WiFi mode, the CSI of a
single packet is enough to estimate where the packet came from. In IQ mode
you get the raw samples, so you can locate a signal without knowing its
modulation or packet format. That could be an LTE downlink, the video link
of a drone or the interference from a microwave oven, as long as the signal
lies in the receive band of the array.

This page first explains the estimation methods and then shows an example
for each kind of data, :ref:`direction-wifi` and :ref:`direction-iq`. Both
examples use one calibrated ESPARGOS board. Replace the board address and
choose a channel or frequency with activity at your site.

How the array finds a direction
-------------------------------

For a given frequency and direction, we know which phase a plane wave has
at each antenna relative to the others. These phases, written as one
complex number per antenna, are the *steering vector* of that direction.
The steering vectors of all directions we want to test form the *array
manifold*.

Imagine two transmitters sending independent signals from fixed directions.
One sample taken at all antennas at the same time is a *snapshot*. Without
noise, each snapshot is a weighted sum of the two steering vectors. The
weights change from snapshot to snapshot, but the vectors span the same
plane, called the *signal subspace*. Receiver noise scatters the snapshots
around this plane. We estimate it from the two dominant eigenvectors of
the sample covariance matrix.

.. figure:: _static/direction-finding.svg
   :width: 100%
   :alt: A trial steering vector points above the fitted signal plane. Bartlett shows one broad peak, while MVDR and MUSIC resolve arrivals at −17° and +17°.

   Left, the dots show snapshots and the green plane shows the estimated
   signal subspace. The arrow points to a trial steering vector on the blue
   array manifold. The dashed segment marks its distance :math:`d` from
   the plane. This is a three-dimensional illustration. Each snapshot
   contains one complex value per antenna.

   Right, the dotted lines mark the two simulated arrivals at −17° and +17°.
   All three methods use the same 48 snapshots from three antennas spaced
   6 cm apart at 2.45 GHz, with 15 dB SNR per source at each antenna.
   Each curve is in decibels relative to its own peak.

The SDK offers four methods:

* **Bartlett** is the classic beamformer. It points a receive beam in one
  direction after another and measures the power received from each. To
  point the beam, it shifts the phase of every antenna signal so that a
  wave from that direction adds up in phase, and then sums the signals. In
  the figure, the beam is so wide that the two arrivals merge into one
  peak. A strong arrival also shows up in the sidelobes of the beam.
  ``DirectionEstimator(..., method="Bartlett", taper="chebyshev", sidelobe_db=30)``
  lowers them at the cost of a wider main lobe. ``taper="hamming"`` is the
  second choice.
* **MUSIC** looks for directions whose steering vector lies close to the
  estimated subspace. As the arrow follows the blue curve, the distance
  :math:`d` reaches a minimum near each arrival. Plotting :math:`1/d^2`
  gives the two sharp peaks in the figure.
* **Root-MUSIC** uses the same principle but solves for the bearings
  directly, so the result is not limited to grid points. It requires a
  filled rectangular layout with at least two rows and two columns.
* **MVDR (Capon)** forms a beam with unit gain in the trial direction and
  otherwise minimizes the output power. Away from the sources it can
  suppress both of them. When it looks at a source, it has to let that
  source through, which produces a peak. MVDR does not need to know the
  number of sources.

The figure shows the spectra before subtracting their minima and uses
MVDR without diagonal loading. For peak finding, the SDK subtracts the
minimum of each MUSIC and MVDR scan and uses :math:`1/d` for MUSIC.
These changes preserve the peak locations. The default MVDR diagonal
loading can change the shape and location of the peaks.

MUSIC and Root-MUSIC need the number of sources. With enough independent
observations they can estimate it from the data. Set ``source_count=1`` to
fit a single arrival.

Reflections are a special case. An echo that keeps a fixed amplitude and
phase relative to the direct signal looks like one component together with
it, no matter how many packets you average. Spatial smoothing helps here.
It compares shifted copies of a smaller subarray, at the cost of
resolution. The SDK enables smoothing by default where the layout supports
it. Pass ``spatial_smoothing=False`` to keep the full aperture, as the
camera demos do. Their **Several directions** switch only controls the estimation of
the source count.

.. _direction-wifi:

Direction from a WiFi packet
----------------------------

This example requests CSI from the legacy long training field (L-LTF) and
listens for ten seconds. For each packet,
:meth:`~espargos.beamforming.DirectionEstimator.estimate_packets` estimates
a bearing from all subcarriers. Before that, the calibration removes the
phase offsets between the sensors, and ``scale_csi_by_reported_gain()``
removes their different receiver gains.

.. code-block:: python

   from time import monotonic
   from espargos import DirectionEstimator, Pool, WiFiReference
   from espargos.wifi.processing import get_frequencies_lltf, scale_csi_by_reported_gain

   channel = 5
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=channel, secondary_channel=0, feed="antenna_r",
                      csi_acquisition={"acquire_csi_force_lltf": True})
       rx = pool.wifi
       pool.calibrate(WiFiReference(duration=2))
       estimator = DirectionEstimator(pool.geometry, method="MUSIC", spatial_smoothing=False)
       frequencies = get_frequencies_lltf(channel)

       def receive(packet):
           csi = rx.apply_calibration(packet, "lltf")
           csi = scale_csi_by_reported_gain(csi, packet.rx_gain, packet.fft_gain)
           # Put CSI and feed IDs in the same physical antenna order.
           channel_response = pool.geometry.in_grid_order(csi[None])[0].T
           feeds = pool.geometry.in_grid_order(packet.rf_switch_state[None])[0]
           result = estimator.estimate_packets(channel_response, feeds=feeds, frequencies_hz=frequencies)
           for u, v in result.directions:
               print(f"Horizontal {u:+.2f}, vertical {v:+.2f}")

       rx.measurements.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf and not p.is_calibration)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

**Reading the result.** Each bearing in
:class:`~espargos.beamforming.DirectionEstimate` is a pair of normalized
*beamspace coordinates* ``(u, v)``. Straight ahead is ``(0, 0)``, and the
front hemisphere maps to the disk u² + v² ≤ 1. For example, ``(0.5, 0)``
is 30° to the side at zero elevation. If the MUSIC spectrum has
no unique peak, ``result.directions`` is empty and you can inspect
``result.spectrum`` instead. Root-MUSIC returns fitted directions and their
relative strengths.

**Using several packets.** For one packet the CSI has the shape
``(subcarriers, antennas)``, with one feed ID per sensor. To evaluate
several packets together, pass the CSI as ``(packets, subcarriers, antennas)``
and the feed IDs as ``(packets, antennas)`` to ``estimate_packets()``. Only
combine packets from the same transmitter and the same calibrated clock
group. Use NaN for missing CSI and keep each sensor in its original column.

MUSIC and MVDR evaluate each subcarrier at its own RF frequency and then
combine the spectra. Root-MUSIC pools the subcarriers into one covariance
matrix at a single representative frequency. On a large aperture, the
steering phase can change noticeably across the band. Pass fewer
subcarriers in that case.

**Using a single subcarrier.** Put the calibrated channel into a
:class:`~espargos.beamforming.SpatialMeasurement` and select a band. Inside
the callback, a Bartlett estimate on the first subcarrier above the carrier
looks like this::

   from espargos import SpatialMeasurement

   measurement = SpatialMeasurement.from_frequency_response(
       channel_response, frequencies_hz=frequencies, feeds=feeds,
   )
   result = bartlett.estimate(measurement, band=len(frequencies) // 2 + 1)

Create ``bartlett = DirectionEstimator(pool.geometry, method="Bartlett")``
once before subscribing.

**Polarization.** With a fixed feed, each sensor measures only one
polarization component of the wave. With ``feed="random"``, the sensors
switch feeds from packet to packet and sample both components over time.
The sensors must not all switch together, because then no packet contains
both feeds and their relative phase stays unknown. When the packets
contain enough of both, ``result.jones`` gives the relative horizontal and
vertical complex amplitudes at each scan direction.

.. _direction-iq:

Direction from raw IQ bursts
----------------------------

Raw IQ has no training sequence to compare against. Instead, we correlate
the sensors with each other. For every pair of sensors, multiply the
samples taken at the same time and average the products. The result is the
covariance matrix that the methods above work on.

The unknown phase of a burst is the same at all sensors and cancels in
each product. The bursts therefore do not have to be contiguous. The noise
of different receivers is independent and averages out, so a weak source
becomes visible with enough samples. A longer history helps with weak
signals, but for a moving source it also mixes in older positions.

Set ``frequency`` to the center frequency of the signal you want to locate.
The example prints the strongest direction within the captured bandwidth.
Each burst contains one chunk of 256 samples per sensor. A
:class:`~espargos.beamforming.BeamformingHistory` with room for eight
bursts therefore averages up to 2048 products for each entry of the
covariance matrix.

.. code-block:: python

   from time import monotonic
   import numpy as np
   from espargos import BeamformingHistory, DirectionEstimator, Pool, SpatialMeasurement

   frequency = 2450e6
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", capture_path="wifi", frequency_hz=frequency,
                      sample_rate_hz=20e6, rx_gain=64, feed="antenna_r",
                      trigger={"mode": "interval", "interval_chunks": 16384, "burst_chunks": 1})
       rx = pool.iq_rx
       pool.calibrate()
       estimator = DirectionEstimator(pool.geometry, method="Bartlett")
       history = BeamformingHistory(size=8)
       u, v = estimator.beamspace_axes
       visible = u[:, None] ** 2 + v[None, :] ** 2 <= 1

       def receive(burst):
           reference = rx.reference_id(burst)
           if reference is None:
               return
           aligned = rx.apply_calibration(burst)
           samples = pool.geometry.in_grid_order(aligned[None])[0]
           measurement = SpatialMeasurement.from_iq(samples, frequency_hz=frequency,
                                                    phase_reference_id=reference)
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

The example always prints a direction, even when it only receives noise,
because a noise map has a strongest pixel too. Trust a bearing only if it
stays the same across independent captures. Keep in mind that a reflection
can have a stable bearing of its own and that a diffuse source spreads its
power over several directions. To compare averaging times on the same
data, call ``estimator.estimate(history, count=2)`` for the newest two
bursts and ``estimator.estimate(history)`` for all eight.

If another transmitter dominates part of the captured bandwidth, filter
the samples before forming the covariance. For example, to keep only the
range from +1 to +3 MHz relative to the tuned frequency, compute
``aligned`` from a masked spectrum and use ``frequency + 2e6`` as the RF
frequency in ``from_iq()``::

   spectrum = np.fft.fftshift(np.fft.fft(burst.iq, axis=-1), axes=-1)
   offsets = np.fft.fftshift(np.fft.fftfreq(spectrum.shape[-1], d=1 / 20e6))
   spectrum[..., (offsets < 1e6) | (offsets > 3e6)] = 0
   spectrum = rx.apply_calibration(burst, spectrum=spectrum)
   aligned = np.fft.ifft(np.fft.ifftshift(spectrum, axes=-1), axis=-1)

Start a fresh history after retuning or recalibrating. ``rx.reference_id(burst)``
changes when the phase reference does. With several boards, only combine
samples within one calibrated :doc:`clock group <clock-groups>`. Two
independent arrays can still each estimate a bearing to the same
transmitter.

Building blocks for your own estimator
--------------------------------------

:class:`~espargos.beamforming.DirectionEstimator` covers the common cases.
The functions it is built from are available in ``espargos.algorithms`` if
you want to compute a spectrum from your own covariance matrix. The
example scans a 2 × 4 board with MUSIC and MVDR. ``samples`` holds the
calibrated signals with shape ``(8, snapshots)``, in row-major sensor
order as returned by ``geometry.in_grid_order()``:

.. code-block:: python

   from espargos.algorithms.beamforming import (
       music_spectrum, mvdr_spectrum, steering_vectors_2d,
   )

   steering = steering_vectors_2d(2, 4, 64, 32, frequency_hz=2.437e9)
   covariance = samples @ samples.conj().T / samples.shape[1]
   music = music_spectrum(covariance, steering, source_count=1)   # (64, 32)
   mvdr = mvdr_spectrum(covariance, steering)

The same module holds the functions that transmit beam steering uses, see
:ref:`Steer one or more beams <iq-transmission-beam-direction>`: ``steering_vector()`` for
arbitrary sensor positions, ``taper_window()``, ``mvdr_weights()`` and
``array_pattern()``. ``steering_vectors_2d()`` and ``bartlett_fft_2d()``
accept the same ``taper`` arguments as the estimator.

With ``frequency_hz``, the grid spans the visible directions from −1 to 1,
azimuth first. Estimated directions are seen from the front of the array:
positive values point to its right and down. A
:class:`~espargos.steering.Beamspace` direction for transmitting looks
outward from the array and has the opposite sign on both axes. Path delays
are estimated with the same methods, see :doc:`delay-estimation`.

For polarization, ``espargos.fit_polarized_wave(measurement, steering,
response)`` scans a measurement with mixed feeds for one source and
returns its direction and complex horizontal and vertical amplitudes.
It returns ``None`` when too few feeds were observed.

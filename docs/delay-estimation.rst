Path delay estimation
=====================

A radio signal usually reaches a receiver over several paths: the direct
one and reflections from walls, the floor or furniture. Each path takes a
different time. A delay shows up in the frequency domain as a phase that
changes linearly with frequency, and the longer the delay, the faster the
phase turns. Delay estimation works backwards from the measured phases over
frequency to the delays of the paths.

Any measurement of the channel at several frequencies can be used. WiFi
CSI has one value per subcarrier. The same holds for the pseudo-CSI of the
WiFi IQ and Bluetooth LE modes, and for the spectrum of an IQ capture
divided by the spectrum of the transmitted signal.

Path delays are the basis for ranging, for the time differences of arrival
between arrays, and for telling the direct path from its reflections.

This page explains the estimation methods and then shows an example with
WiFi packets on one calibrated ESPARGOS board.

How delays are resolved
-----------------------

The problem has the same structure as :doc:`direction finding <beamforming>`.
There, a direction is a phase pattern over the antenna positions. Here, a
delay is a phase pattern over the frequencies. The steering vector of a
delay holds the phase of that path at every frequency, and the same four
methods apply:

* **Bartlett** correlates the measurement with the steering vector of each
  trial delay. It is the inverse Fourier transform of the channel. Two
  paths merge when their delays differ by less than about one over the
  bandwidth, which is 50 ns for a 20 MHz channel. ``taper="chebyshev"`` or
  ``"hamming"`` lowers the sidelobes of a strong path at the cost of a
  wider peak.
* **MVDR (Capon)** suppresses the other paths while it looks at one delay.
  It gives narrower peaks than Bartlett and keeps the power scale.
* **MUSIC** looks for delays whose steering vector fits the signal
  subspace. It separates paths well below the bandwidth limit and returns
  the delays of the peaks.
* **Root-MUSIC** solves for the delays directly, so the result is not
  limited to grid points. It needs uniformly spaced frequencies.

MVDR, MUSIC and Root-MUSIC work on a covariance matrix. To separate
several paths, the matrix must be built from independent looks at the same
delays, in which the paths appear with different relative phases. There
are two sources of such looks:

* **Sub-bands.** A window of neighbouring frequencies is moved across the
  band, and every position counts as one look. This works with a single
  antenna and a single packet. The window is shorter than the band, which
  costs some resolution. By default it covers 60 % of the band.
* **Antennas.** The paths arrive at each antenna of an array with the same
  delays but different phases. Passing all antennas as looks is the best
  use of an array for this purpose.

Several packets only help when they are aligned in time. A receiver
detects every packet at a slightly different instant, so the absolute
delay jumps from packet to packet by hundreds of nanoseconds.
Within one packet, the calibrated CSI of all sensors in a
:doc:`clock group <clock-groups>` refers to the same instant.

Delays from WiFi packets
------------------------

The example requests CSI from the legacy long training field (L-LTF) and
listens for ten seconds. For each packet it passes the eight sensors of
the board as eight looks and prints the delay and power of every path.
Replace the board address and choose a channel with activity at your site.

.. code-block:: python

   from time import monotonic
   from espargos import DelayEstimator, Pool, WiFiReference
   from espargos.wifi.processing import get_frequencies_lltf, scale_csi_by_reported_gain

   channel = 5
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=channel, secondary_channel=0, feed="antenna_r",
                      csi_acquisition={"acquire_csi_force_lltf": True})
       rx = pool.wifi
       pool.calibrate(WiFiReference(duration=2))
       estimator = DelayEstimator(get_frequencies_lltf(channel), method="Root-MUSIC")

       def receive(packet):
           csi = rx.apply_calibration(packet, "lltf")
           csi = scale_csi_by_reported_gain(csi, packet.rx_gain, packet.fft_gain)
           looks = csi.reshape(-1, csi.shape[-1])   # (sensors, subcarriers)
           result = estimator.estimate(looks)
           print(", ".join(f"{delay * 1e9:+.0f} ns ({power:.2g})"
                           for delay, power in zip(result.delays, result.strengths)))

       rx.measurements.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf and not p.is_calibration)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

**Reading the result.** :class:`~espargos.delays.DelayEstimate` lists the
paths with the strongest first. ``delays`` are in seconds and ``strengths``
are the path powers. The delays are relative to the instant at which the
receiver detected the packet, so their absolute value changes from packet
to packet. The differences between the paths of one packet are meaningful,
and so are the differences between sensors or boards. The earliest of the
strong paths is usually the direct one. With Bartlett, MVDR and MUSIC,
``result.spectrum`` holds the power over ``estimator.delay_axis``.

**Choosing the delay range.** A frequency spacing of ``Δf`` leaves delays
ambiguous by multiples of ``1 / Δf``, which is 3.2 µs for WiFi. The
spectrum covers this whole range around zero by default. To look closer,
pass a range and a resolution::

   estimator = DelayEstimator(frequencies, method="MUSIC",
                              delay_range_s=(-100e-9, 400e-9), resolution=500)

**Number of paths.** By default the estimator decides how many paths the
measurement supports. Real channels contain many weak reflections, so it
ignores components more than 20 dB below the strongest one. Pass
``source_count=2`` to fix the number.

**Per antenna.** To get one delay per sensor, call ``estimate()`` with the
CSI of that sensor alone, shape ``(subcarriers,)``. Sub-bands then supply
the looks.

Other frequency axes
--------------------

``frequencies_hz`` describes the last axis of the input. It can be the
absolute frequencies or offsets from the carrier. For HT and HE CSI, take
the frequencies from ``get_frequencies_ht20()``, ``get_frequencies_ht40()``
or ``get_frequencies_he20()``.

Leave unused subcarriers, such as a gap between two channels, out of both
the frequencies and the data. The estimator finds the gaps from the
frequencies and does not move a sub-band window across them. Mark values
that are missing in single captures with NaN. A frequency that is missing in
every capture belongs to the unused ones.

Frequencies without a common spacing also work, for example the tones of
a multitone signal at irregular offsets. The transmitter has to send all of
them without retuning, because retuning changes its phase and breaks the
relation between the frequencies. Sub-bands are not available then, so the
looks have to come from antennas or aligned packets. Bartlett, MVDR and
MUSIC support this case.

The functions that the estimator is built from are in
``espargos.algorithms.delay_estimation``, next to the direction finding
functions in ``espargos.algorithms.beamforming`` that they share code with.

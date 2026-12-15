What calibration is
===================

An antenna array finds the direction of a signal by comparing its phase
at the individual antennas. A wave from the side reaches one antenna a
little earlier than its neighbour, and that small time difference shows up
as a phase difference between the two received signals. Steering a
transmit beam works the same way in reverse.

Since each ESPARGOS sensor has its own frequency synthesizer, filters
and signal paths, the measured phase difference also contains a contribution
from the receivers. To separate the two contributions, we first have to
ensure that the relative phase of the receivers remains stable during the
measurement.

**A shared clock.** Even a small frequency difference causes the relative
phase to drift. The eight sensors of one board therefore share a clock.
Several boards can share the same clock via their SYNC ports. We call the
resulting set of boards a :doc:`clock group <clock-groups>`. Within the
SDK, each clock group is calibrated independently.

**A common reference signal.** Even if two oscillators operate at exactly
the same frequency, their phases need not coincide. The controller
therefore distributes a reference signal via the REF network. By comparing
the received signals and accounting for the path delays of the traces and
cables, we obtain the relative receiver offsets. The phase of the source
itself is common to all receivers and cancels in the comparison.

The accuracy of this correction depends on how well we know the reference
path. For example, an error in the cable delay becomes an error in the
receive correction. The antenna feeds can also introduce offsets that the
reference signal never passes through. You can measure these offsets over
the air and store them as an :ref:`installation residual <installation-residual>`.
See :doc:`combined-arrays` for the cable settings when using several boards.

The four offsets
----------------

We distinguish four timing and phase offsets between two radios.

.. list-table::
   :header-rows: 1
   :widths: 12 32 56

   * - Offset
     - Meaning
     - Effect
   * - CFO
     - Carrier frequency offset
     - The relative carrier phase drifts over time.
   * - SFO
     - Sampling frequency offset
     - The sample grids drift apart over time.
   * - STO
     - Sampling time offset
     - The sample grids start at different times.
   * - CPO
     - Carrier phase offset
     - The carriers have different phases even at the same frequency.

A shared clock removes relative CFO and SFO between sensors at the same
carrier frequency and sample rate, including across connected arrays.
An external transmitter can still have a frequency offset.

STO and CPO remain. Two receivers can report different phases for the same
signal, and identical samples can leave two transmitters at different times.
We calibrate these differences to estimate directions and form transmit beams,
using WiFi reference packets or broadband IQ pilots.

Phase, delay and amplitude
--------------------------

We choose one sensor as the reference. For the same input, we model another
sensor's complex baseband signal as

.. math::

   y(t) = g\,e^{j\phi} x(t-\tau),

where :math:`g > 0` is the relative gain, :math:`\phi` is the carrier phase
offset (CPO), and :math:`\tau` is the relative delay, including the sampling
time offset (STO).
Positive :math:`\tau` means that the signal arrives later.

.. figure:: _static/calibration-offsets.svg
   :alt: A complex sample rotated by 45 degrees, a unit impulse delayed by 10 ns, and the resulting relative phase across frequency before and after correction.

   Phase rotation and delay for :math:`g=1`, :math:`\phi=45^\circ` and
   :math:`\tau=10\,\mathrm{ns}`. Correcting the phase removes the constant
   offset. Correcting the delay also removes the slope across frequency.

Using :math:`X(f)=\int x(t)e^{-j2\pi ft}\,dt`, we obtain the relative response

.. math::

   H(f) = \frac{Y(f)}{X(f)}
        = g\,e^{j(\phi-2\pi f\tau)},
   \qquad
   \angle H(f) = \phi-2\pi f\tau \pmod{2\pi}.

Here :math:`f` is the **frequency offset from the carrier**.
The phase intercept at :math:`f=0` gives :math:`\phi`, and the slope is
:math:`-2\pi\tau`. In the example, correcting only the 45° offset leaves
an error of −72° at :math:`f=20\,\mathrm{MHz}`.

We correct both terms by multiplying by

.. math::

   C(f) = e^{-j\phi} e^{+j2\pi f\tau},
   \qquad C(f)Y(f) = gX(f).

The gain :math:`g` remains. ESPARGOS corrects relative phase and delay. It
does not equalize receiver gains, transmit power or antenna patterns.

Calibration levels
------------------

Which of these differences do we actually have to measure? For example,
to estimate the angle of arrival of a WiFi packet, we do not need to
know anything about the transmit chains of the array. Conversely, when
using an uplink pilot to calculate downlink precoding weights, we need
to know how the transmit and receive responses are related.

We follow the phase calibration terminology of Larsson and Vieira in
`Phase Calibration of Distributed Antenna Arrays
<https://arxiv.org/html/2304.05144v1>`_ (Sections II and III).
For wideband signals the SDK checks the corresponding delays as well.

.. list-table::
   :header-rows: 1
   :widths: 12 46 42

   * - Level
     - What is known
     - What it enables
   * - FR
     - Relative receive-chain phases
     - Receive beamforming and angle estimation using array geometry
   * - FT
     - Relative transmit-chain phases
     - Transmit beams in a chosen physical direction
   * - R
     - Phase of each TX/RX response ratio up to one common offset
     - Derive transmit weights from a received pilot using reciprocity
   * - F
     - FR and FT, plus the TX–RX phase relationship within each sensor
     - A common phase reference for reception and transmission

.. figure:: _static/calibration-levels.svg
   :alt: F implies FR plus FT, which in turn provides FR, FT and R. Arrows point from more information to less information.

   Each column of dots represents one antenna. Following Larsson and Vieira,
   :math:`r_i` and :math:`t_i` denote its receive and transmit phasor angles.
   Solid lines indicate known differences between these angles. Dashed
   lines denote the phase :math:`-(t_i+r_i)` of the TX/RX response ratio,
   known up to an offset common to all antennas. Arrows indicate which
   levels follow for the same antennas and settings.

The distinction between ``FR`` plus ``FT`` and ``F`` is the phase
between the two references. With separate references we can already
compare the TX/RX ratios of any two antennas, since the unknown offset
cancels. This explains the arrow to ``R``. It assumes that both chains
of each antenna have been characterized.

The SDK also distinguishes **F-delay**. For example, even after aligning
the receivers with one another and the transmitters with one another, we
still need to know the hardware delay between the two sides to place zero
on a radar's range axis. F-delay provides this delay for every TX–RX pair
without requiring a known carrier phase between the two sides.

See :doc:`calibration-procedures` to choose a measurement and
:ref:`check which levels it provides <calibration-levels>`.

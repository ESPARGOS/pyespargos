What calibration is
===================

An antenna array finds the direction of a signal by comparing its phase
at the individual antennas. A wave from the side reaches one antenna a
little earlier than its neighbour, and that small time difference shows up
as a phase difference between the two received signals. Steering a
transmit beam works the same way in reverse.

The comparison only works if the phase differences come from the wave and
not from the receivers. Each ESPARGOS sensor is a separate radio with its
own frequency synthesizer, filters and signal paths, so two sensors report
different phases even for exactly the same input. Calibration measures these
differences so that they can be removed from the measurements.

Two things have to be in place for that.

**A shared clock.** Radios with independent clocks drift against each
other all the time, and no single measurement can remove a drift. The
eight sensors of a board share one clock. Several boards share one when
you connect their SYNC ports. Sensors on the same clock form a
:doc:`clock group <clock-groups>`. Phase can only be calibrated and
compared within a clock group. Boards in different clock groups can be
used side by side, but each group has its own calibration, and the phase
between the groups stays unknown.

**A common reference signal.** The clock stops the drift, but each sensor
still has a fixed phase and delay of its own. To measure them, the
controller sends a known signal to all sensors over the reference network
(REF), a set of traces and cables of known length. What each sensor
receives, minus the known path delay, is its own offset.
:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` performs
this measurement, see :doc:`calibration`.

The rest of this page describes the offsets, the model the SDK fits to
them, and the ways of measuring them for reception and transmission.

The four offsets
----------------

Two radios can disagree in four ways:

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

The paper `Phase Calibration of Distributed Antenna Arrays
<https://arxiv.org/html/2304.05144v1>`_ by Larsson and Vieira (2023) is a good
first overview of array calibration. We use the names from its Sections II
and III for what a calibration tells us about a set of sensors. This
documentation calls them **calibration levels**:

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
     - Relative TX/RX relationships between sensors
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
   levels follow from a given calibration for the same sensors and settings.

The SDK uses these names for the levels a selection of sensors has reached:
``"FR"``, ``"FT"``, ``"R"`` and ``"F"``. It adds the level ``"F-delay"``,
which is F restricted to delay: the delay from every transmitter to every receiver is
known, but the carrier phase between the two sides is not. That is enough to
place zero on a radar's range axis.
:meth:`selection.require_calibration("FR+FT") <espargos.pool.SensorSelection.require_calibration>`
checks a level and
:meth:`selection.calibration_provides() <espargos.pool.SensorSelection.calibration_provides>`
lists the reached ones, see :ref:`calibration-levels`.

How to measure calibration
--------------------------

Receive calibration
~~~~~~~~~~~~~~~~~~~

The controller sends a reference through the REF network.
We measure it at the sensors and subtract the modeled cable and distribution
delays to obtain **FR calibration**. WiFi uses reference packets, IQ uses a
broadband signal.

Combined arrays need a shared clock, a common RF reference and the correct
cable lengths. See :doc:`combined-arrays` for wiring and configuration.

Transmit calibration
~~~~~~~~~~~~~~~~~~~~

We can measure the transmit offsets in two ways. In both cases, we start with
receive calibration.

.. figure:: _static/calibration-paths.svg
   :alt: Forward reference calibration followed by controller-monitor measurements or reciprocal sensor pilot exchanges

   Arrows show calibration signals. The shared clock and control connections
   are omitted.

**Controller monitor.** Sensors transmit pilots back through REF to the
controller, whose radio receives them. Its response is common to all measurements. Subtracting
the modeled REF delays gives the relative TX phase and delay. This needs a
bidirectional RF path.

.. warning::

   Aperture kits use a unidirectional amplifier-splitter in the REF network,
   so we cannot use controller-monitor TX calibration with these kits. Use
   reciprocal sensor calibration instead.

**Reciprocal sensor links.** Sensors exchange pilots in both directions,
either over the air or through coupling between REF ports. Comparing the two
directions cancels the coupling, provided it is reciprocal and stable during
the measurement. After removing the measured RX response, we obtain the
relative TX response. The selected sensors need enough usable links to connect
them. The procedure tries additional reference sensors if needed and validates
the result with fresh captures.

Both measurements start with forward REF receive calibration and provide **FR + FT**.
That is enough for receive processing and geometric transmit steering.

TX–RX link
~~~~~~~~~~

FR and FT leave open how the transmitters relate to the receivers. To measure
it, a transmitter sends a pilot to a receiver over a path whose delay is
known. What the receiver measures, minus the path, is the delay of the
transmit chain plus the receive chain. Together with FR and FT, one such
measurement relates every transmitter to every receiver in delay. This is
level **F-delay**. The carrier phase of the path is not known, so the common
carrier-phase offset between TX and RX remains unknown and level **F** is not
reached. A path with known phase would provide it.

From measurements to levels
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Every measurement above gives delays and phases of receive and transmit
chains, either relative to a common reference or as a relation between
particular sensors. The SDK stores the measurements and solves the chain
values from all of them by weighted least squares. A level holds when the
measurements determine the quantity it names. Measurements of different
sensor selections therefore add up. :doc:`calibration-solver` explains this
with a worked example.

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Measurement
     - :ref:`Procedure <calibration-procedures>` and level
   * - Reference to the receivers
     - ``WiFiReference``, ``WiFiIQReference``, ``BLEReference`` and
       ``IQReference`` give FR.
   * - Controller monitor
     - ``IQMonitor`` gives FT, and FR for the selected receivers.
   * - Reciprocal sensor links
     - ``IQReciprocity`` gives FT, and FR for the selected receivers.
   * - Transmitter to receiver over a known path
     - ``IQTxRxLink`` and ``WiFiTxRxLink`` give F-delay.

R on its own and the phase part of F have no built-in procedure. The stored
records can express both, see :ref:`calibration-relations`.

Accuracy depends on the reference-path model. A wrong cable delay becomes a
calibration error, and differences between the REF and antenna routes can
leave residual offsets. Measure those offsets once over the air and store
them in the layout file as an :ref:`installation residual <installation-residual>`.
The pool adds it to every measured receive correction.

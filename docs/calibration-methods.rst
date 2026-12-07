How calibration works
=====================

A shared clock keeps ESPARGOS sensors in step, but their radio chains still
add different phases and delays. Calibration measures these differences.
We distinguish four kinds of offset:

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

We choose one antenna as the reference. For the same input, we model another
antenna's complex baseband signal as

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

The gain :math:`g` remains: ESPARGOS corrects relative phase and delay, but
does not equalize receiver gains, transmit power or antenna patterns.

The calibration types
---------------------

The paper `Phase Calibration of Distributed Antenna Arrays
<https://arxiv.org/html/2304.05144v1>`_ by Larsson and Vieira (2023) is a good
first overview of array calibration. We use their terminology from Sections II
and III to distinguish the following calibration types:

.. list-table::
   :header-rows: 1
   :widths: 12 46 42

   * - Type
     - What is known
     - What it enables
   * - FR
     - Relative receive-chain phases
     - Receive beamforming and angle estimation using array geometry
   * - FT
     - Relative transmit-chain phases
     - Transmit beams in a chosen physical direction
   * - R
     - Relative TX/RX relationships between antennas
     - Derive transmit weights from a received pilot using reciprocity
   * - F
     - FR and FT, plus the TX–RX phase relationship within each antenna
     - A common phase reference for reception and transmission

.. figure:: _static/calibration-types.svg
   :alt: F implies FR plus FT, which in turn provides FR, FT and R. Arrows point from more information to less information.

   An arrow means that the starting calibration also provides the information
   of the type it points to, for the same antennas and operating configuration.
   The reverse does not generally hold.

How to measure calibration
--------------------------

Receive calibration
~~~~~~~~~~~~~~~~~~~

The controller sends a reference through the REF distribution network.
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
controller's receiver. Its response is common to all measurements. Subtracting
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

Both methods start with forward REF receive calibration and provide **FR + FT**.
IQ synchronization also puts TX and RX on a common sample grid, but the common
carrier-phase offset between TX and RX remains unknown. This is not full
**F calibration**, though it is enough for receive processing and geometric
transmit steering.

Accuracy depends on the reference-path model. A wrong cable delay becomes a
calibration error, and differences between the REF and antenna routes can
leave residual offsets.

Inspecting a calibration
------------------------

The result of :meth:`pool.calibrate() <espargos.pool.Pool.calibrate>` holds the corrections for each antenna.

.. figure:: _static/calibration-objects.svg
   :alt: Calibration contains CalibrationGroups, each containing AntennaCorrections with a CalibrationState and Antenna identity.

   The Python objects store per-antenna RX or TX phase and delay corrections,
   together with the state for which each correction is valid.

An :class:`Antenna <espargos.calibration.Antenna>` identifies a controller address and a hardware antenna ID, 0–7.
These IDs are not row/column indices. Use the board revision's mapping when
indexing array-shaped CSI or IQ data.

Use stored corrections
----------------------

:meth:`result.select() <espargos.calibration.Calibration.select>` extracts a
subset. :meth:`older.merge(newer) <espargos.calibration.Calibration.merge>`
combines results or replaces complete groups. Partial replacements raise
``ValueError``. Neither operation aligns independent references.

For custom processing,
:meth:`result.response(states, frequencies_hz) <espargos.calibration.Calibration.response>`
returns one row per supplied state and one column per **absolute RF frequency
in Hz**. Missing or stale corrections raise ``KeyError``. Mixing independent
references for the same RX/TX role raises ``ValueError``. Process those groups
separately or calibrate them together. This method does not read the hardware.

For one antenna, use
:meth:`result.correction(state) <espargos.calibration.Calibration.correction>`
and its :meth:`response() <espargos.calibration.AntennaCorrection.response>`.
Apply RX corrections once. TX calibration is already applied on the sensors.
:attr:`result.diagnostics <espargos.calibration.Calibration.diagnostics>` holds
the measurement method and available fit results.

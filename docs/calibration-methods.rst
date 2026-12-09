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
     - Relative TX/RX relationships between sensors
     - Derive transmit weights from a received pilot using reciprocity
   * - F
     - FR and FT, plus the TX–RX phase relationship within each sensor
     - A common phase reference for reception and transmission

.. figure:: _static/calibration-types.svg
   :alt: F implies FR plus FT, which in turn provides FR, FT and R. Arrows point from more information to less information.

   An arrow means that the starting calibration also provides the information
   of the type it points to, for the same sensors and operating configuration.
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
leave residual offsets. Measure those offsets once over the air and store
them in the layout file as an :ref:`installation residual <installation-residual>`.
The pool adds it to every measured receive correction.

Inspecting a calibration
------------------------

The result of :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` holds the corrections for each sensor.
The same objects are stored in :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.

.. figure:: _static/calibration-objects.svg
   :alt: Calibration contains CalibrationGroups, each containing SensorCorrections with a CalibrationState and Sensor identity.

   The Python objects store per-sensor RX or TX phase and delay corrections,
   together with the state for which each correction is valid.

A :class:`Sensor <espargos.calibration.Sensor>` identifies a controller address (``host``) and a hardware sensor index (``index``), 0–7.
These indices are not row/column indices. Use the board revision's mapping when
indexing array-shaped CSI or IQ data.

A :class:`CalibrationGroup <espargos.calibration.CalibrationGroup>` records one measurement:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Attribute
     - Content
   * - ``corrections``
     - One :class:`SensorCorrection <espargos.calibration.SensorCorrection>`
       per sensor with ``state``, ``phase_rad`` and ``delay_s``.
   * - ``reference_id``
     - Identifies the phase reference. A subset keeps this ID.
   * - ``sensors``, ``states``, ``mode``, ``direction``, ``frequency_hz``
     - Derived from the corrections. ``direction`` is ``"rx"`` or ``"tx"``.
   * - ``clock_group``
     - The clock group that was measured.
   * - ``method``, ``measured_at``
     - How and when (wall-clock time) the group was measured.
   * - ``details``
     - What the mode recorded about the measurement, such as fit figures
       or the reference gain.
   * - ``reference_path_s``
     - The reference-path delay (traces and cables) removed for each sensor.
   * - ``sources``, ``residual``
     - For a group returned by ``resolve()`` that joins several measurements:
       their reference IDs and their largest disagreement.

A correction multiplies a measurement by

.. math::

   C(f_\mathrm{RF}) = e^{j\varphi} e^{-j2\pi (f_\mathrm{RF}-f_c)\tau_c},

with ``phase_rad`` :math:`\varphi`, ``delay_s`` :math:`\tau_c` and the
state's ``frequency_hz`` :math:`f_c`. Evaluate it with
:meth:`correction.response(frequencies_hz) <espargos.calibration.SensorCorrection.response>`
instead of reading the two fields.

Use stored corrections
----------------------

:meth:`result.select() <espargos.calibration.Calibration.select>` extracts a
subset by sensors, direction, frequency or mode.
:meth:`older.merge(newer) <espargos.calibration.Calibration.merge>`
adds newer groups and keeps the groups oldest first. It drops an older
correction when a newer group measured the same sensor, mode and frequency in
a different state, and drops an older group when one newer group measured all
of its sensors again in unchanged states. Otherwise both groups stay.

Groups that share a sensor in the same state are joined when you ask for
sensors of both.
:meth:`result.resolve(states) <espargos.calibration.Calibration.resolve>`
returns one coherent group for the states of one direction, and
:meth:`result.partition(states) <espargos.calibration.Calibration.partition>`
returns one group per independent reference. See :ref:`calibration-joining`.

For custom processing,
:meth:`result.response(states, frequencies_hz) <espargos.calibration.Calibration.response>`
returns one row per supplied state and one column per **absolute RF frequency
in Hz**. Missing or stale corrections raise ``KeyError``. Mixing independent
references for the same RX/TX role raises ``ValueError``. Process those groups
separately, calibrate them together or join them. This method does not read the hardware.

For one sensor, use
:meth:`result.correction(state) <espargos.calibration.Calibration.correction>`
and its :meth:`response() <espargos.calibration.SensorCorrection.response>`.
Apply RX corrections once. TX calibration is already applied on the sensors.
:attr:`result.diagnostics <espargos.calibration.Calibration.diagnostics>` holds
the measurement method and available fit results.

To fit the model to your own measurement,
:func:`espargos.calibration.fit_phase_delay(response, offsets_hz) <espargos.calibration.fit_phase_delay>`
takes a complex frequency response and the frequency offsets from the
reference frequency. It returns ``(phase_rad, delay_s)`` of
:math:`e^{j(\varphi - 2\pi f \tau)}`, weighting each frequency by the
magnitude of the response.

Calibration objects
===================

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` returns
its result as Python objects and also keeps them in the pool. Most programs
only pass captures to ``receiver.apply_calibration()``, as described in
:doc:`calibration`. Read this page when you want to inspect a calibration,
evaluate the corrections yourself, watch the pool's store for changes or add
a measurement of your own. :doc:`calibration-solver` explains how the stored
measurements turn into corrections.

.. _calibration-store:

The calibration store
---------------------

The pool keeps every measurement in one store,
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`. One call measures
sensors in any mode: :meth:`selection.calibrate() <espargos.pool.SensorSelection.calibrate>`
runs its procedures on the selected sensors, stores what they measured and
returns it. ``pool``, ``pool.select(...)`` and
``pool.apertures[name]`` are all selections.

The store is a :class:`CalibrationStore <espargos.calibration.CalibrationStore>`:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Member
     - Purpose
   * - ``snapshot``
     - The current immutable :class:`Calibration <espargos.calibration.Calibration>`.
   * - ``version``
     - A counter that increases on every change. Use it to key derived data.
   * - ``on_change(callback)``
     - Calls ``callback(store)`` after every change and returns a handle with
       ``close()``. The callback runs on the thread that changed the store.
       Return promptly and do not calibrate from it.
   * - ``covers(selection)``
     - Whether every sensor of a selection has a correction for the state its
       receiver last observed. It performs no hardware I/O and turns false
       when a retune, relock or invalidation is seen. It also accepts
       :class:`CalibrationState <espargos.calibration.CalibrationState>` objects.
   * - ``provides(selection)``
     - The calibration levels a selection reaches, as a frozenset. See
       :ref:`calibration-levels`.
   * - ``require(selection, levels)``
     - Raises ``CalibrationError`` unless the selection reaches the levels,
       for example ``"FR+FT"``.
   * - ``tx_rx_delay(transmitter, receivers)``
     - The hardware delay in seconds that remains from a transmitting
       :class:`Sensor <espargos.calibration.Sensor>` to the corrected
       receivers of a selection. See :doc:`iq-timing`.
   * - ``publish(measured)``
     - Adds a measured group or ``Calibration`` and returns it as stored.
   * - ``add_relations(relations)``
     - Adds measured :class:`Relation <espargos.calibration.Relation>`
       objects. A relation of the same sensors and kind is replaced.
   * - ``forget(sensors=None, *, mode=None)``
     - Drops the measurements of these sensors, or of all sensors, optionally
       for one mode.
   * - ``save(path)``
     - Writes the groups and relations to a JSON file. See :ref:`calibration-files`.

``provides()`` and ``require()`` also accept
:class:`CalibrationState <espargos.calibration.CalibrationState>` objects in
place of a selection. ``selection.calibration_provides()`` and
``selection.require_calibration(levels)`` call them for you.

The reading members of ``Calibration``, such as ``groups``, ``relations``,
``resolve()``, ``response()`` and ``select()``, are available directly on the
store and act on the current snapshot.

Calibration groups
------------------

A :class:`Pool <espargos.pool.Pool>` manages one or more boards. Its store can hold
several calibration groups, such as receivers on different WiFi channels or
separate IQ RX and TX groups.

.. figure:: _static/calibration-coverage.svg
   :alt: Calibration can cover both arrays together, just three sensors, two groups at different frequencies, or separate RX and TX groups.

   Each color marks one group within an example. Matching colors across the
   two arrays mean that those sensors share one calibration measurement. Gray sensors
   are not covered. The examples are independent of one another.

A :class:`Calibration <espargos.calibration.Calibration>` is an immutable
collection of measurements. Its ``groups`` are
:class:`CalibrationGroup <espargos.calibration.CalibrationGroup>`
objects, oldest first, and its ``relations`` are described in
:ref:`calibration-relations`. A group is one measurement. Its sensors share a
phase reference, mode, frequency and sample rate. Any subset of a group keeps
its reference. Each group has a ``reference_id``, the ``method`` that
measured it, its ``measured_at`` time, mode-specific ``details`` and one
:class:`SensorCorrection <espargos.calibration.SensorCorrection>` per sensor.
A correction holds a phase and a delay for one ``CalibrationState``. Use
``correction.response(frequencies_hz)`` or
``group.response(frequencies_hz, sensors)`` to evaluate it at absolute RF
frequencies.

To use several boards as one coherent array, calibrate them in one
measurement against a common reference or connect their groups through a shared sensor. Storing
unconnected measurements in the same object does not align them.

A selection can leave out sensors that receive other signals or perform
another role. Calibrating two selections independently gives each its own
phase reference. To compare phases across those selections, measure them in
one call or connect their references as described in :ref:`calibration-joining`.

Groups and corrections
----------------------

The result of :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` holds the corrections for each sensor.
The same objects are stored in :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.

.. figure:: _static/calibration-objects.svg
   :alt: Calibration contains CalibrationGroups, each containing SensorCorrections with a CalibrationState and Sensor identity.

   The Python objects store per-sensor RX or TX phase and delay corrections,
   together with the state for which each correction is valid.

A :class:`Sensor <espargos.calibration.Sensor>` identifies a controller address (``host``) and a hardware sensor index (``index``), 0–7.
These indices are not row/column indices. Use
``board.revision.sensor_index_to_row_col(index)`` when indexing array-shaped
CSI or IQ data. A :class:`CalibrationState <espargos.calibration.CalibrationState>`
adds the mode, frequency and radio lock that a correction was measured in,
see :ref:`calibration-validity`.

A :class:`CalibrationGroup <espargos.calibration.CalibrationGroup>` records one measurement:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Attribute
     - Content
   * - ``corrections``
     - One :class:`SensorCorrection <espargos.calibration.SensorCorrection>`
       per sensor with ``state``, ``phase_rad`` and ``delay_s``. Where the
       measurement estimated them, ``phase_std_rad`` and ``delay_std_s``
       hold standard deviations.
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
     - For a group returned by ``resolve()`` that combines several
       measurements: their reference IDs and the largest deviation of a
       measurement from the solution.

A correction multiplies a measurement by

.. math::

   C(f_\mathrm{RF}) = e^{j\varphi} e^{-j2\pi (f_\mathrm{RF}-f_c)\tau_c},

with ``phase_rad`` :math:`\varphi`, ``delay_s`` :math:`\tau_c` and the
state's ``frequency_hz`` :math:`f_c`. The stored values are the correction
itself, so they have the opposite sign of the offsets :math:`\phi` and
:math:`\tau` in :doc:`calibration-methods`. Evaluate it with
:meth:`correction.response(frequencies_hz) <espargos.calibration.SensorCorrection.response>`
instead of reading the two fields.

.. _calibration-relations:

Relations
---------

A group relates sensors to one common reference. A
:class:`Relation <espargos.calibration.Relation>` is one measured relation
between particular sensors. Every sensor has a receive chain and a transmit
chain, and each chain adds a delay and a phase. A relation states that a
weighted sum of chain delays equals ``delay_s`` and, where the measurement
determines it, that the same sum of chain phases equals ``phase_rad``.

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Attribute
     - Content
   * - ``terms``
     - ``(state, role, coefficient)`` for each chain, with ``role`` ``"rx"``
       or ``"tx"``.
   * - ``delay_s``, ``phase_rad``
     - The measured sums. ``phase_rad`` is ``None`` when only the delay is
       measured, for example over a path of known length and unknown phase.
   * - ``delay_std_s``, ``phase_std_rad``
     - Standard deviations, where the measurement estimated them. They
       weight the solution.
   * - ``delay_period_s``
     - Set when the delay is only known modulo this period.
   * - ``kind``, ``method``, ``measured_at``
     - What was measured, how and when.

Two forms are common.
:meth:`Relation.tx_rx(transmitter, receiver, delay_s, phase_rad=None) <espargos.calibration.Relation.tx_rx>`
is the delay of a transmit chain plus a receive chain, which a one-way
measurement over a known path leaves after the path has been removed. The
TX–RX link procedures store this form with a delay only. With a phase it
relates the two sides completely, which is what level ``"F"`` needs.
:meth:`Relation.reciprocity(first, second, delay_s, phase_rad) <espargos.calibration.Relation.reciprocity>`
is the transmit-minus-receive chain of one sensor relative to another, which
a two-way pilot exchange measures without knowing the path. It gives level
``"R"``.

A relation is valid while its sensors stay in the states it names. The pool
drops it when one of them is measured again in a different state and moves
it along when an IQ sensor restarts capture or replay at the same frequency.

The chain delays and phases follow from all groups and relations together,
as explained in :doc:`calibration-solver`.
:meth:`result.provides(states) <espargos.calibration.Calibration.provides>`
and :meth:`result.require(states, levels) <espargos.calibration.Calibration.require>`
tell which :ref:`levels <calibration-levels>` hold for given states.
:meth:`result.tx_rx_offset(transmitter, receivers) <espargos.calibration.Calibration.tx_rx_offset>`
returns the delay and phase that remain from a transmitter state to corrected
receiver states. The phase is ``None`` while only the delay is measured.

Use stored corrections
----------------------

:meth:`result.select() <espargos.calibration.Calibration.select>` extracts a
subset by sensors, direction, frequency or mode.
:meth:`older.merge(newer) <espargos.calibration.Calibration.merge>`
adds newer groups and keeps the groups oldest first. It drops an older
correction when a newer group measured the same sensor, mode and frequency in
a different state, and drops an older group when one newer group measured all
of its sensors again in unchanged states. Otherwise both groups stay.

Groups that share a sensor in the same state are combined when you ask for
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
separately, calibrate them in one measurement or connect them. This method does not read the hardware.

For one sensor, use
:meth:`result.correction(state) <espargos.calibration.Calibration.correction>`
and its :meth:`response() <espargos.calibration.SensorCorrection.response>`.
``result.group_of(state)`` returns the measured group that contains a state,
and ``result.require(states, "FR")`` raises unless the receiver states have
current corrections with a single reference.
Apply RX corrections once. TX calibration is already applied on the sensors.
:attr:`result.diagnostics <espargos.calibration.Calibration.diagnostics>` holds
the measurement method and available fit results.

To fit the model to your own measurement,
:func:`espargos.calibration.fit_phase_delay(response, offsets_hz) <espargos.calibration.fit_phase_delay>`
takes a complex frequency response and the frequency offsets from the
reference frequency. It returns ``(phase_rad, delay_s)`` of
:math:`e^{j(\varphi - 2\pi f \tau)}`, weighting each frequency by the
magnitude of the response.

.. _calibration-own-procedure:

Write your own procedure
------------------------

A measurement that the SDK does not provide is a subclass of
:class:`CalibrationProcedure <espargos.calibration.CalibrationProcedure>`.
``calibrate()`` runs it like the built-in ones.

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Member
     - Purpose
   * - ``modes``
     - Names of the sensor modes the procedure measures. Selected sensors in
       other modes are left alone.
   * - ``__init__``
     - Takes the options as keyword arguments with defaults, validates them
       and stores them as attributes.
   * - ``check(context, sensors)``
     - Raises ``ValueError`` when the procedure cannot run on these sensors.
       It must not change hardware.
   * - ``run(context, sensors)``
     - Measures, stores the result in ``context.pool.calibrations`` and
       returns it as a ``Calibration``. It restores the settings it changed,
       also on failure.
   * - ``needs_reference``
     - Whether the measurement uses the reference controller of the clock
       group. The default is ``True``.
   * - ``extends``
     - ``True`` for a procedure that relates already calibrated sensors, such
       as a TX–RX link. ``calibrate()`` checks it after the procedures before
       it have run.
   * - ``session``
     - Optional ``session(context, sensors)`` context manager that holds
       settings for a whole ``calibrate()`` call. Procedures that share one
       function run inside one session. The IQ procedures use it to capture
       at fixed intervals while they measure.

``context`` has the ``pool``, the ``clock_group`` being measured and
``roles``, a mapping from every sensor to its mode. The following procedure
stores a transmitter delay that was measured with an external instrument
after the pool's corrections were applied::

   from espargos import Calibration, CalibrationProcedure

   class ExternalTxRxDelay(CalibrationProcedure):
       modes = ("iq_rx", "iq_tx")
       needs_reference = False
       extends = True

       def __init__(self, *, delay_s):
           if not delay_s > 0:
               raise ValueError("delay_s must be positive")
           self.delay_s = delay_s

       def run(self, context, sensors):
           store = context.pool.calibrations
           states = [group.states for group in store.groups]
           receivers = [s for group in states for s in group if s.direction == "rx" and s.sensor in sensors]
           transmitters = [s for group in states for s in group if s.direction == "tx" and s.sensor in sensors]
           relations = store.tx_rx_relations({t: self.delay_s for t in transmitters}, receivers)
           store.add_relations(relations)
           return Calibration(relations=relations)

   pool.calibrate(ExternalTxRxDelay(delay_s=950e-9))

:meth:`tx_rx_relations() <espargos.calibration.Calibration.tx_rx_relations>`
turns delays that remained after the corrections into relations. A procedure
that measures sensors against a common reference builds a
``CalibrationGroup`` instead and stores it with ``store.publish(group)``.

A mode names the procedures that ``calibrate()`` runs without arguments in
:meth:`Mode.default_procedures(context, sensors) <espargos.modes.Mode.default_procedures>`.

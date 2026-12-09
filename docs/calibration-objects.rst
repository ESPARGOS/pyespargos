Calibration objects
===================

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` returns
its result as Python objects and also keeps them in the pool. Most programs
only pass captures to ``receiver.apply_calibration()``, as described in
:doc:`calibration`. Read this page when you want to inspect a calibration,
evaluate the corrections yourself or watch the pool's store for changes.

.. _calibration-store:

The calibration store
---------------------

The pool keeps every calibration in one store,
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`. One call measures
sensors in any mode: :meth:`selection.calibrate() <espargos.pool.SensorSelection.calibrate>`
calibrates each selected sensor in the mode it is in, publishes the result to
the store and returns it. ``pool``, ``pool.select(...)`` and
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
   * - ``forget(sensors=None, mode=None)``
     - Drops the corrections of these sensors, or of all sensors, optionally
       for one mode.
   * - ``save(path)``
     - Writes the groups to a JSON file. See :ref:`calibration-files`.
   * - ``add_link(link)``
     - Stores a relation between two groups, such as the TX–RX delay record
       of :doc:`iq-timing`. ``links`` lists them.

The reading members of ``Calibration``, such as ``groups``, ``resolve()``,
``response()`` and ``select()``, are available directly on the store and act
on the current snapshot.

Calibration groups
------------------

A :class:`Pool <espargos.pool.Pool>` manages one or more boards. Its store can hold
several calibration groups, such as receivers on different WiFi channels or
separate IQ RX and TX groups.

.. figure:: _static/calibration-coverage.svg
   :alt: Calibration can cover both arrays together, just three sensors, two groups at different frequencies, or separate RX and TX groups.

   Each color marks one group within an example. Matching colors across the
   two arrays mean that those sensors were calibrated together. Gray sensors
   are not covered. The examples are independent of one another.

A :class:`Calibration <espargos.calibration.Calibration>` is an immutable
collection of :class:`CalibrationGroup <espargos.calibration.CalibrationGroup>`
objects, oldest first. A group is one measurement. Its sensors share a
phase reference, mode, frequency and sample rate. Any subset of a group keeps
its reference. Each group has a ``reference_id``, the ``method`` that
measured it, its ``measured_at`` time, mode-specific ``details`` and one
:class:`SensorCorrection <espargos.calibration.SensorCorrection>` per sensor.
A correction holds a phase and a delay for one ``CalibrationState``. Use
``correction.response(frequencies_hz)`` or
``group.response(frequencies_hz, sensors)`` to evaluate it at absolute RF
frequencies.

To use several boards as one coherent array, calibrate them together against
a common reference or join their groups through a shared sensor. Storing
unconnected measurements in the same object does not align them.

A selection can leave out sensors that receive other signals or perform
another role. Calibrating two selections independently gives each its own
phase reference. To compare phases across those selections, measure them
together or join their references as described in :ref:`calibration-joining`.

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
state's ``frequency_hz`` :math:`f_c`. The stored values are the correction
itself, so they have the opposite sign of the offsets :math:`\phi` and
:math:`\tau` in :doc:`calibration-methods`. Evaluate it with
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
``result.group_of(state)`` returns the measured group that contains a state,
and ``result.require_coherent(states)`` raises unless the states have current
corrections with a single reference.
Apply RX corrections once. TX calibration is already applied on the sensors.
:attr:`result.diagnostics <espargos.calibration.Calibration.diagnostics>` holds
the measurement method and available fit results.

To fit the model to your own measurement,
:func:`espargos.calibration.fit_phase_delay(response, offsets_hz) <espargos.calibration.fit_phase_delay>`
takes a complex frequency response and the frequency offsets from the
reference frequency. It returns ``(phase_rad, delay_s)`` of
:math:`e^{j(\varphi - 2\pi f \tau)}`, weighting each frequency by the
magnitude of the response.

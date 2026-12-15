Calibration objects
===================

When we call ``pool.calibrate()`` twice, the second measurement may
complement the first one. For example, we might first calibrate the
receivers and transmitters and subsequently measure the delay between
them. The return value of the second call then contains only the new
TX–RX relations. To use both measurements, we need the pool's store.

.. _calibration-store:

The calibration store
---------------------

:attr:`pool.calibrations <espargos.pool.Pool.calibrations>` is a
:class:`CalibrationStore <espargos.calibration.CalibrationStore>`. Its
``snapshot`` is an immutable :class:`Calibration <espargos.calibration.Calibration>`
containing the groups and relations currently stored. Keep a snapshot if
several calculations must use exactly the same measurements while the
pool continues to acquire data.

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

Groups, states and corrections
-------------------------------

A measurement against a common reference gives us one correction per
sensor. The SDK keeps these corrections together in a
:class:`CalibrationGroup <espargos.calibration.CalibrationGroup>`.
``snapshot.groups`` lists the measured groups, oldest first. See
:doc:`calibration-groups` for examples of how to select and combine them.

.. figure:: _static/calibration-objects.svg
   :alt: Calibration contains CalibrationGroups, each containing SensorCorrections with a CalibrationState and Sensor identity.

   The Python objects store per-sensor RX or TX phase and delay corrections,
   together with the state for which each correction is valid.

A :class:`Sensor <espargos.calibration.Sensor>` identifies a controller address (``host``) and a hardware sensor index (``index``), 0–7.
These indices are not row/column indices. Use
``board.revision.sensor_index_to_row_col(index)`` when indexing array-shaped
CSI or IQ data. A :class:`CalibrationState <espargos.calibration.CalibrationState>`
identifies the signal path (``mode``, ``frequency_hz``, ``sample_rate_hz``
and mode-specific ``settings``) and the radio session (``boot_id`` and
``epoch``). For IQ, ``sample_origin_ns`` also records the timing of the
sample grid when available. Thus, the same sensor tuned to the same
frequency after a reboot has a different state. See
:ref:`calibration-validity` for when to repeat a measurement.

The following attributes describe a group.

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
   * - ``sample_clock_offsets_s``
     - Per-sensor clock offsets where available, e.g. for WiFi scheduling.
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

The SDK provides two constructors for common measurements.

* :meth:`Relation.tx_rx() <espargos.calibration.Relation.tx_rx>` records
  the sum of a transmit and a receive delay after subtracting the known
  propagation delay. The built-in link procedures leave ``phase_rad``
  unset. If the phase of the path is also known, you can supply the
  corresponding chain phase sum.
* :meth:`Relation.reciprocity() <espargos.calibration.Relation.reciprocity>`
  records the difference between the TX and RX responses of one sensor
  relative to another. A reciprocal pilot exchange can determine this
  quantity without prior knowledge of the propagation path.

A relation is tied to the states of the sensors it names. When the pool
can :ref:`transfer IQ corrections to a new sample origin <iq-delay-reuse>`,
it updates the corresponding relations as well.

The chain delays and phases follow from all groups and relations together,
as explained in :doc:`calibration-solver`.
:meth:`snapshot.provides(states) <espargos.calibration.Calibration.provides>`
and :meth:`snapshot.require(states, levels) <espargos.calibration.Calibration.require>`
tell which :ref:`levels <calibration-levels>` hold for given states.
:meth:`snapshot.tx_rx_offset(transmitter, receivers) <espargos.calibration.Calibration.tx_rx_offset>`
returns the delay and phase that remain from a transmitter state to corrected
receiver states. The phase is ``None`` while only the delay is measured.

.. _calibration-response:

Inspect and evaluate corrections
---------------------------------

Suppose we want to evaluate the correction for a recorded packet at
a few absolute RF frequencies. Use the packet's snapshot to retain any
measurements connecting the reporting sensors through other sensors.

.. code-block:: python

   snapshot = packet.calibration
   states = tuple(packet.states.values())
   group = snapshot.resolve(states)
   print(group.reference_id, group.sources, group.residual)
   weights = snapshot.response(states, frequencies_hz)

Here we assume a calibrated packet with one receive reference.
:meth:`resolve() <espargos.calibration.Calibration.resolve>` returns a
group in the oldest connected reference of the requested direction.
For a joined result, ``method`` is ``"joined"`` and ``residual`` gives
the largest discrepancies in radians (``phase_rad``) and seconds
(``delay_s``). A missing state raises ``KeyError`` and independent
references raise ``ValueError``. To process independent references
separately, use :meth:`partition() <espargos.calibration.Calibration.partition>`.
It omits states without a correction.

:meth:`response() <espargos.calibration.Calibration.response>` returns
one row per state in the supplied order and one column per **absolute RF
frequency in Hz**. Apply these factors to uncorrected spectra only.
For one state, ``snapshot.correction(state)`` and
``snapshot.group_of(state)`` retrieve the correction and group from
the oldest measurement containing that state.

:meth:`select() <espargos.calibration.Calibration.select>` restricts the
measurements by sensor, mode, frequency or direction. A relation survives
only if all its terms are retained. When combining snapshots with
:meth:`older.merge(newer) <espargos.calibration.Calibration.merge>`,
a new measurement supersedes a group it covers completely. A partial
overlap in unchanged states connects the groups. Measuring a sensor in
a different state at the same frequency and in the same mode replaces
its old correction and drops relations that depended on that state.

To fit the model to your own measurement,
:func:`espargos.calibration.fit_phase_delay(response, offsets_hz) <espargos.calibration.fit_phase_delay>`
takes a complex frequency response and the frequency offsets from the
reference frequency. It returns ``(phase_rad, delay_s)`` of
:math:`e^{j(\varphi - 2\pi f \tau)}`, weighting each frequency by the
magnitude of the response.

.. _calibration-own-procedure:

Write your own procedure
------------------------

If an external instrument measures a delay after both corrections and
the known propagation delay have been removed, use
:meth:`tx_rx_relations() <espargos.calibration.Calibration.tx_rx_relations>`.
It converts the remaining delay back to a relation between the original
chains. For a single measurement, ``store.add_relations(relations)``
suffices. To integrate the measurement into ``pool.calibrate()``, subclass
:class:`CalibrationProcedure <espargos.calibration.CalibrationProcedure>`.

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

``context`` supplies the ``pool``, the current ``clock_group`` and the
sensor modes in ``roles``. In this example we supply the exact states
used by the instrument. A sensor may have stored corrections for both
directions, so collecting every correction with a matching sensor index
would be ambiguous.

.. code-block:: python

   from espargos import Calibration, CalibrationProcedure

   class ExternalTxRxDelay(CalibrationProcedure):
       modes = ("iq_rx", "iq_tx")
       needs_reference = False
       extends = True

       def __init__(self, *, delays_s, receivers):
           self.delays_s = dict(delays_s)  # TX state -> residual delay in seconds
           self.receivers = tuple(receivers)

       def check(self, context, sensors):
           states = (*self.delays_s, *self.receivers)
           if not self.delays_s or not self.receivers:
               raise ValueError("Both TX and RX states are required")
           if any(t.mode != "iq_tx" for t in self.delays_s) or any(
               r.mode != "iq_rx" for r in self.receivers
           ):
               raise ValueError("Expected IQ transmitter and receiver states")
           if {s.sensor for s in states} != set(sensors) or any(
               context.roles[s.sensor] != s.mode for s in states
           ):
               raise ValueError("Select exactly the measured sensors in their original roles")
           context.pool.calibrations.require(states, "FR+FT")

       def run(self, context, sensors):
           store = context.pool.calibrations
           relations = store.tx_rx_relations(self.delays_s, self.receivers)
           store.add_relations(relations)
           return Calibration(relations=relations)

   link = ExternalTxRxDelay(delays_s={tx_state: 950e-9}, receivers=rx_states)
   selection.calibrate(link)

Here ``selection`` contains the measured transmitter and receivers in one
clock group. Use the procedure before changing their configuration.
For a measurement against a common reference, build a ``CalibrationGroup``
instead and return ``store.publish(Calibration(groups=(group,)))``. Publishing through the pool
also applies the installation residual to receive corrections.

A mode names the procedures that ``calibrate()`` runs without arguments in
:meth:`Mode.default_procedures(context, sensors) <espargos.modes.Mode.default_procedures>`.

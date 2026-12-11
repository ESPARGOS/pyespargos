How the calibration solver works
=================================

The pool does not store one finished correction per sensor. It stores what
was measured, and computes corrections from all measurements when they are
needed. The part that does this is the calibration solver. You never call it
directly: ``apply_calibration()``, ``require_calibration()`` and
``tx_rx_delay()`` use it. This page explains what it does, so that you can
tell which measurements a setup needs and why a calibration level is or is
not reached. It ends with a worked example.

Chains
------

Every sensor has a receive chain and a transmit chain. Each chain adds a
delay and a phase to the signal that passes through it. These chain values
are the unknowns of calibration. We write :math:`r_n` for the receive chain
of sensor :math:`n` and :math:`t_n` for its transmit chain. Each stands for
two numbers, a delay and a phase.

No measurement sees a single chain alone. Every signal passes through a
source, a path and a chain, so a measurement always gives a combination of
several unknowns. The solver exists to work back from those combinations to
the quantities you need.

Measurements are equations
--------------------------

The store holds two kinds of measurement, and each is a set of linear
equations in the chain values.

A **group** is a set of sensors measured against one common reference, for
example all receivers listening to the same reference signal. What the
reference itself adds is unknown and the same for every member. A group
therefore brings one more unknown, its reference :math:`g`, and one equation
per sensor:

.. math::

   r_n - g = m_n .

Here :math:`m_n` is what was measured for sensor :math:`n`. The stored
correction of the sensor is its negative, because a correction removes the
offset. A transmit group is the same with :math:`t_n`.

A **relation** is a measurement between particular sensors, see
:ref:`calibration-relations`. Two forms are common:

.. list-table::
   :header-rows: 1
   :widths: 30 34 36

   * - Measurement
     - Equation
     - Stored by
   * - A transmitter sends to a receiver over a path of known delay
     - :math:`t_a + r_b = m`
     - ``IQTxRxLink``, ``WiFiTxRxLink``
   * - Two sensors exchange pilots in both directions
     - :math:`(t_a - r_a) - (t_b - r_b) = m`
     - :meth:`Relation.reciprocity() <espargos.calibration.Relation.reciprocity>`

The solver only sees equations between delays and phases. It does not know
whether a measurement came from WiFi packets, a broadband reference or a
pilot exchange.

Solving
-------

The solver collects the equations of all stored measurements that are valid
for the sensors' current hardware states. It treats delay and phase as two
separate systems with the same structure, and solves each as follows.

1. **Split into connected parts.** Unknowns that no equation links to each
   other belong to different parts. Two receive groups without a common
   sensor are two parts. Nothing can be said about a quantity that spans two
   parts.
2. **Fix what cannot be known.** Adding the same value to all chains of a
   group and to its reference changes no equation, so the absolute values
   are open. The solver sets the reference of the oldest group in each part
   to zero. That is why a combined result is expressed in the reference of
   the oldest connected group.
3. **Choose the branch of periodic values.** A phase is only known modulo
   one turn, and some delays only modulo a period, such as a delay measured
   on every eighth subcarrier. Starting from the fixed reference, the solver
   follows the equations from sensor to sensor to get first values, and
   moves each periodic measurement to the repetition nearest to them.
4. **Solve by weighted least squares.** With more equations than unknowns,
   the solution is the one that deviates least from all measurements. Each
   equation counts with the inverse of its standard deviation, so a precise
   measurement counts more than a noisy one. A measurement without a stated
   standard deviation counts as 0.1 ns and 0.05 rad.

The solution also yields a standard deviation for every quantity and the
**residual**, the largest deviation of a single equation from the solution.
A large residual means that the measurements disagree, for example because
a shared sensor changed between two of them.

What is determined
------------------

A correction, a level or a delay you ask for is always a combination of
chain values. The delay between two receivers is :math:`r_a - r_b`. The
delay from a transmitter to a receiver is :math:`t_a + r_b`.

Such a combination is **determined** when every way of changing the unknowns
that leaves all equations untouched also leaves the combination untouched.
The difference :math:`r_a - r_b` of two members of a group is determined:
shifting the whole group shifts both. The single value :math:`r_a` is not,
and it never is, because no measurement sees one chain alone.

The :term:`calibration levels <Calibration level>` are statements about
determined combinations:

.. list-table::
   :header-rows: 1
   :widths: 14 40 46

   * - Level
     - Determined in delay and phase
     - Meaning
   * - ``FR``
     - :math:`r_a - r_b` for all selected receivers
     - The receivers share a reference.
   * - ``FT``
     - :math:`t_a - t_b` for all selected transmitters
     - The transmitters share a reference.
   * - ``R``
     - :math:`(t_a - r_a) - (t_b - r_b)` for all selected sensors
     - The relation between transmit and receive chain is known relative to
       the other sensors.
   * - ``F-delay``
     - :math:`t_a + r_b` in delay, for every transmitter and receiver
     - Every transmitter is related to every receiver in delay.
   * - ``F``
     - :math:`t_a + r_b` in delay and phase, with ``FR`` and ``FT``
     - Every transmitter is related to every receiver completely.

:meth:`require_calibration() <espargos.pool.SensorSelection.require_calibration>`
asks exactly these questions about the selected sensors, and
:meth:`resolve() <espargos.calibration.Calibration.resolve>` returns the
determined differences as corrections. Neither depends on which sensors
were part of the same measurement, only on whether the equations connect them.

A worked example
----------------

Take five sensors: 0, 1 and 2 receive, 3 and 4 transmit. Four measurements
were made, none of which covers all of them. We only follow the delays, in
nanoseconds.

.. list-table::
   :header-rows: 1
   :widths: 44 56

   * - Measurement
     - Equations
   * - Receivers 0 and 1 against the reference. Sensor 1 is 2 ns later
       than sensor 0.
     - :math:`r_0 - g_1 = 0`, :math:`r_1 - g_1 = 2`
   * - Receivers 1 and 2 against the reference, in a separate measurement.
       Sensor 2 is 3 ns later than sensor 1.
     - :math:`r_1 - g_2 = 0`, :math:`r_2 - g_2 = 3`
   * - Transmitters 3 and 4 among themselves. Sensor 4 is 1 ns later than
       sensor 3.
     - :math:`t_3 - g_3 = 0`, :math:`t_4 - g_3 = 1`
   * - Transmitter 3 to receiver 2 over a known path. After removing the
       path, 950 ns remain.
     - :math:`t_3 + r_2 = 950`

**Are the three receivers aligned?** Receivers 0 and 2 were never measured
together, but both measurements contain sensor 1. Subtracting equations
gives

.. math::

   r_2 - r_0 = (r_2 - g_2) + (r_1 - g_1) - (r_1 - g_2) - (r_0 - g_1) = 3 + 2 - 0 - 0 = 5 .

The unknown references cancel, so the difference is determined and ``FR``
holds for sensors 0, 1 and 2. Without the shared sensor 1, the two
measurements would be separate parts and :math:`r_2 - r_0` would be open.

**How late is transmitter 4 relative to receiver 0?** These two sensors
appear in no common measurement. The chain of equations still connects
them:

.. math::

   t_4 + r_0 = (t_4 - t_3) + (t_3 + r_2) - (r_2 - r_0) = 1 + 950 - 5 = 946 .

The delay from every transmitter to every receiver is determined in the
same way, so ``F-delay`` holds for all five sensors. One measured link was
enough, because ``FR`` and ``FT`` carry it to all other pairs.

**What stays open?** The absolute value of a single chain, such as
:math:`r_0`, is not determined. The phase of :math:`t_3 + r_2` was not
measured, because the phase of the path is unknown, so ``F`` does not hold.

The same example in code, with the measurements written as the SDK stores
them::

   from espargos import (Calibration, CalibrationGroup, CalibrationState,
                         Relation, Sensor, SensorCorrection)

   def rx(index):
       return CalibrationState(Sensor("192.168.1.2", index), "iq_rx", 2.4e9, 80e6,
                               boot_id=1, epoch=1, sample_origin_ns=0)

   def tx(index):
       return CalibrationState(Sensor("192.168.1.2", index), "iq_tx", 2.4e9, 80e6,
                               boot_id=1, epoch=1, settings=(("samples", 1024),))

   def group(delays_ns):
       # A correction is the negative of the measured offset.
       return CalibrationGroup(tuple(SensorCorrection(state, 0.0, -delay * 1e-9)
                                     for state, delay in delays_ns.items()))

   calibration = Calibration(
       groups=(group({rx(0): 0, rx(1): 2}),
               group({rx(1): 0, rx(2): 3}),
               group({tx(3): 0, tx(4): 1})),
       relations=(Relation.tx_rx(tx(3), rx(2), 950e-9),),
   )
   everyone = [rx(0), rx(1), rx(2), tx(3), tx(4)]

   print(sorted(calibration.provides(everyone)))
   # ['F-delay', 'FR', 'FT']

   receivers = calibration.resolve([rx(0), rx(1), rx(2)])
   print([round(c.delay_s * 1e9, 3) + 0.0 for c in receivers.corrections])
   # [0.0, -2.0, -5.0]

   delay_s, phase_rad = calibration.tx_rx_offset(tx(4), [rx(0)])
   print(round(delay_s * 1e9, 3), phase_rad)
   # 945.0 None

   calibration.require(everyone, "F")
   # CalibrationError: Calibration not reached. F: the transmit and receive
   # side are related in delay only: the phase of the measured path is not known

``resolve()`` returns the receive corrections 0, −2 and −5 ns, in the
reference of the oldest group. ``tx_rx_offset()`` returns what remains from
a transmitter to the receivers once the corrections are applied. That is
945 ns: the chain sum of 946 ns from above, less the 1 ns that the transmit
correction of sensor 4 removes. It is the same for every transmitter and
receiver, which is what makes one range axis valid for all of them. Without
the relation, the same ``require()`` call for ``"F-delay"`` names the missing
measurement: a transmitter and a receiver over a known path.

Measurements that disagree
~~~~~~~~~~~~~~~~~~~~~~~~~~

Suppose a fifth measurement covers receivers 0 and 2 directly and says that
sensor 2 is 5.6 ns later, with a stated standard deviation of 1 ns. The
chain over sensor 1 says 5 ns, from measurements that count as 0.1 ns each.
The equations now form a loop and cannot all be met. The solver settles
close to the precise ones: the resolved corrections become 0.003, −2.003
and −5.009 ns. The residual of 0.29 ns shows how far the noisy measurement
is from the solution. Read it from ``resolve(...).residual``.

Which measurements take part
----------------------------

A measurement is tied to the :ref:`hardware states <calibration-validity>`
of its sensors. The solver uses the equations whose states match what the
sensors are in now. A retune or reboot makes the equations of that sensor
stale, and the pool drops them.

Two measurements only connect through a sensor that is in the same state in
both. A native WiFi measurement leaves the sensors locked, so WiFi groups
can be joined through shared sensors, see :ref:`calibration-joining`. An IQ
measurement relocks the sensors it measures, which gives them a new state.
IQ groups therefore cannot be extended sensor by sensor and are recalibrated
as a whole, see :ref:`calibration-sensor-selection`. The example above writes
its states by hand to show the arithmetic. On hardware, its two receive
measurements would be WiFi measurements.

When an IQ sensor switches between receiving and transmitting at the same
frequency, capture or replay restarts at another sample time. The pool
moves the stored equations to the new start time, so the measurements stay
connected, see :ref:`calibration-range-zero`.

For hands-on use, see :ref:`calibration-joining` for combining
measurements on real hardware and :ref:`calibration-levels` for checking
levels. The solver itself is
:class:`CalibrationSystem <espargos.calibration.CalibrationSystem>`,
available as ``pool.calibrations.snapshot.system``.

Calibration groups and sensor subsets
=====================================

A reference measurement covers a set of sensors, which then form a
:term:`calibration group`. This page shows what you can do with part of a
group, how calibration follows the clock groups of a pool, and how separate
measurements combine into one coherent calibration.

.. _calibration-sensor-selection:

Sensor subsets and groups
-------------------------

**BLE and WiFi IQ calibrate each board on its own.** In these two modes,
``calibrate()`` measures the selected boards one after the other, and each
board becomes a separate calibration group. The sensors of one board can be
compared with each other. Sensors of different boards cannot, even in a
shared-clock kit, so level ``FR`` holds within a board only. Native WiFi and
IQ put all selected sensors of a clock group into one group.

A later measurement of the same sensors replaces their corrections for
future packets. Saved packets keep the calibration they were received with.

**Recalibrate whole IQ groups.** An IQ measurement relocks its sensors, so it
cannot replace part of an existing IQ group. After measuring ``[0, 1, 2]`` as one IQ group:

.. list-table::
   :header-rows: 1
   :widths: 48 52

   * - Operation
     - Result
   * - Use ``[0, 1]`` without recalibrating
     - Allowed. The subset keeps the group's reference.
   * - Recalibrate ``[0, 1, 2]``
     - Replaces the group.
   * - Calibrate ``[0, 1, 2, 3]``
     - Replaces it with a larger group.
   * - Calibrate ``[1, 2]`` or ``[1, 2, 3]``
     - Rejected before hardware changes. Include sensor ``0`` too.
   * - Calibrate a separate set, such as ``[4, 5]``
     - Creates an independent group.

The rule applies separately to RX and TX at each frequency. Native WiFi
groups have no such restriction. A WiFi measurement that overlaps an existing
group in unchanged states is stored next to it and joins it, as described in
:ref:`calibration-joining`. A measurement that covers all sensors of an older
group in unchanged states replaces that group.

WiFi calibration can visit several channels in one call. Within each clock group, selected IQ
sensors need one center frequency and the receivers need one sample rate. TX sensors also need prepared
waveforms of equal replay length and rate. Reciprocity requires at least two
selected transmitters at 80 MSa/s. Below 80 MSa/s, use ``IQMonitor()``
and recalibrate after any replay restart. Timestamps alone do not resolve
the replay start ambiguity.

IQ calibration changes modes and tuning only within the selection. Shared
reference and capture controls briefly interrupt normal reception and pause
transmission on participating boards. These settings are restored afterward.
A signal trigger would fire on the calibration pilots, so boards that use one
capture at fixed intervals for the whole ``calibrate()`` call and get their
trigger back at the end.

.. note::

   IQ subgroups sharing a board need an existing synchronized sample grid at
   80 MSa/s. Establish it by calibrating all participating IQ sensors once.
   That measurement also creates a group, which must be recalibrated in full
   while it is retained. Closing and reopening a pool keeps the hardware grid
   but starts with an empty calibration store. Creating a new grid during
   subgroup calibration is rejected because it would restart other sensors.

.. _calibration-clock-groups:

Calibration within a clock group
--------------------------------

Phase and timing can only be calibrated between sensors that share a clock.
If your pool contains several :ref:`clock groups <pool-clock-groups>`,
``pool.calibrate()`` measures each group independently. The relative phase
and time offsets between groups remain unknown.

A **clock group** describes a physical connection. A **calibration group**
records a measurement of particular sensors at particular settings. One
clock group can have separate measurements for RX and TX, for different
WiFi channels, or for sensor subsets calibrated separately. Sharing a clock
makes a joint measurement possible. The sensors still need a usable
reference signal to measure their relative phase and delay.

The ``Calibration`` returned by ``pool.calibrate()`` is a collection.
In the six-board example in :doc:`clock-groups`, all receivers use the same
WiFi channel, so ``result.groups`` contains three independent calibration
groups. One holds corrections for the 32 sensors in the kit. Each of the
other two holds corrections for the eight sensors on one standalone board.
You can see which boards and sensors each measurement covers::

   result = pool.calibrate()
   for group in result.groups:
       print(group.mode, group.clock_group.hosts, group.sensors)

Each measurement uses its clock group's master as the reference source.
To select the sensors mounted on one panel, use
``pool.apertures["panel"].calibrate()``.

On a fresh pool you can also calibrate just two boards from the kit::

   pair = pool.select(boards=["192.168.1.3", "192.168.1.4"])
   result = pair.calibrate()

If ``192.168.1.5`` is the kit master, it supplies the reference even though its
sensors are outside the selection. Only the 16 selected sensors enter the
result. See :ref:`calibration-sensor-selection` for recalibrating part of an
existing group.

When you select several clock groups, the pool checks their reference roles
before starting any measurement. To handle groups independently, call
``pool.select(boards=group.hosts).calibrate()`` for each group in
``pool.clock_groups``. A lost timing reference invalidates measurements that
depend on it. Calibrations in other clock groups remain usable.

BLE and WiFi IQ measure a separate reference on each board. Two
boards can receive reference packets from the same clock master and still
have independent packet calibrations. Their packet receivers establish
relative sensor phase *within* each board. For details see
:doc:`wifi-iq-reception` and :doc:`ble-reception`.

For example, with sensors 0 and 1 already in WiFi mode and 2, 3 and 6
in BLE mode, you can measure just those receivers::

   selected = pool.select(sensors=[0, 1, 2, 3, 6])
   result = selected.calibrate()

The WiFi measurement and BLE packet reference appear separately in ``result.groups``. The other
sensors keep their roles. A board's reference routing and capture settings
can change briefly during acquisition.

.. _calibration-joining:

Combine separate measurements
-----------------------------

The store keeps measurements, and corrections are solved from them when they
are needed. There are two kinds of measurement. A **group** holds sensors
measured against one common reference. A **relation** holds a measured
relation between particular sensors, such as the delay from a transmitter to
a receiver. The pool solves the corrections from all measurements that are
valid for the sensors' current hardware states. :doc:`calibration-solver`
explains how, with a worked example.

Measurements of different selections therefore combine when they share a
sensor in the same hardware state. No additional call is needed: measure a
set of sensors that overlaps both groups, and a consumer that asks for
sensors of both receives one coherent correction.

For example, on a single-board pool with WiFi reference generation
enabled, calibrate the two halves separately and then measure one sensor of
each half together::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=5, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).calibrate()
       pool.select(sensors=[4, 5, 6, 7]).calibrate()
       pool.select(sensors=[3, 4]).calibrate()
       pool.require_calibration("FR")

       def receive(packet):
           csi = pool.wifi.apply_calibration(packet, "lltf")
           print(csi.shape, pool.wifi.reference_id(packet))

       pool.wifi.measurements.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf)
       for _ in range(100):
           pool.run()

After the first two measurements, ``pool.require_calibration("FR")`` would
raise and name the two halves. The third measurement connects them. Sharing
several sensors instead of one averages their measurement noise.

All three groups stay in ``pool.calibrations``. The receivers resolve them
when correcting a capture. To inspect the result yourself, call
:meth:`Calibration.resolve() <espargos.calibration.Calibration.resolve>` with the states
of the sensors you want to use, for example ``capture.states.values()``::

   group = pool.calibrations.resolve(packet.states.values())
   print(group.reference_id, group.sources, group.residual)

``resolve()`` returns one ``CalibrationGroup`` covering these states.

* The result is expressed in the reference of the oldest connected group and
  keeps that group's ``reference_id``.
* When several measurements were combined, ``method`` is ``"joined"``,
  ``sources`` lists the reference IDs of the connected groups, and ``residual``
  reports the largest deviation of a measurement from the solution as
  ``{"phase_rad": ..., "delay_s": ...}``. A large residual means that the
  measurements disagree, for example because the shared sensors changed
  between them.
* Measurements can chain: A connects to B through one sensor and B to C
  through another.
* A missing or stale state raises ``KeyError``. Sensors without a common
  reference raise ``ValueError``.

:meth:`Calibration.partition() <espargos.calibration.Calibration.partition>`
returns one resolved group per independent reference and leaves out states
without a current correction. Use it to process each coherent set separately.

Connecting needs the shared sensor in the same state in both measurements.
That means the same mode, frequency, sample rate, mode-specific settings,
boot and lock of the radio, within one clock group. This holds for native
WiFi, where a measurement does not relock the sensors. An IQ measurement
relocks the sensors it measures, so IQ groups cannot be extended this way.
See :ref:`calibration-sensor-selection`.

The same solution relates the two directions. A chain of measurements can
reach from one receive group over a shared sensor to a second receive group,
and from there over a TX–RX link to a transmit group. ``"F-delay"`` then
holds for the receivers of the first group and those transmitters, although
they were never measured together. :doc:`calibration-solver` works through
exactly this case.

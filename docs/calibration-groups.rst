Calibration groups and sensor subsets
=====================================

If we calibrate an eight-element array and subsequently use only four
of its antennas, we still know the relative phases of these four antennas.
The converse is less obvious. If we calibrate two sets of four antennas
independently, what do we know about the phase difference between an
antenna in the first set and one in the second?

.. _calibration-clock-groups:

Clock groups and calibration groups
------------------------------------

A :doc:`clock group <clock-groups>` tells us which sensors share a physical
clock. A :term:`calibration group` tells us which sensors we measured
against a common reference. Even with a shared clock, two independent
measurements can have an unknown phase and delay offset between them.

.. figure:: _static/calibration-coverage.svg
   :alt: Calibration can cover both arrays together, just three sensors, two groups at different frequencies, or separate RX and TX groups.

   Each color marks one group within an example. Matching colors across the
   two arrays mean that those sensors share one calibration measurement. Gray sensors
   are not covered. The examples are independent of one another.

For example, consider the six boards in :doc:`clock-groups`, all receiving
on the same WiFi channel. With one call we obtain three independent groups,
one for the 32 sensors of the kit and one for each standalone board.

.. code-block:: python

   result = pool.calibrate()
   for group in result.groups:
       print(group.mode, group.clock_group.hosts, group.sensors)

The pool checks the required reference roles before starting. Each clock
group is measured independently, so a loss of synchronization in one group
leaves the others usable. To process each group separately, select its
boards with ``pool.select(boards=group.hosts)`` for each ``group`` in
``pool.clock_groups``.

.. _calibration-sensor-selection:

Use a subset or measure it again?
-----------------------------------

Selecting sensors does not change a measurement. For example, on a
single board we can use four receivers from a previously calibrated array.

.. code-block:: python

   half = pool.select(sensors=[0, 1, 2, 3])
   half.require_calibration("FR")
   subset = pool.calibrations.select(sensors=half)

``subset`` retains the original reference. To use these sensors in a
subscription, pass ``sensors=half``. Call ``half.calibrate()`` only if
you want a new measurement.

Likewise, we can measure two boards of a kit or a named aperture.

.. code-block:: python

   pair = pool.select(boards=["192.168.1.3", "192.168.1.4"])
   result = pair.calibrate()

If the kit master is ``192.168.1.5``, it still supplies the reference
signal, although only the 16 selected sensors enter the measurement.
For a named aperture, use ``pool.apertures["panel"].calibrate()``.

One selection can include several modes. If sensors 0 and 1 receive WiFi
and sensors 2, 3 and 6 receive BLE, calling
``pool.select(sensors=[0, 1, 2, 3, 6]).calibrate()`` produces separate
WiFi and BLE groups.

Recalibrate IQ groups
----------------------

Measuring a new IQ reference relocks the selected radios, so the SDK
cannot replace part of an existing IQ group. Suppose the first group contains sensors 0, 1 and 2.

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
     - Creates an independent group, subject to the timing requirement below.

The rule applies separately to RX and TX at each frequency. A TX–RX
link measurement uses the existing corrections and does not replace
either group.

Suppose sensors 4 and 5 share a board with sensors 0 to 2. Establishing
the sample grid for sensors 4 and 5 would also restart sensors 0 to 2,
since the board synchronizes all IQ sensors together. We can therefore
calibrate sensors 4 and 5 separately only if their samples are already
synchronized and the board operates at 80 MSa/s. Otherwise, include all
active IQ sensors on the board in the calibration.

Within a clock group, select one IQ center frequency and one RX sample
rate. The transmitters need prepared waveforms of equal replay length and
rate. See :ref:`calibration-tx-choice` for the additional requirements
of each TX procedure.

IQ calibration changes modes and tuning only within the selection. Shared
reference and capture controls briefly interrupt normal reception and pause
transmission on participating boards. These settings are restored afterward.
Since the pilots would fire a signal trigger, the SDK temporarily
switches such boards to interval capture.

.. _calibration-joining:

Join native WiFi measurements
------------------------------

Unlike an IQ reference measurement, a native WiFi reference measurement
leaves the radios locked. We can therefore measure a receiver twice and
use it to relate two references, provided that its hardware state stays
the same.

For example, on a single-board pool with WiFi reference generation
enabled, calibrate the two halves separately and then measure one sensor of
each half in a third calibration::

   from espargos import Pool, WiFiReference

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=5, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).calibrate(WiFiReference())
       pool.select(sensors=[4, 5, 6, 7]).calibrate(WiFiReference())
       print(pool.calibrations.covers(pool))    # True
       print("FR" in pool.calibration_provides())  # False

       pool.select(sensors=[3, 4]).calibrate(WiFiReference())
       pool.require_calibration("FR")

After the first two measurements, every receiver has a correction. We
still cannot compare sensors 0 and 7, since each correction refers to a
different set of four receivers. The third measurement gives us the
missing difference between sensors 3 and 4. We can now compare 0 with 3,
3 with 4 and finally 4 with 7.

All three measurements remain in the store. The receiver combines them
automatically when correcting a packet. Keep the intermediate sensors
in the store even if you only process signals from the two outer sensors.
Restricting the stored measurements to 0 and 7 would remove the connection.

To inspect the resulting reference, see :ref:`calibration-response`.
:doc:`calibration-solver` works through a numerical example that also
includes a TX–RX link.

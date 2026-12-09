.. _pool-clock-groups:

Clock groups
============

The eight sensors on one ESPARGOS board share a 40 MHz clock. Each sensor
uses it to set its sampling rate and tune its radio. If you add a second
board and tune it to the same WiFi channel, both boards can receive the same
packet. With each board running on its own clock, though, small differences
in clock frequency cause their sample timing and carrier phase to drift apart.

To use the sensors on both boards together for direction finding, connect
the boards to a shared clock through their SYNC ports. The common clock keeps
the radios in step. Calibration measures the phase and delay offsets that
remain, so you can compare the signal phase at one sensor with the phase at
another. See :doc:`combined-arrays` for the wiring.

Measurements you can combine
----------------------------

In pyespargos, the boards that share a clock form a **clock group**.
A board using its own internal clock forms a group of one. You can work with
several groups in the same pool.

.. figure:: _static/clock-groups.svg
   :alt: Four boards connected to one reference splitter and two standalone boards, each using its own clock.

   The four-board kit shares one clock. Each standalone board has its own,
   giving three clock groups across six boards.

Two examples illustrate when a shared clock matters:

* **Angle of arrival.** A wave arriving at an angle reaches some antennas
  before others. Within a clock group, you can use the resulting phase
  differences and the known antenna positions to estimate the arrival angle.
  Calibration accounts for phase offsets in the receivers.
* **Time of arrival.** To tell how much earlier a signal reached one receiver
  than another, their timestamps need a common time reference. Within a clock
  group, calibration can account for differences in receiver delay. Across
  independent groups, a timestamp difference also includes the unknown offset
  between their clocks, even when both receivers identify
  :ref:`the same packet <wifi-packet-matching>`.

Running a demo
--------------

In demos that accept board addresses, use ``-g`` (or ``--clock-group``) once
per independent clock. Separate boards sharing a clock with commas. For
example, to view CSI from a pair of boards sharing a clock and a third
board running on its own clock::

   python demos/wifi/instantaneous-csi/main.py -g 192.168.1.3,192.168.1.4 -g 192.168.1.5

A positional comma-separated list of addresses puts all listed boards in one
clock group.
For demos that need antenna positions, use an :doc:`array layout file
<array-layouts>` with ``-c``.

Describing your setup in Python
-------------------------------

Boards passed directly to ``Pool`` form one clock group. Use ``Pool(board)``
for a standalone array or ``Pool([a, b, c, d])`` for four boards sharing a
clock. For the setup in the figure, give the pool one ``ClockGroup`` per
clock::

   from espargos import ClockGroup, Pool

   kit = ClockGroup([
       "192.168.1.3", "192.168.1.4", "192.168.1.5", "192.168.1.6",
   ])
   standalone_a = ClockGroup(["192.168.1.7"])
   standalone_b = ClockGroup(["192.168.1.8"])

   with Pool(clock_groups=[kit, standalone_a, standalone_b]) as pool:
       pool.configure(mode="wifi", channel=6)
       result = pool.calibrate()

Here one call calibrates all three arrays. Each array gets its own phase
reference. See :ref:`calibration-clock-groups` for how to tell which sensors
were calibrated together.

List each measurement board once, in the group that supplies its clock.
With ``clock_groups=``, the order of the groups and the boards within them
determines the board order in your data. In this example the kit occupies
the first four board positions, followed by the two standalone boards.

If you also want to describe where the boards are mounted, use an
:doc:`array layout file <array-layouts>`. You can place independently clocked
boards side by side in the same layout. In a layout file, the top-level
``boards`` entries determine board indexing in the order they appear.

.. _choosing-the-clock-master:

The board that supplies the clock
---------------------------------

Each controller has a reference-source setting, which you choose in the
Settings of its web interface. When the pool opens, it reads that setting.
A standalone board can use **Internal** or **Master**. In a group with
several controllers, one must be set to **Master** and the others to
**Slave**. A slave can report its setting, but it cannot tell which
master its cable leads to. This is why you describe the groups yourself
and can usually let pyespargos identify the master.

If you know which board supplies the clock and want to check the controller
configuration, pass its address as ``master=``::

   pair = ClockGroup(["192.168.1.3", "192.168.1.4"], master="192.168.1.3")

The group keeps the address as ``pair.master_host`` and its boards as
``pair.hosts``.

When a third board supplies the clock for two receiving boards, include all
three in the group. Select the receivers when calibrating their sensors::

   group = ClockGroup(["192.168.1.2", "192.168.1.3", "192.168.1.4"], master="192.168.1.2")
   with Pool(clock_groups=[group]) as pool:
       receivers = pool.select(boards=["192.168.1.3", "192.168.1.4"])
       receivers.calibrate()

A named aperture in an :doc:`array layout file <array-layouts>` can also
select the receivers by physical placement.

If the settings disagree with your declaration, the pool warns when it
opens. For example, if two boards in one group report **Master**, check
their reference cables and settings. Individual sensor reports remain
available, but measurements that require a shared clock need the conflict
resolved first. The ``master=`` argument checks the setting without changing it.

To see which controller the pool identified, call ``pool.master_for(group)``
on an open pool, where ``group`` is one of ``pool.clock_groups``. It returns the master board or raises an error identifying
the group whose clock source could not be resolved. The pool checks the
settings again when it reconnects and before calibration.

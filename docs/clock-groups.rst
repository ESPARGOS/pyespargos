.. _pool-clock-groups:


Clock groups
============

.. figure:: _static/clock-groups.svg
   :alt: One pool containing a four-board kit on a shared clock and two standalone boards on internal clocks.

   A kit and two standalone arrays share a pool. Each clock defines a separate timing reference.

All 48 antennas can report CSI for :ref:`the same WiFi packet <wifi-packet-matching>`.
For example, you can compare its received power at three locations. To compare
phase across the 32 kit antennas, calibrate them together. The shared clock
keeps them in step, and calibration measures their relative phase and delay.
Each standalone board can measure a direction using its own eight antennas.

An :ref:`aligned IQ capture <iq-capture-groups>` comes from one group.
Sample 100 on the kit and sample 100 on a standalone board can correspond to
different instants. See :doc:`combined-arrays` if you want to wire several
boards to the same clock.

Declare the groups
------------------

A clock group lists the measurement boards wired to one clock source.
For a single board, keep using ``Pool(board)``. For a kit sharing a clock,
keep using ``Pool([a, b, c, d])``. Both forms declare one clock group.
When several clocks are in use, describe the wiring explicitly::

   from espargos import ClockGroup, Pool

   kit = ClockGroup([
       "192.168.1.3", "192.168.1.4", "192.168.1.5", "192.168.1.6",
   ])
   standalone_a = ClockGroup(["192.168.1.7"])
   standalone_b = ClockGroup(["192.168.1.8"])

   with Pool(clock_groups=[kit, standalone_a, standalone_b]) as pool:
       pool.configure(mode="wifi", channel=6)
       result = pool.calibrate()

This pool owns six measurement boards. The kit can contribute 32 antennas
to a coherent measurement, and each standalone board can contribute eight.
In this constructor, the order of ``pool.boards`` follows the group list and
then the board list within each group. Pass either the board
argument or ``clock_groups=``.
Each group must have at least one measurement board, and a controller can
belong to only one group. The constructor can check these rules offline.

.. _choosing-the-clock-master:

Choosing the master
-------------------

The pool reads the controllers' reference-source settings when it opens.
A standalone board may report **Internal** or **Master**. A group with two
or more controllers needs exactly one **Master**, with every other controller
set to **Slave**. These settings identify the source within the group you
declared. A slave cannot report which master its cable leads to.

Usually you can omit ``master=``. Supply it to check an expected master or to
give the address of a controller that only supplies the reference::

   # Both boards contribute antennas. The first board supplies the clock.
   pair = ClockGroup(["192.168.1.3", "192.168.1.4"], master="192.168.1.3")

   # A dedicated controller supplies the clock to both measurement boards.
   pair = ClockGroup(["192.168.1.3", "192.168.1.4"], master="192.168.1.2")

In the second example the pool also opens the reference controller. Its
sensors occupy no positions in the geometry, receive buffers or calibration
result. If a board contributes antennas in other
measurements, include it in the group and use ``pool.select(boards=...)``
to choose which antennas to measure on this occasion.

Opening a pool warns if the reported roles disagree with the declaration.
For example, if two kit boards report Master, the warning names both boards.
You can still read individual sensor reports. An operation that needs a common
timebase must reject that group until the roles are corrected. Supplying
``master=`` never reconfigures a board or overrides a conflicting role.

To inspect an open pool, iterate over ``pool.clock_groups``.
``pool.master_for(group)`` returns the resolved ``Board``, including a
reference-only controller, or raises an error naming the unresolved group.
The pool checks the roles again when reconnecting and before calibration. See
:ref:`calibration-clock-groups` to determine which antennas can
actually be used together.

Layout files
------------

Existing layouts with a flat ``boards:`` mapping describe one clock group by
default. Layout files keep their existing board order and antenna indexing.
To describe several groups, add ``clock_groups:`` alongside ``boards:`` and
``array:`` under ``combined-array:``. Use the board names from the layout,
so changing a host address leaves the group membership intact.

.. code-block:: yaml

   clock_groups:
     - boards: [ba1, ba2, ba3, ba4]
       master: ba3
     - boards: [standalone_a]
     - boards: [standalone_b]

Every measurement board in the layout must occur exactly once. For a
reference-only controller, give its address in ``master:`` and omit it from
the measurement board mapping.

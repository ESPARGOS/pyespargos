Array layout files
==================

With one board, the SDK knows where the eight sensors are. With several
boards it does not. It cannot tell which boards share a clock, how long
the reference cables are, or where each board is mounted. A layout file
supplies this information. You write it once for your installation, in
YAML, and load it with
:meth:`Pool.from_config() <espargos.pool.Pool.from_config>`.

The file has three parts. Its board list names the boards and sets the
order of incoming measurements. Clock groups describe the reference
wiring. Apertures describe the physical arrangement. An aperture is one
flat panel of boards with a common sensor grid.

Layout editor
-------------

The editor below builds a layout file in your browser. Start with a kit preset or add boards to the placement grid. Drag a board to
move it, or select it and use the arrow keys. Select a board in the clock group
tree to edit its address, wiring or aperture. Choose **Unplaced** if its
position is unknown. Removing an aperture keeps its boards in the pool.

In **3D preview**, drag to orbit and scroll or pinch to zoom. The arrow keys
and plus and minus keys work when the preview has keyboard focus. To see several
panels together, give each a world pose under **Aperture settings**, then choose
**Apertures with a world pose** in the preview. Download the YAML to load it
with Python or pass it to a demo with ``-c layout.yml``.

.. raw:: html
   :file: includes/array-editor.html

Board inventory and clock wiring
--------------------------------

Suppose two panels face different parts of a room. Both receive their reference
clock from a third board. All three belong to the pool and share a clock.
Only the two panels need placements:

.. code-block:: yaml

   boards:
     reference: {host: 192.168.1.2}
     front: {host: 192.168.1.3}
     side: {host: 192.168.1.4}

   clock_groups:
     - boards: [reference, front, side]
       master: reference
       reference_cables:
         front: {length_m: 1.0, velocity_factor: 0.76}
         side: {length_m: 2.0, velocity_factor: 0.76}

   apertures:
     front_wall:
       boards:
         front: {top_left: [0, 0]}
       pose:
         position: [0, 0, 1.5]
         column_direction: [1, 0, 0]
         row_direction: [0, 0, -1]
     side_wall:
       boards:
         side: {top_left: [0, 0], rotation_deg: 180}
       pose:
         position: [2, 1, 1.5]
         column_direction: [0, 1, 0]
         row_direction: [0, 0, -1]

Each board belongs to one clock group. With no ``clock_groups`` entry the
pool assumes a shared clock. The optional ``master`` names a member whose
reference setting the pool should check. Otherwise the pool discovers the
master from the boards' settings. See :doc:`clock-groups`.

Reference cable lengths are measured in metres from the splitter to each board.
The velocity factor is the signal speed in the cable divided by the speed of
light. Calibration uses these values to correct relative delays. Equal cables
can all use the default length of zero.

A board can transmit, receive or supply a reference regardless of placement.
For example, to calibrate the front panel using the reference board::

   from espargos import Pool

   with Pool.from_config("layout.yml") as pool:
       front = pool.apertures["front_wall"]
       front.calibrate()

Calling ``pool.calibrate()`` selects all pool sensors. A panel can contain
boards from several clock groups, in which case each group has its own phase
and time reference. See :doc:`calibration`.

.. _installation-residual:

Installation residual
---------------------

The cabled reference reaches each sensor through the REF network. It does not
pass through the antenna feeds, and the mounting can add further offsets. The
optional ``installation_residual`` section stores the per-sensor phase and
delay that remain after reference calibration:

.. code-block:: yaml

   installation_residual:
     front:
       frequency_hz: 2462000000.0
       phase_rad: [0.0, 0.12, -0.31, 0.05, 0.22, -0.08, 0.17, -0.19]
       delay_s: [0.0, 1.1e-10, -6.0e-11, 4.0e-11, 9.0e-11, -3.0e-11, 7.0e-11, -1.2e-10]

Each entry is keyed by a board name from ``boards`` and needs all three
fields. ``phase_rad`` and ``delay_s`` each hold eight values in sensor-index
order (0–7), not in row and column order. ``frequency_hz`` is the frequency
at which the phases apply. Boards without an entry get no residual.

``Pool.from_config()`` reads the section into ``pool.installation_residual``.
The pool adds the residual to every receive correction it measures for a
listed board, in every receive mode, before publishing the result to
``pool.calibrations``. The delay is added to the correction's delay. The
phase is referred from ``frequency_hz`` to the frequency of the measurement
using that delay. Transmit corrections are unchanged.

Measure the residual with the combined-array calibration demo. Calibrate
the array, place a transmitter far away in front of it and pass an output file:

.. code-block:: console

   python demos/wifi/combined-array-calibration/main.py -c layout.yml --outfile residual.yml

On exit, the demo writes an ``installation_residual`` section to
``residual.yml``. It holds the phase and delay per sensor that make the
averaged over-the-air response flat across the array. Copy it into the layout
file. The values are relative, with a mean delay of zero. A residual that the
layout already contained is included in the written values.

Placing and rotating boards
---------------------------

Viewed from the antenna face, grid rows increase downwards and columns to the
right. Adjacent cells are 6 cm apart. Set ``top_left: [row, column]`` to the
upper-left cell of a board's footprint after rotation, counting from zero.
``rotation_deg`` is the clockwise rotation in degrees, a multiple of 90 with
zero as the default. A board covers two rows and four columns at 0 or 180 degrees, and
four rows and two columns at 90 or 270 degrees.

Leave gaps by skipping grid cells. Board footprints must fit without overlap
within an aperture. Each board can have one placement. Rotating a board moves
its sensors and their antenna feed axes together. Here is the full 6 × 4 kit layout:

.. literalinclude:: ../config/aperture-kit-6x4.yml
   :language: yaml

.. _array-layout-pose:

Locating apertures in 3D
------------------------

An aperture can have a pose that places it in the room. The pose is given
in a right-handed coordinate system of your choice that all apertures
share. In that system,
``position`` is the centre of the antenna in grid cell ``[0, 0]`` in metres.
That is the top-left cell of the aperture, row 0 and column 0, as seen
from the front. The position refers to this cell even if it is empty. The two direction vectors point along increasing columns and
increasing rows. Supply any two nonzero perpendicular vectors. The editor and Python
normalize each direction, so ``[0, 0, -3]`` points the same way as ``[0, 0, -1]``.
Boresight points along the cross product of the row and column directions.
Omit the pose if you only know the local layout.

Use ``front.geometry.world_positions()`` for the 3D antenna centres and
``front.geometry.world_axes()`` for each antenna's board-local column axis,
row axis and boresight in world coordinates. Both results are indexed by
aperture row and column, with NaN at empty cells.

Each aperture's ``geometry`` is an
:class:`ArrayGeometry <espargos.array_geometry.ArrayGeometry>`. Its
``pose`` is the :class:`AperturePose <espargos.array_geometry.AperturePose>`
from the file, with ``position``, ``column_direction``, ``row_direction``
and ``boresight``::

   front = pool.apertures["front_wall"]
   print(front.geometry.pose.boresight)
   print(front.geometry.world_positions().shape)   # (rows, columns, 3)

Mapping measurements to an aperture
-----------------------------------

Raw measurements retain their pool-wide board, row and column axes. Select a
grid to display one panel. The data has the captures on its first axis::

   geometry = pool.apertures["front_wall"].geometry
   grid = geometry.to_grid(csi)
   occupied = geometry.occupancy_mask

With a single aperture, ``pool.geometry`` accesses that grid directly.
``to_grid()`` masks gaps by default. Pass ``fill=0`` to preserve the sensor
spacing in a spatial FFT. For per-sensor statistics,
``geometry.in_grid_order(csi)`` returns the occupied cells in row-major order.

``geometry.indices`` holds, for each grid cell, the position of its sensor
in the flattened ``(board, row, column)`` data, or −1 for an empty cell.
``geometry.orientations`` gives the rotation of the board in each cell as
an :class:`AntennaOrientation <espargos.array_geometry.AntennaOrientation>`
(``N``, ``E``, ``S`` or ``W``), which you need when a rotated board swaps
the roles of its two antenna feeds. For a pool with one aperture,
``pool.indexing_matrix``, ``pool.antenna_orientations`` and
``pool.occupancy_mask`` return the same values.

Instantaneous CSI displays all boards in pool order. Camera demos use one
aperture. Except in the BLE camera, its boards must share a clock. The IQ
camera supports gaps with Bartlett, MVDR and MUSIC. Its 2D Root-MUSIC estimator
needs a filled rectangle.

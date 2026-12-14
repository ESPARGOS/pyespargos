Wiring a shared clock
=====================

A single ESPARGOS board has eight antennas. To build a larger array, you
can combine several boards. Their sensors can only be compared in phase if
all boards run from the same clock and receive the same calibration
reference. One board, the master, generates both signals. A splitter and
coaxial cables distribute them to all boards. This page describes that
wiring.

Use this setup to operate several ESPARGOS boards as one coherent array.
The boards can form a single aperture or be distributed across a room.
Each receives the same reference signal, including the board that generates it.
If your boards use independent clocks, go directly to :doc:`clock-groups`.

.. figure:: _static/phase-coherent-topology.png
   :alt: Phase-coherent star-topology setup
   :align: center
   :width: 550

   Distributed star-topology setup: the master's SYNC OUT drives a power amplifier (PA) whose output feeds an RF power splitter. One splitter port returns to the master's own SYNC IN. The rest feed the slaves. The diagram shows only the synchronization (SYNC) cables. For up to four devices, the PA and splitter can be combined into a single *ESPARGOS Splitter* unit (dashed box).

Hardware setup
--------------

One board acts as the master. Its SYNC OUT carries both the 40 MHz clock
and the 2.4 GHz phase reference. Connect the splitter outputs to the SYNC IN
ports on all boards. The slaves and the master then receive the same reference.

.. figure:: _static/sync-ports.png
   :alt: SYNC IN and SYNC OUT ports
   :align: center
   :width: 300

   The two SMA reference-signal ports, **SYNC IN** and **SYNC OUT**, on the side panel of each ESPARGOS device.

Wire the devices in a **star topology** (see schematic above):

* The **master** generates the shared reference (40 MHz clock + 2.4 GHz phase, with DC bias) and outputs it on its **SYNC OUT** port.
  The master must also receive the reference back on its own **SYNC IN** port, so that it locks onto the same distributed signal as its slaves.
* Each **slave** receives the reference on its **SYNC IN** port only.
* Because the master must also receive the reference back, the SYNC OUT signal is **always** routed through an RF power splitter, with one output port per node, *including the master itself*.
* Use matched cables from the splitter outputs to the boards so the reference
  reaches each board with the same delay. For unequal cables, enter their
  lengths and velocity factors under the clock group's ``reference_cables``
  in the :doc:`array layout file <array-layouts>`.

Choosing a splitter and amplifier
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
The RF power splitter must pass both the 40 MHz clock signal and the 2.4 GHz phase reference signal.

* **For two arrays (one master and one slave),** a low-cost resistive RF splitter is sufficient.
  No power amplifier is needed.
* **For more than two arrays,** insert a **wideband RF power amplifier** between the master's SYNC OUT and the splitter to make up for the splitter's loss.
  The amplifier and the splitter must both work at 40 MHz and at 2.4 GHz.
  We recommend a **resistive splitter**, because resistive splitters are wideband by design.

The signal at the SYNC IN of each ESPARGOS device must be strong enough for stable operation.
The level of the clock signal matters most. The phase reference signal is less critical.

.. note::
   For up to four devices (one master and up to three slaves), an *ESPARGOS Splitter* (a single unit combining the power amplifier and the RF power splitter) is available from the manufacturer upon request.

.. note::
   Noisy or unstable phase measurements often mean that the clock signal is too weak.
   Choose an amplifier that brings it to about 1 Vpp at the SYNC IN of each ESPARGOS.
   Do not exceed 3.3 Vpp.

.. warning::
   A device configured as master actively drives **SYNC OUT** with strong 40 MHz and 2.4 GHz signals.
   An open, unterminated, or poorly shielded SYNC OUT can radiate the 2.4 GHz signal like an antenna, which may interfere with other equipment or violate local regulations.
   Never run a master with SYNC OUT left open. Route it through shielded SMA cabling into a splitter, or terminate the port.

Set the reference source
------------------------

The reference role describes the wiring. It is independent of whether the
sensors use WiFi, IQ RX or IQ TX. In the web interface, open **Settings**,
then **Reference signal settings**, and select the source for each board:

* **Internal**: a standalone array uses its own clock and reference generator.
* **Master (OUT + IN)**: the board generates the shared reference and receives
  it back through the splitter on SYNC IN.
* **Slave (IN only)**: the board receives the master's reference on SYNC IN.

.. figure:: _static/web-reference-signal.png
   :alt: Reference signal source set to Master in the web interface
   :align: center
   :width: 600

   The reference signal source of the master, under **Reference signal
   settings**.

.. warning::

   The reference role must match the wiring. A slave without a clock on
   SYNC IN cannot boot its sensors. Leave standalone boards on **Internal**.

.. _reference-policy-setup:

Set the reference policy to Manual
----------------------------------

The shared clock is always present. The reference packets that calibration
measures are only sent when the master's generator is switched on. The
reference policy says who switches it. Always set it to **Manual**, on every
board, master and slaves alike. The library then switches the generator of
the master on for a calibration and off again afterwards.

Open **Settings**, then **WiFi settings**, and choose **Manual** under
**Reference Generation**. Click **Save and apply**. If you use Bluetooth LE,
do the same under **Bluetooth LE settings**.

.. figure:: _static/web-reference-policy.png
   :alt: Reference Generation set to Manual in the WiFi settings
   :align: center
   :width: 600

   **Manual** reference generation in the WiFi settings.

**Manual** needs current controller firmware. If the choice is missing,
update the firmware on the **Update** page. See :ref:`reference-policy` for
what the other choices do.

.. note::

   Selecting the reference input on a slave does not make the master generate
   a calibration signal. Calibrate the connected boards in one call through one
   :class:`Pool <espargos.pool.Pool>` so the library controls both the source and the receivers.

Check the master
----------------

Open the kit layout and check that Python identifies the board wired to
the splitter input::

   from espargos import Pool

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       group, = pool.clock_groups
       print(pool.master_for(group).host)

If the reference cables have different lengths, enter them in the
:doc:`array layout file <array-layouts>` so calibration can correct their relative delays.

See :doc:`calibration` to measure the kit's phase and delay corrections.
For clock discovery or additional independently clocked arrays,
see :doc:`clock-groups`.

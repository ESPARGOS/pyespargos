Wiring a shared clock
=====================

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

Choose one board as the master. Its SYNC OUT carries both the 40 MHz clock
and the 2.4 GHz phase reference. Connect the splitter outputs to the SYNC IN
ports on all boards. The slaves and the master then receive the same reference.

.. figure:: _static/sync-ports.png
   :alt: SYNC IN and SYNC OUT ports
   :align: center
   :width: 300

   The two SMA reference-signal ports, **SYNC IN** and **SYNC OUT**, on the side panel of each ESPARGOS device.

Wire the devices in a **star topology** (see schematic above):

* The **master** generates the shared reference (40 MHz clock + 2.4 GHz phase, with DC bias) and outputs it on its **SYNC OUT** port.
  Crucially, the master must also receive the reference back on its own **SYNC IN** port, so that it locks onto the same distributed signal as its slaves.
* Each **slave** receives the reference on its **SYNC IN** port only.
* Because the master must also receive the reference back, the SYNC OUT signal is **always** routed through an RF power splitter, with one output port per node, *including the master itself*.
* **All cables from the splitter outputs to the devices must be identical in length and type.**
  Any difference in electrical length introduces a fixed phase offset between the devices.
  (Alternatively, describe known cable lengths in the array configuration
  so calibration can account for them.)

Choosing a splitter and amplifier
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
The RF power splitter must be sufficiently wideband to pass both the 40 MHz clock signal and the 2.4 GHz phase reference signal cleanly, without significant attenuation, distortion, or phase imbalance between its output ports.

* **For two arrays (one master and one slave):** a simple, low-cost resistive RF splitter is sufficient.
  No power amplifier is needed. The master's SYNC OUT provides enough signal amplitude for the calibration signal.
* **For more than two arrays:** insert a **wide-band RF power amplifier** between the master's SYNC OUT and the splitter to offset the splitter's insertion loss.
  Both the amplifier and the splitter must operate across the full required range, i.e., they must amplify and split both the 40 MHz clock signal and the 2.4 GHz phase reference signal.
  A **resistive splitter** is recommended, as resistive splitters are inherently wideband.

In any case, make sure that the signal power at the SYNC IN of each ESPARGOS device is sufficient for stable operation.
The power of the clock signal is the most critical. The phase reference signal is less critical.

.. note::
   For up to four devices (one master and up to three slaves), an *ESPARGOS Splitter* (a single unit combining the power amplifier and the RF power splitter) is available from the manufacturer upon request.

.. note::
   If your phase measurements appear noisy or unstable, this may be caused by the amplitude of the clock signal being too low.
   Make sure to choose a suitable power amplifier to boost the clock signal to the desired level.
   A voltage level of 1 Vpp at the SYNC IN of each ESPARGOS is definitely sufficient.
   Make sure not to exceed 3.3 Vpp.

.. warning::
   A device configured as master actively drives **SYNC OUT** with strong 40 MHz and 2.4 GHz signals.
   An open, unterminated, or poorly shielded SYNC OUT can radiate the 2.4 GHz signal like an antenna, which may interfere with other equipment or violate local regulations.
   Never run a master with SYNC OUT left open: always route it through shielded SMA cabling into a splitter, or terminate the port.

Set the reference source
------------------------

The reference role describes the wiring. It is independent of whether the
sensors use WiFi, IQ RX or IQ TX. In the web interface's **Settings**, select
**Reference Signal Source** for each board:

* **Internal**: a standalone array uses its own clock and reference generator.
* **Master (OUT + IN)**: the board generates the shared reference and receives
  it back through the splitter on SYNC IN.
* **Slave (IN only)**: the board receives the master's reference on SYNC IN.

.. figure:: _static/web-reference-signal.png
   :alt: Reference source and WiFi reference generation settings
   :align: center
   :width: 600

   Reference-source selection and the WiFi phase-reference policy.

.. warning::

   The reference role must match the wiring. A slave without a clock on
   SYNC IN cannot boot its sensors. Leave standalone boards on **Internal**.

For WiFi calibration, set **Generate Phase Reference** to **During
calibration** on the master and **Never** on slaves. This setting controls
WiFi reference packets, not the shared 40 MHz clock. IQ calibration uses
custom IQ reference signals instead. The Python calibration routines select
the required controller radio function and coordinate acquisition across
boards.

.. note::

   Selecting the reference input on a slave does not make the master generate
   a calibration signal. Calibrate the connected boards together through one
   :class:`Pool <espargos.pool.Pool>` so the library controls both the source and the receivers.

Check the master
----------------

Open the kit layout and check that Python identifies the board wired to
the splitter input::

   from espargos import Pool

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       group, = pool.clock_groups
       print(pool.master_for(group).host)

Each board's ``cable.length`` is in metres. Set ``cable.velocity_factor``
to the propagation speed specified by the cable manufacturer, expressed as
a fraction of the speed of light. Calibration uses these values to correct
for differences in cable delay.

See :doc:`calibration` to measure the kit's phase and delay corrections.
For a dedicated reference controller or additional independent arrays,
see :doc:`clock-groups`.

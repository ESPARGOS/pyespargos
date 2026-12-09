.. _calibration-range-zero:

IQ timing and range zero
========================

RX calibration aligns receivers with one another. TX calibration does the
same for transmitters. Neither determines the remaining hardware delay
between TX and RX. Measuring it separately lets us distinguish hardware delay
from the signal's travel time along the measured path.
:meth:`pool.calibrate_tx_rx_delay() <espargos.pool.Pool.calibrate_tx_rx_delay>` sends its own probes through
the selected path, then restores the application waveforms and settings.
The default is the reference network. Antenna paths are also supported.
The pool keeps the returned record in ``pool.calibrations.links`` while the
RX and TX groups it relates stay calibrated.

.. code-block:: python

   pool.calibrate(iq_tx={"method": "monitor"})   # or "reciprocity"
   timing = pool.calibrate_tx_rx_delay()

   hardware_delay_s = timing.delays_s[transmitter]
   propagation_delay_s = measured_delay_s - hardware_delay_s

Select one RX calibration group and one TX calibration group. Both must
belong to the same :doc:`clock group <clock-groups>` and use the same frequency.
Prepare the TX buffers and :doc:`calibrate the sensors <calibration>` first. Sensors within
each group share a phase reference. Timing probes temporarily use 80 MSa/s
reception, then restore the selected RX rate and application waveforms.
The TX replay length stays unchanged. For buffers longer than 1024 samples,
the probe repeats every 1024 samples. The reference path must be shorter than
this probe period to avoid ambiguous delays. Changing the TX replay length
invalidates the calibration.
``transmitter`` is a :class:`Sensor <espargos.calibration.Sensor>` from the TX selection.

Use :meth:`pool.select(sensors=...).calibrate_tx_rx_delay() <espargos.pool.SensorSelection.calibrate_tx_rx_delay>` to measure a subset,
including both TX and RX sensors. Below 80 MSa/s, include all active RX sensors
on each affected board because the RX rate is shared. Independent groups need
separate timing records.

The reference path must provide coupling between sensor ports. We subtract
the modeled delays of board traces and configured cables. Any splitter or
cable delay missing from that model remains a range error.

For an antenna path, supply its propagation delay explicitly::

   timing = pool.calibrate_tx_rx_delay(
       path="antenna_r",
       reference_delays_s={(tx, rx): path_delay_s for tx in tx_sensors
                           for rx in rx_sensors},
   )

Timing between already calibrated groups
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Suppose 32 transmitters already share a calibrated replay time origin and 32
receivers share a calibrated capture time origin. The remaining quantity for
range zero is the delay between these origins. A pilot measures that delay
plus its propagation time. On an antenna path, use the **one-way** distance
between the TX and RX antennas, even when the eventual application is radar.

For example, given TX and RX selections from the same pool and known antenna
positions in metres in a common coordinate system::

   import math

   link = pool.select(sensors=[*tx_group.sensors, *rx_group.sensors])
   flight_times = {
       (tx, rx): math.dist(position_m[tx], position_m[rx]) / 299_792_458
       for tx in tx_group.sensors for rx in rx_group.sensors
   }
   timing = link.calibrate_tx_rx_delay(
       path="antenna_r", reference_delays_s=flight_times, method="group",
   )

The default method (``"per_tx"``) probes each TX in turn with all selected
receivers listening and returns an individual correction for each TX. Use it
to check for residual timing differences between transmitters.
With ``method="group"``, the within-group timing corrections must already be
accurate enough for the intended measurement. The routine tries transmitters
in random order without replacement. It checks two batches of captures for each
path, subtracts the known flight times, and looks for agreement first among
receivers and then among distinct transmitters. Each TX gets one vote. A
strong reflection on a single link therefore cannot dominate by signal power.

The measurement stops when three distinct transmitters (or all TXs for a
group smaller than three) agree to within a quarter of an 80 MSa/s sample,
about 3.1 ns. They must form a strict majority of the usable TX estimates.
The same agreement window is used across usable receivers in each turn.
Only paths listed in ``reference_delays_s`` are probed in group mode, so
a sparse table of measured line-of-sight distances is sufficient.
Missing captures, clipped links and isolated outliers can be skipped. If the
remaining transmitters cannot supply enough matching observations, the
measurement stops early with an error. The accepted delay applies to
every selected transmitter, including those that were never probed. Over the
air, choose paths where the direct signal is detectable. A reflection common
to most measured paths can still bias the result. The measured delay is
ambiguous modulo the repeating probe period. Group mode uses a common
period that fits every candidate TX replay buffer.

We can also remove the hardware delay directly from a channel spectrum::

   channel *= timing.response(transmitter, frequencies_hz)

``frequencies_hz`` contains absolute RF frequencies, as for RX corrections.
Apply the RX correction first. The sensor already applies its TX correction.
The timing correction then places the delay origin at the antenna feeds.
It corrects delay, but does not measure the remaining common carrier-phase
offset between TX and RX.

If a separate instrument or application has measured a known path, use
:meth:`TxRxDelayCalibration.from_reference(calibration, measured_delay_s=..., reference_delay_s=...) <espargos.iq.calibration.tx_rx_delay.TxRxDelayCalibration.from_reference>` to store its result. Select one coherent RX group
and TX group from :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`. Independent groups or different
frequencies need separate timing records.

Reusing TX–RX delay calibration after mode changes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:attr:`pool.calibrations <espargos.pool.Pool.calibrations>` retains RX and TX corrections independently. At a fixed
frequency, IQ RX/TX switches preserve RF phase but restart the sample engine.
:meth:`pool.configure() <espargos.pool.Pool.configure>` adjusts the retained corrections to the reported sample
start time automatically. Both directions must have been calibrated beforehand.
Retuning, changing sample rate or TX replay length, entering WiFi, or rebooting
requires recalibration.

For example, after measuring both directions for the selected transmitters::

   transmitters.stop_transmission()
   transmitters.configure(mode="iq_rx")
   # These sensors receive using their retained RX corrections.
   transmitters.configure(mode="iq_tx")
   calibration = pool.calibrations
   timing = timing.for_calibration(calibration)
   transmitters.start_transmission()

:meth:`timing.for_calibration() <espargos.iq.calibration.tx_rx_delay.TxRxDelayCalibration.for_calibration>` checks that the original measurement groups still
cover these sensors. Use the updated RX corrections for subsequent captures.
The sensors already apply the updated TX corrections.

:meth:`pool.refresh_calibration() <espargos.pool.Pool.refresh_calibration>` explicitly checks when each sensor started sampling or playing its waveform, briefly
changing and restoring the capture trigger. Call it outside capture callbacks.
The pool must be the sole configuration owner. After changes through another
application or direct board API calls, recalibrate. Mode changes are blocking
control operations and do not provide sample-timed TX/RX switching.


For a radar measurement that uses this correction, see :doc:`iq-radar`.

.. _calibration-range-zero:

TX–RX delay and range zero
==========================

A radar measures distance from the time a signal needs to travel to a
target and back. The measured time also contains the delay of the
transmit and receive hardware. Unless that part is known, every distance
is off by the same unknown amount, and zero on the range axis is not at
the antenna.

RX calibration aligns the receivers with one another, and TX calibration
does the same for the transmitters. Neither tells how late a transmitter
is relative to the receivers.
:meth:`pool.calibrate_tx_rx_delay() <espargos.pool.SensorSelection.calibrate_tx_rx_delay>`
measures this delay for each transmitter. The selected sensors send probes
over a path of known length, and the known travel time is subtracted from
the measured one. The method works for IQ and for WiFi sensors, on the
pool or on a selection. It restores all settings and waveforms afterwards.

.. code-block:: python

   pool.calibrate()
   timing = pool.calibrate_tx_rx_delay()

   hardware_delay_s = timing.delays_s[transmitter]
   propagation_delay_s = measured_delay_s - hardware_delay_s

``transmitter`` is a :class:`Sensor <espargos.calibration.Sensor>`. The
result is a
:class:`TxRxDelayCalibration <espargos.iq.calibration.tx_rx_delay.TxRxDelayCalibration>`.
The pool keeps it in ``pool.calibrations.links`` for as long as the
calibration it was measured with stays valid.

The path
--------

By default, the probes travel through the reference network from one
sensor to another. The SDK subtracts the delays of the board traces and of
the reference cables from the layout file. A splitter or cable that is
missing from that model remains as a range error.

For a path over the antennas, supply the travel time of each link
yourself. Use the one-way distance between the two antennas::

   timing = pool.calibrate_tx_rx_delay(
       path="antenna_r",
       reference_delays_s={(tx, rx): distance_m[tx, rx] / 299_792_458
                           for tx in tx_sensors for rx in rx_sensors},
   )

With ``method="per_tx"``, the default, each transmitter gets its own delay.
``method="group"`` assigns one common delay to all transmitters. Use it
when the transmitters are already aligned with one another and only some
links have a known length.

IQ sensors
----------

Calibrate the receivers and the transmitters first and prepare the TX
buffers. The selection needs one RX and one TX calibration group in the
same :doc:`clock group <clock-groups>` and at the same frequency::

   pool.calibrate(iq_tx={"method": "monitor"})   # or "reciprocity"
   timing = pool.calibrate_tx_rx_delay()
   channel *= timing.response(transmitter, frequencies_hz)

``timing.response()`` removes the hardware delay from a channel spectrum
at absolute RF frequencies. Apply the RX correction first. The sensors
already apply their TX correction. The common carrier phase between TX and
RX stays unknown.

During the measurement, reception runs at 80 MSa/s. Below 80 MSa/s, select
all active RX sensors of each affected board, because the boards share the
RX rate. The probe repeats every 1024 samples at most, so the path must be
shorter than that. Changing the TX replay length invalidates the result.

In group mode, the routine probes transmitters in random order until three
of them agree to within a quarter of a sample, about 3.1 ns. Each
transmitter has one vote, so a strong reflection on one link cannot
dominate. Only the links listed in ``reference_delays_s`` are probed.

To store a delay that you measured with another instrument, use
:meth:`TxRxDelayCalibration.from_reference(calibration, measured_delay_s=..., reference_delay_s=...) <espargos.iq.calibration.tx_rx_delay.TxRxDelayCalibration.from_reference>`.

WiFi sensors
------------

In WiFi mode every sensor can transmit and receive, so there is no
separate TX calibration. Calibrate the sensors, then measure the delay.
Each selected sensor sends a few scheduled packets in turn while the
others receive them, which takes a few seconds::

   pool.configure(mode="wifi", channel=6)
   pool.calibrate()
   pool.calibrate_tx_rx_delay()

   def receive(packet):
       csi = pool.wifi.apply_calibration(packet, "lltf")
       csi = pool.wifi.apply_tx_timing(packet, csi)

   pool.wifi.measurements.subscribe(
       receive, accept_when=lambda p: p.is_scheduled_tx and p.has_tx_report and p.has_lltf)

``apply_tx_timing()`` is for packets that a sensor of the pool sent, see
:doc:`wifi-transmission`. It removes the transmit timestamp of the packet
and the measured delay of the transmitter. The delay that remains in the
CSI is the travel time from the transmitting to the receiving antenna. A
new WiFi calibration requires a new delay measurement.

Keeping the IQ delay across mode changes
----------------------------------------

At a fixed frequency, a switch between IQ RX and IQ TX keeps the RF phase
but restarts the sample engine.
:meth:`pool.configure() <espargos.pool.Pool.configure>` adjusts the kept
corrections to the new sample start time. Both directions must have been
calibrated before. Retuning, changing the sample rate or the TX replay
length, entering WiFi mode or rebooting requires a new calibration.

For example, after measuring both directions for the selected transmitters::

   transmitters.stop_transmission()
   transmitters.configure(mode="iq_rx")
   # These sensors receive using their retained RX corrections.
   transmitters.configure(mode="iq_tx")
   timing = timing.for_calibration(pool.calibrations)
   transmitters.start_transmission()

:meth:`timing.for_calibration() <espargos.iq.calibration.tx_rx_delay.TxRxDelayCalibration.for_calibration>`
checks that the original measurement still covers these sensors.
:meth:`pool.refresh_calibration() <espargos.pool.Pool.refresh_calibration>`
reads the sample start times again explicitly. It briefly changes and
restores the capture trigger, so call it outside capture callbacks. If
another application changed settings in the meantime, recalibrate.

For a radar measurement that uses this correction, see :doc:`iq-radar`.

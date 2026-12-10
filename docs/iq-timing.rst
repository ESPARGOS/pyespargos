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
is relative to the receivers. A **TX–RX link** measurement does. The
transmitting sensors send probes over a path of known length, and the
known travel time is subtracted from the measured one. It exists for IQ
sensors as :class:`IQTxRxLink <espargos.iq.calibration_procedures.IQTxRxLink>` and
for WiFi sensors as :class:`WiFiTxRxLink <espargos.wifi.calibration_procedures.WiFiTxRxLink>`.
Both restore all settings and waveforms afterwards.

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` runs
the link after it has calibrated the receivers and the transmitters. The
pool then knows the delay from every transmitter to every receiver, which
is calibration level ``"F-delay"``, see :ref:`calibration-levels`.

.. code-block:: python

   pool.calibrate()
   pool.require_calibration("FR+FT+F-delay")

   hardware_delay_s = pool.calibrations.tx_rx_delay(transmitter, receivers)
   propagation_delay_s = measured_delay_s - hardware_delay_s

``transmitter`` is a :class:`Sensor <espargos.calibration.Sensor>` and
``receivers`` a selection of the receiving sensors.
:meth:`tx_rx_delay() <espargos.calibration.CalibrationStore.tx_rx_delay>`
returns the delay that remains from that transmitter to the receivers once
their receive corrections are applied. It raises
:class:`CalibrationError <espargos.calibration.CalibrationError>` when no
measurement relates the two sides.

The pool stores the measurement as relations in ``pool.calibrations``, see
:ref:`calibration-relations`. They stay valid for as long as the sensors
they name keep their hardware state. The carrier phase between TX and RX
is not measured.

The path
--------

By default, the probes travel through the reference network from one
sensor to another. The SDK subtracts the delays of the board traces and of
the reference cables from the layout file. A splitter or cable that is
missing from that model remains as a range error.

For a path over the antennas, supply the travel time of each link
yourself. Use the one-way distance between the two antennas::

   from espargos import IQTxRxLink

   link = IQTxRxLink(
       path="antenna_r",
       known_delays_s={(tx, rx): distance_m[tx, rx] / 299_792_458
                       for tx in tx_sensors for rx in rx_sensors},
   )
   pool.calibrate(link)

With ``method="per_tx"``, the default, each transmitter gets its own delay.
``method="group"`` assigns one common delay to all transmitters. Use it
when the transmitters are already aligned with one another and only some
links have a known length.

A link procedure can follow the procedures that calibrate the sensors in
the same call, for example
``pool.calibrate(IQReciprocity(), IQTxRxLink(method="group"))``.

IQ sensors
----------

Calibrate the receivers and the transmitters first and prepare the TX
buffers. The selected receivers need one calibration reference, and so do
the selected transmitters, in the same :doc:`clock group <clock-groups>`
and at the same frequency::

   import numpy as np
   from espargos import IQMonitor, IQTxRxLink

   pool.calibrate(IQMonitor(), IQTxRxLink())   # or IQReciprocity()
   delay_s = pool.calibrations.tx_rx_delay(transmitter, receivers)
   channel *= np.exp(2j * np.pi * (frequencies_hz - center_hz) * delay_s)

The last line removes the hardware delay from a channel spectrum at
absolute RF frequencies, without shifting the carrier phase. Apply the RX
correction first. The sensors already apply their TX correction.

During the measurement, reception runs at 80 MSa/s. Below 80 MSa/s, select
all active RX sensors of each affected board, because the boards share the
RX rate. Changing the TX replay length invalidates the result.

Two options trade speed against accuracy. ``simultaneous`` is the number
of transmitters that share a capture, 8 by default. They can be on
different boards. Each of them then sends its own comb of every eighth
subcarrier. On one board this agrees with measuring one transmitter at a
time to a few hundredths of a nanosecond and takes about half as long.
With eight transmitters spread over several boards it takes less than half
as long. A comb only resolves the delay within an eighth of the probe
period, which is 0.4 µs for a 256-sample waveform and less than the
hardware delay. The first transmitter is therefore measured alone on all
subcarriers, and the others are placed on the repetition nearest to it.
With ``simultaneous=1`` every transmitter is measured alone on all
subcarriers. In both cases the delay must be shorter than the whole probe
period, which is the waveform length up to 1024 samples. A shared
capture that fails is repeated once. If it fails again, the procedure
falls back to one transmitter at a time. ``captures`` is the number of
captures averaged per measurement, 16 by default.

A replay occasionally starts one tick of the 80 MHz sample clock away from
the start time its sensor reports. That transmitter is then 12.5 ns off
the others, which no transmit calibration can see on its own. The link
measurement can: after a transmit calibration all transmitters should show
the same remaining delay. With ``repair=True``, the default, a transmitter
that differs from the largest agreeing group by a whole number of ticks
gets its transmit correction moved by that amount, on the sensor and in
the store. This needs ``method="per_tx"`` and at least three transmitters,
and it is skipped when the delays disagree in any other way.
``result.diagnostics["repaired_s"]`` lists the moved transmitters. A mode
switch restarts the replay and can introduce such a tick again, so repeat
``calibrate(IQTxRxLink())`` after switching transmitters when 12.5 ns
matter.

In group mode, the procedure probes transmitters in random order until three
of them agree to within a quarter of a sample, about 3.1 ns. Each
transmitter has one vote, so a strong reflection on one link cannot
dominate. Only the links listed in ``known_delays_s`` are probed.

To store a delay that you measured with another instrument, turn it into
relations and add them to the store. ``delays`` maps the
:class:`CalibrationState <espargos.calibration.CalibrationState>` of each
transmitter to the delay that remained after the pool's corrections, and
``receiver_states`` are the states of the corrected receivers::

   relations = pool.calibrations.tx_rx_relations(delays, receiver_states)
   pool.calibrations.add_relations(relations)

WiFi sensors
------------

In WiFi mode every sensor can transmit and receive, so there is no
separate TX calibration. Calibrate the sensors, then measure the delay.
Each selected sensor sends a few scheduled packets in turn while the
others receive them, which takes a few seconds::

   from espargos import WiFiReference, WiFiTxRxLink

   pool.configure(mode="wifi", channel=6)
   pool.calibrate(WiFiReference(), WiFiTxRxLink())

   def receive(packet):
       csi = pool.wifi.apply_calibration(packet, "lltf")
       csi = pool.wifi.apply_tx_timing(packet, csi)

   pool.wifi.measurements.subscribe(
       receive, accept_when=lambda p: p.is_scheduled_tx and p.has_tx_report and p.has_lltf)

``pool.calibrate()`` without arguments includes the link for the sensors
whose transmit schedule is running, so a pool that only receives stays
silent. ``WiFiTxRxLink(transmitters=...)`` limits which of the selected
sensors transmit, and ``packets`` sets how many packets are timed per
sensor.

``apply_tx_timing()`` is for packets that a sensor of the pool sent, see
:doc:`wifi-transmission`. It removes the transmit timestamp of the packet
and the measured delay of the transmitter. The delay that remains in the
CSI is the travel time from the transmitting to the receiving antenna.
Measuring the receivers again on the same channel keeps the link. A
channel change ends it.

Keeping the IQ delay across mode changes
----------------------------------------

At a fixed frequency, a switch between IQ RX and IQ TX keeps the RF phase
but restarts the sample engine.
:meth:`pool.configure() <espargos.pool.Pool.configure>` adjusts the kept
corrections and the TX–RX relations to the new sample start time. Both
directions must have been calibrated before. Retuning, changing the sample
rate or the TX replay length, entering WiFi mode or rebooting requires a
new calibration.

For example, after measuring both directions for the selected transmitters::

   transmitters.stop_transmission()
   transmitters.configure(mode="iq_rx")
   # These sensors receive using their retained RX corrections.
   transmitters.configure(mode="iq_tx")
   pool.require_calibration("FR+FT+F-delay")
   transmitters.start_transmission()

``configure()`` reads the new sample start times when it switches the
mode. It briefly changes and restores the capture trigger, so call it
outside capture callbacks. If another application changed settings in the
meantime, recalibrate.

For a radar measurement that uses this correction, see :doc:`iq-radar`.

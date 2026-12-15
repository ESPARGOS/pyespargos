.. _calibration-range-zero:

TX–RX delay and range zero
==========================

Suppose we move a reflector by one metre directly away from a radar
with co-located transmit and receive antennas. The path length increases
by two metres, irrespective of how much delay the transmitter and receiver
introduce. We can thus measure the **change** in range without knowing
either hardware delay. To determine the range itself, however, we have to
know their sum.

Even after calibrating all receivers relative to one another (``FR``)
and all transmitters relative to one another (``FT``), a common delay
between the two sides remains unknown. We can measure it by transmitting
over a path of known delay. With the relative corrections already applied,
we obtain

.. math::

   \tau_\mathrm{hw} = \tau_\mathrm{meas,ref} - \tau_\mathrm{ref},
   \qquad
   \tau_\mathrm{prop} = \tau_\mathrm{meas} - \tau_\mathrm{hw}.

For co-located antennas the range is :math:`c\tau_\mathrm{prop}/2`,
where :math:`c` is the speed of light. For separated antennas,
:math:`c\tau_\mathrm{prop}` is the total path length from the transmitter
via the reflector to the receiver.

The SDK stores the measurement as :ref:`relations <calibration-relations>`.
Once the delay is known for every selected TX–RX pair, the selection
provides ``F-delay``. A measurement of the carrier phase between the two
sides would require additional information about the path.

Choose a reference path
-----------------------

By default, ``IQTxRxLink`` and ``WiFiTxRxLink`` use the REF network.
The SDK adds the modeled delays of the two branches, including board traces
and the reference cables specified in the layout. Any delay omitted from
the model is attributed to the hardware and subsequently subtracted from
the measured propagation delay.

For an antenna path, first calibrate the transmitters and receivers
as described below. Supply the travel time of each link yourself. Use the one-way distance between the two antennas::

   from espargos import IQTxRxLink

   link = IQTxRxLink(
       path="antenna_r",
       known_delays_s={(tx, rx): distance_m[tx, rx] / 299_792_458
                       for tx in tx_sensors for rx in rx_sensors},
   )
   pool.calibrate(link)

Here ``tx`` and ``rx`` are :class:`Sensor <espargos.calibration.Sensor>`
objects. Supply delays in seconds. In the default ``method="per_tx"``
mode, IQ requires all selected TX–RX pairs. WiFi needs at least one known
path to a different receiver for each requested transmitter.

IQ sensors
----------

Prepare the TX buffers and select receivers and transmitters in the same
clock group at the same carrier frequency. Each side needs a common
reference, and the RX sample origins must be known. Since the probes are
received at 80 MSa/s, include all active receivers on each affected board
if the board has to change its sampling rate.

For example, on a single board with a bidirectional REF path we can
calibrate both sides and measure the link in one call. If both sides are
already calibrated, ``pool.calibrate(IQTxRxLink())`` suffices.

.. code-block:: python

   from espargos import IQMonitor, IQTxRxLink

   result = pool.calibrate(IQMonitor(), IQTxRxLink())
   pool.require_calibration("FR+FT+F-delay")

For the following calculation, ``transmitter`` identifies the transmitting
sensor and ``receivers`` is the selection used to estimate ``channel``.
Apply the receive correction first. The sensors already apply the transmit
correction during replay.

.. code-block:: python

   import numpy as np

   delay_s = pool.calibrations.tx_rx_delay(transmitter, receivers)
   channel *= np.exp(2j * np.pi * (frequencies_hz - center_hz) * delay_s)

Since ``frequencies_hz`` contains absolute RF frequencies, subtracting
the carrier frequency in the exponent ensures that the correction
removes only the phase slope due to the hardware delay. The phase at
the carrier remains unchanged. If you estimate the delay
directly, subtract ``delay_s`` from that estimate instead. Applying both
corrections would remove the hardware delay twice.

Measuring several transmitters
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

In ``per_tx`` mode, the first transmitter sends a pilot on all tones.
Up to eight further transmitters can then share a capture, each occupying
every eighth tone. The resulting impulse response repeats eight times
within the pilot period. For example, 256 samples at 80 MSa/s give a
period of 3.2 µs and hence eight possible delays spaced 0.4 µs apart.
The SDK chooses the delay closest to the first transmitter's estimate.

Set ``simultaneous=1`` to measure each transmitter on all tones. The SDK
also falls back to this setting after two unsuccessful attempts with
shared captures. Even with all tones, the delay is only known modulo the
pilot period.

If the transmitters are already aligned, ``method="group"`` estimates
one delay for the entire TX group. Only the links with known delays
are used. The SDK probes transmitters in random order until a majority
of the usable estimates agree within a quarter of a sample (3.125 ns),
with at least three agreeing transmitters
(or all of them if there are fewer than three). This saves measurements
but cannot reveal an individual transmitter's timing error reliably.

Replay timing errors
~~~~~~~~~~~~~~~~~~~~~

A replay occasionally starts one tick of the 80 MHz sample clock away from
the start time its sensor reports. That transmitter is then 12.5 ns off
the others, which no transmit calibration can see on its own. The link
measurement makes this visible. After a transmit calibration all transmitters should show
the same remaining delay. With ``repair=True``, the default, a transmitter
that differs from the largest agreeing group by whole ticks can be
corrected on the sensor and in the store. This requires ``method="per_tx"``
and at least three transmitters. At least two must agree, and all offsets
must be within 2.5 ns of an integer number of ticks, up to four ticks in
either direction. The link result's ``diagnostics["repaired_s"]`` records
the adjustments when repair is enabled in ``per_tx`` mode.

WiFi sensors
------------

Unlike an IQ transmitter, a WiFi sensor also receives packets. The
procedure uses the common receive reference (``FR``) of at least two
sensors on one channel. It times scheduled packets from each requested
transmitter at the other sensors. No separate ``FT`` measurement is
required.

With no arguments, ``pool.calibrate()`` attempts this measurement only
for authorized sensors with an active transmit schedule. Explicitly
requesting ``WiFiTxRxLink()`` sends probes from all selected WiFi sensors
by default. Use ``transmitters=...`` to restrict the set. All selected
boards require transmit authorization, even if only some of their sensors
transmit. Ensure the MAC filter admits the probes.

.. code-block:: python

   from espargos import WiFiReference, WiFiTxRxLink

   pool.configure(mode="wifi", channel=6, secondary_channel=0)
   pool.calibrate(WiFiReference(), WiFiTxRxLink())

   def receive(packet):
       csi = pool.wifi.apply_calibration(packet, "lltf")
       csi = pool.wifi.apply_tx_timing(packet, csi)

   pool.wifi.measurements.subscribe(
       receive, accept_when=lambda p: (
           p.is_scheduled_tx and p.has_tx_report and p.has_lltf
           and p.clock_offsets is not None
       )
   )

For subsequent scheduled packets, ``apply_tx_timing()`` requires the
transmit report, clock offsets and calibrated L-LTF CSI. It removes both
the packet's transmit timestamp and the transmitter's hardware delay.
Since it looks up the link in the **current** pool, apply this correction
before retuning. Repeating the receive measurement in the same state
preserves the link. Setting the channel again invalidates it.
See :doc:`wifi-transmission` for setting up the schedule.

In WiFi group mode the SDK takes the circular median of the measured
transmitter delays and assigns it to the probed transmitters. Unlike the
IQ procedure, this does not establish delays for unprobed transmitters.

.. _iq-delay-reuse:

Keeping the IQ delay across mode changes
----------------------------------------

At 80 MSa/s and a fixed frequency, a switch between IQ RX and IQ TX keeps the RF phase
but restarts the sample engine.
:meth:`pool.configure() <espargos.pool.Pool.configure>` adjusts the kept
corrections and the TX–RX relations to the new sample start time. Both
directions must have been calibrated before. Retuning, changing the sample
rate or the TX replay length, entering WiFi mode or rebooting requires a
new calibration. Below 80 MSa/s, recalibrate after a TX replay restart.

For example, after measuring both directions for the selected transmitters::

   transmitters.stop_transmission()
   transmitters.configure(mode="iq_rx")
   # These sensors receive using their retained RX corrections.
   transmitters.configure(mode="iq_tx")
   pool.require_calibration("FR+FT+F-delay")
   transmitters.start_transmission()

``configure()`` reads the new sample start times when it switches the
mode. It briefly changes and restores the capture trigger, so call it
outside capture callbacks. A replay restart may still introduce a
one-tick error. If 12.5 ns matters for the measurement, repeat
``pool.calibrate(IQTxRxLink())`` after switching back to TX. A level
check alone cannot detect an incorrectly reported replay start time.

For a radar measurement that uses this correction, see :doc:`iq-radar`.

.. _iq-rf-blanking:

RF blanking
===========

RF blanking disconnects a sensor’s antenna or reference path for part of
each period. Sampling and playback continue while the switch is isolated.
In :ref:`pulse radar <pulse-radar-demo>`, for example, the receivers
disconnect during the pulse and the transmitters disconnect between pulses.

A schedule starts isolation at ``offset_ns``, stays isolated for ``blank_ns``
and reconnects for ``active_ns``. The two durations add up to one period.

.. figure:: _static/iq-blanking.svg
   :alt: Isolation starts at 1 µs, ends at 2.6 µs and repeats at 7.4 µs.
   :width: 100%

   The offset shifts both edges. The RF path stays connected across the
   period boundary at 6.4 µs.

For a sensor already in IQ reception mode, the schedule above looks like this.

.. code-block:: python

    receiver = pool.select(sensors=[pool.sensors[0]])
    receiver.configure(blanking=dict(offset_ns=1000, blank_ns=1600, active_ns=4800))
    print(receiver.configuration()["blanking"])
    receiver.configure(blanking=None)  # Disable blanking

Synchronized sensors count from the shared IQ time origin. Otherwise each
sensor uses its own local start time. An isolation interval can wrap into
the next period.

For different offsets on each sensor, pass a schedule for every selected
sensor in one call. Use ``None`` for any sensor that should stay connected
to its configured path.

.. code-block:: python

    pair = pool.select(sensors=pool.sensors[:2])
    pair.configure(blanking={
        pair.sensors[0]: dict(blank_ns=400, active_ns=6000, offset_ns=0),
        pair.sensors[1]: dict(blank_ns=400, active_ns=6000, offset_ns=25),
    })

RF blanking requires controller API 6.5 or later and matching sensor
firmware. Each sensor has separate IQ RX and TX schedules. IQ calibration
temporarily suspends blanking and restores the schedules afterwards.

The commands above specify switch times in multiples of 25 ns. The maximum
period is 1,638,375 ns. The timer preserves the period and rounds each
edge to the nearest available count. The controller rejects intervals too
short for the timer. The physical switch responds slightly later.

Blank a transmitter
-------------------

To keep an antenna connected for the first 4 µs of each 6.4 µs period,
start isolation at 4 µs.

.. code-block:: python

    transmitter = pool.select(sensors=[pool.sensors[0]])
    transmitter.configure(blanking=dict(blank_ns=2400, active_ns=4000, offset_ns=4000))

Calibrate switching times
-------------------------

The RF switch takes a different amount of time to isolate and to reconnect.
A single offset therefore cannot align both edges. To measure both delays,
put the sensors in IQ reception, including any that will transmit later.
The controller sends a continuous tone through the reference network. Each
sensor measures when the received power crosses halfway between its active
and isolated levels.

.. code-block:: python

    import espargos

    with espargos.Pool("192.168.1.2") as pool:
        pool.configure(
            mode="iq_rx", capture_path="wifi", frequency_hz=2437e6,
            sample_rate_hz=40e6, feed="antenna_r",
        )
        pool.start_processing()
        result = pool.calibrate(espargos.IQBlanking(blank_ns=1600, active_ns=4800))
        sensor = pool.sensors[0]
        timing = result.blanking_timing(sensor)
        print(timing.isolate_delay_s, timing.activate_delay_s)

        # Aim for isolation from 1 µs to 2.6 µs in each 6.4 µs period.
        receiver = pool.select(sensors=[sensor])
        receiver.configure(blanking=timing.schedule(offset_ns=1000))

All selected boards in a clock group must use the WiFi capture path
and the same sample rate as the intended measurement. Choose a period containing a whole number of samples and at
least four samples in each interval. Very short intervals can prevent the
switch from reaching a clear power level. The procedure restores the
receiver settings and the reference generator when it finishes.

Calling ``pool.calibrate()`` alone skips switch timing. For a mixed TX/RX
setup, measure switching times first, assign the transmitters, prepare
the waveforms and then run the usual :doc:`calibration`. The timing
measurement belongs to the physical sensor and works in either direction.

If the transmitters and receivers swap active and isolated durations,
measure both in one pass. In this example the first four sensors are
isolated for 1600 ns and the last four for 4800 ns. All eight still
receive during calibration.

.. code-block:: python

    result = pool.calibrate(
        espargos.IQBlanking(blank_ns=1600, active_ns=4800, inverted=pool.sensors[4:8])
    )

Set each offset when applying the measurement. The ``inverted`` option
only swaps durations during calibration.

Apply a measurement
-------------------

``timing.schedule()`` advances each command by its measured delay and rounds
it to a 25 ns tick. The stored delays are for Ref. For antennas, the
calculation allows an extra 50 ns for reconnection, an estimate that
depends on the board and schedule. Pass ``antenna=False`` when switching
Ref itself. The power crossings describe the observed signal on the IQ
sample grid. Allow extra time for full isolation and receiver recovery.

The pool retains the measurements in ``pool.calibrations``. To retrieve
a particular schedule, specify the measurement conditions.

.. code-block:: python

    timing = pool.calibrations.blanking_timing(
        sensor, sample_rate_hz=40e6, blank_ns=1600, active_ns=4800
    )
    schedule = timing.schedule(offset_ns=1000, blank_ns=2000, active_ns=4400)

This last example reuses the measured delays for different durations.
**We recommend measuring again whenever either duration changes.**
Even with the same duty cycle, the period can affect switching time.
Changing only the offset does not require another measurement.

For pulse timing, use :doc:`iq-timing` to relate the transmitted waveform
to the receive grid. Account for any advance already applied to the
waveform before setting the desired switching edges.

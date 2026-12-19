.. _iq-rf-blanking:

RF blanking
===========

You can periodically disconnect an antenna while the sensor continues to
receive or transmit samples. For example, a pulsed transmitter can
disconnect its output between pulses to reduce the noise reaching nearby
receivers. A receiver can disconnect its input while the pulse is on.

To command isolation for the first 400 ns of every 6.4 µs on a sensor
already in IQ reception mode, use the following settings.

.. code-block:: python

    receiver = pool.select(sensors=[pool.sensors[0]])
    receiver.configure(blanking=dict(blank_ns=400, active_ns=6000))
    print(receiver.configuration()["blanking"])
    receiver.configure(blanking=None)  # Disable blanking

The period is the sum of the two durations. Set ``offset_ns`` to move the
start of isolation within the period. If the interval crosses the end of
the period, it continues into the next one. Synchronized sensors measure
the offset from the shared IQ time origin. Otherwise each sensor uses
its own local start time.

For different offsets on each sensor, pass a schedule for every selected
sensor in one call. Use ``None`` for any sensor that should stay connected
to its configured path.

.. code-block:: python

    pair = pool.select(sensors=pool.sensors[:2])
    pair.configure(blanking={
        pair.sensors[0]: dict(blank_ns=400, active_ns=6000, offset_ns=0),
        pair.sensors[1]: dict(blank_ns=400, active_ns=6000, offset_ns=25),
    })

Use multiples of 25 ns and a period of at most 1,638,375 ns. The timer
keeps the period exact and rounds the switching times to the nearest
available count. The controller rejects intervals too short for the timer.
The switches take time to settle, so the antenna connects and disconnects
slightly later than commanded.

IQ RX and IQ TX have separate schedules per sensor. During each blank
interval the RF switch moves from the selected antenna or reference path
to isolation. An isolated sensor stays isolated. Sampling and playback
continue throughout. IQ calibration temporarily suspends blanking and
restores the schedules afterwards.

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

Use the WiFi capture path and the same sample rate as the intended
measurement. Choose a period containing a whole number of samples and at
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

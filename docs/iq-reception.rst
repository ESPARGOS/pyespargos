IQ reception
============

A WiFi or Bluetooth receiver only reports packets that it can decode. In
``iq_rx`` mode the sensors skip the decoder and record the signal itself.
Each sensor delivers complex baseband samples (I/Q) of whatever is on the
air at the chosen frequency. That makes the array usable for signals with
any modulation, such as an LTE downlink, a video link or interference.

The samples are synchronized across the sensors of a
:doc:`clock group <clock-groups>`, so their phases can be compared like
CSI. The capture uses an undocumented debug path in the ESP32 modem
that bypasses WiFi packet processing. Read about our discovery in the `ESP32
SDR write-up <https://espargos.net/espsdr/>`_.

Receive your first samples
--------------------------

A capture takes three steps. Open a :class:`Pool <espargos.pool.Pool>`, configure reception and calibrate it. :attr:`pool.iq_rx <espargos.pool.Pool.iq_rx>` provides
the sample callbacks. Frequency, sample rate, gain and trigger are settings of
``pool.configure()``. See :doc:`calibration` for what
calibration measures and how to apply the corrections:

.. code-block:: python

   from espargos import Pool

   def handle_iq(cluster):
       print("Received IQ samples:", cluster.iq.shape)

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6,
                      sample_rate_hz=80e6, feed="antenna_r")
       pool.configure(trigger={"mode": "interval", "interval_chunks": 16384,
                               "offset_chunks": 0, "burst_chunks": 4})
       receiver = pool.iq_rx
       pool.calibrate()
       receiver.measurements["interval"].subscribe(handle_iq)
       pool.start_processing()
       input("Capturing. Press Enter to stop... ")

In this example the callback receives matching samples from all eight sensors. :attr:`cluster.iq <espargos.iq.rx.cluster.IQCluster.iq>` is a
complex NumPy array with shape ``(boards, rows, columns, 256)``. For one board,
that is ``(1, 2, 4, 256)``.
To locate a weak source, you can integrate calibrated samples over several
bursts. A longer window improves sensitivity and takes longer to follow a
moving transmitter. See :ref:`direction-iq` for a complete example.

.. note::

   **Why 256 samples?** The firmware sends IQ samples in fixed blocks called
   *chunks*, each containing 256 complex samples per sensor. :class:`IQReceiver <espargos.iq.rx.receiver.IQReceiver>` groups
   matching chunks from all sensors into one cluster. This is the transfer
   size, not a limit on capture length. For a longer waveform or FFT, combine
   consecutive chunks from the same capture burst. Four chunks give you 1024
   samples per sensor.

:meth:`pool.start_processing() <espargos.pool.Pool.start_processing>` starts one worker that processes all receivers of the pool
and invokes their registered callbacks.
Do not also call :meth:`run() <espargos.pool.Pool.run>` from your own loop while that thread is running.

.. _iq-capture-groups:

Sample-aligned IQ captures
--------------------------

The clock source determines the rate at which counters advance. Receivers
also need a measured common time origin before their timestamps or IQ sample
indices can identify the same instant. Timestamp-based clustering therefore
uses only receivers with valid timing alignment in the same clock group.
An IQ stream carries blocks of samples. Receivers on a common sample grid
can contribute to the same block. Equal sample indices from two independently clocked boards can refer to different instants.

One IQ callback can serve the entire pool. Each synchronized capture
identifies its ``clock_group``. Use ``accept_when=lambda c: c.expected_sensors_present`` to require every active receiver in that group. For example, an application can process kit captures as they arrive::

   def receive(capture):
       if capture.clock_group == kit:
           process_kit(capture.iq, capture.completion)

   pool.iq_rx.measurements["interval"].subscribe(receive)

Here ``kit`` is the four-board group from :doc:`clock-groups`. Array-shaped IQ
results keep the pool's board indexing. The completion mask is false for
sensors outside the capture's group. An operation that explicitly requires
one aligned capture or one coherent beam across independent groups raises
an error identifying the groups involved.

Capture paths
-------------

The ESP32 chip of each sensor contains two receivers, a WiFi modem and a
Bluetooth modem. Each of them filters and digitizes the antenna signal
before it decodes packets. In ``iq_rx`` mode, the sensor taps the samples
at this intermediate stage of one of the two modems and skips the
decoding. The ``capture_path`` setting chooses which modem supplies the
samples, ``"wifi"`` or ``"bluetooth"``.

.. figure:: _static/capture-paths.svg
   :target: _static/capture-paths.svg
   :alt: The antenna feeds a WiFi receiver and a Bluetooth receiver. Each has a filter and a digitizer followed by a packet decoder. IQ RX mode takes the samples after the digitizer of one of the two receivers.
   :align: center

   The two receivers of a sensor. IQ RX mode takes the samples behind the
   digitizer of one of them, before any packet is decoded.

The name of a capture path says which filter and digitizer are used, not
which signals can be received. In both cases you get raw IQ samples of
whatever is on the air. The two paths differ in their filters and sample
rates. The WiFi path is the default and suits wider
signals. The Bluetooth path offers narrower analog filters and sample rates
down to 1.6 MSa/s.

.. list-table::
   :header-rows: 1

   * - Capture path
     - Complex sample rates (MSa/s)
     - Approximate analog bandwidth (MHz)
   * - WiFi
     - 80, 40, 20, 10, 8, 4
     - 13 to 54 in the 20 MHz channel configuration
   * - Bluetooth
     - 32, 16, 8, 4, 3.2, 1.6
     - 1.2 to 8.3 in 64 steps

For example, to capture a signal near 2467 MHz on all sensors::

   pool.configure(mode="iq_rx", frequency_hz=2467e6, capture_path="bluetooth",
                  sample_rate_hz=4e6, bandwidth_hz=2.1e6)

The Bluetooth capture path is experimental. ``bandwidth_hz`` accepts 1.2 to 8.3 MHz on the Bluetooth path and 0 or 13 to 54 MHz on the WiFi path. The Bluetooth filter uses the nearest available bandwidth setting. In the
default centered mode, the setting is the approximate full width around
the tuned frequency. Changing the capture rate alone does not narrow the
analog filter.

Set ``bluetooth_filter_mode="low_if"`` to select the band below the local
oscillator. It appears at negative frequencies in the IQ samples.
For continuous downsampling, use the centered filter to measure a signal at
the tuned frequency. The downsampler takes its input at 1.6 MSa/s. With the
below-LO filter, a strong signal 1.6 MHz below the tuned frequency can fold
into the stream before digital filtering.

A weak, narrow signal at the exact tuning frequency can overlap the
receiver's drifting DC offset. For example, with a 64 kSa/s stream, tuning
10 kHz above a 1 kHz-wide signal keeps it in the passband and separates it
from DC. Shift the wanted signal back to baseband when demodulating it.

For phase-coherent capture, select the rate and filter first,
then call ``pool.calibrate()``. The SDK can reuse a live Bluetooth sample grid on a
single board. To establish a common grid it briefly uses the WiFi path,
then measures Bluetooth phase and delay at the selected filter setting and
receiver gains. Depending on the passband and gain, it uses either two
independently tuned broadband references or four pilot tones.
A gain edit retains calibration. The physical phase response can still change
with gain, so calibrate at the intended operating gains for phase measurements.

See :doc:`iq-blanking` to disconnect the RF input periodically while sampling continues.

The trigger modes
-----------------

A sensor does not send every sample it receives, because the uplink to the
controller is too slow for that. The trigger decides which samples are
recorded and sent. Set the ``trigger`` setting to a dictionary with a mode name and its settings,
as in ``pool.configure(trigger={"mode": "interval", "burst_chunks": 4})``.
Fields you leave out keep their value while the mode stays the same. A new
mode starts from its defaults. Omit ``trigger`` to keep the current settings. Continuous downsampling
(see :doc:`iq-receive-streaming`) uses its own trigger: a continuous sample
rate selects it, and any other sample rate or filter leaves it. A ``trigger``
passed together with such a change must agree with it. The trigger is shared by all
IQ receivers of a board, so select every IQ RX sensor on the board to change it.
``pool.configuration()["trigger"]`` returns the trigger in effect, including
defaults.

``configure()`` returns when the controllers accept the write. To wait until
every IQ receiver of a board has applied a change, use the board-level
``espargos.iq.control.set_config_and_wait(board, settings)`` on a board from
``pool.boards``.
It returns the acknowledged generation, including for quiet triggers. A timeout
identifies the unconfirmed sensors. For diagnostics,
``espargos.iq.control.get_rx_status(board)`` reports the generation and age in milliseconds
of each sensor's last acknowledgement, indexed by sensor index. An unreported
generation is null. The status also includes per-sensor boot IDs. Settings
written on a board directly bypass the pool's calibration tracking.
After a receiver restarts, it captures samples on its own clock. Calibrate
again to synchronize it with the rest of the array.


Subscribe once with ``receiver.measurements.subscribe(handle_iq)`` to follow mode
changes. Each measurement has a ``trigger_mode``. To receive just one mode, index
the source with the same name you use in the trigger configuration. Subscribing
does not configure the array. You can subscribe before changing modes.

**Downsample** low-pass filters the input and delivers consecutive samples at a lower rate. See :doc:`iq-receive-streaming`
for the supported sample rates and callback.

**Interval** captures short bursts at regular intervals. Start here for general
signal inspection. The example above captures four 256-sample chunks every
16384 chunks, with no offset. Receive the samples with ``receiver.measurements["interval"].subscribe()``.

For a longer snapshot, leave enough time to transfer the burst before the
next one starts. For example, ``burst_chunks=128`` and ``interval_chunks=163840``
capture 32,768 samples per sensor every 524.288 ms at 80 MSa/s. At 20 MSa/s
the same burst lasts 1.6384 ms and repeats every 2.097152 s. Longer bursts
use the ordinary streaming path and can have gaps.

**Accumulate** averages matching complex IQ samples from repeated waveforms
on each sensor before transfer. Its main application is :doc:`iq-radar`, where
coherent repetitions improve the visibility of weak reflections while reducing
data traffic. See :ref:`iq-accumulate` below for its requirements and settings.

**Batched accumulate** captures a sequence of closely spaced accumulated profiles
on a common grid. See :ref:`iq-batched-accumulate` for the schedule and callback.

**Signal** waits for a signal to cross a threshold, then captures the same
event on all sensors in IQ RX mode. This is useful for short bursts such as WiFi
traffic. Use ``receiver.measurements["signal"].subscribe()`` to receive complete captures.

.. note::

   Signal triggering coordinates the IQ receivers on one ESPARGOS board.
   In a combined multi-array setup, each array triggers independently, even
   with a shared clock and reference connection. Their captures may therefore
   cover different events or different parts of the same signal.

   A multi-board :class:`Pool <espargos.pool.Pool>` acknowledges each board's
   Signal events independently, including when consuming raw chunks. Use a
   subscription to ``receiver.measurements["signal"]`` to receive validated events.
   Each capture identifies its originating Board object in ``capture.board``.
   Its IQ array has shape ``(1, rows, columns, samples)``. For live previews, subscribe to ``receiver.measurements["signal"].chunks``.
   Previews may arrive even if the full event cannot be validated. For synchronized captures
   across boards, use Interval or Accumulate.

   To retire events yourself, pass ``auto_acknowledge=False`` to the Signal
   subscription and call ``receiver.acknowledge_signal_capture(capture)`` after
   processing each accepted capture. Events excluded by the subscription still
   receive automatic acknowledgements unless another manual subscriber accepts them.

For example:

.. code-block:: python

   pool.configure(trigger={
       "mode": "signal",
       "threshold": 64,
       "antennas": list(range(8)),
       "holdoff_ms": 1,
       "capture_chunks": 56,
       "quiet_threshold": 0,
   })

These are also the Signal defaults. ``antennas`` lists the indices of the
sensors that may request a capture. Every active IQ receiver records the event, including those
outside the trigger mask. Other sensor positions contain NaN in the SDK capture.

Set ``capture_chunks`` to the total length of the event (40 to 120 chunks).
The detector checks a block of samples at a time, so the threshold crossing
can occur anywhere in that block. For example, a 56-chunk capture contains
the block that triggered the event. A 112-chunk capture also includes the
next 56 chunks. Older firmware accepts lengths from 56 to 112.

Set ``threshold`` in ADC counts. Either I or Q can trigger a capture. The
detector checks a subset of the samples. To reject isolated spikes, it
requires a second nearby sample to reach the threshold.
Very short pulses can slip between checks.
If several antennas receive the signal, include them in ``antennas`` so they
can check different samples.

Use ``quiet_threshold`` above zero to require a quiet period before the next
burst. Set it above the noise floor and below ``threshold``. Leave it at zero
to allow repeated captures of a continuous signal. ``holdoff_ms`` sets the
minimum wait after a capture. The array can take longer to rearm if it is
still transferring samples.

.. _iq-accumulate:

Accumulate mode
---------------

Accumulation requires coherent repetition. The signal must return with the
same sample alignment and stable phase on each repetition. There must be no
significant carrier-frequency offset (CFO) or sampling-frequency offset (SFO)
between TX and RX over the averaging window. CFO rotates the signal's phase.
SFO shifts its samples. Averaging does not compensate for either effect and
can weaken or blur a signal instead of improving it. Radar with a shared TX/RX
clock is the main use case. Unrelated transmissions generally do not meet
these conditions.

After moving sensors from another mode into IQ reception, call
``pool.calibrate()`` before collecting array averages. A sensor that has not
joined the sample grid can be present on the board but absent from the averages.

Choose ``vector_chunks`` to set the length of the result. By default the
sensor adds consecutive vectors, so each vector should cover one full
waveform repetition or a whole number of repetitions. ``interval_chunks`` sets
the output interval in units of 256 received samples. For example::

   pool.configure(trigger={
       "mode": "accumulate",
       "vector_chunks": 4,
       "interval_chunks": 32768,
       "offset_chunks": 0,
   })
   receiver.measurements["accumulate"].subscribe(handle_average, accept_when=lambda w: w.coverage_consistent)

Each :class:`IQAccumCluster <espargos.iq.rx.accum_cluster.IQAccumCluster>`
contains one 1024-sample average per sensor in
:attr:`iq <espargos.iq.rx.accum_cluster.IQAccumCluster.iq>`. If the waveform
repeats every 256 samples, use ``vector_chunks=1`` to average more repetitions
in the same interval.

.. _iq-pulse-timing:

**Selecting part of each repetition**

To average just part of each repetition, set ``vector_period_chunks`` and
``vector_offset_chunks``. For example, a signal repeats every 1024 samples
but only the first 256 samples are of interest::

   pool.configure(trigger={
       "mode": "accumulate",
       "vector_chunks": 1,
       "vector_period_chunks": 4,
       "vector_offset_chunks": 0,
       "interval_chunks": 896,
       "offset_chunks": 0,
   })

The sensor adds chunks 0, 4, 8 and so on, skipping the three chunks after
each one. Set ``vector_offset_chunks`` to 2 to select chunks 2, 6, 10 and
so on instead. The offset is measured from the start of **each repetition**.
In contrast, ``offset_chunks`` shifts the entire accumulation window.

The vector must fit within its period and the window must contain a whole
number of periods. Set both fields to zero to return to consecutive vectors.

With ``vector_chunks=2``, each vector contains 512 consecutive samples.
The sensor adds corresponding samples across repetitions and returns one
512-sample result per window.

The controller and sensors must both support these settings. Older sensors
ignore the selection even when the controller accepts it.

**Adding and subtracting in turn**

With ``"alternate": True``, the sensor adds the first vector of each window,
subtracts the second, adds the third and so on. A waveform that inverts every
second repetition, such as :class:`NLFM(alternate=True)
<espargos.iq.tx.waveforms.NLFM>`, then adds up as usual. DC offsets, clock spurs
that repeat with the vector period and receiver disturbances that ignore
the polarity cancel. The window must contain an even number of vector periods.
The setting works in both accumulation modes and requires current controller
and sensor firmware. Older sensors add all vectors, so the signal cancels.
Check :attr:`~espargos.IQAccumCluster.alternating` to detect this.
With vectors of one chunk, the sensors add faster in this mode and can use
about twice as many vectors.

**Leaving out the checksum**

Sensors protect each average with a checksum, and the pool discards averages
that arrive damaged. Calculating it takes processing time. With
``"checksum": False``, the checksum covers only the description of each average,
such as its time and count, and the samples remain unchecked. This helps when
the sensors otherwise lose windows with many short averages. The setting works
in both accumulation modes. Arrays with older firmware check everything.

At high sample rates the sensors can only process a fraction of the input.
They select the same repetitions throughout each window. Check
``input_coverage`` for the fraction each sensor used. The predicate above
checks ``coverage_consistent`` so the callback only receives averages based
on the same nonempty set of repetitions across all active receivers.

Coverage includes deliberately skipped samples. In the example above,
224 contributions from 896 chunks give 25% input coverage even when
every selected vector was used.

A sensor delivers up to 180 chunks of averaged vectors per second, which is
180 vectors with ``vector_chunks`` of 1. With a shorter interval it delivers
only some of the windows and the signal in the others is lost. For the lowest
noise at a given output rate, make the interval as long as that rate allows
instead of requesting short windows.

Longer averaging reduces uncorrelated noise, but also reduces the output rate
and can suppress signals whose phase changes during the window, including
reflections from moving targets. Choose the interval for the motion you need
to observe. Use Interval mode when you need individual, unaveraged captures.

.. _iq-batched-accumulate:

Batched accumulation
--------------------

Batched accumulation records several short accumulations in a row, with a
gap between batches for readout. It shows how the signal changes from one
repetition to the next. For example::

   pool.configure(trigger={
       "mode": "batched_accumulate",
       "profile_length_chunks": 4,
       "profile_period_chunks": 96,
       "profiles_per_batch": 64,
       "batch_period_chunks": 0,
   })
   receiver.measurements["batched_accumulate"].subscribe(handle_average, accept_when=lambda w: w.coverage_consistent)

This requests 64 profiles per batch. At 20 MSa/s, the 96 chunks between
profiles correspond to 1.2288 ms. Each callback delivers one profile of
1024 complex samples per sensor.
The same vector timing settings apply here. For example, with
``profile_length_chunks=1``, ``vector_period_chunks=4`` and
``vector_offset_chunks=2``, each 96-chunk profile sums up to 24 inputs,
starting at chunks 2, 6, 10 and so on within that profile.
``profile_period_chunks`` determines when a new sum starts.

Set the batch period to zero for automatic scheduling. With an explicit period,
divide the profile's ``source_chunk_start`` by the batch period using integer
division to identify its batch on the current chunk grid. Check source indices
for missing profiles before processing a batch. The fraction of input chunks
represented for each sensor is available as ``profile.input_coverage``. It is
the sum of its section counts divided by the profile period, counting missing
sections as zero. This excludes inter-batch gaps.

A shorter profile period gives you finer time resolution but leaves less time
to average repetitions. At high sample rates a profile may contain only one
repetition. If profiles go missing or ``coverage_consistent`` is often false,
increase the profile period or reduce the sample rate. Increasing the gap
between batches only gives the sensors more time to send the results.

Receiver options
----------------

:attr:`pool.iq_rx <espargos.pool.Pool.iq_rx>` has a few members besides its
measurement sources:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Member
     - Purpose
   * - ``gain_phase_compensation``
     - A change of receiver gain shifts the phase of the samples. With this
       option on, new clusters are corrected for the shift.
   * - ``reference_id(capture)``
     - Identifies the phase reference of a capture. It changes when you
       retune or recalibrate, so start a fresh average when it does.
   * - ``calibrating``
     - ``True`` while a calibration measurement is running.
   * - ``clear_chunks()``
     - Drops captures that are still waiting for sensors to report.
   * - ``buffer_stats``
     - Counters for received, dropped and expired messages. See
       :doc:`receiving-measurements`.

.. code-block:: python

   rx = pool.iq_rx
   rx.gain_phase_compensation = True
   print(rx.calibrating, rx.buffer_stats.dropped)

Signal analyzer demo
--------------------

From a checkout with the demo dependencies installed, run:

.. code-block:: console

   python demos/iq/signal-analyzer/main.py 192.168.1.2

Open **RX** to set the frequency, gain, and trigger mode. Use **App** to switch
between waterfalls, spectra, I/Q traces, and constellations.

.. figure:: _static/iq-signal-analyzer-signal.png
   :alt: Live power waterfalls from all eight sensors in Signal trigger mode.
   :width: 100%

   Signal-triggered traffic captured on an ESPARGOS array at 2437 MHz.

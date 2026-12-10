IQ receive streaming
====================

.. warning::

   Continuous IQ receive streaming is experimental and under development.
   The associated demos are unstable, and the API will change without notice.

The triggered captures of :doc:`iq-reception` record short pieces of a
signal with gaps in between. Streaming delivers the samples without gaps,
at a lower sample rate.

For a narrowband signal that may last seconds or minutes, ESPARGOS can
deliver consecutive complex samples from every receiving sensor. For
example, you can follow a carrier as it drifts or demodulate a signal that
crosses many block boundaries. For short events that need several MHz of
bandwidth, use the triggered captures in :doc:`iq-reception`.

Streaming uses the same :ref:`per-group callbacks and completion masks <iq-capture-groups>`
as triggered IQ.

Continuous capture uses the downsample trigger in IQ RX mode. The Bluetooth
capture path supplies 1.6 MSa/s through the 1.2 MHz analog filter. Each sensor
digitally low-pass filters those samples before reducing them to the requested
output rate. The SDK selects this input configuration when you request one of
the output rates below.

The IQ receivers on a board share a sample rate. Each sensor can tune to
a different center frequency.

.. list-table::
   :header-rows: 1

   * - Rate per sensor
     - Usable frequency offsets
     - I/Q data from eight sensors
   * - 16 kSa/s
     - ±6 kHz
     - 0.51 MB/s
   * - 32 kSa/s
     - ±12 kHz
     - 1.02 MB/s
   * - 64 kSa/s
     - ±24 kHz
     - 2.05 MB/s
   * - 80 kSa/s
     - ±30 kHz
     - 2.56 MB/s
   * - 100 kSa/s
     - ±37.5 kHz
     - 3.20 MB/s

.. figure:: _static/iq-rx-stream-response.svg
   :alt: Measured response at all five sample rates.

   Shading marks the usable band and dashed lines mark the Nyquist limits.
   For each sensor, 0 dB marks its usual signal level in the shaded band.

Receive a stream
----------------

This example tunes all eight sensors to 2437 MHz and prints the RMS amplitude
of each sensor in ADC counts. Replace the hostname with your controller's
address.

.. code-block:: python

   import numpy as np
   from espargos import Pool

   def report(block):
       rms = np.sqrt(np.mean(abs(block.iq) ** 2, axis=-1))
       if block.first_sample % 16000 == 0:
           print(block.first_sample, rms.round(1))

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6,
                      sample_rate_hz=16000, rx_gain=30, feed="antenna_r")
       pool.calibrate()
       pool.iq_rx.measurements["downsample"].subscribe(report)
       pool.start_processing()
       input("Receiving. Press Enter to stop. ")

Each block contains 128 samples per sensor, or 8 ms at 16 kSa/s.
``block.iq[board, row, column]`` is a complex NumPy vector.
The samples retain their measured amplitude and phase. To compare phase
between sensors, apply the reference measured for the block on the FFT frequency grid. For example, the following can replace
the callback registration in the example above:

.. code-block:: python

   receiver = pool.iq_rx

   def compare_phase(block):
       if block.first_sample % 16000 == 0 and receiver.reference_id(block) is not None:
           spectrum = np.fft.fftshift(np.fft.fft(block.iq, axis=-1), axes=-1)
           calibrated = receiver.apply_calibration(block, spectrum=spectrum)
           # Phase relative to the sensor at row 0, column 0 on the first board.
           phase = np.angle(calibrated * calibrated[0, 0, 0].conj())
           print(phase[..., 80])  # +2 kHz at 16 kSa/s

   receiver.measurements["downsample"].subscribe(compare_phase)

Choose a fixed gain before calibrating for phase measurements. Each receiver
is measured at its operating gain. An automatic gain change can shift phase
during reception. Manual gain edits preserve the capture epoch and stored
correction. After changing center frequency or sample rate, recalibrate
to measure the correction again. See :doc:`combined-arrays` for reference cable settings.

Recording consecutive samples
-----------------------------

The data rates above exclude packet headers. Use wired Ethernet for all eight
sensors at 100 kSa/s. For a recording over a link that sometimes drops packets,
open the pool with ``Pool("192.168.1.2").open(transports=["websocket"])``.
The underlying TCP connection retransmits lost network data. A long network
stall can still fill the sensor buffers, so check the sample indices with
either transport.

Place each block at ``block.first_sample`` in the recording. Adjacent blocks
are 128 samples apart. UDP can deliver blocks out of order, so a later
arrival may fill a gap. Keep any remaining gaps on the time axis. Joining
the samples across a gap introduces a false phase or frequency change.
Start another recording segment after synchronization or a change of sample
rate or center frequency.

Use ``accept_when=lambda block: block.expected_sensors_present`` to require all active receivers in the group. Otherwise inspect ``block.completion`` for missing sensors.
Missing samples are NaNs. Partial blocks may arrive after more recent
complete blocks, so use the sample index when assembling a recording.

For independently tuned sensors, or to inspect one sensor before array
synchronization, use ``board.subscribe(IQStreamPacket, callback)`` on a board from
``pool.boards``. Each message carries a ``sensor_index`` and a ``payload``
with the first sample index, sample rate and a ``decode_iq()`` method.
Free-running sensors have independent sample indices. The pool groups
synchronized sensors tuned to the same frequency.

Signal analyzer
---------------

From the SDK checkout, run the signal analyzer to inspect the time trace,
spectrum or waterfall. In the RX controls, select **Digital downsampling** as the
trigger mode and choose the **Output rate**.

.. code-block:: console

   $ python demos/iq/signal-analyzer/main.py 192.168.1.2

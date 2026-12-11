IQ transmit streaming
=====================

.. warning::

   IQ transmit streaming is experimental and under development.
   The associated demos are unstable, and the API will change without notice.

:doc:`iq-transmission` lets you choose or upload waveforms that the sensors
play from cyclic buffers. You can steer each waveform independently, even at
high sample rates.

Use IQ transmit streaming for changing content, such as live audio or a
digital data stream. The host sends samples, symbols or packets to the
controller, which forwards them to the sensors ahead of playback.

When streaming to several boards, choose sensors in one :ref:`clock group <pool-clock-groups>`.
The sensors use a shared playback sample index to start the stream together.

.. figure:: _static/iq-buffer-vs-stream.svg
   :target: _static/iq-buffer-vs-stream.svg
   :alt: The same wideband waveform repeats in buffer playback, which runs at up to 80 MSa/s. Raw IQ streaming plays changing blocks supplied by the host at up to 50 kSa/s.
   :align: center

   Stored playback can use wider-band waveforms because the sensors read
   samples from memory at up to 80 MSa/s. With Raw IQ streaming, the
   computer can stream up to 50 kSa/s of fresh samples. The two digital modes
   send symbols or bits and build the waveform on the sensors.

Each sensor can mix one live stream with up to four cyclic beams. Use
``tx.configure_stream()`` to prepare the live input. Add repeating waveforms
with ``tx.signals.add()``. To remove the live input and keep the cyclic beams,
close the writer and call ``tx.configure_stream(None)``.
Choose an initial direction with the ``steering`` argument to
``configure_stream()``, or set ``steering`` on the beam it returns before
opening the writer.
Single Carrier and GFSK keep that direction for the whole session. Raw IQ
also lets you change direction at a particular sample.

Input formats
-------------

You can stream a waveform as raw I/Q samples, or send digital data and let
each sensor generate the waveform. Use **Raw IQ** when you want to supply
the samples yourself, for example to play a recording.

If you want to transmit digital data, you can send symbols with **Single
Carrier** or packets with **GFSK**. Each sensor turns those symbols or bits
into the samples it needs for transmission. This takes fewer bytes over the
network for the same message, so you can transmit data at much higher rates.

.. list-table::
   :header-rows: 1
   :widths: 20 47 33

   * - Mode
     - What the client reads
     - What the sensors do
   * - **Raw IQ**
     - One signed 8-bit I byte and one signed 8-bit Q byte per sample (CS8).
     - Reconstruct your waveform from samples supplied at the configured rate.
   * - **Single Carrier**
     - One unsigned byte per constellation index. The client packs indices
       on the wire.
     - Apply the configured pulse shape to each symbol.
   * - **GFSK**
     - A two-byte little-endian length, counting the bytes in the
       complete on-air packet that follows. Repeat for each packet.
     - Apply Gaussian FSK and insert the configured silent pause after
       each packet.

Raw IQ accepts 8, 16, 32, 40 or 50 kSa/s. Set the input rate to match the
file or producer, since a CS8 file stores only the samples. Use 8 kSa/s
when the same sensors also play a nonzero stored waveform. The sensors
interpolate the input to 500 kSa/s before 16 MSa/s playback. That
reconstruction can leave weaker copies of the signal spaced 500 kHz apart.

The highest usable digital data rate depends on the modulation and pulse shape.
Use UDP for closely spaced bursts at high symbol rates.

Make a Raw IQ test file
-----------------------

This example writes a two-second tone for a stream configured at 8 kSa/s:

.. code-block:: python

   import numpy as np

   time = np.arange(2 * 8000) / 8000
   phase = 2 * np.pi * 1000 * time
   iq = 64 * np.column_stack((np.cos(phase), np.sin(phase)))
   np.rint(iq).astype(np.int8).tofile("samples.cs8")

The file contains 16,000 samples. Each row is written as an I byte followed
by a Q byte.

For single-sideband audio, use ``SSBEncoder`` from ``espargos.iq.tx.sources``
to convert your audio to complex samples at the Raw IQ input rate. Send the
``flush()`` output at the end so the last part of the audio can play.

Stream a file from the command line
-----------------------------------

On the **IQ Transmission** page of the controller's web interface, turn on
**TX Streaming**. This adds a separate beam and selects 16 MSa/s playback
automatically. Set its amplitude and initial direction there. For beamforming,
calibrate the transmitting sensors if they are not already aligned.
On **TX Streaming**, select **Raw IQ** and **8 kSa/s** for the test file above.
Run the client on the host computer::

   python -m espargos.iq.tx 192.168.1.2 --file samples.cs8

The client uses the prepared beam and current modulation settings. It reads
standard input if you omit ``--file``. UDP is the default transport. For a
multi-board beam, pass the controller addresses as separate arguments.

Stream a file from Python
-------------------------

This example sends the 8 kSa/s file above through the cabled reference
output. The controller requires transmit authorization to start playback.
For an over-the-air test, select an antenna feed as described in
:doc:`iq-transmission`.

.. code-block:: python

   from espargos import IQMonitor, Pool
   from espargos.iq.tx.sources import Stream

   with Pool("192.168.1.2").open(transports=["udp"]) as pool:
       pool.configure(mode="iq_tx", frequency_hz=2_402_000_000,
                      sample_rate_hz=16_000_000, feed="reference",
                      rf_gain={"a": 0, "b": 0})
       tx = pool.iq_tx
       beam = tx.configure_stream(Stream(sample_rate_hz=8000), amplitude=0.1)
       pool.calibrate(IQMonitor())

       with open("samples.cs8", "rb") as source, beam.open_stream() as stream:
           stream.write(source.read(2048))  # Prefill with 1,024 complex samples.
           pool.start_transmission()
           try:
               stream.start()
               while block := source.read(4096):
                   stream.write(block)
               stream.finish()
               stream.wait()
           finally:
               pool.stop_transmission()

Streaming supports cyclic buffer lengths of 256, 512, 1024 or 2048
samples. Keep the buffer length and RF settings fixed until the stream
closes. The source sets the input format. The beam sets amplitude, sensor
selection and steering, just as it does for a repeating waveform. Closing a
writer leaves the beam prepared for the next connection. See :doc:`iq-transmission` for more on
preparing waveforms and monitor calibration.

In Raw IQ mode, pass CS8 bytes, a two-column NumPy ``int8`` array or
normalized complex samples to ``write()``. Prefill at least 1,024 raw
samples or four Single Carrier indices before ``start()``. For GFSK, the
prefilled packet bits and gaps must cover at least four symbol ticks.
For a finite stream, mark the end with ``finish()`` and call ``wait()`` to
let the remaining data play. See :class:`espargos.iq.tx.stream.IQTxStream` for
the stream methods.

.. _iq-stream-beam-direction:

Steering the streamed beam
--------------------------

Here the first 500 complex samples go to −20° and the next 400 go to +30°.
Use a pool configured for 16 MSa/s IQ transmission and a NumPy array
``iq`` containing at least 900 complex samples::

   from espargos import IQMonitor
   from espargos.iq.tx.sources import Stream
   from espargos.steering import Bartlett, Beamspace

   tx = pool.iq_tx
   beam = tx.configure_stream(Stream(sample_rate_hz=8_000), amplitude=0.05)

   pool.calibrate(IQMonitor())
   pool.start_transmission()
   try:
       with beam.open_stream() as stream:
           stream.write(iq[:500], steering=Bartlett(Beamspace.from_angles(azimuth_deg=-20)))
           stream.write(iq[500:900], steering=Bartlett(Beamspace.from_angles(azimuth_deg=30)))
           stream.play()
   finally:
       pool.stop_transmission()

A writer starts in the beam's configured direction. You can supply a
direction on any write. Samples already queued keep their original direction.
For interleaved CS8 bytes, each sample occupies two bytes. The same slices
are ``data[:1000]`` and ``data[1000:1800]``.
Subsequent writes retain the last steering when you omit ``steering``.
Use ``Weights({sensor: complex_gain, ...})`` for individual sensor
coefficients of magnitude at most one. The signal amplitude and sensor
calibration still apply. Each datagram carries its own sensor coefficients
and a shared block of I/Q. Each sensor weights its input before interpolation,
including at packet boundaries. Missing data is counted and filled with
silence. Later samples retain their indices and intended direction.

When attaching to a controller's saved waveform configuration with ``tx.open_configured_stream()``,
the strongest saved sensor weight sets the amplitude for later directions.
With ``beam.open_stream()``, the beam's configured amplitude sets it directly.

``play()`` marks the end of the input and waits for the buffered samples to finish playing. For
continuous transmission, prefill, call ``start()``, then keep writing
blocks with their directions. The writer controls only the live beam. You can independently
:doc:`steer cyclic beams or run a prepared scan <iq-beam-steering>` on the
same sensors. For a scan during streaming, start the stream first and stop
the scan before closing the writer. Use multiples of 32 DAC samples (2 µs)
for timed cyclic updates, scan start times and dwell times.

One stream carries at most 2\ :sup:`31` samples or symbols, which is about
18 minutes at 2 MSa/s. A write beyond that raises ``ValueError``. Open a new
stream to continue.

Single Carrier
--------------

In single carrier mode, the array holds a constellation table and a pulse
shape that you supply. For each symbol, you
send the index of the point you want to transmit. The sensor scales a copy
of the pulse by that point and adds it to any pulses still playing.

.. figure:: _static/iq-single-carrier.svg
   :target: _static/iq-single-carrier.svg
   :alt: Numbered QPSK points and a Gaussian pulse produce smoothly varying I and Q waveforms as successive pulses overlap.
   :align: center

   The bytes 0, 3, 2, 1, 0, 2 select the numbered QPSK points. Each point
   scales a copy of the pulse. The sensor adds the overlapping pulses to
   produce the I and Q waveform shown below.

To use your own constellation and pulse, pass
``SingleCarrier(constellation, pulse, symbol_rate_hz=...)``. Use at most 64
points, each with magnitude at most one. For a pulse spanning ``span``
symbols, give ``span * samples_per_symbol + 1`` coefficients, including
both endpoints. A pulse can span 1 to 8 symbols at a table resolution of
16, 32, 64 or 128 samples per symbol. That resolution describes the shape
of the pulse. Each coefficient must have magnitude at most one, and
overlapping pulse magnitudes must sum to at most 1.899 at each table phase.
``symbol_rate_hz`` sets how often a pulse starts.

A short pulse and a small constellation allow the highest rates, up to
1.6 Mbaud. Each BPSK symbol costs one bit before transport framing, while a
64-QAM symbol costs six. Above 1 Mbaud, or above 1.6 Mbit/s of packed
symbols, keep any stored waveforms silent on the streaming sensors.

For text at 31.25 baud, use the PSK31 preset. It sets the two constellation
points, pulse shape and symbol rate. On the computer, ``psk31_symbols()``
turns your text into the point indices to send. Run the example while
the Raw IQ example's calibrated pool is open and its writer is closed.
Assign the Single Carrier source to the same beam.

.. code-block:: python

   from espargos.iq.tx.sources import Stream, SingleCarrier, psk31_symbols

   beam.waveform = Stream(mode="single_carrier", modulation=SingleCarrier.psk31())
   with beam.open_stream() as stream:
       stream.write(psk31_symbols("cq test"))
       stream.finish()
       pool.start_transmission()
       try:
           stream.start()
           stream.wait()
       finally:
           pool.stop_transmission()

``psk31_symbols()`` generates one complete ASCII burst. For continuous text,
keep the differential encoder's state between writes.

.. _iq-streaming-gfsk:

GFSK packets
------------

In Gaussian frequency-shift keying (GFSK) mode, your program sends a
complete sequence of bits for each packet. The sensors generate the
frequency shifts and play the result as a burst. You set the silent interval
before the next burst. Use the LE 1M or LE 2M preset for Bluetooth LE, or
enter the modulation settings to match a different radio.

.. figure:: _static/iq-gfsk-packets.svg
   :target: _static/iq-gfsk-packets.svg
   :alt: The bits of two GFSK bursts change frequency smoothly while the signal is on. The envelope drops to zero in the pause between packets.
   :align: center

   The upper trace shows frequency deviation for short 1 Mbaud bursts.
   The pause follows each packet record, regardless of UDP or WebSocket
   message boundaries.

Send a Bluetooth LE advertisement
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Use a non-connectable advertisement to try the LE 1M preset with a nearby
scanner. The preset sets the radio modulation. To build the bytes to send,
give ``ble_le1m_packet()`` the header and payload (the PDU), along with the
channel. It adds the preamble, access address and CRC, and applies the
channel's whitening sequence.

For a first test, tune the array to 2402 MHz, which is BLE advertising
channel 37. Use the preparation above with ``feed="antenna_r"`` and
set a scanner to listen on channel 37. The example sends one legacy,
non-connectable advertisement with the local name ``Lab``. Repeat the
burst if you use a scanner that cycles through channels. Run the code
while the prepared pool is open.

.. code-block:: python

   from espargos.iq.tx.sources import Stream, GFSK, ble_le1m_packet

   address = bytes.fromhex("01 00 00 00 00 C2")  # Static random address, LSB first
   flags = bytes([2, 0x01, 0x04])  # BR/EDR Not Supported
   name = bytes([4, 0x09]) + b"Lab"  # Complete Local Name
   payload = address + flags + name
   pdu = bytes([0x42, len(payload)]) + payload  # ADV_NONCONN_IND, random address

   air_packet = ble_le1m_packet(pdu, channel=37)
   beam.waveform = Stream(mode="gfsk", modulation=GFSK.le1m())
   with beam.open_stream() as stream:
       stream.write_packet(air_packet, gap_us=20_000)
       stream.finish()
       pool.start_transmission()
       try:
           stream.start()
           stream.wait()
       finally:
           pool.stop_transmission()

For LE 2M, use ``GFSK.le2m()`` and ``ble_le2m_packet()``. LE 2M uses data or
secondary advertising channels 0 through 36. The helper defaults to
channel 0 (2404 MHz). For connection packets, supply the connection's
access address and CRC initializer. Your application chooses the channel
and decides when to send each packet.

Custom GFSK settings
~~~~~~~~~~~~~~~~~~~~

The command-line client reads the length-prefixed packet records described
above. In Python, pass just the on-air bytes to ``write_packet()``. Bits
are sent least significant first within each byte. Use ``bit_count`` when
the last byte is only partly used.

A packet can contain up to 1,020 bytes. Its bits and the following pause
must fit within 65,536 symbol intervals. At 2 Mbaud, the packet length
and gap determine how much data the host must deliver.
Keep stored waveforms silent on the sensors carrying the 2 Mbaud stream.

If you are matching a radio other than Bluetooth LE, start with its symbol
rate and frequency deviation. The modulation index is twice the deviation
from the center frequency divided by the symbol rate. Gaussian BT controls
the smoothing. A lower BT makes the transitions more gradual. The
``GFSK`` constructor accepts BT from 0.2 to 1 and a filter span of two or
four symbols. The modulation index ranges from 1/16 to 1 in steps of 1/16.
Rates must divide 16 MSa/s exactly and lie between 125 kbaud
and 2 Mbaud. The constructor raises ``ValueError`` if the sensors cannot generate
the selected combination of rate, modulation index and span.

Buffer status and underruns
---------------------------

The client sends samples, indices or packets over the board's UDP or
WebSocket stream. Each sensor sends its buffer space, stream state and error
counters back in a cumulative ``TXSTREAM_STATUS`` report on that connection. The client prefills the sensors and schedules
a common start. By default ``start()`` allows half a second to deliver the
command, plus 50 ms for the sensors to prepare playback.
For live audio or a GUI, put writes on a worker thread. A write can wait
if any sensor runs low on buffer space.

Use ``stream.status()`` to see how many samples or symbols have reached
each sensor and how far it has played. Check ``missing`` separately for
gaps and ``clipped`` for samples outside the output range.

UDP uses packet offsets to keep later data aligned. Missing data becomes
silence and the client does not retransmit it. If the buffer runs dry, the
sensors stop that stream's contribution. Further writes can fill a fresh session
and start together on the original symbol grid. Check ``stream.resumptions``
for the number of recoveries. A hardware refill fault or a sensor restart
requires you to prepare and calibrate again before resuming coherent TX.

Multiple arrays
---------------

When several boards form one array, their sensors have to play
the same source samples at the same time. Connect them to the same clock,
then calibrate them in one call at the transmit frequency and rate. The shared
clock keeps their sample rates in step.
``pool.calibrate(espargos.IQMonitor())`` measures the timing and RF phase
differences across the selected boards. The master monitor needs an RF
path back from every participating transmitter. The amplifier-splitter supplied
with aperture kits passes REF in one direction and blocks that return path.
The SDK supports reciprocal TX calibration at 80 MSa/s only. For 16 MSa/s
streaming across boards, use a bidirectional REF network for monitor calibration.

Use a single pool and stream for the whole array. Each controller needs
matching modulation settings and 16 MSa/s playback. Give the client all
of the controller addresses so it assigns a common start time and sample
offsets. For geometric steering, open the pool with the aperture layout.
See :doc:`combined-arrays` for the wiring and geometry.

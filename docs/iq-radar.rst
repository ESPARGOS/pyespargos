IQ radar
========

.. figure:: _static/iq-radar.svg
   :alt: Isometric view of one ESPARGOS array transmitting toward a person and receiving the reflection.
   :width: 100%

   Monostatic radar uses transmitters and receivers on the same array to detect reflections.

.. warning::

   **Authorization to transmit is required.**

   Enable :term:`transmit authorization` on each board only after
   confirming that you are legally permitted to transmit with the selected
   frequency, bandwidth, power and antenna configuration. IQ transmission is
   experimental and can produce high EIRP. Use this feature at your own risk.

A radar transmits a known signal and listens for its reflections. The
delay of a reflection gives the distance of the object, its change over
time gives the speed, and the phase across the receiving sensors gives the
direction.

Split-array IQ radar combines :doc:`IQ transmission <iq-transmission>` and
:doc:`IQ reception <iq-reception>` in mixed operation: some sensors run in
``iq_tx`` mode while others run in ``iq_rx`` mode. The transmitters send known
waveforms, and the receivers capture their reflections. This uses the same
TX and RX APIs described on those pages.

All eight sensors in pulse radar mode
-------------------------------------

With matching development firmware, one board can switch all eight sensors
between chirp transmission and reception within each pulse period. Use the
separate **Pulse Radar** page to edit the waveform. The page never starts
transmission. The REST settings are in :doc:`api/iq`.

For live range–Doppler and azimuth plots, select **Duplex Pulse Radar**
in the launcher. The demo transmits during calibration and measurement.
Use one board with transmit authorization for the entire sweep. From the
repository root, a three-direction scan at 2442 MHz can be started with the following command.

.. code-block:: sh

   ./demos/iq/duplex-pulse-radar/main.py -s 192.168.1.2 -o scan.step=20 -o scan.limit=20

Set **Azimuth** to fixed for a continuous boresight plot. **Short windows**
reduces the interval between Doppler measurements from 11.52 ms to 3.072 ms.
The host steers between dwells. Range is approximate and the default
blanking hides the first 56 samples. Check the range offset against a known
reflector. Normal exit mutes the board and leaves it in pulse radar mode.

For an azimuth scan in Python, open a pool with one board and pass the authorized
carrier in Hz to :class:`~espargos.iq.pulse_radar.PulseScan`. The board
must have transmit authorization. Entering the context changes the IQ
configuration and establishes a synchronized receive grid. Both calibration
and measurement transmit. Exiting mutes the board and leaves it in radar mode.

.. code-block:: python

   from espargos import Pool
   from espargos.iq.pulse_radar import PulseScan

   def scan(host, carrier_hz):
       with Pool(host) as pool, PulseScan(pool, carrier_hz) as radar:
           phase_deg, delay_samples = radar.calibrate()
           return {angle: radar.measure(angle).mean(axis=0) for angle in (-20, 0, 20)}

The scan uses a 40 MHz nonlinear sweep, 48 transmit samples at 80 MSa/s
and 256 receive samples at 40 MSa/s. One period covers six receive chunks.
The sensors add alternate pulses with opposite signs to reject carrier
leakage. Each 1800-chunk window spans 11.52 ms and covers 300 pulses.
At shorter periods the firmware schedules only some pulse pairs to meet
the memory read deadline. Check both the actual and nominal counts. Discard any partial or deadline-aborted
record even when the counts match. A complete window can still contain
timing errors on individual pulses. Validate direction and range against
a known target before interpreting the profiles.

For direct access, establish the grid with ``pool.calibrate()`` in
``iq_rx`` mode before selecting ``pool.configure(mode="pulse_radar", ...)``.
Subscribe through ``pool.pulse_radar.measurements["accumulate"]``. Configuration
mutes transmission. A new measurement needs fresh calibration after
changing frequency, gain, timing or roles.

.. autoclass:: espargos.iq.pulse_radar.PulseScan
   :members: calibrate, steer, measure

Split-array operation
---------------------

Each sensor is half-duplex. It can transmit or receive, but not both at once. Separate sensors
can transmit and receive at the same time, on one board or across several
boards. Combining their measurements requires a shared clock and calibration.
See :doc:`combined-arrays`.

The library provides waveform generation, synchronized capture and calibration.
Your application turns those samples into range, motion and direction estimates.
The same APIs support OFDM signals, LFM chirps and other uploaded IQ waveforms.

.. important::

   **Use the Accumulate trigger mode for repeating radar waveforms.**

   With ``trigger={"mode": "accumulate"}``, each sensor averages matching complex IQ samples
   across repeated waveforms before sending them to Python. Stable reflections
   add together while uncorrelated noise averages down. This makes weak echoes
   easier to detect and reduces network traffic and host processing compared
   with transferring every repetition separately.

   Keep the averaging window short enough to preserve the motion you want to
   measure. Successive averaged captures can then be used for Doppler processing.

   Set the accumulation vector to the waveform's repetition length in received
   samples, or an integer multiple of it. See :ref:`iq-accumulate` for settings
   and the callback API.

Radar types and examples
------------------------

Radar systems differ in the signals they transmit and how they use their
sensors. These choices affect detection range, the ability to separate nearby
targets, and how much of the scene can be observed at once.

**Waveform and timing**

* **OFDM radar**
  measures reflections across many frequency tones. It supports continuous
  observation and efficient FFT processing. With simultaneous TX and RX,
  leakage from the transmitters into the receivers often limits sensitivity
  to weak echoes (*self-interference*).
* **Pulse radar**
  sends a pulse, then listens during a quiet interval, reducing direct TX
  interference. Nearby echoes may return while the transmitter is still sending or before
  the receiver is ready, so close targets can be missed. Longer pulses increase
  this blind range. Pulses can be modulated, for example with a frequency
  sweep (chirp). Matched filtering then compresses each echo into a narrow
  peak (*pulse compression*), combining the energy of a long pulse with the
  ability to distinguish targets close together in range.

**Sensor use**

* **MIMO radar**
  separates signals from several transmitters to measure each TX/RX pair.
  With suitable sensor positions, these pairs form a larger virtual aperture
  and improve angular resolution. Separating and processing the signals adds
  complexity.
* **Radar with TX beamforming** sends the same waveform coherently from several
  sensors. Concentrating energy toward a target can increase detection range,
  but covers a narrower region at once. Wider coverage requires scanning or
  sharing power between beams. See :doc:`iq-transmission` for steering.

ESPARGOS provides waveform uploads, per-sensor TX/RX roles, synchronized IQ
capture and beam steering. These building blocks support many radar designs
on one board or several arrays, within the hardware's bandwidth and timing
limits. Your application chooses the waveforms, sensor layout and processing.

Working with the library
------------------------

1. **Choose transmitters and receivers.** Use :meth:`pool.select() <espargos.pool.Pool.select>` and
   :meth:`configure() <espargos.pool.SensorSelection.configure>` to assign sensor modes, frequency and antenna feeds.
2. **Prepare the waveforms.** Add signals through :attr:`pool.iq_tx.signals <espargos.iq.tx.transmitter.IQTransmitter.signals>` and set
   the replay length before calibration. See :doc:`iq-transmission` for
   waveform generation and steering.
3. **Calibrate.** Call :meth:`pool.calibrate() <espargos.pool.Pool.calibrate>` to align the sensors. With
   transmitters and receivers in the pool it also measures the TX–RX hardware delay, which a propagation delay
   or range measurement needs. ``pool.require_calibration("FR+FT+F-delay")`` confirms that. See :doc:`iq-timing`.
4. **Capture.** Set the trigger with ``configure(trigger={...})``, register a callback on
   :attr:`pool.iq_rx <espargos.pool.Pool.iq_rx>`, and start transmission
   on the selected sensors with
   :meth:`start_transmission() <espargos.pool.SensorSelection.start_transmission>`. See :doc:`iq-reception` for capture modes and
   sample timing. The capture interval and waveform repetition period are
   separate settings.
5. **Apply corrections and process.** Check that the capture has a matching
   calibration (``pool.iq_rx.reference_id(capture) is not None``) and apply the
   RX correction with ``pool.iq_rx.apply_calibration(capture, spectrum=...)``. TX corrections are
   already applied by the sensors. Remove the TX–RX hardware delay once,
   either from the spectra or from the measured delay.

Processing depends on the waveform. For OFDM, you can estimate a channel
response by comparing received and transmitted subcarriers. For a pulse, you
can correlate the received samples with the transmitted waveform. For a chirp,
you can also mix the received signal with a reference chirp (dechirping).
These processing steps belong to the application.

What the measurements tell us
-----------------------------

A reflection's delay gives the total distance traveled from transmitter to
target to receiver. When transmitter and receiver are close together compared
with the target distance, range is approximately::

   propagation_delay_s = measured_delay_s - hardware_delay_s
   range_m = 299792458.0 * propagation_delay_s / 2

With separated transmit and receive arrays, this delay gives the sum of the
two path lengths, not the distance from either array alone.

Changes in phase over successive captures reveal motion through the Doppler
effect. Phase differences between sensors provide information about direction.
Both measurements need stable phase references. Restarting or retuning sensors
can introduce changes unrelated to the target.

Measurements are often arranged by sensor, sample or frequency, and capture
time. This is called a *radar data cube*. The figure shows the frequency-domain
form, after estimating channel responses:

.. figure:: _static/radar-cube.svg
   :alt: Measurements arranged by sensor, frequency and capture time, used to estimate direction, delay and motion.
   :width: 100%

   Each dimension provides information about a different target property.

More bandwidth improves range resolution, a longer observation helps separate
Doppler frequencies, and a larger array can separate closer directions.
For the processing theory, see Mark A. Richards, `Fundamentals of Radar Signal
Processing, third edition
<https://www.mheducation.com/highered/mhp/product/fundamentals-radar-signal-processing-third-edition.html>`_.

RX and TX calibration align the sensors within each group. To keep hardware
delay from appearing as target distance, also measure the TX–RX delay. See
:ref:`calibration-range-zero` for the procedure and reuse after RX/TX switches.

.. _pulse-radar-demo:

Pulse radar demo
----------------

The pulse radar demo transmits a short chirp and looks for delayed copies
in the received samples. The direct signal from the transmitters can be
much stronger than any echo. :doc:`iq-blanking` limits how much of that
signal reaches the receivers.

.. code-block:: bash

   ./demos/iq/pulse-radar/main.py -s 192.168.1.2

.. figure:: _static/iq-pulse-blanking.svg
   :alt: RX isolates 150 ns before TX connects and reconnects 150 ns after the chirp ends.
   :width: 100%

   Desired switch timing around one pulse, relative to the direct signal
   at the receivers. The demo measures each switch’s delay before assigning
   the transmitters.

At the default 40 MSa/s, the 24-sample chirp lasts 600 ns and repeats
every 12.8 µs. It sweeps faster near both ends of its band
(:class:`NLFM <espargos.iq.tx.waveforms.NLFM>`), which keeps range sidelobes
low at constant transmit power. The receivers accumulate the first 256 samples of each
period. With **Discard RX samples** set to **Auto**, the demo skips the
first 32 samples to allow for the pulse and receiver recovery. That leaves
a blind range of about 120 m.

The left plot shows range and radial velocity. The right plot shows range
and azimuth. Both use the selected velocity interval. In a fixed beam,
the left plot looks straight ahead while the right also includes echoes
from other directions.

MIMO radar demo
---------------

.. figure:: _static/mimo-radar.jpg
   :alt: MIMO radar showing a moving hand about 5 m from the array in the range–Doppler and range–azimuth plots.
   :width: 100%

   Moving a hand about 5 m from a single ESPARGOS One array. The left plot
   shows range and radial velocity, and the right plot shows range and
   horizontal direction.

For one array::

   ./demos/iq/mimo-radar/main.py -s 192.168.1.2

For an aperture kit::

   ./demos/iq/mimo-radar/main.py -c config/aperture-kit-8x4.yml

Two sensors at opposite corners
transmit OFDM signals on alternating subcarriers. The other sensors receive.
This lets the demo separate the two transmitted signals and measure each
TX/RX pair. Combining these pairs gives more spatial measurements than using
one transmitter alone, forming a *virtual array*.

The sensors average repeated captures before sending them to Python. The demo
then displays moving reflections by range and velocity, or by range and
horizontal direction. Its processing is written for these two waveforms and
the chosen capture interval. Other applications can choose their own waveforms,
sensor selections and processing through the same library APIs.

Startup measures RX, TX and TX–RX delay through Reference. Single arrays use
the controller monitor for TX calibration. Aperture kits use sensor
reciprocity because their amplified splitter blocks the return path to the
controller. The TX–RX link measurement uses coupling between sensor ports.

Stopping inserts silence without stopping replay. Resuming preserves timing.
Because each transmitter uses every second subcarrier, delays separated by
half a waveform period look the same to the demo. The library's timing probes
are independent of these pilots.

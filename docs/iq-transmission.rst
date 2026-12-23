IQ transmission
===============

In ``iq_tx`` mode a sensor transmits samples that you supply. With
several sensors transmitting the same waveform, the array forms a beam
that you can point in a direction.

This page explains how to transmit arbitrary cyclic IQ waveforms. You choose
the samples for one period, and the sensors play them in a loop. To stream
non-repeating data, see :doc:`iq-transmit-streaming`.

.. figure:: _static/iq-beams.svg
   :alt: One ESPARGOS array steering a sensing chirp left and a communications waveform right
   :align: center

   ESPARGOS is a digital phased array, so it can form multiple beams at once.
   Each sensor transmits the sum of its contributions to the beams. Each beam
   can have its own waveform and direction.

.. warning::

   **Authorization to transmit is required.**

   Enable transmit authorization in the controller's Settings only after
   confirming that you are legally permitted to transmit with the selected
   frequency, bandwidth, power and antenna configuration. IQ transmission is
   experimental and can produce high EIRP. Use this feature at your own risk.

To configure a **signal**, choose a waveform, set its amplitude and select
the sensors that will transmit it. You can steer the signal across those
sensors to form a beam, or assign independent signals to individual sensors.
Each sensor continuously replays its IQ buffer at 80, 40, 32 or 16 MSa/s.
If several signals share a sensor, it transmits their sum.

Depending on the digital amplitude and RF gain settings, each sensor can
transmit more than 20 dBm (100 mW). High transmit amplitudes and RF gains
can produce very strong signals and unwanted emissions such as harmonics.
At these settings, expect the array to draw more current than its power
supply can deliver, which can cause the array to crash. Driving a sensor
too hard can also permanently damage its on-chip power amplifier.

Transmit a tone
---------------

The tone is available at the Reference port.

.. code-block:: python

   from espargos import IQReciprocity, Pool
   from espargos.iq.tx.waveforms import CW

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_tx", frequency_hz=2380e6,
                      sample_rate_hz=80e6, bandwidth_hz=40e6,
                      rf_gain={"a": 0, "b": 0}, feed="reference")
       tx = pool.iq_tx
       tone = tx.signals.add(waveform=CW(offset_hz=1.25e6), amplitude=0.05)
       pool.calibrate(IQReciprocity())

       pool.start_transmission()
       input("Transmitting. Press Enter to mute... ")
       pool.stop_transmission()

By default a signal uses the sensors currently in IQ TX mode. It keeps that
sensor selection until you change it. Each sensor starts with unit weight
and retains its calibration corrections.

:meth:`start_transmission() <espargos.pool.SensorSelection.start_transmission>` and
:meth:`stop_transmission() <espargos.pool.SensorSelection.stop_transmission>` act on the
sensors of the pool or selection they are called on. Pass ``amplitude=`` to
``start_transmission()`` to scale the prepared waveform (the default is 1.0).
For selected sensors in WiFi mode, the same calls start and pause their
packet schedule. See :doc:`wifi-transmission`.

The default loop contains 1024 samples. Set :attr:`tx.samples <espargos.iq.tx.transmitter.IQTransmitter.samples>`
to a power of two from 256 to 8192. The signals on an array share the loop
length and playback rate. The default rate is 80 MSa/s. For example, call
``pool.configure(sample_rate_hz=16_000_000)`` with the sensors in IQ TX mode
to select 16 MSa/s. On a board with both transmitters and receivers, include
every active transmitter in the selection. The receivers keep their own rate.
Changing the TX rate mutes the array. Reapply the signals and calibrate
before starting transmission again.

The replay period is ``tx.samples / sample_rate_hz``, independent of the receive
capture interval. At 8192 samples it is 102.4, 204.8, 256 or 512 µs at
80, 40, 32 or 16 MSa/s respectively. Changing the length can also invalidate
calibration. Waveform frequencies and durations retain their physical units at every
rate. Raw IQ sample arrays are played at the selected rate without resampling.
Below 80 MSa/s, use ``pool.calibrate(espargos.IQMonitor())``. Reciprocal
calibration and reuse of calibration across replay restarts require 80 MSa/s:
the slower replay start has a sample ambiguity that its timestamp does not
resolve. The monitor measures the final running transmitters directly.

To send a live waveform or a sequence of symbols from your computer, see
:doc:`iq-transmit-streaming`.

An individual array can also use ``pool.calibrate(espargos.IQMonitor())`` for calibration.
See :ref:`calibration-tx-choice` for the two methods and their requirements.

To transmit through an antenna feed, configure ``feed="antenna_r"`` or
``"antenna_l"`` instead. ``"isolated"`` disconnects both antenna feeds and Reference.
Stopping transmission replaces the samples with silence while replay keeps
running, preserving calibration timing. Closing the pool also stops TX.

See :doc:`iq-blanking` to disconnect the RF output between pulses while playback continues.

Choose a waveform
-----------------

The standard waveforms are synthesized on each sensor. We send their
parameters instead of uploading a buffer of samples, which allows faster
waveform switching.

Waveforms contain only source parameters. Amplitude and steering belong to
the signal, while frequency, RF gain, bandwidth and feed belong to the
radio configuration.

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Waveform
     - Example
   * - Complex tone
     - :class:`CW(offset_hz=1e6) <espargos.iq.tx.waveforms.CW>`
   * - Two tones
     - :class:`TwoTone(first_hz=-1e6, second_hz=1e6) <espargos.iq.tx.waveforms.TwoTone>`
   * - Linear chirp
     - :class:`LFM(start_hz=-40e6, stop_hz=40e6, duration_s=0.4e-6, delay_s=0) <espargos.iq.tx.waveforms.LFM>`
   * - Nonlinear chirp
     - :class:`NLFM(start_hz=-20e6, stop_hz=20e6, duration_s=0.6e-6, delay_s=0) <espargos.iq.tx.waveforms.NLFM>`
   * - Repeating noise
     - :class:`Noise(seed=123) <espargos.iq.tx.waveforms.Noise>`
   * - Repeating QPSK sequence
     - :class:`QPSK(seed=123) <espargos.iq.tx.waveforms.QPSK>`
   * - Uploaded IQ samples
     - :class:`IQSamples(complex_samples) <espargos.iq.tx.waveforms.IQSamples>` or :meth:`IQSamples.from_file("signal.npy") <espargos.iq.tx.waveforms.IQSamples.from_file>`

Two tones have equal amplitude. Their offsets are independent and measured
relative to the radio's center frequency, each within half the selected sample
rate (for example, ±8 MHz at 16 MSa/s). The examples above use
the default 80 MSa/s rate.

We can replace a signal's waveform directly::

   from espargos.iq.tx.waveforms import LFM

   tone.waveform = LFM(duration_s=0.4e-6, delay_s=1e-6)

Chirp duration and delay must use whole samples (12.5 ns at 80 MSa/s,
25 ns at 40 MSa/s, 31.25 ns at 32 MSa/s, 62.5 ns at 16 MSa/s) and fit
inside the replay buffer. The remainder of the buffer is silent.

A nonlinear chirp sweeps faster near both ends of its band. Its spectrum
tapers off without reducing the amplitude, which gives a matched filter lower
sidelobes and slightly less resolution than a linear chirp. Sensors with older
firmware reject this waveform. For them, pass the samples from
:meth:`synthesize() <espargos.iq.tx.waveforms.Waveform.synthesize>` to :class:`IQSamples <espargos.iq.tx.waveforms.IQSamples>`.

With ``alternate=True``, either chirp repeats after half the replay buffer with
inverted polarity. A radar can then tell echoes from responses of the receiver
that ignore the polarity. This also requires current firmware.

:class:`IQSamples <espargos.iq.tx.waveforms.IQSamples>` copies a one-dimensional complex array and quantizes it once.
Each I and Q value must lie within ±1. Files may contain a complex NumPy array
or two columns of I/Q values in CSV or whitespace-separated text. The sample
count must match :attr:`tx.samples <espargos.iq.tx.transmitter.IQTransmitter.samples>`. Values retain their scale unless we explicitly
request :meth:`IQSamples.from_file(path, normalize=True) <espargos.iq.tx.waveforms.IQSamples.from_file>`.

These sources repeat. Noise and QPSK waveforms do not generate a continuing
stream of fresh data.

Synthesize samples in Python
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each waveform also provides :meth:`synthesize() <espargos.iq.tx.waveforms.Waveform.synthesize>`. We can inspect its samples
without connecting to an array, use them in a simulation, or save them to a
file::

   import numpy as np
   from espargos.iq.tx.waveforms import LFM

   chirp = LFM(start_hz=-20e6, stop_hz=20e6, duration_s=1e-6,
               delay_s=0.2e-6)
   iq = chirp.synthesize(samples=256)
   time_s = np.arange(iq.size) / 80e6
   np.save("chirp.npy", iq)

The result is a complex NumPy array in full-scale units, before signal
amplitude, steering and calibration. Pass ``sample_rate_hz=40e6`` to
``synthesize`` for a 40 MSa/s offline preview (the default is 80 MSa/s).
Synthesis follows the sensor's frequency
rounding and sample quantization. Tone and chirp frequencies are rounded to
multiples of ``sample_rate_hz / samples``. Noise and QPSK use the same seeded sequence as
the sensor. :meth:`IQSamples.synthesize() <espargos.iq.tx.waveforms.Waveform.synthesize>` returns the quantized uploaded samples.

.. figure:: _static/iq-lfm.svg
   :alt: In-phase and quadrature samples of a delayed linear chirp
   :align: center

   I and Q for the chirp above. The 1 µs sweep starts after a 0.2 µs delay,
   followed by silence until the replay buffer repeats at 3.2 µs.

.. _iq-transmission-beam-direction:

Steer one or more beams
-----------------------

A signal that all sensors transmit forms a beam. Its ``steering=`` setting
is a beamformer. The beamformer takes a target and calculates one complex
weight per sensor. For a distant receiver the target is a
:class:`Beamspace <espargos.steering.Beamspace>` direction. For example, to
transmit a tone toward a receiver at 20°, set the beamformer when you add
the tone. You can later change that setting with ``beam.steering``.
The sensors reuse the waveform when you change its steering or amplitude.

.. code-block:: python

   from espargos.steering import Bartlett, Beamspace
   from espargos.iq.tx.waveforms import CW

   beam = tx.signals.add(
       waveform=CW(offset_hz=1e6),
       amplitude=0.05,
       steering=Bartlett(Beamspace.from_angles(azimuth_deg=20, elevation_deg=0)),
   )
   beam.steering = Bartlett(Beamspace.from_angles(azimuth_deg=-15, elevation_deg=5))

Azimuth and elevation are both 0° at boresight.

Two beamformers are available:

* :class:`Bartlett <espargos.steering.Bartlett>` is the conventional
  beamformer. Every sensor transmits at full amplitude, with phases that
  add up in the chosen direction. ``taper="chebyshev"`` with
  ``sidelobe_db=30`` or ``taper="hamming"`` lowers the sidelobes. The beam
  then becomes wider and the array radiates less power.
* :class:`MVDR <espargos.steering.MVDR>` keeps full gain toward the chosen
  direction and radiates as little as possible in directions you name.
  ``nulls=[...]`` lists those directions. ``nulls="other_beams"`` uses the
  directions of the other beams on the same sensors, which keeps two
  beams from leaking into each other. ``covariance=R`` takes a receive
  covariance matrix of the same sensors and suppresses the directions that
  were strong on reception. Without any of these, MVDR gives the same
  weights as Bartlett.

::

   from espargos.steering import MVDR

   target = Beamspace.from_angles(azimuth_deg=20)
   beam.steering = Bartlett(target, taper="chebyshev", sidelobe_db=30)
   beam.steering = MVDR(target, nulls=[Beamspace.from_angles(azimuth_deg=-35)])

A receiver close to the array sees a curved wavefront, and a direction
alone no longer describes it. This matters within roughly ``2 D² / λ`` of
an aperture of width ``D``, which is about 0.6 m for one board and 4 m for
an aperture kit. For such a receiver the target is a
:class:`Point <espargos.steering.Point>`, and the beam focuses on that
location. Both beamformers accept points as targets and as nulls::

   from espargos.steering import Point

   beam.steering = Bartlett(Point.in_aperture(0.2, 0.0, 0.8))
   beam.steering = MVDR(Point.in_world(1.5, 2.0, 1.2), nulls=[Point.in_world(0.5, 2.5, 1.2)])

``Point.in_aperture(x, y, z)`` is in metres from the centre of the
aperture: x horizontal and y vertical with the same signs as beamspace u
and v, z in front of the array. ``Point.in_world(x, y, z)`` uses the
coordinates of the :ref:`aperture poses <array-layout-pose>` in the layout
file, so the aperture needs a pose.

Both scale their weights so that the strongest sensor transmits at the
signal's ``amplitude``. A null costs some gain toward the target when it
lies close to the main beam. ``loading`` sets that trade-off, and a larger
value gives up less gain for a shallower null. One board can place at most
seven nulls. Reflections in a room reach the receiver from other
directions, so the power measured at a nulled position indoors usually
drops by 10 to 15 dB, not to zero. The ``covariance`` form accounts for
reflections because it uses the measured channel.

The array calculates steering phases at the radio's center frequency. Away from
boresight, a tone offset from that frequency points at a slightly different
angle. This shift is called beam squint.

If the direction changes as part of the transmission, use :doc:`iq-beam-steering`.
For example, a sensor can sweep the same tone through a list of angles, or
your application can send a new direction each time the receiver moves.
These changes apply during playback. The signal keeps its configured direction
for the next time you prepare its waveform.

We can add several signals with different waveforms and directions. The
library does not divide amplitudes by the number of signals. Each sensor
can mix four cyclic beams and one optional live stream.
The sum of the amplitude-weight magnitudes must not exceed one. The library
raises an error if either limit is exceeded.

Beamformers across boards require the sensor positions, one calibrated
:doc:`clock group <clock-groups>` and reference distribution. For a combined aperture, load its layout::

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       pool.configure(mode="iq_tx", frequency_hz=2380e6)
       tx = pool.iq_tx
       # Add signals, calibrate and start as above.

A layout with several apertures gives each aperture its own beams. A
direction, an aperture point and a taper are relative to one aperture, so
the sensors of such a signal must all lie in that aperture, for example
``sensors=pool.apertures["left"]``. A signal that spans several apertures
can focus on a ``Point.in_world()`` target, because the poses place all
its sensors in one coordinate system.

Independent sensor signals and custom weights
---------------------------------------------

The four-contribution limit applies per sensor, not per pool. We can therefore
assign a different waveform to every sensor in an aperture kit:

.. code-block:: python

   from espargos.iq.tx.waveforms import CW

   with tx.update():
       tx.signals.clear()
       for index, sensor in enumerate(pool.sensors):
           tx.signals.add(
               waveform=CW(offset_hz=(index + 1) * 625e3),
               amplitude=0.01,
               sensors=[sensor],
           )

``sensors`` accepts :class:`Sensor <espargos.calibration.Sensor>` objects or a selection such as
:meth:`pool.select(boards=["ba1"], sensors=[0, 1]) <espargos.pool.Pool.select>`. Every selected sensor must be
in IQ TX mode. We can change a signal's selection with
:meth:`signal.update(sensors=selection) <espargos.iq.tx.signals.TXSignal.update>`.

For custom spatial weights, we use :class:`Weights <espargos.steering.Weights>` instead of a beamformer::

   from espargos.steering import Weights

   signal.steering = Weights(
       {sensor_a: 1.0, sensor_b: 0.5j},
   )

To shift a looped waveform in time on individual sensors, set
``signal.delay_samples = {sensor_b: 1.5}``. Here sensor B plays the
waveform 1.5 samples later, wrapping at the end of the loop. The delay is
relative to the calibrated timing and uses the selected playback rate.
Other sensors use zero delay. Scheduled steering preserves these delays.

Unspecified sensors use unit weight. Each sensor applies its weight after calibration. Starting a beam with a beamformer requires valid TX
corrections with a common reference for its sensors. Independently calibrated
groups need one calibration that covers all their sensors before they can form a beam.
Waveforms can still be prepared before calibration. Explicit
:class:`Weights <espargos.steering.Weights>` leave phase alignment to the caller.

The beamformers use the sensor positions from
:meth:`Pool.from_config() <espargos.pool.Pool.from_config>`. To inspect
their result, call ``beamformer.weights(positions, frequency_hz)`` with the
horizontal and vertical sensor positions in metres, shape ``(sensors, 2)``.
World targets need a :class:`SensorArray <espargos.steering.SensorArray>`
with the world positions in place of that array.
:func:`array_pattern() <espargos.algorithms.beamforming.array_pattern>`
then predicts the relative power that these weights radiate in any
direction. For a custom geometry, calculate one complex weight per sensor and pass the mapping to
:class:`Weights <espargos.steering.Weights>`.

Updating and removing signals
-----------------------------

Signal edits normally apply immediately. A handle remains valid until we
remove it::

   beam.amplitude = 0.02
   beam.remove()
   tx.signals.clear()

Removing a signal recomputes the affected sensors' buffers. If no signal
remains on a sensor, it replays silence.

We can batch several edits into one update::

   with tx.update():
       first.steering = Bartlett(Beamspace.from_angles(azimuth_deg=15))
       second.amplitude = 0.03

The library validates the whole configuration before sending waveform commands.
Immediate updates reach sensors as the commands arrive. To apply them at a
shared replay boundary, use :meth:`tx.update(start_sample=boundary) <espargos.iq.tx.transmitter.IQTransmitter.update>`. The boundary
is a sample number on the synchronized replay timeline and must be a multiple
of :attr:`tx.samples <espargos.iq.tx.transmitter.IQTransmitter.samples>`. Allow enough time to transfer and prepare every contribution.
Scheduled updates require running, synchronized TX and an unchanged replay
length. The firmware switches buffers in software, so the actual switch can
lag the requested boundary slightly. :meth:`tx.read() <espargos.iq.tx.transmitter.IQTransmitter.read>` reports each sensor's
``applied_sample``. Scheduling does not provide a rollback of commands already
sent if a later device fails.

``tx.authorized()`` asks each board whether transmission is authorized and
returns one boolean per board. After a connection
failure, ``tx.reconnect()`` recovers the streams and the device state. It
leaves the transmitters muted, so call ``start_transmission()`` again.

Calls are blocking. Use one control thread for configuration, signal edits and
calibration. In a GUI, that should be a worker thread. Capture callbacks should
queue data for processing rather than reconfigure hardware.

Reference monitor
-----------------

The controller radio of the clock master can capture short bursts from the
reference path, independently of sensor transmission. See
:ref:`controller-monitor`. In a multi-clock pool, select the boards of one
clock group first, as in ``pool.select(boards=group.hosts).reference``.

IQ transmit beamforming demo
----------------------------

From the pyespargos checkout, with the demo dependencies installed::

   ./demos/iq/transmit-beamforming/main.py -s 192.168.1.2

For the aperture kit::

   ./demos/iq/transmit-beamforming/main.py -c config/aperture-kit-8x4.yml

The demo selects IQ TX on all sensors, calibrates at startup, then starts
transmitting on the right antenna feed. Each beam tab controls one signal.
We can choose its waveform and drag its handle in the beamspace plot. Below
the plot, each beam selects its beamformer, a taper for Bartlett, and for
MVDR whether to place nulls on the other beams. **Focus on a point** turns
the direction into a point at the entered distance. The plot shows the
predicted pattern of the selected beam behind the handles. The demo
shares the amplitude budget between beams by dividing the selected amplitude
by the beam count. The reference monitor has a separate start/stop control.
Closing the demo mutes the transmitters.

See :doc:`iq-radar` for simultaneous IQ reception, orthogonal pilots and
the TX–RX link measurement.

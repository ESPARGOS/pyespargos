Calibrating an array
====================

The sensors of an array each add their own phase shift and delay to a
signal. Calibration measures these offsets so that the SDK can remove
them. Without it, phase differences between sensors say nothing about the
direction of a signal, and transmitting sensors cannot form a beam.
:doc:`calibration-methods` explains the background.

Calibration in short
--------------------

Calibrating an array takes two steps:

1. Put the sensors into the mode and on the frequency you want to use, with
   :meth:`pool.configure() <espargos.pool.SensorSelection.configure>` or, for
   some of the sensors, ``pool.select(...).configure()``.
2. Call :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>`.
   It runs every measurement that this configuration allows and gives the
   sensors the most complete calibration they can have.

For a single board that receives WiFi, this looks as follows::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6)
       result = pool.calibrate()

The same two steps apply to every mode and to arrays of several boards.
Receivers are then ready for direction finding, and transmitters for
beamforming. Calibrate again after changing the configuration, see
:ref:`calibration-validity` for the changes that require it.

The controller generates the reference signal for the measurement and sends
it to the sensors over the wired reference path. Two things are worth knowing before the
call:

* Calibrating receivers needs no transmit authorization. Calibrating
  transmitters does, because they send pilots. Transmitters on a board
  without authorization are left out of the calibration.
* For a wired kit, create the pool with
  ``Pool.from_config("config/aperture-kit-8x4.yml")`` so that calibration can
  account for the reference cables.

Most applications need nothing more than this. The rest of this page shows
how to apply a calibration to received WiFi and IQ data, which changes
require a new measurement and how to save calibrations. The other pages of
this chapter cover more advanced uses, such as measuring only part of what is
possible:

* :doc:`calibration-procedures` shows how to choose the measurements and
  their options and how to check what a calibration provides.
* :doc:`calibration-groups` covers sensor subsets, arrays with several clock
  groups and combining separate measurements.
* :doc:`iq-timing` covers the delay between transmission and reception.
* :doc:`calibration-solver` explains how the SDK computes corrections from
  the stored measurements.
* :doc:`calibration-objects` describes the result objects and the store that
  holds them, and :doc:`controller-radio` the radio that sends the
  reference signal and monitors the transmitters.

Measure and apply a WiFi calibration
------------------------------------

For WiFi, :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` measures each
configured channel without retuning the sensors. The measurement is the
procedure :class:`WiFiReference <espargos.wifi.calibration_procedures.WiFiReference>`.
Its ``duration`` is the capture time per channel in seconds, counted from the
first complete reference packet. Sensors
receive nothing for a few seconds after a channel change, so a calibration that
follows ``configure(channel=...)`` waits up to ten seconds for reception to
resume. CSI backlogs use the same packet correction as
``receiver.apply_calibration()``. Sensors that resolve to one reference on one
channel also share a timebase, which supports timestamp-based frame
association and WiFi transmit scheduling. Sensors on different channels keep
separate groups.

.. code-block:: python

   from espargos import Pool, WiFiReference

   with Pool("192.168.1.3") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0,
                      csi_acquisition={"acquire_csi_force_lltf": True})
       pool.select(sensors=[0, 1, 2, 3]).configure(channel=1)
       receiver = pool.wifi
       result = pool.calibrate(WiFiReference(duration=2))

       def receive(cluster):
           calibrated = receiver.apply_calibration(cluster, "lltf")
           # Shape: (boards, rows, columns, subcarriers).
           # Missing or unselected sensors contain NaN.
           print(calibrated.shape)

       receiver.measurements.subscribe(
           receive,
           sensors=pool.select(sensors=[0, 1, 2, 3]),
           accept_when=lambda c: c.lltf.valid_count == 4,
       )
       for _ in range(100):
           pool.run(timeout=0.05)

The receiver uses the calibration recorded with the packet, including for
callbacks processed after a retune. No HTTP request is needed to correct CSI.
If the reporting sensors on the packet's channel span independent references,
``apply_calibration()`` raises ``CalibrationError``. Select one group in
the subscription or join the groups, see :ref:`calibration-joining`.

We can use a subset of an existing measurement without recalibrating::

   from espargos import Sensor

   subset = result.select(sensors=[Sensor("192.168.1.3", a) for a in [0, 2]])

WiFi receivers that share a clock and a channel are calibrated in one measurement.
:meth:`Pool.from_config() <espargos.pool.Pool.from_config>` also supplies
the cable lengths used to correct for reference propagation delays and the
:ref:`installation residual <installation-residual>` that is added to
measured receive corrections.

.. code-block:: python

   from espargos import Pool

   with Pool.from_config("config/aperture-kit-8x4.yml") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       result = pool.calibrate()

Both 20 MHz and bonded 40 MHz WiFi channels are supported.

.. figure:: _static/calibration-csi.svg
   :alt: Measured reference CSI phase before and after phase and delay calibration

   Reference CSI phase relative to sensor 0, before and after correction
   for sensor offsets and modeled reference distribution delays.

Measure and apply an IQ calibration
-----------------------------------

For IQ reception, :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>`
synchronizes the sample grids and measures phase and delay with the broadband
REF source. It chooses the reference receive gain automatically.

Apply the receive corrections to the samples or to a spectrum. The call
raises ``IQCalibrationError`` when the calibration does not match the capture:

.. code-block:: python

   import numpy as np
   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6,
                      sample_rate_hz=80e6, feed="antenna_r")
       receiver = pool.iq_rx
       result = pool.calibrate()

       def receive(cluster):
           if receiver.reference_id(cluster) is None:
               return
           spectrum = np.fft.fftshift(np.fft.fft(cluster.iq, axis=-1), axes=-1)
           spectrum = receiver.apply_calibration(cluster, spectrum=spectrum)
           print(spectrum.shape)

       receiver.measurements["interval"].subscribe(receive)
       for _ in range(100):
           pool.run(timeout=0.05)

``apply_calibration(capture)`` without a spectrum returns corrected time-domain
samples. A supplied spectrum must be FFT-shifted and shaped
``(boards, rows, columns, ..., bins)``. Intermediate axes can hold several FFT
windows from the same capture. For stored groups or a different sensor order, use
:meth:`Calibration.response() <espargos.calibration.Calibration.response>`
with the states of the sensors and absolute RF frequencies.

IQ tuning accepts 2310–2640 MHz. Near the edges, individual sensors can lose
frequency lock even when the reference signal is strong. If several attempts
fail at the same sensor, try a center frequency closer to the 2.4 GHz WiFi
band. Python does not import calibration from the
web interface. See :doc:`iq-reception` for capture and trigger setup.

For IQ transmission, we first configure sensor modes and source waveforms.
``pool.calibrate()`` then also calibrates the transmitters. It measures them
with the controller's monitor receiver when the pool is a single board that
is its own clock master, and by exchanging pilots between the sensors otherwise. Pass a
procedure to choose the method yourself::

   from espargos import IQMonitor, IQReciprocity

   result = pool.calibrate(IQMonitor())
   # Or exchange pilots between sensors:
   result = pool.calibrate(IQReciprocity(path="reference"))

With reciprocity, choose ``path="antenna_l"`` or ``"antenna_r"`` for OTA
measurements. TX calibration applies the corrections on the sensors, so do
not apply them again to uploaded waveforms. Within each clock group, transmitters need a common
frequency and replay length. On an aperture kit with an amplifying splitter,
use reciprocity. The amplifier only passes the reference in one direction.
Calibrate multi-board transmitters from Python. The web interface supports
TX calibration on standalone arrays.

When calibrated transmitters and receivers share a clock group,
``pool.calibrate()`` also measures the delay between them, which a radar
needs for its range axis. See :doc:`iq-timing`. To choose the measurements
and their options yourself, see :doc:`calibration-procedures`.

See :doc:`iq-transmission` for a complete :class:`Pool <espargos.pool.Pool>` example, waveform
selection and steering for single and combined arrays.

Apply a calibration to a capture
--------------------------------

The pool keeps every measured calibration in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`, described in
:ref:`calibration-store`. The receiver associates each capture with the
calibration that was active when the first sensor reported the event. A capture carries its sensors
(``capture.sensors``), their hardware states (``capture.states``, a mapping
from :class:`Sensor <espargos.calibration.Sensor>` to ``CalibrationState``)
and that calibration (``capture.calibration``). You can therefore process a
saved capture after retuning the array or measuring another reference. An
event received before calibration remains available as raw data.

Call ``receiver.apply_calibration(capture)`` when you need corrected data.
The result follows the signal you received.

* Native WiFi and WiFi IQ return channel coefficients. Pass a format such
  as ``"ht20"`` for native CSI or ``"spatial"`` for WiFi IQ spatial streams.
* Raw IQ returns complex samples. If you already computed an FFT, pass its
  shifted bins as ``spectrum=values`` to correct the spectrum directly. The
  first three axes are boards, rows and columns and the last is frequency.
* BLE returns aligned full-packet IQ. Call ``.phase()`` on the result for
  relative sensor phase or ``.channel_response()`` for its frequency response.

The receiver uses the calibration recorded with the capture. Pass
``calibration=other`` to use a different ``Calibration``, for example one
loaded from a file. When no applicable reference exists,
``apply_calibration()`` raises :class:`CalibrationError <espargos.calibration.CalibrationError>`. Raw measurements
are still available.

``receiver.reference_id(capture)`` returns the ID of the phase reference
that the correction of this capture uses, or ``None`` without a matching
calibration. Captures with equal IDs can be combined coherently. Use it to
check for a calibration before processing and to keep averages from mixing
references::

   def receive(capture):
       reference = receiver.reference_id(capture)
       if reference is None:
           return
       history.setdefault(reference, []).append(receiver.apply_calibration(capture))

For transmission, the SDK checks the active transmitters when applying a
beam. The command depends on the replay engines' current sample origins.

.. _calibration-validity:

Validity and reuse
------------------

Calibration belongs to a particular radio configuration. Use
:meth:`selection.configure() <espargos.pool.SensorSelection.configure>` so the pool can track
changes. ``configure()`` forgets the corrections that a change invalidates
and keeps the others.

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Change
     - Calibration kept?
   * - Use fewer sensors from a measured group
     - Yes.
   * - Change receive gain or the feed through the pool
     - Yes. BLE expert gain words are the exception.
   * - Switch IQ RX/TX at the same frequency through the pool
     - Yes, if that sensor already has calibration for the other role (RX or TX). The pool updates the timing correction automatically.
   * - Change frequency, IQ sample rate or the number of samples in the repeating TX waveform
     - No. Recalibrate the group whose sensors you want to combine.
   * - Switch between WiFi and IQ, or reboot
     - No. Recalibrate.
   * - Return to an earlier frequency
     - No. The earlier RF phase is not restored.

Use ``pool.calibrations.covers(selection)`` to check whether every sensor of
a selection can be corrected at the moment, for example to show a calibration
indicator. To check that the sensors also share a reference, use
:meth:`selection.require_calibration() <espargos.pool.SensorSelection.require_calibration>`,
see :ref:`calibration-levels`.

Switching between IQ RX and TX restarts sample capture or waveform playback.
The first sample may then occur at a different time. The pool reads that start
time and adjusts the stored delay correction, without measuring the radio
chain again. This cannot create a TX correction from RX calibration, or the
reverse. See :ref:`calibration-range-zero` for keeping the same zero point
on a radar's range axis, and for the one-tick error that a replay restart
can add to a transmitter.

A :class:`CalibrationState <espargos.calibration.CalibrationState>` describes
what a correction is valid for. Three parts decide how two states relate:

* the path: ``mode``, ``frequency_hz``, ``sample_rate_hz`` and mode-specific ``settings``,
* the session: ``boot_id`` and ``epoch``, which identify one lock of the radio,
* the timing: ``sample_origin_ns``, for IQ only.

A correction applies to a state with the same path and session. With the
same path and boot, a changed epoch and known sample origins, an IQ
correction can be retimed. Any other state is stale. Gain and waveform
amplitude are not part of the state.

The receiver records the applicable states when assembling a capture. When
another client retunes a sensor away and back, the final frequency alone
cannot identify the intervening change. After external changes, call
``pool.calibrations.forget(...)`` for the affected sensors and recalibrate
before collecting new data.

.. _calibration-files:

Save calibrations and correct recordings
----------------------------------------

``pool.calibrations.save(path)`` writes the stored groups and relations with
their standard deviations to a JSON file and
:meth:`Calibration.load(path) <espargos.calibration.Calibration.load>` reads
them back. Diagnostics are not stored::

   from espargos import Calibration

   pool.calibrations.save("session.json")
   calibration = Calibration.load("session.json")

A loaded calibration corrects recorded captures, which carry the states they
were received in. It is not valid for a later session of the same hardware,
because the RF phase is not restored after a relock.

To correct recordings without a pool, each mode has an ``apply_calibration``
function with the signature ``(capture, calibration=None, ...)``. It takes
the same additional arguments as the receiver method. ``calibration``
defaults to the one the capture was received with:

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Captures from
     - Function
   * - ``pool.wifi``
     - ``espargos.wifi.apply_calibration(capture, calibration=None, csi_format="lltf")``
   * - ``pool.wifi_iq``
     - ``espargos.wifi.iq.apply_calibration(capture, calibration=None, csi_format=None)``
   * - ``pool.ble``
     - ``espargos.ble.apply_calibration(capture, calibration=None)``
   * - ``pool.iq_rx``
     - ``espargos.iq.apply_calibration(capture, calibration=None, *, spectrum=None)``

For example, to correct recorded WiFi packets with a saved calibration::

   import espargos.wifi
   from espargos import Calibration

   calibration = Calibration.load("session.json")
   for packet in recorded_packets:
       csi = espargos.wifi.apply_calibration(packet, calibration, "lltf")

Here ``recorded_packets`` are capture objects your program kept from a
subscription. The functions raise ``CalibrationError`` when the calibration
does not cover the capture.

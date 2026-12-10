Calibrating an array
====================

The sensors of an array each add their own phase shift and delay to a
signal. Calibration measures these offsets so that the SDK can remove
them. Without it, phase differences between sensors say nothing about the
direction of a signal. :doc:`calibration-methods` explains the background.
This page shows how to measure a calibration, how to apply it and how long
it stays valid.

Calibrate sensors together before comparing their phases or steering a beam.
For a single board, open the pool, configure the sensors and measure the reference::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6)
       result = pool.calibrate()

The controller generates the reference packets for this measurement. Its
internal reference generator requires transmit authorization, which you
enable in the Settings of the controller's web interface.

For a wired kit, use ``Pool.from_config("config/aperture-kit-8x4.yml")``
so calibration can account for the reference cables.

.. raw:: html

   <span id="calibration-range-zero"></span><span id="tx-rx-delay-and-range-zero"></span>

This page starts with measuring and applying a calibration for WiFi and IQ
and with the changes that require a new measurement. The later sections
cover the choice of measurements, checking what a calibration provides,
sensor subsets and arrays with several clock groups.
:doc:`calibration-objects` describes the result objects and the store that
holds them. For the delay between
transmission and reception, see :doc:`iq-timing`. The reference signal
itself is described in :doc:`reference-radio`.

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
the subscription or join the groups.

We can use a subset of an existing measurement without recalibrating::

   from espargos import Sensor

   subset = result.select(sensors=[Sensor("192.168.1.3", a) for a in [0, 2]])

WiFi receivers sharing a clock and channel can be calibrated together.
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
with the controller's monitor receiver on a single board that is its own
clock master, and by exchanging pilots between the sensors otherwise. Pass a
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
needs for its range axis. See :doc:`iq-timing`.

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
     - No. Recalibrate the group you want to use together.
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
on a radar's range axis.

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

.. _calibration-sensor-selection:

Choose what to calibrate
------------------------

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` is the
one call that measures. Use
:meth:`pool.select(...).calibrate() <espargos.pool.SensorSelection.calibrate>`
for a selection. Both return a :class:`Calibration <espargos.calibration.Calibration>`
with what was measured and store it in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.
Selecting sensors alone changes no settings.

Without arguments, every selected sensor gets the most complete calibration
its setup allows, with default options:

1. Receivers are calibrated among themselves. This covers WiFi CSI, WiFi IQ,
   BLE and raw IQ reception.
2. IQ transmitters are calibrated among themselves.
3. Where calibrated transmitters and receivers share a clock group, the delay
   between them is measured. This step only involves sensors that transmit:
   IQ sensors in ``iq_tx`` mode and WiFi sensors whose schedule is running.
   A setup that only receives therefore stays silent. The step is left out
   where it cannot run.

.. _calibration-procedures:

Calibration procedures
~~~~~~~~~~~~~~~~~~~~~~

Each measurement is a **calibration procedure**, an object that holds the
options of one measurement. Pass procedures to ``calibrate()`` to choose the
measurements and their options yourself. They run in the order given, each on
the selected sensors of the modes it measures::

   from espargos import IQReciprocity, IQTxRxLink, WiFiReference

   pool.calibrate()
   pool.calibrate(WiFiReference(duration=4))
   pool.calibrate(IQReciprocity(validate=False), IQTxRxLink())

All procedures are available from the ``espargos`` package:

.. list-table::
   :header-rows: 1
   :widths: 24 16 60

   * - Procedure
     - Sensors in mode
     - Measurement
   * - :class:`WiFiReference <espargos.wifi.calibration_procedures.WiFiReference>`
     - ``wifi``
     - Receive calibration with packets from the reference radio.
   * - :class:`WiFiIQReference <espargos.wifi.iq.calibration_procedures.WiFiIQReference>`
     - ``wifi_iq``
     - Receive calibration with reference packets, one group per board.
   * - :class:`BLEReference <espargos.ble.calibration_procedures.BLEReference>`
     - ``ble``
     - Receive calibration with reference advertisements, one group per board.
   * - :class:`IQReference <espargos.iq.calibration_procedures.IQReference>`
     - ``iq_rx``
     - Receive calibration with the broadband reference signal.
   * - :class:`IQMonitor <espargos.iq.calibration_procedures.IQMonitor>`
     - ``iq_rx``, ``iq_tx``
     - Transmit calibration at the controller's monitor receiver. Selected
       receivers are calibrated against the reference first.
   * - :class:`IQReciprocity <espargos.iq.calibration_procedures.IQReciprocity>`
     - ``iq_rx``, ``iq_tx``
     - Transmit calibration by exchanging pilots between the sensors.
       Selected receivers are calibrated against the reference first.
   * - :class:`IQTxRxLink <espargos.iq.calibration_procedures.IQTxRxLink>`
     - ``iq_rx``, ``iq_tx``
     - The delay from calibrated transmitters to calibrated receivers over a
       known path. See :doc:`iq-timing`.
   * - :class:`WiFiTxRxLink <espargos.wifi.calibration_procedures.WiFiTxRxLink>`
     - ``wifi``
     - The delay from each sensor's transmitter to the other sensors'
       receivers over a known path. See :doc:`iq-timing`.

Options are keyword arguments of the procedure. Many of them trade speed
against accuracy, and the defaults are tuned for normal use:

.. list-table::
   :header-rows: 1
   :widths: 20 30 50

   * - Procedure
     - Option and default
     - Meaning
   * - ``WiFiReference``
     - ``duration`` (1.0)
     - Capture time per channel in seconds. Two seconds lower the phase noise
       of the result by roughly a fifth and take a second longer.
   * - ``WiFiIQReference``
     - ``timeout`` (10.0)
     - Seconds to wait for reference packets on each board.
   * - ``BLEReference``
     - ``samples`` (8)
     - Reference advertisements required per sensor.
   * -
     - ``timeout`` (8.0)
     - Seconds to wait for them on each board.
   * -
     - ``reference_address`` (``None``)
     - Advertiser address of an external reference generator.
   * - ``IQMonitor``
     - ``timeout`` (10.0)
     - Seconds allowed for each waveform upload and capture wait.
   * - ``IQReciprocity``
     - ``path`` (``"reference"``)
     - Signal path of the pilots: ``"reference"``, ``"antenna_l"`` or
       ``"antenna_r"``.
   * -
     - ``validate`` (``True``)
     - Compare the fit with a second set of captures. This catches transient
       errors and doubles the number of captures.
   * -
     - ``captures`` (8)
     - Captures averaged per pilot group.
   * -
     - ``amplitude`` (``None``)
     - Pilot level between 0 and 1. By default it is lower when all
       transmitters are on one board and higher when the pilots cross
       between boards.
   * -
     - ``share_boards`` (``True``)
     - Let the transmitters of boards without a hub send their pilots in
       one capture, each on its own tones. ``False`` gives every board its
       own capture.
   * -
     - ``timeout`` (10.0)
     - Seconds allowed for each waveform upload and capture wait.
   * - ``IQTxRxLink``, ``WiFiTxRxLink``
     - ``path``, ``known_delays_s``, ``method``
     - The measured path and its known delays, see :doc:`iq-timing`.
   * - ``IQTxRxLink``
     - ``simultaneous`` (8)
     - Transmitters that share a capture, also across boards.
   * -
     - ``captures`` (16)
     - Captures averaged per measurement, an even number.
   * -
     - ``repair`` (``True``)
     - Move the correction of a transmitter that is whole clock ticks off
       the others, see :doc:`iq-timing`.
   * - ``WiFiTxRxLink``
     - ``transmitters`` (``None``)
     - The selected sensors that transmit. By default all of them do.
   * -
     - ``packets`` (8)
     - Packets timed per transmitting sensor.

``IQReference`` has no options. A procedure checks its options when it is
created and raises ``ValueError`` for an invalid value. ``calibrate()`` raises
``TypeError`` for an argument that is not a procedure and ``ValueError`` for
a procedure whose modes match none of the selected sensors. All of this
happens before any hardware changes.
:attr:`pool.calibrating <espargos.pool.Pool.calibrating>` is true while a
measurement is in progress.

A procedure that relates already calibrated sensors, such as
``IQTxRxLink``, can follow the procedure that calibrates them in the same
call. To add a measurement of your own, see :ref:`calibration-own-procedure`.

When a measurement fails after others in the same call succeeded,
``calibrate()`` raises :class:`CalibrationError <espargos.calibration.CalibrationError>`. Its ``partial``
attribute holds the ``Calibration`` that was measured and stored, and
``failed`` lists the selected sensors without a calibration from this call.
The previous corrections of those sensors are gone::

   from espargos import CalibrationError

   try:
       pool.calibrate()
   except CalibrationError as error:
       if error.partial is None:
           raise
       print("Calibrated groups:", len(error.partial.groups))
       print("Not calibrated:", error.failed)

``BLECalibrationError`` and ``IQCalibrationError`` are subclasses of
``CalibrationError``. An error note names the affected clock group.

.. _calibration-levels:

Check what a calibration provides
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Processing needs a certain level of calibration. Receive beamforming needs
receivers with a common reference, transmit beamforming needs the same for
the transmitters, and a radar also needs the delay between the two sides.
:doc:`calibration-methods` names these levels. A selection tells which of
them it reaches at the moment:

.. list-table::
   :header-rows: 1
   :widths: 14 86

   * - Level
     - Meaning for the selected sensors
   * - ``"FR"``
     - The receivers share a phase and delay reference.
   * - ``"FT"``
     - The transmitters share a phase and delay reference.
   * - ``"R"``
     - The relation between the transmit and the receive chain of each
       sensor is known relative to the other sensors.
   * - ``"F-delay"``
     - The delay from every transmitter to every receiver is known.
   * - ``"F"``
     - FR, FT and the delay and phase from every transmitter to every receiver.

:meth:`selection.calibration_provides() <espargos.pool.SensorSelection.calibration_provides>`
returns the reached levels as a frozenset.
:meth:`selection.require_calibration(levels) <espargos.pool.SensorSelection.require_calibration>`
raises :class:`CalibrationError <espargos.calibration.CalibrationError>`
unless all named levels are reached. Join several levels with ``+``::

   pool.calibrate()
   print(sorted(pool.calibration_provides()))
   pool.require_calibration("FR")

A radar with IQ transmitters and receivers asks for more::

   pool.require_calibration("FR+FT+F-delay")

The error names what is missing, for example the sensors without a
correction or the sets of sensors that have separate references. A level that
cannot apply to the selected sensors raises ``ValueError``, such as ``"FT"``
for sensors that only receive. Neither call accesses the hardware.

The selection need not be one that was calibrated together. The answer
follows from all stored measurements that are valid for the sensors' current
states, see :ref:`calibration-joining`. A sensor that switched to another
mode counts with the mode it is in now.

In WiFi mode, a sensor counts as a transmitter once its transmit delay has
been measured. The built-in procedures reach ``"FR"``, ``"FT"`` and
``"F-delay"``. They do not measure ``"R"`` on its own or the phase that
``"F"`` needs.

Sensor subsets and groups
~~~~~~~~~~~~~~~~~~~~~~~~~

BLE and WiFi IQ measure one group per board. A later measurement of the same
sensors replaces their corrections for future packets. Saved packets keep
the calibration they were received with.

**Recalibrate whole IQ groups.** An IQ measurement relocks its sensors, so it
cannot replace part of an existing IQ group. After measuring ``[0, 1, 2]`` as one IQ group:

.. list-table::
   :header-rows: 1
   :widths: 48 52

   * - Operation
     - Result
   * - Use ``[0, 1]`` without recalibrating
     - Allowed. The subset keeps the group's reference.
   * - Recalibrate ``[0, 1, 2]``
     - Replaces the group.
   * - Calibrate ``[0, 1, 2, 3]``
     - Replaces it with a larger group.
   * - Calibrate ``[1, 2]`` or ``[1, 2, 3]``
     - Rejected before hardware changes. Include sensor ``0`` too.
   * - Calibrate a separate set, such as ``[4, 5]``
     - Creates an independent group.

The rule applies separately to RX and TX at each frequency. Native WiFi
groups have no such restriction. A WiFi measurement that overlaps an existing
group in unchanged states is stored next to it and joins it, as described in
:ref:`calibration-joining`. A measurement that covers all sensors of an older
group in unchanged states replaces that group.

WiFi calibration can visit several channels in one call. Within each clock group, selected IQ
sensors need one center frequency and the receivers need one sample rate. TX sensors also need prepared
waveforms of equal replay length and rate. Reciprocity requires at least two
selected transmitters at 80 MSa/s. Below 80 MSa/s, use ``IQMonitor()``
and recalibrate after any replay restart. Timestamps alone do not resolve
the replay start ambiguity.

IQ calibration changes modes and tuning only within the selection. Shared
reference and capture controls briefly interrupt normal reception and pause
transmission on participating boards. These settings are restored afterward.
A signal trigger would fire on the calibration pilots, so boards that use one
capture at fixed intervals for the whole ``calibrate()`` call and get their
trigger back at the end.

.. note::

   IQ subgroups sharing a board need an existing synchronized sample grid at
   80 MSa/s. Establish it by calibrating all participating IQ sensors once.
   That measurement also creates a group, which must be recalibrated in full
   while it is retained. Closing and reopening a pool keeps the hardware grid
   but starts with an empty calibration store. Creating a new grid during
   subgroup calibration is rejected because it would restart other sensors.

.. _calibration-clock-groups:

Calibration within a clock group
--------------------------------

Phase and timing can only be calibrated between sensors that share a clock.
If your pool contains several :ref:`clock groups <pool-clock-groups>`,
``pool.calibrate()`` measures each group independently. The relative phase
and time offsets between groups remain unknown.

A **clock group** describes a physical connection. A **calibration group**
records a measurement of particular sensors at particular settings. One
clock group can have separate measurements for RX and TX, for different
WiFi channels, or for sensor subsets calibrated separately. Sharing a clock
makes a joint measurement possible. The sensors still need a usable
reference signal to measure their relative phase and delay.

The ``Calibration`` returned by ``pool.calibrate()`` is a collection.
In the six-board example in :doc:`clock-groups`, all receivers use the same
WiFi channel, so ``result.groups`` contains three independent calibration
groups. One holds corrections for the 32 sensors in the kit. Each of the
other two holds corrections for the eight sensors on one standalone board.
You can see which boards and sensors each measurement covers::

   result = pool.calibrate()
   for group in result.groups:
       print(group.mode, group.clock_group.hosts, group.sensors)

Each measurement uses its clock group's master as the reference source.
To select the sensors mounted on one panel, use
``pool.apertures["panel"].calibrate()``.

On a fresh pool you can also calibrate just two boards from the kit::

   pair = pool.select(boards=["192.168.1.3", "192.168.1.4"])
   result = pair.calibrate()

If ``192.168.1.5`` is the kit master, it supplies the reference even though its
sensors are outside the selection. Only the 16 selected sensors enter the
result. See :ref:`calibration-sensor-selection` for recalibrating part of an
existing group.

When you select several clock groups, the pool checks their reference roles
before starting any measurement. To handle groups independently, call
``pool.select(boards=group.hosts).calibrate()`` for each group in
``pool.clock_groups``. A lost timing reference invalidates measurements that
depend on it. Calibrations in other clock groups remain usable.

BLE and WiFi IQ measure a separate reference on each board. Two
boards can receive reference packets from the same clock master and still
have independent packet calibrations. Their packet receivers establish
relative sensor phase *within* each board. For details see
:doc:`wifi-iq-reception` and :doc:`ble-reception`.

For example, with sensors 0 and 1 already in WiFi mode and 2, 3 and 6
in BLE mode, you can measure just those receivers::

   selected = pool.select(sensors=[0, 1, 2, 3, 6])
   result = selected.calibrate()

The WiFi measurement and BLE packet reference appear separately in ``result.groups``. The other
sensors keep their roles. A board's reference routing and capture settings
can change briefly during acquisition.

.. _calibration-joining:

Combine separate measurements
-----------------------------

The store keeps measurements, and corrections are solved from them when they
are needed. There are two kinds of measurement. A **group** holds sensors
measured against one common reference. A **relation** holds a measured
relation between particular sensors, such as the delay from a transmitter to
a receiver. Each measurement gives delays and phases, optionally with a
standard deviation and, for a delay that is only known modulo a period, that
period.

Every sensor has a receive chain and a transmit chain, and each chain adds a
delay and a phase. Each measurement is a linear equation in these values. The
pool solves all equations that are valid for the sensors' current hardware
states by weighted least squares. A more precise measurement counts more. The
solver only works with delays and phases and knows nothing about WiFi or IQ.

Measurements of different selections therefore combine when they share a
sensor in the same hardware state. No additional call is needed: measure a
set of sensors that overlaps both groups, and a consumer that asks for
sensors of both receives one coherent correction.

For example, on a single-board pool with WiFi reference generation
enabled, calibrate the two halves separately and then measure one sensor of
each half together::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=5, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).calibrate()
       pool.select(sensors=[4, 5, 6, 7]).calibrate()
       pool.select(sensors=[3, 4]).calibrate()
       pool.require_calibration("FR")

       def receive(packet):
           csi = pool.wifi.apply_calibration(packet, "lltf")
           print(csi.shape, pool.wifi.reference_id(packet))

       pool.wifi.measurements.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf)
       for _ in range(100):
           pool.run()

After the first two measurements, ``pool.require_calibration("FR")`` would
raise and name the two halves. The third measurement connects them. Sharing
several sensors instead of one averages their measurement noise.

All three groups stay in ``pool.calibrations``. The receivers resolve them
when correcting a capture. To inspect the result yourself, call
:meth:`Calibration.resolve() <espargos.calibration.Calibration.resolve>` with the states
of the sensors you want to use, for example ``capture.states.values()``::

   group = pool.calibrations.resolve(packet.states.values())
   print(group.reference_id, group.sources, group.residual)

``resolve()`` returns one ``CalibrationGroup`` covering these states.

* The result is expressed in the reference of the oldest connected group and
  keeps that group's ``reference_id``.
* When several measurements were combined, ``method`` is ``"joined"``,
  ``sources`` lists the reference IDs of the connected groups, and ``residual``
  reports the largest deviation of a measurement from the solution as
  ``{"phase_rad": ..., "delay_s": ...}``. A large residual means that the
  measurements disagree, for example because the shared sensors changed
  between them.
* Measurements can chain: A connects to B through one sensor and B to C
  through another.
* A missing or stale state raises ``KeyError``. Sensors without a common
  reference raise ``ValueError``.

:meth:`Calibration.partition() <espargos.calibration.Calibration.partition>`
returns one resolved group per independent reference and leaves out states
without a current correction. Use it to process each coherent set separately.

Connecting needs the shared sensor in the same state in both measurements.
That means the same mode, frequency, sample rate, mode-specific settings,
boot and lock of the radio, within one clock group. This holds for native
WiFi, where a measurement does not relock the sensors. An IQ measurement
relocks the sensors it measures, so IQ groups cannot be extended this way.
See :ref:`calibration-sensor-selection`.

The same solution relates the two directions. A chain of measurements can
reach from one receive group over a shared sensor to a second receive group,
and from there over a TX–RX link to a transmit group. ``"F-delay"`` then
holds for the receivers of the first group and those transmitters, although
they were never measured together.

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

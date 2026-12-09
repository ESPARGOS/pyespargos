Calibrating an array
====================

Calibrate sensors together before comparing their phases or steering a beam.
For a single board, open the pool, configure the sensors and measure the reference::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6)
       result = pool.calibrate()

For a wired kit, use ``Pool.from_config("config/aperture-kit-8x4.yml")``
so calibration can account for the reference cables.

.. raw:: html

   <span id="calibration-range-zero"></span><span id="tx-rx-delay-and-range-zero"></span>

For the phase and delay
model behind these measurements, see :doc:`calibration-methods`. For the delay between
transmission and reception, see :doc:`iq-timing`.

Who keeps the calibration?
--------------------------

The pool keeps every calibration in one store,
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`. One call measures
sensors in any mode: :meth:`selection.calibrate() <espargos.pool.SensorSelection.calibrate>`
calibrates each selected sensor in the mode it is in, publishes the result to
the store and returns it. ``pool``, ``pool.select(...)`` and
``pool.apertures[name]`` are all selections.

The store is a :class:`CalibrationStore <espargos.calibration.CalibrationStore>`:

.. list-table::
   :header-rows: 1
   :widths: 34 66

   * - Member
     - Purpose
   * - ``snapshot``
     - The current immutable :class:`Calibration <espargos.calibration.Calibration>`.
   * - ``version``
     - A counter that increases on every change. Use it to key derived data.
   * - ``on_change(callback)``
     - Calls ``callback(store)`` after every change and returns a handle with
       ``close()``. The callback runs on the thread that changed the store.
       Return promptly and do not calibrate from it.
   * - ``covers(selection)``
     - Whether every sensor of a selection has a correction for the state its
       receiver last observed. It performs no hardware I/O and turns false
       when a retune, relock or invalidation is seen. It also accepts
       :class:`CalibrationState <espargos.calibration.CalibrationState>` objects.
   * - ``forget(sensors=None, mode=None)``
     - Drops the corrections of these sensors, or of all sensors, optionally
       for one mode.
   * - ``save(path)``
     - Writes the groups to a JSON file. See :ref:`calibration-files`.

The reading members of ``Calibration``, such as ``groups``, ``resolve()``,
``response()`` and ``select()``, are available directly on the store and act
on the current snapshot.

The receiver associates each capture with the calibration that was active
when the first sensor reported the event. A capture carries its sensors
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
``apply_calibration()`` raises :class:`espargos.CalibrationError`. Raw measurements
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

A selection can leave out sensors that receive other signals or perform
another role. Calibrating two selections independently gives each its own
phase reference. To compare phases across those selections, measure them
together or join their references as described below.

Which sensors does a calibration cover?
---------------------------------------

A :class:`Pool <espargos.pool.Pool>` manages one or more boards. Its store can hold
several calibration groups, such as receivers on different WiFi channels or
separate IQ RX and TX groups.

.. figure:: _static/calibration-coverage.svg
   :alt: Calibration can cover both arrays together, just three sensors, two groups at different frequencies, or separate RX and TX groups.

   Each color marks one group within an example. Matching colors across the
   two arrays mean that those sensors were calibrated together. Gray sensors
   are not covered. The examples are independent of one another.

A :class:`Calibration <espargos.calibration.Calibration>` is an immutable
collection of :class:`CalibrationGroup <espargos.calibration.CalibrationGroup>`
objects, oldest first. A group is one measurement: sensors that share a
phase reference, mode, frequency and sample rate. Any subset of a group keeps
its reference. Each group has a ``reference_id``, the ``method`` that
measured it, its ``measured_at`` time, mode-specific ``details`` and one
:class:`SensorCorrection <espargos.calibration.SensorCorrection>` per sensor.
A correction holds a phase and a delay for one ``CalibrationState``. Use
``correction.response(frequencies_hz)`` or
``group.response(frequencies_hz, sensors)`` to evaluate it at absolute RF
frequencies.

To use several boards as one coherent array, calibrate them together against
a common reference or join their groups through a shared sensor. Storing
unconnected measurements in the same object does not align them.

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

Join separately measured groups
-------------------------------

Two groups that contain the same sensor in the same hardware state are
connected through that sensor. A consumer that asks for sensors of both
groups receives one coherent correction. No additional call is needed:
measure a set of sensors that overlaps both groups, and the store joins them.

For example, on a single-board pool with WiFi reference generation
enabled, calibrate the two halves separately and then measure one sensor of
each half together::

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=5, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).calibrate()
       pool.select(sensors=[4, 5, 6, 7]).calibrate()
       pool.select(sensors=[3, 4]).calibrate()

       def receive(packet):
           csi = pool.wifi.apply_calibration(packet, "lltf")
           print(csi.shape, pool.wifi.reference_id(packet))

       pool.wifi.measurements.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf)
       for _ in range(100):
           pool.run()

All three groups stay in ``pool.calibrations``. The receivers resolve them
when correcting a capture. To inspect the join yourself, call
:meth:`Calibration.resolve() <espargos.calibration.Calibration.resolve>` with the states
of the sensors you want to use, for example ``capture.states.values()``::

   group = pool.calibrations.resolve(packet.states.values())
   print(group.reference_id, group.sources, group.residual)

``resolve()`` returns one ``CalibrationGroup`` covering these states.

* The result is expressed in the reference of the oldest connected group and
  keeps that group's ``reference_id``. The oldest group's corrections are
  unchanged.
* When several measurements were combined, ``method`` is ``"joined"``,
  ``sources`` lists the reference IDs of the combined groups, and ``residual``
  reports the largest disagreement between the measurements at their shared
  sensors as ``{"phase_rad": ..., "delay_s": ...}``. A large residual means
  the shared sensors changed between the measurements.
* Groups can chain: A joins B through one sensor and B joins C through another.
* A missing or stale state raises ``KeyError``. Sensors without a common
  reference raise ``ValueError``.

:meth:`Calibration.partition() <espargos.calibration.Calibration.partition>`
returns one resolved group per independent reference and leaves out states
without a current correction. Use it to process each coherent set separately.

Joining needs the shared sensor in the same state in both groups: the same
mode, frequency, sample rate, mode-specific settings, boot and lock of the
radio, within one clock group. This holds for native WiFi, where a
measurement does not relock the sensors. An IQ measurement relocks the
sensors it measures, so IQ groups cannot be extended this way. See
:ref:`calibration-sensor-selection`. An RX-to-TX delay measurement serves a
different purpose and cannot connect two phase references.

.. _calibration-sensor-selection:

Choose what to calibrate
------------------------

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` calibrates the configured
roles, including WiFi CSI, WiFi IQ, BLE and raw IQ reception, and IQ transmission.
Use :meth:`pool.select(...).calibrate() <espargos.pool.SensorSelection.calibrate>`
for a selection. Both return a :class:`Calibration <espargos.calibration.Calibration>`
and publish it to :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.
Selecting sensors alone changes no settings.

Options are keyword arguments named after the mode they apply to. Each takes
a dictionary::

   pool.calibrate()
   pool.calibrate(wifi={"duration": 4})
   pool.calibrate(iq_tx={"method": "monitor", "path": "reference"})
   pool.calibrate(ble={"samples": 8, "timeout": 8.0, "reference_address": None})
   pool.calibrate(wifi_iq={"timeout": 10})

.. list-table::
   :header-rows: 1
   :widths: 14 30 56

   * - Mode
     - Option and default
     - Meaning
   * - ``wifi``
     - ``duration`` (2)
     - Capture time per channel in seconds.
   * - ``iq_tx``
     - ``method`` (``"reciprocity"``)
     - ``"reciprocity"`` exchanges pilots between sensors. ``"monitor"``
       measures the transmitters at the controller.
   * -
     - ``path`` (``"reference"``)
     - Signal path for reciprocity: ``"reference"``, ``"antenna_l"`` or
       ``"antenna_r"``. Monitor calibration uses ``"reference"``.
   * - ``ble``
     - ``samples`` (8)
     - Reference advertisements required per sensor.
   * -
     - ``timeout`` (8.0)
     - Seconds to wait for them on each board.
   * -
     - ``reference_address`` (``None``)
     - Advertiser address of an external reference generator.
   * - ``wifi_iq``
     - ``timeout`` (10)
     - Seconds to wait for reference packets on each board.

IQ RX has no options. An unknown mode or option name raises ``TypeError``
and an invalid value raises ``ValueError``, both before any hardware changes.
:attr:`pool.calibrating <espargos.pool.Pool.calibrating>` is true while a
measurement is in progress.

When a measurement fails after others in the same call succeeded,
``calibrate()`` raises :class:`espargos.CalibrationError`. Its ``partial``
attribute holds the ``Calibration`` that was measured and published, and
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
selected transmitters at 80 MSa/s. Below 80 MSa/s, use ``iq_tx={"method": "monitor"}``
and recalibrate after any replay restart. Timestamps alone do not resolve
the replay start ambiguity.

IQ calibration changes modes and tuning only within the selection. Shared
reference and capture controls briefly interrupt normal reception and pause
transmission on participating boards. These settings are restored afterward.

.. note::

   IQ subgroups sharing a board need an existing synchronized sample grid at
   80 MSa/s. Establish it by calibrating all participating IQ sensors once.
   That measurement also creates a group, which must be recalibrated in full
   while it is retained. Closing and reopening a pool keeps the hardware grid
   but starts with an empty calibration store. Creating a new grid during
   subgroup calibration is rejected because it would restart other sensors.

WiFi: measure and apply a calibration
-------------------------------------

Enable transmit authorization before using the board’s internal reference generator.

For WiFi, :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` measures each
configured channel without retuning the sensors. ``duration`` is the capture
time per channel, counted from the first complete reference packet. Sensors
receive nothing for a few seconds after a channel change, so a calibration that
follows ``configure(channel=...)`` waits up to ten seconds for reception to
resume. CSI backlogs use the same packet correction as
``receiver.apply_calibration()``. Sensors that resolve to one reference on one
channel also share a timebase, which supports timestamp-based frame
association and WiFi transmit scheduling. Sensors on different channels keep
separate groups.

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.3") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0,
                      csi_acquisition={"acquire_csi_force_lltf": True})
       pool.select(sensors=[0, 1, 2, 3]).configure(channel=1)
       receiver = pool.wifi
       result = pool.calibrate(wifi={"duration": 2})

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

IQ: measure and apply a calibration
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
The pool uses reciprocity by default, but we can select either method::

   result = pool.calibrate(iq_tx={"method": "monitor"})
   # Or exchange pilots between sensors:
   result = pool.calibrate(iq_tx={"method": "reciprocity", "path": "reference"})

With reciprocity, choose ``"path": "antenna_l"`` or ``"antenna_r"`` for OTA
measurements. TX calibration applies the corrections on the sensors, so do
not apply them again to uploaded waveforms. Within each clock group, transmitters need a common
frequency and replay length. On an aperture kit with an amplifying splitter,
use reciprocity. The amplifier only passes the reference in one direction.
Calibrate multi-board transmitters from Python. The web interface supports
TX calibration on standalone arrays.

See :doc:`iq-transmission` for a complete :class:`Pool <espargos.pool.Pool>` example, waveform
selection and steering for single and combined arrays.

.. _calibration-files:

Save calibrations and correct recordings
----------------------------------------

``pool.calibrations.save(path)`` writes the stored groups to a JSON file and
:meth:`Calibration.load(path) <espargos.calibration.Calibration.load>` reads
them back. TX–RX delay records and diagnostics are not stored::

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
     - Can I keep the calibration?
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

Use ``pool.calibrations.covers(selection)`` to check whether a selection can
be corrected at the moment, for example before starting a measurement or to
show a calibration indicator.

Switching between IQ RX and TX restarts sample capture or waveform playback.
The first sample may then occur at a different time. The pool reads that start
time and adjusts the stored delay correction, without measuring the radio
chain again. :meth:`pool.refresh_calibration() <espargos.pool.Pool.refresh_calibration>`
performs this check explicitly. It cannot create a TX correction from RX
calibration, or the reverse. See :ref:`calibration-range-zero` for keeping the same zero point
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

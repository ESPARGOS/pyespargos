Calibrating an array
====================

Calibrate antennas together before comparing their phases or steering a beam.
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

Choose the antennas and measure the reference once. The receiver associates
subsequent captures with the reference that was active when the first sensor
reported the event. You can process a saved capture after retuning the array
or measuring another reference. An event received before calibration remains
available as raw data.

Call ``receiver.apply_calibration(capture)`` when you need corrected data.
The result follows the signal you received.

* Native WiFi and WiFi IQ return channel coefficients. Pass a format such
  as ``"ht20"`` for native CSI or ``"spatial"`` for WiFi IQ spatial streams.
* Raw IQ returns complex samples. If you already computed an FFT, pass its
  shifted bins as ``spectrum=values`` to correct the spectrum directly.
* BLE returns aligned full-packet IQ. Call ``.phase()`` on the result for
  relative antenna phase or ``.channel_response()`` for its frequency response.

The receiver uses the reference captured with the measurement. Pass
``calibration=result`` to select an explicit reference, for example after
aligning two WiFi groups. When no applicable reference exists,
``apply_calibration()`` raises ``espargos.CalibrationError``. Raw measurements
are still available.

For transmission, the SDK checks the active transmitters when applying a
beam. The command depends on the replay engines' current sample origins.

A selection can leave out antennas that receive other signals or perform
another role. Calibrating two selections independently gives each its own
phase reference. To compare phases across those selections, measure them
together or connect their references as described below.

Which antennas does a calibration cover?
----------------------------------------

A :class:`Pool <espargos.pool.Pool>` manages one or more boards. It can hold
several calibration groups, such as receivers on different WiFi channels or
separate IQ RX and TX groups.

.. figure:: _static/calibration-coverage.svg
   :alt: Calibration can cover both arrays together, just three antennas, two groups at different frequencies, or separate RX and TX groups.

   Each color marks one group within an example. Matching colors across the
   two arrays mean that those antennas were calibrated together. Gray antennas
   are not covered. The examples are independent of one another.

A :class:`Calibration <espargos.calibration.Calibration>` contains the references measured for the selected antennas.
Each group shares a phase reference, radio mode and frequency. Any subset of a group keeps its reference.

To use several boards as one coherent array, calibrate them together against
a common reference. Storing independent measurements in the same object does
not align them.

.. _calibration-clock-groups:

Calibration within a clock group
--------------------------------

Phase and timing can only be calibrated between antennas that share a clock.
If your pool contains several :ref:`clock groups <pool-clock-groups>`,
``pool.calibrate()`` measures each group independently. The relative phase
and time offsets between groups remain unknown.

A **clock group** describes a physical connection. A **calibration group**
records a measurement of particular antennas at particular settings. One
clock group can have separate measurements for RX and TX, for different
WiFi channels, or for antenna subsets calibrated separately. Sharing a clock
makes a joint measurement possible. The antennas still need a usable
reference signal to measure their relative phase and delay.

The ``Calibration`` returned by ``pool.calibrate()`` is a collection.
In the six-board example in :doc:`clock-groups`, all receivers use the same
WiFi channel, so ``result.groups`` contains three independent calibration
groups. One holds corrections for the 32 antennas in the kit. Each of the
other two holds corrections for the eight antennas on one standalone board.
You can see which boards and how many antennas each measurement covers::

   result = pool.calibrate()
   for group in result.groups:
       print(group.mode, group.clock_group.hosts, group.sensors)

Each measurement uses its clock group's master as the reference source.
To select the antennas mounted on one panel, use
``pool.apertures["panel"].calibrate()``.
The pool also saves the corrections in ``pool.calibrations``.

On a fresh pool you can also calibrate just two boards from the kit::

   pair = pool.select(boards=["192.168.1.3", "192.168.1.4"])
   result = pair.calibrate()

If ``192.168.1.5`` is the kit master, it supplies the reference even though its
antennas are outside the selection. Only the 16 selected antennas enter the
result. If all 32 kit antennas already share a calibration, use a subset of
that result or recalibrate the whole measured group. See
:ref:`calibration-antenna-selection`.

When you select several clock groups, the pool checks their reference roles
before starting any measurement. If a reference measurement fails, the call raises an error
identifying the affected group and antennas. To handle groups
independently, call ``pool.select(boards=group.boards).calibrate()`` for each
group. A lost timing reference invalidates measurements that depend on it.
Calibrations in other clock groups remain usable.

BLE and WiFi IQ currently measure a separate reference on each board. Two
boards can receive reference packets from the same clock master and still
have independent packet calibrations. Their packet receivers establish
relative antenna phase *within* each board. For details see
:doc:`wifi-iq-reception` and :doc:`ble-reception`.

For example, with sensors 0 and 1 already in WiFi mode and 2, 3 and 6
in BLE mode, you can measure just those receivers::

   selected = pool.select(sensors=[0, 1, 2, 3, 6])
   result = selected.calibrate()

The WiFi measurement and BLE packet reference appear separately in ``result.groups``. The other
sensors keep their roles. A board's reference routing and capture settings
can change briefly during acquisition.

Align two previously calibrated groups
--------------------------------------

Two subarrays can keep their internal phase and delay corrections when you
measure one antenna from each against a common reference. Pick an anchor in
each group that can receive the same broadband reference. A single tone
cannot determine the relative delay. Both groups must use the same radio
path, carrier, sample rate and clock group throughout the measurement.

For example, on a fresh single-board pool with WiFi reference generation
enabled, calibrate the two halves separately and then connect their references::

   from espargos import Sensor, Pool

   host = "192.168.1.2"
   with Pool(host) as pool:
       pool.configure(mode="wifi", channel=5, secondary_channel=0)
       left = pool.select(sensors=[0, 1, 2, 3]).calibrate()
       right = pool.select(sensors=[4, 5, 6, 7]).calibrate()
       reference = pool.wifi.measure_reference(Sensor(host, 0), Sensor(host, 4))
       combined = left.align(right, using=reference)

       def receive(packet):
           csi = pool.wifi.apply_calibration(packet, "lltf", calibration=combined)
           print(csi.shape)

       pool.wifi.measurements.subscribe(receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf)
       for _ in range(100):
           pool.run()

``measure_reference()`` measures the two anchors together. The original
groups stay active in the pool. ``align()`` is an offline operation returning
a new calibration in the anchors’ common reference. Pass that result to the
consumer that needs it. You can also use it as one side of another alignment.
Keep the original calibrations for analyses that use each subarray separately.

The same composition works with measured RX or TX phase-and-delay corrections.
Choose one group on each side with ``select()`` if a calibration contains
several. An RX-to-TX delay measurement serves a different purpose and cannot
connect two RX phase references.

.. _calibration-antenna-selection:

Choose what to calibrate
------------------------

:meth:`pool.calibrate() <espargos.pool.Pool.calibrate>` calibrates the configured
roles, including WiFi CSI, WiFi IQ, BLE and raw IQ reception, and IQ transmission.
Use :meth:`pool.select(...).calibrate() <espargos.pool.SensorSelection.calibrate>`
for a selection. Both return a :class:`Calibration <espargos.calibration.Calibration>`
and save it in :attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.
Selecting sensors alone changes no settings.

BLE and WiFi IQ retain one live packet reference per board and mode. A new
measurement replaces that reference for future packets. Saved packets keep
their original reference.

**Recalibrate whole phase-and-delay groups.** After measuring ``[0, 1, 2]`` as one group:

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

The rule applies separately to RX and TX at each frequency. To combine
separately measured antennas coherently, calibrate their union together
while they share one clock.

WiFi calibration can visit several channels in one call. Within each clock group, selected IQ
sensors need one center frequency and the receivers need one sample rate. TX sensors also need prepared
waveforms of equal replay length and rate. Reciprocity requires at least two
selected transmitters at 80 MSa/s. Below 80 MSa/s, use ``tx_method="monitor"``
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
   but starts without stored Python calibration. Creating a new grid during
   subgroup calibration is rejected because it would restart other sensors.

WiFi: measure and apply a calibration
-------------------------------------

Enable transmit authorization before using the board’s internal reference generator.

For WiFi, :meth:`pool.calibrate() <espargos.pool.Pool.calibrate>` measures each
configured channel without retuning the sensors. ``duration`` is the capture
time per channel. CSI backlogs use the same packet correction as
``receiver.apply_calibration()``. When all sensors are measured together on one
channel, their clock offsets also support timestamp-based frame association
and WiFi transmit scheduling. Subset or multi-channel measurements retain
separate groups.

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.3") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       pool.select(sensors=[0, 1, 2, 3]).configure(channel=1)
       receiver = pool.wifi
       receiver.set_csi_acquisition_config({"acquire_csi_force_lltf": True})
       result = pool.calibrate(duration=2)

       def receive(cluster):
           calibrated = receiver.apply_calibration(cluster, "lltf")
           # Shape: (boards, rows, columns, subcarriers).
           # Missing or unselected antennas contain NaN.
           print(calibrated.shape)

       receiver.measurements.subscribe(
           receive,
           sensors=pool.select(sensors=[0, 1, 2, 3]),
           accept_when=lambda c: c.lltf.valid_count == 4,
       )
       for _ in range(100):
           pool.run(timeout=0.05)

The receiver uses the reference recorded with the packet, including for
callbacks processed after a retune. No HTTP request is needed to correct CSI.
If the reporting antennas span independent references, select one group in
the subscription or pass an explicitly aligned calibration.

We can use a subset of an existing measurement without recalibrating::

   from espargos.calibration import Sensor

   subset = result.select(sensors=[Sensor("192.168.1.3", a) for a in [0, 2]])

WiFi receivers sharing a clock and channel can be calibrated together.
:meth:`Pool.from_config() <espargos.pool.Pool.from_config>` also supplies
the cable lengths used to correct for reference propagation delays.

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

For IQ reception, :meth:`pool.calibrate() <espargos.pool.Pool.calibrate>`
synchronizes the sample grids and measures phase and delay with the broadband
REF source. It chooses the reference receive gain automatically.

Apply the receive corrections to the spectrum after checking that the calibration
matches the capture:

.. code-block:: python

   import numpy as np
   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6,
                      sample_rate_hz=80e6, output="antenna_r")
       receiver = pool.iq_rx
       result = pool.calibrate()

       def receive(cluster):
           spectrum = np.fft.fftshift(np.fft.fft(cluster.iq, axis=-1), axes=-1)
           spectrum = receiver.apply_calibration(cluster, spectrum=spectrum)
           print(spectrum.shape)

       receiver.measurements["interval"].subscribe(receive)
       for _ in range(100):
           pool.run(timeout=0.05)

:attr:`pool.iq_rx.calibration <espargos.iq.rx.receiver.IQReceiver.calibration>` holds
the latest receive model, with NaN outside its selection.
:meth:`cal_correction() <espargos.iq.rx.receiver.IQReceiver.cal_correction>` evaluates
it on an FFT grid. For stored groups or a different sensor order, use
:meth:`Calibration.response() <espargos.calibration.Calibration.response>` instead.

The lower-level :meth:`receiver.calibrate() <espargos.iq.rx.receiver.IQReceiver.calibrate>`
returns a :class:`SensorCalibration <espargos.sensor_calibration.SensorCalibration>`.
Prefer the pool API for selections and mixed RX/TX roles.

IQ tuning accepts 2310–2640 MHz. Near the edges, individual sensors can lose
frequency lock even when the reference signal is strong. If several attempts
fail at the same antenna, try a center frequency closer to the 2.4 GHz WiFi
band. Python does not import calibration from the
web interface. See :doc:`iq-reception` for capture and trigger setup.

For IQ transmission, we first configure sensor modes and source waveforms.
The pool uses reciprocity by default, but we can select either method::

   result = pool.calibrate(tx_method="monitor")
   # Or exchange pilots between sensors:
   result = pool.calibrate(tx_method="reciprocity", path="reference")

With reciprocity, choose ``path="antenna_l"`` or ``"antenna_r"`` for OTA
measurements. TX calibration applies the corrections on the sensors, so do
not apply them again to uploaded waveforms. Within each clock group, transmitters need a common
frequency and replay length. On an aperture kit with an amplifying splitter,
use reciprocity. The amplifier only passes the reference in one direction.
Calibrate multi-board transmitters from Python. The web interface supports
TX calibration on standalone arrays.

See :doc:`iq-transmission` for a complete :class:`Pool <espargos.pool.Pool>` example, waveform
selection and steering for single and combined arrays.

Validity and reuse
------------------

Calibration belongs to a particular radio configuration. Use
:meth:`pool.configure() <espargos.pool.Pool.configure>` so the pool can track
changes.

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Change
     - Can I keep the calibration?
   * - Use fewer antennas from a measured group
     - Yes.
   * - Switch IQ RX/TX at the same frequency through the pool
     - Yes, if that sensor already has calibration for the new role (RX or TX). The pool updates the timing correction automatically.
   * - Change frequency, IQ sample rate or the number of samples in the repeating TX waveform
     - No. Recalibrate the group you want to use together.
   * - Switch between WiFi and IQ, or reboot
     - No. Recalibrate.
   * - Return to an earlier frequency
     - No. The earlier RF phase is not restored.

Switching between IQ RX and TX restarts sample capture or waveform playback.
The first sample may then occur at a different time. The pool reads that start
time and adjusts the stored delay correction, without measuring the radio
chain again. :meth:`pool.refresh_calibration() <espargos.pool.Pool.refresh_calibration>`
performs this check explicitly. It cannot create a TX correction from RX
calibration, or the reverse. See :ref:`calibration-range-zero` for keeping the same zero point
on a radar's range axis.

A :class:`CalibrationState <espargos.calibration.CalibrationState>` is a snapshot
of a sensor's settings. It also identifies the device restart and capture or
playback session, so an old correction does not accidentally match a new
session with the same frequency and sample rate.

The receiver records the applicable states when assembling a capture. When
another client retunes a sensor away and back, the final frequency alone
cannot identify the intervening change. After external changes, invalidate
the WiFi reference and recalibrate before collecting new data.

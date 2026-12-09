WiFi Transmission
===================

.. warning::

   **Authorization to transmit is required.**

   Enable transmit authorization in the controller's Settings only after
   confirming that you are legally permitted to transmit with the selected
   frequency, bandwidth, power and antenna configuration.

ESPARGOS sensors can send WiFi packets on a repeating schedule. Transmission
and CSI reception both operate in the same ``wifi`` sensor mode. There is no
separate WiFi TX mode. Prepare a schedule with
:meth:`selection.configure(schedule={...}) <espargos.pool.SensorSelection.configure>`
and control it with
:meth:`start_transmission() <espargos.pool.SensorSelection.start_transmission>` and
:meth:`stop_transmission() <espargos.pool.SensorSelection.stop_transmission>`.
:attr:`pool.wifi <espargos.pool.Pool.wifi>` delivers the received CSI and transmit reports.

A sensor cannot receive while actively transmitting a packet. Between
transmissions it resumes reception, even while its TX schedule remains
enabled. Other sensors can receive those packets and measure their CSI.
A transmitting sensor does not receive its own packet, so that packet’s CSI
cluster will be missing that sensor’s measurement.

Send periodic packets
-----------------------

This example sends a packet from sensor 0 every 100 ms on channel 6. The
remaining sensors receive only:

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       transmitter = pool.select(sensors=[0])
       transmitter.configure(schedule={"period_s": 0.1, "feed": "antenna_r"})
       transmitter.start_transmission()
       input("Transmitting. Press Enter to stop... ")
       transmitter.stop_transmission()

Set the channel on each transmitting sensor. HT40 needs a secondary channel.
For HE20, set ``secondary_channel=0`` on the transmitter. Other sensors can
receive on a bonded channel at the same time. Legacy and HT20 packets use
the primary channel in either configuration. If you change the width of
an active transmitter, its schedule pauses while the format and channel
width are incompatible and resumes when they match again.

For HE20, the long-guard rates use a 3.2 µs guard and a 4× HE-LTF.
Choose these for radar measurements that need training on every active
subcarrier. The short-guard rates use a 0.8 µs guard and a 2× HE-LTF.

Schedule settings
-----------------

``schedule`` is a mapping. Only the fields you supply change, and only on the
selected sensors:

.. list-table::
   :header-rows: 1
   :widths: 18 82

   * - Field
     - Meaning
   * - ``period_s``
     - Time between packets, in seconds.
   * - ``offset_s``
     - Start time within the period, in the time reference of the WiFi
       calibration. One value, or ``{Sensor: value}`` for different offsets.
       Requires a WiFi calibration of the selected sensors, also to read
       it back. Offsets wrap at the period.
   * - ``mac``
     - Source address of the packets. One address, or ``{Sensor: address}``.
   * - ``power``, ``phy``, ``rate``
     - Transmit power, PHY mode and rate, as values of
       :class:`WiFiTxPower <espargos.wifi.frames.WiFiTxPower>`,
       :class:`WiFiPhyMode <espargos.wifi.frames.WiFiPhyMode>` and
       :class:`WiFiPhyRate <espargos.wifi.frames.WiFiPhyRate>`. These three
       apply to every sensor of the board.
   * - ``feed``
     - RF path used for transmission: ``"antenna_r"``, ``"antenna_l"``,
       ``"reference"`` or ``"isolated"``. It is independent of the receive
       ``feed`` of the sensor.

``selection.configuration()["schedule"]`` returns ``period_s``, ``mac``,
``power``, ``phy``, ``rate`` and ``feed`` of the selected sensors.

Preparing a schedule does not transmit.
:meth:`start_transmission() <espargos.pool.SensorSelection.start_transmission>`
activates the schedules of the selected sensors. It raises ``PermissionError``
without transmit authorization and ``ValueError`` for a sensor without a
schedule period. :meth:`stop_transmission() <espargos.pool.SensorSelection.stop_transmission>`
pauses the selected schedules and leaves reception running. Closing the pool
pauses the schedules that the pool started.

The same two calls start and silence IQ transmitters. A selection can contain
sensors in ``wifi`` and ``iq_tx`` mode. See :doc:`iq-transmission` for custom
IQ waveforms.

Receive while scheduling transmissions
---------------------------------------

We register CSI callbacks on the same :attr:`pool.wifi <espargos.pool.Pool.wifi>` object and process them
with :meth:`pool.run() <espargos.pool.Pool.run>` or :meth:`pool.start_processing() <espargos.pool.Pool.start_processing>`. See :doc:`wifi-reception`
for callbacks, calibration and backlogs.

The transceiver associates received packets with sensor TX reports. This
allows applications to compare receive and transmit timestamps using their
clock calibration. To receive the report together with CSI from all expected receivers::

    pool.wifi.measurements.subscribe(record, accept_when=lambda f: f.has_tx_report and f.expected_sensors_present)

Once the transmit report identifies the transmitting sensor, the completion
check excludes it. The CSI array retains an empty position for that sensor.

Schedules across boards
-------------------------

Each sensor counts schedule time on its own clock. Without ``offset_s``, the
transmissions of different sensors are not aligned. To place them on a common
time grid, calibrate the WiFi sensors first and give offsets in the
calibration's time reference. The pool converts each offset to the sensor's
clock using its measured delay. This requires all sensors on the common
schedule to be in one :doc:`clock group <clock-groups>`.

For example, to send from one sensor of each board in turn, 10 ms apart::

   from espargos import Pool, Sensor

   with Pool(["192.168.1.3", "192.168.1.4"]) as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0)
       pool.calibrate()
       first, second = Sensor("192.168.1.3", 0), Sensor("192.168.1.4", 0)
       transmitters = pool.select(sensors=[first, second])
       transmitters.configure(schedule={
           "period_s": 0.1,
           "offset_s": {first: 0.0, second: 0.01},
           "feed": "antenna_r",
       })
       transmitters.start_transmission()

Sensors in one selection receive the same ``period_s`` and ``feed``. For
different values, configure separate selections. For direct control of one
board's schedule in controller units, use ``board.wifi_tx``.

Transmit reports
----------------

:meth:`board.wifi_tx.subscribe_reports(callback) <espargos.wifi.tx.capability.WiFiTxCapability.subscribe_reports>` supplies decoded
:class:`WiFiTxReportPacket <espargos.wifi.tx.packet.WiFiTxReportPacket>` messages. When received CSI matches a transmission,
:attr:`CSICluster.tx_report <espargos.wifi.native.cluster.CSICluster.tx_report>` contains the report and ``tx_index`` identifies the
transmitting sensor. ``has_tx_report`` indicates whether a report is available.
``is_scheduled_tx`` identifies CSI from scheduled ESPARGOS transmissions, even
if the transmit report has not arrived.

CSI backlogs expose ``tx_timestamp``, ``tx_index``, ``tx_power`` and
``tx_rf_switch_state``. For phase processing that needs the transmit time,
:func:`espargos.wifi.tx.schedule.correct_csi_tx_timestamps() <espargos.wifi.tx.schedule.correct_csi_tx_timestamps>` applies the timestamp correction
using the calibrated sensor clock offsets.

Calibrating an array
====================

Suppose we collect the channel state information (CSI) of a WiFi packet
with all eight sensors of an ESPARGOS board. Even if we feed exactly the
same signal to all eight receivers, we will generally measure eight
different phases. Since we would like to attribute phase differences to
the propagation channel, we first have to measure the contribution of the
receivers themselves. This is what :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>`
does for us. See :doc:`calibration-methods` for the underlying signal model.

Measure and apply a WiFi calibration
------------------------------------

Set the WiFi :ref:`reference policy <reference-policy>` to **Manual** on
each board so that the SDK can control the reference generator. The same
setting exists separately for Bluetooth LE. For a wired kit, use
``Pool.from_config("config/aperture-kit-8x4.yml")`` with the layout of
your installation. The cable delays and any :ref:`installation residual
<installation-residual>` then enter the correction.

Configure the channel before calibrating. In the following example, we
measure the receivers on channel 6 and use the long training field
(L-LTF) of subsequent packets to obtain calibrated CSI.

.. code-block:: python

   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6, secondary_channel=0,
                      csi_acquisition={"acquire_csi_force_lltf": True})
       pool.calibrate()
       pool.require_calibration("FR")

       def receive(packet):
           csi = pool.wifi.apply_calibration(packet, "lltf")
           print(csi.shape)  # Boards, rows, columns, subcarriers

       pool.wifi.measurements.subscribe(
           receive, accept_when=lambda p: p.expected_sensors_present and p.has_lltf
       )
       for _ in range(100):
           pool.run(timeout=0.05)

``calibrate()`` stores the corrections in the pool. We can therefore
discard its return value here. With ``require_calibration("FR")`` we check
that all receivers share a phase and delay reference. This distinction
becomes important when we :doc:`calibrate parts of the array separately
<calibration-groups>`.

Native WiFi supports 20 and 40 MHz channels. If the sensors are tuned to
different channels, the controller sends reference packets on each channel
in turn. The sensors keep their tuning and each channel has its own
reference. See :doc:`calibration-procedures` to select a procedure or
change the measurement duration.

.. figure:: _static/calibration-csi.svg
   :alt: Measured reference CSI phase before and after phase and delay calibration

   Reference CSI phase relative to sensor 0, before and after correction
   for sensor offsets and modeled reference distribution delays.

Measure and apply an IQ calibration
-----------------------------------

For raw IQ data, we also have to align the sample grids of the receivers.
The SDK synchronizes them and uses a broadband reference signal to estimate
the relative phases and delays.

If we need the corrected samples, we can simply call
``receiver.apply_calibration(capture)``. Often, however, the next step
in our processing is an FFT. Since the SDK applies the correction in the
frequency domain anyway, we can save a pair of transforms by passing the
spectrum directly.

.. code-block:: python

   import numpy as np
   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=2437e6,
                      sample_rate_hz=80e6, feed="antenna_r")
       pool.configure(trigger={"mode": "interval", "interval_chunks": 16384,
                               "offset_chunks": 0, "burst_chunks": 4})
       receiver = pool.iq_rx
       pool.calibrate()

       def receive(capture):
           if receiver.reference_id(capture) is None:
               return
           spectrum = np.fft.fftshift(np.fft.fft(capture.iq, axis=-1), axes=-1)
           spectrum = receiver.apply_calibration(capture, spectrum=spectrum)
           print(spectrum.shape)

       receiver.measurements["interval"].subscribe(receive)
       for _ in range(100):
           pool.run(timeout=0.05)

Pass an FFT-shifted spectrum with shape
``(boards, rows, columns, ..., bins)``. The intermediate axes can, for
example, hold several FFT windows from the same capture. For a different
sensor order, see :ref:`calibration-response`.

The broadband reference supports center frequencies from 2310 to 2640 MHz. Near the edges, individual sensors can lose
frequency lock even when the reference signal is strong. If several attempts
fail at the same sensor, try a center frequency closer to the 2.4 GHz WiFi
band. See :doc:`iq-reception` for capture and trigger setup.

To measure how long the RF switches take to isolate and reconnect,
see :doc:`iq-blanking`. This measurement runs only when explicitly requested.

Calibrate IQ transmitters
-------------------------

Prepare the waveforms as described in :doc:`iq-transmission` before
calling ``pool.calibrate()``. Close any TX stream writer and stop steering sweeps first.
The replay length and sample rate determine
the timing of the transmitted signal. The sensors themselves apply the TX
corrections during replay, so upload the original waveforms.

For transmit beamforming, check ``pool.require_calibration("FT")``.
If you also measure propagation delays between transmitters and receivers,
you need an additional measurement to establish :doc:`range zero <iq-timing>`.
The :doc:`procedure overview <calibration-procedures>` explains when the
SDK makes this measurement by default.

Which calibration applies to a capture?
---------------------------------------

Suppose we receive a packet, retune the array and only then process the
packet. The pool's current calibration may already refer to a different
channel. For this reason, the receiver records the calibration in effect
when the first sensor reports the event. ``capture.calibration`` holds
this snapshot and ``capture.states`` maps the reporting sensors to their
hardware states.

``receiver.apply_calibration(capture)`` uses the recorded calibration by
default. Pass ``calibration=other`` to supply a matching calibration
yourself. If no common reference is available, the call raises
:class:`CalibrationError <espargos.calibration.CalibrationError>`.
The raw measurements remain available.

When averaging measurements, use ``receiver.reference_id(capture)`` to
keep different references separate. It returns ``None`` if no matching
reference exists, as in the IQ example above. A common receiver reference
alone cannot compensate for phase drift of an external transmitter.

The same principle applies to WiFi IQ and BLE. For WiFi IQ, select the CSI
format, e.g. ``"spatial"`` for spatial streams. For BLE, the corrected
packet provides ``.phase()`` and ``.channel_response()``.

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
     - Yes, except when changing BLE expert gain words or entering or leaving expert gain mode.
   * - Switch IQ RX/TX at the same frequency through the pool
     - Only if the new role was calibrated and the sample timing can be recovered. See :ref:`iq-delay-reuse`.
   * - Retune, change the IQ capture path, sample rate or TX replay length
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

For native WiFi, setting the channel through ``configure()`` invalidates
the selected sensors' calibration even if you specify the same channel.
Omit the channel arguments when changing only the gain or antenna feed.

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

Save the capture objects separately, including their hardware states.
A loaded calibration can still
correct those recordings after a reboot, even though it no longer applies
to new packets.

For offline processing, pass the calibration as the second argument of
the module function. Omit it to use the snapshot in the capture.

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

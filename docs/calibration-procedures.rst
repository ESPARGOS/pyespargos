Calibration procedures and levels
=================================

Without arguments,
:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` aims for
the highest calibration level that the setup allows. This page shows what it
measures for that, how
to choose the measurements and their options yourself, and how to check
which :term:`calibration levels <Calibration level>` the result reaches.
:doc:`calibration` covers applying a calibration.

What calibrate() measures
-------------------------

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` is the
one call that measures. Use
:meth:`pool.select(...).calibrate() <espargos.pool.SensorSelection.calibrate>`
for a selection. Both return a :class:`Calibration <espargos.calibration.Calibration>`
with what was measured and store it in
:attr:`pool.calibrations <espargos.pool.Pool.calibrations>`.
Selecting sensors alone changes no settings.

Without arguments, the call aims for the highest
:term:`calibration level` that the selected sensors and their modes allow,
with default options:

1. Receivers are calibrated among themselves, which gives ``FR``. This
   covers WiFi CSI, WiFi IQ, BLE and raw IQ reception.
2. IQ transmitters are calibrated among themselves, which gives ``FT``.
   Transmitters on a board without transmit authorization are left out.
3. Where calibrated transmitters and receivers share a clock group, the delay
   between them is measured, which gives ``F-delay``. This step only
   involves sensors that transmit:
   IQ sensors in ``iq_tx`` mode and WiFi sensors whose schedule is running.
   A setup that only receives therefore stays silent. The step is left out
   where it cannot run.

.. _calibration-procedures:

Calibration procedures
----------------------

Each measurement is a **calibration procedure**, an object that holds the
options of one measurement. Pass procedures to ``calibrate()`` to choose the
measurements and their options yourself. They run in the order given, each on
the selected sensors of the modes it measures::

   from espargos import IQReciprocity, IQTxRxLink, WiFiReference

   pool.calibrate()
   pool.calibrate(WiFiReference(duration=4))
   pool.calibrate(IQReciprocity(validate=False), IQTxRxLink())

All procedures are available from the ``espargos`` package. They come in
four kinds of measurement:

.. figure:: _static/calibration-procedures.svg
   :alt: Reference: the controller sends a reference to the receivers. Controller monitor: the transmitters send pilots back to the controller. Reciprocity: the transmitters exchange pilots in both directions. TX–RX link: a transmitter sends to a receiver over a path of known delay.

   The four kinds of calibration measurement, the level each gives and the
   procedures that perform it. Monitor and reciprocity calibrate the selected
   receivers against the reference first.

.. list-table::
   :header-rows: 1
   :widths: 24 16 60

   * - Procedure
     - Sensors in mode
     - Measurement
   * - :class:`WiFiReference <espargos.wifi.calibration_procedures.WiFiReference>`
     - ``wifi``
     - Receive calibration with packets from the :doc:`controller radio <controller-radio>`.
   * - :class:`WiFiIQReference <espargos.wifi.iq.calibration_procedures.WiFiIQReference>`
     - ``wifi_iq``
     - Receive calibration with reference packets.
   * - :class:`BLEReference <espargos.ble.calibration_procedures.BLEReference>`
     - ``ble``
     - Receive calibration with reference advertisements.
   * - :class:`IQReference <espargos.iq.calibration_procedures.IQReference>`
     - ``iq_rx``
     - Receive calibration with the broadband reference signal.
   * - :class:`IQMonitor <espargos.iq.calibration_procedures.IQMonitor>`
     - ``iq_rx``, ``iq_tx``
     - Transmit calibration at the controller's monitor receiver. Includes
       the reference measurement of ``IQReference``.
   * - :class:`IQReciprocity <espargos.iq.calibration_procedures.IQReciprocity>`
     - ``iq_rx``, ``iq_tx``
     - Transmit calibration by exchanging pilots between the sensors.
       Includes the reference measurement of ``IQReference``.
   * - :class:`IQTxRxLink <espargos.iq.calibration_procedures.IQTxRxLink>`
     - ``iq_rx``, ``iq_tx``
     - The delay from calibrated transmitters to calibrated receivers over a
       known path. See :doc:`iq-timing`.
   * - :class:`WiFiTxRxLink <espargos.wifi.calibration_procedures.WiFiTxRxLink>`
     - ``wifi``
     - The delay from each sensor's transmitter to the other sensors'
       receivers over a known path. See :doc:`iq-timing`.

``IQMonitor`` and ``IQReciprocity`` are complete measurements of the
selected IQ sensors. Each first measures all of them against the reference,
as ``IQReference`` does, and then the transmitters. The result is ``FR`` for
the selected receivers and ``FT`` for the transmitters. Passing
``IQReference()`` together with one of them is therefore unnecessary, and a
later ``IQMonitor()`` or ``IQReciprocity()`` replaces an earlier receive
calibration of the same sensors.

Procedure options
~~~~~~~~~~~~~~~~~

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
     - Seconds to wait for reference packets in each clock group.
   * - ``BLEReference``
     - ``samples`` (8)
     - Reference advertisements required per sensor.
   * -
     - ``timeout`` (8.0)
     - Seconds to wait for them in each clock group.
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
   * -
     - ``timeout`` (5.0)
     - Seconds allowed for each waveform upload and capture wait.
   * - ``WiFiTxRxLink``
     - ``transmitters`` (``None``)
     - The selected sensors that transmit. By default all of them do.
   * -
     - ``packets`` (8)
     - Packets timed per transmitting sensor.
   * -
     - ``timeout`` (5.0)
     - Seconds to wait for the packets of one transmitting sensor.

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

Within each clock group, the selected IQ sensors need one center frequency
and the receivers one sample rate. :ref:`calibration-sensor-selection` lists
the further requirements and what an IQ calibration changes on the boards
while it runs.

Failed measurements
~~~~~~~~~~~~~~~~~~~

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
---------------------------------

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

The sensors of the selection need not come from one measurement. The answer
follows from all stored measurements that are valid for the sensors' current
states, see :ref:`calibration-joining`. :doc:`calibration-solver` explains
how a level is decided. A sensor that switched to another
mode counts with the mode it is in now.

In WiFi mode, a sensor counts as a transmitter once its transmit delay has
been measured. The built-in procedures reach ``"FR"``, ``"FT"`` and
``"F-delay"``. They do not measure ``"R"`` on its own or the phase that
``"F"`` needs.

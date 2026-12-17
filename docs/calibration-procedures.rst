Calibration procedures and levels
=================================

A receive array used for direction finding only needs a common receive
reference. If we also transmit and want to measure a propagation delay,
we have to relate the two sides in time. Which measurements we need thus
depends both on the sensor configuration and on what we intend to do
with the data.

What calibrate() measures
-------------------------

:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>` chooses
the default procedures separately for each clock group. Use
``pool.select(...).calibrate()`` to restrict the measurement to a subset.

* **Reception.** The SDK chooses the reference procedure for each selected
  mode. Native WiFi receivers on different channels are measured separately.
* **IQ transmission.** In a single-board pool with its own clock master,
  the SDK uses ``IQMonitor``. Otherwise it uses ``IQReciprocity``. If a
  participating TX board lacks transmit authorization, the default plan
  omits IQ transmit calibration for that clock group. If nothing remains
  to calibrate in the group, the call raises ``ValueError``.
* **TX–RX delay.** With both IQ roles selected, or with at least two WiFi
  sensors and an authorized running WiFi transmit schedule, the SDK also
  considers a link measurement. It skips a default link if its prerequisites
  are missing. Explicitly requesting the link makes this an error.

.. _calibration-procedures:

Calibration procedures
----------------------

Passing procedures replaces the defaults. Each procedure runs in the
order given on the selected sensors whose modes it supports. The following
calls illustrate three alternatives.

.. code-block:: python

   from espargos import IQReciprocity, IQTxRxLink, WiFiReference

   pool.calibrate()  # Defaults for the current configuration

   # Alternatively, for native WiFi receivers
   pool.calibrate(WiFiReference(duration=4))

   # Alternatively, for IQ receivers and at least two IQ transmitters
   pool.calibrate(IQReciprocity(validate=False), IQTxRxLink())

.. figure:: _static/calibration-procedures.svg
   :alt: Reference: the controller sends a reference to the receivers. Controller monitor: the transmitters send pilots back to the controller. Reciprocity: the transmitters exchange pilots in both directions. TX–RX link: a transmitter sends to a receiver over a path of known delay.

   The four kinds of calibration measurement, the level each gives and the
   procedures that perform it. Monitor and reciprocity calibrate the selected
   receivers against the reference first.

**Requires** lists the calibration levels that must already hold when the
procedure starts. An earlier procedure in the same call can provide them.
**Provides** applies to the sensors actually measured. For instance, a
TX-only IQ selection obtains ``FT``, with no receive group.

.. list-table::
   :header-rows: 1
   :widths: 23 16 13 13 35

   * - Procedure
     - Sensor mode
     - Requires
     - Provides
     - Measurement
   * - :class:`WiFiReference <espargos.wifi.calibration_procedures.WiFiReference>`
     - ``wifi``
     - None
     - ``FR``
     - Reference packets from the :doc:`controller radio <controller-radio>`.
   * - :class:`WiFiIQReference <espargos.wifi.iq.calibration_procedures.WiFiIQReference>`
     - ``wifi_iq``
     - None
     - ``FR``
     - WiFi reference packets captured as IQ samples.
   * - :class:`BLEReference <espargos.ble.calibration_procedures.BLEReference>`
     - ``ble``
     - None
     - ``FR``
     - Bluetooth LE reference advertisements.
   * - :class:`IQBlanking <espargos.iq.calibration_procedures.IQBlanking>`
     - ``iq_rx``
     - None
     - Switch timing
     - :doc:`RF blanking <iq-blanking>` delays for reception and transmission.
   * - :class:`IQReference <espargos.iq.calibration_procedures.IQReference>`
     - ``iq_rx``
     - None
     - ``FR``
     - Broadband reference signal.
   * - :class:`IQMonitor <espargos.iq.calibration_procedures.IQMonitor>`
     - ``iq_rx``, ``iq_tx``
     - None
     - ``FR`` + ``FT``
     - Pilots sent back to the controller's monitor receiver.
   * - :class:`IQReciprocity <espargos.iq.calibration_procedures.IQReciprocity>`
     - ``iq_rx``, ``iq_tx``
     - None
     - ``FR`` + ``FT``
     - Pilots exchanged between sensors in both directions.
   * - :class:`IQTxRxLink <espargos.iq.calibration_procedures.IQTxRxLink>`
     - ``iq_rx``, ``iq_tx``
     - ``FR`` + ``FT``
     - ``F-delay``
     - Pilot travel times between calibrated transmitters and receivers.
   * - :class:`WiFiTxRxLink <espargos.wifi.calibration_procedures.WiFiTxRxLink>`
     - ``wifi``
     - ``FR``
     - ``F-delay``
     - Packet travel times from each transmitter to the other receivers.

.. _calibration-tx-choice:

Choosing a transmit calibration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Both ``IQMonitor`` and ``IQReciprocity`` first measure the selected
receivers against the reference, as ``IQReference`` does. This replaces
any previous receive calibration of those sensors, so you can omit a
separate ``IQReference()`` call.

* **Controller monitor.** Each transmitter sends a pilot back through REF.
  The controller uses the same receiver for every pilot. Once the modeled
  REF delays are removed, the controller's own response cancels when
  comparing transmitters. This requires a bidirectional REF path.
* **Reciprocal sensor links.** At least two transmitters exchange pilots
  over the air or through the REF ports. If the coupling is reciprocal and
  remains stable during the exchange, it contributes the same phase and
  delay in both directions. Taking the difference cancels this contribution.
  The receive calibration then lets the SDK recover the relative transmit
  phases and delays.

On an aperture kit with a unidirectional amplifier-splitter, use
``IQReciprocity``. The splitter prevents pilots from reaching the
controller in the reverse direction.

Reciprocity requires at least two transmitters at 80 MSa/s. At lower
replay rates, use ``IQMonitor`` where a return path exists and recalibrate
after a replay restart. See :doc:`iq-timing` for the separate question
of how to relate the transmit and receive references in time.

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
     - Capture time in seconds per channel, starting with the first complete
       reference packet. After a retune, the SDK waits up to ten seconds
       for reception to resume.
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
     - Extra time in seconds to wait for the scheduled packets.

``IQReference`` has no options. A procedure checks its options when it is
created and raises ``ValueError`` for an invalid value. ``calibrate()`` raises
``TypeError`` for an argument that is not a procedure and ``ValueError`` for
a procedure whose modes match none of the selected sensors. All of this
happens before any hardware changes.
:attr:`pool.calibrating <espargos.pool.Pool.calibrating>` is true while a
measurement is in progress.

See :ref:`calibration-sensor-selection` for restrictions on IQ subsets
and :ref:`calibration-own-procedure` to implement a new measurement.

Failed measurements
~~~~~~~~~~~~~~~~~~~

If a later step fails after a group has been measured,
``calibrate()`` raises :class:`CalibrationError <espargos.calibration.CalibrationError>`. Its ``partial``
attribute holds the ``Calibration`` that was measured and stored, and
``failed`` lists the selected sensors without a calibration from this call.
A link can fail even when both sides were calibrated successfully. In this case ``failed`` can be empty. Check the
level needed for processing before continuing.

.. code-block:: python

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

The table above describes individual measurements. For processing, we
are usually interested in what **all** current measurements establish for
a particular selection. See :doc:`calibration-methods` for the definitions.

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

These checks use the last observed states of the selected sensors.
Measurements can contribute even when recorded in separate calls, as
shown in :ref:`calibration-joining`.

A WiFi link adds a TX delay for each measured transmitter. This can
establish ``F-delay`` without ``FT``, since the WiFi procedure does not
measure relative transmit phases. Likewise, ``FR`` and ``FT`` on disjoint
sets do not establish ``R`` for each sensor. The solver needs information
about both directions of each sensor to check reciprocity. See
:doc:`calibration-solver` for the equations.

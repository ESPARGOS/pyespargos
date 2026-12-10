Concepts and glossary
=====================

This page introduces the parts of an ESPARGOS system and the objects that
represent them in Python. The other pages use these terms without
explaining them again.

The hardware
------------

An ESPARGOS One board carries eight antennas in two rows of four, 60 mm
apart. Behind each antenna sits a radio that we call a **sensor**. The
sensors have the hardware indices 0–7.

Each antenna has two feeds with slanted linear polarizations of +45° and
−45°. A sensor listens on one of them at a time. The ``feed`` setting
selects ``"antenna_r"`` or ``"antenna_l"``. It can also connect the sensor
to the board's reference network (``"reference"``) or to nothing
(``"isolated"``). See the `antenna datasheet
<https://espargos.net/espargos-one/espargos-one-antenna-datasheet.pdf>`_
for the electrical details of the antenna and its feeds.

The **controller** is the ninth radio on the board. It connects the
sensors to your computer over Ethernet or USB and serves the web
interface. It also generates the **reference**, a signal that reaches all
sensors over paths of known length. Calibration measures how each sensor
receives this reference.

The sensors of one board share a clock, so their measurements can be
compared in phase. Several boards can share a clock too, see
:doc:`combined-arrays`.

Pool, selection and mode
------------------------

A :class:`Pool <espargos.pool.Pool>` holds the connections to one or more
boards. You write settings, calibrate and transmit through the pool or
through a **selection**, a subset of its sensors::

   pool.configure(mode="wifi", channel=6)           # all sensors
   half = pool.select(sensors=[0, 1, 2, 3])         # a selection
   half.configure(feed="antenna_l")

Every sensor is in one **mode** at a time: ``wifi``, ``wifi_iq``, ``ble``,
``iq_rx`` or ``iq_tx``. The mode decides what the sensor measures or
transmits and which settings it accepts. :doc:`modes` lists them.

Measurements
------------

Each mode that receives has a **receiver** on the pool: ``pool.wifi``,
``pool.wifi_iq``, ``pool.ble`` and ``pool.iq_rx``. The sensors report
independently. The receiver collects the reports that belong to the same
event, for example one WiFi packet, into a **cluster**. A cluster stores
its values in arrays that start with the axes boards, rows and columns,
so one board gives ``(1, 2, 4, ...)``. Sensors that did not report leave
gaps.

You receive clusters through a callback, or you let a **backlog** keep
the most recent ones in a ring buffer. See :doc:`receiving-measurements`.

Calibration
-----------

Each sensor adds its own phase shift and delay to what it measures.
:meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>`
measures them against the reference and stores the result in
``pool.calibrations``. ``receiver.apply_calibration(cluster)`` then
returns corrected values. A calibration is valid for the frequency and
mode it was measured in. See :doc:`calibration`.

Several boards
--------------

Boards that share a clock form a **clock group**. Only sensors within one
clock group can be calibrated against each other. A layout file describes
which boards belong together, how they are wired and where they are
mounted. It can name an **aperture**, a set of boards mounted as one
panel. See :doc:`clock-groups` and :doc:`array-layouts`.

Glossary
--------

.. glossary::
   :sorted:

   Aperture
      A named set of boards mounted as one panel, defined in the layout
      file. ``pool.apertures[name]`` is a selection of its sensors.

   Backlog
      A ring buffer that keeps values from the most recent clusters of a
      receiver, for example the CSI of the last 100 packets.

   Board
      One ESPARGOS One array with eight sensors and a controller,
      represented by :class:`Board <espargos.board.Board>`.

   Calibration
      The measured phase and delay corrections of a set of sensors. The
      pool keeps them in ``pool.calibrations``.

   Calibration group
      The sensors that one measurement against a common reference covered.
      They share a phase reference and can be compared with each other.
      See :doc:`calibration-groups`.

   Calibration level
      What a calibration tells about a set of sensors: ``FR`` (receivers
      aligned), ``FT`` (transmitters aligned), ``R``, ``F-delay`` and ``F``
      (transmitters related to receivers). See :ref:`calibration-levels`.

   Calibration procedure
      One kind of calibration measurement with its options, such as
      ``IQReference()``. Procedures are passed to ``calibrate()``. See
      :doc:`calibration-procedures`.

   Calibration solver
      The part of the SDK that computes corrections and calibration levels
      from all stored measurements. See :doc:`calibration-solver`.

   Calibration state
      What a correction is valid for: the sensor, its mode, frequency and
      sample rate, and the lock of its radio. A retune or reboot gives a
      sensor a new state.

   Calibration store
      ``pool.calibrations``, where the pool keeps every measured group and
      relation.

   Chain
      The receive or the transmit hardware of one sensor. Each chain adds a
      delay and a phase, which calibration measures.

   Clock group
      Boards that share a reference clock. A single board is a clock group
      of its own.

   Clock master
      The board in a clock group whose controller distributes the clock
      and generates the reference.

   Cluster
      The reports of several sensors for the same event, such as one
      packet or one IQ capture. Also called a capture or a measurement.

   Controller
      The radio on a board that connects the sensors to the network and
      generates the reference.

   Controller radio
      The radio on the controller that is connected to the reference
      network. It sends the reference and, as monitor, receives what the
      sensors transmit there. See :doc:`controller-radio`.

   Correction
      The phase and delay that remove the offset of one sensor's chain,
      valid for one calibration state.

   CSI
      Channel state information. One complex coefficient per subcarrier
      that describes how a WiFi packet arrived at a sensor.

   Feed
      The RF path of a sensor: one of the two antenna feeds, the reference
      network or no connection.

   IQ samples
      Complex baseband samples of the received or transmitted waveform.

   Mode
      What a sensor currently does: ``wifi``, ``wifi_iq``, ``ble``,
      ``iq_rx`` or ``iq_tx``.

   Monitor
      The controller radio while it receives on the reference path. The
      ``IQMonitor`` procedure calibrates IQ transmitters with it.

   Pool
      The object that owns the connections to one or more boards,
      :class:`Pool <espargos.pool.Pool>`.

   Range zero
      The point on a radar's range axis that corresponds to the antennas.
      It needs the delay between transmitters and receivers, which a TX–RX
      link measures. See :doc:`iq-timing`.

   Receiver
      The part of the pool that collects the reports of one mode into
      clusters, such as ``pool.wifi``.

   Reference
      The signal that the controller sends to all sensors over the
      reference network. Calibration compares how the sensors receive it.

   Relation
      A stored measurement between particular sensors, such as the delay
      from a transmitter to a receiver. See :ref:`calibration-relations`.

   Selection
      A subset of the pool's sensors with the same methods as the pool.
      ``pool.select(...)`` returns one.

   Sensor
      One antenna with its radio. A board has eight, with indices 0–7.

   Transmit authorization
      A setting in the controller's web interface that permits the board
      to transmit.

   TX–RX link
      A measurement in which a transmitter sends to a receiver over a path
      of known delay. It relates the transmitters to the receivers in
      delay, which is calibration level ``F-delay``.

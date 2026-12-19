API Reference
=============

Start with :class:`~espargos.pool.Pool` to configure arrays and access their
receivers. For WiFi, ``pool.wifi`` reads native CSI and ``pool.wifi_iq``
estimates channels from captured samples. Both can feed a
:class:`~espargos.wifi.backlog.CSIBacklog`. The ``espargos.iq`` package
handles raw sample reception and transmission independently of either
WiFi mode.

Array and pool
--------------

espargos.board
~~~~~~~~~~~~~~

.. automodule:: espargos.board
   :members:
   :undoc-members:
   :show-inheritance:

espargos.clock_group
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.clock_group
   :members:

espargos.pool
~~~~~~~~~~~~~

.. automodule:: espargos.pool
   :members:
   :inherited-members:
   :undoc-members:
   :show-inheritance:

.. currentmodule:: espargos.pool

.. autoclass:: Aperture
   :members:

.. py:attribute:: Pool.clock_groups
   :type: tuple[espargos.clock_group.ClockGroup, ...]

   The measurement boards grouped by clock source. See :ref:`pool-clock-groups`.

espargos.sensor_calibration
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.sensor_calibration
   :members:
   :undoc-members:
   :show-inheritance:

espargos.constants
~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.constants
   :members:
   :undoc-members:
   :show-inheritance:

espargos.revisions
~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.revisions
   :members:
   :undoc-members:
   :show-inheritance:

espargos.array_geometry
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.array_geometry
   :members:
   :undoc-members:
   :show-inheritance:

Logging
~~~~~~~

.. automodule:: espargos
   :members: Logger, ColorFormatter
   :undoc-members:
   :show-inheritance:

espargos.calibration
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.calibration
   :members:
   :undoc-members:
   :show-inheritance:

espargos.reference
~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.reference
   :members:

espargos.steering
~~~~~~~~~~~~~~~~~

.. automodule:: espargos.steering
   :members:
   :undoc-members:
   :show-inheritance:

espargos.configuration
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.configuration
   :members:

espargos.modes
~~~~~~~~~~~~~~

.. automodule:: espargos.modes
   :members:

Measurement delivery
--------------------

espargos.delivery.assembler
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.delivery.assembler
   :members: ClusterAssembler
   :undoc-members:

espargos.delivery.cluster
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.delivery.cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.delivery.backlog
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.delivery.backlog
   :members:
   :undoc-members:
   :show-inheritance:

espargos.delivery.subscriptions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.delivery.subscriptions
   :members: ClusterSource, Subscription

espargos.delivery.buffer
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.delivery.buffer
   :members:

WiFi
----

espargos.wifi
~~~~~~~~~~~~~

.. automodule:: espargos.wifi
   :members: apply_calibration

espargos.wifi.native.control
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.native.control
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.tx.control
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.tx.control
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.transceiver
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.transceiver
   :members:
   :undoc-members:
   :show-inheritance:
   :exclude-members: CalibrationError

espargos.wifi.backlog
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.backlog
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.calibration_procedures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.calibration_procedures
   :members:
   :show-inheritance:

espargos.wifi.native.calibration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.native.calibration
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.native.cluster
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.native.cluster
   :members: CSICluster, LLTFMeasurement
   :undoc-members:
   :show-inheritance:

espargos.wifi.native.packet
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.native.packet
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.native.compression
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.native.compression
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.tx.packet
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.tx.packet
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.association
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.association
   :members: FrameSignature, FrameMatch, FrameCandidate
   :undoc-members:

espargos.wifi.frames
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.frames
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.tx.schedule
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.tx.schedule
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.processing
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.processing
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi.iq.control
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.iq.control
   :members:

espargos.wifi.iq.calibration_procedures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.iq.calibration_procedures
   :members:
   :show-inheritance:

espargos.wifi.iq.receiver
~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.iq.receiver
   :members:

espargos.wifi.iq.spatial
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.iq.spatial
   :members: SpatialCSI
   :undoc-members:

espargos.wifi.iq.packet
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.wifi.iq.packet
   :members:

Bluetooth LE
------------

espargos.ble.control
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.control
   :members:
   :show-inheritance:

espargos.ble.packet
~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.packet
   :members:
   :show-inheritance:

espargos.ble.cluster
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.cluster
   :members:
   :show-inheritance:

espargos.ble.backlog
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.backlog
   :members:
   :undoc-members:

espargos.ble
~~~~~~~~~~~~

.. automodule:: espargos.ble
   :members: apply_calibration

espargos.ble.receiver
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.receiver
   :members:
   :show-inheritance:

espargos.ble.iq
~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.iq
   :members: BLEPacketIQ, BLEChannelResponse
   :undoc-members:

espargos.ble.processing
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.processing
   :members:
   :show-inheritance:

espargos.ble.calibration_procedures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.calibration_procedures
   :members:
   :show-inheritance:

espargos.ble.calibration
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.ble.calibration
   :members:
   :show-inheritance:

Raw IQ
------

espargos.iq
~~~~~~~~~~~

.. automodule:: espargos.iq
   :members: apply_calibration

espargos.iq.control
~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.control
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.rx.receiver
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.receiver
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.rx.measurements
~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. autoclass:: espargos.iq.rx.measurements.IQMeasurements
   :members: subscribe

espargos.iq.tx.transmitter
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.tx.transmitter
   :members:
   :undoc-members:
   :show-inheritance:

.. currentmodule:: espargos.iq.tx.transmitter

.. py:attribute:: IQTransmitter.signals
   :type: espargos.iq.tx.signals.TXSignals

   Signal assignments for this transmitter. Add, edit or remove contributions
   to the selected antennas' replay buffers.

espargos.iq.tx.schedule
~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.tx.schedule
   :members: SteeringProgram, SteeringRun, SteeringUpdate
   :undoc-members:

espargos.iq.tx.stream
~~~~~~~~~~~~~~~~~~~~~

.. autoclass:: espargos.iq.tx.stream.IQTxStream
   :members: write, write_packet, start, play, finish, wait, status, close

espargos.iq.tx.sources
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.tx.sources
   :members: Stream, SingleCarrier, GFSK, SSBEncoder, psk31_symbols, ble_le1m_packet, ble_le2m_packet

espargos.iq.rx.packet
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.packet
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.rx.cluster
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.rx.accum_cluster
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.accum_cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.rx.stream
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.stream
   :members: IQStreamCluster, IQStreamPacket

espargos.iq.rx.signal_capture
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.signal_capture
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.rx.backlog
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.rx.backlog
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.calibration.reference
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.calibration.reference
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.calibration.tone
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.calibration.tone
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.calibration_procedures
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.calibration_procedures
   :members:
   :show-inheritance:

espargos.iq.tx.waveforms
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.tx.waveforms
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.tx.signals
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.tx.signals
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq.calibration.reference_monitor
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.iq.calibration.reference_monitor
   :members:
   :undoc-members:
   :show-inheritance:

Direction finding
-----------------

espargos.beamforming
~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.beamforming
   :members: DirectionEstimator, BeamformingHistory, SpatialMeasurement, MeasurementAxes, beamform, DirectionEstimate, fit_polarized_wave, PolarizedWaveFit, reconstruct_feeds, spectrum_peaks

espargos.polarization
~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.polarization
   :members:

Delay estimation
----------------

espargos.delays
~~~~~~~~~~~~~~~

.. automodule:: espargos.delays
   :members:
   :undoc-members:
   :show-inheritance:

Numerical algorithms
--------------------

espargos.algorithms
~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.algorithms

espargos.algorithms.delay_estimation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.algorithms.delay_estimation
   :members:
   :undoc-members:
   :show-inheritance:

espargos.algorithms.beamforming
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.algorithms.beamforming
   :members:
   :undoc-members:
   :show-inheritance:

Hardware protocols
------------------

espargos.hardware.sensor
~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.hardware.sensor
   :members:
   :undoc-members:
   :show-inheritance:

espargos.hardware.uart
~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: espargos.hardware.uart
   :members:
   :undoc-members:
   :show-inheritance:

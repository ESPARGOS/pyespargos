API Reference
=============

*The API is unstable at this early stage of development.*

espargos.board
--------------

.. automodule:: espargos.board
   :members:
   :undoc-members:
   :show-inheritance:

espargos.board_wifi_rx
----------------------

.. automodule:: espargos.board_wifi_rx
   :members:
   :undoc-members:
   :show-inheritance:

espargos.board_wifi_tx
----------------------

.. automodule:: espargos.board_wifi_tx
   :members:
   :undoc-members:
   :show-inheritance:

espargos.clock_group
--------------------

.. automodule:: espargos.clock_group
   :members:

espargos.pool
-------------

.. automodule:: espargos.pool
   :members:
   :inherited-members:
   :undoc-members:
   :show-inheritance:

.. currentmodule:: espargos.pool

.. py:attribute:: Pool.clock_groups
   :type: tuple[espargos.clock_group.ClockGroup, ...]

   The measurement boards grouped by clock source. See :ref:`pool-clock-groups`.

.. py:attribute:: Pool.calibrations
   :type: espargos.calibration.Calibration

   Stored RX and TX calibration groups. Successful measurements update this
   collection. Use :meth:`select() <espargos.calibration.Calibration.select>`
   to obtain corrections for particular antennas.

espargos.wifi_transceiver
-------------------------

.. automodule:: espargos.wifi_transceiver
   :members:
   :undoc-members:
   :show-inheritance:

espargos.csi_backlog
--------------------

.. automodule:: espargos.csi_backlog
   :members:
   :undoc-members:
   :show-inheritance:

espargos.sensor_calibration
---------------------------

.. automodule:: espargos.sensor_calibration
   :members:
   :undoc-members:
   :show-inheritance:

espargos.csi_calibration
------------------------

.. automodule:: espargos.csi_calibration
   :members:
   :undoc-members:
   :show-inheritance:

espargos.sensor_cluster
-----------------------

.. automodule:: espargos.sensor_cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.csi_cluster
--------------------

.. automodule:: espargos.csi_cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.constants
------------------

.. automodule:: espargos.constants
   :members:
   :undoc-members:
   :show-inheritance:

espargos.csi_packet
-------------------

.. automodule:: espargos.csi_packet
   :members:
   :undoc-members:
   :show-inheritance:

espargos.csi_compression
------------------------

.. automodule:: espargos.csi_compression
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi_tx_packet
-----------------------

.. automodule:: espargos.wifi_tx_packet
   :members:
   :undoc-members:
   :show-inheritance:

espargos.sensor
---------------

.. automodule:: espargos.sensor
   :members:
   :undoc-members:
   :show-inheritance:

espargos.sensor_backlog
-----------------------

.. automodule:: espargos.sensor_backlog
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi
-------------

.. automodule:: espargos.wifi
   :members:
   :undoc-members:
   :show-inheritance:

espargos.wifi_tx
----------------

.. automodule:: espargos.wifi_tx
   :members:
   :undoc-members:
   :show-inheritance:

espargos.revisions
------------------

.. automodule:: espargos.revisions
   :members:
   :undoc-members:
   :show-inheritance:

espargos.uart
-------------

.. automodule:: espargos.uart
   :members:
   :undoc-members:
   :show-inheritance:

espargos.csi_processing
-----------------------

.. automodule:: espargos.csi_processing
   :members:
   :undoc-members:
   :show-inheritance:

espargos.algorithms.delay_estimation
------------------------------------

.. automodule:: espargos.algorithms.delay_estimation
   :members:
   :undoc-members:
   :show-inheritance:

espargos.algorithms.beamforming
-------------------------------

.. automodule:: espargos.algorithms.beamforming
   :members:
   :undoc-members:
   :show-inheritance:

espargos.array_geometry
------------------------

.. automodule:: espargos.array_geometry
   :members:
   :undoc-members:
   :show-inheritance:

Common
------

.. automodule:: espargos
   :members:
   :undoc-members:
   :show-inheritance:

espargos.board_iq
-----------------

.. automodule:: espargos.board_iq
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_receiver
--------------------

.. automodule:: espargos.iq_receiver
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_measurements
------------------------

.. autoclass:: espargos.iq_measurements.IQMeasurements
   :members: subscribe

espargos.iq_transmitter
-----------------------

.. automodule:: espargos.iq_transmitter
   :members:
   :undoc-members:
   :show-inheritance:

.. currentmodule:: espargos.iq_transmitter

.. py:attribute:: IQTransmitter.signals
   :type: espargos.tx_signal.TXSignals

   Signal assignments for this transmitter. Add, edit or remove contributions
   to the selected antennas' replay buffers.

espargos.iq_tx_stream
---------------------

.. autoclass:: espargos.iq_tx_stream.IQTxStream
   :members: write, write_packet, start, finish, wait, status, close

espargos.stream_sources
-----------------------

.. automodule:: espargos.stream_sources
   :members: Stream, SingleCarrier, GFSK, SSBEncoder, psk31_symbols, ble_le1m_packet, ble_le2m_packet

espargos.iq_packet
------------------

.. automodule:: espargos.iq_packet
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_cluster
-------------------

.. automodule:: espargos.iq_cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_accum_cluster
-------------------------

.. automodule:: espargos.iq_accum_cluster
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_signal_capture
--------------------------

.. automodule:: espargos.iq_signal_capture
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_backlog
-------------------

.. automodule:: espargos.iq_backlog
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_reference
---------------------

.. automodule:: espargos.iq_reference
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_tone
----------------

.. automodule:: espargos.iq_tone
   :members:
   :undoc-members:
   :show-inheritance:

espargos.iq_tx_rx_delay
-----------------------

.. automodule:: espargos.iq_tx_rx_delay
   :members:
   :show-inheritance:

espargos.calibration
--------------------

.. automodule:: espargos.calibration
   :members:
   :undoc-members:
   :show-inheritance:

espargos.waveforms
------------------

.. automodule:: espargos.waveforms
   :members:
   :undoc-members:
   :show-inheritance:

espargos.steering
-----------------

.. automodule:: espargos.steering
   :members:
   :undoc-members:
   :show-inheritance:

espargos.tx_signal
------------------

.. automodule:: espargos.tx_signal
   :members:
   :undoc-members:
   :show-inheritance:

espargos.reference_monitor
--------------------------

.. automodule:: espargos.reference_monitor
   :members:
   :undoc-members:
   :show-inheritance:

espargos.board_ble
------------------

.. automodule:: espargos.board_ble
   :members:
   :show-inheritance:

espargos.ble_packet
-------------------

.. automodule:: espargos.ble_packet
   :members:
   :show-inheritance:

espargos.ble_cluster
--------------------

.. automodule:: espargos.ble_cluster
   :members:
   :show-inheritance:

espargos.ble_backlog
-----------------------

.. automodule:: espargos.ble_backlog
   :members:
   :undoc-members:

espargos.ble_receiver
---------------------

.. automodule:: espargos.ble_receiver
   :members:
   :show-inheritance:

espargos.ble_processing
-----------------------

.. automodule:: espargos.ble_processing
   :members:
   :show-inheritance:

espargos.ble_calibration
------------------------

.. automodule:: espargos.ble_calibration
   :members:
   :show-inheritance:

espargos.delivery module
------------------------

.. automodule:: espargos.delivery
   :members: ClusterSource, Subscription

espargos.beamforming
--------------------

.. automodule:: espargos.beamforming
   :members: DirectionEstimator, BeamformingHistory, SpatialMeasurement, MeasurementAxes, beamform, DirectionEstimate, fit_polarized_wave, PolarizedWaveFit, reconstruct_feeds, spectrum_peaks

espargos.receiver_buffer
------------------------

.. automodule:: espargos.receiver_buffer
   :members:

espargos.configuration
----------------------

.. automodule:: espargos.configuration
   :members:

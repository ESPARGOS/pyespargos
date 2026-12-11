Migrating from 0.2 to 0.3
=========================

Version 0.3 keeps the pool as the entry point. This page lists the calls
that most programs need to change.

Selecting sensors
-----------------

* ``pool.select(antennas=...)`` is now ``pool.select(sensors=...)``.
* ``pool.iq`` is now ``pool.iq_rx``, and ``pool.tx`` is ``pool.iq_tx``.

See :doc:`pool`.

Changing settings
-----------------

All settings go through ``pool.configure()``:

* ``receiver.apply_config({"trigger": ...})`` is now
  ``pool.configure(trigger=...)``.
* ``receiver.set_csi_acquisition_config(...)`` is now
  ``pool.configure(csi_acquisition=...)``.
* ``pool.wifi.set_tx_config(...)`` is now ``pool.configure(tx_schedule=...)``.

See :doc:`modes`.

Receiving measurements
----------------------

* ``receiver.add_callback(callback)`` is now
  ``receiver.measurements.subscribe(callback)``.
* The ``callback_predicate`` argument is now called ``accept_when``.
* IQ receivers have one source per trigger, for example
  ``pool.iq_rx.measurements["interval"]``.
* A backlog takes the source instead of the receiver:
  ``CSIBacklog(receiver.measurements, ...)``.

See :doc:`receiving-measurements`.

Calibrating
-----------

``pool.calibrate()`` without arguments works as before. Options are now
passed as procedure objects:

* ``pool.calibrate(duration=2)`` is now
  ``pool.calibrate(WiFiReference(duration=2))``.
* ``pool.calibrate(tx_method="monitor")`` is now
  ``pool.calibrate(IQMonitor())``.
* ``pool.calibrate(tx_method="reciprocity")`` is now
  ``pool.calibrate(IQReciprocity())``.

Applying a calibration no longer takes the receiver states:

* WiFi: ``receiver.apply_calibration(cluster, "lltf")``.
* IQ: ``receiver.apply_calibration(capture)``, which replaces
  ``cal_correction()``.

See :doc:`calibration` and :doc:`calibration-procedures`.

Other changes
-------------

* ``pool.configure_monitor(...)`` is now
  ``pool.reference.configure_monitor(...)``. See :doc:`controller-radio`.
* Modules moved into one package per mode. For example,
  ``espargos.waveforms`` is now ``espargos.iq.tx.waveforms``.
* The firmware requirements are unchanged.

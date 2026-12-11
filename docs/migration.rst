Migrating from 0.2 to 0.3
=========================

Version 0.3 keeps the pool as the entry point and changes how you select
sensors, change settings, receive measurements and calibrate. These are the
changes that most programs need:

* **Sensors instead of antennas.** ``pool.select(antennas=...)`` is now
  ``pool.select(sensors=...)``, and ``pool.antennas`` is ``pool.sensors``.
  See :doc:`pool`.
* **Endpoints are named after their mode.** ``pool.iq`` is now
  ``pool.iq_rx`` and ``pool.tx`` is ``pool.iq_tx``. ``pool.wifi``,
  ``pool.wifi_iq`` and ``pool.ble`` keep their names.
* **All settings go through** ``configure()``. Calls such as
  ``receiver.apply_config({"trigger": ...})``,
  ``receiver.set_csi_acquisition_config(...)`` and
  ``pool.wifi.set_tx_config(...)`` become
  ``pool.configure(trigger=...)``, ``pool.configure(csi_acquisition=...)``
  and ``pool.configure(schedule=...)``. ``pool.configuration()`` reads the
  settings back. See :doc:`modes`.
* **Subscriptions replace callbacks.** ``receiver.add_callback(callback,
  callback_predicate=...)`` is now
  ``receiver.measurements.subscribe(callback, accept_when=...)``. IQ
  receivers have one source per trigger, such as
  ``pool.iq_rx.measurements["interval"]``. A backlog takes the source as its
  first argument, as in ``CSIBacklog(receiver.measurements, ...)``. See
  :doc:`receiving-measurements`.
* **Calibration options are procedures.** ``pool.calibrate()`` without
  arguments still measures everything the setup allows. Options move into
  procedure objects: ``pool.calibrate(duration=2)`` becomes
  ``pool.calibrate(WiFiReference(duration=2))`` and
  ``pool.calibrate(tx_method="monitor")`` becomes
  ``pool.calibrate(IQMonitor())``. See :doc:`calibration-procedures`.
* **Applying a calibration needs no states.** Call
  ``receiver.apply_calibration(cluster, "lltf")`` for WiFi and
  ``receiver.apply_calibration(capture)`` or
  ``receiver.apply_calibration(capture, spectrum=spectrum)`` for IQ. The
  capture carries the states it was recorded with. All measured calibrations
  are kept in ``pool.calibrations``. See :doc:`calibration`.
* **The controller radio has its own object.** ``pool.configure_monitor(...)``
  is now ``pool.reference.configure_monitor(...)``, and ``pool.reference``
  also controls the reference signal. See :doc:`controller-radio`.
* **Modules moved into packages per mode.** For example,
  ``espargos.waveforms`` is now ``espargos.iq.tx.waveforms``. Names imported
  directly from ``espargos`` are the stable way to reach most classes.

The controller and sensor firmware requirements are unchanged.

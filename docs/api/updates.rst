Firmware updates
================

To provision one sensor with the bundled firmware, start the flash once::

   curl --json '{"sensor":"T1"}' http://192.168.1.2/api/v6/updates/sensors/flash

A successful start returns HTTP 202. Poll the same resource about once a
second until its state is ``done`` or ``failed``::

   curl http://192.168.1.2/api/v6/updates/sensors/flash

If the connection drops, reconnect and read the status before starting another run.

.. controller-api:: openapi.yaml
   :tag: Firmware updates

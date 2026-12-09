Controller REST API
===================

The controller of an ESPARGOS board runs a small web server. Everything
that *pyespargos* does to a board goes through the HTTP API of that
server: reading the device information, changing radio settings, starting
a calibration and setting up the data streams.

You do not need this API when you work with *pyespargos*. It is documented
here for programs in other languages and for debugging. A plain HTTP
client is enough to try it. For example, this request identifies the array
and returns its API version::

   curl http://192.168.1.2/api/v6/device

This reference describes controller API 6.2. Each operation lists the
request format and the response. Radio settings generally accept partial
updates. For example, to select the right antenna feed on all WiFi receivers
except sensor 3::

   curl --json '{"input":"right","sensors":[{"antid":3,"input":"left"}]}' \
       http://192.168.1.2/api/v6/wifi/rx

Read the same resource to see the resulting settings. Sensor IDs (``antid``) run from
0 to 7 on each board. For operations that complete asynchronously, the
reference explains how to check progress.

:download:`Download the OpenAPI specification <api/openapi.yaml>`.

.. toctree::
   :maxdepth: 1

   api/device
   api/wifi
   api/packet-capture
   api/iq
   api/streaming
   api/updates

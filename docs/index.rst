pyespargos Documentation
========================

`pyespargos <https://github.com/ESPARGOS/pyespargos>`_ is a Python software
development kit (SDK) for ESPARGOS antenna arrays. It includes a client
library and a selection of demo applications built with that library.

The library runs on your computer and communicates with the array's
controller over the network. The controller then talks to the
sensors (= antennas) on the array.
A :class:`Pool <espargos.pool.Pool>` is the main interface for configuring
the sensors and collecting measurements, whether you have one board or
several.

Start with :doc:`get-started` to connect to your array. Read :doc:`pool`
to learn how to configure individual sensors. See :doc:`calibration` for
how to correct for the phase shifts and delays introduced by each sensor.

Table of contents
-----------------

.. toctree::
   :maxdepth: 2

   ESPARGOS Website <https://www.espargos.net>
   get-started
   pool
   modes
   combined-arrays
   calibration
   wifi-reception
   wifi-iq-reception
   wifi-transmission
   ble-reception
   ble-transmission
   iq-reception
   iq-receive-streaming
   iq-transmission
   iq-transmit-streaming
   iq-beam-steering
   iq-radar
   application-framework
   packet-decoders
   control-api
   source/modules

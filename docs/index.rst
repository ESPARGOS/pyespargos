pyespargos Documentation
========================

`pyespargos <https://github.com/ESPARGOS/pyespargos>`_ is a Python software
development kit (SDK) for ESPARGOS antenna arrays. It includes a client
library and a selection of demo applications built with that library.

The library runs on your computer and communicates with the array's
controller over the network. The controller then talks to the
eight sensor radios on the array.
A :class:`Pool <espargos.pool.Pool>` is the main interface for configuring
the sensors and collecting measurements, whether you have one board or
several.

Start with :doc:`get-started` to connect to your array. Read :doc:`pool`
to learn how to configure individual sensors. See :doc:`calibration` for
how to correct for the phase shifts and delays introduced by each sensor.

.. toctree::
   :caption: Getting started
   :maxdepth: 1

   get-started
   pool
   modes

.. toctree::
   :caption: Working with multiple arrays
   :maxdepth: 1

   clock-groups
   array-layouts
   combined-arrays

.. toctree::
   :caption: Calibration
   :maxdepth: 1

   calibration
   calibration-methods
   iq-timing

.. toctree::
   :caption: WiFi
   :maxdepth: 1

   WiFi reception (CSI) <wifi-reception>
   wifi-iq-reception
   wifi-transmission

.. toctree::
   :caption: Bluetooth LE
   :maxdepth: 1

   ble-reception
   ble-transmission

.. toctree::
   :caption: IQ
   :maxdepth: 1

   iq-reception
   iq-receive-streaming
   iq-transmission
   iq-transmit-streaming
   iq-beam-steering
   iq-radar

.. toctree::
   :caption: Developer reference
   :maxdepth: 1

   beamforming
   application-framework
   packet-decoders
   control-api
   source/modules

Visit the `ESPARGOS website <https://espargos.net/>`_ for hardware information.

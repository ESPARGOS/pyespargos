pyespargos documentation
========================

`pyespargos <https://github.com/ESPARGOS/pyespargos>`_ is a Python software
development kit (SDK) for ESPARGOS antenna arrays. It includes a client
library and a selection of demo applications built with that library.

The library runs on your computer and communicates with the array's
controller over the network. The controller then talks to the
eight sensor radios on the array.
A :class:`Pool <espargos.pool.Pool>` is the main interface for configuring
the sensors and collecting measurements, for one board or for several.

Start with :doc:`get-started` to connect to your array and print a first
measurement. :doc:`concepts` introduces the terms that the other pages use.
See :doc:`calibration-methods` for why the sensors need calibration before
their phases can be compared.

.. toctree::
   :caption: Getting started
   :maxdepth: 1

   get-started
   concepts
   pool
   modes
   receiving-measurements

.. toctree::
   :caption: Calibration
   :maxdepth: 1

   calibration-methods
   calibration
   calibration-procedures
   calibration-groups
   iq-timing
   calibration-solver
   calibration-objects
   controller-radio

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
   iq-blanking
   iq-radar

.. toctree::
   :caption: Signal processing
   :maxdepth: 1

   beamforming
   delay-estimation
   packet-decoders

.. toctree::
   :caption: Working with multiple arrays
   :maxdepth: 1

   clock-groups
   array-layouts
   combined-arrays

.. toctree::
   :caption: Developer reference
   :maxdepth: 1

   application-framework
   connections-and-processing
   control-api
   migration
   source/modules

Visit the `ESPARGOS website <https://espargos.net/>`_ for hardware information.

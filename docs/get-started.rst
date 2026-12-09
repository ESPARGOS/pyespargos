Getting started
===============

ESPARGOS One is a 2.4 GHz array with eight antennas. Each antenna has a
radio called a sensor. The controller connects the sensors to your
computer. You can open its IP address in a browser to configure the
array, or connect to the same address from Python with *pyespargos*.

Follow the `installation instructions <https://github.com/ESPARGOS/pyespargos#user-content-installation>`_
for your operating system. Use your controller's address in place of
``192.168.1.2`` in the examples.

Your first measurement
----------------------

This program receives WiFi packets on channel 6 and prints the phase at
each sensor relative to the first one. Calibration uses reference packets
that the controller generates. Open the controller's web interface and
enable transmit authorization in its Settings before you run it:

.. code-block:: python

   import numpy as np
   from espargos import Pool

   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=6,
                      csi_acquisition={"acquire_csi_force_lltf": True})
       pool.calibrate()

       def show_phases(packet):
           # Shape: (boards, rows, columns, subcarriers)
           csi = pool.wifi.apply_calibration(packet, "lltf")
           relative = csi[0] * np.conj(csi[0, 0, 0])
           phases = np.degrees(np.angle(relative.mean(axis=-1)))
           print(np.round(phases).astype(int))

       pool.wifi.measurements.subscribe(
           show_phases,
           accept_when=lambda p: p.expected_sensors_present and p.has_lltf,
       )
       pool.start_processing()
       input("Receiving. Press Enter to stop. ")

Each packet that all eight sensors received prints a 2×4 table of phases
in degrees, one entry per antenna. Move the transmitter and the pattern
changes with its direction. Without a WiFi device on channel 6 nothing is
printed, so choose the channel of a nearby access point.

The program has the four steps that most applications share:

1. A :class:`Pool <espargos.pool.Pool>` connects to one or more boards.
   Start with a pool even for one board.
2. :meth:`pool.configure() <espargos.pool.SensorSelection.configure>` puts
   the sensors into a mode and writes its settings.
3. :meth:`pool.calibrate() <espargos.pool.SensorSelection.calibrate>`
   measures the phase and timing differences between the sensors.
4. A receiver such as :attr:`pool.wifi <espargos.pool.Pool.wifi>` delivers
   each measurement to your callback, and ``apply_calibration()`` corrects it.

:doc:`concepts` explains these terms. :doc:`pool` covers sensor selection
and settings, and :doc:`receiving-measurements` covers callbacks and
buffers.

Receive or transmit
-------------------

* Use :doc:`wifi-reception` to measure how a WiFi signal arrives at each
  sensor. Use :doc:`wifi-iq-reception` to capture the packet waveform at
  each sensor, for example to study an 802.11b preamble.
  :doc:`wifi-transmission` can send packets on a schedule for those measurements.
* Use :doc:`ble-reception` to find nearby Bluetooth LE advertisers or
  compare the phase of their packets across sensors.
* Use :doc:`iq-reception` to capture the waveform itself as a sequence of
  complex I/Q samples. This works with signals that are outside the WiFi
  and Bluetooth packet formats.
* Use :doc:`iq-transmission` to repeat a waveform from sensor memory.
  Use :doc:`iq-transmit-streaming` to send changing samples, symbols or
  packets from your computer while the array transmits.
* Use :doc:`iq-radar` to transmit a known waveform and measure its reflections
  for range, direction and motion.

:doc:`modes` lists the sensor modes behind these pages and their settings.

Calibration and direction finding
---------------------------------

Two sensors can record the same signal with different phase and timing
because of their radio circuits. Calibration measures those differences.
Calibrate before using phase to find a direction or steering a transmit
beam. Start with :doc:`calibration` to choose a method for your setup.
For a complete example that turns calibrated WiFi CSI or raw IQ samples
into a bearing, see :doc:`beamforming`.

Several boards
--------------

To use several boards as a single phase-coherent array, connect them to a
shared clock and load their layout with
:meth:`Pool.from_config() <espargos.pool.Pool.from_config>`.
See :doc:`combined-arrays` for wiring, or :doc:`clock-groups` to use several
independent arrays in the same pool.

Demos
-----

The SDK checkout contains demo applications with a graphical interface in
the ``demos/`` folder. They show live plots of what the array measures and
are a good way to check that your setup works. For example, this demo
plots the CSI of each received WiFi packet::

   python demos/wifi/instantaneous-csi/main.py 192.168.1.2

Other demos to try first are ``demos/iq/signal-analyzer``, which shows the
spectrum of raw IQ captures, and ``demos/iq/transmit-beamforming``, which
steers a transmit beam. The `README <https://github.com/ESPARGOS/pyespargos#readme>`_
lists all demos. :doc:`application-framework` explains how to build your
own on the same framework.

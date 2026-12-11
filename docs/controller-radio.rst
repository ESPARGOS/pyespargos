.. _reference-radio:

The controller radio
====================

Besides its eight sensors, each board has a radio on the controller. It is
connected to the reference network, the same RF path that a sensor uses
when its ``feed`` is ``"reference"``. Calibration uses this radio in two
roles:

* As **reference radio** it transmits the signal that the sensors measure:
  WiFi or BLE packets, a continuous tone or broadband noise. Receive
  calibration relies on it.
* As **monitor** it receives what the sensors transmit on the reference
  path. ``IQMonitor`` uses it to calibrate IQ transmitters.

It is one radio, so it cannot generate a tone or noise and monitor at the
same time. See :ref:`controller-modes` for what it can do in each mode.

``calibrate()`` prepares and restores the radio on its own, so most programs
never touch it. Drive it yourself when you want a known test signal, for
example a tone to check the sensors' frequency response, or when you want
to look at what the transmitters send.

.. _reference-policy:

The reference policy
--------------------

Each board has a saved reference policy for WiFi and one for Bluetooth LE.
It says who switches the controller's reference packets on and off. Always
set it to **Manual**, on every board. You find it in the web interface
under **Settings**, in **WiFi settings** and in **Bluetooth LE settings**,
as **Reference Generation**.

.. figure:: _static/web-reference-policy.png
   :alt: Reference Generation set to Manual in the WiFi settings
   :align: center
   :width: 600

   **Manual** reference generation in the WiFi settings.

* **Manual** leaves the generator to whoever controls the board. During a
  measurement ``calibrate()`` tunes it, switches it on, and afterwards puts
  it back as it was found.
* **Always** and **When a sensor selects Ref** let the controller decide.
  They still work and are deprecated. ``calibrate()`` logs a warning when a
  board uses one of them.
* **Never** keeps the generator off, and ``calibrate()`` raises an error.

Controllers older than API 6.3 have no **Manual** policy. Update their
firmware on the **Update** page of the web interface.

``calibrate()`` never changes the policy. When the policy prevents a
measurement, the error names the board and the setting to change. With
**When a sensor selects Ref**, the generator only runs for the board's own
sensors, so a WiFi calibration of other boards in its clock group fails.

Generate a reference signal
---------------------------

:attr:`pool.reference <espargos.pool.SensorSelection.reference>` is the
:class:`Reference <espargos.reference.Reference>` radio of the pool's clock
group, the controller that distributes the clock and generates the
reference signal. In a pool with several clock groups, use
``selection.reference`` on a selection within one group::

   pool.reference.configure("tone", frequency_hz=2437e6, backoff_db=10)
   print(pool.reference.configuration())
   pool.reference.configure("off")

``configure(signal=None, **settings)`` selects what the controller sends on
the reference path. Sensor settings are not touched, and ``None`` leaves a
setting unchanged.

.. list-table::
   :header-rows: 1
   :widths: 16 30 54

   * - ``signal``
     - Settings
     - Effect
   * - ``"tone"``
     - ``frequency_hz``, ``backoff_db``
     - A continuous tone, attenuated by ``backoff_db``. Above 2515 MHz the
       controller uses its high-band oscillator range, where the frequency
       is approximate.
   * - ``"noise"``
     - ``frequency_hz``, ``backoff_db``
     - Broadband noise around ``frequency_hz``.
   * - ``"packets"``
     - ``mode``, ``channel``, and except for BLE ``secondary_channel``,
       ``power``, ``interval_s``
     - Reference packets of packet mode ``"wifi"``, ``"ble"`` or
       ``"wifi_iq"``. Ends a tone or noise.
   * - ``"off"``
     - none
     - Ends a tone or noise.

Who switches the packets depends on the :ref:`reference policy
<reference-policy>`. With **Manual**, ``"packets"`` switches them on and
``"off"`` leaves the reference path silent. With the other policies the
controller decides when packets are sent, and ``"off"`` lets them resume.

``configuration()`` returns the state under the same names: ``signal``,
``mode``, and the settings that apply. For a high-band tone it reports the
actual ``frequency_hz`` and ``approximate``. ``details`` holds the
controller's own report. ``pool.reference.board`` is the controller board.
Closing the pool ends a tone or noise that it started, and switches off
packets that it switched on.

.. _controller-monitor:

Monitor the reference path
--------------------------

In IQ mode, the controller radio can capture short bursts of IQ samples from
the reference path. It sees what the sensors of its clock group transmit
there, independently of their replay. Start it through the same object::

   monitor = pool.reference.configure_monitor({"enabled": True})
   bursts = monitor.collect(count=3)
   pool.reference.configure_monitor({"enabled": False})

:meth:`collect() <espargos.iq.calibration.reference_monitor.ReferenceMonitor.collect>`
waits for fresh bursts and returns them as complex sample arrays. Closing the
pool stops the monitor.

The sensors' signals only reach the controller when the reference network
passes signals in both directions. A single board does. An Aperture Kit
does not, because its splitter amplifies in one direction only. For the same
reason ``IQMonitor`` works on a single board and ``IQReciprocity`` is the
method for a kit, see :doc:`calibration-methods`.

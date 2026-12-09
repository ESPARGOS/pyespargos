.. _reference-radio:

The reference radio
===================

Besides its eight sensors, each board has a radio on the controller. It
generates the reference signal that calibration measures: WiFi or BLE
packets, a continuous tone or broadband noise. The signal reaches the
sensors over the reference network, and a sensor receives it when its
``feed`` is ``"reference"``.

``calibrate()`` prepares and restores the reference on its own, so most
programs never touch it. Drive it yourself when you want a known test
signal, for example a tone to check the sensors' frequency response.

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
     - ``mode``, ``channel``, and for WiFi ``secondary_channel``, ``power``,
       ``interval_s``
     - Reference packets of packet mode ``"wifi"``, ``"ble"`` or
       ``"wifi_iq"``. Ends a tone or noise.
   * - ``"off"``
     - none
     - Ends a tone or noise and lets reference packets resume.

``configuration()`` returns the state under the same names: ``signal``,
``mode``, and the settings that apply. For a high-band tone it reports the
actual ``frequency_hz`` and ``approximate``. ``details`` holds the
controller's own report. ``pool.reference.board`` is the controller board.
Closing the pool ends a tone or noise that it started.

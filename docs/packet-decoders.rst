Packet decoders
===============

A radio chip normally decodes the packets it receives by itself. In
``wifi`` mode, the ESP32 on each sensor detects a WiFi packet, reads its
header and reports the sender's address together with the CSI. Your
program never sees the waveform and has nothing to decode.

The ``wifi_iq`` and ``ble`` modes work differently. There the sensors
capture the raw IQ samples of a packet and send them to your computer
unprocessed. Finding out where the packet starts, who sent it and whether
it arrived intact then has to happen in software. The packet decoders do
this work. They take the IQ samples of one capture and return the packet's
timing, header fields and address.

The receivers ``pool.wifi_iq`` and ``pool.ble`` call the decoders for you
and deliver the results with each cluster. If a live receiver already
gives you a packet's address or channel estimate, use those fields
directly. Call a decoder yourself when you work with saved IQ captures,
for example to find the start of a WiFi training sequence in a recording.
A decoder operates on one sensor's capture at a time.

``espargos.packet_decoders`` is a Python wrapper around the
`espargos-packet-decoders <https://github.com/ESPARGOS/espargos-packet-decoders>`_
C library. See the library repository for the C API and LGPL license terms.

Decode captured IQ
------------------

Each decoder is a function that takes the samples of one capture. For example, use the WiFi decoder to examine a
packet or locate its training, and the BLE decoder to read an advertisement
on channel 37:

.. code-block:: python

   from espargos.packet_decoders import ble, wifi

   packet = wifi(wifi_samples)
   training = wifi(wifi_samples, stage="training")
   advertisement = ble(
       ble_samples, sample_rate=4_000_000, phy=0, channel=37
   )

Give the decoder ESPARGOS packed IQ words as a NumPy ``uint32`` array or
native-endian bytes. Each word holds signed 10-bit I in bits 0–9 and Q in
bits 10–19. For WiFi, use ``packet.primary.raw`` for a 20 MSa/s signal with the original Q
polarity. The experimental BLE decoder expects raw samples at the ESPARGOS +2 MHz intermediate
frequency. Pass the capture rate, channel and radio setting: ``phy=0`` for
LE 1M at 4, 8 or 16 MSa/s, or ``phy=1`` for LE 2M at 8 or 16 MSa/s. Use
:doc:`ble-reception` for full LE Coded decoding in the Python receiver.

Choose a WiFi stage
~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 32 68

   * - Stage
     - When to use it
   * - Default
     - Decode as much of the packet as the capture supports.
   * - ``training``
     - Locate OFDM training in a raw capture.
   * - ``native_ofdm`` or ``native_dsss``
     - Check training near a sample offset you got from the modem. Give
       that offset as ``training_hint``.
   * - ``extended_header``
     - Validate the extended PHY header without decoding the payload.

Check the result
~~~~~~~~~~~~~~~~

The result is a dictionary of measurements and decoded fields, or ``None``
if qualification failed. Even a CRC-verified result contains only a
prefix of the decoded bytes. A short WiFi capture can contain usable
training without the MAC header. A BLE connection packet can have a
decoded access address with an unverified CRC.

Check ``mac_valid`` for a recovered WiFi transmitter address or
``identity_valid`` for a decoded BLE access address and header.
``crc_checked`` tells you whether the decoder could test the checksum,
and ``crc_valid`` tells you whether it passed.

Building from a checkout
------------------------

Initialize the decoder submodule before installing pyespargos from source.
The native extension needs a C compiler and Python development headers::

   git submodule sync -- external/espargos-packet-decoders
   git submodule update --init --recursive -- external/espargos-packet-decoders
   python -m pip install -e .

Run the installation with the same Python interpreter you use for the demos.
You can check the extension before connecting to an array::

   python -c "from espargos.packet_decoders import wifi"

See :doc:`wifi-iq-reception` and :doc:`ble-reception` for the pool receiver
APIs.

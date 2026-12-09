BLE transmission
================

.. warning::

   **Authorization to transmit is required.**

   Enable transmit authorization in the controller's Settings only after
   confirming that you are legally permitted to transmit with the selected
   frequency, bandwidth, power and antenna configuration.

Bluetooth LE sends its bits by shifting the carrier frequency up or down,
a modulation called Gaussian frequency-shift keying (GFSK). ESPARGOS has
no separate BLE transmit mode. The sensors transmit BLE packets in
``iq_tx`` mode. Your program supplies the bits of each packet, and the
sensors generate the frequency shifts.

Sending a packet takes three steps:

1. Put the transmitting sensors into ``iq_tx`` mode at the frequency of the
   BLE channel, for example 2402 MHz for advertising channel 37.
2. Build the bits with ``ble_le1m_packet()`` or ``ble_le2m_packet()``. The
   helper adds the preamble, access address and CRC and applies the
   channel's whitening sequence.
3. Open a GFSK stream on a beam and write the packet to it.

.. code-block:: python

   from espargos.iq.tx.sources import Stream, GFSK, ble_le1m_packet

   air_packet = ble_le1m_packet(pdu, channel=37)
   beam.waveform = Stream(mode="gfsk", modulation=GFSK.le1m())
   with beam.open_stream() as stream:
       stream.write_packet(air_packet, gap_us=20_000)

:ref:`GFSK packets in IQ transmit streaming <iq-streaming-gfsk>` has the
complete example, including how to prepare the pool and the beam and how to
build the advertisement in ``pdu``. To receive BLE packets, see
:doc:`ble-reception`.

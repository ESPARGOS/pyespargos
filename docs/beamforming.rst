Estimating direction from array measurements
============================================

To find the direction of a WiFi transmitter, start with a packet heard by
several antennas. The receiver supplies its channel estimates and the RF input
each antenna used. The beamformer uses these measurements together with the
antenna positions and orientations in ``pool.geometry``.

Direction from a received WiFi packet
-------------------------------------

Set the address to your array and the channel to one carrying WiFi traffic.
This example scans each complete packet with L-LTF CSI for ten seconds.
It uses one board with the internal calibration reference enabled as
described in :doc:`wifi-reception`.

.. code-block:: python

   from time import monotonic
   from espargos import Beamformer, Pool
   from espargos.csi_processing import get_frequencies_lltf, scale_csi_by_reported_gain

   channel = 5
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="wifi", channel=channel, secondary_channel=0)
       rx = pool.wifi
       rx.set_csi_acquisition_config({"acquire_csi_force_lltf": True})
       calibration = pool.calibrate(duration=2)
       states = rx.get_calibration_states()
       scan = Beamformer(pool.geometry, method="MUSIC")
       frequencies = get_frequencies_lltf(channel)

       def receive(packet):
           csi = rx.apply_calibration(packet, "lltf", calibration=calibration, states=states)
           csi = scale_csi_by_reported_gain(csi, packet.rx_gain, packet.fft_gain)
           # Grid order follows the physical rows and columns of the aperture.
           antennas = pool.geometry.in_grid_order(csi[None])[0]
           feeds = pool.geometry.in_grid_order(packet.rf_switch_state[None])[0]
           result = scan.estimate_packets(antennas.T, feeds=feeds, frequencies_hz=frequencies)
           for u, v in result.directions:
               print(f"Horizontal {u:+.2f}, vertical {v:+.2f}")

       rx.frames.subscribe(receive, predicate=lambda p: p.complete and p.has_lltf and not p.is_calibration)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

Each printed pair gives horizontal and vertical direction cosines in the
array's coordinate system. Both are zero for a source directly in front of
the array. A packet can yield several arrivals or no unique bearing.
To see the power across all candidate directions, use ``result.spectrum``.

Averaging raw IQ bursts
-----------------------

For a continuous transmitter, the array can take short, simultaneous IQ
captures at regular intervals. The example below tunes to 2630 MHz. Set
``frequency`` and the receiver gain for the signal at your site. The example
estimates the strongest direction across the capture bandwidth. If several
signals share the band, select the frequencies of interest before estimating
direction, as the IQ camera does.

.. code-block:: python

   from time import monotonic
   import numpy as np
   from espargos import Beamformer, BeamformingHistory, CovarianceEstimate, Pool

   frequency = 2630e6
   with Pool("192.168.1.2") as pool:
       pool.configure(mode="iq_rx", frequency_hz=frequency, sample_rate_hz=20e6,
                      rx_gain=64, output="antenna_r", capture_path="wifi")
       rx = pool.iq
       rx.apply_config({"trigger": {"mode": "interval", "interval_chunks": 16384, "burst_chunks": 1}})
       pool.calibrate()
       correction = rx.cal_correction(256)
       scan = Beamformer(pool.geometry, method="Bartlett")
       history = BeamformingHistory(size=32)
       u, v = scan.direction_cosines
       visible = u[:, None] ** 2 + v[None, :] ** 2 <= 1

       def receive(burst):
           if not rx.calibration_applies_to(burst):
               return
           # The phase and delay correction is tabulated in FFT-shifted bin order.
           spectrum = np.fft.fftshift(np.fft.fft(burst.iq, axis=-1), axes=-1)
           aligned = np.fft.ifft(np.fft.ifftshift(spectrum * correction, axes=-1), axis=-1)
           samples = pool.geometry.in_grid_order(aligned[None])[0]
           covariance = CovarianceEstimate.from_iq(samples, frequency_hz=frequency,
                                                    coherence=burst.clock_group)
           history.put(int(burst.source_chunk_index.flat[0]), covariance=covariance)
           result = scan.estimate(history, count=8)
           if result.spectrum is not None:
               power = np.where(visible, result.spectrum, -np.inf)
               i, j = np.unravel_index(power.argmax(), power.shape)
               print(f"Strongest direction: ({u[i]:+.2f}, {v[j]:+.2f})")

       rx.chunks.subscribe(receive, predicate=lambda burst: burst.complete)
       deadline = monotonic() + 10
       while monotonic() < deadline:
           pool.run()

A *snapshot* contains the samples from all antennas at the same instant.
The covariance matrix summarizes how their amplitudes and phases relate.
For example, its entry for antennas 2 and 5 averages :math:`x_2 x_5^*`
over the snapshots. This product retains the phase difference even if the
transmitter's phase changes between bursts. Each diagonal entry gives one
antenna's average received power.

The *covariance window* is the set of acquisitions used for one estimate.
Here each burst contains one chunk of 256 snapshots. The history keeps 32
bursts and ``count=8`` selects the latest eight available. Once eight complete
bursts have arrived, each antenna pair contributes 2,048 sample products.

A longer window helps reveal a weak stationary source because independent
receiver noise averages out of the off-diagonal entries. A shorter window
tracks a moving source more closely. Omitting ``count`` uses all retained
acquisitions. To inspect the covariance itself, use ``history.covariance(count=8)``.

Use NaN for missing measurements. Each antenna pair contributes whenever
both antennas supplied a sample. If additional antennas report a packet
later, use the same event ID and a higher ``revision`` in ``history.put``.
For a burst delivered in chunks, ``history.add_chunk(burst_id, chunk_id, estimate)``
counts each chunk once.

Use a separate history for each clock group and calibration, and for each
transmitter you want to locate individually. You can combine power maps
from independently clocked groups after scanning each group. For measurements
with several RF bands, ``scan.estimate(history, band=2)`` selects the third
band and uses its center frequency to compute the steering vectors.

Switched antenna feeds
----------------------

With random feed selection, two antennas can hear the same packet through
different feeds. Their phase difference depends on both arrival direction
and polarization. Passing the packet's actual feed IDs, as in the WiFi
example above, lets MUSIC or MVDR account for this even when the selection
changes on every packet.

For a live camera, reuse the beamformer and pass the current packet window
on each update. CSI then has shape ``(packets, subcarriers, antennas)``
and feeds have shape ``(packets, antennas)``. Late or revised measurements
are included when you pass the updated window. Set ``return_polarization=False``
when you only need the direction spectrum.

The scan fits one polarization per arrival across the supplied subcarriers
within the antenna model's measured range, 2.400 to 2.484 GHz. A measurable
polarization appears in ``result.jones`` as complex horizontal and vertical
components. With every antenna on the same feed and facing the same way,
direction is still measurable, but the two polarization components cannot
be separated. Some sparse feed patterns leave more than one possible
bearing. Inspect ``result.spectrum`` to see the ambiguity.

For a history of individual packet fields, store a
:class:`~espargos.beamforming.ComplexField` with its frequencies and feeds
and call ``scan.estimate(history)`` to scan one band. For a custom antenna
response or scan grid, :class:`~espargos.beamforming.SnapshotBeamformer`
accepts positions, response matrices and direction coordinates directly.
The NumPy functions in :mod:`espargos.algorithms.beamforming` also work
directly on covariance matrices and steering vectors.

BLE and wideband IQ cameras
---------------------------

The BLE camera keeps a history per advertiser. This lets several packets
contribute to a bearing without mixing different transmitters. A calibrated
packet supplies a complex field, its feed IDs, and a covariance from the
packet waveform. The camera passes that history to ``scan.estimate``.
When only phase is available, it uses ``history.covariance(feeds="same")``
to combine antenna pairs that heard the packet on the same feed.

The raw IQ camera also uses :class:`~espargos.beamforming.BeamformingHistory`.
A single wideband capture can contain transmitters in different directions
on different frequencies. The camera therefore accumulates covariance by
frequency band, tests each band for a spatially coherent signal, and combines
the resulting power maps. This preserves a weak signal that becomes visible
only after several bursts and avoids assigning one direction to the whole band.

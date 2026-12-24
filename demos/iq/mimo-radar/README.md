# IQ MIMO radar

This demo turns ESPARGOS One (single array or aperture kit) into a [MIMO Radar](https://www.radartutorial.eu/02.basics/en/rp18.en.html) with orthogonal OFDM waveforms.

A MIMO radar is a special kind of multi-static radar system that creates a larger *virtual* aperture from a smaller physical aperture using multiple transmitters.

In the case of this demo, we have two transmitters in the top left and bottom right corners of the physical array. In the case of a single ESPARGOS One, that looks like this:

|       | **Col 1** | **Col 2** | **Col 3** | **Col 4** |
|-----------|-------|-------|-------|-------|
| **Row 1** |  TX 1 |  RX   |  RX   |  RX   |
| **Row 2** |  RX   |  RX   |  RX   |  TX 2 |

The two transmitters send OFDM waveforms at the same time. They use
alternating subcarriers so each receiver can separate their signals.
Both leave the center frequency unused because receiver DC offsets would
distort that measurement.

The demo chooses the subcarrier phases to limit peaks, including those
between transmit samples. It also shifts the second waveform by a quarter
of a period to reduce peaks when the two signals overlap at the receivers.
The receiver uses the exact transmitted sample sequences to estimate the
channels, so this shift does not change the measured range.

The receivers observe changes in the OFDM subcarrier channel coefficients (due to reflections from moving objects) and visualize those. The MIMO radar principle provides a higher angular resolution that we could otherwise achieve with just the physical aperture.

To use this demo, enable transmit authorization in each controller's web interface, then run:

```sh
./demos/iq/mimo-radar/main.py -s 192.168.1.2
# Or use a combined array:
./demos/iq/mimo-radar/main.py -c config/aperture-kit-8x4.yml
```

The demo calibrates at startup and mutes transmission when closed.

The sensors average the repetitions of the pilot in consecutive windows of
5.7 ms and deliver one averaged capture per window. At the default 80 MSa/s
a window spans 1792 chunks of 256 samples. Averaging over the whole window
keeps the noise floor low, so weak echoes stand out. The Doppler calculation
uses the spacing of the windows. Every accepted window contains the same
repetitions from every receiving antenna. The drawer shows the share of the
samples that the sensors could average as input coverage.

All settings are available in the window. Use `-o` to choose them at startup, and
`--help` to list their names and defaults:

```sh
./demos/iq/mimo-radar/main.py -s 192.168.1.2 \
  -o transmitter.frequency_hz=2412000000 -o processing.integration_time=0.2
```

Changing frequency, sample rate, or calibration method recalibrates the array.
Integration time, TX amplitude, RX gain, and antenna feeds update without
recalibration. With automatic **Gain**, the demo sets the receive gain so
that the transmitters' direct signal just fills the converter range, which
gives the lowest noise floor. It adjusts the gain again when the TX amplitude
or a feed changes. Switch it off to set the gain yourself. The status line
shows the gain in use and the remaining headroom. Shorter integration times follow faster motion. Lower sample
rates extend the range at the cost of range resolution.

See [IQ Radar](../../../docs/iq-radar.rst) for background and API documentation,
and [mimo_processing.py](mimo_processing.py) for processing code. After editing
shaders, run `./demos/iq/radar/compile_shader.sh`.

Set **Longest distance** in the right drawer to search farther away. Both plots
and the range processing grid update without recalibration. **Automatic** keeps the
sample-rate-dependent default. The requested limit is capped below the pilot's
unambiguous range (about 240 m at 80 MSa/s or 959 m at 20 MSa/s). Lowering the
sample rate can extend this limit. The drawer shows the effective range.
The grid has 121 points, so a wider view has coarser range sampling.

For example, to show simulated targets out to 900 m:

```sh
./demos/iq/mimo-radar/main.py -s 172.16.0.241 \
  -o receiver.sample_rate_hz=20000000 -o processing.range_maximum=900
```

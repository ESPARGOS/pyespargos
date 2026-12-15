# Pulse compression radar

> [!WARNING]
> **Highly experimental.** The demo can miss targets or show false echoes.
> Check range and velocity estimates against a known target before relying on them.

Look straight ahead or sweep a sector in azimuth with one ESPARGOS One or a single coherent aperture kit. The top half of the panel transmits a repeating chirp and the bottom half receives.

Only transmit where authorized for the full signal bandwidth and power. The default carrier is 2385 MHz. Enable transmission on each controller, then run from the repository root.

```sh
./demos/iq/pulse-radar/main.py -s 192.168.1.2
./demos/iq/pulse-radar/main.py -c config/aperture-kit-8x4.yml
```

Closing the demo normally mutes the array. If the connection drops or the process is killed, check **IQ Transmission** on each transmitting controller and stop any ongoing transmission.

By default both beams point straight ahead. The left plot shows range and radial velocity at boresight. The right plot estimates azimuth at the strongest velocity for each range.

Choose **Radar → Azimuth** to sweep both beams from −60° to +60°. For a 2.76 second pass with 13 directions, run

```sh
./demos/iq/pulse-radar/main.py -s 192.168.1.2 -o app.sweep_step=10 -o app.sweep_integration_time=0.2
```

The line marks the last direction measured. Both plots retain the most recent measurement for each direction. The left plot shows the strongest response across the sweep at each range and velocity. Point at an echo in either plot to see its range, angle, velocity and level above the estimated noise. Increase **Windows per angle** for weaker echoes or choose a larger step for a faster pass. Narrow **Scan sector** to ±20° or ±40° to spend more time on directions near boresight. For example, add `-o app.sweep_limit=20` to scan just five directions at 10° intervals.

* The default is 40 MSa/s with a 112 m blind range. Choose **Radar → RX sample rate** for 80, 40, 20 or 10 MSa/s. By default each pulse repeats every 512 received samples. The sensor averages the first 256 and skips the next 256.
* **Radar → RX analog filter** can reduce interference before the ADC. Start with 20 MHz at 40 MSa/s (`-o app.rx_bandwidth=20`) or 13 MHz at 20 MSa/s. A narrow filter can attenuate the edges of the chirp and lengthen the receiver's recovery time. Increase blanking if the pulse still spills into the listening interval. Changing the filter recalibrates the array. The default is **Wide open**.
* **Radar → Pulse period** selects 256, 512 or 1024 RX samples. With `-o app.pulse_period_chunks=4`, the receivers accumulate the first 256 samples and skip the remaining 768. This keeps echoes arriving in the gap out of the displayed range. Update both controller and sensor firmware before using longer periods.
* **Automatic RX gain** starts at 50 and checks up to 64 unaveraged pulses per gain setting. It aims for 2 dB of headroom on the strongest receiver after blanking. The direct pulse can still clip during the blind interval. Gain is set before a sweep starts, so other directions or changes in the scene can still cause overload.
* The live listening peak comes from averaged samples and can hide brief overloads. For manual gain, turn off **Automatic RX gain** and set **RX gain**.
* The minimum of eight windows per angle gives 45.9 ms of integration and a 0.745 s sweep at 10° steps across ±60°. Use `-o app.sweep_integration_time=0.046` for this setting.
* **Radar → TX pulse** adjusts the pulse from 1 to 24 receive samples. At 40 MSa/s, `-o app.pulse_samples=8` reduces the nominal blind range to 52.5 m. At the minimum setting of one receive sample, the nominal blind range is 26.2 m. Very short pulses carry less energy, offer little pulse compression and can spread beyond the chirp bandwidth.
* Automatic blanking follows the pulse and adds six receive samples for recovery. Slide the blanking control fully left to restore **Auto** after setting a manual total.
* The shaded area marks the blind range. **Radar → Blanking** sets its duration in received samples. Lower sample rates increase both the blind range and the displayed range limit.
* Turn off **App → Zero-Doppler filter** to see stationary reflections, including clutter. You can also start with `-o app.zero_doppler_filter=false`. In either setting, the demo estimates and subtracts a repeating 200 ns interference pattern from each receiver after blanking. This reduces the bright vertical line that can otherwise obscure stationary echoes.
* At boresight the demo integrates for two seconds by default. This helps reveal weak echoes at nearly constant radial velocity. When an object speeds up or slows down, a long integration can spread its echo across several velocities. Try `-o app.integration_time=1` in that case.

See [IQ radar](../../../docs/iq-radar.rst) for gain settings, calibration and timing. For a wider field of view with orthogonal waveforms, see [MIMO radar](../mimo-radar).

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

By default both beams point straight ahead. The left plot shows range and radial velocity at boresight. The right plot estimates azimuth at the strongest visible velocity for each range. **Velocity view** applies to both plots. An off-axis echo can appear stronger on the right.

Choose **Radar → Azimuth** to sweep both beams from −60° to +60°. For a 2.64 second pass with 13 directions, run

```sh
./demos/iq/pulse-radar/main.py -s 192.168.1.2 -o app.sweep_step=10 -o app.sweep_integration_time=0.2
```

The line marks the last direction measured. Both plots retain the most recent measurement for each direction. The left plot shows the strongest response across the sweep at each range and velocity. Point at an echo in either plot to see its range, angle, velocity and level above the estimated noise. Increase **Windows per angle** for weaker echoes or choose a larger step for a faster pass. Narrow **Scan sector** to ±20° or ±40° to spend more time on directions near boresight. For example, add `-o app.sweep_limit=20` to scan just five directions at 10° intervals.

### Weak and fast targets

The defaults suit weak echoes from targets that move at up to 19 m/s.
We measured the following on one array at 2385 MHz.

* **Transmit power.** The default amplitude of 0.4 is where the transmitters
  saturate at TX gains A = 6 and B = 5. Higher values distort the chirp without
  adding power. With TX blanking, the receiver noise floor between pulses rises
  by less than 0.2 dB. Lower **TX amplitude** if you may not transmit at this level.
* **Short windows** average pulses for about 1.6 ms at a time. Long windows of 5.7 ms
  wrap velocities beyond ±5.5 m/s and cancel echoes near 11 m/s. They use 80% of
  the pulses instead of 50%, which makes them about 1.5 dB more sensitive below
  2 m/s. Turn off **Radar → Short windows** for people and other slow targets.
* **Integration time.** The demo follows echoes through range at constant speed.
  Acceleration still spreads them over velocity. In a simulation with recorded
  noise, two seconds gave 7 dB more than half a second at constant speed, but
  4 dB less at 0.5 m/s². Increase `app.integration_time` only for steady targets.
* **Pulse period.** At 40 and 80 MSa/s, short windows average the same number of
  pulses with a period of 1024 samples as with 512. `-o app.pulse_period_chunks=4`
  then halves the average transmit power at the same sensitivity.

### Settings

* The default is 40 MSa/s with a 120 m blind range. Choose **Radar → RX sample rate** for 80, 40, 20 or 10 MSa/s. By default each pulse repeats every 512 received samples. The sensor averages the first 256 and skips the next 256.
* The nonlinear chirp sweeps the full RX sampling band, faster near both edges. At 40 MSa/s it sweeps from −20 to +20 MHz relative to the carrier. At 80 MSa/s it sweeps from −40 to +40 MHz. A narrower sweep gained at most 0.4 dB in our measurements at 40 MSa/s but widened echoes in range. A wider one lost sensitivity.
* **Radar → RX analog filter** defaults to **Auto**, which selects 40 MHz at 80 and 40 MSa/s, 20 MHz at 20 MSa/s and 13 MHz at 10 MSa/s. A wider filter lets noise from outside the sampled band fold into it. Compared with 40 MHz, the narrower filters lowered the noise by 3 dB at 20 MSa/s and 4 dB at 10 MSa/s. A filter narrower than the chirp attenuates part of it and lengthens receiver recovery. Changing the filter recalibrates the array.
* **Radar → Pulse period** selects 256, 512 or 1024 RX samples. With `-o app.pulse_period_chunks=4`, the receivers accumulate the first 256 samples and skip the remaining 768. This keeps echoes arriving in the gap out of the displayed range. Update both controller and sensor firmware before using longer periods.
* **Automatic RX gain** starts at 50 and checks up to 64 unaveraged pulses per gain setting. It aims for 2 dB of headroom on the strongest receiver after blanking. It ignores the strongest 10% of pulses, so that a burst of radio traffic does not lower the gain, and stops at 68. On the array we measured, sensitivity varied by less than 0.5 dB from about 52 upwards and was 3 to 4 dB worse at 48. The direct pulse can still clip during the blind interval. Gain is set before a sweep starts, so other directions or changes in the scene can still cause overload.
* The live listening peak comes from averaged samples and can hide brief overloads. For manual gain, turn off **Automatic RX gain** and set **RX gain**.
* The minimum of eight windows per angle gives 13.0 ms of integration and a 0.21 s sweep at 10° steps across ±60°. Use `-o app.sweep_integration_time=0.0132` for this setting.
* **Radar → TX pulse** adjusts the pulse from 1 to 64 receive samples. At 40 MSa/s, `-o app.pulse_samples=8` reduces the nominal blind range to 60.0 m. At the minimum setting of one receive sample, the nominal blind range is 33.7 m. Very short pulses carry less energy, offer little pulse compression and can spread beyond the chirp bandwidth.
* The **Discard RX samples** control defaults to **Auto**. It skips the pulse and at least six recovery samples, or more with an analog filter below 40 MHz, which takes longer to settle. With RX RF blanking enabled, recovery takes at least 200 ns (eight samples at 40 MSa/s). Slide the control fully left to restore **Auto**.
* **Auto** also mutes the transmitters for about a second to measure receiver interference at the selected gain. The demo repeats this measurement after calibration or a change of RX gain or input. A manual discard length bypasses this correction.
* An echo from near the maximum range arrives as the capture ends. The plots leave out the last few cells, where less than a quarter of its energy remains.
* The shaded area marks the blind range. **Radar → Discard RX samples** sets its duration in received samples. Lower sample rates increase both the blind range and the displayed range limit.
* Turn off **App → Zero-Doppler filter** to see stationary reflections, including clutter. You can also start with `-o app.zero_doppler_filter=false`. The demo estimates a repeating 200 ns interference pattern from the later part of each capture, where strong nearby echoes have less influence.
* With **Zero-Doppler filter** off, the demo uses the full chirp bandwidth at every velocity. Turning it on also reduces the weight of noisy frequencies, separately on each receiver, once at least 32 accumulation windows are available.
* At boresight the demo integrates for half a second by default. A longer integration helps reveal weak echoes at nearly constant radial velocity.

To look for stationary reflections around 50 m, use a short pulse at 80 MSa/s. These settings give a nominal blind range of 47 m and display the first 300 m.

```sh
./demos/iq/pulse-radar/main.py -s 192.168.1.2 -o app.sample_rate=80 -o app.pulse_samples=9 -o app.range_maximum=300 -o app.zero_doppler_filter=false
```

See [IQ radar](../../../docs/iq-radar.rst) for gain settings, calibration and timing. For a wider field of view with orthogonal waveforms, see [MIMO radar](../mimo-radar).

### Interpreting peaks

A bright spot can come from the receiver itself. Reconnecting the RF input
after a pulse can produce a stationary peak near the blind range. A narrow
tone whose phase advances between captures can look like motion. In **Auto**,
the demo uses the muted recording to estimate the switch transient and
identify those tones. It fits their amplitudes separately on each receiver
before pulse compression. A real echo at the same velocity can still appear.
Residual interference, especially near the blind range, can remain visible.

Each pulse also upsets the receivers for several microseconds. With one array
at rest and then in motion, 97% or more of the stationary signal between 120
and 450 m stayed constant, so it did not come from the surroundings. The
response follows the power of the pulse and keeps its sign when the pulse is
inverted. The demo therefore inverts every second pulse, and the sensors
subtract these pulses instead of adding them. Echoes add up, while the response
cancels within each window. Between 150 and 310 m, this lowers false stationary
targets by about 10 to 20 dB. Weaker ones remain, mostly within about 20 m of
the blind range. The replay buffer has no room for two pulses with a period of
1024 samples at 10 MSa/s, so this setting shows the full response when the
zero-Doppler filter is off. The controller and all sensors need firmware that
supports the `alternate` trigger setting.

The switch transient drifts as the array warms up. After a few minutes it can
appear within about 20 m of the blind range, a few dB above the noise, with a
velocity that changes slowly over minutes. Recalibrating measures it again.

Both plots default to a fixed color scale of 13 to 19 dB above estimated noise. **Auto-adjust** lets the strongest visible range–Doppler peak raise the upper limit. With thousands of range and velocity
bins, even noise alone often puts a few pixels above the default 13 dB
floor. Check whether a peak persists across independent integration windows
before interpreting it as a target.

### RF blanking

Both switches are on by default. **TX RF blanking** isolates the transmitters
between pulses. **RX RF blanking** isolates the receivers during the pulse.
The demo uses TX gains A = 6 and B = 5 with a peak amplitude of 0.4.
At these gains, the transmitters can raise the receiver noise floor even
between pulses. TX blanking isolates this noise from the antennas.

Turn either off with `-o app.tx_blanking=false` or `-o app.rx_blanking=false`.
Turning off blanking leaves the gains unchanged. If you run without TX
blanking, start with lower RF gains and check the noise floor before
increasing amplitude. On older firmware without RF blanking support, turn
both switches off before starting.

![Desired switch timing for the default 600 ns pulse](../../../docs/_static/iq-pulse-blanking.svg)

The demo [measures each switch](../../../docs/iq-blanking.rst) before assigning transmitters. With both
switches enabled, the receivers disconnect about 150 ns before the transmitters
connect. The transmitters disconnect at the end of the chirp, and the receivers
reconnect about 150 ns later. Changing the pulse width, period or sample rate
repeats the timing measurement.

**Discard RX samples** controls which samples enter pulse compression and
the gain check. With a 256-sample period, switching for the next pulse can
look like a distant echo. **Auto** ends the listening window before that
transition. With both switches enabled at 40 MSa/s, this excludes the last
38 samples (about 142 m of range). A 512- or 1024-sample period puts the
transition in the gap and preserves the full capture.

A manual discard count skips only the beginning of each capture. Set it
to zero to inspect the switching transients. The RF switches still operate,
and the direct pulse can still overload the receivers.

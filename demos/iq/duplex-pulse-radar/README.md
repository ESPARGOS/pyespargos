# Duplex Pulse Radar

This experimental live radar uses one ESPARGOS array. All eight sensors send
a chirp, switch to receive and record echoes in each pulse period. It needs
matching sensor and controller firmware with the `pulse_radar` role.

**Starting the demo transmits during calibration and measurement.** Check
that you are authorized for the carrier, full 40 MHz sweep and transmit
power before enabling transmit authorization on the array. The demo leaves
the authorization setting alone. The defaults are 2442 MHz, amplitude 0.1
and RF gains 6 and 5.

Select **Radar → Duplex Pulse Radar** in the launcher or run from the
pyespargos repository root with the demo dependencies installed.

```sh
./demos/iq/duplex-pulse-radar/main.py -s 172.16.0.237 -o transmitter.frequency_hz=2442000000
```

A single-board layout also works with `-c`. On startup, the demo establishes
the IQ receive grid, enters pulse radar mode and verifies reciprocal TX
phase and delay corrections. Calibration can take about half a minute.
Use **Stop transmission** to pause. Normal exit mutes the array and leaves
it in pulse radar mode. If the connection drops or the process is killed,
check the mute state on the controller.

## Reading the plots

The left plot shows range and radial velocity. Positive velocities recede.
The right plot estimates azimuth at the strongest visible velocity in
each range bin. The default beam points straight ahead. Use **Radar →
Azimuth** for a sweep, or start with three directions as follows.

```sh
./demos/iq/duplex-pulse-radar/main.py -s 172.16.0.237 -o scan.step=20 -o scan.limit=20 -o processing.short_windows=true
```

In sweep mode both beams follow the selected direction. The left plot
combines the strongest returns across directions. The right plot shows
the strongest visible velocity in each direction. Point at either plot
to see the measured angle, range, velocity and level above the estimated
noise. The host changes the beam between integrations, so steering and
settling add time to each sweep.

## Timing and limitations

- The demo uses the tested 48-sample nonlinear chirp at 80 MSa/s and
  records 256 samples at 40 MSa/s every 38.4 µs. It uses fixed receiver
  gain and a shared antenna feed. Changing the carrier, feed or RF gains
  starts another calibration, which transmits even when paused.
- Normal windows average 300 alternating pulses over 11.52 ms. **Short
  windows** groups eight 80-pulse profiles in each batch. Each profile
  spans 3.072 ms. At 2442 MHz the velocity limits are about ±2.7 m/s
  and ±10 m/s respectively. Select **Fast targets** and keep **All
  velocities** enabled to see the full speed range. Missing windows
  retain their time slots.
- **Distances are approximate.** The range origin comes from a measured
  reference chirp. The default discard of 56 samples hides roughly the
  first 210 m on the display. Reducing it may expose nearby echoes as
  well as leakage and switching artifacts. Verify range and direction
  with a known reflector. The zero-Doppler filter hides stationary targets.
- For a split array or a multi-board kit, use [Pulse Radar](../pulse-radar/README.md).
  The [command-line scan](../pulse-radar/scan.py) saves duplex profiles to disk.

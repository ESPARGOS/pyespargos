"""Stepped azimuth scan using all eight ESPARGOS sensors for TX and RX."""

import argparse
from pathlib import Path

import numpy as np

from espargos import Pool
from espargos.iq.pulse_radar import PulseScan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("--frequency", type=int, required=True, help="Authorized carrier in Hz, 40 MHz sweep")
    parser.add_argument("--transmit", required=True, action="store_true", help="Run reciprocal calibration and transmit chirps")
    parser.add_argument("--angles", type=float, nargs="+", default=[-40, -20, 0, 20, 40])
    parser.add_argument("--seconds", type=float, default=1.0, help="Collection time at each angle")
    parser.add_argument("--amplitude", type=float, default=0.1)
    parser.add_argument("--blank-samples", type=int, default=56, help="Zero this many early samples before filtering (0–255)")
    parser.add_argument("--remove-static", action="store_true", help="Subtract the complex dwell mean, including fixed targets")
    parser.add_argument("--output", type=Path, default=Path("scan.npz"))
    args = parser.parse_args()
    if not 0 < args.seconds <= 10 or not 0 < args.amplitude <= 1 or any(not -90 <= angle <= 90 for angle in args.angles):
        parser.error("Use 0–10 seconds, amplitude in (0,1] and angles from -90 to 90 degrees")
    if not 0 <= args.blank_samples < 256:
        parser.error("Use 0–255 blank samples")
    with Pool(args.host) as pool, PulseScan(pool, args.frequency) as scan:
        phase, delay = scan.calibrate()
        print(f"Maximum residual phase {max(abs(phase)):.1f} degrees, delay {max(abs(delay)):.3f} RX samples")
        profiles, counts = [], []
        for angle in args.angles:
            power = scan.measure(angle, args.seconds, args.amplitude, blank_samples=args.blank_samples, remove_static=args.remove_static)
            profiles.append(power.mean(axis=0))
            counts.append(len(power))
            print(f"{angle:+5.1f} degrees   {len(power):3d} complete windows")
        np.savez(
            args.output,
            azimuth_deg=args.angles,
            carrier_hz=args.frequency,
            mean_power=profiles,
            blank_samples=args.blank_samples,
            remove_static=args.remove_static,
            window_count=counts,
            residual_deg=phase,
            residual_samples=delay,
        )
        print(f"Saved {args.output}")


if __name__ == "__main__":
    main()

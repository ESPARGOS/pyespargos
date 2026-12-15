"""Show snapshots, the MUSIC subspace test and three scans of the same data."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon
import numpy as np

from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

plt.rcParams.update(
    {
        "font.family": "sans-serif",
        "font.sans-serif": ["Carlito", "DejaVu Sans"],
        "font.size": 9,
        "svg.fonttype": "path",
        "svg.hashsalt": "direction-finding",
    }
)
green, blue, ink = "#227b3d", "#286893", "#293135"
# Two independent narrowband plane waves at a calibrated three-element ULA.
# SNR is per source and per antenna, before any array gain.
carrier_hz = 2.45e9
spacing_m = ANTENNA_SEPARATION
positions_m = spacing_m * np.arange(-1, 2)
angles = np.array([-17.0, 17.0])
snapshot_count = 48
snr_db = 15.0
seed = 4


def response(azimuth_deg):
    delay_s = np.multiply.outer(positions_m, np.sin(np.deg2rad(azimuth_deg))) / SPEED_OF_LIGHT
    return np.exp(-2j * np.pi * carrier_hz * delay_s)


def simulate(rng):
    def gaussian(rows):
        shape = (rows, snapshot_count)
        return (rng.normal(size=shape) + 1j * rng.normal(size=shape)) / np.sqrt(2)

    # Each source has unit mean power at each antenna. All receiver noises
    # are independent and have the same variance.
    signal = response(angles) @ gaussian(len(angles))
    thermal = 10 ** (-snr_db / 20) * gaussian(len(positions_m))
    return signal + thermal


# The two drawings use a unitary change of basis to express the ideal
# steering vectors as real points. The scan uses physical antenna voltages.
basis = np.array([[1, 0, 1], [-1j, 0, 1j], [0, np.sqrt(2), 0]]) / np.sqrt(2)


def steering(angle):
    return (basis @ response(angle)).real / np.sqrt(len(positions_m))


samples = simulate(np.random.default_rng(seed))
covariance = samples @ samples.conj().T / snapshot_count
_, vectors = np.linalg.eigh(covariance)
# For the drawing, project the complex normal onto its dominant real axis.
noise = basis @ vectors[:, 0]
normal = (noise * np.exp(-0.5j * np.angle(noise @ noise))).real
normal /= np.linalg.norm(normal)
normal *= np.sign(normal @ steering(0))
along = steering(0) - normal * (normal @ steering(0))
along /= np.linalg.norm(along)
across = np.cross(normal, along)
across *= np.sign(across[1])
# Orthographic projection with the trial
# vector above the plane and its projection clear of the snapshot cloud.
az, el = np.deg2rad([14, 19])
view = np.array([np.cos(az) * across + np.sin(az) * along, np.sin(el) * (np.sin(az) * across - np.cos(az) * along) - np.cos(el) * normal])


def plane(halfwidth, depth):
    ax = fig.add_axes([0, 0, 2.62 / 6.4, 1])
    corners = [
        view @ (i * across + j * along) for i, j in [(-halfwidth, -depth), (halfwidth, -depth), (halfwidth, depth), (-halfwidth, depth)]
    ]
    ax.add_patch(Polygon(corners, facecolor="#e5f1e8", edgecolor=green, linewidth=0.85))
    ax.set_aspect("equal")
    ax.axis("off")
    return ax


fig = plt.figure(figsize=(6.4, 2.04))
manifold = plane(1.055, 1.08)
# Common scale for the real snapshot projection preserves the subspace.
snapshots = (basis @ samples).real
snapshots /= 1.5 * max(np.max(abs(across @ snapshots)), np.max(abs(along @ snapshots)))
dots = manifold.scatter(*(view @ snapshots), s=8, color=ink, alpha=0.65, linewidths=0)
curve_vectors = steering(np.linspace(-90, 90, 721))
curve = view @ curve_vectors
manifold.plot(*curve, color=blue, lw=1.5, solid_capstyle="round", zorder=3)
manifold.scatter(*curve[:, [0, -1]], s=8, facecolor=blue, edgecolor="none", zorder=4)
for angle in angles:
    point = view @ steering(angle)
    manifold.plot(*point, "o", ms=4.5, mfc=blue, mec=ink, mew=0.6, zorder=5)
    manifold.annotate(
        f"{angle:+.0f}°".replace("-", "−"), point, xytext=((-16, -19) if angle < 0 else (15, -16)), ha="center", textcoords="offset points"
    )

trial = steering(49)
foot = trial - (normal @ trial) * normal
point, projected = view @ trial, view @ foot
manifold.plot(*np.column_stack((point, projected)), color=ink, ls=(0, (2, 1.5)), lw=1)
manifold.plot(*projected, marker="o", ms=4, mfc="white", mec=ink, mew=0.85)
manifold.text(*((point + projected) / 2 + [-0.15, -0.146]), r"$d$", fontsize=11, va="center")
manifold.plot([0, 0.91 * point[0]], [0, 0.91 * point[1]], color="white", lw=2.65, zorder=4)
manifold.annotate(
    "", point, (0, 0), arrowprops=dict(arrowstyle="-|>", color=ink, shrinkA=0, shrinkB=0, lw=1.15, mutation_scale=11), zorder=6
)
manifold.plot(0, 0, "o", color=ink, ms=3, zorder=7)
manifold.text(0.12, 0.535, r"$\mathbf{a}(\varphi)$", ha="center", fontsize=10)
manifold.text(-1.0, 0.746, "Array\nmanifold", color=blue, ha="center", va="center", linespacing=1)
manifold.legend(
    [dots, manifold.patches[0]],
    ["Snapshots", r"Signal subspace $\mathcal{U}_{\mathrm{s}}$"],
    ncol=2,
    loc="upper center",
    borderaxespad=0,
    frameon=False,
    fontsize=8.5,
    handlelength=1,
    handletextpad=0.45,
    columnspacing=0.9,
    scatterpoints=1,
    markerscale=1.35,
)
manifold.set(xlim=(-1.42, 1.42), ylim=(-0.76, 1.45))


# Plot the unshifted spectra in dB. The SDK subtracts each minimum
# for peak finding and uses inverse distance for its MUSIC score.
# Here MUSIC uses inverse squared distance and MVDR has no diagonal loading.
trial_angles = np.linspace(-90, 90, 18001)
a = response(trial_angles) / np.sqrt(len(positions_m))
bartlett = np.sum(a.conj() * (covariance @ a), axis=0).real
noise_space = vectors[:, : len(positions_m) - len(angles)]
music = 1 / np.sum(np.abs(noise_space.conj().T @ a) ** 2, axis=0)
# Check consistency with the coordinates used in the drawings.
np.testing.assert_allclose(basis @ a, steering(trial_angles), atol=1e-14)
np.testing.assert_allclose(music, 1 / np.abs(noise.conj() @ steering(trial_angles)) ** 2)
mvdr = 1 / np.sum(a.conj() * np.linalg.solve(covariance, a), axis=0).real
floor_db = 5 * np.floor(min(10 * np.log10(p.min() / p.max()) for p in (music, mvdr, bartlett)) / 5)
scan = fig.add_axes([0.535, 0.23, 0.438, 0.616])
for angle in angles:
    scan.axvline(angle, color=".45", ls=":", lw=0.9)
for spectrum, name, color, style in [(bartlett, "Bartlett", ink, "--"), (mvdr, "MVDR", blue, "-"), (music, "MUSIC", green, "-")]:
    relative_db = 10 * np.log10(spectrum / spectrum.max())
    scan.plot(trial_angles, relative_db, label=name, color=color, lw=1.15, ls=style)
scan.set(
    xlim=(-90, 90),
    ylim=(floor_db - 1, 1.5),
    xticks=np.arange(-90, 91, 30),
    yticks=np.arange(0, floor_db - 1, -10),
    xlabel=r"Trial azimuth $\varphi$ (°)",
    ylabel="Relative spectrum (dB)",
)
scan.legend(
    frameon=False,
    loc="lower center",
    bbox_to_anchor=(0.5, 1),
    ncol=3,
    borderaxespad=0,
    handlelength=1.6,
    columnspacing=1.15,
    handletextpad=0.45,
    fontsize=8.5,
)
scan.spines[["top", "right"]].set_visible(False)
scan.grid(axis="y", color=".87", lw=0.55)
output = Path(__file__).resolve().parents[1] / "_static" / "direction-finding.svg"
fig.savefig(output, metadata={"Date": None, "Title": "Direction finding with Bartlett, MVDR and MUSIC"})
output.write_text("\n".join(line.rstrip() for line in output.read_text().splitlines()) + "\n")

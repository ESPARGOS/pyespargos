"""Show snapshots, the MUSIC subspace test and three scans of the same data."""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon
import numpy as np

from espargos.algorithms.beamforming import music_spectrum, mvdr_spectrum
from espargos.constants import ANTENNA_SEPARATION, SPEED_OF_LIGHT

plt.rcParams.update({"font.family": "sans-serif", "font.sans-serif": ["Carlito", "DejaVu Sans"], "font.size": 12, "svg.fonttype": "path", "svg.hashsalt": "direction-finding"})
green, blue, ink = "#227b3d", "#286893", "#293135"
scale = 2 * np.pi * 2.45e9 * ANTENNA_SEPARATION / SPEED_OF_LIGHT


def steering(angle):
    # Three elements at -d, 0, +d. A unitary change of coordinates combines
    # the outer elements into cosine and sine channels; the center stays 1.
    phase = scale * np.sin(np.deg2rad(angle))
    return np.stack((np.sqrt(2) * np.cos(phase), np.sqrt(2) * np.sin(phase), np.ones_like(phase))) / np.sqrt(3)


angles = [-16, 16]
rng = np.random.default_rng(4)
samples = steering(angles) @ rng.normal(size=(2, 512)) + 0.1 * rng.normal(size=(3, 512))
covariance = samples @ samples.T / samples.shape[1]
_, vectors = np.linalg.eigh(covariance)
normal = vectors[:, 0]
normal *= np.sign(normal @ steering(0))
along = steering(0) - normal * (normal @ steering(0))
along /= np.linalg.norm(along)
across = np.cross(normal, along)
across *= np.sign(across[1])
# An oblique view of the fitted plane. Use the same view in both panels.
view = np.array([0.24 * along + across, 0.38 * along - 0.08 * across + 0.94 * normal])


def plane(ax, halfwidth, depth):
    corners = [view @ (i * across + j * along) for i, j in [(-halfwidth, -depth), (halfwidth, -depth), (halfwidth, depth), (-halfwidth, depth)]]
    ax.add_patch(Polygon(corners, facecolor="#e5f1e8", edgecolor="#91b59b", linewidth=1))
    ax.set_aspect("equal")
    ax.axis("off")


fig, (cloud, manifold, scan) = plt.subplots(1, 3, figsize=(11, 3.25), width_ratios=(1, 1.16, 1.24), layout="constrained")
cloud.set_title("Estimate the signal subspace")
plane(cloud, 3.25, 2.6)
snapshots = samples[:, :85]
cloud.scatter(*(view @ snapshots), color=ink, s=12, alpha=0.56)
cloud.text(-2.95, 1.37, "Fitted signal plane", color=green)

# Looking along the plane removes its apparent depth. Keep the same
# horizontal direction and scale so the thickness is the measured residual.
horizontal = view[0] / np.linalg.norm(view[0])
edge_y = -2.35
cloud.plot([-3.25, 3.25], [edge_y, edge_y], color=green, lw=1.3)
cloud.scatter(horizontal @ snapshots, edge_y + normal @ snapshots, color=ink, s=9, alpha=0.56)
cloud.text(-2.95, edge_y + 0.39, "Same snapshots, edge-on", color=ink)
cloud.set(xlim=(-4.3, 4.3), ylim=(-2.85, 2.0))

manifold.set_title("Test the steering vectors")
plane(manifold, 1.12, 1.15)
vectors_on_curve = steering(np.linspace(-55, 55, 501))
curve = view @ vectors_on_curve
above = normal @ vectors_on_curve >= 0
for visible, style in [(above, "-"), (~above, "--")]:
    manifold.plot(*np.where(visible, curve, np.nan), color=blue, lw=2.3, ls=style)
for angle in angles:
    point = view @ steering(angle)
    manifold.plot(*point, "o", color=green, zorder=5)
    manifold.annotate(f"{angle:+d}°", point, xytext=(-15 if angle < 0 else 8, 8), textcoords="offset points", color=green)
trial = steering(0)
foot = trial - (normal @ trial) * normal
point, projected = view @ trial, view @ foot
manifold.annotate("", point, (0, 0), arrowprops=dict(arrowstyle="->", color=ink, lw=1.3))
manifold.plot(*np.column_stack((point, projected)), color=ink, ls=":", lw=2)
manifold.plot(*projected, marker="o", ms=4, mfc="white", mec=ink)
manifold.annotate("Noise component", (point + projected) / 2, xytext=(0.22, 0.92), arrowprops=dict(arrowstyle="-", color=ink, lw=0.8), ha="center")
manifold.text(0, -0.82, "Array manifold", color=blue, ha="center")
manifold.set(xlim=(-1.45, 1.45), ylim=(-1, 1.15))

trial_angles = np.linspace(-45, 45, 901)
a = steering(trial_angles)
bartlett = np.sum(a * (covariance @ a), axis=0)
music = music_spectrum(covariance, a[:, :, None], source_count=2).ravel()
mvdr = mvdr_spectrum(covariance, a[:, :, None]).ravel()
scan.set_title("Scan the same measurements")
for angle in angles:
    scan.axvline(angle, color="#899397", linestyle=":", linewidth=1)
for spectrum, name, color in [(bartlett, "Bartlett", ink), (mvdr, "MVDR", blue), (music, "MUSIC", green)]:
    scan.plot(trial_angles, spectrum / spectrum.max(), label=name, color=color)
scan.set(xlim=(-45, 45), xticks=[-40, -20, 0, 20, 40], xlabel="Trial azimuth (°)", ylabel="Normalized score")
scan.legend(frameon=True, facecolor="white", edgecolor="none", framealpha=0.93, loc="lower center", ncols=3, fontsize=9, handlelength=1.3, columnspacing=0.8)
scan.spines[["top", "right"]].set_visible(False)
scan.grid(axis="y", color="#e5e9e6", linewidth=0.7)

fig.align_titles()
output = Path(__file__).resolve().parents[1] / "_static" / "direction-finding.svg"
fig.savefig(output, metadata={"Date": None})
output.write_text("\n".join(line.rstrip() for line in output.read_text().splitlines()) + "\n")

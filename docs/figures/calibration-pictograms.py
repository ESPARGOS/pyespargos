"""Generate the pictograms of the calibration procedures in the ESPARGOS manual style."""

from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "_static"
DARK, GRAY, GREEN, LIGHT, TEAL, PALE, RULE = "#293135", "#4a5550", "#227b3d", "#d7f4e0", "#007a7a", "#dcefee", "#d0d8d4"
PANEL, HEIGHT = 250, 306

parts = [f"""<svg xmlns="http://www.w3.org/2000/svg" width="1000" height="{HEIGHT}" viewBox="0 0 1000 {HEIGHT}" role="img" aria-labelledby="title desc">
<title id="title">The four kinds of calibration measurement</title><desc id="desc">Reference: the controller sends a reference to the receivers. Controller monitor: the transmitters send pilots back to the monitor receiver of the controller. Reciprocity: the transmitters exchange pilots in both directions. TX–RX link: a transmitter sends to a receiver over a path of known delay.</desc>
<defs><marker id="arrow" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="8" refX="8" refY="4" orient="auto-start-reverse"><path d="M0,0 L9,4 L0,8 L2,4 Z" fill="{DARK}"/></marker></defs>
<rect width="1000" height="{HEIGHT}" fill="white"/><g font-family="Carlito, Calibri, Arial, sans-serif" font-size="16" fill="{DARK}">"""]
origin = [0, 0]


def text(x, y, value, color=DARK, size=16, bold=False, mono=False):
    family = ' font-family="DejaVu Sans Mono, Consolas, monospace"' if mono else ""
    parts.append(f'<text x="{origin[0] + x}" y="{origin[1] + y}" text-anchor="middle" font-size="{size}" font-weight="{700 if bold else 400}" fill="{color}"{family}>{escape(value)}</text>')


def controller(x, y, label):
    parts.append(f'<rect x="{origin[0] + x}" y="{origin[1] + y}" width="78" height="36" rx="4" fill="white" stroke="{DARK}" stroke-width="1.5"/>')
    text(x + 39, y + 23, label)


def sensor(x, y, role):
    fill, edge = (LIGHT, GREEN) if role == "RX" else (PALE, TEAL)
    parts.append(f'<rect x="{origin[0] + x}" y="{origin[1] + y}" width="42" height="28" rx="4" fill="{fill}" stroke="{edge}" stroke-width="1.5"/>')
    text(x + 21, y + 19, role, bold=True)


def arrow(x1, y1, x2, y2, both=False):
    ox, oy = origin
    parts.append(f'<path d="M{ox + x1},{oy + y1} L{ox + x2},{oy + y2}" fill="none" stroke="{DARK}" stroke-width="1.8" marker-end="url(#arrow)"' + (' marker-start="url(#arrow)"' if both else "") + "/>")


def panel(index, title, result, procedures):
    """Start a panel: title above, drawing area of 230 by 132 below it, then what it gives and the procedures."""
    origin[:] = [index * PANEL, 0]
    if index:
        parts.append(f'<path d="M{origin[0]},14 V{HEIGHT - 14}" stroke="{RULE}"/>')
    text(PANEL / 2, 30, title, size=20, bold=True)
    text(PANEL / 2, 206, result, GRAY)
    for i, name in enumerate(procedures):
        text(PANEL / 2, 232 + i * 19, name, size=13, mono=True)
    origin[:] = [index * PANEL + 10, 48]


panel(0, "Reference", "gives FR", ["WiFiReference", "WiFiIQReference", "BLEReference", "IQReference"])
controller(8, 48, "Controller")
for y in (10, 52, 94):
    sensor(180, y, "RX")
    arrow(88, 66, 177, y + 14)

panel(1, "Controller monitor", "gives FT", ["IQMonitor"])
controller(8, 48, "Monitor")
for y, end in ((10, 56), (52, 66), (94, 76)):
    sensor(180, y, "TX")
    arrow(178, y + 14, 89, end)

panel(2, "Reciprocity", "gives FT", ["IQReciprocity"])
sensor(94, 8, "TX")
sensor(18, 94, "TX")
sensor(170, 94, "TX")
arrow(98, 40, 52, 90, True)
arrow(132, 40, 178, 90, True)
arrow(64, 108, 166, 108, True)

panel(3, "TX–RX link", "gives F-delay", ["IQTxRxLink", "WiFiTxRxLink"])
sensor(14, 52, "TX")
sensor(174, 52, "RX")
arrow(59, 66, 171, 66)
text(115, 54, "known delay", GRAY, 15)
parts.append(f'<path d="M{origin[0] + 62},{origin[1] + 82} V{origin[1] + 92} M{origin[0] + 168},{origin[1] + 82} V{origin[1] + 92} M{origin[0] + 62},{origin[1] + 87} H{origin[0] + 168}" fill="none" stroke="{GRAY}" stroke-width="1.2"/>')

(OUT / "calibration-procedures.svg").write_text("\n".join(parts + ["</g></svg>"]) + "\n")

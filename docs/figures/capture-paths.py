"""Generate the figure of the two IQ capture paths in the ESPARGOS manual style."""

from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "_static"
DARK, GRAY, GREEN, LIGHT, TEAL, PALE, RULE = "#293135", "#4a5550", "#227b3d", "#d7f4e0", "#007a7a", "#dcefee", "#d0d8d4"
WIDTH, HEIGHT = 1000, 330

parts = [f"""<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}" role="img" aria-labelledby="title desc">
<title id="title">The two capture paths of a sensor</title><desc id="desc">The antenna feeds a WiFi receiver and a Bluetooth receiver. Each has a filter and a digitizer followed by a packet decoder. IQ RX mode takes the samples after the digitizer of one of the two receivers.</desc>
<defs><marker id="arrow" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="8" refX="8" refY="4" orient="auto-start-reverse"><path d="M0,0 L9,4 L0,8 L2,4 Z" fill="{DARK}"/></marker>
<marker id="tap" markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="8" refX="8" refY="4" orient="auto-start-reverse"><path d="M0,0 L9,4 L0,8 L2,4 Z" fill="{GREEN}"/></marker></defs>
<rect width="{WIDTH}" height="{HEIGHT}" fill="white"/><g font-family="Carlito, Calibri, Arial, sans-serif" font-size="16" fill="{DARK}">"""]


def text(x, y, value, color=DARK, size=16, bold=False, mono=False, anchor="middle"):
    family = ' font-family="DejaVu Sans Mono, Consolas, monospace"' if mono else ""
    parts.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" font-weight="{700 if bold else 400}" fill="{color}"{family}>{escape(value)}</text>')


def box(x, y, width, height, lines, fill="white", edge=DARK):
    parts.append(f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="4" fill="{fill}" stroke="{edge}" stroke-width="1.5"/>')
    top = y + height / 2 + 5 - 9.5 * (len(lines) - 1)
    for i, (value, color, size) in enumerate(lines):
        text(x + width / 2, top + 19 * i, value, color, size)


def line(path, color=DARK, marker="arrow", dashed=False):
    dash = ' stroke-dasharray="6 4"' if dashed else ""
    parts.append(f'<path d="{path}" fill="none" stroke="{color}" stroke-width="1.8" marker-end="url(#{marker})"{dash}/>')


# Antenna and the split to the two receivers.
parts.append(f'<path d="M40,102 L58,132 L76,102 Z M58,132 V181" fill="none" stroke="{DARK}" stroke-width="1.8"/>')
text(58, 90, "Antenna", GRAY, 15)
parts.append(f'<path d="M58,181 H104 M104,104 V258" fill="none" stroke="{DARK}" stroke-width="1.8"/>')

ROWS = (
    (104, "WiFi receiver", "13 to 54 MHz", "up to 80 MSa/s", "WiFi packets, CSI", '"wifi"', 420),
    (258, "Bluetooth receiver", "1.2 to 8.3 MHz", "up to 32 MSa/s", "Bluetooth LE packets", '"bluetooth"', 470),
)
for y, name, width, rate, product, value, tap in ROWS:
    # The receiver groups its filter and digitizer with the packet decoder.
    parts.append(f'<rect x="128" y="{y - 52}" width="602" height="96" rx="6" fill="none" stroke="{RULE}" stroke-width="1.5"/>')
    text(140, y - 33, name, GRAY, 15, anchor="start")
    line(f"M104,{y} H157")
    box(160, y - 22, 150, 54, [("Filter", DARK, 16), (width, GRAY, 14)])
    line(f"M310,{y + 5} H357")
    box(360, y - 22, 150, 54, [("Digitizer", DARK, 16), (rate, GRAY, 14)])
    line(f"M510,{y + 5} H557")
    box(560, y - 22, 150, 54, [("Packet decoder", DARK, 16)])
    line(f"M710,{y + 5} H787")
    text(796, y + 10, product, anchor="start")
    # The tap behind the digitizer.
    parts.append(f'<circle cx="534" cy="{y + 5}" r="4" fill="{GREEN}"/>')

# The taps meet between the receivers. The setting chooses which one supplies the samples.
parts.append(f'<path d="M534,109 V263" fill="none" stroke="{GREEN}" stroke-width="1.8"/>')
line("M534,181 H777", GREEN, "tap")
box(780, 156, 200, 50, [("IQ samples (IQ RX mode)", DARK, 16)], LIGHT, GREEN)
text(544, 166, '"wifi"', GREEN, 13, mono=True, anchor="start")
text(544, 204, '"bluetooth"', GREEN, 13, mono=True, anchor="start")
text(700, 172, "capture_path", GREEN, 13, mono=True)

(OUT / "capture-paths.svg").write_text("\n".join(parts + ["</g></svg>"]) + "\n")

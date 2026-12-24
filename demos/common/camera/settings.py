"""Settings that the camera demos have in common."""

from demos.common.settings import ESSENTIAL, EXPERT, Choice, Group, Number, Switch, Text

SUPER_RESOLUTION = ["MUSIC", "Root-MUSIC"]

CAMERA = Group(
    "Video camera",
    "The image behind the directions, and how the camera is mounted",
    enable=Switch(True, "Use the video camera", "Turn it off to show only what the array receives", level=ESSENTIAL, at_start=True),
    device=Text(None, "Camera", none="Default camera", when={"camera.enable": [True]}),
    format=Text(None, "Video format", none="Automatic", when={"camera.enable": [True]}),
    flip_camera=Switch(False, "Mirror the video"),
    flip_overlay=Switch(False, "Mirror the directions"),
    fov_azimuth=Number(72, "Horizontal field of view", "Angle that the video covers", range=(10, 179), step=1, unit="°"),
    fov_elevation=Number(41, "Vertical field of view", "Angle that the video covers", range=(10, 120), step=1, unit="°"),
    azimuth_correction=Number(0, "Horizontal alignment", "Angle between the camera and the array", range=(-90, 90), step=1, unit="°"),
    elevation_correction=Number(0, "Vertical alignment", "Angle between the camera and the array", range=(-90, 90), step=1, unit="°"),
)


def beamformer(default, methods=("Bartlett", "MVDR", "MUSIC", "Root-MUSIC")):
    return Group(
        "Beamformer",
        "How directions are calculated from the signals of the antennas",
        method=Choice(default, "Method", "Bartlett shows the received power by direction. The others separate directions more sharply", options=methods, level=ESSENTIAL),
        resolve_multiple_arrivals=Switch(True, "Several directions", "Estimate the number of directions from the measurements. Turn it off to assume a single one", when={"beamformer.method": SUPER_RESOLUTION}),
    )


SPACE = Choice(
    "camera",
    "View",
    "Beamspace shows all directions in front of the array, independent of the video camera",
    options={"camera": "Camera", "beamspace": "Beamspace"},
    level=ESSENTIAL,
)

# Settings of the polarization ellipses, for the "display" group
_ELLIPSES = {"when": {"display.polarization": [True]}}
POLARIZATION = {
    "polarization": Switch(False, "Show the polarization", "Draw an ellipse for every direction. This needs packets on both feeds of the antennas, so select the random polarization as RF input"),
    "equal_ellipses": Switch(False, "Equal ellipse sizes", "Otherwise the size follows the received power", **_ELLIPSES),
    "ellipse_spacing": Number(64, "Ellipse spacing", range=(8, 128), step=1, unit="px", **_ELLIPSES),
    "ellipse_speed": Number(4.0, "Rotation speed", range=(0, 8), step=0.25, unit="Hz", texts={0: "Paused"}, **_ELLIPSES),
}


def resolution(azimuth, elevation):
    """Settings for the "beamformer" group."""
    return {
        "resolution_azimuth": Number(azimuth, "Horizontal resolution", "Number of directions to calculate", range=(4, 128), step=1, level=EXPERT),
        "resolution_elevation": Number(elevation, "Vertical resolution", "Number of directions to calculate", range=(4, 128), step=1, level=EXPERT),
    }


def max_age(default):
    """Setting for the "packets" group."""
    return Number(default, "Longest age", "Ignore packets that are older", range=(0, 2), step=0.05, unit="ms", scale=1e-3, texts={0: "No limit"})

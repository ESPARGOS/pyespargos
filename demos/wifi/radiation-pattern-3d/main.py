#!/usr/bin/env python3

import pathlib
import sys

sys.path.append(str(pathlib.Path(__file__).absolute().parents[3]))

from demos.wifi.common.application import ESPARGOSWiFiApplication, CSIBacklogMixin, SingleCSIFormatMixin
from demos.common.application import CombinedArrayMixin
from demos.common.settings import ESSENTIAL, Choice, Group, Number, Switch
from demos.common.shared_settings import max_delay

import matplotlib.colors
import numpy as np
from demos.wifi.common.beamforming import MatchedBeamformingMixin, direction_grid

import espargos
import argparse

import PyQt6.QtCore
import PyQt6.QtGui
import PyQt6.QtQml
import PyQt6.QtQuick3D

# Resolution of the radiation pattern sphere mesh (front hemisphere; back is mirrored)
SPHERE_AZIMUTH_STEPS = 80
SPHERE_ELEVATION_STEPS = 40
ANTENNA_SPACING = 12.0
ANTENNA_SCALING = 200.0


class RadiationPatternGeometry(PyQt6.QtQuick3D.QQuick3DGeometry):
    """Radiation pattern sphere mesh with per-vertex color.
    Front hemisphere from FFT, back hemisphere mirrors front (or collapses when element pattern is on).
    """

    def __init__(self, parent=None):
        super().__init__(parent)

        self.setStride(7 * 4)  # 3 pos + 4 color RGBA = 28 bytes/vertex
        self.addAttribute(PyQt6.QtQuick3D.QQuick3DGeometry.Attribute.Semantic.PositionSemantic, 0, PyQt6.QtQuick3D.QQuick3DGeometry.Attribute.ComponentType.F32Type)
        self.addAttribute(PyQt6.QtQuick3D.QQuick3DGeometry.Attribute.Semantic.ColorSemantic, 3 * 4, PyQt6.QtQuick3D.QQuick3DGeometry.Attribute.ComponentType.F32Type)
        self.setPrimitiveType(PyQt6.QtQuick3D.QQuick3DGeometry.PrimitiveType.Triangles)

        az_steps, el_steps = SPHERE_AZIMUTH_STEPS, SPHERE_ELEVATION_STEPS

        # Sin-uniform grid; max |sin| = N/(N+1) to avoid grating null at sin = +/-1
        sin_max_az = az_steps / (az_steps + 1)
        sin_max_el = el_steps / (el_steps + 1)
        front_az = np.arcsin(np.linspace(-sin_max_az, sin_max_az, az_steps + 1))
        front_el = np.arcsin(np.linspace(-sin_max_el, sin_max_el, el_steps + 1))

        az_f, el_f = np.meshgrid(front_az, front_el)
        az_b, el_b = np.meshgrid(np.pi - front_az, front_el)

        self._az_grid = np.concatenate([az_f, az_b], axis=1)
        self._el_grid = np.concatenate([el_f, el_b], axis=1)

        self._unit_dirs = np.stack(
            [
                np.cos(self._el_grid) * np.sin(self._az_grid),
                np.sin(self._el_grid),
                np.cos(self._el_grid) * np.cos(self._az_grid),
            ],
            axis=-1,
        )

        total_az = self._az_grid.shape[1]
        ei_g, ai_g = np.meshgrid(np.arange(el_steps), np.arange(total_az - 1), indexing="ij")
        ei, ai = ei_g.ravel(), ai_g.ravel()
        self._tri_ei = np.column_stack([ei, ei + 1, ei + 1, ei, ei + 1, ei]).ravel()
        self._tri_ai = np.column_stack([ai, ai, ai + 1, ai, ai + 1, ai + 1]).ravel()

        # Default mesh
        self._update_mesh(
            np.ones_like(self._az_grid),
            np.full(self._az_grid.shape + (3,), 0.3),
        )

    def _update_mesh(self, radii, colors):
        positions = self._unit_dirs * radii[..., np.newaxis]
        tri_pos = positions[self._tri_ei, self._tri_ai]
        tri_col = colors[self._tri_ei, self._tri_ai]

        vdata = np.empty((tri_pos.shape[0], 7), dtype=np.float32)
        vdata[:, :3], vdata[:, 3:6], vdata[:, 6] = tri_pos, tri_col, 1.0

        self.setVertexData(PyQt6.QtCore.QByteArray(vdata.tobytes()))
        self.setBounds(
            PyQt6.QtGui.QVector3D(*(positions[..., i].min() for i in range(3))),
            PyQt6.QtGui.QVector3D(*(positions[..., i].max() for i in range(3))),
        )
        self.update()

    def updatePattern(self, front_radii, front_colors, show_back):
        """Update mesh. Back hemisphere mirrors front if show_back, else collapses to zero."""
        back_radii = front_radii if show_back else np.zeros_like(front_radii)
        back_colors = front_colors if show_back else np.zeros_like(front_colors)
        self._update_mesh(
            np.concatenate([front_radii, back_radii], axis=1),
            np.concatenate([front_colors, back_colors], axis=1),
        )


class EspargosDemoRadiationPattern3D(MatchedBeamformingMixin, CSIBacklogMixin, CombinedArrayMixin, SingleCSIFormatMixin, ESPARGOSWiFiApplication):
    configChanged = PyQt6.QtCore.pyqtSignal()

    # Each packet is stored once, when all sensors have reported or its collection time has ended.
    backlog_delivery = "final"

    SETTINGS = {
        "display": Group(
            "Display",
            colors=Choice("power", "Colors", options={"power": "Power", "delay": "Relative delay"}, level=ESSENTIAL),
            max_delay=max_delay({"display.colors": ["delay"]}, 0.8),
            pattern_scale=Number(100, "Size of the pattern", range=(10, 300), step=5, unit="%"),
            element_pattern=Switch(True, "Element pattern", "Include the directivity of the patch antennas. Otherwise the pattern is the same behind the array"),
            show_array=Switch(True, "Show the array"),
            show_axes=Switch(False, "Show the axes"),
        ),
    }

    def __init__(self, argv):
        parser = argparse.ArgumentParser(description="ESPARGOS Demo: 3D Radiation Pattern", add_help=False)
        parser.add_argument("--no-calib", default=False, help="Do not calibrate", action="store_true")
        super().__init__(argv, argparse_parent=parser)
        self.initialize_pool(calibrate=not self.args.no_calib)

        # Element pattern on the front-hemisphere grid
        sin_max_az = SPHERE_AZIMUTH_STEPS / (SPHERE_AZIMUTH_STEPS + 1)
        sin_max_el = SPHERE_ELEVATION_STEPS / (SPHERE_ELEVATION_STEPS + 1)
        az_mesh, el_mesh = np.meshgrid(
            np.arcsin(np.linspace(-sin_max_az, sin_max_az, SPHERE_AZIMUTH_STEPS + 1)),
            np.arcsin(np.linspace(-sin_max_el, sin_max_el, SPHERE_ELEVATION_STEPS + 1)),
        )
        # The beamformer samples horizontal beamspace coordinate u. On the sphere
        # u = sin(azimuth) * cos(elevation), so the azimuth columns get closer
        # together toward the poles. Interpolate each row at its own coordinates.
        columns = np.arange(SPHERE_AZIMUTH_STEPS + 1)
        self._beam_columns = np.cos(el_mesh) * (columns - SPHERE_AZIMUTH_STEPS / 2) + SPHERE_AZIMUTH_STEPS / 2
        self.element_pattern = np.cos(el_mesh) ** 0.4 * np.cos(az_mesh) ** 0.4

        self.geometry = RadiationPatternGeometry()
        self._board_placements = self._compute_board_placements()

        self.initialize_qml(
            pathlib.Path(__file__).resolve().parent / "Main.qml",
            {"patternGeometry": self.geometry},
        )

    def _compute_board_placements(self):
        """Compute 3D position and rotation for each board. Returns list of {x, y, z_rot} dicts."""
        boards_seen = {}
        for r, c in zip(*np.nonzero(self.indexing_matrix % espargos.constants.ANTENNAS_PER_BOARD == 0)):
            boards_seen[int(self.indexing_matrix[r, c])] = (r, c, self.antenna_orientations[r, c])

        center_r = (self.n_rows - 1) / 2.0
        center_c = (self.n_cols - 1) / 2.0

        orientation_to_z_rot = {
            espargos.AntennaOrientation.N: 180,
            espargos.AntennaOrientation.E: -90,
            espargos.AntennaOrientation.S: 0,
            espargos.AntennaOrientation.W: 90,
        }

        board_center_local = np.array([0.5, 1.5])

        placements = []
        for board_offset, (origin_r, origin_c, orientation) in boards_seen.items():
            rot_mat = orientation.rotation_matrix()
            board_center_combined = np.array([origin_r, origin_c]) + rot_mat @ board_center_local
            x = (board_center_combined[1] - center_c) * ANTENNA_SPACING
            y = -(board_center_combined[0] - center_r) * ANTENNA_SPACING
            z_rot = orientation_to_z_rot.get(orientation, 0)
            placements.append({"x": float(x), "y": float(y), "z_rot": float(z_rot)})

        return placements

    def _on_sphere(self, beam_map):
        # The display elevation increases upward, the CSI row axis downward.
        rows = beam_map.T[::-1]
        columns = np.arange(beam_map.shape[0])
        return np.stack([np.interp(x, columns, row) for x, row in zip(self._beam_columns, rows)])

    def _on_update_app_state(self, newconfig):
        self._drawn = None
        self.configChanged.emit()
        super()._on_update_app_state(newconfig)

    @PyQt6.QtCore.pyqtSlot()
    def updateRequest(self):
        if not hasattr(self, "backlog"):
            return
        # The pattern only changes with the backlog or the settings. Computing and uploading it on
        # every timer tick would keep a processor core busy for nothing.
        state = (self.backlog.version, self._preamble_format())
        if state == getattr(self, "_drawn", None):
            return
        self._drawn = state
        result = self.get_backlog_csi("rx_gain", "fft_gain", "rf_switch_state", allow_incomplete=True, return_format=True)
        if result is None:
            return
        csi_format, csi, rx_gain, fft_gain, routes = result
        csi = np.nan_to_num(espargos.wifi.processing.scale_csi_by_reported_gain(csi, rx_gain, fft_gain), nan=0.0)
        grid = direction_grid(self.n_rows, self.n_cols, SPHERE_AZIMUTH_STEPS + 1, SPHERE_ELEVATION_STEPS + 1, self._center_frequency(csi_format))
        beams = self.matched_beams(csi, routes, csi_format, grid)
        if beams is None:
            # Remove the previous pattern when the current measurements do
            # not constrain a bearing.
            empty = np.zeros_like(self.element_pattern)
            self.geometry.updatePattern(empty, self._power_colors(empty), False)
            return
        use_elem = self.appconfig.get("display", "element_pattern")
        scale = self.appconfig.get("display", "pattern_scale")
        bp = np.sqrt(self._on_sphere(beams.power))
        if use_elem:
            bp *= self.element_pattern

        mx = np.max(bp)
        bp_n = bp / mx if mx > 0 else bp

        if self.appconfig.get("display", "colors") == "delay":
            # Sum adjacent-tone correlations from each feed or H/V component.
            # Separate feeds can have independent phases.
            fields = beams.fields
            slopes = self._on_sphere(np.einsum("fuvk,fuvk->uv", fields[..., 1:], fields[..., :-1].conj()))
            # A delay of one sample rotates adjacent subcarriers by -2π / subcarrier count
            delays = -np.angle(slopes * np.sum(slopes).conj()) * fields.shape[-1] / (2 * np.pi)
            hsv = np.zeros((*bp.shape, 3))
            hsv[..., 0] = (np.clip(delays / self.appconfig.get("display", "max_delay"), 0, 1) + 1 / 3) % 1
            hsv[..., 1], hsv[..., 2] = 0.8, bp_n
            colors = matplotlib.colors.hsv_to_rgb(hsv)
        else:
            colors = self._power_colors(bp_n)

        self.geometry.updatePattern(bp_n * scale, colors, show_back=not use_elem)

    @staticmethod
    def _power_colors(v):
        colors = np.zeros(v.shape + (3,))
        lo = v < 0.5
        colors[lo, 0], colors[lo, 1] = v[lo] * 2, 1.0
        colors[~lo, 0], colors[~lo, 1] = 1.0, 1 - (v[~lo] - 0.5) * 2
        return colors

    @PyQt6.QtCore.pyqtProperty(bool, notify=configChanged)
    def showArray(self):
        return self.appconfig.get("display", "show_array")

    @PyQt6.QtCore.pyqtProperty(bool, notify=configChanged)
    def showAxes(self):
        return self.appconfig.get("display", "show_axes")

    @PyQt6.QtCore.pyqtProperty(list, constant=True)
    def boardPlacements(self):
        return self._board_placements

    @PyQt6.QtCore.pyqtProperty(str, constant=True)
    def arrayModelSource(self):
        return pathlib.Path(__file__).resolve().parent.as_uri() + "/array-3dmodel.glb"

    @PyQt6.QtCore.pyqtProperty(float, constant=True)
    def arrayModelScale(self):
        return ANTENNA_SCALING

    @PyQt6.QtCore.pyqtProperty("QVariant", constant=True)
    def arrayModelOriginOffset(self):
        # GLB origin is at board corner; offset to align with computed center
        return {"x": -1.0 * ANTENNA_SPACING, "y": -2.0 * ANTENNA_SPACING}


if __name__ == "__main__":
    app = EspargosDemoRadiationPattern3D(sys.argv)
    sys.exit(app.exec())

"""Physical board placements, antenna orientations and planar grid mapping."""

import enum

import numpy as np

from .constants import ANTENNA_SEPARATION, ANTENNAS_PER_BOARD, ANTENNAS_PER_ROW, ROWS_PER_BOARD


class AntennaOrientation(enum.Enum):
    """
    Orientation of a sub-array antenna in the combined array.
    Describes how the board-local coordinate system maps to the combined array coordinate system.
    The naming convention uses compass directions: the orientation indicates which direction the
    board's row axis (short axis of the 2x4 sub-array) points in the combined array.
    The N orientation corresponds to the "default" orientation of the board (4 antennas for azimuth, 2 for elevation),
    where the row axis points downwards and the column axis points to the right (typically used when mounted on tripod).
    """

    N = ((1, 0), (0, 1))  # board_row points down (+row), board_col points right (+col): 0° rotation
    E = ((0, 1), (-1, 0))  # board_row points right (+col), board_col points up (-row): 90° counterclockwise from the antenna face
    S = ((-1, 0), (0, -1))  # board_row points up (-row), board_col points left (-col): 180° rotation
    W = ((0, -1), (1, 0))  # board_row points left (-col), board_col points down (+row): 90° clockwise from the antenna face

    def __init__(self, stride_row, stride_col):
        self.stride_row = stride_row
        self.stride_col = stride_col

    def rotation_matrix(self) -> np.ndarray:
        """
        Returns the 2x2 rotation matrix that maps from the board-local coordinate system
        to the combined array coordinate system. This is the same as the stride matrix.
        """
        return np.array(
            [
                [self.stride_row[0], self.stride_col[0]],
                [self.stride_row[1], self.stride_col[1]],
            ],
            dtype=float,
        )


class AperturePose:
    """Rigid frame of a planar grid in a shared right-handed 3D coordinate system."""

    def __init__(self, position, column_direction, row_direction):
        for name, value in (("position", position), ("column_direction", column_direction), ("row_direction", row_direction)):
            vector = np.asarray(value)
            if vector.shape != (3,) or vector.dtype.kind not in "iuf" or not np.isfinite(vector).all():
                raise ValueError(f"{name} must contain three finite numbers")
            vector = vector.astype(float)
            if name != "position":
                scale = np.max(np.abs(vector))
                if scale == 0:
                    raise ValueError(f"{name} must be a nonzero direction")
                vector /= scale
                vector /= np.linalg.norm(vector)
            setattr(self, name, vector)
        if abs(self.column_direction @ self.row_direction) > 1e-6:
            raise ValueError("Aperture row and column directions must be perpendicular")

    @property
    def boresight(self) -> np.ndarray:
        return np.cross(self.row_direction, self.column_direction)


class ArrayGeometry:
    """One planar grid indexed into the pool's board-ordered antenna data."""

    def __init__(self, hosts, placements=None, pose=None):
        self.hosts = list(hosts)
        self.pose = pose
        self.indices = self.orientations = None
        if placements is None:
            if len(hosts) != 1:
                return
            placements = {0: {"top_left": [0, 0]}}
        tiles = []
        rows = cols = 0
        local = np.arange(ANTENNAS_PER_BOARD).reshape(ROWS_PER_BOARD, ANTENNAS_PER_ROW)
        rotations = (AntennaOrientation.N, AntennaOrientation.W, AntennaOrientation.S, AntennaOrientation.E)
        for index, placement in placements.items():
            host = self.hosts[index]
            if not isinstance(placement, dict) or placement.keys() - {"top_left", "rotation_deg"}:
                raise ValueError(f"{host}: expected top_left and optional rotation_deg")
            corner = placement.get("top_left")
            if not isinstance(corner, (list, tuple)) or len(corner) != 2 or any(type(v) is not int or v < 0 for v in corner):
                raise ValueError(f"{host}: top_left must contain two nonnegative grid coordinates")
            row, col = corner
            angle = placement.get("rotation_deg", 0)
            if type(angle) is not int or angle not in (0, 90, 180, 270):
                raise ValueError(f"{host}: rotation_deg must be 0, 90, 180 or 270")
            tile = index * local.size + np.rot90(local, -(angle // 90))
            bottom, right = row + tile.shape[0], col + tile.shape[1]
            rows, cols = max(rows, bottom), max(cols, right)
            tiles.append((host, np.s_[row:bottom, col:right], tile, rotations[angle // 90]))
        self.indices = np.full((rows, cols), -1, dtype=int)
        self.orientations = np.full((rows, cols), None, dtype=object)
        for host, region, tile, orientation in tiles:
            if np.any(self.indices[region] >= 0):
                raise ValueError(f"{host}: board footprint overlaps another board")
            self.indices[region] = tile
            self.orientations[region] = orientation

    def world_positions(self) -> np.ndarray:
        """World coordinates in metres by grid cell, with NaN in empty cells."""
        if self.pose is None:
            raise ValueError("This aperture has no world pose")
        row, col = np.indices(self.indices.shape)
        xyz = self.pose.position + ANTENNA_SEPARATION * (row[..., None] * self.pose.row_direction + col[..., None] * self.pose.column_direction)
        xyz[~self.occupancy_mask] = np.nan
        return xyz

    def world_axes(self) -> np.ndarray:
        """Per-cell world unit vectors for board column, row and outward boresight."""
        if self.pose is None:
            raise ValueError("This aperture has no world pose")
        axes = np.full((*self.indices.shape, 3, 3), np.nan)
        panel_axes = np.stack((self.pose.row_direction, self.pose.column_direction))
        for orientation in AntennaOrientation:
            axes[self.orientations == orientation] = [orientation.stride_col @ panel_axes, orientation.stride_row @ panel_axes, self.pose.boresight]
        return axes

    @property
    def occupancy_mask(self) -> np.ndarray | None:
        """Occupied grid cells, or None when board placements are unknown."""
        return None if self.indices is None else self.indices >= 0

    def to_grid(self, data, *, fill=None) -> np.ndarray:
        """Place (samples, boards, rows, columns, ...) data on the physical grid.

        Gaps are masked by default. Supply fill=0 for a spatial FFT aperture.
        """
        antennas = self._board_data(data)
        return _to_grid(self.indices, antennas, fill=fill)

    def in_grid_order(self, data) -> np.ndarray:
        """Return (samples, antennas, ...) in row-major order, skipping empty cells."""
        antennas = self._board_data(data)
        return antennas[:, self.indices[self.occupancy_mask]]

    def _board_data(self, data):
        if self.indices is None:
            raise ValueError("Grid mapping requires board placements")
        data = np.asanyarray(data)
        if data.shape[1:4] != (len(self.hosts), ROWS_PER_BOARD, ANTENNAS_PER_ROW):
            raise ValueError("Expected data with axes (samples, boards, rows, columns, ...)")
        return data.reshape(len(data), len(self.hosts) * ANTENNAS_PER_BOARD, *data.shape[4:])

    def positions(self, boards) -> np.ndarray:
        """Outward-looking x/y coordinates, indexed by board and antenna ID."""
        if self.indices is None:
            raise ValueError("Beam steering across boards requires antenna positions; use Pool.from_config()")
        rows, cols = self.indices.shape
        grid_rows, grid_cols = np.indices(self.indices.shape)
        return self._by_sensor(boards, np.stack(((cols - 1) / 2 - grid_cols, (rows - 1) / 2 - grid_rows), axis=-1) * ANTENNA_SEPARATION)

    def sensor_world_positions(self, boards) -> np.ndarray:
        """World coordinates in metres, indexed by board and antenna ID. NaN for boards outside this aperture."""
        return self._by_sensor(boards, self.world_positions())

    def _by_sensor(self, boards, cells):
        """Reorder one value per grid cell to (board, antenna ID), with NaN where this aperture has no antenna."""
        occupied = self.occupancy_mask
        flat = np.full((len(self.hosts) * ANTENNAS_PER_BOARD, cells.shape[-1]), np.nan)
        flat[self.indices[occupied]] = cells[occupied]
        by_board = flat.reshape(len(self.hosts), ROWS_PER_BOARD, ANTENNAS_PER_ROW, cells.shape[-1])
        return np.array([[by_board[i][board.revision.sensor_index_to_row_col(a)] for a in range(ANTENNAS_PER_BOARD)] for i, board in enumerate(boards)])


def _to_grid(indices, antennas, *, fill=None):
    occupied = indices >= 0
    if occupied.all():
        return antennas[:, indices]
    shape = (len(antennas), *indices.shape, *antennas.shape[2:])
    if fill is None:
        grid = np.ma.masked_all(shape, dtype=antennas.dtype)
        grid.data.fill(np.nan if np.issubdtype(antennas.dtype, np.inexact) else 0)
    else:
        grid = np.full(shape, fill, dtype=antennas.dtype)
    grid[:, occupied] = antennas[:, indices[occupied]]
    return grid

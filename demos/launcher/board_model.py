"""The 3D model of an ESPARGOS One, prepared for Qt Quick 3D.

Reading the file here instead of with Qt's RuntimeLoader avoids the optional
Assimp plugin and lets the launcher colour every board on its own.
"""

import json
from pathlib import Path
import struct

import numpy as np
from PyQt6.QtGui import QVector3D
from PyQt6.QtQuick3D import QQuick3DGeometry

MODEL = Path(__file__).resolve().parents[1] / "wifi" / "radiation-pattern-3d" / "array-3dmodel.glb"

_TYPES = {5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_WIDTHS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3}


def _rotation(quaternion):
    x, y, z, w = np.array(quaternion) / np.linalg.norm(quaternion)
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    )


def read_model(path=MODEL):
    """Return {"case": mesh, "board": mesh, "texture": PNG bytes}.

    A mesh holds positions in mm, normals, texture coordinates (or None) and
    triangle indices. The origin is in the middle of the antenna face, which looks along +z.
    The first antenna is at the top left, the tripod mount at the bottom.
    """
    data = path.read_bytes()
    length = struct.unpack_from("<I", data, 12)[0]
    document, binary = json.loads(data[20 : 20 + length]), data[28 + length :]

    def view(index):
        entry = document["bufferViews"][index]
        return binary[entry.get("byteOffset", 0) :][: entry["byteLength"]]

    def accessor(index):
        entry = document["accessors"][index]
        width = _WIDTHS[entry["type"]]
        values = np.frombuffer(view(entry["bufferView"]), _TYPES[entry["componentType"]], entry["count"] * width, entry.get("byteOffset", 0))
        return values.reshape(-1, width)

    result = {"texture": view(document["images"][0]["bufferView"])}
    for node in document["nodes"]:
        primitive = document["meshes"][node["mesh"]]["primitives"][0]
        attributes = primitive["attributes"]
        scale = np.array(node.get("scale", (1, 1, 1)))
        rotation = _rotation(node.get("rotation", (0, 0, 0, 1)))
        positions = (accessor(attributes["POSITION"]) * scale) @ rotation.T + node.get("translation", (0, 0, 0))
        normals = (accessor(attributes["NORMAL"]) / scale) @ rotation.T
        # The file has its corner in the origin and the antennas towards -y. It is upside down, with the tripod mount at the top.
        positions = np.stack([120 - positions[:, 0] * 1000, 60 - positions[:, 2] * 1000, -positions[:, 1] * 1000], axis=1)
        normals = np.stack([-normals[:, 0], -normals[:, 2], -normals[:, 1]], axis=1)
        normals /= np.linalg.norm(normals, axis=1, keepdims=True)
        coordinates = None
        if "TEXCOORD_0" in attributes:
            coordinates = accessor(attributes["TEXCOORD_0"]) * (1, -1) + (0, 1)  # Qt counts from the bottom
        result["case" if coordinates is None else "board"] = positions, normals, coordinates, accessor(primitive["indices"]).ravel()
    return result


class MeshGeometry(QQuick3DGeometry):
    def __init__(self, mesh, parent=None):
        super().__init__(parent)
        positions, normals, coordinates, indices = mesh
        Attribute = QQuick3DGeometry.Attribute
        columns = [(Attribute.Semantic.PositionSemantic, positions), (Attribute.Semantic.NormalSemantic, normals)]
        if coordinates is not None:
            columns.append((Attribute.Semantic.TexCoordSemantic, coordinates))
        offset = 0
        for semantic, values in columns:
            self.addAttribute(semantic, offset, Attribute.ComponentType.F32Type)
            offset += 4 * values.shape[1]
        self.addAttribute(Attribute.Semantic.IndexSemantic, 0, Attribute.ComponentType.U32Type)
        self.setStride(offset)
        self.setPrimitiveType(QQuick3DGeometry.PrimitiveType.Triangles)
        self.setVertexData(np.hstack([values for _, values in columns]).astype(np.float32).tobytes())
        self.setIndexData(indices.astype(np.uint32).tobytes())
        self.setBounds(QVector3D(*map(float, positions.min(axis=0))), QVector3D(*map(float, positions.max(axis=0))))

"""Compile the HLSL embedded in the demo assets as Direct3D 11 would."""

from pathlib import Path
import subprocess
import sys

import pytest

DEMOS = Path(__file__).resolve().parents[1] / "demos"


@pytest.mark.skipif(sys.platform != "win32", reason="requires the Windows SDK")
@pytest.mark.parametrize("asset", sorted(DEMOS.rglob("*.qsb")), ids=lambda path: path.relative_to(DEMOS).as_posix())
def test_direct3d_shader(asset, tmp_path):
    from PyQt6.QtGui import QShader
    from windows_sdk import windows_tool

    shader = QShader.fromSerialized(asset.read_bytes())
    assert shader.isValid()
    profile = {QShader.Stage.VertexStage: "vs_5_0", QShader.Stage.FragmentStage: "ps_5_0"}[shader.stage()]
    variants = [key for key in shader.availableShaders() if key.source() == QShader.Source.HlslShader and key.sourceVersion().version() == 50]
    assert variants, "Missing HLSL shader model 5.0"
    fxc, env = windows_tool("fxc.exe")
    for key in variants:
        code = shader.shader(key)
        source = tmp_path / "shader.hlsl"
        source.write_bytes(bytes(code.shader()))
        entry = bytes(code.entryPoint()).decode()
        subprocess.run([fxc, "/nologo", "/T", profile, "/E", entry, "/Fo", str(tmp_path / "shader.cso"), str(source)], env=env, check=True)

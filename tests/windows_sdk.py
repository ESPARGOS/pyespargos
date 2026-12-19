from functools import lru_cache
import os
from pathlib import Path
import shutil
import subprocess


@lru_cache
def windows_tool(name):
    """Find the x64 compiler in an ordinary Windows terminal as well as a developer prompt."""
    if executable := shutil.which(name):
        return executable, None
    vswhere = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    tools = subprocess.check_output([str(vswhere), "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath", "-utf8"], encoding="utf-8").strip()
    if not tools:
        raise RuntimeError("Install the MSVC x64/x86 build tools and Windows SDK as described in README.md")
    # Keep environment changes local to the compiler subprocess.
    output = subprocess.check_output(["cmd.exe", "/d", "/u", "/c", "vcvars64.bat >nul && set"], cwd=Path(tools) / "VC/Auxiliary/Build", encoding="utf-16-le")
    env = {}
    for line in output.splitlines():
        key, sep, value = line.partition("=")
        if key and sep:
            env[key.upper()] = value
    # CreateProcess resolves executables before applying the child environment.
    executable = shutil.which(name, path=env["PATH"])
    if not executable:
        raise RuntimeError(f"Cannot find {name} in the MSVC developer environment")
    return executable, env

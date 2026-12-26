"""Packs the launcher and the demos with their own Python, for computers without one.

    python packaging/bundle.py pyespargos-….whl OUTPUT

Linux: an AppImage, which needs patchelf and the X11 libraries below. Build it on an
old distribution, because it does not run on older ones than that.
Windows: a ZIP file to run in place and an installer, which need a C compiler and
Inno Setup.
"""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "ESPARGOS Launcher"
PYTHON = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-{}-install_only_stripped.tar.gz"
DOWNLOADS = {
    "Windows": {"python": (PYTHON.format("x86_64-pc-windows-msvc"), "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932")},
    "Linux": {
        "python": (PYTHON.format("x86_64-unknown-linux-gnu"), "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7"),
        "appimagetool": ("https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage", "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"),
        "runtime": ("https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64", "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"),
    },
}

# What the demos do not use, relative to the folder of Python
UNUSED_PYTHON = ["include", "share", "tcl", "Scripts", "libs"]
UNUSED_LIBRARY = ["ensurepip", "idlelib", "lib2to3", "test", "tkinter", "turtledemo", "site-packages/pip"]
UNUSED_LIBRARY_PATTERNS = ["config-3.13-*", "site-packages/pip-*", "site-packages/matplotlib/mpl-data/sample_data", "site-packages/**/tests"]
UNUSED_QT = """
    Bluetooth Designer Help Nfc Pdf PdfQuick PdfWidgets Positioning PositioningQuick Quick3DPhysics Quick3DPhysicsHelpers Quick3DSpatialAudio
    RemoteObjects RemoteObjectsQml Sensors SensorsQuick SerialPort SpatialAudio Sql TextToSpeech WebChannel WebChannelQuick WebSockets
""".split()
UNUSED_QT_PLUGINS = "designer geometryloaders help position qmllint qmlls qmltooling renderers renderplugins sceneparsers scxmldatamodel sensors sqldrivers texttospeech imageformats/*pdf*".split()
UNUSED_QML = "QtBluetooth QtNfc QtPositioning QtQuick/Pdf QtQuick/Scene2D QtQuick/Scene3D QtQuick3D/Physics QtQuick3D/SpatialAudio QtRemoteObjects QtSensors QtTest QtTextToSpeech QtWebChannel QtWebSockets".split()

# Qt needs these on X11, and not even Ubuntu installs all of them. GTK also works with this libxkbcommon, which has to match its -x11 part.
X11_LIBRARIES = "libxcb-cursor.so.0 libxcb-icccm.so.4 libxcb-image.so.0 libxcb-keysyms.so.1 libxcb-render-util.so.0 libxcb-util.so.1 libxcb-xkb.so.1 libxkbcommon.so.0 libxkbcommon-x11.so.0".split()


def download(name, folder):
    url, checksum = DOWNLOADS[platform.system()][name]
    file = folder / checksum[:16]
    if not file.exists():
        # Unlike Python, curl knows the certificates of a new Windows installation
        data = subprocess.run(["curl", "-sSfL", "--retry", "3", url], check=True, stdout=subprocess.PIPE).stdout
        if hashlib.sha256(data).hexdigest() != checksum:
            raise SystemExit(f"{url} has changed")
        file.write_bytes(data)
    return file


def remove(folder, *patterns):
    for pattern in patterns:
        for path in list(folder.glob(pattern)):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)


def install_python(folder, wheel, downloads):
    """A Python in ``folder`` with the launcher, the demos and all that they need. Returns its executable."""
    with tarfile.open(download("python", downloads)) as archive:
        archive.extractall(folder.parent, filter="data")  # contains the directory "python"
    windows = platform.system() == "Windows"
    executable = folder / ("python.exe" if windows else "bin/python3.13")
    library = folder / ("Lib" if windows else "lib/python3.13")
    environment = {name: value for name, value in os.environ.items() if not name.startswith(("PYTHON", "PIP_"))}
    subprocess.run([executable, "-I", "-m", "pip", "install", "--no-compile", "--no-warn-script-location", "--disable-pip-version-check", "--only-binary=:all:", f"{wheel}[demos]"], env=environment, check=True)

    remove(folder, *UNUSED_PYTHON)
    remove(library, *UNUSED_LIBRARY, *UNUSED_LIBRARY_PATTERNS)
    bindings = library / "site-packages/PyQt6"
    qt = bindings / "Qt6"
    for module in UNUSED_QT:
        remove(bindings, f"Qt{module}.*")
        remove(qt, f"lib/libQt6{module}.so*", f"bin/Qt6{module}.dll")
    remove(bindings, "bindings", "uic", "lupdate")
    remove(qt, "qsci", "translations", *(f"plugins/{name}" for name in UNUSED_QT_PLUGINS), *(f"qml/{module}" for module in UNUSED_QML))
    # The folder can be read-only, and files that are copied or unpacked get new dates
    subprocess.run([executable, "-I", "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash", library], check=True)
    return executable


def write_licenses(executable, file):
    """What the package contains, with the licenses. Their texts are next to each package."""
    script = (
        "from importlib.metadata import distributions\n"
        "for d in sorted(distributions(), key=lambda d: d.name.lower()):\n"
        "    m = d.metadata\n"
        "    names = [c.split(' :: ')[-1] for c in m.get_all('Classifier', []) if c.startswith('License')]\n"
        "    text = m['License-Expression'] or ', '.join(names) or (m['License'] or 'see the package').splitlines()[0]\n"
        "    page = m['Home-page'] or next(iter(m.get_all('Project-URL', [])), '').split(', ')[-1]\n"
        "    print(f'{d.name} {d.version}: {text}, {page}')\n"
    )
    packages = subprocess.run([executable, "-I", "-c", script], check=True, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout
    file.write_text(
        "pyespargos, the launcher and the demos are free software under the GNU Lesser General Public License, version 3 or later:\n"
        "https://github.com/ESPARGOS/pyespargos\n\n"
        "This package also contains Python (https://www.python.org, PSF license) and the packages below. PyQt6 is licensed under\n"
        "the GNU General Public License, version 3, which therefore applies to this package as a whole. The texts of the licenses\n"
        "are in the *.dist-info directories.\n\n" + packages,
        encoding="utf-8",
    )


def render_icon(executable, file):
    """The icon of the launcher as PNG or ICO."""
    script = (
        "import sys\n"
        "from PyQt6 import QtCore, QtGui, QtSvg\n"
        "app = QtGui.QGuiApplication(sys.argv)\n"
        "image = QtGui.QImage(256, 256, QtGui.QImage.Format.Format_ARGB32)\n"
        "image.fill(0)\n"
        "painter = QtGui.QPainter(image)\n"
        "QtSvg.QSvgRenderer(sys.argv[1]).render(painter)\n"
        "painter.end()\n"
        "image.save(sys.argv[2] + '.png')\n"
        "from PIL import Image\n"
        "image = Image.open(sys.argv[2] + '.png')\n"
        "options = dict(sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)], bitmap_format='bmp') if sys.argv[2].endswith('.ico') else {}\n"
        "image.save(sys.argv[2], **options)\n"
    )
    subprocess.run([executable, "-I", "-c", script, HERE.parent / "demos/launcher/icon.svg", file], check=True, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    file.with_name(file.name + ".png").unlink()


def bundle_linux(wheel, version, output, work):
    folder = work / "AppDir"
    folder.mkdir()
    executable = install_python(folder / "python", wheel, work.parent / "downloads")
    libraries = subprocess.run(["/sbin/ldconfig", "-p"], check=True, capture_output=True, text=True).stdout
    qt = next(folder.glob("python/lib/python*/site-packages/PyQt6/Qt6/lib"))
    for name in X11_LIBRARIES:
        found = next((line.split(" => ")[1] for line in libraries.splitlines() if line.split() and line.split()[0] == name and "x86-64" in line), None)
        if found is None:
            raise SystemExit(f"Install the package that contains {name}")
        shutil.copy(found, qt / name)
        subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", qt / name], check=True)  # they need each other
    write_licenses(executable, folder / "LICENSES.txt")
    render_icon(executable, folder / "espargos-launcher.png")
    for name in ("AppRun", "espargos-launcher.desktop"):
        shutil.copy(HERE / "linux" / name, folder / name)
    (folder / "AppRun").chmod(0o755)

    tool = work / "appimagetool"
    shutil.copy(download("appimagetool", work.parent / "downloads"), tool)
    tool.chmod(0o755)
    file = output / "ESPARGOS-Launcher-x86_64.AppImage"
    subprocess.run(
        [
            tool,
            "--appimage-extract-and-run",
            "--no-appstream",
            "--runtime-file",
            download("runtime", work.parent / "downloads"),
            "--comp",
            "zstd",
            *(f"--mksquashfs-opt={option}" for option in ("-Xcompression-level", "19", "-b", "1M", "-quiet")),
            folder,
            file,
        ],
        check=True,
        env={**os.environ, "ARCH": "x86_64", "VERSION": version},
    )


def bundle_windows(wheel, version, output, work):
    folder = work / NAME
    folder.mkdir()
    executable = install_python(folder / "python", wheel, work.parent / "downloads")
    write_licenses(executable, folder / "Licenses.txt")
    render_icon(executable, work / "launcher.ico")

    for name in ("launcher.c", "launcher.rc", "launcher.manifest"):
        shutil.copy(HERE / "windows" / name, work / name)
    numbers = ",".join([*version.split(".")[:3], "0"])
    locate = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/Installer/vswhere.exe"
    studio = subprocess.run([locate, "-latest", "-products", "*", "-property", "installationPath"], check=True, capture_output=True, text=True).stdout.strip()
    (work / "compile.bat").write_text(
        f'call "{studio}\\VC\\Auxiliary\\Build\\vcvars64.bat" || exit /b 1\n'
        f'rc /nologo /dVERSION_NUMBERS={numbers} /dVERSION_TEXT=\\"{version}\\" launcher.rc || exit /b 1\n'
        f'cl /nologo /O1 /MT /W4 /WX launcher.c launcher.res "/Fe{folder / NAME}.exe" /link /SUBSYSTEM:WINDOWS user32.lib || exit /b 1\n'
    )
    subprocess.run(["cmd", "/c", "compile.bat"], cwd=work, check=True)

    shutil.make_archive(output / "ESPARGOS-Launcher-Windows", "zip", work, NAME)
    compiler = shutil.which("iscc") or Path(os.environ["ProgramFiles(x86)"]) / "Inno Setup 6/ISCC.exe"
    subprocess.run([compiler, "/Qp", f"/DVersion={version}", f"/DSource={folder}", f"/DIcon={work / 'launcher.ico'}", f"/O{output}", HERE / "windows/installer.iss"], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("wheel", type=Path, help="Wheel of pyespargos for this platform")
    parser.add_argument("output", type=Path, help="Directory for the packages")
    arguments = parser.parse_args()
    wheel, output = arguments.wheel.resolve(strict=True), arguments.output.resolve()
    bundle = {"Linux": bundle_linux, "Windows": bundle_windows}.get(platform.system())
    if bundle is None or platform.machine() not in ("x86_64", "AMD64"):
        raise SystemExit("Only for Linux and Windows on x86-64")
    work = output / "work"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    (output / "downloads").mkdir(exist_ok=True)
    bundle(wheel, wheel.name.split("-")[1], output, work)
    for file in sorted(output.glob("ESPARGOS-*")):
        print(f"{file.name}: {file.stat().st_size / 1e6:.0f} MB")


if __name__ == "__main__":
    sys.exit(main())

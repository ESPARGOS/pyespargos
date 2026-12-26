"""Packs the launcher and the demos with their own Python, for computers without one.

    python packaging/bundle.py pyespargos-….whl OUTPUT

Linux: an AppImage, which needs patchelf and the X11 libraries below. Build it on an
old distribution, because it does not run on older ones than that.
Windows: a ZIP file to run in place and an installer, which need a C compiler and
Inno Setup.
macOS: a disk image with an app for the processor of this computer, which needs the
command line tools of Xcode. An Intel Mac also makes the one for Apple Silicon, but
cannot run it. The apps are not signed by a developer known to Apple.
"""

import argparse
import hashlib
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "ESPARGOS Launcher"
PYTHON = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-{}-install_only_stripped.tar.gz"
DOWNLOADS = {
    "Windows-AMD64": {"python": (PYTHON.format("x86_64-pc-windows-msvc"), "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932")},
    "Darwin-arm64": {"python": (PYTHON.format("aarch64-apple-darwin"), "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8")},
    "Darwin-x86_64": {"python": (PYTHON.format("x86_64-apple-darwin"), "f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0")},
    "Linux-x86_64": {
        "python": (PYTHON.format("x86_64-unknown-linux-gnu"), "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7"),
        "appimagetool": ("https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage", "ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"),
        "runtime": ("https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64", "2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"),
    },
    "Linux-aarch64": {
        "python": (PYTHON.format("aarch64-unknown-linux-gnu"), "6ba18019c976442543df14609e3c8d32943a85dff417900cea3fc9290a61748d"),
        "appimagetool": ("https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-aarch64.AppImage", "f0837e7448a0c1e4e650a93bb3e85802546e60654ef287576f46c71c126a9158"),
        "runtime": ("https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-aarch64", "00cbdfcf917cc6c0ff6d3347d59e0ca1f7f45a6df1a428a0d6d8a78664d87444"),
    },
}

PLATFORM = f"{platform.system()}-{platform.machine()}"
MACOS = (14, 4)  # the oldest version that Qt supports

# What the demos do not use, relative to the folder of Python
UNUSED_PYTHON = ["include", "share", "tcl", "Scripts", "libs", "lib/*tcl[0-9]*", "lib/tk[0-9]*", "lib/thread[0-9]*", "lib/pkgconfig"]
UNUSED_LIBRARY = ["ensurepip", "idlelib", "lib2to3", "test", "tkinter", "turtledemo", "site-packages/pip", "site-packages/bin", "site-packages/share"]
UNUSED_LIBRARY_PATTERNS = ["config-3.13-*", "lib-dynload/_tkinter.*", "site-packages/pip-*", "site-packages/matplotlib/mpl-data/sample_data", "site-packages/**/tests"]
UNUSED_QT = """
    Bluetooth Designer Help Nfc Pdf PdfQuick PdfWidgets Positioning PositioningQuick Quick3DPhysics Quick3DPhysicsHelpers Quick3DSpatialAudio
    RemoteObjects RemoteObjectsQml Sensors SensorsQuick SerialPort SpatialAudio Sql TextToSpeech WebChannel WebChannelQuick WebSockets
""".split()
UNUSED_QT_PLUGINS = "designer geometryloaders help permissions position qmllint qmlls qmltooling renderers renderplugins sceneparsers scxmldatamodel sensors sqldrivers texttospeech webview imageformats/*pdf*".split()
UNUSED_QML = "QtBluetooth QtNfc QtPositioning QtQuick/Pdf QtQuick/Scene2D QtQuick/Scene3D QtQuick3D/Physics QtQuick3D/SpatialAudio QtRemoteObjects QtSensors QtTest QtTextToSpeech QtWebChannel QtWebSockets".split()

# Qt needs these on X11, and not even Ubuntu installs all of them. GTK also works with this libxkbcommon, which has to match its -x11 part.
X11_LIBRARIES = "libxcb-cursor.so.0 libxcb-icccm.so.4 libxcb-image.so.0 libxcb-keysyms.so.1 libxcb-render-util.so.0 libxcb-util.so.1 libxcb-xkb.so.1 libxkbcommon.so.0 libxkbcommon-x11.so.0".split()


def download(name, output, target=PLATFORM):
    url, checksum = DOWNLOADS[target][name]
    file = output / "downloads" / checksum[:16]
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


def unpack_python(folder, output, target=PLATFORM):
    """Returns the executable and the library."""
    with tarfile.open(download("python", output, target)) as archive:
        archive.extractall(folder.parent, filter="data")  # contains the directory "python"
    windows = platform.system() == "Windows"
    return folder / ("python.exe" if windows else "bin/python3.13"), folder / ("Lib" if windows else "lib/python3.13")


def install_python(folder, wheel, output, target=PLATFORM):
    """A Python in ``folder`` with the launcher, the demos and all that they need. Returns an executable of the same version for this computer, and the packages."""
    executable, library = unpack_python(folder, output, target)
    options = []
    if target != PLATFORM:
        # Pip can also select packages for another processor
        host = output / "work/host"
        host.mkdir()
        executable, _ = unpack_python(host / "python", output)
        system = f"macosx_{MACOS[0]}_0_{target.split('-')[1]}"
        options = ["--target", library / "site-packages", "--platform", system, "--python-version", "3.13", "--implementation", "cp", "--abi", "cp313", "--abi", "abi3", "--abi", "none"]
    environment = {name: value for name, value in os.environ.items() if not name.startswith(("PYTHON", "PIP_"))}
    subprocess.run([executable, "-I", "-m", "pip", "install", "--no-compile", "--no-warn-script-location", "--disable-pip-version-check", "--only-binary=:all:", *options, f"{wheel}[demos]"], env=environment, check=True)

    remove(folder, *UNUSED_PYTHON)
    remove(library, *UNUSED_LIBRARY, *UNUSED_LIBRARY_PATTERNS)
    bindings = library / "site-packages/PyQt6"
    qt = bindings / "Qt6"
    for module in UNUSED_QT:
        remove(bindings, f"Qt{module}.*")
        remove(qt, f"lib/libQt6{module}.so*", f"bin/Qt6{module}.dll", f"lib/Qt{module}.framework")
    remove(bindings, "bindings", "uic", "lupdate")
    remove(qt, "qsci", "translations", *(f"plugins/{name}" for name in UNUSED_QT_PLUGINS), *(f"qml/{module}" for module in UNUSED_QML))
    (folder / "espargos-launcher-package").write_text("Tells the launcher where its updates are\n")
    # The folder can be read-only, and files that are copied or unpacked get new dates
    subprocess.run([executable, "-I", "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash", library], check=True)
    return executable, library / "site-packages"


def write_licenses(executable, packages, file):
    """What the package contains, with the licenses. Their texts are next to each package."""
    script = (
        "import sys\n"
        "from importlib.metadata import distributions\n"
        "for d in sorted(distributions(path=sys.argv[1:]), key=lambda d: d.name.lower()):\n"
        "    m = d.metadata\n"
        "    names = [c.split(' :: ')[-1] for c in m.get_all('Classifier', []) if c.startswith('License')]\n"
        "    text = m['License-Expression'] or ', '.join(names) or (m['License'] or 'see the package').splitlines()[0]\n"
        "    page = m['Home-page'] or next(iter(m.get_all('Project-URL', [])), '').split(', ')[-1]\n"
        "    print(f'{d.name} {d.version}: {text}, {page}')\n"
    )
    names = subprocess.run([executable, "-I", "-c", script, packages], check=True, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}).stdout
    file.write_text(
        "pyespargos, the launcher and the demos are free software under the GNU Lesser General Public License, version 3 or later:\n"
        "https://github.com/ESPARGOS/pyespargos\n\n"
        "This package also contains Python (https://www.python.org, PSF license) and the packages below. PyQt6 is licensed under\n"
        "the GNU General Public License, version 3, which therefore applies to this package as a whole. The texts of the licenses\n"
        "are in the *.dist-info directories.\n\n" + names,
        encoding="utf-8",
    )


def render_icon(executable, file):
    """The icon of the launcher as PNG, ICO or ICNS."""
    script = (
        "import sys\n"
        "from PyQt6 import QtCore, QtGui, QtSvg\n"
        "app = QtGui.QGuiApplication(sys.argv)\n"
        "macos = sys.argv[2].endswith('.icns')\n"
        "size, margin = (1024, 100) if macos else (256, 0)\n"  # icons on macOS have a margin
        "image = QtGui.QImage(size, size, QtGui.QImage.Format.Format_ARGB32)\n"
        "image.fill(0)\n"
        "painter = QtGui.QPainter(image)\n"
        "QtSvg.QSvgRenderer(sys.argv[1]).render(painter, QtCore.QRectF(margin, margin, size - 2 * margin, size - 2 * margin))\n"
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
    executable, packages = install_python(folder / "python", wheel, output)
    libraries = subprocess.run(["/sbin/ldconfig", "-p"], check=True, capture_output=True, text=True).stdout
    machine = platform.machine()
    processor = {"x86_64": "x86-64", "aarch64": "AArch64"}[machine]
    qt = packages / "PyQt6/Qt6/lib"
    for name in X11_LIBRARIES:
        found = next((line.split(" => ")[1] for line in libraries.splitlines() if line.split() and line.split()[0] == name and processor in line), None)
        if found is None:
            raise SystemExit(f"Install the package that contains {name}")
        shutil.copy(found, qt / name)
        subprocess.run(["patchelf", "--set-rpath", "$ORIGIN", qt / name], check=True)  # they need each other
    write_licenses(executable, packages, folder / "LICENSES.txt")
    render_icon(executable, folder / "espargos-launcher.png")
    for name in ("AppRun", "espargos-launcher.desktop"):
        shutil.copy(HERE / "linux" / name, folder / name)
    (folder / "AppRun").chmod(0o755)

    tool = work / "appimagetool"
    shutil.copy(download("appimagetool", output), tool)
    tool.chmod(0o755)
    file = output / f"ESPARGOS-Launcher-{machine}.AppImage"
    subprocess.run(
        [
            tool,
            "--appimage-extract-and-run",
            "--no-appstream",
            "--runtime-file",
            download("runtime", output),
            "--comp",
            "zstd",
            *(f"--mksquashfs-opt={option}" for option in ("-Xcompression-level", "19", "-b", "1M", "-quiet")),
            folder,
            file,
        ],
        check=True,
        env={**os.environ, "ARCH": machine, "VERSION": version},
    )


def bundle_windows(wheel, version, output, work):
    folder = work / NAME
    folder.mkdir()
    executable, packages = install_python(folder / "python", wheel, output)
    write_licenses(executable, packages, folder / "Licenses.txt")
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


def check_libraries(folder, machine):
    """Pip selects packages for the macOS of this computer, which can be newer than what the app promises. The app for the other processor is not even tested here."""
    libraries = [file for pattern in ("*.so", "*.dylib", "*.framework/Versions/A/Qt*") for file in folder.rglob(pattern)]
    commands = subprocess.run(["otool", "-arch", machine, "-l", *libraries], check=True, capture_output=True, text=True).stdout
    versions = {tuple(map(int, version.split("."))) for version in re.findall(r"^ +minos ([\d.]+)$", commands, re.MULTILINE)}
    if not versions or max(versions) > MACOS:
        raise SystemExit(f"The libraries need macOS {max(versions, default='?')}")
    for library in libraries:
        subprocess.run(["lipo", library, "-verify_arch", machine], check=True)
    if machine == "arm64":  # these Macs do not load anything without a signature
        subprocess.run(["codesign", "--verify", "--ignore-resources", "--architecture", machine, *libraries], check=True)


def bundle_macos(wheel, version, output, work):
    icon = work / "launcher.icns"
    machines = {"arm64": ["arm64"], "x86_64": ["x86_64", "arm64"]}[platform.machine()]
    for machine in machines:
        (work / machine).mkdir()
        bundle_app(wheel, version, output, work / machine, machine, icon)


def bundle_app(wheel, version, output, work, machine, icon):
    target = f"Darwin-{machine}"
    image = work / "image"
    app = image / f"{NAME}.app"
    resources = app / "Contents/Resources"
    programs = app / "Contents/MacOS"
    resources.mkdir(parents=True)
    programs.mkdir()
    executable, packages = install_python(resources / "python", wheel, output, target)
    check_libraries(resources / "python", machine)
    write_licenses(executable, packages, resources / "Licenses.txt")
    if not icon.exists():
        render_icon(executable, icon)
    shutil.copy(icon, resources / "launcher.icns")

    with tarfile.open(download("python", output, target)) as archive:
        archive.extractall(work, [member for member in archive if member.name.startswith("python/include/")], filter="data")
    subprocess.run(
        [
            *("clang", "-arch", machine, "-Os", "-Wall", "-Wextra", "-Werror", f"-mmacosx-version-min={MACOS[0]}.{MACOS[1]}"),
            *("-I", work / "python/include/python3.13", HERE / "macos/launcher.c", "-o", programs / NAME),
            *("-L", resources / "python/lib", "-lpython3.13", "-Wl,-rpath,@executable_path/../Resources/python/lib", "-framework", "CoreFoundation"),
        ],
        check=True,
    )
    (programs / "python").symlink_to(NAME)
    remove(resources / "python", "bin")

    with open(app / "Contents/Info.plist", "wb") as file:
        plistlib.dump(
            {
                "CFBundleExecutable": NAME,
                "CFBundleIconFile": "launcher.icns",
                "CFBundleIdentifier": "net.espargos.launcher",
                "CFBundleInfoDictionaryVersion": "6.0",
                "CFBundleName": NAME,
                "CFBundlePackageType": "APPL",
                "CFBundleShortVersionString": version,
                "CFBundleVersion": version,
                "LSMinimumSystemVersion": f"{MACOS[0]}.{MACOS[1]}",
                "NSCameraUseContinuityCameraDeviceType": True,  # an iPhone
                "NSCameraUsageDescription": "Some demos show the received signals on top of the camera image.",
                "NSHighResolutionCapable": True,
                "NSLocalNetworkUsageDescription": "The launcher finds ESPARGOS arrays in your network, and the demos receive their data.",
            },
            file,
        )
    subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
    subprocess.run(["codesign", "--verify", "--strict", "--verbose", app], check=True)

    (image / "Applications").symlink_to("/Applications")
    file = output / f"ESPARGOS-Launcher-macOS-{'Apple-Silicon' if machine == 'arm64' else 'Intel'}.dmg"
    for attempt in range(5):
        created = subprocess.run(["hdiutil", "create", "-ov", "-volname", NAME, "-srcfolder", image, "-fs", "HFS+", "-format", "ULMO", file])
        if created.returncode == 0:
            return
        time.sleep(10)  # other programs, such as the search, can block the image for a moment
    raise SystemExit("The disk image could not be created")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("wheel", type=Path, help="Wheel of pyespargos for this platform")
    parser.add_argument("output", type=Path, help="Directory for the packages")
    arguments = parser.parse_args()
    wheel, output = arguments.wheel.resolve(strict=True), arguments.output.resolve()
    if PLATFORM not in DOWNLOADS:
        raise SystemExit(f"There is no package for {PLATFORM}")
    bundle = {"Linux": bundle_linux, "Windows": bundle_windows, "Darwin": bundle_macos}[platform.system()]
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

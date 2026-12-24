import sys
import sysconfig
from pathlib import Path

from setuptools import setup, find_packages, Extension

DECODERS = "external/espargos-packet-decoders"

# One wheel for Python 3.11 and later. Free-threaded Python has no stable ABI. The macro replaces the only function outside of it.
STABLE_ABI = not sysconfig.get_config_var("Py_GIL_DISABLED")
STABLE_ABI_MACROS = [("Py_LIMITED_API", "0x030B0000"), ("PyBytes_AS_STRING", "PyBytes_AsString")] if STABLE_ABI else []

# The demos find each other and config/ as in the repository, so that both are installed side by side
DEMO_DIRECTORIES = ["ble", "common", "iq", "launcher", "wifi", "wifi_iq"]

setup(
    name="pyespargos",
    version="0.3.0",
    author="Florian Euchner",
    author_email="jeija@jeija.net",
    description="Python library for working with the ESPARGOS WiFi channel sounder",
    long_description=Path("README.md").read_text(encoding="utf-8"),
    long_description_content_type="text/markdown",
    url="https://github.com/ESPARGOS/pyespargos",
    packages=find_packages() + ["_pyespargos_packet_decoders", "pyespargos_demos.demos", "pyespargos_demos.config"],
    package_dir={
        "_pyespargos_packet_decoders": DECODERS + "/python/espargos_packet_decoders",
        "pyespargos_demos.demos": "demos",
        "pyespargos_demos.config": "config",
    },
    package_data={
        "pyespargos_demos.demos": [directory + "/**/*" for directory in DEMO_DIRECTORIES],
        "pyespargos_demos.config": ["*.yml"],
    },
    exclude_package_data={"": ["*.pyc"]},
    entry_points={"console_scripts": ["espargos-launcher = pyespargos_demos.demos.launcher.main:main"]},
    ext_modules=[
        Extension(
            "_pyespargos_packet_decoders._native",
            sources=[DECODERS + "/" + source for source in ("bindings/python.c", "bindings/bridge.c", "src/wifi.c", "src/spatial.c", "src/ble.c")],
            include_dirs=[DECODERS + "/include", DECODERS + "/bindings"],
            libraries=[] if sys.platform == "win32" else ["m"],
            # Unlike the full Python API, the stable one does not include string.h
            extra_compile_args=["/std:c11", "/FIstring.h"] if sys.platform == "win32" else ["-std=gnu99", "-include", "string.h"],
            define_macros=STABLE_ABI_MACROS,
            py_limited_api=STABLE_ABI,
        )
    ],
    options={"bdist_wheel": {"py_limited_api": "cp311"}} if STABLE_ABI else {},
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: GNU Lesser General Public License v3 or later (LGPLv3+)",
        "Operating System :: OS Independent",
    ],
    python_requires=">=3.11",
    install_requires=["websockets>=12.0", "numpy>=1.26.0", "pyserial>=3.5", "aiohttp>=3.9.0", "PyYAML"],
    extras_require={"demos": ["PyQt6", "PyQt6-Charts", "matplotlib", "scipy"]},
    license_files=["LICENSE", DECODERS + "/COPYING", DECODERS + "/COPYING.LESSER"],
)

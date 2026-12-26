# pyespargos: Python Client Library and Demos for ESPARGOS One

<img src="img/espargos-logo.png" width="40%" align="right" alt="ESPARGOS logo">

[![Documentation](https://img.shields.io/badge/docs-online-blue)](https://espargos.net/docs/)
[![Python ≥ 3.11](https://img.shields.io/badge/python-%E2%89%A5%203.11-blue?logo=python&logoColor=white)](#installation)
[![License: LGPLv3](https://img.shields.io/badge/license-LGPLv3-blue)](LICENSE)

*pyespargos* is the Python client library for [ESPARGOS One](https://espargos.net/espargos-one/), a low-cost digital phased array for the 2.4 GHz band.
The array has eight dual-polarized patch antennas in a 4 &times; 2 layout. A central controller coordinates eight phase-synchronized Espressif ESP32 radios, one per antenna.
You can power and control the array over Ethernet (PoE) or USB-C and combine multiple arrays into a larger phase-coherent aperture.

With *pyespargos*, you can

* **Measure Wi-Fi channels.** Extract phase-coherent channel state information (CSI) across sensors and arrays in real time from received 802.11g/n/ax packets. Supported training fields include L-LTF, HT-LTF (20 and 40 MHz), and HE-LTF.
* **Receive Bluetooth LE packets.** Discover advertisers, record packet I/Q samples, and estimate the direction of arrival using the same packet received at multiple sensors. See [Bluetooth LE reception](docs/ble-reception.rst).
* **Capture raw I/Q samples.** Record synchronized complex baseband samples from all sensors for non-Wi-Fi signals and radar measurements. See [ESP-SDR](https://espargos.net/espsdr/).
* **Transmit waveforms.** With transmit authorization, you can schedule Wi-Fi packets, replay stored I/Q waveforms, or stream live samples and digital symbols for beamforming. See [I/Q transmit streaming](docs/iq-transmit-streaming.rst).

The library communicates with the controller, groups measurements across sensors and boards, and calibrates phase and timing. The [direction-finding guide](docs/beamforming.rst) shows how to estimate a bearing from one Wi-Fi packet or integrate raw I/Q bursts to locate a weak source.
The [documentation](https://espargos.net/docs/) includes runnable examples and the API reference.

<p align="center"><a href="https://espargos.net/espargos-one/"><img src="img/espargos-one-banner.svg" width="900" alt="ESPARGOS One: Digital Phased Array for 2.4 GHz"></a></p>

## Installation

To only run the demos, download the [launcher](#launcher), which works without Python:

* **Windows:** [Installer](https://espargos.net/pyespargos/ESPARGOS-Launcher-Setup.exe) or [ZIP file to run in place](https://espargos.net/pyespargos/ESPARGOS-Launcher-Windows.zip)
* **Linux (x86-64):** [AppImage](https://espargos.net/pyespargos/ESPARGOS-Launcher-x86_64.AppImage). Make it executable with `chmod +x` before you start it.
* **macOS 14.4 or newer:** App for [Apple Silicon](https://espargos.net/pyespargos/ESPARGOS-Launcher-macOS-Apple-Silicon.dmg) or [Intel](https://espargos.net/pyespargos/ESPARGOS-Launcher-macOS-Intel.dmg). It is not registered with Apple: After the first start, allow it under *System Settings → Privacy & Security → Open Anyway*.

To write your own programs, install the library. *pyespargos* requires **Python 3.11 or newer**. Follow the instructions for your operating system below.

---

### <img src="img/linux-logo.svg" width="20" height="20" style="vertical-align: middle;"> Linux / <img src="img/rpi-logo.svg" height="20" style="vertical-align: middle;"> Raspberry Pi

<details>
<summary><b>Click to expand Linux instructions</b></summary>

#### 1. Install Python

Most Linux distributions ship with Python pre-installed. Verify by running:

```bash
python3 --version
```

Install Python and the build tools for the native packet decoder using your package manager:

```bash
# Debian / Ubuntu / Raspberry Pi OS
sudo apt update && sudo apt install python3 python3-venv python3-pip python3-dev build-essential

# Fedora
sudo dnf install python3 python3-pip python3-devel gcc

# Arch Linux
sudo pacman -S python python-pip base-devel
```

#### 2. Clone the repository

```bash
git clone --recurse-submodules https://github.com/ESPARGOS/pyespargos.git
```

#### 3. Create and activate a virtual environment

```bash
cd pyespargos
python3 -m venv .venv
source .venv/bin/activate
```

> **Note:** You need to run `source .venv/bin/activate` (from the `pyespargos` directory) every time you open a new terminal before using *pyespargos*.

#### 4. Install pyespargos

```bash
python -m pip install -e .
```

#### 5. Install demo dependencies (optional)

If you want to run the demo applications:

```bash
python -m pip install -e ".[demos]"
```

</details>

---

### <img src="img/windows-logo.svg" width="20" height="20" style="vertical-align: middle;"> Windows

<details>
<summary><b>Click to expand Windows instructions</b></summary>

#### 1. Install Python and a C compiler

Install [64-bit Python](https://www.python.org/downloads/windows/) and [Git for Windows](https://gitforwindows.org/). Select **Add python.exe to PATH** in the Python installer.

The native packet decoder also requires [Microsoft C++ Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/).

1. Open **Visual Studio Installer**. If Build Tools or Visual Studio is already installed, select **Modify**.
2. Select **Desktop development with C++**. Under **Installation details**, make sure **MSVC C++ x64/x86 build tools** and a **Windows 11 SDK** are selected.
3. Click **Install** or **Modify** and wait for installation to finish.

Open a new **Command Prompt** and verify the Python installation:

```cmd
python --version
```

#### 2. Clone the repository

```cmd
git clone --recurse-submodules https://github.com/ESPARGOS/pyespargos.git
```

#### 3. Create and activate a virtual environment

```cmd
cd pyespargos
python -m venv .venv
.venv\Scripts\activate.bat
```

> **Note:** Activate the virtual environment from the `pyespargos` directory each time you open a new terminal. In PowerShell, use `.\.venv\Scripts\Activate.ps1` instead of `.venv\Scripts\activate.bat`.

#### 4. Install pyespargos

```cmd
python -m pip install -e .
```

#### 5. Install demo dependencies (optional)

If you want to run the demo applications:

```cmd
python -m pip install -e ".[demos]"
```

</details>

---

### <img src="img/macos-logo.svg" width="20" height="20" style="vertical-align: middle;"> macOS

<details>
<summary><b>Click to expand macOS instructions</b></summary>

#### 1. Install Python

The recommended way to install Python on macOS is via [Homebrew](https://brew.sh/):

```bash
# Install Homebrew (if not already installed)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# Install the command-line compiler tools for the native packet decoder
xcode-select --install

# Install Python
brew install python
```

> **Important:** After installing Python with Homebrew, **close and re-open your terminal** so that the Homebrew-installed Python is used instead of the older macOS system Python.

Verify the installation:

```bash
python3 --version
```

> **Alternative:** You can also download the installer from [python.org/downloads](https://www.python.org/downloads/).

#### 2. Clone the repository

```bash
git clone --recurse-submodules https://github.com/ESPARGOS/pyespargos.git
```

#### 3. Create and activate a virtual environment

```bash
cd pyespargos
python3 -m venv .venv
source .venv/bin/activate
```

> **Note:** You need to run `source .venv/bin/activate` (from the `pyespargos` directory) every time you open a new terminal before using *pyespargos*.

#### 4. Install pyespargos

```bash
python -m pip install -e .
```

#### 5. Install demo dependencies (optional)

If you want to run the demo applications:

```bash
python -m pip install -e ".[demos]"
```

</details>

The [3D radiation pattern demo](demos/wifi/radiation-pattern-3d/README.md) uses Qt Quick 3D and its Assimp asset importer to load the antenna model. Its README lists the packages for system Qt installations.

## Demo Applications

<table>
  <tr>
    <td align="center" width="33%"><a href="demos/wifi/camera"><b>Camera Overlay</b></a><br><img src="img/demo-gifs/camera.gif" alt="Camera Overlay preview" width="240" height="150"></td>
    <td align="center" width="33%"><a href="demos/iq/mimo-radar"><b>MIMO Radar</b></a><br><img src="img/demo-gifs/mimo-radar.gif" alt="MIMO Radar preview" width="240" height="150"></td>
    <td align="center" width="33%"><a href="demos/wifi/azimuth-delay"><b>Azimuth-Delay Diagram</b></a><br><img src="img/demo-gifs/azimuth-delay.gif" alt="Azimuth-Delay Diagram preview" width="240" height="150"></td>
  </tr>
  <tr>
    <td align="center" width="33%"><a href="demos/wifi/music-spectrum"><b>MUSIC Spatial Spectrum</b></a><br><img src="img/demo-gifs/music-spatial-spectrum.gif" alt="MUSIC Spatial Spectrum preview" width="240" height="150"></td>
    <td align="center" width="33%"><a href="demos/wifi/phases-by-antenna"><b>Phases by Antenna</b></a><br><img src="img/demo-gifs/phases-by-antenna.gif" alt="Phases by Antenna preview" width="240" height="150"></td>
    <td align="center" width="33%"><a href="demos/wifi/instantaneous-csi"><b>Instantaneous Frequency-Domain CSI</b></a><br><img src="img/demo-gifs/instantaneous-fdomain-csi.gif" alt="Instantaneous Frequency-Domain CSI preview" width="240" height="150"></td>
  </tr>
  <tr>
    <td align="center" width="33%"><a href="demos/wifi/instantaneous-csi"><b>Instantaneous Time-Domain CSI</b></a><br><img src="img/demo-gifs/instantaneous-tdomain-csi.gif" alt="Instantaneous Time-Domain CSI preview" width="240" height="150"></td>
    <td align="center" width="33%"><a href="demos/wifi/phases-over-time"><b>Received Phases over Time</b></a><br><img src="img/demo-gifs/phases-over-time.gif" alt="Received Phases over Time preview" width="240" height="150"></td>
    <td align="center" width="33%"><a href="demos/wifi/tdoas-over-time"><b>Time Difference of Arrival</b></a><br><img src="img/demo-gifs/tdoa-over-time.gif" alt="Time Difference of Arrival preview" width="240" height="150"></td>
  </tr>
</table>

The demos are organized by radio mode. Each application selects the controller
profile and sensor roles it needs at startup.

* [Wi-Fi](demos/wifi) measures CSI from the modem.
* [Wi-Fi I/Q](demos/wifi_iq) estimates CSI from captured Wi-Fi packet waveforms.
* [Bluetooth LE](demos/ble) processes I/Q samples from received packets.
* [I/Q](demos/iq) supports raw sampling, transmission, and mixed TX/RX arrays.

The demos share Qt controls, configuration and pool management in `demos/common`.
See the [application framework guide](docs/application-framework.rst) when adding
a demo. Use [demos/custom](demos/custom) for local experiments.

Most demos support both a single ESPARGOS One array and combined multi-board setups via command-line arguments or YAML configuration files.

### Launcher

The launcher finds arrays on your network and starts demos on them. It is installed together with the demo dependencies:

```sh
espargos-launcher
```

**Find arrays** scans the networks that your computer is part of, or any other network or address that you enter, such as `192.168.0.0/24`. It also finds arrays connected over USB, which can only run the WiFi demos. Boards of an aperture kit can be put together under **Find arrays → Build a kit**.

To run a demo on several arrays at once, tick them in the list. Arrays and kits can be combined in any way, and each keeps its own clock. If clock cables connect all of them, switch on **Shared clock**. The launcher does so by itself if exactly one of the boards is set as clock master and all others as clock slaves. Demos that treat all antennas as one large array, such as the cameras, only run on a single array or kit.

The launcher does not save anything. To start with arrays that you already know, give it an [array layout](docs/array-layouts.rst) such as `config/aperture-kit-8x4.yml`, or a launcher file that lists several arrays, as in [example.yml](demos/launcher/example.yml). With `--kiosk`, the launcher fills the screen and offers only the arrays in the file. Its demos then open in kiosk mode, too, with an exit button that leads back to the launcher. A demo can also run in kiosk mode without the launcher, with `-o generic.kiosk_mode=true`. Its exit button then offers to shut down the computer, too, unless you add `-o generic.kiosk_mode_allow_shutdown=false`.

The gear on each demo opens all its settings, the most important ones first. The launcher keeps your changes until it closes, except in kiosk mode, where they only apply to one start. To keep them for good, use **Copy YAML**. In the main window, it puts a launcher file with the current array and all changed settings on the clipboard. In the settings of a demo, it copies a file that starts this demo without the launcher, with `python demos/wifi/camera/main.py -c FILE`.

**As set on the array** means that the demo uses the value stored on the array, such as the WiFi channel from the web interface. If you choose another value, the demo writes it to the array. If you use several arrays at once and they are set up differently, the settings of the first one in the list apply: the demo writes them to the other arrays, where they stay, and shows what it changed.

A demo appears in the launcher if its directory contains a `demo.yml` and an `icon.svg`. Set `transmits: true` for demos that need transmit authorization and `usb: true` for those that work over USB. `separate_places: true` means that the demo also works with arrays that do not form one aperture, and `separate_clocks: true` that they do not need a shared clock. Settings under `options` are passed on like those of `-o`. The launcher gets the descriptions of the settings [from the demo itself](docs/application-framework.rst).

### Running a Demo

With the demo dependencies installed and your virtual environment active, run the **Instantaneous CSI** demo from the repository root. Replace the example address with your ESPARGOS One controller’s address.

```sh
python demos/wifi/instantaneous-csi/main.py 192.168.1.2
```

For multiple arrays, pass their controller addresses separated by commas.

```sh
python demos/wifi/instantaneous-csi/main.py 192.168.1.2,192.168.1.3
```

Run a demo with `--help` to see its command-line options.

## Connecting over USB

> [!WARNING]
> Use Ethernet for measurements whenever possible. The USB serial connection is slow and can limit capture throughput, especially in modes other than Wi-Fi CSI, such as Wi-Fi I/Q, Bluetooth LE, and raw I/Q.

ESPARGOS One can carry control and CSI traffic over USB. You can use this connection to configure the controller’s network settings before connecting it to Ethernet.

### Access the web interface over USB

The `tools/espargos-uart-router.py` helper exposes the controller’s USB serial connection as a local HTTP / WebSocket endpoint.
After connecting the controller to your computer via USB-C, run:

```bash
python tools/espargos-uart-router.py uart:/dev/ttyUSB0
```

Replace `/dev/ttyUSB0` with the serial device assigned to the controller on your computer.
Typical examples are:

* Linux: `uart:/dev/ttyUSB0` or `uart:/dev/ttyACM0`
* macOS: `uart:/dev/tty.usbserial-...`
* Windows: `uart:COM3`

By default, the router listens on `127.0.0.1:8400`.
Open [http://127.0.0.1:8400](http://127.0.0.1:8400) in your browser to use the controller’s web interface through USB.

> **Note:** The Update page can provision sensors over USB using the sensor firmware already stored on the controller. Use Ethernet to upload new images or download updates.

### Use USB directly from pyespargos

All pyespargos demos and APIs that accept a controller address can also use a UART host specifier instead of an IP address or hostname.
Use the format `uart:<serial-device>`.

For example, to run the **Instantaneous CSI** demo over USB on Linux:

```bash
./demos/wifi/instantaneous-csi/main.py uart:/dev/ttyUSB0
```

On Windows:

```cmd
python demos\wifi\instantaneous-csi\main.py uart:COM3
```

In your own Python code, pass the same host string to `espargos.Board`:

```python
import espargos

board = espargos.Board("uart:/dev/ttyUSB0")
```

If you need to override the default UART baud rate, append it after `@`, for example `uart:/dev/ttyUSB0@3000000`.

> **Note:** The UART router and pyespargos direct UART access both need exclusive access to the serial device. Do not run the router while a pyespargos demo or application is connected directly to the same `uart:...` device.

---

## Writing Your Own Application

To build an application for ESPARGOS One, either start from one of the demos (they share the application framework in `demos/common`) or use the `espargos` package directly.
Runnable minimal examples, the API reference and explanations of pools, calibration, Wi-Fi reception/transmission and I/Q reception/transmission are in the [pyespargos documentation](https://espargos.net/docs/).

## Building the documentation

With the regular pyespargos virtual environment active, run these commands from the repository root:

```sh
python -m pip install -r docs/requirements.txt
python -m sphinx -M html docs docs/_build
```

Open `docs/_build/html/index.html` in your browser.

## Older Prototype Hardware

<img src="img/espargosv1.jpg" width="30%" align="right" alt="Older ESPARGOS prototype board">

The pictured board is a prototype that predates ESPARGOS One. These boards were loaned to selected research partners.
Please use the [`legacy-prototype`](https://github.com/ESPARGOS/pyespargos/tree/legacy-prototype) branch of this repository.
This hardware revision is no longer supported.

<br clear="right">

## License

`pyespargos` is licensed under the GNU Lesser General Public License version 3 (LGPLv3). See the [license](LICENSE) for details.

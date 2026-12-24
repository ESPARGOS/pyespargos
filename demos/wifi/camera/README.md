# WiFi CSI camera

The camera estimates arrival directions from WiFi CSI and overlays them on a
video image. From the SDK checkout, run:

```sh
python demos/wifi/camera/main.py -s 192.168.1.2
```

Add `--no-camera` for the radio display alone. To work with CSI estimated
from packet waveforms, including 802.11b packets, use the
[WiFi IQ camera](../../wifi_iq/camera).

Choose the beamformer in the **App** drawer. Bartlett shows received power
across directions and can color the map by relative delay under **Colors**. MVDR and MUSIC
scan the packet backlog using each antenna's reported feed. Root-MUSIC
displays fitted bearings on a filled rectangular array. **Several directions** lets
MUSIC and Root-MUSIC estimate the number of arrivals. The
[direction-finding guide](../../../docs/beamforming.rst) explains how to
interpret these estimates and use the same SDK methods in Python.

Turn on **Show the polarization** to draw ellipses when the observed feeds distinguish
the two polarization components. Choose random antenna feeds to collect a
range of feed combinations. Camera field of view, alignment and flip settings
are shared with the other radio cameras.

Every setting can also be given at startup. For example, this uses packets
that only two antennas received:

```sh
python demos/wifi/camera/main.py -s 192.168.1.2 -o packets.min_antennas=2
```

A per-sensor phase and delay that the cabled reference cannot see belongs in
the array layout file as `installation_residual`. Measure it with the
combined array calibration demo.

## Shaders

The precompiled camera shaders ship with the checkout. After editing a shader,
use `compile_shader.sh` (Linux or macOS) or `compile_shader.bat` (Windows) with
Qt Shader Baker (`qsb`). These scripts build the shared shaders in
`demos/common/camera`.

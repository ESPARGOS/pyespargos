# BLE phases by antenna

> [!WARNING]
> Bluetooth reception is experimental and under development.
> The associated demos are unstable, and the API will change without notice.

Run from the pyespargos directory:

```sh
python demos/ble/phases-by-antenna/main.py -s 192.168.0.234
```

Use `-c layout.yml` for a configured antenna layout, including board rotation.
Each board measures packets independently and has its own phase reference.

Select an advertiser in the top-right overlay. The grid follows the physical
antenna layout and shows phase in radians relative to the first antenna in the
largest connected group on each board. At least two sensors must agree on a packet. The **App → Packet backlog** controls select how many usable packets to combine
and their maximum age (default 32 packets, 1 second).
Each value uses the usable captured packet waveform, with the same timing, IF
and reference correction as the BLE camera and instantaneous CSI demos.
Missing or stale measurements turn gray after the configured maximum age.

The RX drawer contains receiver settings and reference calibration. The App
drawer can disable calibration for diagnostics. Standard `-o` configuration
works here, including `-o packets.advertisers=30:ed:a0:e5:e5:72`.

Random polarization shows two stacked arrays, with feed 2 above feed 3.
Each array has its own phase reference and uses only measurements from that
feed. Recent packets supply the missing sensor pairs as the random switches
change. Other RF-input settings show one array. Tiles display radians only.

The antenna grid is shared with the WiFi phase demo. Discovery, selection,
receiver control and background processing are shared with BLE instantaneous CSI.

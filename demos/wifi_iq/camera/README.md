# WiFi IQ camera

From the SDK checkout, run:

```sh
python demos/wifi_iq/camera/main.py -s 192.168.1.2 -o wifi_iq.channel=6
```

The camera estimates arrival directions from WiFi packet waveforms, including 802.11b. Configure the board's WiFi reference for generation during calibration. Open **RX** to retune, choose the antenna feed, change the shared trigger or select a transmitter by MAC. Use `--no-camera` for the radio display alone.

Turn on **Show polarization** in the **App** drawer to see polarization ellipses.
MUSIC and MVDR use the measured feed of each antenna for every packet. A fixed
mix of feeds can work even for one packet. **Random** collects different feed
selections over time. When the data only supports a bearing, the camera shows
the direction without an ellipse.

See [WiFi IQ reception](../../../docs/wifi-iq-reception.rst) for capture and calibration details and [Shared packet decoders](../../../docs/packet-decoders.rst) for building the decoder from source.

On a filled rectangular array, **Root-MUSIC** displays fitted arrival directions
as markers. A partial packet window can contribute if its measured baselines
cover at least two rows and two columns.

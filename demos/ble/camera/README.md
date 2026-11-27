# BLE camera

> [!WARNING]
> Bluetooth reception is experimental and under development.
> The associated demos are unstable, and the API will change without notice.

Select Bluetooth LE advertisers and display their arrival directions over a
live camera image. The video capture, alignment controls and overlay shader
are shared with the WiFi and IQ camera demos.

From the repository root, with the demo dependencies installed:

```sh
python demos/ble/camera/main.py -s 192.168.0.234
```

Use `--no-camera` (or `-o app.camera.enable=false`) for an overlay on black. To select advertisers on startup:

```sh
python demos/ble/camera/main.py -s 192.168.0.234 -o app.camera.enable=false \
  -o 'app.receiver.advertisers=["c8:12:0b:62:de:49"]'
```

The compact overlay lists MAC addresses, packet counts and seconds since the
most recent packet. Check one or more advertisers to show their
spatial spectra. Unselected advertisers remain discoverable. Old observations
fade and disappear after one second. The list is bounded to 128 advertisers,
with selected rows retained when older unselected rows are replaced.

Open RX for receiver settings and App for the shared camera controls, including
Camera or Beamspace display. Both drawers stay closed until opened.

The receiver listens on one channel at a time. RX exposes all 40 channels,
LE 1M and LE 2M, automatic or fixed gain, sample rate and capture size.
Settings apply immediately. Channel, PHY and expert gain changes
invalidate calibration. Feed, ordinary gain, sample rate and capture length
changes preserve it. After startup, the RX drawer shows **Trigger Calibration**
in red whenever a fresh reference is needed. Press it to recalibrate.
The camera starts on the first polarization. A single board uses automatic gain.
A combined array uses fixed gain 45 so more antennas contribute usable phase
measurements from each packet. Both settings can be changed in RX.

RF input offers Iso, both antenna polarizations, Random and Ref. Random chooses
an antenna input independently for every sensor capture. The firmware reports
the effective input, and the camera combines the two polarizations' spatial
powers separately to avoid mixing their unknown signal phases.

A direction just outside the configured camera field of view is labeled at the
corresponding edge. Beamspace mode shows the shared azimuth and elevation coordinate diagram,
with angle labels and the visible hemisphere boundary.

## Reference calibration

Calibration runs on startup. In the array's web interface, set BLE Reference
Generation to During Calibration or Always, with the internal reference source.
The demo briefly selects REF, averages eight complete observations from the reference advertiser,
then returns to the antenna input. Calibration also corrects the PCB reference-path delays. It does not change persistent reference
settings. If calibration fails, advertiser discovery continues and the
Trigger Calibration button in RX retries it. No direction overlay is displayed without a
successful calibration.

The demo needs a controller that supports Bluetooth LE packet IQ capture (API 5 or later). Pass `-c config/special-8x4-horizontal-kit.yml` for the combined aperture. Bartlett weights antenna pairs by their shared sample counts. It combines board spectra for each advertiser using a freshness-weighted geometric mean. This favors peaks seen across boards and gives each advertiser one direction marker. BLE packet phase is referenced within each board. Direction estimation supports LE 1M
and LE 2M with either automatic or fixed gain. LE Coded is unsupported.
LE 2M calibration needs
an external reference because the controller generates LE 1M only. Set its
advertiser address with `-o 'app.receiver.reference_address="aa:bb:cc:dd:ee:ff"'`.
Other advertisers are excluded from calibration even if their packets leak into REF. The advertiser list can count a packet heard by a single sensor. Direction
estimation needs phase measurements from at least two sensors on the same
packet. Complete events are available immediately. The camera also accepts
partial events once they settle. Scan requests and connection requests are excluded because
their transmitters are not the advertiser named in the request.

App settings offer Bartlett, MUSIC and Root-MUSIC. MUSIC uses a spatial
spectrum, while Root-MUSIC shows estimated direction markers. With Multipath enabled, both use forward/backward spatial smoothing,
and Root-MUSIC estimates multiple significant paths per advertiser. Smoothing
uses overlapping 2×3 subarrays, trading angular resolution for robustness to
coherent reflections. A reported path is not necessarily the direct path. The BLE backlog defaults to at most eight observations
and half a second, whichever limit is reached first. Packets from different advertisers
never share a covariance. Measured amplitudes are retained for multipath
processing instead of reducing every sensor to unit magnitude. A single complete
fixed-feed observation can already provide a spatial covariance, which keeps
slow advertisers usable. Without polarization reconstruction, Random contributes
only same-feed pairs. MUSIC waits until the backlog covers all sensor pairs.
For slower advertisers or sparse random-feed coverage, increase
`app.beamformer.backlog_age` and `app.beamformer.backlog_size`. A longer window
also averages over more of a moving transmitter’s previous positions.

When processing falls behind, the camera keeps up to the configured packet count
per selected advertiser, discarding the oldest pending observations first.
Phase fitting does not block packet assembly or the UI, and unselected advertisers
are discovered without computing their directions. All three beamformers use the selected packet history and the full usable
packet IQ covariance. Independent packet phases are combined incoherently.

Feed and gain changes retain reference calibration. With automatic gain control, the demo uses the gain reported for each packet
to correct its phase and amplitude.
An observation with a changing/unknown gain is skipped without dropping the
advertiser or invalidating calibration.
Channel, PHY and expert gain changes require calibration.

Directions use narrowband spatial processing. Multipath can produce
strong reflected directions, and the short vertical aperture limits elevation
resolution. A planar array has front/back ambiguity. Calibrate the camera's
field of view and mounting offsets in App using known transmitter positions.
No CTE is required. The demo does not follow connections or channel hopping.

On normal exit, the demo restores the previous controller role, per-sensor
modes and BLE receiver settings, and releases its stream. An interrupted process
cannot restore hardware settings.

The demo uses the public `board.ble` and `pool.ble` APIs. Packet discovery, raw
captures, event association, phase estimation and reference calibration are
available independently of Qt and this camera. See [BLE reception](../../../docs/ble-reception.rst)
and [Boards and pools](../../../docs/pool.rst) for the Python interfaces.

## Polarization and multiple targets

Select any number of advertisers in the overlay. Each keeps an independent
short backlog, spatial result and MAC-labeled markers. Multiple markers with
the same MAC are candidate paths from one advertiser, not extra transmitters.

App → Polarization offers Ignore, Incorporate and Show. Incorporate uses both
feeds and the shared frequency-dependent antenna Jones model before beamforming.
Show additionally displays the same animated H/V polarization ellipses as WiFi.
Selecting either enables Random RF input. Automatic gain is supported.

BLE packet RMS amplitudes are normalized for measured gain and retained
alongside calibrated phases. Mixed-feed
observations connect both feed domains across packets, removing each packet's
unknown common complex scale. Bartlett uses antennas with measurements on both feeds in the current backlog.
At least two antennas must contribute, and the observations must link the feed
phases across packets. MUSIC and Root-MUSIC require connected coverage of all feeds. While coverage is incomplete, ordinary same-feed
beamforming remains available. A recent polarization estimate survives a short
coverage gap, but expires after the configured backlog age. Missing or fully
unpolarized estimates do not draw stationary dots. Alternating
the entire array between fixed feeds
cannot establish their relative phase and is deliberately rejected. Increase
the backlog age only if a slow advertiser does not provide enough observations.

Polarization is an estimate under a locally stable channel and the supplied
antenna model, not a separate amplitude-calibrated polarization measurement.
Independent advertisers are combined as coherency matrices for visualization,
never by adding their complex fields. Overlapping mixed polarizations reduce
the displayed polarization degree.

MUSIC and Root-MUSIC allow different arbitrary complex H/V polarizations for
resolved paths. Their path polarizations are fitted jointly after estimating
directions, so a dot does not inherit another path's Bartlett sidelobes.
The display keeps each ellipse's arbitrary common phase continuous across
frames. This avoids animation jumps when H and V have nearly equal magnitude.
The finite array aperture and antenna response model still limit accuracy.

In Random mode, firmware chooses an antenna feed after each qualified packet,
after storing that packet's metadata. Noise candidates retain the current feed.
The wire record carries the
actual feed used for that capture (2 or 3), separately from the requested Random
mode (4). A random choice can repeat the previous feed. This is not forced
alternation of the whole array.

Fresh spectra use automatic exposure like the WiFi camera. Age opacity is
applied after display contrast, with a 200 ms grace period for normal packet
and UI scheduling gaps. A newer measurement replaces the previous direction
immediately. Once a source has a polarization-corrected estimate, temporary
feed-coverage gaps do not substitute an uncorrected spectrum with a different
intensity and spatial response. The last valid result instead ages out normally.

When polarization is set to Show, Grid spacing and Phasor speed control the dots.
Zero speed pauses the animation. These controls share their implementation with
the WiFi camera and do not reset the measurement backlog.

Both MUSIC methods restrict automatic source selection to covariance modes
within 10 dB of the strongest signal mode. This prevents weak calibration and
random-feed reconstruction errors from consuming the noise subspace. It also
limits the ability to distinguish much weaker reflected paths. For the subspace methods, random-feed
polarization needs sufficient recent coverage of both feeds on every
sensor. An undersized or very short backlog can produce gaps in that estimate.

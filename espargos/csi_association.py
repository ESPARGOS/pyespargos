"""Decide whether CSI observations from different sensors saw the same frame.

The model deliberately separates two questions:

* ``FrameSignature``: **What does the observed frame look like?**

  It contains metadata that must agree exactly: MAC addresses, sequence number,
  frame control, channel, PHY format, and related fields. Equal signatures are
  necessary for two observations to belong together, but are not proof that
  they came from the same transmission. ACKs have little identifying metadata,
  and broken transmitters may reuse the same sequence number indefinitely.

* ``FrameCandidate``: **Which particular transmission could this be?**

  It wraps the signature with the association policy for one cluster candidate.
  With a common REFTX calibration, it also contains a calibrated timestamp and
  requires a timestamp match. Its ``instance_id`` merely gives a newly created
  cluster a unique dictionary key. It is not compared when observations match.

A cluster retains an observation from each measured timing reference. Reports
on the same reference must agree in both signature and time (within 1 us).
Across independent references, ordinary frames can match by signature alone.
Control frames such as ACKs need a shared timing reference. An observation
that fits several transmissions is ambiguous and is discarded.

The approximate 1 us comparison lives in :meth:`FrameCandidate.match`, not in
Python equality. "Within 1 us" is not transitive and therefore cannot safely
define hashing or ``__eq__``.
"""

from dataclasses import dataclass
import math

from . import csi_packet
from . import wifi

__all__ = [
    "CONTROL_FRAME_TYPE",
    "FRAME_TIMESTAMP_TOLERANCE_NS",
    "FrameCandidate",
    "FrameMatch",
    "FrameIdentity",
    "FrameIdentityMatch",
    "FrameSignature",
    "frame_reference_timestamp_ns",
    "is_control_frame",
]

CONTROL_FRAME_TYPE = 1
FRAME_TIMESTAMP_TOLERANCE_NS = 1_000


def is_control_frame(packet: csi_packet.CSIPacket) -> bool:
    """Return whether ``packet`` is an IEEE 802.11 control frame."""

    return int(packet.frame_ctrl.type) == CONTROL_FRAME_TYPE


def _secondary_channel_relative(rx_ctrl: csi_packet.WiFiPacketRxControlV3) -> int:
    if rx_ctrl.cur_bb_format in (
        csi_packet.WiFiRxBasebandFormat.RX_BB_FORMAT_11B,
        csi_packet.WiFiRxBasebandFormat.RX_BB_FORMAT_11G,
    ):
        return 0
    if rx_ctrl.second == 1:
        return 1
    if rx_ctrl.second == 2:
        return -1
    return 0


@dataclass(frozen=True)
class FrameSignature:
    """Observable frame metadata that must match exactly.

    A signature is a necessary match condition, not a unique transmission ID:
    distinct frames may have identical signatures.
    """

    frame_key: wifi.WiFiFrameKey
    frame_control: int
    channel: int
    secondary_channel_relative: int
    baseband_format: int
    signal_mode: int
    rate: int
    channel_estimate_length: int
    is_calibration: bool
    is_scheduled_tx: bool

    @classmethod
    def from_packet(cls, packet: csi_packet.CSIPacket) -> "FrameSignature":
        rx_ctrl = csi_packet.WiFiPacketRxControlV3(packet.rx_ctrl)
        return cls(
            frame_key=wifi.WiFiFrameKey.from_packet(packet),
            frame_control=int.from_bytes(bytes(packet.frame_ctrl), byteorder="little"),
            channel=int(rx_ctrl.channel),
            secondary_channel_relative=_secondary_channel_relative(rx_ctrl),
            baseband_format=int(rx_ctrl.cur_bb_format),
            signal_mode=int(rx_ctrl.sig_mode),
            rate=int(rx_ctrl.rate),
            channel_estimate_length=int(rx_ctrl.rx_channel_estimate_len),
            is_calibration=bool(packet.is_calibration),
            is_scheduled_tx=bool(packet.is_scheduled_tx),
        )


@dataclass(frozen=True)
class FrameMatch:
    """Successful comparison of two candidate reports."""

    timestamp_residual_ns: int | None


@dataclass(frozen=True)
class FrameCandidate:
    """One cluster candidate: a signature plus its timestamp-matching policy.

    ``instance_id`` makes newly created cluster keys unique. :meth:`match` does
    not compare it. Candidates match through their signatures and,
    when both belong to the same timing reference, their calibrated timestamps.
    """

    instance_id: int
    signature: FrameSignature
    timestamp_ns: int | None = None
    reference_id: str | None = None

    def __post_init__(self):
        if (self.timestamp_ns is None) != (self.reference_id is None):
            raise ValueError("A calibrated timestamp needs its timing reference")

    @property
    def frame_key(self) -> wifi.WiFiFrameKey:
        """Return the conventional Wi-Fi metadata exposed by ``CSICluster``."""

        return self.signature.frame_key

    def match(self, other: "FrameCandidate") -> FrameMatch | None:
        """Compare two candidates using exact metadata and, when required, time."""

        if self.signature != other.signature:
            return None
        if self.reference_id != other.reference_id:
            return None
        if self.reference_id is None:
            return FrameMatch(timestamp_residual_ns=None)

        residual_ns = abs(self.timestamp_ns - other.timestamp_ns)
        if residual_ns > FRAME_TIMESTAMP_TOLERANCE_NS:
            return None
        return FrameMatch(timestamp_residual_ns=residual_ns)


# Published names for the same association types.
FrameIdentity = FrameCandidate
FrameIdentityMatch = FrameMatch


def frame_reference_timestamp_ns(
    packet: csi_packet.CSIPacket,
    clock_offset_s: float,
) -> int | None:
    """Return the hardware timestamp in the REFTX reference clock domain.

    Association deliberately uses no CSI-derived value. The packet's precise
    hardware timestamp is corrected only by the per-sensor clock offset from a
    prior REFTX calibration.
    """

    try:
        clock_offset_s = float(clock_offset_s)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(clock_offset_s):
        return None

    try:
        sample_time_ns = packet.get_hardware_rx_timestamp_ns()
    except (AttributeError, TypeError, ValueError):
        return None
    return int(round(sample_time_ns - clock_offset_s * 1e9))

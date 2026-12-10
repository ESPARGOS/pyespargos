"""Conservative event association for repeated BLE PDUs.

The PDU prefix is not unique: an advertiser repeats the same packet every
advertising interval. On one board, the timestamps of the sensors decide
which transmission a capture belongs to. The boards stamp their captures
with unrelated counters, so across boards the offset between the counters
has to be known first. It is learned from packets that could only be paired
in one way. Until then, the captures of different boards stay in separate
events. Multiple candidates are rejected rather than selecting the closest
timestamp.
"""

import numpy as np

WINDOW_US = 2000


def receiver_context(packet):
    # A frame can arrive simultaneously on both antenna feeds. Keep the
    # reference network separate, including at the same frequency.
    settings = packet.settings
    if (settings >> 8) & 255 in (2, 3, 4):
        settings = (settings & ~0xFF00) | (2 << 8)
    return packet.clock_epoch, packet.generation, settings


def air_context(packet):
    """What two boards must share to have received the same transmission: the channel and whether they listen on the reference network."""
    return packet.channel, packet.rf_switch_mode == 1


def same_context(cluster, board_index, packet):
    """Whether a capture of this board fits the receiver state the cluster holds for it."""
    context = cluster._contexts.get(board_index)
    if context is None:
        return air_context(cluster.packet) == air_context(packet)
    return context == receiver_context(packet)


def board_time(cluster, board_index):
    times = cluster.time_us[board_index][cluster.completion[board_index]]
    return float(np.median(times)) if len(times) else None


def nearby(cluster, board_index, packet, window_us):
    times = cluster.time_us[board_index][cluster.completion[board_index]]
    return bool(len(times) and all(abs(t - packet.time_us) <= window_us for t in times))


def packet_candidates(clusters, board_index, message, clocks=None):
    """Events in the cache that this capture can belong to."""
    p = message.payload
    same = [c for c in clusters if c.packet.identity == p.identity and same_context(c, board_index, p)]
    own = [c for c in same if board_index in c._contexts and nearby(c, board_index, p, WINDOW_US) and c.get_packet(board_index, message.sensor_index) is None]
    if own or clocks is None:
        return own
    others = []
    for cluster in same:
        if board_index in cluster._contexts:
            continue
        apart = []
        for other in cluster._contexts:
            difference = clocks.difference(other, board_time(cluster, other), board_index, p.time_us)
            if difference is None:
                # Each event votes once for the counter offset it would imply.
                if (other, board_index) not in cluster._voted:
                    cluster._voted.add((other, board_index))
                    clocks.observe(other, board_time(cluster, other), board_index, p.time_us, certain=False)
            else:
                apart.append(difference)
        if apart and all(abs(difference) <= window + WINDOW_US for difference, window in apart):
            others.append(cluster)
    return others

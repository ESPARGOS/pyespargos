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
    times = cluster._board_times.get(board_index)
    if not times:
        return None
    mid = len(times) // 2
    return times[mid] if len(times) % 2 else (times[mid - 1] + times[mid]) / 2


def nearby(times, time_us):
    """The entire event, including the new report, must fit in one window."""
    return times[-1] - WINDOW_US <= time_us <= times[0] + WINDOW_US


def packet_candidates(clusters, board_index, message, clocks=None):
    """Events in the cache that this capture can belong to."""
    p = message.payload
    identity = p.identity
    context = receiver_context(p)
    own, peers = [], []
    for cluster in clusters:
        if cluster.packet.identity != identity:
            continue
        times = cluster._board_times.get(board_index)
        if times:
            if nearby(times, p.time_us) and cluster._contexts[board_index] == context and cluster.get_packet(board_index, message.sensor_index) is None:
                own.append(cluster)
        elif clocks is not None and air_context(cluster.packet) == air_context(p):
            peers.append(cluster)
    if own:
        return own
    # The reference counter is part of the packet identity. Equal counters
    # identify the same transmission even when the generator is periodic.
    numbered = len(peers) == 1 and p.is_numbered_reference and peers[0].packet.is_numbered_reference
    others = []
    for cluster in peers:
        apart = []
        for other in cluster._contexts:
            other_time = board_time(cluster, other)
            difference = clocks.difference(other, other_time, board_index, p.time_us)
            if difference is not None:
                apart.append(difference)
            elif not numbered:
                # The first report of a new local event can match any
                # retained peer event. The nearest arrival may belong to a
                # different repetition if the two streams have unequal lag.
                clocks.observe(other, other_time, board_index, p.time_us, certain=False)
        if (numbered or apart) and all(abs(difference) <= window + WINDOW_US for difference, window in apart):
            others.append(cluster)
    return others

"""IQ measurement sources keyed by the trigger mode carried by each report."""

from espargos.delivery.subscriptions import ClusterSource, Subscription
from .accum_cluster import IQAccumCluster
from .cluster import IQCluster
from .signal_capture import IQSignalCluster
from .stream import IQStreamCluster


class _IQSubscription(Subscription):
    def __init__(self, source, mask, accept_when, on_first, on_update, on_final, auto_acknowledge):
        super().__init__(source.receiver, source.cluster_type, accept_when, mask, on_first=on_first, on_update=on_update, on_final=on_final)
        self.mode = source.mode
        self.preview = source.preview
        self.auto_acknowledge = auto_acknowledge

    def _offer(self, cluster, final, snapshots):
        if self.mode is not None and cluster.trigger_mode != self.mode:
            return
        if (cluster.trigger_mode == "signal") != self.preview:
            return
        super()._offer(cluster, final, snapshots)

    def accepts_signal_board(self, board_index):
        return self.mode in (None, "signal") and not self.preview and (self._mask is None or self._mask[board_index].any())

    def signal_snapshot(self, capture, board_index, snapshots):
        if not self.accepts_signal_board(board_index):
            return None
        if self._selection_key not in snapshots:
            snapshots[self._selection_key] = capture._select(self._mask[board_index : board_index + 1])
        selected = snapshots[self._selection_key]
        if selected is not None and (self.accept_when is None or self.accept_when(selected)):
            return selected
        return None

    def deliver_signal(self, capture):
        # The assembler publishes a capture once, when all offsets are validated.
        for callback in (self._first, self._update, self._final):
            if callback is not None:
                callback(capture)


class _ModeSource(ClusterSource):
    def __init__(self, receiver, mode, cluster_type, *, preview=False):
        super().__init__(receiver, cluster_type)
        self.mode = mode
        self.preview = preview

    def subscribe(self, on_final=None, *, on_first=None, on_update=None, sensors=None, accept_when=None, auto_acknowledge=True) -> Subscription:
        """Subscribe to IQ acquisitions. A positional callback receives finalized measurements.

        on_first and on_update receive accepted cluster revisions. A complete
        Signal capture has one revision. A manual Signal subscriber must
        acknowledge each capture admitted by its selection and predicate.
        """
        if not auto_acknowledge and (self.mode not in (None, "signal") or self.preview):
            raise ValueError("Manual acknowledgement applies only to complete Signal captures")
        handle = _IQSubscription(self, self._sensor_mask(sensors), accept_when, on_first, on_update, on_final, auto_acknowledge)
        return self.receiver._register_subscription(handle)


class IQMeasurements(_ModeSource):
    """Subscribe across trigger modes, or select a source by its trigger mode name."""

    def __init__(self, receiver):
        super().__init__(receiver, None, (IQCluster, IQAccumCluster, IQStreamCluster, IQSignalCluster))
        self._modes = {
            mode: _ModeSource(receiver, mode, kind)
            for mode, kind in (
                ("interval", IQCluster),
                ("signal", IQSignalCluster),
                ("accumulate", IQAccumCluster),
                ("batched_accumulate", IQAccumCluster),
                ("downsample", IQStreamCluster),
            )
        }
        self._modes["signal"].chunks = _ModeSource(receiver, "signal", IQCluster, preview=True)

    def __getitem__(self, mode):
        return self._modes[mode]

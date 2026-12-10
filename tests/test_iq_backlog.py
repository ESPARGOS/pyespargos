def test_signal_capture_chunks_store_their_offset_in_the_capture():
    import types
    from espargos import revisions
    from espargos.iq.rx.backlog import IQBacklog
    from espargos.iq.rx.cluster import IQCluster

    callbacks = {}

    class Source:
        cluster_type = IQCluster
        receiver = types.SimpleNamespace(shape=(1, 2, 4))

        def subscribe(self, **kwargs):
            callbacks.update(kwargs)
            return types.SimpleNamespace(close=lambda: None)

    backlog = IQBacklog(Source(), fields=["chunk_index"])
    # The receiver associates Signal chunks by this key: board, generation, capture and offset.
    cluster = IQCluster((1 << 128) | (5 << 64) | (7 << 32) | 3, (revisions._ALL_REVISIONS[0],))
    cluster.signal_board_index = 0
    callbacks["on_update"](cluster)
    assert backlog.get("chunk_index")[-1] == 3

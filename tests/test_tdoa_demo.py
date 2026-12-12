import numpy as np

from demos.wifi.common.tdoas import channel_delays_ns
from espargos.wifi.processing import get_csi_sto_correction_frequencies


def test_delay_sign_and_scale_across_wifi_preambles():
    delays_ns = np.arange(-7, 9, 2).reshape(1, 2, 4)
    for fmt in ("lltf", "ht20", "ht40", "he20"):
        frequencies, _ = get_csi_sto_correction_frequencies(fmt)
        channel = np.exp(-2j * np.pi * frequencies * delays_ns[..., None] * 1e-9)
        # Each packet has an independent common phase.
        packets = channel * np.exp(1j * np.arange(4)[:, None, None, None, None])
        for method in ("phase_slope", "unwrap", "music"):
            measured = channel_delays_ns(method, fmt, packets, False)
            np.testing.assert_allclose(measured, delays_ns, atol=0.01, err_msg=f"{fmt} {method}")


def test_root_music_does_not_plot_missing_antennas_as_zero_delay():
    packets = np.full((2, 1, 2, 4, 53), np.nan, complex)
    assert np.isnan(channel_delays_ns("music", "lltf", packets, False)).all()

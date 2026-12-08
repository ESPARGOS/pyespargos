"""ESPARGOS One, June 2026 production revision: normalized boresight response.

Rows R/L, columns local H/V, using the exp(+j*omega*t) convention. Derived from the
0.5 mm single-element openEMS model with BGS13SN8 loading. This is the selected
revision model, not measured calibration. Common gain/phase is normalized.
Absolute power/group delay and off-boresight response are not calibrated.
"""

import numpy as np

FREQUENCIES = 1e6 * np.array([2400.0, 2412.0, 2422.0, 2432.0, 2442.0, 2452.0, 2462.0, 2472.0, 2484.0])
RESPONSE = np.array(
    [
        [  # 2400 MHz
            [-0.5160377946 + 0.2873419717j, 0.8135625995 - 0.0492635963j],
            [0.5241673423 - 0.2552034145j, 0.8043310234 - 0.0000000000j],
        ],
        [  # 2412 MHz
            [-0.5452380318 + 0.2249177453j, 0.8148864999 - 0.0527234873j],
            [0.5500528431 - 0.1889856630j, 0.8043842437 + 0.0000000000j],
        ],
        [  # 2422 MHz
            [-0.5660536120 + 0.1893460292j, 0.8097872450 - 0.0556582994j],
            [0.5691518376 - 0.1501145878j, 0.7990056054 + 0.0000000000j],
        ],
        [  # 2432 MHz
            [-0.5830307481 + 0.1644046659j, 0.8026414308 - 0.0586234392j],
            [0.5853529092 - 0.1218770224j, 0.7923914700 + 0.0000000000j],
        ],
        [  # 2442 MHz
            [-0.5965796775 + 0.1465595368j, 0.7950005285 - 0.0613440541j],
            [0.5989563916 - 0.1009613782j, 0.7860547680 - 0.0000000000j],
        ],
        [  # 2452 MHz
            [-0.6072371025 + 0.1334208867j, 0.7874885701 - 0.0638615852j],
            [0.6104704765 - 0.0849566443j, 0.7806110326 + 0.0000000000j],
        ],
        [  # 2462 MHz
            [-0.6157858264 + 0.1229969765j, 0.7804052233 - 0.0658342145j],
            [0.6203718971 - 0.0721030362j, 0.7760495892 - 0.0000000000j],
        ],
        [  # 2472 MHz
            [-0.6228354381 + 0.1140760934j, 0.7737579552 - 0.0670916769j],
            [0.6291252916 - 0.0613004580j, 0.7722069780 - 0.0000000000j],
        ],
        [  # 2484 MHz
            [-0.6299068801 + 0.1045408373j, 0.7660976762 - 0.0677800704j],
            [0.6387503959 - 0.0501546843j, 0.7682910827 - 0.0000000000j],
        ],
    ],
    dtype=np.complex128,
)
FREQUENCIES.setflags(write=False)
RESPONSE.setflags(write=False)


def supports_frequency(frequencies):
    """Return a mask of frequencies covered by the antenna model, in Hz."""
    frequencies = np.asarray(frequencies)
    return (frequencies >= FREQUENCIES[0]) & (frequencies <= FREQUENCIES[-1])


def antenna_response(frequencies):
    """Forward R/L receive matrices for ESPARGOS One (June 2026 revision).

    Interpolate complex H/V-to-R/L response samples over 2.400–2.484 GHz.
    The same common gain/phase convention is used for both rows. Frequencies
    are in Hz. Output shape is ``(*frequencies.shape, 2, 2)``. Extrapolation
    is rejected because this revision model covers only the 2.4 GHz band.
    """
    frequencies = np.asarray(frequencies, dtype=float)
    if not np.all(supports_frequency(frequencies)):
        raise ValueError("ESPARGOS One antenna response requires frequencies within 2.400–2.484 GHz")
    result = np.empty((*frequencies.shape, 2, 2), complex)
    for output in range(2):
        for source in range(2):
            samples = RESPONSE[:, output, source]
            result[..., output, source] = np.interp(frequencies, FREQUENCIES, samples.real) + 1j * np.interp(frequencies, FREQUENCIES, samples.imag)
    return result

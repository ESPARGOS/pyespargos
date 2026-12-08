from .hardware.espargos_one.geometry import ANTENNA_SEPARATION, ANTENNAS_PER_BOARD, ANTENNAS_PER_ROW, ROWS_PER_BOARD

__all__ = [
    "ANTENNAS_PER_BOARD",
    "ANTENNAS_PER_ROW",
    "ANTENNA_SEPARATION",
    "FFT_GAIN_DB_PER_UNIT",
    "ROWS_PER_BOARD",
    "RX_GAIN_DB_PER_UNIT",
    "SPEED_OF_LIGHT",
    "WIFI_CHANNEL1_FREQUENCY",
    "WIFI_CHANNEL_SPACING",
    "WIFI_SUBCARRIER_SPACING",
]

SPEED_OF_LIGHT = 299792458
"Speed of light in a vacuum"

RX_GAIN_DB_PER_UNIT = 1.0
"Reported RX gain step size in dB"

FFT_GAIN_DB_PER_UNIT = 0.25
"Reported FFT gain step size in dB"

WIFI_CHANNEL1_FREQUENCY = 2.412e9
"Frequency of channel 1 in 2.4 GHz WiFi"

WIFI_CHANNEL_SPACING = 5e6
"Frequency spacing of WiFi channels"

WIFI_SUBCARRIER_SPACING = 312.5e3
"Subcarrier spacing of WiFi (in Hz)"

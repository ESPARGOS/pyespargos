"""Physical dimensions of the ESPARGOS One array."""

ANTENNAS_PER_ROW = 4
"Number of antennas per row / per SPI controller on the board"

ROWS_PER_BOARD = 2
"Number of rows / SPI controllers on the board"

ANTENNAS_PER_BOARD = ANTENNAS_PER_ROW * ROWS_PER_BOARD
"Number of antennas on one board"

ANTENNA_SEPARATION = 0.06
"Distance between the centers of two antennas [m]"

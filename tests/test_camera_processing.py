import unittest
import numpy as np
from espargos.algorithms.beamforming import steering_vectors_2d, root_music_2d, bartlett_fft_2d
from demos.iq.camera.processing import channelize, locate


class CameraProcessingTests(unittest.TestCase):
    def test_algorithms_agree_on_single_source(self):
        rows, cols, na, ne, frequency = 2, 4, 128, 96, 2472e6
        grid = steering_vectors_2d(rows, cols, na, ne, frequency_hz=frequency, pixel_centers=True)
        target = (83, 39)
        a = grid[:, :, *target].ravel()
        covariance = np.outer(a, a.conj()) + 0.02 * np.eye(8)
        direct = np.einsum("rcae,rc->ae", grid.conj(), a.reshape(rows, cols))
        expected = np.unravel_index(np.argmax(abs(direct)), (na, ne))
        fft = bartlett_fft_2d(covariance, rows, cols, na, ne, frequency_hz=frequency)
        observed = np.unravel_index(np.argmax(fft), fft.shape)
        np.testing.assert_allclose(observed, expected, atol=1)
        directions, powers, purity = root_music_2d(covariance, rows, cols, frequency_hz=frequency, source_count=1)
        np.testing.assert_allclose(directions[0], [(2 * target[0] + 1) / na - 1, (2 * target[1] + 1) / ne - 1], atol=0.002)
        self.assertGreater(purity, 0.9)
        spectrum, _ = locate(covariance, (rows, cols), (na, ne), frequency, snapshots=200)
        np.testing.assert_allclose(np.unravel_index(np.argmax(spectrum), spectrum.shape), target, atol=1)

    def test_direction_map_preserves_source_power(self):
        field = steering_vectors_2d(2, 4, 64, 32, frequency_hz=2500e6, pixel_centers=True)[:, :, 38, 18].ravel()
        covariance = np.outer(field, field.conj())
        for method in ("Root-MUSIC", "Bartlett", "MUSIC", "MVDR"):
            image, purity = locate(covariance, (2, 4), (64, 32), 2500e6, method)
            louder, same_purity = locate(4 * covariance, (2, 4), (64, 32), 2500e6, method)
            np.testing.assert_allclose(louder, 4 * image, atol=1e-8)
            self.assertAlmostEqual(purity, same_purity)

    def test_sparse_scans_keep_physical_spacing_and_full_purity(self):
        rows, cols, na, ne, frequency = 4, 9, 64, 48, 2437e6
        occupied = np.zeros((rows, cols), bool)
        occupied[:2, :4] = occupied[:2, 5:] = occupied[2:, :4] = True
        cells = tuple(np.flatnonzero(occupied))
        target = (38, 19)
        steering = steering_vectors_2d(rows, cols, na, ne, frequency_hz=frequency, pixel_centers=True)
        a = steering[occupied][:, *target]
        covariance = np.outer(a, a.conj())
        for method in ("Bartlett", "MUSIC", "MVDR"):
            spectrum, purity = locate(covariance, (rows, cols), (na, ne), frequency, method, cells=cells)
            np.testing.assert_array_equal(np.unravel_index(spectrum.argmax(), spectrum.shape), target)
            self.assertAlmostEqual(purity, 1)
        with self.assertRaisesRegex(ValueError, "filled rectangle"):
            locate(covariance, (rows, cols), (na, ne), frequency, "Root-MUSIC", cells=cells)

    def test_dc_rejection(self):
        samples = np.ones((8, 4, 256), complex)
        self.assertEqual(np.max(abs(channelize(samples, np.ones(256), reject_dc=True))), 0)
        self.assertGreater(np.max(abs(channelize(samples, np.ones(256), reject_dc=False))), 0)

    def test_tall_camera_labels_vertically_resolved_arrivals(self):
        from demos.iq.camera.processing import peak_directions, flash_image

        spectrum = np.zeros((128, 64))
        spectrum[69, 10], spectrum[70, 40] = 1, 0.75
        self.assertEqual(len(peak_directions(spectrum, 0.1, array_rows=2)), 1)
        self.assertEqual(len(peak_directions(spectrum, 0.1, array_rows=4)), 2)
        self.assertGreater(flash_image(spectrum, array_rows=4)[70, 40], 0.7)


if __name__ == "__main__":
    unittest.main()

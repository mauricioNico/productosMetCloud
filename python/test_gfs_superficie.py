"""Pruebas numéricas sin GRIB ni red: python -m unittest discover -s python -p test_gfs_superficie.py."""
import unittest
from types import SimpleNamespace

import numpy as np

from gfs_superficie import (
    G, M_A_FT, altura_geopotencial_m, altura_lcl_agl_ft, humedad_fraccion,
    interp_perfil_atmosferico, niveles_sobre_terreno, presion_hpa,
)


class SuperficieTest(unittest.TestCase):
    def test_presion_pascales(self):
        self.assertAlmostEqual(presion_hpa(SimpleNamespace(values=96000, attrs={"units": "Pa"})), 960)
        self.assertAlmostEqual(presion_hpa(SimpleNamespace(values=960, attrs={"units": "hPa"})), 960)
        self.assertTrue(np.isnan(presion_hpa(None)))

    def test_geopotencial(self):
        np.testing.assert_allclose(
            altura_geopotencial_m(SimpleNamespace(values=[G * 191, G * 500], attrs={"units": "m**2 s**-2"})),
            [191, 500])
        np.testing.assert_allclose(
            altura_geopotencial_m(SimpleNamespace(values=[191, 500], attrs={"units": "gpm"})),
            [191, 500])

    def test_lcl_sobre_meseta(self):
        # El nivel 1000 está bajo el suelo. El LCL de prueba es exactamente 950.
        h = altura_lcl_agl_ft(950, 960, 191, [1000, 950, 925], [-150, 274, 490])
        self.assertAlmostEqual(h, (274 - 191) * M_A_FT)
        # Si está entre PSFC y el primer nivel válido, usar la superficie como ancla.
        p = np.sqrt(950 * 960)
        self.assertAlmostEqual(
            altura_lcl_agl_ft(p, 960, 191, [1000, 950, 925], [-150, 274, 490]),
            (274 - 191) * M_A_FT / 2)
        # Sumar la misma elevación al perfil y al suelo no cambia la altura AGL.
        self.assertAlmostEqual(
            altura_lcl_agl_ft(950, 960, 291, [1000, 950, 925], [-50, 374, 590]), h)

    def test_saturacion_en_superficie_y_datos_faltantes(self):
        self.assertEqual(altura_lcl_agl_ft(960, 960, 191, None, None), 0)
        self.assertTrue(np.isnan(altura_lcl_agl_ft(970, 960, 191, [950], [274])))
        self.assertTrue(np.isnan(altura_lcl_agl_ft(950, 960, np.nan, [950], [274])))
        self.assertTrue(np.isnan(altura_lcl_agl_ft(930, 960, 191, [950], [274])))
        self.assertTrue(np.isnan(altura_lcl_agl_ft(950, 960, 191, None, None)))

    def test_perfil_no_usa_humedad_subterranea(self):
        p = [1000, 975, 950, 925]
        rh = [100, 100, 60, 40]
        dest = [1000, 975, 960, 950, 937.5, 925]
        np.testing.assert_array_equal(niveles_sobre_terreno(p, 960), [False, False, True, True])
        np.testing.assert_allclose(interp_perfil_atmosferico(p, rh, dest, 960),
                                   [np.nan, np.nan, np.nan, 60, 50, 40], equal_nan=True)
        self.assertTrue(np.isnan(interp_perfil_atmosferico(p, rh, dest, np.nan)).all())

    def test_humedad_porcentual_seca(self):
        np.testing.assert_allclose(
            humedad_fraccion(SimpleNamespace(values=[0.5, 50, 100], attrs={"units": "%"})),
            [0.005, 0.5, 1])


if __name__ == "__main__":
    unittest.main()

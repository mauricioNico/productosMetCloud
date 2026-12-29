"""Integración con GRIB2 sintético, sin descargar datos históricos."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

import numpy as np

DISPONIBLE = all(importlib.util.find_spec(m) is not None for m in (
    "eccodes", "cfgrib", "xarray", "metpy", "matplotlib", "pandas"))


@unittest.skipUnless(DISPONIBLE, "Requiere dependencias de los productos GFS")
class SuperficieGribTest(unittest.TestCase):
    def test_sondeo_parte_de_superficie_y_lcl_agl(self):
        import eccodes as ec
        from sounding_gfs import preparar_perfiles, calcular_indices

        with tempfile.TemporaryDirectory() as carpeta:
            path = Path(carpeta) / "gfs_20261228_18_f012_Tm200_Bm800_L2650_R3350.grib2"
            with path.open("wb") as f:
                def campo(sn, tipo, nivel, valor):
                    muestra = "regular_ll_pl_grib2" if tipo == "isobaricInhPa" else "regular_ll_sfc_grib2"
                    h = ec.codes_grib_new_from_samples(muestra)
                    try:
                        for k, v in [
                            ("centre", "kwbc"), ("shortName", sn),
                            ("typeOfLevel", tipo), ("level", nivel),
                            ("dataDate", 20261228), ("dataTime", 1800), ("forecastTime", 12),
                            ("Ni", 2), ("Nj", 2),
                            ("latitudeOfFirstGridPointInDegrees", -64.0),
                            ("latitudeOfLastGridPointInDegrees", -64.25),
                            ("longitudeOfFirstGridPointInDegrees", 303.25),
                            ("longitudeOfLastGridPointInDegrees", 303.5),
                            ("iDirectionIncrementInDegrees", 0.25),
                            ("jDirectionIncrementInDegrees", 0.25),
                        ]:
                            ec.codes_set(h, k, v)
                        ec.codes_set_values(h, np.full(4, valor, dtype=float))
                        ec.codes_write(h, f)
                    finally:
                        ec.codes_release(h)

                for sn, tipo, nivel, valor in [
                    ("sp", "surface", 0, 96000), ("orog", "surface", 0, 191),
                    ("2t", "heightAboveGround", 2, 270.15),
                    ("2d", "heightAboveGround", 2, 268.15),
                    ("10u", "heightAboveGround", 10, 0),
                    ("10v", "heightAboveGround", 10, 8),
                ]:
                    campo(sn, tipo, nivel, valor)
                for nivel in (1000, 975, 950, 925, 900, 850, 800, 750, 700,
                              650, 600, 550, 500, 450, 400, 350, 300, 250, 200, 175, 150):
                    z = 191 + 8000 * np.log(960 / nivel)
                    t = 270.15 - (z - 191) * 0.0065
                    for sn, valor in [("t", t), ("r", 100 if nivel > 960 else 80),
                                      ("u", 3), ("v", 8), ("gh", z)]:
                        campo(sn, "isobaricInhPa", nivel, valor)

            p, T, Td, U, V, ds, superficie = preparar_perfiles(path, -64.2392, -56.6308)
            try:
                self.assertAlmostEqual(float(p[0].magnitude), 960)
                self.assertEqual(float(p[1].magnitude), 950)
                self.assertAlmostEqual(float(T[0].magnitude), -3, places=2)
                self.assertAlmostEqual(float(Td[0].magnitude), -5, places=2)
                indices = calcular_indices(p, T, Td, U, V, superficie)
                self.assertTrue(650 < indices["LCL_AGL_FT"] < 1100)
                self.assertAlmostEqual(indices["LCL_MSL_FT"] - indices["LCL_AGL_FT"],
                                       191 / 0.3048, places=2)
            finally:
                ds.close()


if __name__ == "__main__":
    unittest.main()

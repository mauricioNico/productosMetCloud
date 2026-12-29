    #!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
sounding_gfs.py

Genera un radiosondeo pronosticado tipo Skew-T / Log-P a partir de un GRIB2 GFS.

Uso:
    python sounding_gfs.py archivo_grib carpeta_salidas lat lon nombre_punto

Ejemplo:
    python python/sounding_gfs.py gribs/20260529/gfs_20260529_06_f024_Tm200_Bm800_L2650_R3350.grib2 salidas/20260529/soundings06 -34.92 -57.95 La_Plata

Requiere:
    pip install xarray cfgrib metpy matplotlib numpy pandas
"""

import sys
import re
import logging
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr
import matplotlib.pyplot as plt

from metpy.plots import SkewT
from metpy.units import units
import metpy.calc as mpcalc

from gfs_superficie import (
    elevacion_ad_ft,
    M_A_FT, altura_geopotencial_m, altura_lcl_agl_ft, humedad_fraccion,
    leer_altura_superficie, leer_campo_punto, leer_presion_superficie,
    temperatura_c,
)

logging.getLogger("cfgrib").setLevel(logging.ERROR)
logging.getLogger("eccodes").setLevel(logging.ERROR)

NIVEL_TOPE_HPA = 150.0
NIVEL_TOPE_BARBAS_HPA = 175.0

NIVELES_VIENTO_SIGNIFICATIVOS = np.array(
    [1000, 850, 700, 500, 400, 300, 250, 200, 150],
    dtype=float
)


def abrir_por_shortname(archivo, short_name, extra_filters=None):
    filtros = {"shortName": short_name}
    if extra_filters:
        filtros.update(extra_filters)

    try:
        return xr.open_dataset(
            archivo,
            engine="cfgrib",
            backend_kwargs={"filter_by_keys": filtros}
        )
    except Exception:
        return None


def abrir_con_filtros_posibles(archivo, filtros_posibles):
    for filtros in filtros_posibles:
        short_name = filtros.get("shortName")
        extra = {k: v for k, v in filtros.items() if k != "shortName"}
        ds = abrir_por_shortname(archivo, short_name, extra)
        if ds is not None and len(ds.data_vars) > 0:
            return ds
    return None


def seleccionar_punto(ds, lat, lon):
    if ds is None:
        return None

    lon_modelo = lon

    try:
        if "longitude" in ds.coords:
            max_lon = float(ds["longitude"].max())
            if max_lon > 180 and lon < 0:
                lon_modelo = lon + 360.0
    except Exception:
        pass

    try:
        return ds.sel(latitude=lat, longitude=lon_modelo, method="nearest")
    except Exception:
        return None


def extraer_variable_principal(ds):
    if ds is None or len(ds.data_vars) == 0:
        return None
    return ds[list(ds.data_vars)[0]]


def extraer_perfil_isobarico(ds, lat, lon):
    if ds is None:
        return None, None

    pto = seleccionar_punto(ds, lat, lon)
    if pto is None:
        return None, None

    da = extraer_variable_principal(pto)
    if da is None:
        return None, None

    eje = None

    for c in da.coords:
        if "isobaricInhPa" in c:
            eje = c
            break

    if eje is None:
        for d in da.dims:
            if "isobaricInhPa" in d:
                eje = d
                break

    if eje is None:
        return None, None

    try:
        niveles = np.asarray(da[eje].values, dtype=float)
        valores = np.asarray(da.values, dtype=float).squeeze()

        if valores.ndim != 1:
            valores = valores.reshape(-1)

        return niveles, valores
    except Exception:
        return None, None


def extraer_escalar_desde_ds(ds, lat, lon):
    if ds is None:
        return np.nan

    pto = seleccionar_punto(ds, lat, lon)
    if pto is None:
        return np.nan

    da = extraer_variable_principal(pto)
    if da is None:
        return np.nan

    try:
        return float(np.asarray(da.values).squeeze())
    except Exception:
        return np.nan


def obtener_datetime_valido(ds):
    if ds is None:
        return None

    try:
        if "valid_time" in ds.coords:
            valor = ds["valid_time"].values
            if np.isscalar(valor):
                return pd.to_datetime(valor)
            return pd.to_datetime(valor[0])
    except Exception:
        pass

    try:
        if "time" in ds.coords and "step" in ds.coords:
            tiempo = ds["time"].values
            paso = ds["step"].values

            if not np.isscalar(tiempo):
                tiempo = tiempo[0]
            if not np.isscalar(paso):
                paso = paso[0]

            return pd.to_datetime(tiempo) + pd.to_timedelta(paso)
    except Exception:
        pass

    return None


def obtener_hora_pronostico_desde_nombre(nombre):
    match = re.search(r"_f(\d{3})", nombre)
    if match:
        return int(match.group(1))
    return None


def obtener_ciclo_desde_nombre(nombre):
    match = re.search(r"gfs_(\d{8})_(\d{2})_f(\d{3})", nombre)
    if match:
        fecha = match.group(1)
        ciclo = match.group(2)
        fff = match.group(3)
        return fecha, ciclo, fff
    return None, None, None


def normalizar_temperatura_celsius(valores):
    valores = np.asarray(valores, dtype=float)
    return np.where(valores > 100, valores - 273.15, valores)


def normalizar_rh_fraccion(valores):
    valores = np.asarray(valores, dtype=float)
    valores = np.where(valores > 1.1, valores / 100.0, valores)
    return np.clip(valores, 0.01, 1.0)


def ordenar_xy_para_interp(x, y):
    """
    np.interp necesita que el eje x esté en orden ascendente.
    Los niveles isobáricos muchas veces vienen de 1000 a 100 hPa,
    por eso hay que ordenarlos antes de interpolar.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)

    mascara = np.isfinite(x) & np.isfinite(y)
    x = x[mascara]
    y = y[mascara]

    if len(x) == 0 or len(y) == 0:
        return x, y

    orden = np.argsort(x)
    return x[orden], y[orden]


def interp_isobarico_seguro(niveles_origen, valores_origen, niveles_destino):
    x, y = ordenar_xy_para_interp(niveles_origen, valores_origen)

    if len(x) == 0 or len(y) == 0:
        return np.full(len(niveles_destino), np.nan)

    return np.interp(
        niveles_destino,
        x,
        y,
        left=np.nan,
        right=np.nan
    )


def preparar_perfiles(archivo, lat, lon):
    ds_t = abrir_por_shortname(archivo, "t", {"typeOfLevel": "isobaricInhPa"})
    ds_r = abrir_por_shortname(archivo, "r", {"typeOfLevel": "isobaricInhPa"})
    ds_u = abrir_por_shortname(archivo, "u", {"typeOfLevel": "isobaricInhPa"})
    ds_v = abrir_por_shortname(archivo, "v", {"typeOfLevel": "isobaricInhPa"})

    # Altura geopotencial real del perfil para referir el LCL al terreno.
    ds_gh = abrir_por_shortname(archivo, "gh", {"typeOfLevel": "isobaricInhPa"})
    if ds_gh is None:
        ds_gh = abrir_por_shortname(archivo, "z", {"typeOfLevel": "isobaricInhPa"})

    ps = leer_presion_superficie(archivo, lat, lon, abrir_por_shortname, seleccionar_punto)
    zs = leer_altura_superficie(archivo, lat, lon, abrir_por_shortname, seleccionar_punto)
    if not np.isfinite(ps):
        raise RuntimeError("Falta la presión de superficie (SP/PRES); no se puede identificar el terreno.")

    def campo(candidatos):
        return leer_campo_punto(archivo, lat, lon, abrir_por_shortname,
                               seleccionar_punto, candidatos)

    ts = temperatura_c(campo([("2t", "heightAboveGround", 2),
                               ("t", "heightAboveGround", 2)]))
    tds = temperatura_c(campo([("2d", "heightAboveGround", 2),
                                ("dpt", "heightAboveGround", 2)]))
    if not np.isfinite(tds) and np.isfinite(ts):
        rh_s = float(np.asarray(humedad_fraccion(campo([
            ("2r", "heightAboveGround", 2), ("r", "heightAboveGround", 2)
        ]))).squeeze())
        if np.isfinite(rh_s) and rh_s > 0:
            tds = float(mpcalc.dewpoint_from_relative_humidity(
                ts * units.degC, rh_s * units.dimensionless).to("degC").magnitude)
    us_da = campo([("10u", "heightAboveGround", 10), ("u", "heightAboveGround", 10)])
    vs_da = campo([("10v", "heightAboveGround", 10), ("v", "heightAboveGround", 10)])
    us = float(np.asarray(us_da.values).squeeze()) if us_da is not None else np.nan
    vs = float(np.asarray(vs_da.values).squeeze()) if vs_da is not None else np.nan
    if not all(np.isfinite(x) for x in (ts, tds, us, vs)):
        raise RuntimeError("Faltan T/Td a 2 m o U/V a 10 m; no se puede iniciar la parcela SFC.")
    tds = min(tds, ts)

    p_z, z = extraer_perfil_isobarico(ds_gh, lat, lon)
    if ds_gh is not None and z is not None:
        da_z = extraer_variable_principal(seleccionar_punto(ds_gh, lat, lon))
        z = np.asarray(altura_geopotencial_m(da_z), dtype=float).reshape(-1)

    p_t, t = extraer_perfil_isobarico(ds_t, lat, lon)
    p_r, rh = extraer_perfil_isobarico(ds_r, lat, lon)
    p_u, u = extraer_perfil_isobarico(ds_u, lat, lon)
    p_v, v = extraer_perfil_isobarico(ds_v, lat, lon)

    if p_t is None or t is None:
        raise RuntimeError("No se pudo leer temperatura isobárica del GRIB.")
    if p_r is None or rh is None:
        raise RuntimeError("No se pudo leer humedad relativa isobárica del GRIB.")
    if p_u is None or u is None or p_v is None or v is None:
        raise RuntimeError("No se pudo leer viento isobárico U/V del GRIB.")

    # Eje principal: niveles donde existe temperatura.
    pres = np.asarray(p_t, dtype=float)
    temp_c = normalizar_temperatura_celsius(t)

    # Corregido: antes de interpolar, se ordena cada eje de presión.
    # Si no se hace esto, np.interp puede devolver todo NaN y el perfil queda vacío.
    # Filtrar también los orígenes, para no interpolar desde niveles bajo tierra.
    def interp_atm(p_src, valores):
        p_src = np.asarray(p_src, dtype=float)
        valores = np.asarray(valores, dtype=float)
        ok = np.isfinite(p_src) & (p_src < ps)
        return interp_isobarico_seguro(p_src[ok], valores[ok], pres)

    da_r = extraer_variable_principal(seleccionar_punto(ds_r, lat, lon))
    rh = np.asarray(humedad_fraccion(da_r), dtype=float).reshape(-1)
    rh_interp = interp_atm(p_r, rh)
    u_interp = interp_atm(p_u, u)
    v_interp = interp_atm(p_v, v)

    rh_frac = np.clip(rh_interp, 0.0001, 1.0)

    mascara = (
        np.isfinite(pres) &
        np.isfinite(temp_c) &
        np.isfinite(rh_frac) &
        np.isfinite(u_interp) &
        np.isfinite(v_interp) &
        (pres > 0) & (pres < ps)
    )

    pres = pres[mascara]
    temp_c = temp_c[mascara]
    rh_frac = rh_frac[mascara]
    u_interp = u_interp[mascara]
    v_interp = v_interp[mascara]

    if len(pres) < 3:
        raise RuntimeError(
            "El perfil quedó con menos de 3 niveles válidos. "
            "Revise si el GRIB tiene niveles isobáricos completos para ese punto."
        )

    # Skew-T espera presiones ordenadas de mayor a menor.
    orden = np.argsort(pres)[::-1]
    pres = pres[orden]
    temp_c = temp_c[orden]
    rh_frac = rh_frac[orden]
    u_interp = u_interp[orden]
    v_interp = v_interp[orden]

    print(f"Perfil válido: {len(pres)} niveles | "
          f"Presión máx={np.nanmax(pres):.0f} hPa | "
          f"Presión mín={np.nanmin(pres):.0f} hPa")

    # La parcela superficial se inicia en PSFC con T/Td de 2 m.
    td_perfil = mpcalc.dewpoint_from_relative_humidity(
        temp_c * units.degC, rh_frac * units.dimensionless).to("degC").magnitude
    p = np.r_[ps, pres] * units.hPa
    T = np.r_[ts, temp_c] * units.degC
    Td = np.r_[tds, td_perfil] * units.degC
    U = np.r_[us, u_interp] * units("m/s")
    V = np.r_[vs, v_interp] * units("m/s")
    print(f"SFC GFS: {ps:.1f} hPa | orografía={zs:.1f} m | T/Td={ts:.1f}/{tds:.1f} °C")
    return p, T, Td, U, V, ds_t, (ps, zs, p_z, z)


def _valor_en_presion(p, campo, nivel_hpa):
    """Interpola un campo isobárico al nivel solicitado."""
    p_asc = np.asarray(p.magnitude, dtype=float)[::-1]
    y_asc = np.asarray(campo.magnitude, dtype=float)[::-1]
    return np.interp(float(nivel_hpa), p_asc, y_asc)


def calcular_sweat(p, T, Td, U, V, tt):
    """Calcula el SWEAT clásico usando 850 y 500 hPa."""
    try:
        if not np.isfinite(tt):
            return np.nan
        pmin = np.nanmin(p.magnitude)
        pmax = np.nanmax(p.magnitude)
        if pmin > 500 or pmax < 850:
            return np.nan

        td850 = _valor_en_presion(p, Td.to("degC"), 850.0)
        u850 = _valor_en_presion(p, U.to("kt"), 850.0)
        v850 = _valor_en_presion(p, V.to("kt"), 850.0)
        u500 = _valor_en_presion(p, U.to("kt"), 500.0)
        v500 = _valor_en_presion(p, V.to("kt"), 500.0)

        spd850 = np.hypot(u850, v850)
        spd500 = np.hypot(u500, v500)
        dir850 = (np.degrees(np.arctan2(-u850, -v850)) + 360.0) % 360.0
        dir500 = (np.degrees(np.arctan2(-u500, -v500)) + 360.0) % 360.0

        term_td = 12.0 * max(td850, 0.0)
        term_tt = 20.0 * max(tt - 49.0, 0.0)
        term_wind = 2.0 * spd850 + spd500

        shear_term = 0.0
        delta = (dir500 - dir850) % 360.0
        if (130.0 <= dir850 <= 250.0 and
                210.0 <= dir500 <= 310.0 and
                delta > 0.0 and
                spd850 >= 15.0 and
                spd500 >= 15.0):
            shear_term = 125.0 * (np.sin(np.radians(delta)) + 0.2)

        return float(term_td + term_tt + term_wind + shear_term)
    except Exception as e:
        print(f"⚠ No se pudo calcular SWEAT: {e}")
        return np.nan


def calcular_temperatura_convectiva(p, T, Td):
    """Temperatura convectiva aproximada a partir del CCL."""
    try:
        ccl_p, ccl_t, conv_t = mpcalc.ccl(p, T, Td)
        return float(conv_t.to("degC").magnitude)
    except Exception as e:
        print(f"⚠ No se pudo calcular temperatura convectiva: {e}")
        return np.nan


def calcular_indices(p, T, Td, U, V, superficie):
    indices = {
        "LCL": np.nan,
        "LCL_AGL_FT": np.nan,
        "LCL_MSL_FT": np.nan,
        "SFC_HGT_FT": superficie[1] * M_A_FT,
        "SFC_P_HPA": superficie[0],
        "SBCAPE": np.nan,
        "SBCIN": np.nan,
        "MLCAPE": np.nan,
        "MLCIN": np.nan,
        "MUCAPE": np.nan,
        "MUCIN": np.nan,
        "MU_P": np.nan,
        "MU_T": np.nan,
        "MU_TD": np.nan,
        "LI": np.nan,
        "K": np.nan,
        "TT": np.nan,
        "SWEAT": np.nan,
        "PWAT": np.nan,
        "TC": np.nan,
        "parcel_profile_sfc": None,
        "parcel_profile_mu": None
    }

    if len(p) < 3:
        return indices

    try:
        lcl_p, _ = mpcalc.lcl(p[0], T[0], Td[0])
        indices["LCL"] = float(lcl_p.to("hPa").magnitude)
        indices["LCL_AGL_FT"] = altura_lcl_agl_ft(indices["LCL"], *superficie)
        if np.isfinite(indices["LCL_AGL_FT"]):
            indices["LCL_MSL_FT"] = indices["LCL_AGL_FT"] + indices["SFC_HGT_FT"]
    except Exception as e:
        print(f"⚠ No se pudo calcular LCL: {e}")

    try:
        prof = mpcalc.parcel_profile(p, T[0], Td[0])
        indices["parcel_profile_sfc"] = prof
        cape, cin = mpcalc.cape_cin(p, T, Td, prof)
        indices["SBCAPE"] = float(cape.to("J/kg").magnitude)
        indices["SBCIN"] = float(cin.to("J/kg").magnitude)

        pres_asc = p.magnitude[::-1]
        temp_asc = T.to("degC").magnitude[::-1]
        prof_asc = prof.to("degC").magnitude[::-1]
        if np.nanmin(p.magnitude) <= 500.0 <= np.nanmax(p.magnitude):
            t500 = np.interp(500.0, pres_asc, temp_asc)
            parcel500 = np.interp(500.0, pres_asc, prof_asc)
            indices["LI"] = float(t500 - parcel500)
    except Exception as e:
        print(f"⚠ No se pudo calcular parcela superficial/CAPE/LI: {e}")

    try:
        mlcape, mlcin = mpcalc.mixed_layer_cape_cin(p, T, Td, depth=100 * units.hPa)
        indices["MLCAPE"] = float(mlcape.to("J/kg").magnitude)
        indices["MLCIN"] = float(mlcin.to("J/kg").magnitude)
    except Exception as e:
        print(f"⚠ No se pudo calcular MLCAPE/MLCIN: {e}")

    try:
        mu_p, mu_t, mu_td, mu_idx = mpcalc.most_unstable_parcel(
            p, T, Td, depth=300 * units.hPa
        )
        indices["MU_P"] = float(mu_p.to("hPa").magnitude)
        indices["MU_T"] = float(mu_t.to("degC").magnitude)
        indices["MU_TD"] = float(mu_td.to("degC").magnitude)

        mucape, mucin = mpcalc.most_unstable_cape_cin(
            p, T, Td, depth=300 * units.hPa
        )
        indices["MUCAPE"] = float(mucape.to("J/kg").magnitude)
        indices["MUCIN"] = float(mucin.to("J/kg").magnitude)

        mu_profile = mpcalc.parcel_profile(p[mu_idx:], mu_t, mu_td)
        full_mu = np.full(len(p), np.nan) * units.degC
        full_mu[mu_idx:] = mu_profile.to("degC")
        indices["parcel_profile_mu"] = full_mu
    except Exception as e:
        print(f"⚠ No se pudo calcular parcela MU/MUCAPE: {e}")

    try:
        if np.nanmin(p.magnitude) <= 500 and np.nanmax(p.magnitude) >= 850:
            indices["K"] = float(mpcalc.k_index(p, T, Td).magnitude)
            indices["TT"] = float(mpcalc.total_totals_index(p, T, Td).magnitude)
    except Exception as e:
        print(f"⚠ No se pudo calcular K/TT: {e}")

    indices["SWEAT"] = calcular_sweat(p, T, Td, U, V, indices["TT"])
    indices["TC"] = calcular_temperatura_convectiva(p, T, Td)

    try:
        pw = mpcalc.precipitable_water(p, Td)
        indices["PWAT"] = float(pw.to("mm").magnitude)
    except Exception as e:
        print(f"⚠ No se pudo calcular PWAT: {e}")

    return indices


def categoria_color(nombre, valor):
    """Devuelve color de lectura rápida según umbrales operativos/clásicos."""
    if not np.isfinite(valor):
        return "black"

    if nombre == "LI":
        if valor <= -8:
            return "darkred"
        if valor <= -4:
            return "red"
        if valor <= -1:
            return "darkorange"
        return "steelblue"

    if nombre == "K":
        if valor >= 36:
            return "darkred"
        if valor >= 31:
            return "red"
        if valor >= 26:
            return "darkorange"
        if valor >= 21:
            return "goldenrod"
        return "steelblue"

    if nombre == "TT":
        if valor >= 56:
            return "darkred"
        if valor >= 50:
            return "red"
        if valor >= 48:
            return "darkorange"
        if valor >= 44:
            return "goldenrod"
        return "steelblue"

    if nombre in ("SBCAPE", "MLCAPE", "MUCAPE"):
        if valor >= 4000:
            return "darkred"
        if valor >= 2500:
            return "red"
        if valor >= 1000:
            return "darkorange"
        if valor > 0:
            return "goldenrod"
        return "steelblue"

    if nombre == "SWEAT":
        if valor >= 400:
            return "darkred"
        if valor >= 300:
            return "red"
        if valor >= 250:
            return "darkorange"
        if valor >= 150:
            return "goldenrod"
        return "steelblue"

    return "black"


def dibujar_panel_indices(skew, indices):
    """Panel coloreado con índices termodinámicos/dinámicos."""
    filas = [
        ("LCL GFS", fmt_indice(indices["LCL_AGL_FT"], 0, " ft AGL"), "black"),
        ("LCL MSL", fmt_indice(indices["LCL_MSL_FT"], 0, " ft"), "black"),
        ("Orog. GFS", fmt_indice(indices["SFC_HGT_FT"], 0, " ft MSL"), "black"),
        ("P SFC", fmt_indice(indices["SFC_P_HPA"], 1, " hPa"), "black"),
        ("SBCAPE", fmt_indice(indices["SBCAPE"], 0, " J/kg"), categoria_color("SBCAPE", indices["SBCAPE"])),
        ("SBCIN", fmt_indice(indices["SBCIN"], 0, " J/kg"), "black"),
        ("MLCAPE", fmt_indice(indices["MLCAPE"], 0, " J/kg"), categoria_color("MLCAPE", indices["MLCAPE"])),
        ("MUCAPE", fmt_indice(indices["MUCAPE"], 0, " J/kg"), categoria_color("MUCAPE", indices["MUCAPE"])),
        ("MUCIN", fmt_indice(indices["MUCIN"], 0, " J/kg"), "black"),
        ("MU", f'{fmt_indice(indices["MU_P"], 0, "hPa")} T/Td {fmt_indice(indices["MU_T"], 0, "°")}/{fmt_indice(indices["MU_TD"], 0, "°")}', "black"),
        ("Tc", fmt_indice(indices["TC"], 1, " °C"), "black"),
        ("LI", fmt_indice(indices["LI"], 1, ""), categoria_color("LI", indices["LI"])),
        ("K", fmt_indice(indices["K"], 1, ""), categoria_color("K", indices["K"])),
        ("TT", fmt_indice(indices["TT"], 1, ""), categoria_color("TT", indices["TT"])),
        ("SWEAT", fmt_indice(indices["SWEAT"], 0, ""), categoria_color("SWEAT", indices["SWEAT"])),
        ("PWAT", fmt_indice(indices["PWAT"], 1, " mm"), "black"),
    ]

    if np.isfinite(indices.get("AD_HGT_FT", np.nan)):
        filas[2:2] = [
            ("LCL rel. AD*", fmt_indice(indices["LCL_AD_AGL_FT"], 0, " ft"), "black"),
            ("Elev. AD", fmt_indice(indices["AD_HGT_FT"], 0, " ft MSL"), "black"),
            ("*Referencia", "geométrica, no techo", "black"),
        ]
    x0, y0, dy = 0.018, 0.032, 0.023
    skew.ax.text(
        x0 - 0.008, y0 - 0.010,
        "\n".join([" " * 46] * (len(filas) + 1)),
        transform=skew.ax.transAxes,
        fontsize=8.0, va="bottom", ha="left",
        bbox=dict(boxstyle="round", facecolor="white", alpha=0.88, edgecolor="gray")
    )
    for i, (nom, val, color) in enumerate(filas):
        skew.ax.text(
            x0, y0 + i * dy, f"{nom}: {val}",
            transform=skew.ax.transAxes,
            fontsize=7.8, va="bottom", ha="left",
            color=color, fontweight="bold" if color != "black" else "normal",
            zorder=8
        )

def fmt_indice(valor, decimales=0, unidad=""):
    if not np.isfinite(valor):
        return "s/d"
    return f"{valor:.{decimales}f}{unidad}"


def presion_a_pies_estandar(p_hpa):
    """
    Convierte presión en hPa a altura aproximada en pies usando atmósfera estándar.

    Importante:
    - No es altura geopotencial real del modelo.
    - Sirve como referencia operativa rápida para ubicar niveles en el sondeo.
    """
    try:
        altura = mpcalc.pressure_to_height_std(float(p_hpa) * units.hPa)
        return float(altura.to("feet").magnitude)
    except Exception:
        return np.nan


def anotar_temperatura_y_altura_desde_500(skew, p, T):
    """
    Anota sobre la curva de temperatura el valor térmico desde 500 hPa hacia arriba,
    cada 50 hPa, junto con la altura aproximada expresada en centenas de pies.

    Ejemplo de etiqueta:
        -22°C / 182

    Donde 182 representa aproximadamente 18.200 pies.
    """
    try:
        p_hpa = np.asarray(p.magnitude, dtype=float)
        t_c = np.asarray(T.to("degC").magnitude, dtype=float)

        mascara = np.isfinite(p_hpa) & np.isfinite(t_c)
        p_hpa = p_hpa[mascara]
        t_c = t_c[mascara]

        if len(p_hpa) == 0:
            return

        # Para interpolar, la presión debe estar en orden ascendente.
        orden = np.argsort(p_hpa)
        p_asc = p_hpa[orden]
        t_asc = t_c[orden]

        nivel_inferior = 500.0
        nivel_superior = max(float(NIVEL_TOPE_HPA), float(np.nanmin(p_asc)))

        niveles = np.arange(nivel_inferior, nivel_superior - 1, -50.0)

        for nivel in niveles:
            if nivel < np.nanmin(p_asc) or nivel > np.nanmax(p_asc):
                continue

            temp_nivel = np.interp(nivel, p_asc, t_asc)
            altura_ft = presion_a_pies_estandar(nivel)

            if not np.isfinite(temp_nivel) or not np.isfinite(altura_ft):
                continue

            altura_centenas_ft = altura_ft / 100.0

            skew.ax.text(
                temp_nivel + 1.0,
                nivel,
                f"{temp_nivel:.0f}°C / {altura_centenas_ft:.0f}",
                fontsize=7,
                color="red",
                ha="left",
                va="center",
                bbox=dict(
                    boxstyle="round,pad=0.15",
                    facecolor="white",
                    alpha=0.65,
                    edgecolor="none"
                ),
                zorder=5
            )

    except Exception as e:
        print(f"⚠ No se pudieron anotar temperaturas y alturas desde 500 hPa: {e}")


def filtrar_perfil_hasta_150_hpa(p, T, Td, U, V):
    """
    Limita el perfil al tramo 1000-150 hPa.

    El GFS puede traer niveles muy altos, incluso 100, 70, 50, 30, 20, 10, 5 y 1 hPa.
    Para un sondeo operativo más legible se corta en 150 hPa.
    """
    try:
        mascara = p.magnitude >= NIVEL_TOPE_HPA

        p = p[mascara]
        T = T[mascara]
        Td = Td[mascara]
        U = U[mascara]
        V = V[mascara]

        if len(p) < 3:
            raise RuntimeError(
                "El perfil quedó con menos de 3 niveles luego de limitarlo a 150 hPa."
            )

        print(
            f"Perfil graficado: {len(p)} niveles | "
            f"Presión máx={np.nanmax(p.magnitude):.0f} hPa | "
            f"Presión mín={np.nanmin(p.magnitude):.0f} hPa"
        )

        return p, T, Td, U, V

    except Exception as e:
        raise RuntimeError(f"No se pudo filtrar el perfil hasta 150 hPa: {e}")


def graficar_barbas_niveles_significativos(skew, p, U, V):
    """
    Grafica viento solo en niveles significativos:
    1000, 850, 700, 500, 400, 300, 250, 200 y 150 hPa.

    Si el GRIB no trae exactamente un nivel, se usa el más cercano dentro de una tolerancia.
    """
    try:
        p_hpa = np.asarray(p.magnitude, dtype=float)
        u_kt = np.asarray(U.to("kt").magnitude, dtype=float)
        v_kt = np.asarray(V.to("kt").magnitude, dtype=float)

        niveles = []
        u_sel = []
        v_sel = []

        for nivel in NIVELES_VIENTO_SIGNIFICATIVOS:
            if nivel < NIVEL_TOPE_BARBAS_HPA:
                continue
            if len(p_hpa) == 0:
                continue

            idx = int(np.nanargmin(np.abs(p_hpa - nivel)))
            diferencia = abs(p_hpa[idx] - nivel)

            # Tolerancia para aceptar el nivel más cercano.
            # En GFS normalmente existen estos niveles exactos.
            if np.isfinite(diferencia) and diferencia <= 30:
                niveles.append(p_hpa[idx])
                u_sel.append(u_kt[idx])
                v_sel.append(v_kt[idx])

        if len(niveles) == 0:
            print("⚠ No se encontraron niveles válidos para graficar barbas de viento.")
            return

        skew.plot_barbs(
            np.asarray(niveles) * units.hPa,
            np.asarray(u_sel) * units.kt,
            np.asarray(v_sel) * units.kt
        )

        niveles_txt = ", ".join(f"{n:.0f}" for n in niveles)
        print(f"Barbas de viento graficadas en niveles hPa: {niveles_txt}")

    except Exception as e:
        print(f"⚠ No se pudieron graficar las barbas de viento: {e}")


def generar_sounding(archivo, carpeta_salidas, lat, lon, nombre_punto):
    carpeta_salidas.mkdir(parents=True, exist_ok=True)

    p, T, Td, U, V, ds_t, superficie = preparar_perfiles(archivo, lat, lon)

    # Se limita el sondeo a 150 hPa para evitar graficar niveles estratosféricos
    # innecesarios y para mantener una escala más útil en el análisis operativo.
    p, T, Td, U, V = filtrar_perfil_hasta_150_hpa(p, T, Td, U, V)

    indices = calcular_indices(p, T, Td, U, V, superficie)

    indices["AD_HGT_FT"] = elevacion_ad_ft(nombre_punto)
    indices["LCL_AD_AGL_FT"] = indices["LCL_MSL_FT"] - indices["AD_HGT_FT"]

    fecha, ciclo, fff = obtener_ciclo_desde_nombre(archivo.name)
    valid_time = obtener_datetime_valido(ds_t)

    fig = plt.figure(figsize=(10, 10))
    skew = SkewT(fig, rotation=45)

    skew.plot(p, T, "red", linewidth=2.0, label="T")
    skew.plot(p, Td, "green", linewidth=2.0, label="Td")

    # Temperatura y altura aproximada cada 50 hPa desde 500 hPa hacia arriba.
    anotar_temperatura_y_altura_desde_500(skew, p, T)

    if indices["parcel_profile_sfc"] is not None:
        try:
            skew.plot(p, indices["parcel_profile_sfc"], "black", linewidth=1.3, linestyle="--", label="Parcela SFC")
        except Exception as e:
            print(f"⚠ No se pudo graficar la parcela SFC: {e}")

    if indices["parcel_profile_mu"] is not None:
        try:
            skew.plot(p, indices["parcel_profile_mu"], color="purple", linewidth=1.5, linestyle="-.", label=f"Parcela MU ({indices['MU_P']:.0f} hPa)")
        except Exception as e:
            print(f"⚠ No se pudo graficar la parcela MU: {e}")

    # Viento en niveles significativos.
    graficar_barbas_niveles_significativos(skew, p, U, V)

    ps = superficie[0]
    limite_inferior = max(1000.0, np.ceil((ps + 1) / 25.0) * 25.0)
    skew.ax.set_ylim(limite_inferior, NIVEL_TOPE_HPA)
    if ps < limite_inferior:
        skew.ax.axhspan(ps, limite_inferior, color="#eeeeee", alpha=0.85, zorder=1)
    skew.ax.axhline(ps, color="#666666", linewidth=0.8, linestyle="--", zorder=3)
    skew.ax.set_xlim(-45, 35)
    skew.ax.set_xlabel("Temperatura (°C)")
    skew.ax.set_ylabel("Presión (hPa)")
    skew.ax.grid(True, linestyle="--", alpha=0.45)

    try:
        skew.plot_dry_adiabats(alpha=0.35)
        skew.plot_moist_adiabats(alpha=0.35)
        skew.plot_mixing_lines(alpha=0.25)
    except Exception:
        pass

    # Encabezado compacto: evita superposición con nombres de localidad largos.
    titulo = nombre_punto.replace("_", " ")
    meta = f"{lat:.2f}, {lon:.2f}"
    if fecha and ciclo and fff:
        meta += f" | {fecha} {ciclo}Z f{fff}"
    if valid_time is not None:
        meta += f" | Vál. {pd.to_datetime(valid_time).strftime('%d/%m %HZ')}"

    skew.ax.set_title(titulo, loc="left", fontsize=12, fontweight="bold", pad=8)
    skew.ax.text(
        0.99, 1.012, meta,
        transform=skew.ax.transAxes,
        fontsize=8, ha="right", va="bottom",
        clip_on=False
    )

    dibujar_panel_indices(skew, indices)

    # La leyenda se coloca fuera del margen derecho, para no tapar las barbas.
    skew.ax.legend(
        loc="upper left",
        bbox_to_anchor=(1.01, 0.88),
        fontsize=8,
        borderaxespad=0.0
    )

    nombre_limpio = re.sub(r"[^A-Za-z0-9_\-]", "_", nombre_punto)
    fff_salida = fff if fff else f"{obtener_hora_pronostico_desde_nombre(archivo.name) or 0:03d}"
    salida = carpeta_salidas / f"sounding_{nombre_limpio}_f{fff_salida}.png"

    plt.savefig(salida, dpi=150, bbox_inches="tight")
    plt.close(fig)

    print(f"✔ Sounding generado: {salida.resolve()}")
    return salida


def main():
    print("Usando sounding_gfs.py v6 - superficie GFS real y LCL ft AGL")

    if len(sys.argv) < 6:
        print("Uso: sounding_gfs.py archivo_grib carpeta_salidas lat lon nombre_punto")
        sys.exit(1)

    archivo = Path(sys.argv[1])
    carpeta_salidas = Path(sys.argv[2])
    lat = float(sys.argv[3])
    lon = float(sys.argv[4])
    nombre_punto = sys.argv[5]

    if not archivo.exists():
        print(f"❌ No existe el archivo GRIB: {archivo}")
        sys.exit(1)

    try:
        generar_sounding(archivo, carpeta_salidas, lat, lon, nombre_punto)
    except Exception as e:
        print(f"❌ Error generando sounding: {e}")
        print("Detalle técnico:")
        import traceback
        traceback.print_exc()
        sys.exit(1)


if __name__ == "__main__":
    main()

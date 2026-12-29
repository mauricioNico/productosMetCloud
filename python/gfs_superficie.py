"""Referencias verticales del GFS (presión en hPa y geopotencial en m)."""

import numpy as np

G = 9.80665
M_A_FT = 1.0 / 0.3048


def unidades(da):
    return str(da.attrs.get("units", "")).lower().strip().replace(" ", "")


def presion_hpa(da):
    if da is None:
        return np.nan
    try:
        p = float(np.asarray(da.values).squeeze())
    except (ValueError, TypeError):
        return np.nan
    u = unidades(da)
    if u in ("pa", "pascal", "pascals") or (not u and p > 2000):
        p /= 100.0
    elif u not in ("", "hpa", "mb", "mbar", "millibar", "millibars"):
        return np.nan
    return p if np.isfinite(p) and 0 < p <= 1100 else np.nan


def altura_geopotencial_m(da):
    """Convierte HGT (gpm/m) o geopotencial (m²/s²) a metros geopotenciales."""
    if da is None:
        return np.nan
    h = np.asarray(da.values, dtype=float)
    u = unidades(da)
    if u in ("m**2s**-2", "m2s-2", "m^2s^-2", "m2/s2", "m²/s²", "m²s⁻²",
             "jkg-1", "j/kg", "jkg**-1"):
        return h / G
    # cfgrib identifica el geopotencial por shortName z.
    if not u and da.attrs.get("GRIB_shortName") == "z":
        return h / G
    if u in ("", "m", "gpm", "meter", "metre", "meters", "metres"):
        return h
    return np.full_like(h, np.nan)


def temperatura_c(da):
    if da is None:
        return np.nan
    t = float(np.asarray(da.values).squeeze())
    u = unidades(da)
    if u in ("k", "kelvin") or (not u and t > 100):
        t -= 273.15
    return t


def humedad_fraccion(da):
    if da is None:
        return np.nan
    r = np.asarray(da.values, dtype=float)
    u = unidades(da)
    if u in ("%", "percent", "percentage") or (
        not u and np.any(np.isfinite(r) & (r > 1.1))
    ):
        r = r / 100.0
    return np.clip(r, 0.0, 1.0)


def leer_campo_punto(archivo, lat, lon, abrir, seleccionar, candidatos):
    """Lee el primer campo válido y cierra su dataset."""
    for short_name, tipo, nivel in candidatos:
        filtros = {"typeOfLevel": tipo}
        if nivel is not None:
            filtros["level"] = nivel
        ds = abrir(archivo, short_name, filtros)
        if ds is None:
            continue
        try:
            punto = seleccionar(ds, lat, lon)
            if punto is not None and len(punto.data_vars):
                da = punto[list(punto.data_vars)[0]].load()
                if np.any(np.isfinite(da.values)):
                    return da
        finally:
            ds.close()
    return None


def leer_presion_superficie(archivo, lat, lon, abrir, seleccionar):
    da = leer_campo_punto(archivo, lat, lon, abrir, seleccionar,
                          [("sp", "surface", None), ("pres", "surface", None)])
    return presion_hpa(da)


def leer_altura_superficie(archivo, lat, lon, abrir, seleccionar):
    da = leer_campo_punto(archivo, lat, lon, abrir, seleccionar,
                          [("orog", "surface", None), ("gh", "surface", None),
                           ("z", "surface", None)])
    return float(np.asarray(altura_geopotencial_m(da)).squeeze())


def niveles_sobre_terreno(p, ps):
    """Excluye presiones inferiores al terreno: p > ps; igualdad es superficie."""
    p = np.asarray(p, dtype=float)
    return np.isfinite(p) & np.isfinite(ps) & (p > 0) & (p <= ps)


def interp_perfil_atmosferico(p, valores, destino, ps):
    """No interpola con niveles extrapolados bajo tierra ni fuera del perfil."""
    destino = np.asarray(destino, dtype=float)
    out = np.full(destino.shape, np.nan)
    if p is None or valores is None or not np.isfinite(ps):
        return out
    p = np.asarray(p, dtype=float)
    valores = np.asarray(valores, dtype=float)
    ok = niveles_sobre_terreno(p, ps) & np.isfinite(valores)
    if not np.any(ok):
        return out
    orden = np.argsort(p[ok])
    pp, vv = p[ok][orden], valores[ok][orden]
    validos = niveles_sobre_terreno(destino, ps)
    out[validos] = np.interp(destino[validos], pp, vv, left=np.nan, right=np.nan)
    return out


def altura_lcl_agl_ft(p_lcl, ps, zs, p_niveles, z_niveles):
    """LCL AGL del modelo: interpolación en log(p) usando la superficie real
    del GFS como ancla. No extrapola ni usa atmósfera estándar.
    """
    if not all(np.isfinite(v) for v in (p_lcl, ps, zs)) or not 0 < p_lcl <= ps + 1e-6:
        return np.nan
    if np.isclose(p_lcl, ps, rtol=0.0, atol=1e-6):
        return 0.0
    if p_niveles is None or z_niveles is None:
        return np.nan
    p = np.asarray(p_niveles, dtype=float)
    z = np.asarray(z_niveles, dtype=float)
    ok = niveles_sobre_terreno(p, ps) & (p < ps) & np.isfinite(z) & (z >= zs)
    pp = np.r_[p[ok], ps]
    zz = np.r_[z[ok], zs]
    orden = np.argsort(pp)
    pp, zz = pp[orden], zz[orden]
    if p_lcl < pp[0] or np.any(np.diff(zz) > 0):
        return np.nan
    zlcl = np.interp(np.log(p_lcl), np.log(pp), zz)
    return max(0.0, zlcl - zs) * M_A_FT


# Elevaciones verificadas de aeródromos, en pies MSL.
def elevacion_ad_ft(nombre):
    return {"marambio": 628.0}.get(nombre.strip().lower(), np.nan)


def presion_a_altura_msl(ps, zs, p, z, altura_m):
    """Presión interpolada en log(p) a una altura MSL; sin extrapolación."""
    if p is None or z is None or not all(np.isfinite(v) for v in (ps, zs, altura_m)):
        return np.nan
    p, z = np.asarray(p, dtype=float), np.asarray(z, dtype=float)
    ok = niveles_sobre_terreno(p, ps) & (p < ps) & np.isfinite(z) & (z > zs)
    pp, zz = np.r_[ps, p[ok]], np.r_[zs, z[ok]]
    orden = np.argsort(zz)
    pp, zz = pp[orden], zz[orden]
    if np.any(np.diff(zz) <= 0) or np.any(np.diff(pp) >= 0):
        return np.nan
    return float(np.exp(np.interp(altura_m, zz, np.log(pp), left=np.nan, right=np.nan)))

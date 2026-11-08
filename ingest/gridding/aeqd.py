"""Grillado polar → malla regular AEQD centrada en el radar.

Nearest neighbor sobre niveles crudos: cada pixel toma el nivel del
(radial, gate) más cercano. Celda = gate nativo, extensión = rango nativo,
así el peor caso (N0B) queda en 3680×3680 bajo el cap de textura WebGL.

La malla se construye directamente en metros radar-céntricos: en AEQD
centrada en el radar, distancia y azimut desde el origen son exactos,
no hay reproyección que hacer.
"""

import logging
from dataclasses import dataclass

import numpy as np

from ingest.decoder.level3 import LEVEL_BELOW_THRESHOLD, RadialProduct

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AeqdGrid:
    data: np.ndarray  # (size, size) uint8, fila 0 = norte
    size: int
    cell_m: float
    half_extent_m: float  # extensión desde el centro; origen = (-half, +half)
    proj4: str


def radar_proj4(lat: float, lon: float) -> str:
    return f"+proj=aeqd +lat_0={lat} +lon_0={lon} +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"


# Cortes sobre el hueco máximo entre azimuts consecutivos, en múltiplos del
# paso nominal `az_width`. Con el jitter observado de ±0,2·az_width, un
# barrido completo nunca pasa de 1,4·az_width, un radial perdido llega hasta
# 2,4·az_width y dos perdidos arrancan en 2,6·az_width. Por encima del primer
# corte se avisa (el radial anterior se ensancha, el raster sigue siendo
# utilizable); por encima del segundo el barrido está roto y es error.
WARN_AZ_GAP_FACTOR = 1.5
MAX_AZ_GAP_FACTOR = 2.5


def _radial_for_bin(
    az_start: np.ndarray, n_radials: int, az_width: float, label: str
) -> np.ndarray:
    """Índice de radial para cada bin de azimut uniforme (ancho `az_width`).

    Los radiales llegan en orden de escaneo empezando en un azimut
    arbitrario, y su azimut trae jitter respecto a la rejilla nominal
    (±0,1° sobre pasos de 0,5° en productos de súper-resolución). Redondear
    cada azimut a su bin hace que dos vecinos caigan a veces en el mismo,
    así que se asigna por rango circular: los radiales ordenados por azimut
    ocupan bins consecutivos a partir del bin redondeado del primero. Con
    azimuts sin colisión el resultado es idéntico al del redondeo directo;
    con jitter que colisiona, sigue siendo una permutación válida.
    """
    az = az_start % 360.0
    order = np.argsort(az, kind="stable")
    gaps = np.diff(np.concatenate([az[order], az[order[:1]] + 360.0]))
    gap = float(gaps.max())
    if gap > MAX_AZ_GAP_FACTOR * az_width:
        raise ValueError(
            f"hueco de {gap:.2f}° entre radiales: no cubren el círculo "
            f"(paso nominal {az_width:.2f}°)"
        )
    if gap > WARN_AZ_GAP_FACTOR * az_width:
        log.warning(
            "%s: hueco de %.2f° entre radiales (paso nominal %.2f°, %d radiales); "
            "falta al menos un radial y el anterior se ensancha",
            label,
            gap,
            az_width,
            n_radials,
        )

    anchor = int(np.round(az[order[0]] / az_width)) % n_radials
    bins = np.empty(n_radials, dtype=np.intp)
    bins[order] = (anchor + np.arange(n_radials)) % n_radials
    radial_for_bin = np.empty(n_radials, dtype=np.intp)
    radial_for_bin[bins] = np.arange(n_radials)
    return radial_for_bin


def grid_radial(prod: RadialProduct) -> AeqdGrid:
    n_radials = prod.n_radials
    gate_w = prod.spec.gate_width_m
    half = prod.max_range_m
    size = 2 * prod.n_gates
    cell = gate_w

    az_width = 360.0 / n_radials
    radial_for_bin = _radial_for_bin(
        prod.az_start, n_radials, az_width, f"{prod.site_id}/{prod.spec.mnemonic}"
    )

    # Centros de pixel: x este, y norte; fila 0 arriba (norte).
    centers = -half + (np.arange(size) + 0.5) * cell
    xx = centers[np.newaxis, :]
    yy = -centers[:, np.newaxis]

    rng = np.hypot(xx, yy)
    az = np.degrees(np.arctan2(xx, yy)) % 360.0  # 0 = norte, horario

    pix_bin = np.floor_divide(az, az_width).astype(np.intp) % n_radials
    rad_idx = radial_for_bin[pix_bin]
    # Índice de gate por geometría nominal del producto (el gate_scale del
    # paquete es un artefacto inconsistente entre productos y se ignora).
    gate_idx = np.floor(rng / gate_w).astype(np.intp)

    valid = gate_idx < prod.n_gates
    data = np.full((size, size), LEVEL_BELOW_THRESHOLD, dtype=np.uint8)
    data[valid] = prod.levels[rad_idx[valid], gate_idx[valid]]

    return AeqdGrid(
        data=data,
        size=size,
        cell_m=cell,
        half_extent_m=half,
        proj4=radar_proj4(prod.lat, prod.lon),
    )

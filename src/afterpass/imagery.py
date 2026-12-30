"""Public true-colour pictures of a scene from GIBS, NASA's image service."""

from __future__ import annotations

import io
import math
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from PIL import Image

from . import AfterpassError
from .scenes import Scene

GIBS = "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi"
SIZE = 800
KM_PER_DEGREE = 111.32
# Above this share of empty pixels the pass did not really cover the place.
MAX_EMPTY = 0.2
# GIBS now and then answers a good request with an internal error (11 of 32 tries
# on 2026-12-30). Asking again works.
TRIES = 6
PAUSE_SECONDS = 0.5


def box(lat: float, lon: float, width_km: float) -> tuple[float, float, float, float]:
    """(south, west, north, east) of a square on the ground, kept on the map."""
    half_lat = width_km / 2 / KM_PER_DEGREE
    half_lon = min(half_lat / max(math.cos(math.radians(lat)), 0.01), 180)
    lat = max(-90 + half_lat, min(90 - half_lat, lat))
    lon = max(-180 + half_lon, min(180 - half_lon, lon))
    return lat - half_lat, lon - half_lon, lat + half_lat, lon + half_lon


def to_jpeg(png: bytes) -> bytes | None:
    """The picture as JPEG, or None when too much of it is empty.

    GIBS answers a day without a pass with a valid, fully transparent picture.
    """
    try:
        image = Image.open(io.BytesIO(png)).convert("RGBA")
    except OSError as error:
        raise AfterpassError("GIBS sent a picture I cannot read") from error
    empty = sum(image.getchannel("A").histogram()[:128]) / (image.width * image.height)
    if empty > MAX_EMPTY:
        return None
    out = io.BytesIO()
    flat = Image.new("RGB", image.size, (0, 0, 0))
    flat.paste(image, mask=image.getchannel("A"))
    flat.save(out, "JPEG", quality=88)
    return out.getvalue()


def fetch(scene: Scene, area: tuple[float, float, float, float]) -> bytes | None:
    params = {
        "SERVICE": "WMS",
        "REQUEST": "GetMap",
        "VERSION": "1.3.0",
        "LAYERS": scene.layer,
        "STYLES": "",
        "CRS": "EPSG:4326",
        "BBOX": ",".join(f"{edge:.6f}" for edge in area),
        "WIDTH": SIZE,
        "HEIGHT": SIZE,
        "FORMAT": "image/png",
        "TRANSPARENT": "TRUE",
        "TIME": f"{scene.time:%Y-%m-%d}",
    }
    problem = ""
    for attempt in range(TRIES):
        if attempt:
            time.sleep(PAUSE_SECONDS * attempt)
        try:
            response = httpx.get(GIBS, params=params, timeout=60)
        except httpx.HTTPError as error:
            problem = f"cannot reach GIBS: {error!r}"
            continue
        kind = response.headers.get("content-type", "")
        if response.status_code == 200 and kind.startswith("image/png"):
            return to_jpeg(response.content)
        problem = f"GIBS answered HTTP {response.status_code} ({kind or 'no type'})"
        if 400 <= response.status_code < 500:
            break
    raise AfterpassError(f"{problem} for {scene.name}; try again in a minute")


def pictures(
    ranked: list[Scene], area: tuple[float, float, float, float], wanted: int
) -> list[tuple[Scene, bytes]]:
    """The best ``wanted`` scenes that have a usable picture."""
    found: list[tuple[Scene, bytes]] = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for first in range(0, len(ranked), wanted):
            batch = ranked[first : first + wanted]
            jpegs = pool.map(lambda scene: fetch(scene, area), batch)
            found += [(s, jpeg) for s, jpeg in zip(batch, jpegs, strict=True) if jpeg is not None]
            if len(found) >= wanted:
                break
    return found[:wanted]

"""Public true-colour pictures of a scene from GIBS, NASA's image service."""

from __future__ import annotations

import io
import math

import httpx
from PIL import Image

from . import AfterpassError
from .scenes import Scene

GIBS = "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi"
SIZE = 800
KM_PER_DEGREE = 111.32
# Above this share of empty pixels the pass did not really cover the place.
MAX_EMPTY = 0.2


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
    try:
        response = httpx.get(GIBS, params=params, timeout=90)
    except httpx.HTTPError as error:
        raise AfterpassError(f"cannot reach GIBS: {error!r}") from error
    kind = response.headers.get("content-type", "")
    if response.status_code != 200 or not kind.startswith("image/png"):
        raise AfterpassError(f"GIBS answered HTTP {response.status_code} ({kind or 'no type'})")
    return to_jpeg(response.content)


def pictures(
    ranked: list[Scene], area: tuple[float, float, float, float], wanted: int
) -> list[tuple[Scene, bytes]]:
    """The best ``wanted`` scenes that have a usable picture."""
    found: list[tuple[Scene, bytes]] = []
    for scene in ranked:
        if len(found) == wanted:
            break
        if (jpeg := fetch(scene, area)) is not None:
            found.append((scene, jpeg))
    return found

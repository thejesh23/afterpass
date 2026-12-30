"""Find and rank the satellite scenes on each side of an event.

Both collections are Harmonized Landsat Sentinel-2 (HLS): 30 m, on one shared
grid, so a Landsat scene can be compared with a Sentinel-2 one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .earthdata import Earthdata
from .events import parse_time

# Short name -> satellite, NASA GIBS picture layer, and the files worth
# downloading: red, green, blue, near infrared, shortwave infrared, cloud mask.
COLLECTIONS = {
    "HLSL30": (
        "Landsat 8/9",
        "HLS_L30_Nadir_BRDF_Adjusted_Reflectance",
        ("B04", "B03", "B02", "B05", "B07", "Fmask"),
    ),
    "HLSS30": (
        "Sentinel-2",
        "HLS_S30_Nadir_BRDF_Adjusted_Reflectance",
        ("B04", "B03", "B02", "B8A", "B12", "Fmask"),
    ),
}
FIELDS = ["time_start", "cloud_cover", "additional_attributes", "access_urls"]


@dataclass(frozen=True)
class Scene:
    id: str
    name: str
    satellite: str
    layer: str
    time: datetime
    cloud: float | None
    urls: tuple[str, ...]


def _cloud(granule: dict[str, Any]) -> float | None:
    """Cloud cover in percent, for the whole tile.

    HLS leaves the standard ``cloud_cover`` field empty and puts the number in an
    attribute instead.
    """
    if granule.get("cloud_cover") is not None:
        return float(granule["cloud_cover"])
    for attribute in granule.get("additional_attributes") or []:
        if attribute.get("name") == "CLOUD_COVERAGE" and attribute.get("values"):
            try:
                return float(attribute["values"][0])
            except ValueError:
                return None
    return None


def parse_scene(granule: dict[str, Any], short_name: str) -> Scene | None:
    """A scene, or None for a record without a time, which cannot be placed."""
    if not granule.get("time_start"):
        return None
    satellite, layer, bands = COLLECTIONS[short_name]
    wanted = tuple(f".{band}.tif" for band in bands)
    urls = [u for u in granule.get("access_urls") or [] if u.endswith(wanted)]
    return Scene(
        id=granule["concept_id"],
        name=granule["granule_ur"],
        satellite=satellite,
        layer=layer,
        time=parse_time(granule["time_start"]),
        cloud=_cloud(granule),
        urls=tuple(sorted(u for u in urls if u.startswith("https://"))),
    )


async def find_scenes(
    nasa: Earthdata, lat: float, lon: float, start: datetime, end: datetime
) -> tuple[list[Scene], list[dict[str, Any]]]:
    """All scenes over the point in the time range, and the collections searched."""
    scenes, collections = [], []
    for short_name in COLLECTIONS:
        collection = await nasa.collection(short_name)
        collections.append(collection)
        granules = await nasa.granules(
            collection["concept_id"],
            f"POINT({lon:.6f} {lat:.6f})",
            f"{start:%Y-%m-%dT%H:%M:%SZ}",
            f"{end:%Y-%m-%dT%H:%M:%SZ}",
            FIELDS,
        )
        scenes += [s for g in granules if (s := parse_scene(g, short_name))]
    return sorted(scenes, key=lambda s: (s.time, s.name)), collections


def split(
    scenes: list[Scene], event: datetime, settle_days: float
) -> tuple[list[Scene], list[Scene]]:
    """Scenes before the event, and scenes at least ``settle_days`` after it."""
    settled = event + timedelta(days=settle_days)
    return [s for s in scenes if s.time < event], [
        s for s in scenes if s.time > event and s.time >= settled
    ]


def rank(scenes: list[Scene], event: datetime) -> list[Scene]:
    """Least cloudy first, ties to the one nearest the event.

    Neighbouring tiles overlap, so one pass can give two records. They share one
    picture (a layer on a day), and only the better record of the two is kept.
    Scenes with no cloud figure go last.
    """

    def order(scene: Scene) -> tuple[float, float]:
        cloud = 101.0 if scene.cloud is None else scene.cloud
        return cloud, abs((scene.time - event).total_seconds())

    best: dict[tuple[str, Any], Scene] = {}
    for scene in sorted(scenes, key=order):
        best.setdefault((scene.layer, scene.time.date()), scene)
    return list(best.values())

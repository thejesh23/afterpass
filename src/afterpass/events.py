"""Natural events from EONET, NASA's event tracker.

This talks to EONET directly. The Earthdata MCP repository has a ``get_events``
tool, but the deployed server did not offer it on 2026-12-30, and it cannot look
up one event by its id.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

from . import AfterpassError

EONET = "https://eonet.gsfc.nasa.gov/api/v3/events"
# An event whose positions spread further than this is moving (a storm, an
# iceberg), so no single place has a before and an after.
MAX_SPREAD_DEGREES = 0.5


@dataclass(frozen=True)
class Event:
    id: str
    title: str
    category: str
    date: datetime
    lat: float
    lon: float
    link: str | None = None
    moving: bool = False


def parse_time(text: str) -> datetime:
    """An ISO date or time, taken as UTC when it names no zone."""
    value = datetime.fromisoformat(text)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _positions(coordinates: Any) -> list[tuple[float, float]]:
    """All (lon, lat) pairs in GeoJSON coordinates, however deeply nested."""
    if coordinates and isinstance(coordinates[0], (int, float)):
        return [(float(coordinates[0]), float(coordinates[1]))]
    return [pair for part in coordinates for pair in _positions(part)]


def _centre(coordinates: Any) -> tuple[float, float]:
    pairs = _positions(coordinates)
    lons, lats = [p[0] for p in pairs], [p[1] for p in pairs]
    return (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2


def parse_event(raw: dict[str, Any]) -> Event:
    try:
        geometry = sorted(raw["geometry"], key=lambda g: parse_time(g["date"]))
        centres = [_centre(g["coordinates"]) for g in geometry]
        lon, lat = centres[0]
        spread = max(max(abs(x - lon), abs(y - lat)) for x, y in centres)
        return Event(
            id=raw["id"],
            title=" ".join(raw["title"].split()),
            category=", ".join(c["title"] for c in raw["categories"]),
            date=parse_time(geometry[0]["date"]),
            lat=lat,
            lon=lon,
            link=raw.get("link"),
            moving=spread > MAX_SPREAD_DEGREES,
        )
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise AfterpassError(f"EONET sent an event I cannot read: {error!r}") from error


def _get(url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        response = httpx.get(url, params=params, timeout=60)
    except httpx.HTTPError as error:
        raise AfterpassError(f"cannot reach EONET: {error!r}") from error
    if response.status_code != 200:
        # EONET answers 500, not 404, for an id that does not exist.
        raise AfterpassError(f"EONET answered HTTP {response.status_code} for {response.url}")
    try:
        return response.json()
    except ValueError as error:
        raise AfterpassError("EONET did not answer with JSON") from error


def list_events(category: str | None, days: int, limit: int) -> list[Event]:
    params: dict[str, Any] = {"status": "all", "days": days, "limit": limit}
    if category:
        params["category"] = category
    return [parse_event(raw) for raw in _get(EONET, params).get("events", [])]


def get_event(event_id: str) -> Event:
    if not event_id.replace("_", "").isalnum():
        raise AfterpassError(f"{event_id!r} is not an EONET id (they look like EONET_12346)")
    try:
        return parse_event(_get(f"{EONET}/{event_id}"))
    except AfterpassError as error:
        raise AfterpassError(f"{error}; check the id with 'afterpass events'") from error

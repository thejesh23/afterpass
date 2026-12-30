"""The afterpass command."""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from datetime import UTC, datetime, timedelta
from importlib.metadata import version
from pathlib import Path

import httpx

from . import AfterpassError, events, imagery, report, scenes
from .earthdata import DEFAULT_URL, Earthdata

CATEGORIES = (
    "drought dustHaze earthquakes floods landslides manmade seaLakeIce severeStorms "
    "snow tempExtremes volcanoes waterColor wildfires"
).split()


def _place(text: str) -> tuple[float, float]:
    try:
        lat, lon = (float(part) for part in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("write it as LAT,LON, like 34.07,-118.53") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise argparse.ArgumentTypeError("latitude is -90 to 90, longitude -180 to 180")
    return lat, lon


def _date(text: str) -> datetime:
    try:
        return events.parse_time(text)
    except ValueError:
        raise argparse.ArgumentTypeError("write it as YYYY-MM-DD") from None


def _between(low: float, high: float, kind: type = int):
    def check(text: str):
        try:
            value = kind(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be from {low} to {high}")
        return value

    return check


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="afterpass", description="Before and after satellite scenes for a natural event."
    )
    parser.add_argument("--version", action="version", version=version("afterpass"))
    commands = parser.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("events", help="list recent events and their ids")
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--days", type=_between(1, 3650), default=30, help="how far back (30)")
    listing.add_argument("--limit", type=_between(1, 500), default=20)

    make = commands.add_parser("report", help="make a before and after report")
    make.add_argument("event", nargs="?", help="an EONET id, like EONET_12346")
    make.add_argument("--at", type=_place, metavar="LAT,LON", help="use this place instead")
    make.add_argument("--date", type=_date, help="use this date (UTC) instead")
    make.add_argument("--title", help="a title for the report")
    make.add_argument(
        "--window", type=_between(1, 180), default=30, help="days to search on each side (30)"
    )
    make.add_argument(
        "--settle",
        type=_between(0, 180, float),
        default=3,
        help="ignore scenes in the first N days after the event (3)",
    )
    make.add_argument(
        "--width", type=_between(2, 100, float), default=20, help="picture width in km (20)"
    )
    make.add_argument("--choices", type=_between(1, 6), default=3, help="pictures per side (3)")
    make.add_argument("--out", type=Path, help="folder to write (afterpass-<event>)")
    make.add_argument("--server", default=DEFAULT_URL, help="Earthdata MCP server address")
    return parser


def _list(args: argparse.Namespace) -> None:
    found = events.list_events(args.category, args.days, args.limit)
    if not found:
        print("No events found. Try more --days.")
    for event in found:
        note = "  (moving: needs --at and --date)" if event.moving else ""
        print(f"{event.id:<13} {event.date:%Y-%m-%d}  {event.title}{note}")


def _event(args: argparse.Namespace) -> events.Event:
    """The event to report on, from EONET, the options, or a mix."""
    if args.event:
        event = events.get_event(args.event)
    elif args.at and args.date:
        event = events.Event("custom", "Before and after", "", args.date, *args.at)
    else:
        raise AfterpassError("give an EONET id, or both --at and --date")
    if event.moving and not (args.at and args.date):
        raise AfterpassError(f"{event.title} moves; pick a spot on its path with --at and --date")
    lat, lon = args.at or (event.lat, event.lon)
    return events.Event(
        id=event.id,
        title=args.title or event.title,
        category=event.category,
        date=args.date or event.date,
        lat=lat,
        lon=lon,
        link=event.link,
    )


async def _report(args: argparse.Namespace) -> None:
    if args.settle >= args.window:
        raise AfterpassError("--settle must be shorter than --window")
    event = _event(args)
    print(f"{event.title}, {event.date:%Y-%m-%d}, at {event.lat:.4f}, {event.lon:.4f}")
    span = timedelta(days=args.window)
    async with Earthdata(args.server) as nasa:
        found, collections = await scenes.find_scenes(
            nasa, event.lat, event.lon, event.date - span, event.date + span
        )
    before, after = scenes.split(found, event.date, args.settle)
    print(f"Found {len(found)} scenes: {len(before)} before, {len(after)} after settling.")
    if not found:
        raise AfterpassError(
            "no scenes of this place at all; HLS covers land and coasts, from 2013 on"
        )
    now = datetime.now(UTC)
    for side, group in (("before", before), ("after", after)):
        if not group:
            early = side == "after" and event.date + span > now
            hint = "it may be too soon after the event" if early else "try a longer --window"
            raise AfterpassError(f"no scene {side} the event; {hint}")
    area = imagery.box(event.lat, event.lon, args.width)
    chosen = []
    for side, group in (("before", before), ("after", after)):
        pictures = imagery.pictures(scenes.rank(group, event.date), area, args.choices)
        if not pictures:
            raise AfterpassError(f"NASA GIBS has no usable picture {side} the event")
        best = pictures[0][0]
        cloud = "unknown" if best.cloud is None else f"{best.cloud:g}%"
        print(f"  {side:<6} {best.time:%Y-%m-%d}  {best.satellite}, tile cloud {cloud}")
        chosen.append(pictures)
    name = event.id
    if name == "custom":
        name = f"{event.lat:.3f}_{event.lon:.3f}_{event.date:%Y-%m-%d}"
    folder = args.out or Path(f"afterpass-{re.sub(r'[^A-Za-z0-9_.-]', '_', name)}")
    report.write(
        folder, event, *chosen, found, collections, nasa.calls, args.server, args.width, now
    )
    print(f"Open {folder / 'index.html'}")


def _reason(error: BaseException) -> str | None:
    """One line for an expected failure, or None for a bug.

    The MCP client runs in a task group, which wraps errors in exception groups.
    """
    if isinstance(error, BaseExceptionGroup):
        reasons = [_reason(inner) for inner in error.exceptions]
        return None if None in reasons else "; ".join(dict.fromkeys(reasons))
    if isinstance(error, AfterpassError):
        return str(error)
    if isinstance(error, (OSError, httpx.HTTPError)):
        return f"network problem: {error!r}"
    return None


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "events":
            _list(args)
        else:
            asyncio.run(_report(args))
    except Exception as error:
        if (reason := _reason(error)) is None:
            raise
        print(f"afterpass: {reason}", file=sys.stderr)
        return 1
    return 0

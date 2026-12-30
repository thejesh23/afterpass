"""Write the report folder: a web page, a download script and the evidence."""

from __future__ import annotations

import base64
import html
import json
from datetime import datetime
from importlib.resources import files
from pathlib import Path
from string import Template
from typing import Any

from .events import Event
from .scenes import Scene

Picture = tuple[Scene, bytes]


def _cloud(scene: Scene) -> str:
    return "not reported" if scene.cloud is None else f"{scene.cloud:g}%"


def _gap(scene: Scene, event: Event) -> str:
    seconds = (scene.time - event.date).total_seconds()
    side = "before" if seconds < 0 else "after"
    for unit, size in (("days", 86400), ("hours", 3600)):
        if abs(seconds) >= 2 * size:
            return f"{abs(seconds) / size:.1f} {unit} {side}"
    return f"{abs(seconds) / 60:.0f} minutes {side}"


def _thumbs(pictures: list[Picture], side: str, event: Event) -> str:
    out = []
    for number, (scene, jpeg) in enumerate(pictures):
        source = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
        label = f"{scene.time:%d %b %Y}"
        detail = f"{scene.satellite}, {_gap(scene, event)}, tile cloud {_cloud(scene)}"
        out.append(
            f'<button type="button" class="thumb" data-side="{side}" '
            f'aria-pressed="{"true" if number == 0 else "false"}" '
            f'data-label="{html.escape(label)}">'
            f'<img src="{source}" alt=""><span><b>{html.escape(label)}</b>'
            f"<small>{html.escape(detail)}</small></span></button>"
        )
    return "\n".join(out)


def _rows(scenes: list[Scene], shown: set[str], event: Event) -> str:
    return "\n".join(
        f"<tr{' class=shown' if s.id in shown else ''}><td>{s.time:%Y-%m-%d %H:%M}</td>"
        f"<td>{html.escape(_gap(s, event))}</td><td>{html.escape(s.satellite)}</td>"
        f"<td>{_cloud(s)}</td><td><code>{html.escape(s.name)}</code></td></tr>"
        for s in scenes
    )


def page(
    event: Event,
    before: list[Picture],
    after: list[Picture],
    scenes: list[Scene],
    collections: list[dict[str, Any]],
    width_km: float,
    made: datetime,
) -> str:
    template = Template(files("afterpass").joinpath("report.html").read_text("utf-8"))
    shown = {scene.id for scene, _ in before + after}
    link = ""
    if event.link and event.link.startswith("https://"):
        link = f' · <a href="{html.escape(event.link)}">{html.escape(event.id)} on EONET</a>'
    cites = "".join(
        f"<li>{html.escape(str(c['entry_title']))}. "
        f'<a href="https://doi.org/{html.escape(str(c["doi"]))}">'
        f"doi:{html.escape(str(c['doi']))}</a></li>"
        if c.get("doi")
        else f"<li>{html.escape(str(c['entry_title']))}</li>"
        for c in collections
    )
    return template.substitute(
        title=html.escape(event.title),
        category=html.escape(event.category or "Event"),
        date=f"{event.date:%d %B %Y, %H:%M} UTC",
        place=f"{event.lat:.4f}, {event.lon:.4f}",
        link=link,
        before=_thumbs(before, "before", event),
        after=_thumbs(after, "after", event),
        rows=_rows(scenes, shown, event),
        count=len(scenes),
        width=f"{width_km:g}",
        citations=cites,
        made=f"{made:%Y-%m-%d %H:%M} UTC",
    )


def download_script(before: Scene, after: Scene) -> str:
    """A script for the full-resolution files, which need a free NASA login."""
    lines = [
        '"""Download the full-resolution files for both scenes.',
        "",
        "Needs a free Earthdata Login: https://urs.earthdata.nasa.gov",
        "Run with: uv run --with earthaccess download.py",
        '"""',
        "",
        "import earthaccess",
        "",
        "SCENES = {",
    ]
    for side, scene in (("before", before), ("after", after)):
        lines.append(f"    {side!r}: [")
        lines += [f"        {url!r}," for url in scene.urls]
        lines.append("    ],")
    lines += [
        "}",
        "",
        "earthaccess.login()",
        "for side, urls in SCENES.items():",
        '    earthaccess.download(urls, f"data/{side}")',
        "",
    ]
    return "\n".join(lines)


def write(
    folder: Path,
    event: Event,
    before: list[Picture],
    after: list[Picture],
    scenes: list[Scene],
    collections: list[dict[str, Any]],
    calls: list[dict[str, Any]],
    server: str,
    width_km: float,
    made: datetime,
) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    text = page(event, before, after, scenes, collections, width_km, made)
    (folder / "index.html").write_text(text, "utf-8")
    script = download_script(before[0][0], after[0][0])
    (folder / "download.py").write_text(script, "utf-8")
    evidence = {"made": made.isoformat(), "server": server, "calls": calls}
    (folder / "evidence.json").write_text(json.dumps(evidence, indent=1), "utf-8")

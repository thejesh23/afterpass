import asyncio
import io
import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from mcp.server import MCPServer
from PIL import Image

from afterpass import AfterpassError, cli, events, imagery, report, scenes
from afterpass.earthdata import Earthdata

EVENT = events.Event("E_1", "Fire", "Wildfires", datetime(2025, 1, 10, tzinfo=UTC), 34.0, -118.0)


def scene(day, cloud=0.0, layer="L", hour=0, name="s"):
    time = datetime(2025, 1, day, hour, tzinfo=UTC)
    return scenes.Scene(f"G{day}{name}", name, "Sat", layer, time, cloud, ("https://x/a.B04.tif",))


def png(alpha, size=(10, 10)):
    out = io.BytesIO()
    Image.new("RGBA", size, (200, 100, 50, alpha)).save(out, "PNG")
    return out.getvalue()


def raw_event(points):
    return {
        "id": "EONET_1",
        "title": "A  <b>fire</b>",
        "categories": [{"title": "Wildfires"}],
        "geometry": [
            {"date": date, "type": "Point", "coordinates": place} for date, place in points
        ],
    }


# The MCP client, against a server running in this process.


def fake_server(area, pages, status="success"):
    server = MCPServer("fake")
    seen = []

    def answer(arguments):
        seen.append(arguments)
        page = int(arguments["cursor"] or 0)
        more = str(page + 1) if page + 1 < len(pages) else None
        error = "bad point" if status == "error" else None
        return {
            "status": status,
            "error_message": error,
            "granules": pages[page],
            "next_cursor": more,
        }

    head = "collection_concept_id: str, temporal_start_date: str, temporal_end_date: str"
    tail = "sort_key: str, limit: int, fields: list[str], cursor: str | None = None"
    space = {"answer": answer, "Any": Any}
    exec(
        f"def get_granules({head}, {area}: str, {tail}) -> dict[str, Any]:\n"
        "    return answer(locals())",
        space,
    )
    server.tool()(space["get_granules"])
    return server, seen


def search(server):
    async def go():
        async with Earthdata(server) as nasa:
            return await nasa.granules("C1-X", "POINT(1 2)", "a", "b", ["x"]), nasa.calls

    return asyncio.run(go())


def failure(server):
    with pytest.raises(BaseException) as caught:
        search(server)
    return cli._reason(caught.value)


@pytest.mark.parametrize("area", ["spatial_wkt_geometry", "spatial_geometry"])
def test_area_filter_is_sent_under_the_name_the_server_uses(area):
    server, seen = fake_server(area, [[{"concept_id": "G1"}]])
    search(server)
    assert seen[0][area] == "POINT(1 2)"


def test_unknown_area_filter_is_refused_rather_than_dropped():
    server, seen = fake_server("shape", [[]])
    assert "area filter" in failure(server)
    assert seen == []


def test_all_pages_are_read_and_logged():
    server, _ = fake_server("spatial_geometry", [[{"concept_id": "G1"}], [{"concept_id": "G2"}]])
    granules, calls = search(server)
    assert [g["concept_id"] for g in granules] == ["G1", "G2"]
    assert len(calls) == 2


def test_error_in_a_successful_call_is_raised():
    server, _ = fake_server("spatial_geometry", [[]], status="error")
    assert failure(server) == "get_granules failed: bad point"


# Events.


def test_event_uses_its_first_position():
    event = events.parse_event(
        raw_event([("2025-01-09T00:00:00Z", [5.1, 6]), ("2025-01-07T21:22:00Z", [5, 6])])
    )
    assert (event.lon, event.lat, event.moving) == (5, 6, False)
    assert event.date == datetime(2025, 1, 7, 21, 22, tzinfo=UTC)
    assert event.title == "A <b>fire</b>"


def test_storm_is_moving():
    track = [("2025-01-07T00:00:00Z", [5, 6]), ("2025-01-08T00:00:00Z", [9, 6])]
    assert events.parse_event(raw_event(track)).moving


def test_polygon_is_centred():
    raw = raw_event([("2025-01-07T00:00:00Z", [[[0, 0], [4, 0], [4, 2], [0, 2], [0, 0]]])])
    event = events.parse_event(raw)
    assert (event.lon, event.lat) == (2, 1)


def test_event_without_geometry_is_a_clear_error():
    with pytest.raises(AfterpassError):
        events.parse_event(raw_event([]))


def test_odd_event_id_is_not_put_in_a_url():
    with pytest.raises(AfterpassError):
        events.get_event("../secret")


# Scenes.


def granule(**extra):
    return {"concept_id": "G1", "granule_ur": "n", "time_start": "2025-01-06T18:28:24Z", **extra}


@pytest.mark.parametrize(
    ("extra", "cloud"),
    [
        ({"additional_attributes": [{"name": "CLOUD_COVERAGE", "values": ["35"]}]}, 35),
        ({"cloud_cover": 0}, 0),
        ({"additional_attributes": [{"name": "CLOUD_COVERAGE", "values": ["?"]}]}, None),
        ({"cloud_cover": None}, None),
    ],
)
def test_cloud_cover(extra, cloud):
    assert scenes.parse_scene(granule(**extra), "HLSL30").cloud == cloud


def test_scene_keeps_the_useful_https_files_only():
    urls = ["https://x/a.B05.tif", "https://x/a.VZA.tif", "s3://x/a.B04.tif", "https://x/a.B04.tif"]
    found = scenes.parse_scene(granule(access_urls=urls), "HLSL30").urls
    assert found == ("https://x/a.B04.tif", "https://x/a.B05.tif")


def test_scene_without_a_time_is_skipped():
    assert scenes.parse_scene(granule(time_start=None), "HLSL30") is None


def test_split_leaves_out_the_event_and_the_settling_days():
    all_scenes = [scene(9), scene(10), scene(12), scene(13), scene(20)]
    before, after = scenes.split(all_scenes, EVENT.date, 3)
    assert [s.time.day for s in before] == [9]
    assert [s.time.day for s in after] == [13, 20]


def test_split_with_no_settling_still_leaves_out_the_event_itself():
    assert scenes.split([scene(10)], EVENT.date, 0) == ([], [])


def test_rank_by_cloud_then_nearness_with_unknown_last():
    ranked = scenes.rank([scene(1), scene(8), scene(9, 20), scene(7, None)], EVENT.date)
    assert [s.time.day for s in ranked] == [8, 1, 9, 7]


def test_rank_keeps_one_record_per_picture():
    twins = [scene(8, 30, name="a"), scene(8, 10, name="b"), scene(8, 50, layer="S")]
    assert [s.cloud for s in scenes.rank(twins, EVENT.date)] == [10, 50]


# Pictures.


def test_box_is_square_on_the_ground():
    south, west, north, east = imagery.box(60, 10, 20)
    assert (east - west) == pytest.approx(2 * (north - south), rel=0.01)


@pytest.mark.parametrize("place", [(0, 180), (0, -180), (90, 0), (-89.99, 179)])
def test_box_stays_on_the_map(place):
    south, west, north, east = imagery.box(*place, 20)
    assert -90 <= south < north <= 90
    assert -180 <= west < east <= 180


def test_empty_picture_is_not_a_picture():
    assert imagery.to_jpeg(png(0)) is None
    assert imagery.to_jpeg(png(255))[:2] == b"\xff\xd8"


def replies(monkeypatch, *answers):
    left = list(answers)
    monkeypatch.setattr(imagery, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(imagery.httpx, "get", lambda *a, **k: left.pop(0))
    return left


def reply(code, kind, body=b""):
    return httpx.Response(code, headers={"content-type": kind}, content=body)


def test_gibs_internal_error_is_retried(monkeypatch):
    left = replies(monkeypatch, reply(200, "text/xml"), reply(200, "image/png", png(255)))
    assert imagery.fetch(scene(1), (0, 0, 1, 1))
    assert left == []


def test_gibs_failure_is_an_error_not_a_missing_picture(monkeypatch):
    replies(monkeypatch, *[reply(200, "text/xml")] * imagery.TRIES)
    with pytest.raises(AfterpassError, match="GIBS"):
        imagery.fetch(scene(1), (0, 0, 1, 1))


def test_pictures_go_past_empty_ones_in_order(monkeypatch):
    usable = {1: None, 2: b"2", 3: None, 4: b"4", 5: b"5"}
    monkeypatch.setattr(imagery, "fetch", lambda s, area: usable[s.time.day])
    found = imagery.pictures([scene(d) for d in usable], (0, 0, 1, 1), 2)
    assert [jpeg for _, jpeg in found] == [b"2", b"4"]


# The report.


def test_report_folder(tmp_path):
    event = events.Event("E_1", "<script>x</script>", "Fires", EVENT.date, 1, 2, "javascript:x")
    before, after = scene(8), scene(14)
    calls = [{"tool": "get_granules", "arguments": {}, "response": {}}]
    collection = {"entry_title": "HLS & co", "doi": "10.5067/X"}
    report.write(
        tmp_path, event, [(before, b"j")], [(after, b"k")], [before, after],
        [collection], calls, "url", 20, EVENT.date,
    )  # fmt: skip
    text = (tmp_path / "index.html").read_text("utf-8")
    assert "<script>x" not in text
    assert "javascript:" not in text
    assert "HLS &amp; co" in text
    assert "2.0 days before" in text
    assert "4.0 days after" in text
    script = (tmp_path / "download.py").read_text("utf-8")
    compile(script, "download.py", "exec")
    assert script.count("https://x/a.B04.tif") == 2
    assert json.loads((tmp_path / "evidence.json").read_text("utf-8"))["calls"] == calls


@pytest.mark.parametrize(
    ("day", "hour", "text"),
    [(8, 0, "2.0 days before"), (9, 23, "60 minutes before"), (11, 0, "24.0 hours after")],
)
def test_gap_is_never_rounded_to_nothing(day, hour, text):
    assert report._gap(scene(day, hour=hour), EVENT) == text


# The command line.


@pytest.mark.parametrize(
    "argv",
    [
        ["report"],
        ["report", "--at", "1,2"],
        ["report", "--at", "1,2", "--date", "2025-01-01", "--settle", "30"],
    ],
)
def test_incomplete_requests_fail_in_one_line(argv, capsys):
    assert cli.main(argv) == 1
    assert capsys.readouterr().err.startswith("afterpass: ")


def test_a_bug_is_not_reported_as_an_expected_failure():
    assert cli._reason(ExceptionGroup("g", [AfterpassError("a"), KeyError("b")])) is None
    assert cli._reason(ExceptionGroup("g", [AfterpassError("a")])) == "a"


# NASA's real servers: uv run pytest -m live


@pytest.mark.live
def test_real_report_for_the_palisades_fire(tmp_path):
    assert cli.main(["report", "EONET_12346", "--out", str(tmp_path), "--choices", "1"]) == 0
    calls = json.loads((tmp_path / "evidence.json").read_text("utf-8"))["calls"]
    names = [g["granule_ur"] for c in calls for g in c["response"].get("granules", [])]
    assert "HLS.L30.T11SLT.2025006T182824.v2.0" in names

# afterpass

Give it a wildfire, volcano or flood. It finds the satellite passes just before
and after, and makes a page where you drag a line between the two.

![The hills above Pacific Palisades, California, on 6 and 14 January 2025](docs/palisades.jpg)

*Pacific Palisades, California, on 6 January 2025 (left) and 14 January 2025
(right), either side of the Palisades fire. Landsat, from NASA's HLSL30 data.*

It uses NASA's public [Earthdata MCP server](https://github.com/nasa/earthdata-mcp)
to find the scenes. You need no account, API key or AI model.

## Use it

You need [uv](https://docs.astral.sh/uv/). From this folder:

```bash
uv run afterpass events --category wildfires --days 30
```

That lists recent events with their ids. Then make a report for one:

```bash
uv run afterpass report EONET_12346
```

For a place that is not on the list, give the place and date yourself:

```bash
uv run afterpass report --at 34.19,-118.11 --date 2025-01-07 --title "Eaton fire"
```

Each report is a folder with three files:

| File | What it is |
| --- | --- |
| `index.html` | The comparison, with up to three pictures per side and every scene found. It works offline. |
| `download.py` | Downloads the full-resolution files for the first picture on each side. This needs a free [Earthdata Login](https://urs.earthdata.nasa.gov). |
| `evidence.json` | Every search sent to the MCP server, and its answer. |

## How it picks scenes

1. [EONET](https://eonet.gsfc.nasa.gov), NASA's event tracker, gives the place and date.
2. The MCP server's `get_collections` and `get_granules` list every Landsat 8/9
   and Sentinel-2 scene of that place, 30 days each side (`--window`).
3. Scenes in the first 3 days after the event are left out, because fires are
   often still burning (`--settle`).
4. The least cloudy scene wins. Ties go to the one nearest the event.
5. [GIBS](https://www.earthdata.nasa.gov/engage/open-data-services-software/earthdata-developer-portal/gibs-api),
   NASA's image service, gives the pictures. Scenes that are mostly empty there are skipped.

## Limits

- It shows change. It does not measure damage or say what caused the change.
- Cloud cover is for a whole tile, about 110 km across. A clear tile can still
  have cloud over your spot, which is why the page offers other dates.
- EONET's date can differ from when the event really began. Use `--date` to correct it.
- Storms and icebergs move, so for those you must choose a spot with `--at` and `--date`.
- The data covers land and coasts, not open ocean.

## Things to know about the MCP server

Seen on 30 December 2026. They may help if you are building on it too.

- **The deployed server is behind the repository.** It offered 7 tools, without
  `get_events` or the transformation tools. This is why afterpass asks EONET directly.
- **A parameter name differs.** The area filter is `spatial_wkt_geometry` on the
  deployed server and `spatial_geometry` in the repository. afterpass reads the
  name from the tool's schema, so it works with both.
- **Errors can look like success.** A bad point comes back as a normal result whose
  body has `"status": "error"`.
- **`cloud_cover` is empty for these scenes.** The number is in
  `additional_attributes`, under `CLOUD_COVERAGE`.

To use your own copy of the server, add `--server http://127.0.0.1:5001/mcp/v1`.

## Development

```bash
uv run pytest
```

```bash
uv run pytest -m live
```

The first runs offline. The second makes a real report from NASA's servers.

MIT licensed. Not made or endorsed by NASA.

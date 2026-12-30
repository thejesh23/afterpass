"""A small client for NASA's Earthdata MCP server.

It hides two things about that server:

* The area filter of ``get_granules`` is called ``spatial_wkt_geometry`` on the
  deployed server and ``spatial_geometry`` in the repository's main branch. The
  name is read from the tool's own schema, so both work.
* A failed search can come back as a successful call whose body says
  ``"status": "error"``. That is raised here, never read as "no scenes".
"""

from __future__ import annotations

from typing import Any

from mcp import Client, MCPError

from . import AfterpassError

DEFAULT_URL = "https://cmr.earthdata.nasa.gov/mcp/v1"
AREA_PARAMETERS = ("spatial_wkt_geometry", "spatial_geometry")
PAGE_SIZE = 50
MAX_PAGES = 20


class Earthdata:
    """Use as ``async with Earthdata() as nasa``. ``calls`` logs every call made."""

    def __init__(self, server: Any = DEFAULT_URL) -> None:
        self._client = Client(server, read_timeout_seconds=60)
        self._tools: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    async def __aenter__(self) -> Earthdata:
        await self._client.__aenter__()
        try:
            listed = await self._client.list_tools()
        except BaseException as error:
            await self._client.__aexit__(type(error), error, error.__traceback__)
            raise
        self._tools = {tool.name: tool.input_schema for tool in listed.tools}
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self._client.__aexit__(*exc_info)

    async def call(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if tool not in self._tools:
            raise AfterpassError(f"the MCP server has no tool named {tool}")
        try:
            result = await self._client.call_tool(tool, arguments)
        except MCPError as error:
            raise AfterpassError(f"{tool} failed: {error}") from error
        body = result.structured_content
        if result.is_error or not isinstance(body, dict):
            text = " ".join(getattr(part, "text", "") for part in result.content)
            raise AfterpassError(f"{tool} failed: {text.strip() or 'no reason given'}")
        self.calls.append({"tool": tool, "arguments": arguments, "response": body})
        if body.get("status") == "error":
            raise AfterpassError(f"{tool} failed: {body.get('error_message')}")
        return body

    async def collection(self, short_name: str) -> dict[str, Any]:
        """The one collection with this short name."""
        body = await self.call(
            "get_collections",
            {
                "short_name": short_name,
                "has_granules": True,
                "fields": ["short_name", "version", "doi"],
            },
        )
        found = body.get("collections", [])
        if len(found) != 1:
            raise AfterpassError(f"expected one {short_name} collection, found {len(found)}")
        return found[0]

    async def granules(
        self, collection_id: str, area_wkt: str, start: str, end: str, fields: list[str]
    ) -> list[dict[str, Any]]:
        """Every granule touching the area in the time range, across all pages."""
        known = self._tools.get("get_granules", {}).get("properties", {})
        area = next((name for name in AREA_PARAMETERS if name in known), None)
        if area is None:
            # Searching without the filter would return scenes of the whole planet.
            raise AfterpassError("this MCP server's get_granules has no area filter I know")
        arguments: dict[str, Any] = {
            "collection_concept_id": collection_id,
            area: area_wkt,
            "temporal_start_date": start,
            "temporal_end_date": end,
            "sort_key": "start_date",
            "limit": PAGE_SIZE,
            "fields": fields,
        }
        granules: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            body = await self.call("get_granules", arguments)
            granules += body.get("granules", [])
            if not body.get("next_cursor"):
                return granules
            arguments = {**arguments, "cursor": body["next_cursor"]}
        raise AfterpassError("too many scenes; use a shorter --window")

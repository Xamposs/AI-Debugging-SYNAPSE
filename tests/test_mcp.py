"""Exercise the MCP protocol and agent-facing answers."""

from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path
from typing import Any, cast

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import CallToolResult

from encomm_synapse.graph.indexer import Indexer
from encomm_synapse.live import LiveIndexer
from encomm_synapse.mcp_server import create_mcp_server
from encomm_synapse.paths import db_path
from encomm_synapse.runner.run import TestRunner
from encomm_synapse.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "py_failing"


def test_stdio_status(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURE, root)

    async def session() -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "encomm_synapse", "mcp", str(root)],
            env={"LOCALAPPDATA": str(tmp_path / "local"), "XDG_STATE_HOME": str(tmp_path / "xdg")},
        )
        async with (
            stdio_client(params) as (reader, writer),
            ClientSession(reader, writer) as client,
        ):
            await client.initialize()
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert "synapse_status" in names
            result = await client.call_tool("synapse_status", {})
            assert not result.is_error
            assert result.structured_content is not None
            assert result.structured_content["files"] == 5

    asyncio.run(session())


def test_changes_limit_and_snippet(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    shutil.copytree(FIXTURE, root)
    state = tmp_path / "state"
    long_file = root / "long.py"
    long_file.write_text("def long_function():\n" + "    x = 1\n" * 140, encoding="utf-8")
    Indexer(root, state).index()
    TestRunner(root, state).run()
    server = create_mcp_server(root, state)

    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        result = asyncio.run(server.call_tool(name, args))
        assert isinstance(result, CallToolResult)
        assert not result.is_error
        assert result.structured_content is not None
        return cast(dict[str, Any], result.structured_content)

    node = call("synapse_node", {"node_id": "long.py::long_function"})
    assert len(node["snippet"].splitlines()) == 120
    assert len(call("synapse_suspects", {"limit": 1})["suspects"]) == 1
    ranked = call("synapse_suspects", {"limit": 3})["suspects"]
    assert [entry["proximity"] for entry in ranked] == [1.0, 0.5, 0.333333]
    with Store(db_path(state)) as store:
        event = store.latest_event("suspicion.updated")
    assert event is not None
    assert [entry["proximity"] for entry in event.payload["suspects"]] == [1.0, 0.5, 0.333333]
    assert call("synapse_suspects", {"limit": 0})["suspects"] == []
    long_file.write_text(long_file.read_text(encoding="utf-8") + "    return x\n", encoding="utf-8")
    LiveIndexer(root, state).run_once()
    changes = call("synapse_recent_changes", {"minutes": 30})["changes"]
    assert any(change["id"] == "long.py::long_function" for change in changes)
    assert "error" in call("synapse_run_tests", {"selection": []})

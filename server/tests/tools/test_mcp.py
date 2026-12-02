import sys
import uuid
from pathlib import Path

import pytest

from coreassistant.tools.hub import ToolHub
from coreassistant.tools.providers.mcp import MCPManager, sanitize
from coreassistant.tools.spec import ToolContext

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_demo_server.py"


class NoSecrets:
    async def get(self, name):
        return None


def cfg(**kw):
    base = {"id": str(uuid.uuid4()), "slug": "demo", "name": "Demo", "transport": "stdio",
            "command": sys.executable, "args": [str(SERVER)], "url": "", "default_risk": 2,
            "tool_overrides": {}}
    return {**base, **kw}


@pytest.fixture
async def manager():
    m = MCPManager(ToolHub(), NoSecrets())
    yield m
    await m.shutdown()


async def test_connect_registers_tools_with_risk_from_annotations(manager):
    conn = await manager.connect(cfg())
    assert conn.status == "connected", conn.error
    specs = {s.id: s for s in manager.hub.specs()}
    assert set(specs) == {"mcp.demo.list_notes", "mcp.demo.clear_notes", "mcp.demo.add_note"}
    assert specs["mcp.demo.list_notes"].risk == 0      # read_only_hint
    assert specs["mcp.demo.clear_notes"].risk == 3     # destructive_hint
    assert specs["mcp.demo.add_note"].risk == 2        # server default
    assert all(s.result_trust == "untrusted" for s in specs.values())


async def test_call_through_hub(manager, tmp_path):
    await manager.connect(cfg())
    ctx = ToolContext(run_id=None, principal="secretary", workspace=tmp_path)
    res = await manager.hub.invoke("mcp__demo__add_note", {"text": "купить хлеб"}, ctx)
    assert not res.is_error and "купить хлеб" in res.content and res.untrusted
    res = await manager.hub.invoke("mcp__demo__list_notes", {}, ctx)
    assert "купить хлеб" in res.content


async def test_overrides_and_disconnect(manager):
    await manager.connect(cfg(tool_overrides={"clear_notes": {"enabled": False},
                                              "add_note": {"risk": 1}}))
    specs = {s.id: s for s in manager.hub.specs()}
    assert "mcp.demo.clear_notes" not in specs and specs["mcp.demo.add_note"].risk == 1
    await manager.disconnect("demo")
    assert manager.hub.specs() == []


async def test_bad_command_reports_error(manager):
    conn = await manager.connect(cfg(command="definitely-not-a-command-xyz", args=[]))
    assert conn.status == "error" and conn.error
    assert manager.hub.specs() == []


def test_sanitize():
    assert sanitize("Create-Issue") == "create_issue"
    assert sanitize("2fa.check") == "t_2fa_check"

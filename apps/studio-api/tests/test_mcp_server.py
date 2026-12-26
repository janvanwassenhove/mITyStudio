"""MCP server: an outside AI drives the studio through validated operations."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402

API_DIR = Path(__file__).resolve().parents[1]
SONG = [
    {"op_type": "add_section", "params": {
        "name": "Verse", "start_bar": 0, "length_bars": 2, "energy": 0.5}},
    {"op_type": "generate_drums", "params": {"section": "all"}},
    {"op_type": "generate_bassline", "params": {"section": "all"}},
]


@pytest.fixture()
def mcp(workspace):
    from app import mcp_server
    mcp_server._exports.clear()
    return mcp_server


def test_build_song_then_undo(mcp):
    pid = mcp.create_project("Monday", style="ska punk", bpm=170)["id"]
    out = mcp.apply_operations(pid, SONG)
    assert out["saved"] and all(r["applied"] for r in out["results"])
    song = mcp.get_project(pid)
    assert [s["name"] for s in song["sections"]] == ["Verse"]
    notes = mcp.get_track_notes(pid, song["tracks"][0]["name"])
    assert notes["clips"][0]["notes"]
    assert mcp.undo_last_change(pid)["tracks"] == []
    with pytest.raises(ToolError):
        mcp.undo_last_change(pid)


def test_bad_operations_are_reported_and_good_ones_kept(mcp):
    pid = mcp.create_project("X")["id"]
    out = mcp.apply_operations(pid, [
        SONG[0], {"op_type": "format_disk", "params": {}},
        {"op_type": "select_sample", "params": {"sample_asset_id": "made-up"}}])
    assert out["saved"]
    assert [r["applied"] for r in out["results"]].count(False) == 2


def test_only_real_projects_are_reachable(mcp):
    for bad in ("../../etc", "..", "", "nope"):
        with pytest.raises(ToolError):
            mcp.get_project(bad)


def test_guide_covers_every_operation(mcp):
    from app.models.operations import OP_REGISTRY
    guide = mcp.get_studio_guide()
    assert all(f"- {op}:" in guide for op in OP_REGISTRY)


def test_export_keeps_edits_made_while_rendering(mcp, monkeypatch):
    from app.services import mix_export, project_repo
    pid = mcp.create_project("Export")["id"]
    mcp.apply_operations(pid, SONG)
    real = mix_export.export_mix

    def slow(project, formats, save_project=True):
        edited = project_repo.load_project(pid)
        edited.title = "Edited meanwhile"
        project_repo.save_project(edited)
        return real(project, formats, save_project=save_project)

    monkeypatch.setattr(mix_export, "export_mix", slow)
    mcp.start_export(pid)
    for _ in range(300):
        status = mcp.check_export(pid)
        if status["status"] != "running":
            break
        time.sleep(0.1)
    assert status["status"] == "completed", status
    assert Path(status["files"][0]).stat().st_size > 10_000
    saved = project_repo.load_project(pid)
    assert saved.title == "Edited meanwhile" and saved.stems


def test_studio_cannot_overwrite_an_outside_change(client, mcp):
    pid = client.post("/api/projects", json={"title": "Open"}).json()["id"]
    url = f"/api/projects/{pid}"
    stale = client.get(url).json()
    rev = client.get(f"{url}/external-revision").json()["revision"]
    assert client.put(url, json=stale,
                      headers={"X-Mity-Revision": rev}).status_code == 200
    mcp.apply_operations(pid, SONG)
    assert client.put(url, json=stale,
                      headers={"X-Mity-Revision": rev}).status_code == 409
    assert client.get(url).json()["tracks"]
    new = client.get(f"{url}/external-revision").json()["revision"]
    assert new != rev
    assert client.put(url, json=client.get(url).json(),
                      headers={"X-Mity-Revision": new}).status_code == 200


def test_printed_config_is_valid(workspace):
    env = {**os.environ, "MITY_ROOT": str(workspace.root)}
    text = subprocess.run(
        [sys.executable, "-m", "app.mcp_server", "--print-config"],
        cwd=API_DIR, env=env, capture_output=True, check=True,
        encoding="utf-8").stdout
    data = json.loads(text[text.index("{"):text.index("\n}\n") + 2])
    entry = data["mcpServers"]["mitystudio"]
    toml = tomllib.loads(text[text.index("[mcp_servers"):
                              text.index("Google Antigravity")])
    assert toml["mcp_servers"]["mitystudio"]["command"] == entry["command"]
    assert entry["env"]["MITY_ROOT"] == str(workspace.root)


def test_real_client_over_stdio(workspace):
    """Start the server exactly as an AI app would, from the printed config."""
    import anyio
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable, args=["-m", "app.mcp_server"],
        env={"PYTHONPATH": str(API_DIR), "MITY_ROOT": str(workspace.root)},
        cwd=str(workspace.root))

    async def run():
        with anyio.fail_after(60):
            async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
                await s.initialize()
                names = {t.name for t in (await s.list_tools()).tools}
                assert {"get_studio_guide", "apply_operations",
                        "start_export"} <= names
                made = await s.call_tool("create_project", {"title": "Wire"})
                pid = json.loads(made.content[0].text)["id"]
                out = await s.call_tool("apply_operations", {
                    "project_id": pid, "operations": SONG})
                assert json.loads(out.content[0].text)["saved"]
                bad = await s.call_tool("get_project", {"project_id": "nope"})
                assert "list_projects" in bad.content[0].text

    anyio.run(run)

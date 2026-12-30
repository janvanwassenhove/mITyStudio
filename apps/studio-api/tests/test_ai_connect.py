"""One-click connection must never damage the user's own settings files."""
from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest


@pytest.fixture()
def home(workspace, tmp_path, monkeypatch):
    from app.services import ai_connect
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setattr(Path, "home", lambda: h)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    # never look at (or change) the real Claude settings of whoever runs this
    monkeypatch.setenv("APPDATA", str(h / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(h / "Local"))
    monkeypatch.setattr(ai_connect.shutil, "which", lambda _n: None)
    return h


def _state(client):
    return {a["id"]: a for a in client.get("/api/settings/ai-apps").json()}


def _put(client, app, on):
    return client.put(f"/api/settings/ai-apps/{app}", json={"connected": on})


def test_nothing_installed(client, home):
    assert not any(a["installed"] for a in _state(client).values())
    assert _put(client, "claude", True).status_code == 409
    assert list(home.iterdir()) == []


def test_windows_claude_uses_every_settings_folder(client, home, monkeypatch):
    from app.services import ai_connect
    monkeypatch.setattr(ai_connect.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(home / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "Local"))
    normal = home / "Roaming/Claude"
    package = home / "Local/Packages/Claude_abc/LocalCache/Roaming/Claude"
    for d in (normal, package):
        d.mkdir(parents=True)
    f = package / "claude_desktop_config.json"
    original = {"theme": "dark", "mcpServers": {"other": {"command": "x"}}}
    f.write_text(json.dumps(original), encoding="utf-8")
    assert _put(client, "claude", True).status_code == 200
    assert _state(client)["claude"]["connected"]
    data = json.loads(f.read_text(encoding="utf-8"))
    assert data["theme"] == "dark" and set(data["mcpServers"]) == {
        "other", "mitystudio"}
    assert (normal / f.name).exists()
    assert _put(client, "claude", False).status_code == 200
    assert json.loads(f.read_text(encoding="utf-8")) == original


def test_claude_moved_its_settings(client, home, monkeypatch):
    """An entry in the folder Claude used to read is not a connection."""
    from app.services import ai_connect
    monkeypatch.setattr(ai_connect.sys, "platform", "win32")
    old = home / "Roaming/Claude"
    old.mkdir(parents=True)
    _put(client, "claude", True)
    assert _state(client)["claude"]["connected"]
    new = home / "Local/Claude-Data/claude_abc"
    new.mkdir(parents=True)
    live = new / "claude_desktop_config.json"
    live.write_text('{"theirs": 1}', encoding="utf-8")
    assert not _state(client)["claude"]["connected"]
    _put(client, "claude", True)
    assert _state(client)["claude"]["connected"]
    data = json.loads(live.read_text(encoding="utf-8"))
    assert data["theirs"] == 1 and "mitystudio" in data["mcpServers"]


def test_broken_settings_file_is_left_alone(client, home):
    d = home / ".codex"
    d.mkdir()
    (d / "config.toml").write_text("not [valid", encoding="utf-8")
    assert _put(client, "chatgpt", True).status_code == 409
    assert (d / "config.toml").read_text(encoding="utf-8") == "not [valid"
    assert len(list(d.iterdir())) == 1


def test_codex_keeps_everything_else(client, home):
    f = home / ".codex/config.toml"
    f.parent.mkdir()
    original = ('# my notes\nmodel = "x"\n\n[mcp_servers.mitystudio]\n'
                'command = "old"\n\n[mcp_servers.mitystudio.env]\nA = "1"\n\n'
                '[mcp_servers.other]\ncommand = "y"\n\n'
                "[projects.'C:\\dev']\ntrust_level = \"trusted\"\n")
    f.write_text(original, encoding="utf-8")
    assert not _state(client)["chatgpt"]["connected"]   # old path = not ours
    for _ in range(2):                                  # repeatable
        assert _put(client, "chatgpt", True).status_code == 200
    data = tomllib.loads(f.read_text(encoding="utf-8"))
    assert _state(client)["chatgpt"]["connected"]
    assert data["model"] == "x" and data["mcp_servers"]["other"]
    assert data["projects"]["C:\\dev"]["trust_level"] == "trusted"
    assert "# my notes" in f.read_text(encoding="utf-8")
    _put(client, "chatgpt", False)
    after = tomllib.loads(f.read_text(encoding="utf-8"))
    assert set(after["mcp_servers"]) == {"other"}


def test_inline_toml_entry_is_refused_not_mangled(client, home):
    f = home / ".codex/config.toml"
    f.parent.mkdir()
    text = '[mcp_servers]\nmitystudio = { command = "old" }\n'
    f.write_text(text, encoding="utf-8")
    assert _put(client, "chatgpt", True).status_code == 409
    assert f.read_text(encoding="utf-8") == text


def test_antigravity(client, home):
    (home / ".gemini/antigravity").mkdir(parents=True)
    assert _put(client, "antigravity", True).status_code == 200
    assert (home / ".gemini/config/mcp_config.json").exists()


def test_claude_code_uses_its_own_command(client, home, monkeypatch):
    from app.services import ai_connect
    calls = []
    monkeypatch.setattr(ai_connect.shutil, "which", lambda _n: "claude")
    monkeypatch.setattr(ai_connect.subprocess, "run", lambda cmd, **_k: (
        calls.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1])
    assert _put(client, "claude_code", True).status_code == 200
    assert calls[-1][:4] == ["claude", "mcp", "add", "mitystudio"]
    # Claude Code stores the entry with a field of its own
    (home / ".claude.json").write_text(json.dumps({"mcpServers": {
        "mitystudio": {"type": "stdio", **ai_connect.entry()}}}),
        encoding="utf-8")
    assert _state(client)["claude_code"]["connected"]


def test_claude_code_inside_vs_code_counts(client, home, monkeypatch):
    from app.services import ai_connect
    name = "claude.exe" if ai_connect.sys.platform == "win32" else "claude"

    def install(editor, version, complete=True):
        d = home / editor / "extensions" / f"anthropic.claude-code-{version}-x"
        exe = d / "resources" / "native-binary" / name
        (exe.parent if complete else d).mkdir(parents=True)
        if complete:
            exe.write_bytes(b"")
        return str(exe)

    install(".vscode", "2.1.99")
    assert _state(client)["claude_code"]["installed"]
    newest = install(".vscode", "2.1.330")
    install(".cursor", "2.1.287")
    install(".vscode", "2.1.331", complete=False)      # still being installed
    calls = []
    monkeypatch.setattr(ai_connect.subprocess, "run", lambda cmd, **_k: (
        calls.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1])
    assert _put(client, "claude_code", True).status_code == 200
    assert calls[-1][:4] == [newest, "mcp", "add", "mitystudio"]


def test_desktop_audio_tools_are_passed_on(home, monkeypatch):
    from app.services import ai_connect
    monkeypatch.setenv("MITY_FFMPEG_PATH", "C:\\x\\ffmpeg.exe")
    assert ai_connect.entry()["env"]["MITY_FFMPEG_PATH"] == "C:\\x\\ffmpeg.exe"

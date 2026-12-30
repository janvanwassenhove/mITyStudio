"""One-click connection between mITyStudio and the user's own AI apps.

Adds (or removes) the `mitystudio` MCP server in each app's own settings
file. Only that one entry is touched, the file is backed up first, and a file
we cannot read safely is left alone. No login data is read or stored.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from ..config import get_config

NAME = "mitystudio"
MCP_REQUIREMENT = "mcp>=2.4,<3"
APPS = {"claude": "Claude", "claude_code": "Claude Code",
        "chatgpt": "ChatGPT / Codex", "antigravity": "Google Antigravity"}


class ConnectError(Exception):
    pass


def entry() -> dict:
    """How an AI app starts our MCP server on this machine."""
    env = {"PYTHONPATH": str(Path(__file__).resolve().parents[2]),
           "MITY_ROOT": str(get_config().root)}
    # the desktop app brings its own audio tools; without these an export
    # started by the AI app would sound different or lack MP3
    for name in ("MITY_FFMPEG_PATH", "MITY_FLUIDSYNTH_PATH"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return {"command": sys.executable, "args": ["-m", "app.mcp_server"],
            "env": env}


def toml_block() -> str:
    e = entry()

    def q(text: str) -> str:
        return json.dumps(text, ensure_ascii=False)   # also valid TOML

    return "\n".join([
        f"[mcp_servers.{NAME}]", f"command = {q(e['command'])}",
        f"args = [{', '.join(map(q, e['args']))}]",
        "startup_timeout_sec = 60", "tool_timeout_sec = 120", "",
        f"[mcp_servers.{NAME}.env]",
        *(f"{k} = {q(v)}" for k, v in e["env"].items())]) + "\n"


# --- where each app keeps its settings ------------------------------------

def _claude_files() -> list[Path]:
    """The Windows app keeps its settings in Local/Claude-Data since November
    2026; before that in %APPDATA% or a per-package copy of it. The old folders
    stay behind, so every folder that exists is used: connected means that all
    of them have our entry."""
    home = Path.home()
    if sys.platform == "win32":
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        dirs = [*sorted(local.glob("Claude-Data/claude_*")),
                *sorted(local.glob("Packages/Claude_*/LocalCache/Roaming/Claude")),
                roaming / "Claude"]
    elif sys.platform == "darwin":
        dirs = [home / "Library/Application Support/Claude"]
    else:
        dirs = [home / ".config/Claude"]
    return [d / "claude_desktop_config.json" for d in dirs if d.is_dir()]


def _codex_file() -> Path | None:
    d = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return d / "config.toml" if d.is_dir() else None


def _antigravity_file() -> Path | None:
    gemini = Path.home() / ".gemini"
    found = any((gemini / d).is_dir()
                for d in ("config", "antigravity", "antigravity-cli"))
    return gemini / "config" / "mcp_config.json" if found else None


_EDITORS = (".vscode", ".vscode-insiders", ".cursor", ".windsurf")


def _editor_claude_exe() -> str | None:
    """The copy inside the Claude Code extension of VS Code and its relatives.
    Every copy of Claude Code reads the same settings, so for giving access
    this one is as good as a separate installation. Updates leave the older
    versions behind; the newest one counts."""
    name = "claude.exe" if sys.platform == "win32" else "claude"
    found = []
    for editor in _EDITORS:
        for d in (Path.home() / editor / "extensions").glob(
                "anthropic.claude-code-*"):
            exe = d / "resources" / "native-binary" / name
            version = re.match(r"anthropic\.claude-code-(\d+)\.(\d+)\.(\d+)", d.name)
            if version and exe.is_file():
                found.append((tuple(map(int, version.groups())), str(exe)))
    return max(found)[1] if found else None


def _claude_code_exe() -> str | None:
    from .llm.subscription import claude_exe
    return claude_exe() or _editor_claude_exe()


# --- file editing ---------------------------------------------------------

def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return ""


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".mitystudio-backup"))
    tmp = path.with_name(path.name + ".mitystudio-tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_json(path: Path) -> dict:
    text = _read(path)
    try:
        data = json.loads(text) if text.strip() else {}
    except json.JSONDecodeError as e:
        raise ConnectError(f"{path} is not valid JSON, so it was left "
                           f"unchanged ({e})") from e
    if not isinstance(data, dict) \
            or not isinstance(data.get("mcpServers", {}), dict):
        raise ConnectError(f"{path} has an unexpected layout, so it was left "
                           "unchanged")
    return data


def _set_json(path: Path, on: bool) -> None:
    data = _load_json(path)
    servers = data.setdefault("mcpServers", {})
    if on:
        servers[NAME] = entry()
    elif servers.pop(NAME, None) is None:
        return
    _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def _load_toml(path: Path) -> dict:
    try:
        return tomllib.loads(_read(path))
    except tomllib.TOMLDecodeError as e:
        raise ConnectError(f"{path} is not valid TOML, so it was left "
                           f"unchanged ({e})") from e


_OUR_TABLE = re.compile(rf'^\s*\[\s*mcp_servers\s*\.\s*"?{NAME}"?\s*[.\]]')


def _set_toml(path: Path, on: bool) -> None:
    before = _load_toml(path)
    kept, ours = [], False
    for line in _read(path).splitlines():
        if re.match(r"^\s*\[", line):
            ours = bool(_OUR_TABLE.match(line))
        if not ours:
            kept.append(line)
    text = "\n".join(kept).rstrip()
    text = (text + "\n\n" if text else "") + (toml_block() if on else "")
    # prove that nothing but our own entry differs before touching the file
    try:
        after = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConnectError(f"{path} could not be edited safely, so it was "
                           "left unchanged") from e

    def others(data: dict) -> dict:
        servers = {k: v for k, v in data.get("mcp_servers", {}).items()
                   if k != NAME}
        rest = {k: v for k, v in data.items() if k != "mcp_servers"}
        return {**rest, **({"mcp_servers": servers} if servers else {})}

    if others(before) != others(after) \
            or (NAME in after.get("mcp_servers", {})) != on:
        raise ConnectError(f"{path} could not be edited safely, so it was "
                           "left unchanged")
    _write(path, text)


def _claude_code(*args: str) -> subprocess.CompletedProcess:
    exe = _claude_code_exe()
    if exe is None:
        raise ConnectError("Claude Code was not found on this computer")
    try:
        return subprocess.run([exe, "mcp", *args], capture_output=True,
                              encoding="utf-8", errors="replace", timeout=60,
                              stdin=subprocess.DEVNULL, creationflags=getattr(
                                  subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ConnectError(f"Claude Code did not respond: {e}") from e


def _set_claude_code(on: bool) -> None:
    _claude_code("remove", NAME, "--scope", "user")   # absent is fine
    if not on:
        return
    e = entry()
    env = [part for k, v in e["env"].items() for part in ("-e", f"{k}={v}")]
    r = _claude_code("add", NAME, "--scope", "user", *env, "--",
                     e["command"], *e["args"])
    if r.returncode != 0:
        raise ConnectError((r.stderr or r.stdout).strip()[-300:])


# --- public ---------------------------------------------------------------

def _is_ours(found) -> bool:
    """Apps may add fields of their own (Claude Code adds "type")."""
    return isinstance(found, dict) \
        and {k: found.get(k) for k in ("command", "args", "env")} == entry()


def _json_connected(paths: list[Path]) -> bool:
    try:
        return bool(paths) and all(
            _is_ours(_load_json(p).get("mcpServers", {}).get(NAME))
            for p in paths)
    except (ConnectError, OSError):
        return False


def _codex_connected(path: Path) -> bool:
    try:
        return _is_ours(_load_toml(path).get("mcp_servers", {}).get(NAME))
    except (ConnectError, OSError):
        return False


def status() -> list[dict]:
    """Per AI app: is it on this computer, and is it connected to THIS studio
    (same program and same song folder)?"""
    claude, codex, anti = _claude_files(), _codex_file(), _antigravity_file()
    state = {
        "claude": (bool(claude), _json_connected(claude)),
        "claude_code": (_claude_code_exe() is not None,
                        _json_connected([Path.home() / ".claude.json"])),
        "chatgpt": (codex is not None,
                    codex is not None and _codex_connected(codex)),
        "antigravity": (anti is not None,
                        anti is not None and _json_connected([anti])),
    }
    return [{"id": i, "name": APPS[i], "installed": found, "connected": on}
            for i, (found, on) in state.items()]


def _ensure_mcp_package() -> None:
    """Installs made before the MCP server existed lack the package."""
    if importlib.util.find_spec("mcp.server.mcpserver") \
            if importlib.util.find_spec("mcp") else False:
        return
    r = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--no-input", MCP_REQUIREMENT],
        capture_output=True, encoding="utf-8", errors="replace",
        stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        raise ConnectError("could not install the 'mcp' package: "
                           + (r.stderr or r.stdout).strip()[-300:])


def set_connection(app: str, on: bool) -> None:
    if app not in APPS:
        raise ConnectError(f"unknown app {app!r}")
    if on:
        _ensure_mcp_package()
    try:
        if app == "claude_code":
            _set_claude_code(on)
        elif app == "chatgpt":
            path = _codex_file()
            if path is None:
                raise ConnectError("ChatGPT desktop / Codex was not found")
            _set_toml(path, on)
        else:
            anti = _antigravity_file()
            paths = _claude_files() if app == "claude" else [anti] if anti else []
            if not paths:
                raise ConnectError(f"{APPS[app]} was not found")
            for p in paths:
                _load_json(p)          # refuse before changing any of them
            for p in paths:
                _set_json(p, on)
    except OSError as e:
        raise ConnectError(f"could not change the settings file: {e}") from e

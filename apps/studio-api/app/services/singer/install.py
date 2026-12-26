"""One-click installation of the singing voice.

Downloads only the files listed in models.json, each pinned to one revision
and checked against its SHA-256, plus pinned Python packages in a private
environment. Interrupted downloads continue where they stopped. It ends with
the two demo voices singing a line: that proves the whole chain works here.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import (HERE, MIN_VRAM_GB, graphics_card, home, model_files,
               python_exe, ready_marker, supported)

log = logging.getLogger(__name__)

TORCH = ["torch==2.7.1", "torchaudio==2.7.1", "--index-url",
         "https://download.pytorch.org/whl/cu128"]
ENV_GB = 9.0          # packages unpacked, plus pip's temporary files
REQUIREMENTS = HERE.parents[2] / "requirements-singer.txt"

_lock = threading.Lock()
_state: dict = {"installing": False, "step": "", "progress": 0.0, "error": ""}


def _set(**kw) -> None:
    with _lock:
        _state.update(kw)


def _log_file() -> Path:
    return home() / "install.log"


def _note(text: str) -> None:
    with _log_file().open("a", encoding="utf-8") as fh:
        fh.write(f"[{datetime.now(timezone.utc):%H:%M:%S}] {text}\n")


def missing_files() -> list[dict]:
    """By size only: contents are hashed once, when they arrive."""
    out = []
    for f in model_files():
        p = home() / f["path"]
        if not p.exists() or p.stat().st_size != f["size"]:
            out.append(f)
    return out


def needed_gb() -> float:
    gb = sum(f["size"] for f in missing_files()) / 1e9
    return round(gb + (0 if python_exe().exists() else ENV_GB), 1)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def download(entry: dict, on_bytes) -> None:
    """Fetch one file, continuing a partial download; verify, then rename."""
    target = home() / entry["path"]
    part = target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    have = part.stat().st_size if part.exists() else 0
    if have > entry["size"]:
        part.unlink()
        have = 0
    if have < entry["size"]:
        req = urllib.request.Request(
            entry["url"], headers={"User-Agent": "mITyStudio",
                                   **({"Range": f"bytes={have}-"} if have else {})})
        with urllib.request.urlopen(req, timeout=60) as r:
            if have and r.status != 206:      # server started over
                have = 0
            on_bytes(have)
            with part.open("ab" if have else "wb") as fh:
                while chunk := r.read(1 << 20):
                    fh.write(chunk)
                    on_bytes(len(chunk))
    if part.stat().st_size != entry["size"] or _sha256(part) != entry["sha256"]:
        part.unlink()
        raise RuntimeError(f"{entry['path']} arrived damaged; try again")
    os.replace(part, target)


def _pip_works() -> bool:
    """False too for an environment whose creation was interrupted."""
    if not python_exe().exists():
        return False
    return subprocess.run(
        [str(python_exe()), "-m", "pip", "--version"], capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
    ).returncode == 0


def _pip(*args: str) -> None:
    cmd = [str(python_exe()), "-m", "pip", "install", "--no-input",
           "--disable-pip-version-check", *args]
    _note("pip install " + " ".join(args))
    with _log_file().open("a", encoding="utf-8") as fh:
        rc = subprocess.run(
            cmd, stdout=fh, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
    if rc:
        raise RuntimeError("the Python packages could not be installed")


def _install() -> None:
    home().mkdir(parents=True, exist_ok=True)
    _log_file().write_text("", encoding="utf-8")
    free_gb = shutil.disk_usage(home()).free / 1e9
    if free_gb < needed_gb() + 2:
        raise RuntimeError(f"not enough disk space: {needed_gb():.0f} GB "
                           f"needed, {free_gb:.0f} GB free")

    todo = missing_files()
    total = max(sum(f["size"] for f in todo), 1)
    done = 0

    def on_bytes(n: int) -> None:
        nonlocal done
        done += n
        _set(progress=round(0.6 * min(done / total, 1.0), 3))
    _set(step="models")
    for f in todo:
        _note(f"downloading {f['path']} ({f['size'] / 1e6:.0f} MB)")
        before = done
        for attempt in range(4):
            done = before
            try:
                download(f, on_bytes)
                break
            except Exception as e:  # noqa: BLE001 — network: try again
                _note(f"  {type(e).__name__}: {e}")
                if attempt == 3:
                    raise

    _set(step="packages", progress=0.62)
    if not _pip_works():
        _note("creating the Python environment")
        subprocess.run([sys.executable, "-m", "venv", "--clear",
                        str(home() / "env")],
                       check=True, capture_output=True, timeout=300,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _pip(*TORCH)
    _set(progress=0.82)
    _pip("-r", str(REQUIREMENTS))

    _set(step="test", progress=0.9)
    _note("the demo voices sing a test line")
    from .engine import make_demo_voices
    make_demo_voices()
    ready_marker().write_text(json.dumps(
        {"installed_at": datetime.now(timezone.utc).isoformat(),
         "card": graphics_card()}), encoding="utf-8")
    _note("ready")


def _run() -> None:
    try:
        _install()
        _set(installing=False, step="", progress=1.0)
    except Exception as e:  # noqa: BLE001 — shown in the Voices screen
        log.exception("singing voice installation failed")
        _note(f"failed: {e}")
        _set(installing=False, step="", error=str(e))


def start_install() -> dict:
    """Start in the background. Safe to call again: it reports, or resumes."""
    from . import available
    if available():
        return {"started": False, "reason": "already_installed"}
    if not supported():
        return {"started": False, "reason": "no_suitable_card"}
    with _lock:
        if _state["installing"]:
            return {"started": False, "reason": "already_installing"}
        _state.update(installing=True, step="models", progress=0.0, error="")
    threading.Thread(target=_run, daemon=True).start()
    return {"started": True}


def status(log_lines: int = 40) -> dict:
    from . import available
    from .engine import render_progress
    with _lock:
        st = dict(_state)
    tail: list[str] = []
    if log_lines > 0 and _log_file().exists():
        tail = _log_file().read_text(
            encoding="utf-8", errors="replace").splitlines()[-log_lines:]
    return {**st, "installed": available(), "supported": supported(),
            "card": graphics_card(), "min_vram_gb": MIN_VRAM_GB,
            "needed_gb": 0 if available() else needed_gb(),
            "rendering": render_progress(), "log": tail}

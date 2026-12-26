"""The studio's singing voice.

One engine: notes and words go in, a chosen voice sings them. It runs in its
own Python environment and process (worker/sing.py) because it needs other
package versions than the app, and because its memory is only free again once
the process ends.

  install.py    one-click installation (environment + pinned model files)
  reference.py  picks the best 12 seconds of someone's recordings
  engine.py     cuts a vocal track into phrases, renders and places them
  takes.py      judges the attempts; shared with the worker
"""
from __future__ import annotations

import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path

from ...config import get_config

LANGUAGES = ("nl", "en", "fr", "de")
DEMO_VOICES = ("female", "male")
MIN_VRAM_GB = 7.5     # an "8 GB" card reports slightly less

HERE = Path(__file__).resolve().parent


def home() -> Path:
    override = os.environ.get("MITY_SINGER_DIR")
    return Path(override) if override \
        else get_config().root / "models" / "singer"


def python_exe() -> Path:
    env = home() / "env"
    return env / "Scripts" / "python.exe" if os.name == "nt" \
        else env / "bin" / "python"


def model_files() -> list[dict]:
    return json.loads((HERE / "models.json").read_text(encoding="utf-8"))


def ready_marker() -> Path:
    return home() / "ready.json"


@lru_cache(maxsize=1)
def graphics_card() -> dict:
    """The NVIDIA card, or an empty name when there is none."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cards = []
        for line in out.stdout.strip().splitlines():
            name, _, mib = line.rpartition(",")
            cards.append({"name": name.strip(),
                          "vram_gb": round(float(mib) / 1024, 1)})
        if out.returncode == 0 and cards:
            # the worker uses the first card CUDA offers
            return cards[0]
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {"name": "", "vram_gb": 0.0}


def supported() -> bool:
    return graphics_card()["vram_gb"] >= MIN_VRAM_GB


def available() -> bool:
    if os.environ.get("MITY_DISABLE_SINGER"):
        return False
    return ready_marker().exists() and python_exe().exists() and supported()

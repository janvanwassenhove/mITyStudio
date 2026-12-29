"""How long the singing voice still needs.

It works for minutes, in steps that say nothing until they are done. So the
time is estimated from the amount of work, and from how fast this computer
turned out to be the last times.
"""
from __future__ import annotations

import json
import math
import time

from ...config import get_config

# seconds on an 8 GB card: (getting ready, per phrase or per second of music)
_USUAL = {"sing": (60.0, 35.0), "voice": (20.0, 5.0), "band": (45.0, 1.0)}

_now: dict = {}


def _file():
    return get_config().analysis_cache_dir / "singer" / "pace.json"


def _learned() -> dict[str, float]:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
        return {k: float(v) for k, v in data.items() if k in _USUAL}
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def kind_of(jobs: list[dict]) -> str:
    if any("band" in j for j in jobs):
        return "band"
    if all("src" in j or j.get("sung") for j in jobs):
        return "voice"
    return "sing"


def _work(kind: str, jobs: list[dict]) -> float:
    start, each = _USUAL[kind]
    if kind == "band":
        return start + each * sum(j.get("seconds", 180) for j in jobs)
    return start + each * len(jobs)


def begin(jobs: list[dict]) -> None:
    kind = kind_of(jobs)
    work = _work(kind, jobs)
    _now.clear()
    _now.update(kind=kind, name=next((j["name"] for j in jobs
                                      if j.get("name")), ""),
                work=work, expected=work * _learned().get(kind, 1.0),
                since=time.monotonic(), shown=0.0)


def end(done: bool) -> None:
    """Remember how fast it went; a run that was stopped says nothing."""
    now = dict(_now)
    _now.clear()
    if not done or not now:
        return
    factor = (time.monotonic() - now["since"]) / now["work"]
    learned = _learned()
    old = learned.get(now["kind"])
    factor = factor if old is None else (old + factor) / 2
    learned[now["kind"]] = round(min(max(factor, 0.1), 10.0), 3)
    try:
        _file().parent.mkdir(parents=True, exist_ok=True)
        _file().write_text(json.dumps(learned), encoding="utf-8")
    except OSError:
        pass


def estimate(value: float) -> dict:
    """`value` is how far the worker says it is (0-1). It counts for more the
    further it gets; before that the usual time does."""
    if not _now:
        return {}
    gone = time.monotonic() - _now["since"]
    by_worker = gone / value if value > 0.05 else _now["expected"]
    total = (1 - value) * _now["expected"] + value * by_worker
    # late: never "0 seconds left" while it is still busy
    left = total - gone
    if left < 0.1 * total:
        left = 0.1 * total * math.exp(min(0.0, left / total - 0.1))
    share = max(_now["shown"], min(0.99, gone / (gone + left)))
    _now["shown"] = share
    return {"kind": _now["kind"], "name": _now["name"],
            "share": round(share, 3), "elapsed": round(gone),
            "left": round(left)}

"""Test fixtures: every test runs against an isolated temp workspace root."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    """Isolated workspace root with the standard folder layout."""
    from app import config as config_mod
    from app import db as db_mod

    monkeypatch.setenv("MITY_ROOT", str(tmp_path))
    monkeypatch.setenv("MITY_AUTH_DIR", str(tmp_path / "auth"))
    # the real singing model needs a graphics card and minutes per song; tests
    # that need singing use the fake_singer fixture
    monkeypatch.setenv("MITY_DISABLE_SINGER", "1")
    monkeypatch.setenv("MITY_DISABLE_AUDIO_TAGGING", "1")
    monkeypatch.setenv("MITY_NO_BACKGROUND", "1")
    config_mod.reset_config()
    cfg = config_mod.get_config()
    cfg.ensure_dirs()
    yield cfg
    db_mod.close_db()
    config_mod.reset_config()


@pytest.fixture()
def client(workspace):
    from fastapi.testclient import TestClient
    from app.main import create_app

    app = create_app()
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def fake_singer(workspace, monkeypatch):
    """Stands in for the worker process: hums every note at its pitch. Yields
    the jobs it was given."""
    import numpy as np

    from app.services import singer
    from app.services.audio_io import read_audio, write_wav
    from app.services.singer import engine
    from app.services.singer.takes import faster

    jobs_seen: list[dict] = []

    def hum(notes: list[dict]):
        rate = engine.SAMPLE_RATE
        out = np.zeros(int((notes[-1]["offset"] + 0.3) * rate), np.float32)
        for n in notes:
            a, b = int(n["onset"] * rate), int(n["offset"] * rate)
            t = np.arange(b - a) / rate
            hz = 440 * 2 ** ((n["pitch"] - 69) / 12)
            out[a:b] += 0.4 * np.sin(2 * np.pi * hz * t)
        return out

    def run_worker(jobs, takes=2, rounds=2):
        jobs_seen.extend(jobs)
        for j in jobs:
            data = hum(j["notes"]) if "notes" in j \
                else read_audio(Path(j["src"]))[0].mean(axis=1)
            data = faster(data, engine.SAMPLE_RATE, j.get("slow", 1.0),
                          j.get("lead", 0.0))
            write_wav(Path(j["out"]), data[:, None], engine.SAMPLE_RATE)
        return [f"sang {len(j.get('notes', []))} notes" for j in jobs]

    monkeypatch.setenv("MITY_SINGER_DIR", str(workspace.root / "singer"))
    monkeypatch.setattr(singer, "available", lambda: True)
    monkeypatch.setattr(singer, "supported", lambda: True)
    monkeypatch.setattr(engine, "run_worker", run_worker)
    yield jobs_seen

"""How long the singing voice still needs."""
import json

import pytest

from app.services.singer import engine, pace


@pytest.fixture()
def clock(workspace, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(pace.time, "monotonic", lambda: now[0])
    yield now
    pace._now.clear()


JOBS = [{"name": "Paper Boats", "lyrics": ["a"], "out": f"{i}"} for i in range(4)]


def test_the_time_left_only_shrinks_and_never_ends_too_early(clock):
    pace.begin(JOBS)
    usual = 60 + 4 * 35
    first = pace.estimate(0.0)
    assert (first["kind"], first["name"]) == ("sing", "Paper Boats")
    assert first["left"] == usual and first["share"] == 0
    seen = []
    for step in range(60):                   # twice as slow as usual
        clock[0] += usual * 2 / 60
        seen.append(pace.estimate((step + 1) / 61))
    shares = [s["share"] for s in seen]
    assert shares == sorted(shares) and shares[-1] <= 0.99
    assert all(s["left"] > 0 for s in seen)
    real = [usual * 2 * (59 - i) / 60 for i in range(60)]
    assert abs(seen[45]["left"] - real[45]) < 0.6 * real[45]       # it catches on


def test_a_worker_that_says_nothing_still_shows_movement(clock):
    pace.begin(JOBS)
    shares = []
    for _ in range(30):
        clock[0] += 20
        shares.append(pace.estimate(0.03)["share"])
    assert len(set(shares)) > 10 and shares == sorted(shares)
    assert pace.estimate(0.03)["left"] > 0


def test_it_learns_how_fast_this_computer_is(clock):
    pace.begin(JOBS)
    clock[0] += 400
    pace.end(True)
    pace.begin(JOBS)
    assert pace.estimate(0.0)["left"] == 400
    clock[0] += 5
    pace.end(False)                          # stopped: that says nothing
    assert json.loads(pace._file().read_text())["sing"] == 2.0
    pace._file().write_text("broken")
    pace.begin([{"band": "x", "seconds": 100}])
    assert pace.estimate(0.0)["left"] == 145
    assert pace.estimate(0.0)["kind"] == "band"


def test_nobody_sings(client):
    assert client.get("/api/voice/singer/progress").json()["active"] is False
    assert engine.render_progress() == {"active": False, "stage": "", "value": 0.0}

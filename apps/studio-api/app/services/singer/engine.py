"""From a vocal track to a sung stem.

The track is cut into phrases of a few lyric lines. Each phrase is sung once
and kept on disk: changing one line of the lyrics re-sings only that phrase,
and a chorus that returns is not sung twice.
"""
from __future__ import annotations

import hashlib
import json
import logging
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ...config import get_config
from ...models.song import SongProject, Track
from .. import timing
from ..audio_io import read_audio, resample_linear, write_wav
from ..lyric_text import resolve_lyrics_language, syllable_count
from . import DEMO_VOICES, HERE, LANGUAGES, home, python_exe

log = logging.getLogger(__name__)

SINGER_VERSION = "1"      # part of every cached phrase: bump to re-sing all
SAMPLE_RATE = 44100
LEAD = 0.25               # seconds before the first note, for its consonants
MAX_PHRASE = 20.0         # seconds; the model was judged on 10-15
MAX_GAP = 2.5             # a longer rest starts a new phrase
SILENT_FOR = 20 * 60      # seconds without a sign of life: stop the worker

# the delivery setting of the track, as words in the model's description
MOODS = {"sing": "", "soft": "soft breathy intimate delivery",
         "powerful": "powerful belted energetic delivery",
         "rap": "rhythmic rap delivery"}

_one_at_a_time = threading.Lock()
_progress: dict = {"active": False, "stage": "", "value": 0.0}


class SingerError(RuntimeError):
    """Readable reason why nothing was sung."""


class SingerStopped(SingerError):
    """The user asked to stop."""


_running: subprocess.Popen | None = None
_stop = threading.Event()


def stop_singing() -> bool:
    """End what is being sung now; what was sung before stays. Returns whether
    there was anything to stop."""
    if not _progress["active"]:
        return False
    _stop.set()
    proc = _running
    if proc is not None and proc.poll() is None:
        proc.kill()
    return True


def render_progress() -> dict:
    return dict(_progress)


# --- cutting the track into phrases ------------------------------------------

def _tidy(seconds: float) -> float:
    """The same tune must give the same numbers wherever it is in the song
    (0.3125 can arrive as 0.31249999); a chorus is recognised by them."""
    return round(round(seconds, 6), 3)


@dataclass
class Phrase:
    lines: list[str]
    notes: list[dict]        # pitch, start, end (seconds on the timeline)

    @property
    def start(self) -> float:
        return self.notes[0]["start"]

    def line_starts(self) -> list[tuple[int, int]]:
        """(index of the first note, take) of every line in it."""
        return [(i, n["take"]) for i, n in enumerate(self.notes)
                if "take" in n] or [(0, 0)]

    def relative_notes(self) -> list[dict]:
        """Notes from the phrase's own zero, one voice at a time."""
        t0 = self.start - LEAD
        out = []
        for i, n in enumerate(self.notes):
            end = n["end"]
            if i + 1 < len(self.notes):
                end = min(end, self.notes[i + 1]["start"])
            out.append({"pitch": n["pitch"], "onset": _tidy(n["start"] - t0),
                        "offset": _tidy(max(end, n["start"] + 0.08) - t0)})
        return out


def track_notes(project: SongProject, track: Track) -> list[dict]:
    notes = []
    for clip in track.clips:
        if clip.clip_type == "sample":
            continue
        for n in clip.note_events:
            start = timing.beats_to_seconds(project,
                                            clip.start_beat + n.start_beat)
            notes.append({
                "pitch": n.midi_note, "start": start,
                "end": start + timing.beats_to_seconds(project,
                                                       n.duration_beats),
                "section_id": clip.section_id,
                "syllable": (n.lyric_syllable or "").strip(" -")})
    notes.sort(key=lambda x: x["start"])
    return notes


def lines_with_notes(project: SongProject, track: Track
                     ) -> list[tuple[str, list[dict]]]:
    """Give each lyric line the notes that sing it: one per syllable."""
    notes = track_notes(project, track)
    lines = [ln for ln in project.lyrics.lines if ln.text.strip()]

    def consume(use_sections: bool):
        out, full = [], 0
        used = [False] * len(notes)
        for line in lines:
            take = syllable_count(line.text)
            chunk = []
            for j, nd in enumerate(notes):
                if len(chunk) >= take:
                    break
                if used[j] or (use_sections and line.section_id and
                               nd["section_id"] not in (line.section_id, "")):
                    continue
                chunk.append(nd)
                used[j] = True
            if chunk:
                # copies: the first try of consume() must not mark the notes
                chunk = [dict(n) for n in chunk]
                chunk[0]["take"] = line.take
                out.append((line.text.strip(), chunk))
                full += len(chunk) >= take * 0.6
        return out, full

    strict, matched = consume(True)
    # a whole sheet assigned to one section would leave most lines unsung
    if lines and matched < len(lines) * 0.75:
        loose, matched_loose = consume(False)
        if matched_loose > matched:
            return loose
    return strict


def _syllables_only(project: SongProject, track: Track
                    ) -> list[tuple[str, list[dict]]]:
    """A melody without a lyric sheet is sung on its own syllables, or on la."""
    out: list[tuple[str, list[dict]]] = []
    for n in track_notes(project, track):
        if out and n["start"] - out[-1][1][-1]["end"] < 0.5 \
                and len(out[-1][1]) < 10:
            out[-1][1].append(n)
        else:
            out.append(("", [n]))
    return [(" ".join(n["syllable"] or "la" for n in notes), notes)
            for _, notes in out]


def phrases_of(project: SongProject, track: Track) -> list[Phrase]:
    pairs = sorted(lines_with_notes(project, track) or _syllables_only(
        project, track), key=lambda p: p[1][0]["start"])
    out: list[Phrase] = []
    for text, notes in pairs:
        last = out[-1] if out else None
        if (last is not None
                and notes[0]["start"] - last.notes[-1]["end"] <= MAX_GAP
                and notes[0]["start"] >= last.notes[-1]["start"]
                and notes[-1]["end"] - last.start <= MAX_PHRASE):
            last.lines.append(text)
            last.notes.extend(notes)
        else:
            out.append(Phrase([text], list(notes)))
    return out


# --- running the worker ------------------------------------------------------

def _cache_dir() -> Path:
    d = get_config().analysis_cache_dir / "singer"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_worker(jobs: list[dict], takes: int = 2, rounds: int = 2) -> list[str]:
    """Sing the jobs in a separate process. Returns a line per phrase."""
    if not python_exe().exists():
        raise SingerError("the singing voice is not installed")
    heard: list[str] = []
    with _one_at_a_time, tempfile.TemporaryDirectory() as td:
        # another render may have sung the same phrases while this one waited
        jobs = [j for j in jobs if not Path(j["out"]).exists()]
        if not jobs:
            return []
        global _running
        _stop.clear()
        spec = Path(td) / "jobs.json"
        spec.write_text(json.dumps({"jobs": jobs, "takes": takes,
                                    "rounds": rounds}), encoding="utf-8")
        _progress.update(active=True, stage="prepare", value=0.0)
        error = ""
        log_path = _cache_dir() / "worker.log"
        try:
            with log_path.open("w", encoding="utf-8") as err:
                proc = subprocess.Popen(
                    [str(python_exe()), "-W", "ignore",
                     str(HERE / "worker" / "sing.py"), str(home()), str(spec)],
                    stdout=subprocess.PIPE, stderr=err, text=True,
                    encoding="utf-8", errors="replace",
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                _running = proc
                if _stop.is_set():        # asked while it was starting
                    proc.kill()
                watchdog = threading.Timer(SILENT_FOR, proc.kill)
                watchdog.start()
                try:
                    for line in proc.stdout:
                        watchdog.cancel()
                        watchdog = threading.Timer(SILENT_FOR, proc.kill)
                        watchdog.start()
                        try:
                            ev = json.loads(line)
                        except ValueError:
                            continue
                        if ev["event"] == "progress":
                            _progress.update(stage=ev["stage"],
                                             value=ev["value"])
                        elif ev["event"] == "done":
                            v = ev.get("verdict")
                            if v is None:
                                continue
                            heard.append(
                                f"heard {v['heard']!r} (word errors "
                                f"{v['wer']:.0%}, {v['cents']:.0f} cents off, "
                                f"best of {ev['tries']})")
                        elif ev["event"] == "error":
                            error = ev["message"]
                    proc.wait()
                finally:
                    watchdog.cancel()
                    if proc.poll() is None:
                        proc.kill()
                    proc.stdout.close()
        finally:
            _running = None
            _progress.update(active=False, stage="", value=0.0)
        if _stop.is_set():
            raise SingerStopped("singing was stopped")
        if proc.returncode != 0 or error:
            raise SingerError(error or "the singing voice stopped unexpectedly "
                              f"(details in {log_path.name})")
    return heard


def demo_voice(gender: str) -> Path:
    """A voice that belongs to nobody: the model's own singing, recorded once
    so that it stays the same singer from phrase to phrase."""
    return home() / "voices" / f"demo_{gender}.wav"


# a small tune that shows a voice's range; sung when installing
_DEMO_LINES = ["Every morning brings a new song", "and I sing it all day long"]
_DEMO_TUNE = [60, 60, 62, 64, 64, 65, 67, 67, 67, 65, 64, 64, 62, 62, 60]


def make_demo_voices() -> None:
    todo = [g for g in DEMO_VOICES if not demo_voice(g).exists()]
    if not todo:
        return
    notes, t = [], LEAD
    for i, pitch in enumerate(_DEMO_TUNE):
        long = i in (7, len(_DEMO_TUNE) - 1)
        notes.append({"pitch": pitch, "onset": round(t, 3),
                      "offset": round(t + (1.2 if long else 0.52), 3)})
        t += 1.6 if long else 0.55
    demo_voice("female").parent.mkdir(parents=True, exist_ok=True)
    jobs = [{"lang": "en", "bpm": 110, "lyrics": _DEMO_LINES, "notes": notes,
             "gender": g, "ref": None, "mood": "",
             "out": str(demo_voice(g))} for g in todo]
    run_worker(jobs)


TEST_LINES = {
    "nl": "Vandaag zing ik een nieuw lied voor jou",
    "en": "Today I sing a brand new song for you",
    "fr": "Aujourd'hui je chante une chanson pour toi",
    "de": "Heute singe ich ein neues Lied für dich",
}


def sing_test_line(reference: Path, language: str) -> Path:
    """One line in this voice, kept until the recordings change."""
    lang = language if language in TEST_LINES else "en"
    out = _cache_dir() / f"test_{lang}_{reference.stem}_v{SINGER_VERSION}.wav"
    if not out.exists():
        tune = [60, 62, 64, 64, 65, 67, 67, 65, 64, 62, 60, 60, 60]
        count = syllable_count(TEST_LINES[lang])
        notes, t = [], LEAD
        for i in range(count):
            long = 1.3 if i == count - 1 else 0.5
            notes.append({"pitch": tune[i % len(tune)], "onset": round(t, 3),
                          "offset": round(t + long, 3)})
            t += 0.53
        run_worker([{"lang": lang, "bpm": 110, "mood": "", "gender": None,
                     "lyrics": [TEST_LINES[lang]], "notes": notes,
                     "ref": str(reference), "out": str(out)}])
    return out


def revoice(mono: np.ndarray, reference: Path) -> np.ndarray:
    """Someone's own singing, in another voice; timing and melody stay."""
    key = hashlib.sha256(mono.astype(np.float32).tobytes()
                         + reference.read_bytes()).hexdigest()[:24]
    out = _cache_dir() / f"take_{key}.wav"
    if not out.exists():
        src = _cache_dir() / f"take_{key}.in.wav"
        write_wav(src, mono[:, None], SAMPLE_RATE)
        try:
            run_worker([{"src": str(src), "ref": str(reference),
                         "out": str(out)}])
        finally:
            src.unlink(missing_ok=True)
    data, rate = read_audio(out)
    data = data.mean(axis=1)
    if rate != SAMPLE_RATE:
        data = resample_linear(data[:, None], rate, SAMPLE_RATE)[:, 0]
    # as loud as the take itself was
    level = np.sqrt(np.mean(mono ** 2)) / max(np.sqrt(np.mean(data ** 2)), 1e-6)
    return (data * level).astype(np.float32)


# --- the stem ----------------------------------------------------------------

def _level(x: np.ndarray) -> np.ndarray:
    """Every phrase equally loud, judged on where there is voice."""
    n = len(x) // 441
    if n == 0:
        return x
    rms = np.sqrt(np.mean(x[:n * 441].reshape(n, 441) ** 2, axis=1))
    voiced = rms[rms > 0.1 * max(float(rms.max()), 1e-6)]
    if not len(voiced) or rms.max() < 1e-4:
        return x
    gain = 0.12 / float(np.sqrt(np.mean(voiced ** 2)))
    peak = float(np.abs(x).max()) * gain
    return x * (gain * min(1.0, 0.89 / peak))


def _phrase_audio(wav: Path) -> np.ndarray:
    data, rate = read_audio(wav)
    mono = data.mean(axis=1)
    if rate != SAMPLE_RATE:
        mono = resample_linear(mono[:, None], rate, SAMPLE_RATE)[:, 0]
    return _level(mono)


def _join_takes(ph: Phrase, sung: dict[int, np.ndarray]) -> np.ndarray:
    """Every line from the take it asks for, so that singing one line again
    leaves its neighbours alone. The change falls where it is quietest between
    two lines."""
    lines = [(i, t if t in sung else next(iter(sung)))
             for i, t in ph.line_starts()]
    out = sung[lines[0][1]].copy()
    fade = int(0.03 * SAMPLE_RATE)
    now = lines[0][1]
    t0 = ph.start - LEAD
    for i, take in lines[1:]:
        if take == now:
            continue
        old, new, now = sung[now], sung[take], take
        size = min(len(old), len(new))
        # a consonant comes before its note, the last one rings on after it
        a = int((ph.notes[i - 1]["end"] - 0.05 - t0) * SAMPLE_RATE)
        b = int((ph.notes[i]["start"] - t0) * SAMPLE_RATE)
        a, b = max(0, min(a, b - 2 * fade)), min(b, size - fade)
        loud = np.convolve(np.abs(old[a:b]) + np.abs(new[a:b]),
                           np.ones(fade) / fade, "valid")
        cut = a + int(np.argmin(loud)) if len(loud) else a
        ramp = np.linspace(0, 1, fade, dtype=np.float32)
        out = np.concatenate([
            out[:cut],
            old[cut:cut + fade] * (1 - ramp) + new[cut:cut + fade] * ramp,
            new[cut + fade:]])
    return out


def sing(project: SongProject, track: Track, reference: Path,
         gender: str | None, out_path: Path) -> tuple[list[str], list[str]]:
    """Sing the whole track. Returns (log, warnings)."""
    notes_log: list[str] = []
    warnings: list[str] = []
    lang = resolve_lyrics_language(project).lower()
    if lang not in LANGUAGES:
        warnings.append(f"the singing voice was not tested in {lang!r}; "
                        "singing it as English")
        lang = "en"
    phrases = phrases_of(project, track)
    if not phrases:
        raise SingerError("there are no lyrics with a melody on this track yet")
    mood = MOODS.get(track.vocal_style, "")
    voice = hashlib.sha256(reference.read_bytes()).hexdigest()[:16]

    # a phrase with a line that had to be sung again exists in several takes
    placed: list[tuple[Phrase, dict[int, Path]]] = []
    jobs: dict[Path, dict] = {}
    for ph in phrases:
        wavs: dict[int, Path] = {}
        for take in sorted({t for _, t in ph.line_starts()}):
            job = {"lang": lang, "bpm": project.bpm, "lyrics": ph.lines,
                   "notes": ph.relative_notes(), "mood": mood, "gender": gender}
            if take:
                job["take"] = take
            key = hashlib.sha256(json.dumps(
                [SINGER_VERSION, voice, job], sort_keys=True,
                ensure_ascii=False).encode()).hexdigest()[:24]
            wav = wavs[take] = _cache_dir() / f"sung_{key}.wav"
            if not wav.exists():
                jobs[wav] = {**job, "ref": str(reference), "out": str(wav)}
        placed.append((ph, wavs))
    if jobs:
        notes_log.extend(run_worker(list(jobs.values())))
    reused = max(0, len(phrases) - len(jobs))
    notes_log.insert(0, f"sang {len(jobs)} phrase(s) in {lang}, "
                        f"{reused} reused")

    total = max(int(project.duration_seconds() * SAMPLE_RATE), SAMPLE_RATE)
    stem = np.zeros(total, dtype=np.float32)
    for ph, wavs in placed:
        sung = {take: _phrase_audio(w) for take, w in wavs.items()
                if w.exists()}
        if len(sung) < len(wavs):
            warnings.append(f"line {ph.lines[0][:40]!r} was not sung")
        if not sung:
            continue
        mono = _join_takes(ph, sung)
        at = int((ph.start - LEAD) * SAMPLE_RATE)
        if at < 0:
            mono, at = mono[-at:], 0
        n = min(len(mono), total - at)
        if n > 0:
            stem[at:at + n] += mono[:n]
    peak = float(np.abs(stem).max())
    if peak > 0.98:
        stem *= 0.98 / peak
    write_wav(out_path, np.repeat(stem[:, None], 2, axis=1), SAMPLE_RATE)
    return notes_log, warnings

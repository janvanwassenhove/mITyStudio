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
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ...config import get_config
from ...models.song import SongProject, Track
from .. import timing
from ..audio_io import read_audio, resample_linear, write_wav
from ..lyric_text import resolve_lyrics_language, spelled, syllable_count
from . import pace, styles
from .takes import octave_shift, slowness, unheard_lines, version_path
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
         "rap": "fast rhythmic spoken rap flow, talking, not singing"}

_one_at_a_time = threading.Lock()
_progress: dict = {"active": False, "stage": "", "value": 0.0}


MEMORY = "[memory] "      # marks an error that a fresh worker may not have


class SingerError(RuntimeError):
    """Readable reason why nothing was sung."""


class SingerStopped(SingerError):
    """The user asked to stop."""


# The app lets the worker wait for more work, so that singing one line again
# does not start with a minute of loading. Off for programs that do one thing.
keep_loaded = False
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
    return {**_progress, **(pace.estimate(_progress["value"])
                            if _progress["active"] else {})}


# --- cutting the track into phrases ------------------------------------------

def _tidy(seconds: float) -> float:
    """The same tune must give the same numbers wherever it is in the song
    (0.3125 can arrive as 0.31249999); a chorus is recognised by them."""
    return round(round(seconds, 6), 3)


# which singing a line uses: how often it was asked again, and which of the
# takes made then (0 = the one judged best)
Version = tuple[int, int]


@dataclass
class Phrase:
    lines: list[str]
    notes: list[dict]        # pitch, start, end (seconds on the timeline)
    spoken: bool = False

    @property
    def start(self) -> float:
        return self.notes[0]["start"]

    @property
    def slow(self) -> float:
        """Quick phrases are sung this many times slower and sped up at the
        end. Rap is talking: the model does that at full speed."""
        return 1.0 if self.spoken else slowness(self.notes)

    @property
    def singing_time(self) -> float:
        return (self.notes[-1]["end"] - self.start) * self.slow

    def line_starts(self) -> list[tuple[int, "Version"]]:
        """(index of the first note, version) of every line in it."""
        return [(i, n["version"]) for i, n in enumerate(self.notes)
                if "version" in n] or [(0, (0, 0))]

    def relative_notes(self) -> list[dict]:
        """Notes from the phrase's own zero, one voice at a time, at the
        tempo they are sung."""
        slow = self.slow
        out = []
        for i, n in enumerate(self.notes):
            end = n["end"]
            if i + 1 < len(self.notes):
                end = min(end, self.notes[i + 1]["start"])
            end = max(end, n["start"] + 0.08)
            out.append({"pitch": n["pitch"],
                        "onset": _tidy((n["start"] - self.start) * slow + LEAD),
                        "offset": _tidy((end - self.start) * slow + LEAD)})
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
            free = [j for j, nd in enumerate(notes)
                    if not used[j] and not (
                        use_sections and line.section_id and
                        nd["section_id"] not in (line.section_id, ""))]
            # the notes that spell this line, else one for every syllable
            exact = spelled(line.text, [notes[j]["syllable"] for j in free])
            take = syllable_count(line.text) if exact is None else len(exact)
            chunk = []
            for j in free[:take]:
                chunk.append(notes[j])
                used[j] = True
            if chunk:
                # copies: the first try of consume() must not mark the notes
                chunk = [dict(n) for n in chunk]
                chunk[0]["version"] = (line.take, line.pick)
                chunk[0]["line_id"] = line.id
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
    return [(" ".join(n["syllable"] or "la" for n in notes
                      if n["syllable"] != "_") or "la", notes)
            for _, notes in out]


def phrases_of(project: SongProject, track: Track) -> list[Phrase]:
    pairs = sorted(lines_with_notes(project, track) or _syllables_only(
        project, track), key=lambda p: p[1][0]["start"])
    spoken = track.vocal_style == "rap"
    out: list[Phrase] = []
    for text, notes in pairs:
        last = out[-1] if out else None
        if (last is not None
                and notes[0]["start"] - last.notes[-1]["end"] <= MAX_GAP
                and notes[0]["start"] >= last.notes[-1]["start"]):
            both = Phrase([*last.lines, text], [*last.notes, *notes], spoken)
            if both.singing_time <= MAX_PHRASE:
                out[-1] = both
                continue
        out.append(Phrase([text], list(notes), spoken))
    return out


# --- running the worker ------------------------------------------------------

def _cache_dir() -> Path:
    d = get_config().analysis_cache_dir / "singer"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _start_worker(spec: Path) -> subprocess.Popen:
    args = ["--serve"] if keep_loaded else [str(spec)]
    log_file = _cache_dir() / "worker.log"
    # why the last one ended may be in there; a worker that was just stopped
    # can hold on to it for a moment
    for _ in range(50):
        try:
            if log_file.exists():
                log_file.replace(log_file.with_name("worker.previous.log"))
            break
        except PermissionError:
            time.sleep(0.2)
    with log_file.open("w", encoding="utf-8") as err:
        return subprocess.Popen(
            [str(python_exe()), "-W", "ignore",
             str(HERE / "worker" / "sing.py"), str(home()), *args],
            stdin=subprocess.PIPE if keep_loaded else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=err, text=True,
            encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _end(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait()
    for pipe in (proc.stdin, proc.stdout):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:       # it went away with text still in the pipe
                pass


def close_worker() -> None:
    """The app stops."""
    global _running
    proc, _running = _running, None
    if proc is not None:
        _end(proc)


def _converse(proc: subprocess.Popen, spec: Path, heard: list[str]
              ) -> tuple[bool, str]:
    """Give the worker its jobs and follow it. (it finished, its error)."""
    if proc.stdin is not None:
        try:
            proc.stdin.write(f"{spec}\n")
            proc.stdin.flush()
        except OSError:           # it had just stopped waiting
            return False, ""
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
                _progress.update(stage=ev["stage"], value=ev["value"])
            elif ev["event"] == "done" and ev.get("verdict"):
                v = ev["verdict"]
                heard.append(f"heard {v['heard']!r} (word errors "
                             f"{v['wer']:.0%}, {v['cents']:.0f} cents off, "
                             f"best of {ev['tries']})")
            elif ev["event"] == "finished":
                return True, ""
            elif ev["event"] == "error":
                return False, (MEMORY if ev.get("code") == "gpu_memory"
                               else "") + ev["message"]
        return False, ""
    finally:
        watchdog.cancel()


def _finished(job: dict) -> bool:
    """The result is there, in every version the song uses."""
    out = Path(job["out"])
    return out.exists() and all(
        version_path(out, k).exists()
        or not version_path(Path(job["raw"]), k).exists()
        for k in job.get("picks", ()))


def run_worker(jobs: list[dict], takes: int = 2, rounds: int = 2) -> list[str]:
    """Sing the jobs in a separate process. Returns a line per phrase."""
    global _running
    if not python_exe().exists():
        raise SingerError("the singing voice is not installed")
    heard: list[str] = []
    with _one_at_a_time, tempfile.TemporaryDirectory() as td:
        # another render may have sung the same phrases while this one waited
        jobs = [j for j in jobs if not _finished(j)]
        if not jobs:
            return []
        _stop.clear()
        spec = Path(td) / "jobs.json"
        spec.write_text(json.dumps({"jobs": jobs, "takes": takes,
                                    "rounds": rounds}), encoding="utf-8")
        pace.begin(jobs)
        _progress.update(active=True, stage="prepare", value=0.0)
        done, error = False, ""
        try:
            for attempt in range(2):
                waiting = _running is not None and _running.poll() is None
                if not waiting:
                    close_worker()
                    _running = _start_worker(spec)
                if _stop.is_set():        # asked while it was starting
                    break
                done, error = _converse(_running, spec, heard)
                # one that was waiting may have given up just now: once more
                # with an empty memory
                # one that had been working for a while can also trip over the
                # graphics driver; a new one starts clean
                error = error.removeprefix(MEMORY)
                if done or not waiting or _stop.is_set():
                    break
                close_worker()
                log.warning("the waiting singer stopped (%s); starting again",
                            error or "no reason given")
        finally:
            if not (done and keep_loaded):
                close_worker()
            _progress.update(active=False, stage="", value=0.0)
            pace.end(done)
        if _stop.is_set() and not done:
            raise SingerStopped("singing was stopped")
        if not done:
            raise SingerError(error or "the singing voice stopped unexpectedly "
                              "(details in worker.log)")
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


def sing_test_line(reference: Path, language: str, name: str = "") -> Path:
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
                     "ref": str(reference), "out": str(out), "name": name}])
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


def _join_takes(ph: Phrase, sung: dict[Version, np.ndarray]) -> np.ndarray:
    """Every line from the version it asks for, so that singing one line again
    leaves its neighbours alone. The change falls where it is quietest between
    two lines."""
    lines = [(i, v if v in sung else next(iter(sung)))
             for i, v in ph.line_starts()]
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


@dataclass
class Setup:
    """What every phrase of a track has in common."""
    lang: str
    mood: str
    style: str
    tune: float
    voice: str
    reference: Path
    gender: str | None
    # loud singing: one octave for the whole song, or a high chorus would end
    # up below its verse
    octave: dict[str, int] | None = None


def setup_of(project: SongProject, track: Track, reference: Path,
             gender: str | None) -> Setup:
    lang = resolve_lyrics_language(project).lower()
    loud, notes = styles.is_loud(track.vocal_style, track.vocal_genre), []
    if loud:
        notes = track_notes(project, track)
    return Setup(lang if lang in LANGUAGES else "en",
                 MOODS["powerful" if loud else track.vocal_style],
                 styles.words_for(track.vocal_genre),
                 round(track.vocal_tune, 2),
                 hashlib.sha256(reference.read_bytes()).hexdigest()[:16],
                 reference, gender,
                 {g: octave_shift(notes, g, loud=True)
                  for g in ("male", "female")} if notes else None)


def job_of(project: SongProject, ph: Phrase, take: int, s: Setup) -> dict:
    """What the worker needs for one phrase, including where it goes: `raw`
    are the takes before they get their voice, `out` the result."""
    job = {"lang": s.lang, "bpm": project.bpm, "lyrics": ph.lines,
           "notes": ph.relative_notes(), "mood": s.mood, "gender": s.gender}
    if take:
        job["take"] = take
    if s.mood == MOODS["rap"]:
        job["spoken"] = True
    if ph.slow > 1:
        job.update(slow=ph.slow, lead=LEAD, bpm=project.bpm / ph.slow)
    if s.style:
        job["style"] = s.style
    if s.octave:
        job["octave"] = s.octave
    key = hashlib.sha256(json.dumps(
        [SINGER_VERSION, s.voice, job], sort_keys=True,
        ensure_ascii=False).encode()).hexdigest()[:24]
    tuned = f"_t{round(s.tune * 100)}" if s.tune else ""
    raw = _cache_dir() / f"raw_{key}.wav"
    return {**job, "tune": s.tune, "ref": str(s.reference), "raw": str(raw),
            "out": str(_cache_dir() / f"sung_{key}{tuned}.wav"),
            "sung": raw.with_suffix(".json").exists()}


def _not_heard(ph: Phrase, jobs: dict[Version, dict]) -> list[str]:
    """Lines whose words the listener missed in the version the song uses."""
    out = []
    for text, (_, version) in zip(ph.lines, ph.line_starts()):
        try:
            found = json.loads(Path(jobs[version]["raw"]).with_suffix(".json")
                               .read_text(encoding="utf-8"))["versions"]
            heard = found[min(version[1], len(found) - 1)]["heard"]
        except (OSError, ValueError, KeyError, IndexError):
            continue                     # sung before this was written down
        if text in unheard_lines(ph.lines, heard):
            out.append(text)
    return out


def sing(project: SongProject, track: Track, reference: Path,
         gender: str | None, out_path: Path) -> tuple[list[str], list[str]]:
    """Sing the whole track. Returns (log, warnings)."""
    notes_log: list[str] = []
    warnings: list[str] = []
    s = setup_of(project, track, reference, gender)
    if resolve_lyrics_language(project).lower() != s.lang:
        warnings.append("the singing voice was not tested in "
                        f"{resolve_lyrics_language(project)!r}; "
                        "singing it as English")
    phrases = phrases_of(project, track)
    if not phrases:
        raise SingerError("there are no lyrics with a melody on this track yet")

    # a phrase with a line that had to be sung again exists in several takes
    placed: list[tuple[Phrase, dict[Version, Path],
                       dict[Version, dict]]] = []
    jobs: dict[str, dict] = {}
    for ph in phrases:
        wavs: dict[Version, Path] = {}
        its: dict[Version, dict] = {}
        for take, pick in sorted({v for _, v in ph.line_starts()}):
            job = job_of(project, ph, take, s)
            job = jobs.setdefault(job["out"], job)
            job.setdefault("picks", []).append(pick)
            wavs[take, pick] = version_path(Path(job["out"]), pick)
            its[take, pick] = job
        placed.append((ph, wavs, its))
    todo = [j for j in jobs.values() if not _finished(j)]
    if todo:
        for j in todo:
            j["name"] = project.title
        notes_log.extend(run_worker(todo))
    new = sum(not j["sung"] for j in todo)
    notes_log.insert(0, f"sang {new} phrase(s) in {s.lang}, "
                        f"{max(0, len(phrases) - new)} reused")
    total = max(int(project.duration_seconds() * SAMPLE_RATE), SAMPLE_RATE)
    stem = np.zeros(total, dtype=np.float32)
    silent: list[str] = []
    for ph, wavs, its in placed:
        sung = {}
        for version, wav in wavs.items():
            # a version that is gone: the best one of that take
            best = version_path(wav, 0) if version[1] == 0 else \
                wav.with_name(wav.name.replace(f"_v{version[1]}.", "."))
            found = wav if wav.exists() else best
            if found.exists():
                sung[version] = _phrase_audio(found)
        if len(sung) < len(wavs):
            warnings.append(f"line {ph.lines[0][:40]!r} was not sung")
        if not sung:
            continue
        silent += _not_heard(ph, its)
        mono = _join_takes(ph, sung)
        at = int((ph.start - LEAD) * SAMPLE_RATE)
        if at < 0:
            mono, at = mono[-at:], 0
        n = min(len(mono), total - at)
        if n > 0:
            stem[at:at + n] += mono[:n]
    if silent:           # the screen translates this one, up to the colon
        warnings.append("words missing in: "
                        + " / ".join(dict.fromkeys(silent)))
    peak = float(np.abs(stem).max())
    if peak > 0.98:
        stem *= 0.98 / peak
    write_wav(out_path, np.repeat(stem[:, None], 2, axis=1), SAMPLE_RATE)
    return notes_log, warnings

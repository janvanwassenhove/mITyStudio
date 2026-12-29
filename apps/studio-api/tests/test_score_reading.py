"""Sheet music from a picture: what the AI copied, checked and made into a
song. The music here was made up for these tests."""
import json

import pytest

from app.models.song import SongProject
from app.services import chords, lyric_text, lyrics_editing, music_gen
from app.services import score_song, score_vision as sv
from app.services.llm import provider as llm

PARTS = [{"id": "V", "name": "Voice", "instrument": "voice", "transpose": 0},
         {"id": "R", "name": "Piano right hand", "instrument": "piano"},
         {"id": "L", "name": "Piano left hand", "instrument": "piano"}]


def bar(n, v, r="r:4", l="r:4", words=(), **more):
    return {"n": n, "system": 1, "notes": {"V": v, "R": r, "L": l},
            "words": [list(w) for w in words], "chords": [], **more}


def sheet() -> dict:
    """A bar of piano, then two bars with two verses that are repeated."""
    return {"kind": "notation", "title": "Paper Boats", "style": "folk",
            "language": "en", "bpm": 120, "bpm_printed": True,
            "key": "F major", "time_signature": "4/4", "parts": PARTS,
            "bars": [
                bar(1, "r:4", "A4+C5+F4:4", "F2:4", chords=[["F", 0]]),
                bar(2, "F4:1 G4:1 A4:1 B4:1", "F4+A4:2 E4+G4:2", "F2:2 C2:2",
                    [["Pa-", "per", "boats", "go"],
                     ["Lit-", "tle", "lights", "come"]],
                    chords=[["F", 0], ["C/E", 2]], repeat_start=True),
                bar(3, "C5:2 A4:.5 G4:.5 r:1", "F4+A4:4", "F2:4",
                    [["sail-", "_", "ing"], ["home", "to", "me"]],
                    chords=[["F", 0]], repeat_end=True)]}


def ready(reading: dict) -> dict:
    sv._tidy(reading)
    return reading


@pytest.fixture
def ai(monkeypatch):
    """An AI that gives prepared answers, and remembers what it was asked."""
    class Reader:
        asked: list = []
        answers: list = []

        def look(self, instructions, question, images):
            self.asked.append((question, len(images)))
            a = self.answers.pop(0) if len(self.answers) > 1 \
                else self.answers[0]
            return a if isinstance(a, str) else json.dumps(a)
    reader = Reader()
    reader.asked, reader.answers = [], []
    monkeypatch.setattr(sv, "_reader", lambda: reader)
    return reader


def picture(path):
    from PIL import Image
    Image.new("RGB", (400, 500), "white").save(path)
    return path


# --- the notation ---

def test_the_key_and_the_accidentals_decide_the_pitch(workspace):
    signs = sv.key_signs("Bb major")
    assert signs == {"B": -1, "E": -1}
    assert sv.key_signs("A minor") == {} and sv.key_signs("E minor") == {"F": 1}
    notes = sv.parse_voice("B4:1 Bn4:.5 F#4+Eb4:1/2 r:2", signs)
    assert [n["midis"] for n in notes] == [[70], [71], [66, 63], []]
    assert [n["beats"] for n in notes] == [1, 0.5, 0.5, 2]
    with pytest.raises(ValueError):
        sv.parse_voice("H4:1", signs)


def test_a_tie_is_one_long_note_and_carries_its_accidental(workspace):
    r = ready({"key": "F major", "parts": PARTS, "bars": [
        bar(1, "r:3 Bn4:1~"), bar(2, "B4:2 B4:2")]})
    first, second = sv.play_through(r, PARTS[0], [(b, -1) for b in r["bars"]])
    assert [(n["midi"], n["beats"]) for n in first] == [(71, 3)]
    assert [(n["midi"], n["at"]) for n in second] == [(70, 2)]


def test_reading_mistakes_are_found(workspace):
    assert sv.problems(ready(sheet())) == {}
    r = sheet()
    r["bars"][1]["notes"]["R"] = "F4+A4:2 E4+G4:1"        # a beat short
    r["bars"][1]["words"][0] = ["Pa-", "per", "boats"]
    r["bars"][1]["chords"] = [["Hm", 0]]
    r["bars"].append(bar(4, "r:4"))
    r["bars"][1]["repeat_start"] = False
    found = " ".join(sv.problems(ready(r))[1])
    assert "3 beats" in found and "3 syllables for 4" in found \
        and "'Hm'" in found


def test_a_staff_read_too_high_does_not_fit_its_chord(workspace):
    r = sheet()
    r["bars"][0]["notes"].update(R="G4+B4+D5:4", L="G2:4")
    assert "do not fit the chord" in sv.problems(ready(r))[0][0]


# --- the order of the bars ---

@pytest.mark.parametrize("bars,verses,expected", [
    ([{}, {"repeat_start": True}, {"repeat_end": True}, {}], 1, [0, 1, 2, 1, 2, 3]),
    ([{}, {"ending": [1], "repeat_end": True}, {"ending": [2]}, {}], 1,
     [0, 1, 0, 2, 3]),
    ([{"mark": ["segno"]}, {"mark": ["to coda"]}, {"jump": "D.S. al Coda"},
      {"mark": ["coda"]}], 1, [0, 1, 2, 0, 1, 3]),
    ([{}, {"mark": ["fine"]}, {"jump": "D.C. al Fine"}], 1, [0, 1, 2, 0, 1]),
    # the page ends before the repeat closes, but holds a second verse
    ([{}, {"repeat_start": True}, {}], 2, [0, 1, 2, 1, 2]),
    ([{}, {}], 2, [0, 1]),
])
def test_repeats_are_written_out(workspace, bars, verses, expected):
    assert [i for i, _ in score_song.play_order(bars, verses)] == expected


# --- notation becomes a song ---

def test_notes_and_words_are_taken_over_exactly(workspace):
    song, notes = score_song.build(ready(sheet()))
    assert (song.title, song.bpm, song.key) == ("Paper Boats", 120, "F major")
    assert notes == []
    assert [(s.name, s.start_bar, s.length_bars) for s in song.sections] == [
        ("Intro", 0, 1), ("Verse 1", 1, 2), ("Verse 2", 3, 2)]
    piano, voice = song.tracks             # both hands are one piano
    assert (piano.track_type, voice.track_type) == ("keys", "lead_vocal")
    one, two = voice.clips
    assert [n.midi_note for n in one.note_events] == [65, 67, 69, 70, 72, 69, 67]
    assert [n.lyric_syllable for n in one.note_events] == [
        "Pa", "per", "boats", "go", "sail", "_", "ing"]
    assert [n.start_beat for n in two.note_events] == [0, 1, 2, 3, 4, 6, 6.5]
    assert "".join(line.text for line in song.lyrics.lines).startswith(
        "Paper boats go")
    assert [(c.symbol, c.beat) for c in song.sections[1].chords] == [
        ("F", 0), ("C/E", 2), ("F", 4)]


def test_every_word_gets_its_own_notes(workspace):
    from app.services.singer import engine
    song, _ = score_song.build(ready(sheet()))
    pairs = engine.lines_with_notes(song, song.tracks[-1])
    sung = " ".join(text for text, _ in pairs)
    assert "Paper boats go sailing" in sung
    assert sum(len(notes) for _, notes in pairs) == 14


def test_words_that_the_paper_divides_its_own_way(workspace):
    assert lyric_text.spelled("ev'ry night", ["ev-", "'ry", "_", "night", "x"]
                              ) == [0, 0, 0, 1]
    assert lyric_text.spelled("ev'ry night", ["ev", "ening"]) is None


def test_correcting_a_word_keeps_the_melody(workspace):
    song, _ = score_song.build(ready(sheet()))
    voice, line = song.tracks[-1], song.lyrics.lines[0]
    before = [(n.midi_note, n.start_beat)
              for c in voice.clips for n in c.note_events]
    lyrics_editing.update_line(song, line.id,
                               line.text.replace("boats", "ships"))
    assert before == [(n.midi_note, n.start_beat)
                      for c in voice.clips for n in c.note_events]
    assert "ships" in [n.lyric_syllable for n in voice.clips[0].note_events]


# --- chord sheets ---

def chord_sheet() -> dict:
    return {"kind": "chords", "title": "Tin Roof", "style": "punk rock",
            "language": "en", "bpm": 180, "bpm_printed": True,
            "key": "C major", "time_signature": "4/4", "capo": 2,
            "sections": [{"name": "Verse 1", "lines": [
                {"text": "Rain is falling on the old tin roof",
                 "chords": [["C", 0], ["Am", 4], ["G7", 8]]},
                {"text": "", "chords": [["F", 0]]}]}]}


def test_a_chord_sheet_keeps_its_chords_on_their_words(workspace):
    song, notes = score_song.build(chord_sheet())
    assert song.key == "D major"                         # the capo counts
    section = song.sections[0]
    assert [c.symbol for c in section.chords] == ["D", "Bm", "A7", "G"]
    voice = next(t for t in song.tracks if t.track_type == "lead_vocal")
    by_beat = {n.start_beat: n.lyric_syllable
               for n in voice.clips[0].note_events}
    assert by_beat[section.chords[0].beat].startswith("Rain")
    assert by_beat[section.chords[1].beat] == "the"
    assert {"drums", "bass", "guitar"} <= {t.track_type for t in song.tracks}
    assert any("melody" in n for n in notes)             # it is said, too
    # what the bass plays belongs to the chords of the sheet
    bass = next(t for t in song.tracks if t.track_type == "bass")
    assert {n.midi_note % 12 for n in bass.clips[0].note_events
            if n.start_beat < section.chords[1].beat - 1} <= {2, 6, 9}


# --- reading ---

def test_two_readings_that_agree_are_enough(workspace, ai):
    ai.answers = [sheet()]
    path = picture(workspace.scores_dir / "a.png")
    reading = sv.read_score(path)
    assert len(ai.asked) == 2 and reading["doubts"] == []
    sv.read_score(path)                     # kept: the AI is not asked again
    assert len(ai.asked) == 2
    sv.read_score(path, fresh=True)
    assert len(ai.asked) == 4


def test_later_pages_go_on_where_the_first_stopped(workspace, ai, monkeypatch):
    from PIL import Image
    blank = Image.new("RGB", (400, 500), "white")
    monkeypatch.setattr(sv, "load_pages", lambda p: ([blank, blank], "", 3))
    second = {"kind": "notation", "key": "C major", "time_signature": "3/4",
              "bars": [bar(1, "B4:3", "r:3", "r:3"),
                       bar(2, "B4:3", "r:3", "r:3")]}
    ai.answers = [sheet(), sheet(), second]
    reading = sv.read_score(picture(workspace.scores_dir / "e.png"))
    assert [b["n"] for b in reading["bars"]] == [1, 2, 3, 4, 5]
    assert [b["beats"] for b in reading["bars"]] == [4, 4, 4, 3, 3]
    song, notes = score_song.build(reading)
    assert any("2 of 3 pages" in n for n in notes)
    assert any("time signature" in n for n in notes)


def test_a_bar_in_doubt_is_looked_at_again(workspace, ai):
    wrong = sheet()
    wrong["bars"][2]["notes"]["L"] = "F2:3"
    wrong["bars"].append(bar(4, "r:4"))
    wrong["bars"][2]["repeat_end"] = False
    right = json.loads(json.dumps(wrong["bars"][2]))
    right["notes"]["L"] = "F2:4"
    ai.answers = [wrong, wrong, {"bars": [right]}]
    stages = []
    reading = sv.read_score(picture(workspace.scores_dir / "b.png"),
                            lambda s, **_: stages.append(s))
    assert reading["bars"][2]["notes"]["L"] == "F2:4"
    assert reading["doubts"] == [] and "checking" in stages
    assert "Bar 3" in ai.asked[2][0] and "3 beats" in ai.asked[2][0]


def test_what_stays_in_doubt_is_reported(workspace, ai):
    wrong = sheet()
    wrong["bars"][1]["words"][1] = ["Lit-"]
    ai.answers = [wrong, wrong, {"bars": [wrong["bars"][1]]}]
    reading = sv.read_score(picture(workspace.scores_dir / "c.png"))
    assert len(ai.asked) == 2 + sv.REPAIR_ROUNDS
    _, notes = score_song.build(reading)
    assert any("bars" in n and "2" in n for n in notes)


def test_a_picture_without_music_makes_no_song(client, workspace, ai):
    ai.answers = [{"kind": "none", "reason": "a cat"}]
    picture(workspace.scores_dir / "cat.png")
    client.post("/api/assets/rescan")
    score = client.get("/api/assets/scores").json()[0]
    r = client.post(f"/api/scores/{score['id']}/import",
                    json={"create_project": True})
    assert r.status_code == 422 and "a cat" in r.text


def test_a_photo_becomes_a_song_in_the_studio(client, workspace, ai):
    ai.answers = [sheet()]
    picture(workspace.scores_dir / "sheet.png")
    client.post("/api/assets/rescan")
    score = client.get("/api/assets/scores").json()[0]
    r = client.post(f"/api/scores/{score['id']}/import",
                    json={"create_project": True, "title": "file name"})
    assert r.status_code == 200, r.text
    song = client.get(f"/api/projects/{r.json()['project_id']}").json()
    assert song["title"] == "Paper Boats"
    assert len(song["sections"][1]["chords"]) == 3
    assert client.get(f"/api/scores/{score['id']}/progress"
                      ).json() == {"stage": ""}


def test_words_of_a_pdf_that_were_skipped_are_noticed(workspace):
    printed = "Tin Roof Capo 2 Verse 1 Rain is falling on the old tin roof " \
              "Sunday morning C Am G7"
    assert sv.missing_words(chord_sheet(), printed) == ["sunday", "morning"]


def test_systems_are_found_on_a_page(workspace):
    from PIL import Image, ImageDraw
    page = Image.new("RGB", (1000, 900), "white")
    draw = ImageDraw.Draw(page)
    for top in (150, 250, 550, 650):                 # two pairs of staves
        for k in range(5):
            draw.line((60, top + 10 * k, 940, top + 10 * k), "black", 2)
    for top in (150, 550):
        draw.line((60, top, 60, top + 140), "black", 3)
    boxes = sv.find_systems(page)
    assert len(boxes) == 2
    assert boxes[0][0] < 150 and 290 < boxes[0][1] < 550


# --- who reads ---

def test_the_subscription_goes_before_a_paid_key(workspace, monkeypatch):
    from app.services.llm import chatgpt_login
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert sv.reader_name() == ("Google Gemini", "api")
    monkeypatch.setattr(chatgpt_login, "status", lambda: {"signed_in": True})
    assert sv.reader_name() == ("ChatGPT", "plan")


def test_a_failing_subscription_does_not_spend_the_key(workspace, monkeypatch):
    class Full:
        calls = 0

        def look(self, *_):
            Full.calls += 1
            raise llm.LlmProviderError("limit reached")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(sv, "_reader", Full)
    with pytest.raises(sv.ScoreVisionError, match="limit reached"):
        sv.read_score(picture(workspace.scores_dir / "d.png"))
    assert Full.calls == 2


# --- the agent knows the chords ---

def test_the_agent_can_set_and_move_the_chords(workspace):
    from app.models.operations import ChatOperation
    from app.services import operation_applier, operation_planner
    song = SongProject(title="t", key="C major")
    results = operation_applier.apply_operations(song, [
        ChatOperation(op_type="add_section", params={
            "name": "Verse", "length_bars": 4}),
        ChatOperation(op_type="set_chords", params={
            "section": "Verse", "chords": ["C", "Am7"]}),
        ChatOperation(op_type="generate_bassline", params={"section": "all"}),
        ChatOperation(op_type="set_chords", params={
            "section": "Verse", "chords": ["Q"]})])
    assert [r.applied for r in results] == [True, True, True, False]
    assert [(c.symbol, c.beat) for c in song.sections[0].chords] == [
        ("C", 0), ("Am7", 4), ("C", 8), ("Am7", 12)]
    low = [n.midi_note for n in song.tracks[0].clips[0].note_events]
    operation_applier.apply_operations(song, [
        ChatOperation(op_type="change_key", params={"key": "Eb major"})])
    assert [c.symbol for c in song.sections[0].chords][:2] == ["Eb", "Cm7"]
    assert [n.midi_note for n in song.tracks[0].clips[0].note_events] == [
        n + 3 for n in low]
    assert "set_chords" in operation_planner._ops_block()


@pytest.mark.parametrize("symbol,expected", [
    ("C", [0, 4, 7]), ("F#m7", [6, 9, 1, 4]), ("Dsus4", [2, 7, 9]),
    ("Adim", [9, 0, 3]), ("C7/G", [0, 4, 7, 10]), ("??", None)])
def test_chord_symbols(symbol, expected):
    assert chords.pitch_classes(symbol) == expected


def test_a_major_key_is_major():
    assert music_gen.parse_key("Ab major") == (8, False)
    assert music_gen.parse_key("F#m") == (6, True)
    assert music_gen.parse_key("D min") == (2, True)


def test_the_bar_of_a_score_only_goes_forward(client, workspace, monkeypatch):
    from app.api import routes_scores
    from app.services.score_import import ScoreImportResult
    now, seen = [0.0], []
    monkeypatch.setattr(routes_scores.time, "monotonic", lambda: now[0])
    asset = client.post("/api/scores/upload", files={
        "file": ("sheet.png", b"x", "image/png")}).json()

    def slow(a, tell, fresh=False):
        for stage, page, pages in (("reading", 1, 2), ("checking", 0, 0),
                                   ("reading", 2, 2), ("checking", 0, 0),
                                   ("checking", 0, 0), ("building", 0, 0)):
            tell(stage, page=page, pages=pages)
            for _ in range(3):
                p = client.get(f"/api/scores/{a.id}/progress").json()
                seen.append(p["value"])
                assert p["pages"] == 2
                now[0] += 40
        return ScoreImportResult(source_asset_id=a.id, format="vision")
    monkeypatch.setattr(routes_scores.score_import, "import_score", slow)
    client.post(f"/api/scores/{asset['id']}/import", json={})
    assert seen == sorted(seen) and len(set(seen)) > 12
    assert 0 < seen[0] < 0.05 and seen[-1] < 1
    assert client.get(f"/api/scores/{asset['id']}/progress").json() == {"stage": ""}


def test_two_scores_with_one_name_are_both_kept(client):
    made = [client.post("/api/scores/upload", files={
        "file": ("sheet.png", b"picture %d" % i, "image/png")}) for i in range(3)]
    assert [r.status_code for r in made] == [201] * 3
    assert len({r.json()["relative_path"] for r in made}) == 3

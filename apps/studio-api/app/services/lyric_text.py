"""Language-aware lyric text helpers.

EN/NL/FR/DE all use the Latin alphabet, so one vowel class covering the
accented vowels makes syllabification work across the studio's four
languages (karaoke timing and the notes of a melody).
"""
from __future__ import annotations

import re

VOWELS = "aeiouyàáâäæãåéèêëíìîïóòôöõœøúùûüýÿ"
_V = f"[{VOWELS}]"
_C = f"[^{VOWELS}]"

WORD_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿŒœ']+")
SYLLABLE_RE = re.compile(f"{_C}*{_V}+(?:{_C}+$)?", re.IGNORECASE)
# onset consonants, first vowel, coda consonants — for phoneme synthesis
SYLLABLE_PARTS_RE = re.compile(f"({_C}*)({_V}){_V}*({_C}*)$")

# accented → base vowel, for formant lookup (German ä sounds like e,
# œ/ö sit between o and e — o keeps them warm)
_BASE = str.maketrans({
    "à": "a", "á": "a", "â": "a", "ä": "e", "æ": "e", "ã": "a", "å": "o",
    "é": "e", "è": "e", "ê": "e", "ë": "e",
    "í": "i", "ì": "i", "î": "i", "ï": "i",
    "ó": "o", "ò": "o", "ô": "o", "ö": "o", "õ": "o", "ø": "o", "œ": "o",
    "ú": "u", "ù": "u", "û": "u", "ü": "u",
    "ý": "i", "ÿ": "i",
})


def base_vowel(ch: str) -> str:
    return ch.lower().translate(_BASE)


# Consonant groups that can START a syllable in EN/NL/FR/DE. Between two
# vowels, everything before the longest of these closes the syllable before.
_ONSETS = set("""
b c d f g h j k l m n p q r s t v w x y z ç ß
bl br ch chl chr cl cr dr dw fl fr gh gl gn gr kl kn kr kw ph pl pr
qu sc sch schl schm schn schr schw scr sh sk sl sm sn sp spl spr st str sw
th thr tr tw vl vr wh wr zw
""".split())
_LEAD_C = re.compile(f"^{_C}*", re.IGNORECASE)


def word_syllables(word: str) -> list[str]:
    """Split a word where a singer would: "zin-gen", "och-tend-licht".
    Splitting right after each vowel ("zi-ngen", "o-chte-ndlicht") put whole
    consonant clusters in front of a note, too fast to be understood."""
    groups = SYLLABLE_RE.findall(word) or [word]
    for i in range(1, len(groups)):
        lead = _LEAD_C.match(groups[i]).group()
        keep = next((k for k in range(len(lead))
                     if lead[k:].lower() in _ONSETS), len(lead))
        if len(lead) > 1 and keep == len(lead):
            keep = len(lead) - 1
        if 0 < keep < len(groups[i]):
            groups[i - 1] += groups[i][:keep]
            groups[i] = groups[i][keep:]
    return groups


def line_syllables(line: str) -> list[str]:
    out: list[str] = []
    for word in WORD_RE.findall(line):
        out.extend(word_syllables(word))
    return out


HELD = "_"       # a note that carries the syllable before it on


def spelled(text: str, syllables: list[str]) -> list[int] | None:
    """The first notes of a tune that together spell this line, as the number
    of the word each of them sings; None when they spell something else.

    Printed music divides words its own way ("ev-'ry"), and a syllable may run
    over several notes, so counting syllables is not enough there."""
    words = ["".join(WORD_RE.findall(w)).lower() for w in text.split()]
    words = [(i, w.replace("'", "")) for i, w in enumerate(words)
             if w.replace("'", "")]
    out: list[int] = []
    k, done = 0, ""
    for s in syllables:
        if s.strip() == HELD:
            if not out:
                return None
            out.append(out[-1])
            continue
        if k == len(words):
            break
        done += "".join(WORD_RE.findall(s)).lower().replace("'", "")
        if not done or not words[k][1].startswith(done):
            return None
        out.append(words[k][0])
        if done == words[k][1]:
            k, done = k + 1, ""
    return out if out and k == len(words) else None


def syllable_count(text: str) -> int:
    return max(1, len(line_syllables(text)))


# --- which syllables carry the weight ---------------------------------------
# Little words people do not stress when they speak; a melody that puts them on
# the beat sounds like a machine reading. Dutch "mij", "jij", "jou" are not in
# it: they are what you say instead of "me", "je" to stress them.
_WEAK: dict[str, set[str]] = {
    "nl": set("""de het een 't 'n en of om te in op aan uit van met voor door bij
        naar tot dat die dit is was ben zijn wordt je ik we ze hij
        me m'n mijn z'n haar ons er als dan maar want nog zo wat
        ook al geen zal kan""".split()),
    "en": set("""a an the and or but of to in on at for from with by as is was am
        are be been it its i you he she we they me my your his her our their
        that this if so than can will would could i'm you're we're it's i'll
        i've you've we've do does have has had not""".split()),
    "de": set("""der die das den dem des ein eine einen und oder aber in im an am
        auf aus von vom mit für zu zum zur bei bis ist war bin bist sind ich du
        er sie es wir ihr mich dich mir dir mein dein sein wenn als so dass wie
        nur noch auch""".split()),
    "fr": set("""le la les un une des du de et ou mais à au aux en dans sur par
        pour avec sans que qui ne je tu il elle on nous vous ils elles me te se
        ce cet cette mon ma mes ton ta tes son sa ses est es suis""".split()),
}
# first syllables that never carry the stress ("ver-ge-ten", "be-gin")
_WEAK_PREFIX = {"nl": ("be", "ge", "ver", "ont", "her", "er", "van"),
                "de": ("be", "ge", "ver", "er", "ent", "zer", "emp"),
                "en": ("a", "be", "re", "de", "for", "to", "un"), "fr": ()}
# everyday words in songs that are stressed late without such a prefix
_LATE = set("""alleen misschien opnieuw voorbij muziek gitaar natuurlijk elkaar
    waarom daarom hello goodbye myself yourself himself herself without perhaps
    guitar allein zusammen vielleicht zurück musik gitarre warum vorbei
    """.split())


def line_words(line: str) -> list[list[str]]:
    """The syllables of a line, word by word."""
    return [word_syllables(w) for w in WORD_RE.findall(line)]


def line_stresses(line: str, language: str) -> list[bool]:
    """Per syllable: does a speaker lean on it? A rule of thumb, good enough
    to keep "de" and "the" off the beat."""
    lang = language if language in _WEAK else "en"
    out: list[bool] = []
    for word in WORD_RE.findall(line):
        syl = word_syllables(word)
        marks = [False] * len(syl)
        if len(syl) == 1:
            marks[0] = word.lower() not in _WEAK[lang]
        elif word.lower() in _WEAK[lang]:
            pass
        elif lang == "fr":
            # the last full syllable; a silent e at the end does not count
            mute = syl[-1].lower().rstrip("s").endswith("e")
            marks[-2 if mute else -1] = True
        else:
            late = syl[0].lower() in _WEAK_PREFIX[lang] or word.lower() in _LATE
            first = 1 if late else 0
            for i in range(first, len(syl), 2):
                marks[i] = i == first or i < len(syl) - 1
        out.extend(marks)
    if out and not any(out):
        out[-1] = True
    return out


# --- language detection ----------------------------------------------------
# The singing voice needs the lyrics' LANGUAGE, not just its text: Dutch words
# sung with English sounds cannot be understood, and the old default of "en"
# did exactly that for every song whose language nobody set.
#
# A stopword vote over the four app languages is enough here: lyrics are
# ordinary prose and we only choose between en/nl/fr/de.
_STOPWORDS: dict[str, set[str]] = {
    "nl": {"de", "het", "een", "en", "van", "ik", "je", "niet", "dat", "is",
           "in", "we", "wij", "mijn", "jij", "zijn", "met", "voor", "maar",
           "wat", "als", "ben", "heb", "naar", "ook", "dan", "nog", "zo",
           "hier", "daar", "altijd", "nooit", "samen", "hart", "nacht",
           "licht", "tijd", "weer", "door", "over", "meer", "veel", "zonder"},
    "de": {"der", "die", "das", "und", "ich", "nicht", "ist", "du", "wir",
           "mein", "dein", "mit", "für", "aber", "was", "wenn", "bin",
           "habe", "auch", "dann", "noch", "hier", "immer", "nie", "herz",
           "nacht", "licht", "zeit", "wieder", "über", "mehr", "ohne",
           "sein", "ein", "eine", "sind", "auf"},
    "fr": {"le", "la", "les", "un", "une", "et", "je", "tu", "il", "elle",
           "nous", "vous", "ne", "pas", "est", "mon", "ton", "avec", "pour",
           "mais", "que", "qui", "quand", "suis", "dans", "sur", "aussi",
           "encore", "toujours", "jamais", "coeur", "cœur", "nuit",
           "lumière", "temps", "sans", "plus", "des", "du", "au"},
    "en": {"the", "and", "you", "your", "not", "is", "are", "was", "were",
           "my", "we", "with", "for", "but", "what", "when", "if", "have",
           "also", "then", "still", "here", "there", "always", "never",
           "together", "heart", "night", "light", "time", "again", "over",
           "more", "without", "this", "that", "will", "all", "just"},
}


# Sung filler carries no language signal ("la la la" is not French).
_VOCALISE = {"la", "na", "da", "oh", "ooh", "ah", "aah", "yeah", "hey", "mm",
             "mmm", "doo", "ba", "ooo", "woah", "whoa", "uh", "hm"}

# Words shared by several of the four languages ("de" is Dutch *and* French)
# are noise in the vote — keep only the discriminative ones.
_DISCRIMINATIVE: dict[str, set[str]] = {
    lang: {w for w in words
           if w not in _VOCALISE
           and sum(1 for other in _STOPWORDS.values() if w in other) == 1}
    for lang, words in _STOPWORDS.items()
}


def detect_language(text: str, default: str = "en") -> str:
    """Best guess of the lyrics' language among the app's four, by stopword
    vote. Returns `default` when the text gives no signal (too short, or
    only words shared across languages)."""
    words = [w.lower() for w in WORD_RE.findall(text or "")]
    if not words:
        return default
    scores = {lang: sum(1 for w in words if w in sw)
              for lang, sw in _DISCRIMINATIVE.items()}
    best = max(scores, key=lambda k: scores[k])
    if scores[best] == 0:
        return default
    # require a clear win: a tie means we genuinely don't know
    runner = max(v for k, v in scores.items() if k != best)
    return best if scores[best] > runner else default


def resolve_lyrics_language(project, default: str = "en") -> str:
    """The language the singing engines must synthesize in.

    Order: an explicitly stored lyrics language wins; otherwise detect it
    from the actual lyric text. NEVER silently assume English: Dutch words
    sung with English sounds cannot be understood.
    """
    stored = (getattr(getattr(project, "lyrics", None), "language", "") or "").lower()
    lines = getattr(getattr(project, "lyrics", None), "lines", []) or []
    text = " ".join(getattr(l, "text", "") for l in lines)
    if stored and stored != default:
        return stored            # user/LLM said so explicitly — trust it
    detected = detect_language(text, default=stored or default)
    return detected or default

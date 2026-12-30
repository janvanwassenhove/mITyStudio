"""Ways of singing. The words are the ones the model was trained with
(LAION's list of 35 singing styles), so they do something; free text hardly
does. "" is the neutral studio voice."""
from __future__ import annotations

# id: (the model's words, song styles it belongs to, vocal sound that suits it)
STYLES: dict[str, tuple[str, tuple[str, ...], str]] = {
    "pop": ("Modern studio pop ballad", ("pop", "indie"), "pop"),
    "ballad": ("Intimate acoustic singer-songwriter",
               ("ballad", "singer-songwriter", "acoustic", "slow"), "intimate"),
    "rock": ("Powerful arena hard rock vocal",
             ("rock", "grunge", "hard rock"), "rock"),
    "punk": ("Raw emotional emo punk vocal",
             ("punk", "emo", "hardcore", "ska-punk"), "punk"),
    "metal": ("Symphonic metal operatic soprano/baritone", ("metal",), "rock"),
    "rap": ("Spoken word hip-hop rap vocal",
            ("rap", "hip hop", "hip-hop", "hiphop", "trap", "boom bap"),
            "hiphop"),
    "rnb": ("Silky contemporary R&B falsetto/belt", ("r&b", "rnb"), "pop"),
    "soul": ("Deep expressive soul R&B vocal",
             ("soul", "motown", "neo soul"), "warm"),
    "gospel": ("Uplifting passionate gospel vocal", ("gospel",), "hall"),
    "jazz": ("Intimate smoky jazz swing vocal",
             ("jazz", "swing", "bebop", "big band"), "warm"),
    "blues": ("Gritty expressive delta blues vocal", ("blues",), "warm"),
    "country": ("Warm narrative country vocal",
                ("country", "bluegrass", "americana"), "warm"),
    "folk": ("Storytelling acoustic folk vocal", ("folk",), "intimate"),
    "reggae": ("Laid-back roots reggae vocal",
               ("reggae", "ska", "dub", "dancehall"), "warm"),
    "bossa": ("Breezy warm bossa nova vocal",
              ("bossa", "bossa nova", "samba"), "intimate"),
    "funk": ("Groovy energetic funk disco vocal", ("funk", "disco"), "pop"),
    "synthpop": ("Shimmering 80s synthpop vocal",
                 ("synthpop", "synthwave", "80s", "new wave", "retrowave"),
                 "hall"),
    "dance": ("Sleek crisp electropop vocal",
              ("dance", "house", "techno", "edm", "trance", "electro"), "pop"),
    "musical": ("Broadway musical theatre belting",
                ("musical", "broadway", "theatre"), "hall"),
    "opera": ("Operatic classical aria solo",
              ("opera", "classical", "aria"), "hall"),
    "lullaby": ("Tender gentle lullaby vocal",
                ("lullaby", "slaapliedje"), "intimate"),
    "chanson": ("Poetic French chanson vocal",
                ("chanson", "kleinkunst"), "intimate"),
    # everybody joins in: schlager, carnival, après-ski
    "singalong": ("Broadway musical theatre belting",
                  ("singalong", "sing-along", "meezing", "schlager",
                   "carnaval", "karneval", "polonaise", "feestlied",
                   "feestnummer", "apres ski", "après-ski", "après ski",
                   "nederlandstalig"), "pop"),
    # the Dutch tearjerker: a big voice with a sob in it
    "levenslied": ("Theatrical expressive cabaret vocal",
                   ("levenslied", "smartlap", "volkszanger",
                    "tranentrekker"), "hall"),
}

# sung at full strength unless the user asks for soft
SHOUTED = ("rock", "punk", "metal")
BELTED = ("singalong", "levenslied")
LOUD = SHOUTED + BELTED
# these say little about the way of singing: any other word in the style wins
_VAGUE = ("ballad", "slow", "acoustic", "singer-songwriter", "nederlandstalig")

_KEYWORDS = sorted(((k, sid) for sid, (_, keys, _s) in STYLES.items()
                    for k in keys), key=lambda x: -len(x[0]))


def is_loud(delivery: str, style: str) -> bool:
    """Whether a voice gives all it has: high in its range, with force."""
    return delivery == "powerful" or (delivery == "sing" and style in LOUD)


def tune_kind(delivery: str, style: str) -> str:
    """What such a voice needs from a melody: "belted" is one that a whole
    room can sing along with, "shouted" is hammered; "" is any other."""
    if not is_loud(delivery, style):
        return ""
    return "belted" if style in BELTED else "shouted"


def words_for(style: str) -> str:
    return STYLES[style][0] if style in STYLES else ""


def style_of(text: str) -> str:
    """The singing style that belongs to a song's style ("pop punk" is punk);
    "" when none does."""
    text = text.lower()
    found = [(k not in _VAGUE, text.rfind(k) + len(k), len(k), sid)
             for k, sid in _KEYWORDS if k in text]
    # "pop punk" is punk: the last word says what it is; "ballad" says little
    return max(found)[3] if found else ""

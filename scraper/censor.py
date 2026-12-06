#!/usr/bin/env python3
"""Mask profanity and slurs in everything this project publishes.

Riders pick their own tags and tracks are uploaded by whoever made them, so
crude names arrive from the server untouched. Every string written to
``data/`` and every page built from it goes through :func:`clean`, which keeps
the first letter of a flagged word and stars the rest.

Matching is deliberately fuzzy about the usual ways people dodge filters:

* case and accents are folded, and leetspeak is decoded (``sh1t``, ``b!tch``);
* separators are ignored (``f.u.c.k``) or read as wildcards (``f*ck``);
* plurals and suffixes are covered (``bitches``, ``fucking``, ``shitting``);
* compounds are covered at the end (``dumbass``, ``motherfucker``) and at the
  start (``fuckface``, ``shithead``, ``assclown``).

Words that merely contain a flagged substring are protected by an allow list,
so ``Grass Valley``, ``Classic``, ``Dickinson``, ``Peacock``, ``Scunthorpe``
and ``Assassin`` survive intact. Pure numbers (``455``) are never touched.
"""

from __future__ import annotations

import re
import unicodedata

MASK = "*"
WILD = "\x00"

# Symbols people use in place of letters.
_SYMBOL_LEET = {"@": "a", "$": "s", "!": "i", "|": "l", "¡": "i"}

# Cyrillic and Greek characters that render like Latin ones. Only used for
# matching, never for display, so a name written in those alphabets is safe.
_CONFUSABLES = {
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y",
    "х": "x", "і": "i", "ѕ": "s", "ј": "j", "һ": "h", "ԁ": "d",
    "ӏ": "l", "ү": "y", "α": "a", "ε": "e", "ι": "i", "κ": "k",
    "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
    "η": "n", "μ": "u",
}
# Digits only count as letters inside a word, so 455 stays a race number.
_DIGIT_LEET = {
    "0": "o", "1": "i", "2": "z", "3": "e", "4": "a",
    "5": "s", "6": "g", "7": "t", "8": "b", "9": "g",
}

# Characters that stand in for a letter the author chose not to type.
_WILDCARDS = frozenset("*?#._-~|+")

BASE_WORDS = (
    # english profanity
    "anal", "arse", "arsehole", "ass", "assclown", "asshat", "asshole",
    "asswipe", "bastard", "bellend", "bitch", "blowjob", "bollock",
    "bollocks", "bugger", "butthole", "buttplug", "buttsex", "cock", "crap",
    "cum", "cunt", "damn", "dammit", "damnit", "dick", "dildo", "douche",
    "douchebag", "fag", "fagot", "faggot", "fuck", "goddamn", "goddammit",
    "handjob", "horny", "jizz", "knobhead", "motherfuck", "naked", "nipple",
    "nude", "orgasm", "penis", "piss", "porn", "porno", "prick", "pussy",
    "rape", "rapist", "retard", "semen", "sex", "shit", "shitt", "slut",
    "sperm", "tit", "tits", "titty", "titties", "tosser", "twat", "vagina",
    "wank", "wanker", "whore", "boob", "boobs", "skank", "minge", "fart",
    "turd", "boner",
    # slurs
    "beaner", "chink", "coon", "dyke", "gook", "kike", "nigga", "nigger",
    "paki", "raghead", "spic", "towelhead", "tranny", "wetback",
    # common short spellings
    "fuk", "fukn", "fck", "fckn", "fvck", "phuck", "fuckn", "shite",
    "goddam", "cumdump",
)

# Words with no innocent host: found anywhere inside a tag they are masked, so
# xXx_Fuck_xXx, TeamFuckRacing and teamfuckracing all get caught. Shorter or
# ambiguous ones (ass, sex, anal, tit) are deliberately left out.
SUBSTRING_WORDS = (
    "fuck", "shit", "bitch", "cunt", "nigger", "nigga", "faggot", "fagot",
    "whore", "slut", "wanker", "retard", "twat", "pussy", "dick", "cock",
    "bastard", "cumdump", "fux", "phuck",
)

# Words that turn a flagged word into a compound. Only these may sit in front
# of one, so Karassy is a name and dumbass is not.
COMPOUND_PREFIXES = (
    "bad", "bat", "big", "bull", "chicken", "cluster", "dip", "dumb", "fat",
    "half", "hard", "horse", "jack", "kick", "lame", "mother", "pain",
    "poor", "smart", "sore", "sweet", "wise",
    # pronouns and adjectives, the usual way a tag is phrased
    "my", "your", "his", "her", "our", "their", "the", "you", "u",
    "stupid", "silly", "ugly", "little", "old", "huge", "giant", "tiny",
    "real", "total", "complete", "white", "black", "red", "blue", "nasty",
    "lazy", "mad", "angry", "sad", "happy", "mr", "dr",
)

# Endings a flagged word can take, and endings it can be followed by inside a
# compound ("fuck" + "face").
TAILS = (
    "s", "es", "ed", "er", "ers", "ing", "ings", "in", "y", "ies", "z", "zz",
    "ish", "ty", "hole", "holes", "head", "heads", "face", "wit", "wad",
    "tard", "tards", "stick", "stain", "bag", "bags", "nut", "nuts", "off",
    "up", "boy", "lord", "clown", "sucker", "shot", "hat", "wipe", "plug",
    "age", "ages",
    # a flagged word glued to a pronoun: fuckyou, fuckit, fuckall
    "you", "me", "u", "it", "us", "all", "them", "this", "that", "my",
)

# Words that trip a substring rule but are perfectly fine.
ALLOW = frozenset(
    {
        "analog", "analogue", "analogy", "analysis", "analytics", "assassin",
        "assassins", "assemble", "assembled", "assembly", "assert", "assess",
        "assessed", "assessment", "asset", "assets", "assign", "assigned",
        "assist", "assistant", "associate", "assume", "assure", "bass",
        "bassist", "brass", "brassy", "bypass", "bypassed", "canvass",
        "cassette", "class", "classes", "classic", "classics", "classified",
        "classy", "compass", "crass", "embarrass", "embarrassed",
        "embarrassing", "embassy", "embassies", "glass", "glasses", "glassy",
        "grass", "grasses", "grassy", "harass", "harassed", "harassment",
        "lass", "mass", "massive", "morass", "pass", "passage", "passing",
        "passion", "passive", "sass", "sassy", "surpass", "trespass",
        "cockatoo", "cockburn", "cocktail", "cocktails", "cucumber", "cumin",
        "cumming", "cummins", "cumulus", "dickens", "dickerson", "dickinson",
        "dickson", "document", "documents", "hancock", "peacock", "peacocks",
        "shuttlecock", "cocoon", "raccoon", "raccoons", "spice", "spicy",
        "titan", "titanium", "title", "titles", "tito", "essex",
        "middlesex", "penistone", "scunthorpe", "sussex", "therapist",
        "therapists", "therapy", "babcock", "adcock", "hitchcock", "simcock",
        "wilcock", "woodcock", "cockpit", "cockpits", "cocker", "cockers",
        "cockerel", "pussycat", "pussywillow", "retardant", "retardants",
        "retardation", "wessex", "alcock", "handcock", "mycock", "cockfield",
        "cockermouth", "fukushima", "fukuoka", "karassy",
    }
)

# Every form worth an exact comparison: a base word plus each allowed ending.
FORMS: set[str] = set()
for _word in BASE_WORDS:
    FORMS.add(_word)
    FORMS.update(_word + _tail for _tail in TAILS)
FORMS.difference_update(ALLOW)

FORMS_BY_LEN: dict[int, tuple[str, ...]] = {}
for _form in FORMS:
    FORMS_BY_LEN.setdefault(len(_form), ())
    FORMS_BY_LEN[len(_form)] += (_form,)

MAX_FORM = max(len(form) for form in FORMS)
TAIL_SET = frozenset(TAILS)

# "f u c k" / "f.u.c.k" spelled one letter at a time.
_LETTER_RUN = re.compile(r"(?<![\w*])(?:[A-Za-z][\s._*-]{1,3}){2,}[A-Za-z](?![\w*])")
# Words are split on whitespace and on markup punctuation, so a class name or
# an attribute never glues itself to the word after it.
_SPLIT = re.compile(r"([\s<>\"'=/]+)")


def _fold(text: str) -> str:
    """Lowercase and decode the symbol half of leetspeak."""
    out = []
    for char in unicodedata.normalize("NFKD", text.lower()):
        if unicodedata.combining(char):
            continue
        mapped = _CONFUSABLES.get(char, char)
        out.append(_SYMBOL_LEET.get(mapped, mapped))
    return "".join(out)


def _units(token: str, *, wild: bool) -> list[str]:
    """The letters of a token, with wildcards kept when asked for."""
    folded = _fold(token)
    has_letter = any(char.isalpha() for char in folded)
    units = []
    for char in folded:
        if char.isalpha():
            units.append(char)
        elif char.isdigit():
            # Only read digits as letters next to real ones, so 455 is a number.
            if has_letter:
                units.append(_DIGIT_LEET.get(char, WILD))
        elif wild and char in _WILDCARDS:
            units.append(WILD)
    return units


def _plain(token: str) -> str:
    return "".join(_units(token, wild=False))


def _alpha_only(token: str) -> str:
    """Letters with the digits thrown away, so 19Ass reads as ass."""
    return "".join(char for char in _fold(token) if char.isalpha())


def is_allowed(word: str) -> bool:
    """True when the allow list protects ``word`` as it was written.

    The optional model pass uses this too, so a verdict that points inside a
    protected name or brand is dropped instead of undoing the list.
    """
    return _plain(word) in ALLOW or _alpha_only(word) in ALLOW


def _is_bad(plain: str) -> bool:
    if len(plain) < 2 or plain in ALLOW:
        return False
    if plain in FORMS:
        return True

    limit = min(len(plain), MAX_FORM)
    # Compound that starts with a flagged word: fuckface, shithead, assclown.
    for size in range(2, limit + 1):
        if plain[:size] in FORMS and plain[size:] in TAIL_SET:
            return True
    # Compound that ends with one, but only behind a known prefix: dumbass,
    # bullshit, motherfucker. A bare "ends with" rule censors real names.
    for size in range(2, limit + 1):
        if plain[-size:] in FORMS and plain[:-size] in COMPOUND_PREFIXES:
            return True
    # Buried inside a tag: xXxFuckxXx, teamfuckracing.
    return any(word in plain for word in SUBSTRING_WORDS)


def _wildcard_hit(token: str) -> bool:
    if not any(char in _WILDCARDS for char in token):
        return False
    units = _units(token, wild=True)
    # Only let wildcards stand in for letters inside a word, and never re-mask
    # something that is already mostly stars, such as a tag masked earlier.
    if len(units) < 3 or units[0] == WILD or units[-1] == WILD:
        return False
    letters = sum(1 for unit in units if unit != WILD)
    if letters < 2 or len(units) - letters > letters:
        return False
    for form in FORMS_BY_LEN.get(len(units), ()):
        if all(unit == WILD or unit == letter for unit, letter in zip(units, form)):
            return True
    return False


def _mask(token: str) -> str:
    start = next((index for index, char in enumerate(token) if char.isalnum()), 0)
    count = len(_units(token, wild=False))
    return token[:start] + token[start] + MASK * max(count - 1, 0)


def _clean_token(token: str) -> str:
    if len(token) < 2:
        return token
    plain = _plain(token)
    if _is_bad(plain) or _is_bad(_alpha_only(token)) or _wildcard_hit(token):
        return _mask(token)
    return token


def _clean_letter_run(match: re.Match[str]) -> str:
    letters = re.sub(r"[^A-Za-z]", "", match.group())
    if _is_bad(letters.lower()):
        return letters[0] + MASK * (len(letters) - 1)
    return match.group()


def clean(text: str) -> str:
    """Return ``text`` with any flagged word masked."""
    if not text:
        return text
    text = _LETTER_RUN.sub(_clean_letter_run, text)
    return "".join(
        part if part.isspace() else _clean_token(part) for part in _SPLIT.split(text)
    )


def deep(value):
    """Apply :func:`clean` to every string inside a JSON-shaped value."""
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, list):
        return [deep(item) for item in value]
    if isinstance(value, dict):
        return {key: deep(item) for key, item in value.items()}
    return value

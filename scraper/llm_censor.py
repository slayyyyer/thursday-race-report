#!/usr/bin/env python3
"""Optional LLM second opinion for the profanity filter.

``censor.py`` is a fixed list of words: fast, offline and identical on every
run, but blind to anything nobody wrote down. This module asks a language
model about the strings a player typed — rider and team tags, bike names,
track names — and masks what it flags on top of the word list.

Safety rules, in order of importance:

1. The rule-based censor still runs, after this pass. A verdict can only add
   a mask; it can never remove one.
2. Only the *decision* is used. The model returns the characters it wants
   hidden; each returned string must be copied verbatim from the tag, and the
   masking is done locally. Model output never becomes page text, so a rider
   tag that tries to instruct the model can at worst hide too much.
3. Verdicts are cached in ``scraper/censor_memo.json``, keyed by the SHA-256
   of the tag and storing character offsets rather than the offending words,
   so the repository stays clean, a second run makes no requests, and the
   JSON written for a week is byte-identical to the first time.
4. Off unless an API key is configured, and never fatal: a missing key, a
   timeout, bad JSON or nonsense spans are logged and the rule list alone
   decides what is published.
5. A word the rule list's allow list protects is never masked by a verdict, so
   a model that points at "ass" inside "Karassy" cannot undo it.

Configuration, all optional:

    LLM_API_KEY          any OpenAI-compatible key (OPENAI_API_KEY also works,
                         and the older CENSOR_LLM_API_KEY name still does)
    LLM_BASE_URL         default https://api.openai.com/v1
    LLM_MODEL            default gpt-4o-mini
    CENSOR_LLM_MODEL     a model just for this pass, if you want one
    CENSOR_LLM=0         turn the pass off even when a key is set
    CENSOR_MEMO          cache path, default scraper/censor_memo.json

Usage:
    python scraper/llm_censor.py --stats
    python scraper/llm_censor.py --explain "some rider tag"
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

import censor
import llm

DEFAULT_MEMO = Path(__file__).resolve().with_name("censor_memo.json")

# Fields a player writes. Numbers, uids and labels never need an opinion, and
# leaving them out keeps the cache small and the requests cheap.
NAME_KEYS = frozenset({"name", "track", "track_dir", "bike"})

MAX_ITEMS = 120      # strings per request
MAX_CHARS = 2000     # sanity limit only; real tags are under 50 characters
MAX_NEEDLE = 64      # never hide more than this from a single verdict
TIMEOUT = 45         # seconds per request
ATTEMPTS = 2         # one retry on a transient failure
OFF_VALUES = frozenset({"0", "off", "false", "no"})

SYSTEM_PROMPT = """You are the profanity filter for a public, family-friendly
motocross results site. You receive JSON shaped like
{"items": [{"id": 0, "text": "..."}]}. Each text is a rider tag, team name,
bike name or track name typed by a player, and some try to get a rude word
past filters.

Answer with JSON only, no prose, one entry per id:

{"items": [{"id": 0, "mask": ["exact characters to hide"]}]}

Rules:
- Copy each "mask" entry character for character out of that item's text, as
  short as possible: the offending word only, not the whole tag.
- Use an empty list for a text that is fine.
- Flag real profanity, sexual content, slurs and targeted harassment,
  including spaced out, misspelled or symbol-substituted spellings.
- Never flag ordinary names, surnames, places, brands, bike models or racing
  words, even when they contain a rude substring: Dickinson, Grass Valley,
  Assassin, Karassy and Porsche are all fine.
- Never invent characters. If the exact text is not there, return [].
"""

_settings: object = False  # False = not read yet, None = no key configured
_announced = False

_Retry = llm.Retry


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

def settings() -> tuple[str, str, str] | None:
    """Return ``(key, base_url, model)`` or None when no key is configured."""
    global _settings
    if _settings is not False:
        return _settings  # type: ignore[return-value]
    _settings = llm.settings(
        ("LLM_API_KEY", "CENSOR_LLM_API_KEY", "OPENAI_API_KEY"),
        ("LLM_BASE_URL", "CENSOR_LLM_BASE_URL", "OPENAI_BASE_URL"),
        ("CENSOR_LLM_MODEL", "LLM_MODEL"),
    )
    return _settings


def _switched_off() -> bool:
    return (os.environ.get("CENSOR_LLM") or "").strip().lower() in OFF_VALUES


def enabled() -> bool:
    return not _switched_off() and settings() is not None


def memo_path() -> Path:
    override = (os.environ.get("CENSOR_MEMO") or "").strip()
    return Path(override) if override else DEFAULT_MEMO


# --------------------------------------------------------------------------- #
# Masking
# --------------------------------------------------------------------------- #

def _merge(spans) -> list[tuple[int, int]]:
    merged: list[tuple[int, int]] = []
    for start, end in sorted((int(start), int(end)) for start, end in spans if end > start):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _hide(segment: str) -> str:
    """Keep the first letter of every word in ``segment``, star the rest."""
    out: list[str] = []
    index = 0
    while index < len(segment):
        if segment[index].isalnum():
            stop = index
            while stop < len(segment) and segment[stop].isalnum():
                stop += 1
            word = segment[index:stop]
            out.append(word[0] + censor.MASK * (len(word) - 1))
            index = stop
        else:
            out.append(segment[index])
            index += 1
    return "".join(out)


# Characters the rule list already reads as letters, so Cl@ssic is one word.
_WORD_EXTRA = frozenset(censor._SYMBOL_LEET)


def _word_char(char: str) -> bool:
    return char.isalnum() or char in _WORD_EXTRA


def _protect(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Trim whole allowed words out of a range.

    A verdict can point inside ``pussycat`` or ``Karassy``; those words are on
    the allow list, so they stay intact even when a model asks for them. The
    word boundaries follow the rule list's own spelling, so ``Cl@ssic`` is
    protected just like ``Classic``.
    """
    pieces: list[tuple[int, int]] = []
    cursor = start
    while cursor < end:
        if not _word_char(text[cursor]):
            cursor += 1
            continue
        word_start = cursor
        while word_start > 0 and _word_char(text[word_start - 1]):
            word_start -= 1
        word_end = cursor
        while word_end < len(text) and _word_char(text[word_end]):
            word_end += 1
        if not censor.is_allowed(text[word_start:word_end]):
            pieces.append((cursor, min(word_end, end)))
        cursor = word_end
    return pieces


def mask_spans(text: str, spans) -> str:
    """Mask the given character ranges of ``text``. Idempotent."""
    if not text:
        return text
    pieces: list[tuple[int, int]] = []
    for start, end in _merge(spans):
        start, end = max(0, start), min(len(text), end)
        if start < end:
            pieces.extend(_protect(text, start, end))
    pieces = _merge(pieces)
    if not pieces:
        return text
    out: list[str] = []
    cursor = 0
    for start, end in pieces:
        out.append(text[cursor:start])
        out.append(_hide(text[start:end]))
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


# --------------------------------------------------------------------------- #
# Turning an answer into offsets
# --------------------------------------------------------------------------- #

def _fold_map(text: str) -> tuple[str, list[int]]:
    """Fold text for matching, with a map back to the original offsets.

    ``censor._fold`` handles case, accents, symbols and Cyrillic or Greek
    lookalikes. It can turn one character into two (``İ``) or into none (a
    stray combining mark), so this returns the folded string plus, for each
    of its characters, the index in ``text`` it came from.
    """
    chars: list[str] = []
    origins: list[int] = []
    for index, char in enumerate(text):
        for piece in censor._fold(char):
            chars.append(piece)
            origins.append(index)
    return "".join(chars), origins


def _folded(text: str) -> str:
    return _fold_map(text)[0]


def locate(text: str, needles) -> list[tuple[int, int]]:
    """Character ranges of ``needles`` that really occur in ``text``.

    Anything the model made up or aimed at a whole long tag is dropped, so a
    bad answer can only ever hide too little. Every occurrence is returned:
    a tag that repeats the word does not get to leak the second one.
    """
    spans: list[tuple[int, int]] = []
    if not isinstance(needles, list):
        return spans
    folded: tuple[str, list[int]] | None = None
    for needle in needles:
        if not isinstance(needle, str):
            continue
        needle = needle.strip()
        if not 2 <= len(needle) <= MAX_NEEDLE:
            continue
        if sum(char.isalnum() for char in needle) < 2:
            continue
        # One verdict may hide at most half of a long tag. That stops the
        # model blanking out a full team name while still letting a short tag
        # that is nothing but a slur disappear.
        if len(text) > 24 and len(needle) * 2 > len(text):
            continue
        # Literal hits first, then the folded form, so accents, lookalike
        # alphabets and symbol spellings still line up. Every occurrence is
        # returned: a repeated word does not get to leak the ones after it.
        index = text.find(needle)
        while index >= 0:
            spans.append((index, index + len(needle)))
            index = text.find(needle, index + len(needle))
        if folded is None:
            folded = _fold_map(text)
        target = _folded(needle)
        position = folded[0].find(target) if target else -1
        while position >= 0:
            start = folded[1][position]
            stop = folded[1][position + len(target) - 1] + 1
            spans.append((start, stop))
            position = folded[0].find(target, position + len(target))
    return _merge(spans)


def _as_spans(value, length: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    if not isinstance(value, list):
        return spans
    for span in value:
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            continue
        start, end = span
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        if isinstance(start, bool) or isinstance(end, bool):
            continue
        # Every span this module writes comes from locate(), so it is already
        # in range. Anything else is a damaged cache: drop it rather than
        # clamp it, so a corrupt entry cannot blank out a whole tag.
        if 0 <= start < end <= length:
            spans.append((start, end))
    return _merge(spans)


# --------------------------------------------------------------------------- #
# Cache
# --------------------------------------------------------------------------- #

def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _load(path: Path) -> dict:
    empty = {"version": 1, "entries": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict) or not isinstance(data.get("entries"), dict):
        return empty
    return {"version": 1, "entries": data["entries"]}


def _save(path: Path, memo: dict) -> bool:
    text = json.dumps(memo, indent=2, sort_keys=True) + "\n"
    try:
        if path.read_text(encoding="utf-8") == text:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return True


def _stored(entries: dict, text: str) -> list[tuple[int, int]] | None:
    entry = entries.get(_key(text))
    if not isinstance(entry, dict):
        return None
    return _as_spans(entry.get("spans"), len(text))


# --------------------------------------------------------------------------- #
# Talking to the model
# --------------------------------------------------------------------------- #

def _post(url: str, payload: dict, key: str) -> dict:
    return llm.post(url, payload, key, timeout=TIMEOUT)


def _json_body(content: str):
    text = content.strip()
    if text.startswith("```"):
        parts = text.split("```")
        text = parts[1] if len(parts) > 1 else text
        text = text[4:].strip() if text.lower().startswith("json") else text.strip()
    try:
        return json.loads(text)
    except ValueError:
        for opening, closing in (("{", "}"), ("[", "]")):
            start, end = text.find(opening), text.rfind(closing)
            if start >= 0 and end > start:
                try:
                    return json.loads(text[start:end + 1])
                except ValueError:
                    continue
        raise ValueError("no JSON in the answer") from None


def _verdicts(body: dict, count: int) -> dict[int, list]:
    try:
        choice = body["choices"][0]
        content = (choice.get("message") or {}).get("content") or choice.get("text") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise ValueError("the answer had no completion") from None

    data = _json_body(content)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise ValueError("the answer was not a list of verdicts")

    answers: dict[int, list] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        index = item.get("id")
        if not isinstance(index, int) or isinstance(index, bool):
            continue
        if not 0 <= index < count:
            continue
        value = item.get("mask")
        # No usable verdict, so leave the id out and it is asked again next
        # time. Caching a missing answer as "clean" would make one sloppy
        # reply permanent.
        if not isinstance(value, list):
            continue
        if not all(isinstance(needle, str) for needle in value):
            continue
        answers[index] = value
    return answers


def review(texts: list[str], cfg: tuple[str, str, str] | None = None) -> dict[str, list[tuple[int, int]]]:
    """Ask the model about ``texts`` and return ``{text: spans}``."""
    cfg = cfg or settings()
    if cfg is None:
        return {}
    key, base, model = cfg
    url = f"{base}/chat/completions"
    verdicts: dict[str, list[tuple[int, int]]] = {}

    for start in range(0, len(texts), MAX_ITEMS):
        chunk = texts[start:start + MAX_ITEMS]
        payload = {
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {"items": [{"id": i, "text": t} for i, t in enumerate(chunk)]},
                        ensure_ascii=False,
                    ),
                },
            ],
        }

        answers = None
        problem = "no attempt"
        for attempt in range(ATTEMPTS):
            try:
                answers = _verdicts(_post(url, payload, key), len(chunk))
                break
            except _Retry as exc:
                problem = str(exc)
                if attempt + 1 < ATTEMPTS:
                    time.sleep(2 * (attempt + 1))
            except Exception as exc:  # noqa: BLE001 - a bad answer is not fatal
                problem = f"{type(exc).__name__}: {exc}"
                break

        if answers is None:
            print(
                f"::warning::LLM censor could not answer ({problem}); "
                "publishing with the rule list only.",
                file=sys.stderr,
            )
            break
        for index, needles in answers.items():
            verdicts[chunk[index]] = locate(chunk[index], needles)

    return verdicts


# --------------------------------------------------------------------------- #
# Applying it to an event
# --------------------------------------------------------------------------- #

def clean(text: str) -> str:
    """Mask ``text`` from the cache alone. Never calls the model."""
    if not text:
        return text
    spans = _stored(_load(memo_path())["entries"], text)
    return mask_spans(text, spans) if spans else text


def _collect(value, out: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in NAME_KEYS and isinstance(item, str):
                out.append(item)
            else:
                _collect(item, out)
    elif isinstance(value, list):
        for item in value:
            _collect(item, out)


def _rewrite(value, verdicts: dict[str, list[tuple[int, int]]]):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in NAME_KEYS and isinstance(item, str):
                out[key] = mask_spans(item, verdicts.get(item, ()))
            else:
                out[key] = _rewrite(item, verdicts)
        return out
    if isinstance(value, list):
        return [_rewrite(item, verdicts) for item in value]
    return value


def apply(event: dict, *, remember: bool = True, ask: bool = True) -> dict:
    """Return ``event`` with anything the model flags masked.

    Does nothing when no key is configured. ``remember=False`` still masks but
    leaves the cache alone, and ``ask=False`` also skips the request, so a dry
    run neither writes nor sends rider tags to a provider.
    """
    global _announced
    if not enabled():
        if not _announced:
            _announced = True
            reason = (
                "CENSOR_LLM is set to off"
                if _switched_off()
                else "set CENSOR_LLM_API_KEY to enable"
            )
            print(f"llm censor: off ({reason})", file=sys.stderr)
        return event

    cfg = settings()
    found: list[str] = []
    _collect(event, found)
    texts = sorted({text for text in found if 0 < len(text) <= MAX_CHARS})
    if not texts:
        return event

    path = memo_path()
    memo = _load(path)
    entries = memo["entries"]

    verdicts: dict[str, list[tuple[int, int]]] = {}
    missing: list[str] = []
    for text in texts:
        spans = _stored(entries, text)
        if spans is None:
            missing.append(text)
        else:
            verdicts[text] = spans

    if missing and not ask:
        print(
            f"llm censor: not asking the model, {len(missing)} new string(s) "
            "await a real run",
            file=sys.stderr,
        )
    elif missing:
        fresh = review(missing, cfg)
        if fresh:
            for text, spans in fresh.items():
                entries[_key(text)] = {"spans": [[start, end] for start, end in spans]}
                verdicts[text] = spans
            if remember:
                try:
                    if _save(path, memo):
                        print(f"llm censor: cached verdicts in {path}", file=sys.stderr)
                except OSError as exc:
                    print(
                        f"::warning::Could not write the censor cache {path} ({exc}); "
                        "the masks still apply, but they are not remembered.",
                        file=sys.stderr,
                    )
            hidden = sum(1 for spans in fresh.values() if spans)
            print(
                f"llm censor: reviewed {len(fresh)} new string(s), "
                f"hid {hidden} ({cfg[2]})",
                file=sys.stderr,
            )

    return _rewrite(event, verdicts)


# --------------------------------------------------------------------------- #
# Command line
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--stats", action="store_true", help="show the cache and the settings")
    parser.add_argument("--explain", metavar="TEXT", help="ask the model about one string")
    parser.add_argument(
        "--forget",
        metavar="TEXT",
        help="drop the cached verdict for TEXT so the next scrape asks again",
    )
    args = parser.parse_args(argv)

    if args.forget is not None:
        path = memo_path()
        memo = _load(path)
        if memo["entries"].pop(_key(args.forget), None) is None:
            print("No cached verdict for that text.", file=sys.stderr)
            return 1
        _save(path, memo)
        print(f"Forgot the cached verdict for {args.forget!r}.")
        return 0

    if args.explain is not None:
        cfg = settings()
        if cfg is None:
            print("No CENSOR_LLM_API_KEY (or OPENAI_API_KEY) is set.", file=sys.stderr)
            return 1
        spans = review([args.explain], cfg).get(args.explain, [])
        print(f"{args.explain!r} -> {mask_spans(args.explain, spans)!r}")
        return 0

    path = memo_path()
    memo = _load(path)
    cfg = settings()
    print(f"memo:  {path} ({len(memo['entries'])} reviewed string(s))")
    print(f"key:   {'configured' if cfg else 'missing, so the pass is off'}")
    if cfg:
        print(f"model: {cfg[2]} at {cfg[1]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

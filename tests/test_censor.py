"""Checks for scraper/llm_censor.py and its interaction with scraper/censor.py.

Run from anywhere with ``py -3 tests/test_censor.py``; exits non-zero when a
check fails. The last section scrapes one archived race from the live server
and is skipped when the host is unreachable or LIVE_SCRAPE=0.
"""

import json
import os
import sys
import tempfile
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import censor  # noqa: E402
import llm_censor  # noqa: E402

REAL_POST = llm_censor._post

PASS = 0
FAIL = []
CALLS = []
ENV_NAMES = (
    "CENSOR_LLM_API_KEY", "OPENAI_API_KEY", "CENSOR_LLM_BASE_URL",
    "OPENAI_BASE_URL", "CENSOR_LLM_MODEL", "CENSOR_LLM", "CENSOR_MEMO",
    "LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL",
)


def check(name, condition, detail=""):
    global PASS
    if condition:
        PASS += 1
    else:
        FAIL.append(f"{name} :: {detail}")


def configure(key=None, base=None, model=None):
    for name in ENV_NAMES:
        os.environ.pop(name, None)
    if key:
        os.environ["CENSOR_LLM_API_KEY"] = key
    if base:
        os.environ["CENSOR_LLM_BASE_URL"] = base
    if model:
        os.environ["CENSOR_LLM_MODEL"] = model
    llm_censor._settings = False
    llm_censor._announced = False


def fresh_memo():
    fd, path = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    os.unlink(path)
    os.environ["CENSOR_MEMO"] = path
    return path


def stub(mapping):
    def fake(url, payload, key):
        CALLS.append(payload)
        items = json.loads(payload["messages"][1]["content"])["items"]
        out = []
        for item in items:
            hits = mapping(item["text"])
            if hits is None:
                out.append({"id": item["id"]})
            else:
                out.append({"id": item["id"], "mask": hits})
        return {"choices": [{"message": {"content": json.dumps({"items": out})}}]}
    llm_censor._post = fake


def names_event(*names):
    return {
        "slug": "2026-12-03",
        "track": "StarryPinesMx",
        "track_dir": "StarryPinesMx",
        "riders": len(names),
        "motos": [{
            "label": "Moto 1", "entry": len(names), "laps": 5,
            "results": [
                {"pos": i + 1, "uid": str(20000 + i), "number": str(i + 1),
                 "name": name,
                 "bike": "fc450(2018)" if i % 2 == 0 else "yz250f(2021)"}
                for i, name in enumerate(names)
            ],
        }],
        "overall": [],
        "fun_race": None,
    }


# 1. No key: complete no-op.
configure()
path = fresh_memo()
raw = names_event("Tallons tight little pussy", "Noah Karassy")
check("no key leaves the event alone", llm_censor.apply(raw) == raw)
check("no key writes no cache", not os.path.exists(path))

# 2. A key and an answer: masks applied, only name-ish fields touched.
configure("test-key")
path = fresh_memo()
CALLS.clear()
stub(lambda text: ["pussy"] if "pussy" in text.lower() else [])
event = names_event("Tallons tight little pussy", "Noah Karassy")
out = llm_censor.apply(event)
rows = out["motos"][0]["results"]
check("model mask applied", rows[0]["name"] == "Tallons tight little p****", rows[0]["name"])
check("clean name untouched", rows[1]["name"] == "Noah Karassy", rows[1]["name"])
check("uid untouched", rows[0]["uid"] == "20000", rows[0]["uid"])
check("number untouched", rows[0]["number"] == "1", rows[0]["number"])
check("one request", len(CALLS) == 1, len(CALLS))
sent = json.loads(CALLS[0]["messages"][1]["content"])["items"]
check("duplicate strings deduped", [item["text"] for item in sent].count("StarryPinesMx") == 1, sent)
check("five unique strings sent", len(sent) == 5, len(sent))

memo_text = open(path, encoding="utf-8").read()
memo = json.loads(memo_text)
check("cache is clean of words", "pussy" not in memo_text and "tallons" not in memo_text.lower(), memo_text[:160])
check("cache has every answer", len(memo["entries"]) == 5, len(memo["entries"]))
check("cache stores spans", all("spans" in entry for entry in memo["entries"].values()))

# 3. Second run: no request, identical result.
CALLS.clear()
llm_censor._post = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network used"))
again = llm_censor.apply(names_event("Tallons tight little pussy", "Noah Karassy"))
check("rerun is identical", again == out)
check("rerun makes no request", len(CALLS) == 0)

# 4. Dry run masks but does not remember.
path = fresh_memo()
stub(lambda text: ["pussy"] if "pussy" in text.lower() else [])
dry = llm_censor.apply(names_event("Tallons tight little pussy"), remember=False)
check("dry run still masks", dry["motos"][0]["results"][0]["name"].endswith("p****"), dry["motos"][0]["results"][0]["name"])
check("dry run writes no cache", not os.path.exists(path))

# 5. Answers that are not in the text are dropped.
path = fresh_memo()
stub(lambda text: ["fuck"] if "Tallons" in text else [])
invented = llm_censor.apply(names_event("Tallons tight little pussy"))
check("invented needle dropped", "pussy" in invented["motos"][0]["results"][0]["name"])

# 6. A whole long tag cannot be blanked out; a whole short one can.
path = fresh_memo()
long_tag = "Super Duper Long Team Name Racing"
short_tag = "fuck"
stub(lambda text: [text])
whole = llm_censor.apply(names_event(long_tag, short_tag))
check("long tag not blanked", whole["motos"][0]["results"][0]["name"] == long_tag, whole["motos"][0]["results"][0]["name"])
check("short tag blanked", whole["motos"][0]["results"][1]["name"] == "f***", whole["motos"][0]["results"][1]["name"])

long_text = "A" * 30 + " fuck " + "B" * 10
check("over half of a long tag rejected", llm_censor.locate(long_text, [long_text[5:35]]) == [], llm_censor.locate(long_text, [long_text[5:35]]))
check("small slice of a long tag accepted", llm_censor.locate(long_text, ["fuck"]) == [(31, 35)], llm_censor.locate(long_text, ["fuck"]))

# 7. Case-insensitive fallback.
path = fresh_memo()
stub(lambda text: ["pussy"] if text == "PuSsY" else [])
mixed = llm_censor.apply(names_event("PuSsY"))
check("mixed case masked", mixed["motos"][0]["results"][0]["name"] == "P****", mixed["motos"][0]["results"][0]["name"])

# 8. Overlapping answers merge into one mask.
check("overlap merged", llm_censor.mask_spans("fuckyou man", [(0, 4), (0, 7)]) == "f****** man",
      llm_censor.mask_spans("fuckyou man", [(0, 4), (0, 7)]))
check("masking is idempotent",
      llm_censor.mask_spans(llm_censor.mask_spans("fuckyou man", [(0, 7)]), [(0, 7)]) == "f****** man")

# 8b. Every occurrence, not just the first.
check("every occurrence located", llm_censor.locate("fuck you fuck", ["fuck"]) == [(0, 4), (9, 13)], llm_censor.locate("fuck you fuck", ["fuck"]))
check("every occurrence masked",
      llm_censor.mask_spans("fuck you fuck", llm_censor.locate("fuck you fuck", ["fuck"])) == "f*** you f***",
      llm_censor.mask_spans("fuck you fuck", llm_censor.locate("fuck you fuck", ["fuck"])))

# 8c. The allow list wins over a verdict.
check("allow list beats a verdict (Karassy)",
      llm_censor.mask_spans("Noah Karassy", llm_censor.locate("Noah Karassy", ["ass"])) == "Noah Karassy",
      llm_censor.mask_spans("Noah Karassy", llm_censor.locate("Noah Karassy", ["ass"])))
check("allow list beats a verdict (pussycat)", llm_censor.mask_spans("pussycat", [(0, 5)]) == "pussycat",
      llm_censor.mask_spans("pussycat", [(0, 5)]))
check("allow list beats a verdict (cocktail)", llm_censor.mask_spans("cocktail", [(0, 4)]) == "cocktail",
      llm_censor.mask_spans("cocktail", [(0, 4)]))
check("mid-word still masked (fuckface)", llm_censor.mask_spans("fuckface", [(0, 4)]) == "f***face",
      llm_censor.mask_spans("fuckface", [(0, 4)]))
check("standalone word still masked", llm_censor.mask_spans("you ass", [(4, 7)]) == "you a**",
      llm_censor.mask_spans("you ass", [(4, 7)]))

# 8c2. Folded matching: dotted capital I and Cyrillic lookalikes.
check("dotted capital I", llm_censor.locate("\u0130FUCK", ["fuck"]) == [(1, 5)], llm_censor.locate("\u0130FUCK", ["fuck"]))
cyrillic = "fu\u0441k"  # Cyrillic es in place of c
check("cyrillic lookalike", llm_censor.locate(cyrillic, ["fuck"]) == [(0, 4)], llm_censor.locate(cyrillic, ["fuck"]))
check("cyrillic masked", llm_censor.mask_spans(cyrillic, [(0, 4)]) == "f***", llm_censor.mask_spans(cyrillic, [(0, 4)]))
check("allow list folded (KARASSY)", llm_censor.mask_spans("KARASSY", [(4, 7)]) == "KARASSY",
      llm_censor.mask_spans("KARASSY", [(4, 7)]))

# 8d. A dry run neither asks nor writes.
fresh_memo()
asked = []
llm_censor._post = lambda *a, **k: asked.append(1) or {}
quiet = llm_censor.apply(names_event("Tallons tight little pussy"), remember=False, ask=False)
check("ask=False makes no request", asked == [], asked)
check("ask=False masks nothing new", "pussy" in quiet["motos"][0]["results"][0]["name"])
check("ask=False writes no cache", not os.path.exists(os.environ["CENSOR_MEMO"]))

# 8e. A cache that cannot be written is a warning, not a crash.
configure("test-key")
stub(lambda text: ["pussy"] if "pussy" in text.lower() else [])
os.environ["CENSOR_MEMO"] = tempfile.mkdtemp(prefix="memo-dir-")
unwritable = llm_censor.apply(names_event("Tallons tight little pussy"))
check("cache write failure is not fatal", unwritable["motos"][0]["results"][0]["name"].endswith("p****"),
      unwritable["motos"][0]["results"][0]["name"])

# 9. Lenient parsing.
check("fenced json", llm_censor._json_body('```json\n{"items": []}\n```') == {"items": []})
check("bare list", llm_censor._json_body('[{"id": 0}]') == [{"id": 0}])
check("prose wrapped", llm_censor._json_body('Sure: {"items": [{"id": 0, "mask": []}]} done')["items"][0]["id"] == 0)

# 10. A dead endpoint hides nothing and caches nothing.
path = fresh_memo()


def dead(*args, **kwargs):
    raise llm_censor._Retry("HTTP 500")


llm_censor._post = dead
failed = llm_censor.apply(names_event("Tallons tight little pussy"))
check("failure leaves the text", "pussy" in failed["motos"][0]["results"][0]["name"])
cached_after_failure = json.load(open(path, encoding="utf-8"))["entries"] if os.path.exists(path) else {}
check("failure caches nothing", not cached_after_failure, cached_after_failure)

# 11. Bad cached spans cannot break anything.
path = fresh_memo()
key = llm_censor._key("Tallons tight little pussy")
bad = {"version": 1, "entries": {key: {"spans": [[0, "x"], [5], [-5, 999], [True, 4], [3, 3]]}}}
open(path, "w", encoding="utf-8").write(json.dumps(bad))
check("bad spans ignored", llm_censor.clean("Tallons tight little pussy") == "Tallons tight little pussy",
      llm_censor.clean("Tallons tight little pussy"))
bad["entries"][key]["spans"] = [[21, 26]]
open(path, "w", encoding="utf-8").write(json.dumps(bad))
check("good spans applied from cache", llm_censor.clean("Tallons tight little pussy") == "Tallons tight little p****",
      llm_censor.clean("Tallons tight little pussy"))

# 12. A padded tag is still reviewed; only an absurd one is skipped.
path = fresh_memo()
CALLS.clear()
stub(lambda text: [])
long_name = "A" * 200 + " pussy"
llm_censor.apply(names_event(long_name))
sent_texts = [item["text"] for item in json.loads(CALLS[0]["messages"][1]["content"])["items"]]
check("200-char tag is reviewed", long_name in sent_texts, "not sent")

path = fresh_memo()
CALLS.clear()
stub(lambda text: [])
huge = "A" * 2100
llm_censor.apply(names_event(huge))
sent_texts = [item["text"] for item in json.loads(CALLS[0]["messages"][1]["content"])["items"]]
check("2100-char tag is skipped", huge not in sent_texts, "sent")

# 12b. Repeats cannot outrun the mask.
spam = "fuck " * 20
spam_spans = llm_censor.locate(spam, ["fuck"])
check("all 20 repeats located", len(spam_spans) == 20, len(spam_spans))
check("all 20 repeats masked", "fuck" not in llm_censor.mask_spans(spam, spam_spans).lower(),
      llm_censor.mask_spans(spam, spam_spans))

# 12c. A sloppy answer is not cached as "clean".
path = fresh_memo()
stub(lambda text: None)
llm_censor.apply(names_event("Tallons tight little pussy"))
cached = json.load(open(path, encoding="utf-8"))["entries"] if os.path.exists(path) else {}
check("missing mask is not cached", cached == {}, cached)

path = fresh_memo()
stub(lambda text: [123] if "pussy" in text else [])
llm_censor.apply(names_event("Tallons tight little pussy"))
cached = json.load(open(path, encoding="utf-8"))["entries"] if os.path.exists(path) else {}
check("non-string mask is not cached", llm_censor._key("Tallons tight little pussy") not in cached, cached)
check("clean answers still cached", len(cached) >= 2, cached)

# 12d. Obfuscated spelling of an allowed word is still protected.
checked = llm_censor.mask_spans("Cl@ssic Racing", llm_censor.locate("Cl@ssic Racing", ["class"]))
check("leet allowed word protected", checked == "Cl@ssic Racing", checked)

# 12e. A combining mark inside a word cannot defeat the fold.
dotted = "fu\u0307ck"
check("combining mark folded", llm_censor.locate(dotted, ["fuck"]) == [(0, 5)], llm_censor.locate(dotted, ["fuck"]))
check("combining mark masked", "fuck" not in llm_censor.mask_spans(dotted, [(0, 5)]).lower(),
      llm_censor.mask_spans(dotted, [(0, 5)]))

# 13. The word list still runs after the model and can only agree.
path = fresh_memo()
stub(lambda text: [])
after = censor.deep(llm_censor.apply(names_event("teamfuckracing")))
check("rules still catch after the model",
      after["motos"][0]["results"][0]["name"] == censor.clean("teamfuckracing"),
      (after["motos"][0]["results"][0]["name"], censor.clean("teamfuckracing")))

# 14. A model-only hit survives the word list (the whole point).
path = fresh_memo()
stub(lambda text: ["unit"] if "unit" in text.lower() else [])
union = censor.deep(llm_censor.apply(names_event("Suck my unit")))
check("model mask is not undone by the rules", union["motos"][0]["results"][0]["name"] == "Suck my u***", union["motos"][0]["results"][0]["name"])

# 15. Settings and stats.
configure("test-key", "http://example.invalid/v1", "some-model")
check("base url trimmed", llm_censor.settings() == ("test-key", "http://example.invalid/v1", "some-model"), llm_censor.settings())
os.environ["CENSOR_LLM"] = "0"
check("CENSOR_LLM=0 disables", llm_censor.enabled() is False)

def _online() -> bool:
    """True when the game server the live scrape reads is reachable."""
    import socket

    try:
        socket.create_connection(("elsinore.mxsimulator.com", 19805), timeout=5).close()
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Live end to end: real scrape against a fake OpenAI-compatible endpoint.
# --------------------------------------------------------------------------- #

class Fake(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode())
        Fake.calls.append(payload)
        if self.path.endswith("/fail"):
            self.send_response(500)
            self.end_headers()
            self.wfile.write(b"nope")
            return
        items = json.loads(payload["messages"][1]["content"])["items"]
        out = [
            {"id": item["id"], "mask": ["pussy"] if "pussy" in item["text"].lower() else []}
            for item in items
        ]
        body = json.dumps({
            "choices": [{"message": {"content": "```json\n" + json.dumps({"items": out}) + "\n```"}}]
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 8131), Fake)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

try:
    # The real transport maps a 500 to a retryable failure.
    llm_censor._post = REAL_POST
    try:
        llm_censor._post("http://127.0.0.1:8131/v1/fail", {}, "k")
        check("500 is retryable", False)
    except llm_censor._Retry:
        check("500 is retryable", True)
    except Exception as exc:  # noqa: BLE001
        check("500 is retryable", False, repr(exc))

    if os.environ.get("LIVE_SCRAPE", "1") == "0" or not _online():
        print("live scrape checks skipped (offline or LIVE_SCRAPE=0)")
    else:
        os.environ["no_proxy"] = "127.0.0.1"
        os.environ["NO_PROXY"] = "127.0.0.1"
        configure("test-key", "http://127.0.0.1:8131/v1", "fake-model")
        path = fresh_memo()
        import scrape

        outdir = tempfile.mkdtemp(prefix="llm-data-")
        code = scrape.main(["--race-id", "35878", "--weeks", "1", "--data-dir", outdir])
        produced = os.path.join(outdir, "2026-12-03.json")
        check("scrape succeeded", code == 0 and os.path.exists(produced), (code, os.listdir(outdir)))
        if os.path.exists(produced):
            written = json.load(open(produced, encoding="utf-8"))
            committed = json.load(open(os.path.join(ROOT, "data", "2026-12-03.json"), encoding="utf-8"))
            check("live scrape matches the archive", written == committed,
                  json.dumps(written)[:200] if written != committed else "")
            check("live name masked", any(
                row["name"] == "Tallons tight little p****"
                for moto in written["motos"] for row in moto["results"]
            ))

        entries_after_live = len(json.load(open(path, encoding="utf-8"))["entries"])
        calls_after_live = len(Fake.calls)
        check("live run used the endpoint", calls_after_live >= 1, calls_after_live)

        # Second scrape with the endpoint gone: the cache must carry it.
        server.shutdown()
        server.server_close()
        configure("test-key", "http://127.0.0.1:8131/v1", "fake-model")
        os.environ["CENSOR_MEMO"] = path
        outdir2 = tempfile.mkdtemp(prefix="llm-data2-")
        code2 = scrape.main(["--race-id", "35878", "--weeks", "1", "--data-dir", outdir2])
        produced2 = os.path.join(outdir2, "2026-12-03.json")
        check("offline scrape succeeded", code2 == 0 and os.path.exists(produced2), code2)
        if os.path.exists(produced2):
            check("offline scrape identical", json.load(open(produced2, encoding="utf-8")) == json.load(open(produced, encoding="utf-8")))
        check("offline scrape made no request", len(Fake.calls) == calls_after_live, len(Fake.calls))
        check("cache did not grow offline", len(json.load(open(path, encoding="utf-8"))["entries"]) == entries_after_live)
finally:
    try:
        server.shutdown()
    except Exception:  # noqa: BLE001
        pass

print(f"\n{PASS} checks passed")
if FAIL:
    print(f"{len(FAIL)} FAILED:")
    for line in FAIL:
        print(f"  - {line}")
    sys.exit(1)

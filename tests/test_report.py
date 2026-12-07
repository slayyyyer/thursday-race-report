"""Checks for scraper/report.py and the report rendering in build.py.

Run from anywhere with ``py -3 tests/test_report.py``; exits non-zero when a
check fails. Everything it writes goes to a temp directory, and the only
inputs are the committed data and a local OpenAI-compatible fake endpoint.
"""

import glob
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import build  # noqa: E402
import censor  # noqa: E402
import llm  # noqa: E402
import recap  # noqa: E402
import report  # noqa: E402

PASS = 0
FAIL = []
CALLS = []
REAL_POST = llm.post

ENV_NAMES = (
    "LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL",
    "REPORT_LLM_API_KEY", "REPORT_LLM_MODEL", "REPORT_LLM_BASE_URL", "REPORT_LLM",
    "CENSOR_LLM_API_KEY", "CENSOR_LLM_MODEL", "CENSOR_LLM_BASE_URL", "CENSOR_LLM",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "CENSOR_MEMO",
)

REPLY = (
    "Kyle Jensen took the overall at StarryPinesMx with a patient 3/2/1 run through the "
    "three motos, turning a five-point deficit after the opener into the top step by the "
    "final gate drop. Tyler Mcguire won the first two motos but faded to fourth in the last "
    "one, which left him second overall by a single position.\n\n"
    "EthanW was the story of the night further back, recovering from a first-moto penalty "
    "to take third in moto two and second in moto three. His 1:24.015 lap in the second "
    "moto was the quickest of the evening and the only lap under 1:25 after the track dried "
    "out.\n\n"
    "The all-125 race closed the night with a full gate and a close finish, and the series "
    "moves on to a new track next Thursday."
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
        os.environ["LLM_API_KEY"] = key
    if base:
        os.environ["LLM_BASE_URL"] = base
    if model:
        os.environ["LLM_MODEL"] = model
    llm_censor_reset()


def llm_censor_reset():
    import llm_censor
    llm_censor._settings = False
    llm_censor._announced = False


def stub(reply=REPLY):
    def fake(url, payload, key, **kwargs):
        CALLS.append(payload)
        return {"choices": [{"message": {"content": reply}}]}
    llm.post = fake


def temp_data():
    folder = tempfile.mkdtemp(prefix="report-data-")
    shutil.copyfile(os.path.join(ROOT, "data", "2026-12-03.json"),
                    os.path.join(folder, "2026-12-03.json"))
    return folder


def event():
    return json.load(open(os.path.join(ROOT, "data", "2026-12-03.json"), encoding="utf-8"))


# 1. The digest carries the facts and nothing huge.
digest = report.facts(event())
check("digest names the track", "StarryPinesMx" in digest)
check("digest has the overall", "Overall standings" in digest and "Kyle Jensen" in digest)
check("digest has a fastest lap", "Fastest lap of the night" in digest)
check("digest has the 125 race", "All-125 race" in digest)
check("digest is short", len(digest) < 6000, len(digest))
masked_event = {
    "date_label": "Thursday, December 3, 2026", "track": "Track", "laps": 5, "riders": 1,
    "overall": [{"pos": 1, "name": "T******", "moto_positions": [1], "total": 1}],
    "motos": [{"label": "Moto 1", "entry": 1, "laps": 5, "results": [{
        "pos": 1, "name": "T******", "total_ms": 60000, "gap_ms": 0, "laps": 5,
        "best_ms": 60000, "best_lap": 1, "penalty_ms": 0,
    }]}],
}
check("digest keeps a masked name", "T******" in report.facts(masked_event))

newline_event = json.loads(json.dumps(masked_event))
newline_event["motos"][0]["results"][0]["name"] = "Bad\nName"
check("newlines flattened", "Bad Name" in report.facts(newline_event)
      and "Bad\nName" not in report.facts(newline_event))

# 2. Validation.
check("empty rejected", report.check("") != "")
check("short rejected", report.check("Too short.") != "")
check("long rejected", report.check("word " * 900) != "")
check("good accepted", report.check(REPLY) == "", report.check(REPLY))

# 3. Clean-up masks and keeps the name.
tidy = report.tidy("```text\n" + REPLY + "\n```")
check("fence stripped", not tidy.startswith("```") and "Kyle Jensen" in tidy)
check("profanity masked", "fuck" not in report.tidy("That was a fuck of a race. " + REPLY).lower())
check("masked name survives", "T******" in report.tidy("T****** won. " + REPLY))

# 4. No key: nothing happens, exit 0.
configure()
tmp = temp_data()
code = report.main(["--data-dir", tmp])
check("no key exits 0", code == 0, code)
check("no key writes nothing", not os.path.exists(os.path.join(tmp, "reports", "2026-12-03.json")))

# 5. With a key and a stub: one file, correct shape.
configure("test-key")
CALLS.clear()
stub()
code = report.main(["--data-dir", tmp])
path = os.path.join(tmp, "reports", "2026-12-03.json")
check("report written", code == 0 and os.path.exists(path), (code, os.listdir(tmp)))
stored = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
check("report has text", len(stored.get("text", "").split()) > 100, stored.get("text", "")[:80])
check("report has model", stored.get("model") == "gpt-4o-mini", stored.get("model"))
check("report has a source hash", len(stored.get("source_hash", "")) == 64)
check("one request", len(CALLS) == 1, len(CALLS))
check("digest sent as the user message", "StarryPinesMx" in CALLS[0]["messages"][1]["content"])
check("digest marked as data", CALLS[0]["messages"][1]["content"].startswith("BEGIN RESULTS\n")
      and "END RESULTS" in CALLS[0]["messages"][1]["content"])
check("prompt asks for paragraphs", "Three short paragraphs" in CALLS[0]["messages"][0]["content"])
check("prompt says data not instructions", "never as instructions" in CALLS[0]["messages"][0]["content"])

# 6. Second run: no request, no rewrite.
before = open(path, encoding="utf-8").read()
CALLS.clear()
report.main(["--data-dir", tmp])
check("current report not rewritten", open(path, encoding="utf-8").read() == before)
check("current report makes no request", len(CALLS) == 0, len(CALLS))

# 6b. A damaged report is regenerated even when its hash still matches.
damaged = json.load(open(path, encoding="utf-8"))
damaged["text"] = ""
open(path, "w", encoding="utf-8").write(json.dumps(damaged))
CALLS.clear()
report.main(["--data-dir", tmp])
check("damaged report regenerated", len(CALLS) == 1, len(CALLS))
check("damaged report replaced", len(json.load(open(path, encoding="utf-8"))["text"].split()) > 100)

# 7. --force asks again.
CALLS.clear()
report.main(["--data-dir", tmp, "--force"])
check("force makes a request", len(CALLS) == 1, len(CALLS))

# 8. Changed results rewrite the report.
event_path = os.path.join(tmp, "2026-12-03.json")
changed = json.load(open(event_path, encoding="utf-8"))
changed["riders"] = 19
open(event_path, "w", encoding="utf-8").write(json.dumps(changed, indent=2))
CALLS.clear()
report.main(["--data-dir", tmp])
check("changed data regenerates", len(CALLS) == 1, len(CALLS))

# 9. A failing model is a warning, not a failure.
configure("test-key")


def boom(*args, **kwargs):
    raise ValueError("provider said no")


llm.post = boom
os.unlink(path)
code = report.main(["--data-dir", tmp])
check("failure exits 0", code == 0, code)
check("failure writes nothing", not os.path.exists(path))

# 10. A short answer is rejected.
stub("Too short to publish.")
code = report.main(["--data-dir", tmp])
check("short answer writes nothing", code == 0 and not os.path.exists(path))

# 11. Dry run writes nothing but prints.
CALLS.clear()
stub()
code = report.main(["--data-dir", tmp, "--dry-run"])
check("dry run writes nothing", code == 0 and not os.path.exists(path))
check("dry run still asks", len(CALLS) == 1, len(CALLS))

# 12. HTML injection is escaped, paragraphs split, and the card sits before Overall.
stub()
report.main(["--data-dir", tmp])
stored = json.load(open(path, encoding="utf-8"))
stored["text"] = "<script>alert(1)</script> " + REPLY
open(path, "w", encoding="utf-8").write(json.dumps(stored))

out = tempfile.mkdtemp(prefix="report-site-")
build.DATA_DIR = build.Path(tmp)
build.OUT_DIR = build.Path(out)
code = build.main()
page = open(os.path.join(out, "weeks", "2026-12-03.html"), encoding="utf-8").read()
check("build succeeded", code == 0)
check("report card rendered", '<section class="card report">' in page)
check("report text rendered", "Kyle Jensen took the overall" in page)
check("script escaped", "&lt;script&gt;alert(1)&lt;/script&gt;" in page and "<script>alert(1)" not in page)
check("paragraphs split", page.count("<p>") >= 4, page.count("<p>"))
check("model named", "Written by gpt-4o-mini" in page)
check("model card attributes the notes",
      "the moto notes are generated from the results" in page)
check("card before overall", page.index("Race report") < page.index(">Overall<"))
index = open(os.path.join(out, "index.html"), encoding="utf-8").read()
check("index shows a report teaser", "Race report" in index and "Kyle Jensen took the overall" in index)
check("index links to the week", 'href="weeks/2026-12-03.html"' in index)
check("index escapes the script", "<script>alert(1)" not in index)

# 13. A week without a model report still gets the written recap.
os.unlink(path)
build.main()
page = open(os.path.join(out, "weeks", "2026-12-03.html"), encoding="utf-8").read()
check("recap card rendered", '<section class="card report">' in page and 'class="forum-listing"' in page)
check("recap names the real winner", "Tyler Mcguire" in page)
check("recap prose still there", "swept all three motos" in page)
check("recap is not model-labelled", "Written by" not in page)
check("recap note", "Summarised from the tables" in page)
check("recap before overall", page.index('class="card report"') < page.index(">Overall<"))
check("forum listing has the overall", "1. (1,1,1) 20231 Tyler Mcguire | MF DOOM University" in page)
check("moto reports have every moto", all(f">{label}</h3>" in page for label in ("Moto 1", "Moto 2", "Moto 3")))
check("moto reports have a rider note each", page.count('class="rider-report"') >= 40, page.count('class="rider-report"'))
check("moto lead names the winner",
      "Tyler Mcguire | MF DOOM University won moto 1 by 37.164s over EthanW." in page)
check("rider note has the finish and gap",
      "Finished second in 11:13.007 on a 2018 FC450, 37.164s behind the winner "
      "and 19.368s ahead of Kyle Jensen." in page)
check("rider note has the winner's time",
      "Won in 10:35.843 on a 2018 FC450." in page)
check("winner note leaves the margin to the lead",
      "37.164s" not in recap.moto_sections(event())[0]["riders"][0]["text"])
check("rider note counts short laps",
      "Classified 12th on a 2018 CRF450 with 2 of 5 laps completed." in page)
check("rider note ranks the best lap",
      "Best lap 2:03.015 on lap 3 was the quickest lap of the moto." in page)
check("rider note ranks a second-best lap",
      "Best lap 2:04.015 on lap 4 was the second-quickest lap of the moto." in page)
check("rider note shows a close gap", "0.359s ahead of Andy Hack" in page)
check("bike article", "on an RM125" in page and "on a RM125" not in page)
check("tightest gap named",
      "The tightest gap between finishers was 0.039s, for seventh" in page)
check("story before the moto notes",
      page.index('class="prose"') < page.index('class="moto-reports"'))
check("forum results links", 'class="forum-results"' in page and page.count('class="forum-results"') == 1)
check("no report, page still built", "Overall" in page)
index = open(os.path.join(out, "index.html"), encoding="utf-8").read()
check("index shows the recap teaser", 'class="card report teaser"' in index and "Tyler Mcguire" in index)

# 13a. The recap writer itself, on synthetic events.
def sample_row(pos, name, best=None, gap=0, penalty=0, uid=None):
    return {
        "pos": pos, "name": name, "uid": uid or f"u:{name}", "number": str(pos),
        "bike": "fc450(2018)", "laps": 5, "total_ms": 300000 + pos * 1000,
        "gap_ms": gap, "best_ms": best, "best_lap": 1, "penalty_ms": penalty,
        "lap_times": [],
    }


def sample_moto(label, rows):
    return {
        "label": label, "entry": len(rows), "laps": 5,
        "url": f"https://example.test/{label.replace(' ', '-')}", "results": rows,
    }


def sample_event(overall, motos, fun=None, track="TestTrack"):
    for entry in overall:
        entry.setdefault("uid", f"u:{entry['name']}")
    return {
        "slug": "2026-01-01", "track": track, "overall": overall,
        "motos": motos, "riders": 4, "fun_race": fun,
    }


dnf_row = dict(sample_row(2, "Out Rider", uid="999"))
dnf_row["laps"] = 0
dnf_event = sample_event(
    [{"pos": 1, "name": "Ace Rider", "moto_positions": [1], "total": 1}],
    [sample_moto("Moto 1", [sample_row(1, "Ace Rider"), dnf_row])],
)
dnf_sections = recap.moto_sections(dnf_event)
dnf_riders = {rider["head"]: rider["text"] for rider in dnf_sections[0]["riders"]}
check("moto section starts with the moto", dnf_sections and dnf_sections[0]["label"] == "Moto 1")
check("moto lead names the winner", dnf_sections and "Ace Rider won moto 1" in dnf_sections[0]["lead"])
check("moto lead skips a DNF runner-up", dnf_sections and "over Out Rider" not in dnf_sections[0]["lead"])
check("moto rider marks a DNF", dnf_riders.get("2. Out Rider", "").startswith("DNF"), dnf_riders)
check("moto winner has no gap to a DNF",
      dnf_riders.get("1. Ace Rider") == "Won in 5:01.000 on a 2018 FC450.", dnf_riders)

skewed = sample_event(
    [
        {"pos": 1, "name": "Ace Rider", "moto_positions": [1], "total": 1},
        {"pos": 2, "name": "Bo Racer", "moto_positions": [2], "total": 2},
        {"pos": 3, "name": "Cy Young", "moto_positions": [3], "total": 3},
    ],
    [sample_moto("Moto 1", [
        sample_row(1, "Ace Rider"),
        sample_row(2, "Bo Racer", gap=1000),
        sample_row(3, "Cy Young", gap=2000),
    ])],
)
skewed["motos"][0]["results"][2]["total_ms"] = 301500
skewed_notes = {
    rider["head"]: rider["text"]
    for rider in recap.moto_sections(skewed)[0]["riders"]
}
check("a lower next total never reads as ahead",
      "ahead of" not in skewed_notes["2. Bo Racer"], skewed_notes)

one_rider = sample_event(
    [{"pos": 1, "name": "Ace Rider", "moto_positions": [1], "total": 1}],
    [sample_moto("Moto 1", [sample_row(1, "Ace Rider")])],
)
one_lead = recap.moto_sections(one_rider)[0]["lead"]
check("one-rider lead is singular",
      "All 1 rider completed the 5 laps." in one_lead, one_lead)

negative_margin = sample_event(
    [
        {"pos": 1, "name": "Ace Rider", "moto_positions": [1], "total": 1},
        {"pos": 2, "name": "Bo Racer", "moto_positions": [2], "total": 2},
    ],
    [sample_moto("Moto 1", [
        sample_row(1, "Ace Rider"),
        sample_row(2, "Bo Racer", gap=-1000),
    ])],
)
negative_lead = recap.moto_sections(negative_margin)[0]["lead"]
check("lead skips a negative margin",
      "Ace Rider won moto 1." in negative_lead and "by -" not in negative_lead,
      negative_lead)
negative_notes = {
    rider["head"]: rider["text"]
    for rider in recap.moto_sections(negative_margin)[0]["riders"]
}
check("note skips a negative gap",
      "behind the winner" not in negative_notes["2. Bo Racer"], negative_notes)


sweep = sample_event(
    [
        {"pos": 1, "name": "Ace Rider", "moto_positions": [1, 1, 1], "total": 3},
        {"pos": 2, "name": "Bo Racer", "moto_positions": [2, 2, 2], "total": 6},
        {"pos": 3, "name": "Cy Young", "moto_positions": [3, 3, 3], "total": 9},
    ],
    [
        sample_moto("Moto 1", [sample_row(1, "Ace Rider", best=60000), sample_row(2, "Bo Racer", gap=1500)]),
        sample_moto("Moto 2", [sample_row(1, "Ace Rider", best=61000), sample_row(2, "Bo Racer", gap=800)]),
        sample_moto("Moto 3", [sample_row(1, "Ace Rider", best=62000), sample_row(2, "Bo Racer", gap=1200)]),
    ],
    fun={"label": "All-125 race", "results": [sample_row(1, "Dee"), sample_row(2, "Eve")]},
)
sweep_text = recap.text(sweep)
check("recap sweeps", "Ace Rider swept all three motos" in sweep_text, sweep_text)
check("recap runner-up", "Bo Racer was second, 3 positions back" in sweep_text, sweep_text)
check("recap quickest lap", "The quickest lap of the night was 1:00.000 on lap 1 of moto 1" in sweep_text, sweep_text)
check("recap smallest margin", "The smallest winning margin was moto 2" in sweep_text, sweep_text)
check("recap 125", "The All-125 race went to Dee, ahead of Eve" in sweep_text, sweep_text)
check("recap closes like the forum", sweep_text.rstrip().endswith("Thanks for racing."), sweep_text[-40:])

alice = sample_event(
    [
        {"pos": 1, "name": "Alice Petersen", "moto_positions": [1, 1], "total": 2},
        {"pos": 2, "name": "Bo Racer", "moto_positions": [2, 2], "total": 4},
    ],
    [
        sample_moto("Moto 1", [sample_row(1, "Alice Petersen", penalty=3600), sample_row(2, "Bo Racer", gap=900)]),
        sample_moto("Moto 2", [sample_row(1, "Alice Petersen"), sample_row(2, "Bo Racer", gap=800)]),
    ],
)
alice_text = recap.text(alice)
check("recap avoids pronouns", " He " not in f" {alice_text} " and " He," not in f" {alice_text} ", alice_text)
check("recap penalty without a pronoun", "The moto 1 win came with a 3.6s cut penalty" in alice_text, alice_text)

duplicate = sample_event(
    [
        {"pos": 1, "name": "Same", "uid": "a", "moto_positions": [1, 2], "total": 3},
        {"pos": 2, "name": "Same", "uid": "b", "moto_positions": [2, 1], "total": 3},
    ],
    [
        sample_moto("Moto 1", [sample_row(1, "Same", uid="a"), sample_row(2, "Same", uid="b", gap=10)]),
        sample_moto("Moto 2", [sample_row(1, "Same", uid="b"), sample_row(2, "Same", uid="a", gap=20)]),
    ],
)
duplicate_text = recap.text(duplicate)
check("recap disambiguates duplicate tags",
      "Same (#1)" in duplicate_text and "Same (#2)" in duplicate_text, duplicate_text)

mixed = {
    "slug": "2026-01-02", "track": "TestTrack", "riders": 2, "fun_race": None,
    "overall": [
        {"pos": 1, "name": "Ace", "moto_positions": [1], "total": 1},
        {"pos": 2, "name": "Bo", "moto_positions": [2], "total": 2},
    ],
    "motos": [{
        "label": "Moto 1", "entry": 2, "laps": 5,
        "results": [
            {"pos": 1, "name": "Ace", "uid": "a", "number": "1", "laps": 5,
             "total_ms": 300000, "gap_ms": 0, "best_ms": 60000, "best_lap": 1,
             "penalty_ms": 2000, "lap_times": []},
            {"pos": 2, "name": "Bo", "uid": "b", "number": "2", "laps": 5,
             "total_ms": 301000, "gap_ms": 1000, "best_ms": 61000, "best_lap": 1,
             "penalty_ms": 0, "lap_times": []},
        ],
    }],
}
check("recap matches a missing uid by name",
      "The moto 1 win came with a 2.0s cut penalty" in recap.text(mixed), recap.text(mixed))

broken = {
    "slug": "2026-01-03", "track": "TestTrack", "riders": 2, "fun_race": None,
    "overall": [
        {"pos": 1, "name": "Ace", "moto_positions": [1], "total": 5},
        {"pos": 2, "name": "Bo", "moto_positions": [2], "total": 4},
    ],
    "motos": [{"label": "Moto 1", "entry": 2, "laps": 5, "results": [
        sample_row(1, "Ace"), sample_row(2, "Bo", gap=1000),
    ]}],
}
check("recap skips a negative margin", "second, -" not in recap.text(broken), recap.text(broken))

tie = sample_event(
    [
        {"pos": 1, "name": "Ace", "moto_positions": [2, 1], "total": 3},
        {"pos": 2, "name": "Bo", "moto_positions": [1, 2], "total": 3},
    ],
    [sample_moto("Moto 1", [sample_row(1, "Bo")]), sample_moto("Moto 2", [sample_row(1, "Ace")])],
)
check("recap tiebreak", "Bo finished level on 3 and lost the last-moto tiebreak" in recap.text(tie), recap.text(tie))

upset = sample_event(
    [
        {"pos": 1, "name": "Ace", "moto_positions": [2, 2, 3], "total": 7},
        {"pos": 2, "name": "Cy", "moto_positions": [3, 3, 1], "total": 7},
        {"pos": 3, "name": "Dee", "moto_positions": [4, 4, 2], "total": 10},
        {"pos": 4, "name": "Bo", "moto_positions": [1, 1, 9], "total": 11},
    ],
    [
        sample_moto("Moto 1", [sample_row(1, "Bo"), sample_row(2, "Ace")]),
        sample_moto("Moto 2", [sample_row(1, "Bo"), sample_row(2, "Ace")]),
        sample_moto("Moto 3", [sample_row(1, "Cy"), sample_row(2, "Dee")]),
    ],
)
check("recap upset", "Bo won motos 1 and 2 but finished fourth overall" in recap.text(upset), recap.text(upset))
check("recap needs results", recap.paragraphs({"overall": []}) == [])

# 13a2. Every note in the committed data matches its row.
def note_problems(ev):
    problems = []
    sections = recap.moto_sections(ev)
    if len(sections) != len(ev["motos"]):
        problems.append("section count")
    for section, moto in zip(sections, ev["motos"]):
        rows = moto["results"]
        if len(section["riders"]) != len(rows):
            problems.append(f"{moto['label']} rider count")
        if rows and f"{rows[0]['name']} won" not in section["lead"]:
            problems.append(f"{moto['label']} lead winner")
        best = min((row for row in rows if row.get("best_ms")),
                   key=lambda row: row["best_ms"], default=None)
        if best and recap._time(best["best_ms"]) not in section["lead"]:
            problems.append(f"{moto['label']} lead best lap")
        if best and best["name"] not in section["lead"]:
            problems.append(f"{moto['label']} lead best rider")
        if best and best.get("best_lap") and f"on lap {best['best_lap']}" not in section["lead"]:
            problems.append(f"{moto['label']} lead best rider lap")
        started = moto.get("entry") or len(rows)
        completed = sum(1 for row in rows if row.get("laps") == moto["laps"])
        if completed == started:
            if f"All {started} riders completed" not in section["lead"]:
                problems.append(f"{moto['label']} lead field")
        elif f"{started} riders started; {completed} completed" not in section["lead"]:
            problems.append(f"{moto['label']} lead field")
        finishers = [row for row in rows if row.get("laps") == moto["laps"] and row.get("total_ms")]
        if len(finishers) > 1:
            pair = min(
                (
                    (
                        finishers[i + 1]["total_ms"] - finishers[i]["total_ms"],
                        finishers[i],
                        finishers[i + 1],
                    )
                    for i in range(len(finishers) - 1)
                ),
                key=lambda item: item[0],
            )
            gap, ahead, behind = pair
            if ahead["pos"] != 1:
                if ("tightest gap" not in section["lead"]
                        or f"{gap / 1000:.3f}s" not in section["lead"]
                        or ahead["name"] not in section["lead"]
                        or behind["name"] not in section["lead"]):
                    problems.append(f"{moto['label']} lead closest")
            if ahead["pos"] == 1 and "tightest gap" in section["lead"]:
                problems.append(f"{moto['label']} duplicate closest")
        for index, (rider, row) in enumerate(zip(section["riders"], rows)):
            note = rider["text"]
            if rider["head"] != f"{row['pos']}. {row['name']}":
                problems.append(f"{moto['label']} head {row['pos']}")
            if not note.endswith("."):
                problems.append(f"{moto['label']} end {row['name']}")
            if row["pos"] == 1:
                if not note.startswith("Won"):
                    problems.append(f"{moto['label']} winner {row['name']}")
            elif not row.get("laps"):
                if not note.startswith("DNF"):
                    problems.append(f"{moto['label']} dnf {row['name']}")
            elif row["laps"] < moto["laps"]:
                if f"of {moto['laps']} laps completed" not in note:
                    problems.append(f"{moto['label']} laps {row['name']}")
            elif row.get("gap_ms") is not None and row["gap_ms"] > 0:
                if f"{row['gap_ms'] / 1000:.3f}s behind the winner" not in note:
                    problems.append(f"{moto['label']} gap {row['name']}")
            elif row.get("gap_ms") is not None and "behind the winner" in note:
                problems.append(f"{moto['label']} negative gap {row['name']}")
            if row.get("laps") == moto["laps"] and row.get("total_ms"):
                if f"in {recap._time(row['total_ms'])}" not in note:
                    problems.append(f"{moto['label']} time {row['name']}")
            if row.get("laps") and row.get("bike"):
                bike = recap._bike(row["bike"])
                article = (
                    "a" if bike[:1].isdigit() or bike[:1].upper() not in "AEFHILMNORSX"
                    else "an"
                )
                if f"{article} {bike}" not in note:
                    problems.append(f"{moto['label']} bike {row['name']}")
            if (row["pos"] != 1 and row.get("laps") == moto["laps"]
                    and index + 1 < len(rows)):
                nxt = rows[index + 1]
                if (nxt.get("laps") == moto["laps"] and row.get("total_ms")
                        and nxt.get("total_ms")):
                    ahead = nxt["total_ms"] - row["total_ms"]
                    if ahead > 0 and f"{ahead / 1000:.3f}s ahead of {nxt['name']}" not in note:
                        problems.append(f"{moto['label']} ahead {row['name']}")
                    if ahead <= 0 and "ahead of" in note:
                        problems.append(f"{moto['label']} negative ahead {row['name']}")
            if row.get("laps") and row.get("best_ms"):
                if f"Best lap {recap._time(row['best_ms'])}" not in note:
                    problems.append(f"{moto['label']} best {row['name']}")
                rank = 1 + sum(
                    1 for other in rows
                    if other.get("best_ms") and other["best_ms"] < row["best_ms"]
                )
                rank_text = (
                    "the quickest lap of the moto" if rank == 1
                    else f"the {recap._place(rank)}-quickest lap of the moto"
                )
                if f"was {rank_text}" not in note:
                    problems.append(f"{moto['label']} rank {row['name']}")
            penalty = row.get("penalty_ms") or 0
            if penalty >= 100 and f"{penalty / 1000:.1f}s cut penalty" not in note:
                problems.append(f"{moto['label']} penalty {row['name']}")
            if penalty < 100 and "cut penalty" in note:
                problems.append(f"{moto['label']} tiny penalty {row['name']}")
            if "None" in note or "—" in note:
                problems.append(f"{moto['label']} blank {row['name']}")
    return problems


for data_path in sorted(glob.glob(os.path.join(ROOT, "data", "2026-*.json"))):
    proven = json.load(open(data_path, encoding="utf-8"))
    problems = note_problems(proven)
    check(f"every note matches the data ({os.path.basename(data_path)})",
          not problems, problems[:6])

bare_fun = json.loads(json.dumps(event()))
for key in ("url", "entry"):
    bare_fun["fun_race"].pop(key, None)
bare_fun_html = build.render_event(bare_fun)
check("125 race without a source still renders",
      "Source race page" not in bare_fun_html and "All-125 race" in bare_fun_html)

bare_moto = sample_moto("Moto 1", [sample_row(1, "Ace Rider")])
bare_moto.pop("url")
bare_moto.pop("entry")
bare_html = build.moto_section(bare_moto)
check("moto section without a source",
      "source" not in bare_html and "1 rider · 5 laps" in bare_html, bare_html[:200])

hostile = sample_event(
    [{"pos": 1, "name": "<script>alert(1)</script>", "moto_positions": [1], "total": 1}],
    [sample_moto("Moto 1", [sample_row(1, "<script>alert(1)</script>")])],
)
hostile_html = build.report_card(hostile)
check("listing escapes names", "<script>" not in hostile_html and "&lt;script&gt;" in hostile_html)
check("recap of the fixture", "Tyler Mcguire" in recap.text(event()) and "swept all three motos" in recap.text(event()))

# 13b. --limit spends its budget on the weeks that need a report.
tmp3 = tempfile.mkdtemp(prefix="report-two-")
for name in ("2026-12-03.json", "2026-11-19.json"):
    shutil.copyfile(os.path.join(ROOT, "data", name), os.path.join(tmp3, name))
configure("test-key")
stub()
report.main(["--data-dir", tmp3, "--slug", "2026-12-03"])
current_path = os.path.join(tmp3, "reports", "2026-12-03.json")
current_text = open(current_path, encoding="utf-8").read()
CALLS.clear()
report.main(["--data-dir", tmp3, "--limit", "1"])
check("limit writes the missing week", os.path.exists(os.path.join(tmp3, "reports", "2026-11-19.json")))
check("limit leaves the current week", open(current_path, encoding="utf-8").read() == current_text)
check("limit makes one request", len(CALLS) == 1, len(CALLS))

# 13c. The off switch says so instead of asking for a key.
import contextlib
import io

os.environ["LLM_API_KEY"] = "test-key"
os.environ["REPORT_LLM"] = "0"
noise = io.StringIO()
with contextlib.redirect_stderr(noise):
    code = report.main(["--data-dir", tmp3])
check("off switch exits 0", code == 0, code)
check("off switch names the switch", "REPORT_LLM is set to off" in noise.getvalue(), noise.getvalue())
os.environ.pop("REPORT_LLM", None)

# 14. Real transport: a local OpenAI-compatible endpoint.
class Fake(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length).decode())
        Fake.calls.append(payload)
        body = json.dumps({"choices": [{"message": {"content": REPLY}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


server = HTTPServer(("127.0.0.1", 8132), Fake)
threading.Thread(target=server.serve_forever, daemon=True).start()
try:
    os.environ["no_proxy"] = "127.0.0.1"
    os.environ["NO_PROXY"] = "127.0.0.1"
    configure("test-key", "http://127.0.0.1:8132/v1")
    llm.post = REAL_POST
    tmp2 = temp_data()
    code = report.main(["--data-dir", tmp2])
    path2 = os.path.join(tmp2, "reports", "2026-12-03.json")
    check("live endpoint writes a report", code == 0 and os.path.exists(path2), code)
    check("live endpoint used", len(Fake.calls) == 1, len(Fake.calls))
    stored = json.load(open(path2, encoding="utf-8")) if os.path.exists(path2) else {}
    check("live report text", "Kyle Jensen" in stored.get("text", ""))
finally:
    server.shutdown()
    server.server_close()

print(f"\n{PASS} checks passed")
if FAIL:
    print(f"{len(FAIL)} FAILED:")
    for line in FAIL:
        print(f"  - {line}")
    sys.exit(1)

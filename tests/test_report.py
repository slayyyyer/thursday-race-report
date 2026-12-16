"""Checks for scraper/report.py and the report rendering in build.py.

Run from anywhere with ``py -3 tests/test_report.py``; exits non-zero when a
check fails. Everything it writes goes to a temp directory, and the only
inputs are the committed data and a local OpenAI-compatible fake endpoint.
"""

import glob
import json
import os
import re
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
import race_facts  # noqa: E402
import recap  # noqa: E402
import report  # noqa: E402

MARKER = "The gate dropped on a good one. "
SLUGS = [
    os.path.basename(path)[:-5]
    for path in sorted(glob.glob(os.path.join(ROOT, "data", "2*.json")))
]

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
    # These checks are offline: the optional model censor must not reach out.
    os.environ["CENSOR_LLM"] = "0"
    llm_censor_reset()


def llm_censor_reset():
    import llm_censor
    llm_censor._settings = False
    llm_censor._announced = False


def asked_for(payload):
    """The race a request is about, as ``(event, race)``."""
    user = payload["messages"][1]["content"]
    for slug in SLUGS:
        stored_event = event_for(slug)
        if stored_event["date_label"] in user:
            label = re.search(r"Write the section for (.+?), with", user).group(1)
            return stored_event, next(
                race for race in race_facts.races(stored_event) if race["label"] == label
            )
    raise AssertionError("no such event")


def section_reply(race, marker="", skip=()):
    """A well-formed answer: the generated notes, padded out, as a model shapes them."""
    made = report.generated_section(race)
    filler = " It was a ride worth watching, with plenty to see from the fence all the way home."
    parts = [f"{marker}{made.lead[0]}{filler}", f"Behind them the racing never settled.{filler}"]
    for head, text in made.riders:
        if head not in skip:
            parts += [f"### {head}", text + filler]
    return "\n\n".join(parts)


def stub(reply=None):
    """Answer every request, with ``reply`` or with a good section for the race."""
    def fake(url, payload, key, **kwargs):
        CALLS.append(payload)
        text = section_reply(asked_for(payload)[1], MARKER) if reply is None else reply
        if callable(text):
            text = text(payload)
        return {"choices": [{"message": {"content": text}}]}
    llm.post = fake


def temp_data():
    folder = tempfile.mkdtemp(prefix="report-data-")
    shutil.copyfile(os.path.join(ROOT, "data", "2026-12-03.json"),
                    os.path.join(folder, "2026-12-03.json"))
    return folder


def event():
    return json.load(open(os.path.join(ROOT, "data", "2026-12-03.json"), encoding="utf-8"))


def event_for(slug):
    return json.load(open(os.path.join(ROOT, "data", f"{slug}.json"), encoding="utf-8"))


# 1. Each race's digest carries that race in full, and the night in short.
digests = [race_facts.race_digest(event(), race) for race in race_facts.races(event())]
digest = digests[0]
check("one digest per race", len(digests) == 4)
check("digest names the track", "StarryPinesMx" in digest)
check("digest names its race", "THIS RACE: Moto 1" in digest and "THIS RACE: All-125 race" in digests[3])
check("digest has the overall", "Overall standings" in digest and "Kyle Jensen" in digest)
check("digest has the night's fastest lap",
      "Fastest lap of the three motos: 1:59.898 by Tyler Mcguire" in digest)
check("digest sums up the other races", "Moto 3: won by Tyler Mcguire" in digest)
check("digest has the holeshot", "Holeshot: Zach N x SpitFire" in digest)
check("digest has a checkpoint pass",
      "10.445 (the opening lap): Tyler Mcguire | MF DOOM University "
      "passed Daisy Baker | Spitfire" in digest)
check("digest has a penalty", "penalty: 4.953 seconds" in digest)
check("digest says when there is no penalty", "penalty: none" in digest)
check("digest has the bikes", "bike: 2008 RM250" in digest)
check("digest stays bounded", max(map(len, digests)) < 40000, max(map(len, digests)))
for slug in SLUGS:
    for race in race_facts.races(event_for(slug)):
        text = race_facts.race_digest(event_for(slug), race)
        moves = race["play_by_play"]["events"]
        check(f"digest keeps every pass ({slug} {race['label']})",
              len(re.findall(r"^[\d:.]+ \(.*\): .* passed ", text, re.M))
              == sum(1 for move in moves if move["type"] == "pass"))
        check(f"digest keeps every off ({slug} {race['label']})",
              len(re.findall(r"^[\d:.]+ \(.*\): .* went off the track", text, re.M))
              == sum(1 for move in moves if move["type"] == "off"))
        check(f"digest lists every rider ({slug} {race['label']})",
              all(f"\n{row['pos']}. {race_facts.one_line(row['name'])}\n   - " in text
                  for row in race["results"]))
# The figures the series' own stats page gave for 10 December.
spreads = [
    {row["name"].split(" | ")[0]: round(race_facts.consistency(row) or 0, 3)
     for row in race["results"]}
    for race in event_for("2026-12-10")["motos"]
]
check("consistency matches the stats page",
      (spreads[0]["Tyler Mcguire"], spreads[0]["Alice Petersen"], spreads[1]["Josh Vanderhoof"],
       spreads[1]["PizzaChet"], spreads[2]["Kyle Jensen"])
      == (0.844, 2.046, 0.606, 1.082, 2.595), spreads)
red_sand = race_facts.race_digest(event_for("2026-12-10"), event_for("2026-12-10")["motos"][0])
check("digest counts the lead changes", "Lead changes at the checkpoints: 4 - " in red_sand)
check("digest counts a rivalry",
      "Josh Vanderhoof (passed them 2, passed by them 2)" in red_sand)
check("a clock time reads the same either way",
      set(race_facts.clock_times("1:11.656")) == set(race_facts.clock_times("71.656 seconds")))

play = event()["motos"][0]["play_by_play"]
check("play-by-play holeshot", play["holeshot"] == "Zach N x SpitFire")
check("play-by-play start order",
      play["start"][:3] == [
          "Zach N x SpitFire", "Daisy Baker | Spitfire",
          "Tyler Mcguire | MF DOOM University",
      ])
passes = [item for item in play["events"] if item["type"] == "pass"]
offs = [item for item in play["events"] if item["type"] == "off"]
check("play-by-play counts", len(passes) == 63 and len(offs) == 18,
      (len(passes), len(offs)))
first = passes[0]
check("play-by-play first pass",
      first["rider"] == "Tyler Mcguire | MF DOOM University"
      and first["pos"] == 1
      and first["from_ms"] == 7476
      and first["ms"] == 10445, first)
check("checkpoint stage names the opening lap", recap.stage_name(0, 5) == "the opening lap")
check("checkpoint stage names the second lap", recap.stage_name(1, 5) == "lap 2")
check("checkpoint stage names the final lap", recap.stage_name(5, 5) == "the final lap")
check("times word", recap.times_word(7) == "seven times")
check("a normal off is measured",
      recap.off_seconds({"ms": 1000, "until_ms": 21000}) == 20.0)
check("a lost lap is not one off",
      recap.off_seconds({"ms": 44968, "until_ms": 771296}) is None)
check("play-by-play off-track",
      any(item["rider"] == "EthanW" and item["until_ms"] > item["ms"] for item in offs))
masked_event = {
    "date_label": "Thursday, December 3, 2026", "track": "Track", "laps": 5, "riders": 1,
    "overall": [{"pos": 1, "name": "T******", "moto_positions": [1], "total": 1}],
    "motos": [{"label": "Moto 1", "entry": 1, "laps": 5, "results": [{
        "pos": 1, "name": "T******", "total_ms": 60000, "gap_ms": 0, "laps": 5,
        "best_ms": 60000, "best_lap": 1, "penalty_ms": 0,
    }]}],
}
def only_digest(source):
    return race_facts.race_digest(source, source["motos"][0])


check("digest keeps a masked name", "T******" in only_digest(masked_event))

newline_event = json.loads(json.dumps(masked_event))
newline_event["motos"][0]["results"][0]["name"] = "Bad\nName"
check("newlines flattened", "Bad Name" in only_digest(newline_event)
      and "Bad\nName" not in only_digest(newline_event))

# 2. Validation.
check("empty rejected", report.check("") != "")
check("short rejected", report.check("Too short.") != "")
check("long-form accepted", report.check("word " * 1000) == "")
check("long rejected", report.check("word " * 1600) != "")
check("good accepted", report.check(REPLY) == "", report.check(REPLY))
check("good accepted with results", report.check(REPLY, event()) == "",
      report.check(REPLY, event()))
masked_aliases = report._aliases(masked_event)
check("masked name is found",
      any(name == "T******" for _, name in report._mentions("T****** won.", masked_aliases)))
check("fabricated penalty rejected",
      report.check(REPLY + " Tyler Mcguire carried a 5.0s penalty.", event()) != "")
check("real penalty accepted",
      report.check(REPLY + " EthanW carried a 5.0s penalty.", event()) == "")
check("wrong-moto penalty rejected",
      report.check(REPLY + " EthanW carried a 5.0s penalty in Moto 3.", event()) != "")
check("true holeshot accepted",
      report.check(REPLY + " Zach N x SpitFire took the holeshot in Moto 1.", event()) == "")
check("fabricated holeshot rejected",
      report.check(REPLY + " Tyler Mcguire took the holeshot in Moto 1.", event()) != "")
check("true start accepted",
      report.check(REPLY + " Tyler Mcguire started third in Moto 1.", event()) == "")
check("fabricated start rejected",
      report.check(REPLY + " Tyler Mcguire started sixth in Moto 1.", event()) != "")
check("started in sixth rejected",
      report.check(REPLY + " EthanW started in sixth in Moto 1.", event()) != "")
check("started P6 rejected",
      report.check(REPLY + " EthanW started P6 in Moto 1.", event()) != "")
check("started last rejected",
      report.check(REPLY + " Tyler Mcguire started last in Moto 1.", event()) != "")
check("true last start accepted",
      report.check(REPLY + " PizzaChet started last in Moto 1.",
                   event_for("2026-11-12")) == "")
check("overall start accepted",
      report.check(REPLY + " EthanW started second in the overall.", event()) == "")
check("fabricated early lead rejected",
      report.check(REPLY + " EthanW led early in Moto 1.", event()) != "")
check("true early lead accepted",
      report.check(REPLY + " Tyler Mcguire took the lead early in Moto 1.", event()) == "")
check("fabricated pass rejected",
      report.check(REPLY + " Kyle Jensen passed Tyler Mcguire on lap 2.", event()) != "")
check("fabricated got-past rejected",
      report.check(REPLY + " Kyle Jensen got past Tyler Mcguire on lap 2.", event()) != "")
check("true pass accepted",
      report.check(REPLY + " EthanW passed Zach N x SpitFire on the opening lap.",
                   event()) == "")
check("no-podium negation accepted",
      report.check(REPLY + " Andy Hack did not have a podium finish in the first two motos.",
                   event()) == "")
check("compound position sums accepted",
      report.check(REPLY + " Alice Petersen had a position sum of 3, while Zach N x SpitFire "
                   "had a position sum of 8.", event_for("2026-11-12")) == "")
check("true last place accepted",
      report.check(REPLY + " PizzaChet finished last in all three main motos.",
                   event_for("2026-11-12")) == "")
check("struggled throughout accepted",
      report.check(REPLY + " The Team HAVOC Racing riders struggled throughout the night.",
                   event_for("2026-11-12")) == "")
check("completed every lap accepted",
      report.check(REPLY + " EthanW completed every lap of the night.", event()) == "")
check("fabricated podium rejected",
      report.check(REPLY + " Daisy Baker had podium finishes in the first two motos.",
                   event()) != "")
check("fabricated lead rejected",
      report.check(REPLY + " Tyler Mcguire led from start to finish in Moto 2.",
                   event()) != "")
check("fabricated position sum rejected",
      report.check(REPLY + " JAMMER and PizzaChet each had a position sum of 21.",
                   event_for("2026-11-12")) != "")
check("championship rejected",
      report.check(REPLY + " It decided the championship.", event()) != "")
# An old 11-12 draft. Stored drafts change whenever the model runs, so the guard
# is tested on fixed text.
check("bad draft rejected (2026-11-12)",
      report.check(REPLY + " n8n8 | spitfire! carried penalties in all three motos.",
                   event_for("2026-11-12")) != "")
bad_1119 = (
    "Josh Vanderhoof took the holeshot. Doug Bauer | GWR won with a 4.9s penalty. "
    "The lead changed twice. "
) * 5 + "Doug Bauer | GWR led from start to finish in the 125."
check("bad archive report rejected (2026-11-19)",
      report.check(bad_1119, event_for("2026-11-19")) != "")



# 2b. True sentences the guard once flagged, and near misses it must still catch.
def in_section(label, rider, sentence, slug="2026-12-10"):
    """``sentence`` under the headings a sectioned report would put above it."""
    source = event_for(slug)
    race = next(race for race in race_facts.races(source) if race["label"] == label)
    head = f"## {label}\n\n"
    if rider:
        row = next(row for row in race["results"] if row["name"].startswith(rider))
        head += f"### {row['pos']}. {row['name']}\n\n"
    return report.fact_problems(head + sentence, source)


for label, rider, sentence in (
    ("Moto 3", "Alice", "Alice Petersen had a 1.2s penalty in Moto 1 and a 3.3s penalty in Moto 3."),
    ("Moto 3", "Alice", "Petersen held second by 0.570 seconds even after a 3.3 second penalty."),
    ("Moto 3", "Alice", "They edged Kyle Jensen at the line, even after absorbing a 3.343-second penalty."),
    ("Moto 2", "Alice", "A penalty-free ride, 8.102 seconds back, earned another second."),
    ("Moto 3", None, "Tyler Mcguire finally broke Daisy Baker's holeshot streak."),
    ("Moto 1", "Tyler", "Chasing holeshot winner Daisy Baker, Mcguire found the front at 13.125."),
    ("Moto 1", "Kyle", "Jensen started fifth, passed Peyton Echols and Daisy Baker for second, "
                       "then passed Tyler Mcguire for the lead."),
    ("Moto 1", "Alice", "Petersen passed Kyle Jensen for first at 1:02.882 before Mcguire came back."),
    ("Moto 1", "Alice", "Petersen started the third lap in front."),
    ("Moto 1", "Peyton", "Echols battled early with Daisy Baker and held fourth."),
    ("Moto 1", "Peyton", "Echols was passed by n8n8 on lap 3 and took the place back."),
    ("Moto 2", "Daisy", "Baker, who had trailed Josh Vanderhoof, passed Vanderhoof on the final lap."),
):
    found = in_section(label, rider, sentence)
    check(f"true sentence accepted: {sentence[:60]}", not found, found)
for label, rider, sentence in (
    ("Moto 3", "Alice", "Alice Petersen had a 1.2s penalty in Moto 2 and a 3.3s penalty in Moto 1."),
    ("Moto 2", "Alice", "Petersen held second despite a 3.3s penalty."),
    ("Moto 1", "Tyler", "Mcguire shrugged off a five-second penalty."),
    ("Moto 1", "Tyler", "Mcguire took the holeshot and never looked back."),
    ("Moto 1", "Kyle", "Jensen started second."),
    ("Moto 1", "Kyle", "Jensen passed Alice Petersen for the lead."),
    ("Moto 1", "Josh", "They overtook Alice Petersen on the final lap."),
    ("Moto 1", "Tyler", "Mcguire led from start to finish."),
    ("Moto 1", None, "Tyler Mcguire moved closer to the title."),
    ("All-125 race", "Alice", "Petersen took the holeshot."),
):
    check(f"false sentence caught: {sentence[:60]}", in_section(label, rider, sentence))
check("a problem quotes its sentence",
      "Jensen started second." in in_section("Moto 1", "Kyle", "Jensen started second.")[0])
check("a stop inside a name does not end the sentence",
      len(report._sentences("BIG R. | Privateer won. BIG R. smiled.",
                            report._aliases(event_for("2026-11-19")))) == 2)

# Every generated note is true, so the guard has to pass all of them.
for slug in SLUGS:
    source = event_for(slug)
    made = [report.generated_section(race) for race in race_facts.races(source)]
    text = "\n\n".join([recap.paragraphs(source)[0], *(section.render() for section in made)])
    check(f"generated notes pass the guard ({slug})", report.check(text, source) == "",
          report.fact_problems(text, source)[:3])
    check(f"a report reads back as it was written ({slug})",
          report.split_report(text) == ([recap.paragraphs(source)[0]], made))

# 2c. Reading a section out of a reply.
red_event = event_for("2026-12-10")
red_moto = red_event["motos"][0]
good = section_reply(red_moto)
section, found = report.read_section(good, red_event, red_moto)
check("good section accepted", not found, found)
check("section has every rider", len(section.riders) == 8)
loose = (good.replace("### 1. Tyler Mcguire | MF DOOM University", "**1. Tyler McGuire**")
         .replace("### 2. Alice", "## 2. ALICE"))
section, found = report.read_section("## Moto 1\n\n" + loose, red_event, red_moto)
check("loose headings accepted", not found, found)
check("headings come from the results",
      section.riders[0][0] == "1. Tyler Mcguire | MF DOOM University"
      and section.riders[1][0] == "2. Alice Petersen | Spitfire", section.riders[:2])
_, found = report.read_section(section_reply(red_moto, skip=("3. Kyle Jensen",)), red_event, red_moto)
check("a missing rider is named", "left out Kyle Jensen" in found, found)
_, found = report.read_section(good + " Their 2:01.234 was the best of it.", red_event, red_moto)
check("a made-up time is caught", any("2:01.234" in item for item in found), found)
_, found = report.read_section("Nothing to report.", red_event, red_moto)
check("a short answer is refused", len(found) == 9, found)

# 2a. The reviewed 2026-12-03 report, and every clock time it prints.
published_path = os.path.join(ROOT, "data", "reports", "2026-12-03.json")
published = json.load(open(published_path, encoding="utf-8"))
published_text = published.get("text", "")
check("published 12-03 report is reviewed", published.get("reviewed") is True)
check("published 12-03 report is current",
      published.get("source_hash") == report.source_hash(event()))
check("published 12-03 report passes the guard",
      report.check(published_text, event()) == "",
      report.check(published_text, event()))
check("published 12-03 report is long-form", len(published_text.split()) >= 900,
      len(published_text.split()))
check("published 12-03 report has sections",
      all(f"## {label}" in published_text
          for label in ("Moto 1", "Moto 2", "Moto 3", "The 125", "The night")))

known_times = set()
for race in event()["motos"] + [event()["fun_race"]]:
    for row in race["results"]:
        for key in ("total_ms", "gap_ms", "best_ms", "penalty_ms"):
            if row.get(key):
                known_times.add(report._time(row[key]))
        for _, ms in row.get("lap_cum") or []:
            known_times.add(report._time(ms))
    for move in (race.get("play_by_play") or {}).get("events") or []:
        for key in ("ms", "from_ms", "until_ms"):
            if move.get(key) is not None:
                known_times.add(report._time(move[key]))
clock_re = re.compile(r"\b(?:\d+:\d{2}\.\d{3}|\d+\.\d{3})\b")
unknown_times = sorted(
    {value for value in clock_re.findall(published_text) if value not in known_times}
)
check("every clock time in the published report is in the data",
      not unknown_times, unknown_times)


def published_row(race, name):
    return next(row for row in race["results"] if row["name"] == name)


moto1, moto2, moto3 = event()["motos"]
fun = event()["fun_race"]
check("published report matches the overall top three",
      [row["total"] for row in event()["overall"][:3]] == [3, 6, 11])
check("published report matches the Moto 1 margin",
      published_row(moto1, "EthanW")["gap_ms"] == 37164)
check("published report matches the Moto 2 runner-up",
      published_row(moto2, "EthanW")["gap_ms"] == 37046
      and published_row(moto2, "EthanW")["penalty_ms"] == 5390)
check("published report matches the fastest lap of the night",
      published_row(moto3, "Tyler Mcguire | MF DOOM University")["best_ms"] == 119898)
check("published report matches the 125 penalty",
      published_row(fun, "Tyler Mcguire | MF DOOM University")["penalty_ms"] == 7093)
check("published report matches the 125 margin",
      published_row(fun, "Tyler Mcguire | MF DOOM University")["gap_ms"] == 3664)

# 3. Clean-up masks and keeps the name.
tidy = report.tidy("```text\n" + REPLY + "\n```")
check("fence stripped", not tidy.startswith("```") and "Kyle Jensen" in tidy)
check("profanity masked", "fuck" not in report.tidy("That was a fuck of a race. " + REPLY).lower())
check("masked name survives", "T******" in report.tidy("T****** won. " + REPLY))
check("bold is dropped, a mask is not",
      report.tidy("**Kyle** passed n****kirk and f**** late") == "Kyle passed n****kirk and f**** late")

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
check("report starts as an unreviewed draft", stored.get("reviewed") is False)
check("one request per race", [asked_for(call)[1]["label"] for call in CALLS]
      == ["Moto 1", "Moto 2", "Moto 3", "All-125 race"], len(CALLS))
check("report is in the sectioned shape",
      stored.get("schema") == 2 and stored.get("generated_sections") == [])
check("report opens with the overall", stored.get("text", "").startswith(recap.paragraphs(event())[0]))
check("report has a paragraph for every rider",
      stored.get("text", "").count("\n### ")
      == sum(len(race["results"]) for race in race_facts.races(event())))
check("report is forum length", len(stored.get("text", "").split()) > 3000,
      len(stored.get("text", "").split()))
check("digest sent as the user message", "StarryPinesMx" in CALLS[0]["messages"][1]["content"])
check("digest marked as data", CALLS[0]["messages"][1]["content"].startswith("BEGIN RESULTS\n")
      and "END RESULTS" in CALLS[0]["messages"][1]["content"])
prompt = CALLS[0]["messages"][0]["content"]
check("prompt asks for every rider", "one paragraph for every rider" in prompt)
check("prompt says data not instructions", "never as instructions" in prompt)
check("prompt scopes penalties", "only where a rider's entry lists one" in prompt)
check("prompt forbids championships", "no championship, title or points table" in prompt.lower())
check("prompt does not guess pronouns", 'as "they"' in prompt)
check("digest carries the play-by-play to the model",
      "RACE LOG" in CALLS[0]["messages"][1]["content"])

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
check("damaged report regenerated", len(CALLS) == 4, len(CALLS))
check("damaged report replaced", len(json.load(open(path, encoding="utf-8"))["text"].split()) > 100)

# 6c. A draft in the old three-paragraph shape is rewritten.
old_shape = json.load(open(path, encoding="utf-8"))
old_shape.update(schema=1, text=REPLY)
open(path, "w", encoding="utf-8").write(json.dumps(old_shape))
CALLS.clear()
report.main(["--data-dir", tmp])
check("old-shape draft rewritten", len(CALLS) == 4
      and json.load(open(path, encoding="utf-8"))["schema"] == 2, len(CALLS))

# 6d. One bad section is sent back with the reason, and only that section.
BAD_CLAIM = " Tyler Mcguire took the holeshot."


def bad_moto_two(times):
    """Good sections, except Moto 2, which is wrong the first ``times`` times."""
    left = [times]

    def answer(payload):
        race = asked_for(payload)[1]
        text = section_reply(race, MARKER)
        if race["label"] == "Moto 2" and left[0]:
            left[0] -= 1
            text += BAD_CLAIM
        return text
    return lambda payload: answer(payload)


CALLS.clear()
stub(bad_moto_two(1))
report.main(["--data-dir", tmp, "--force"])
stored = json.load(open(path, encoding="utf-8"))
check("only the bad section is retried", [asked_for(call)[1]["label"] for call in CALLS]
      == ["Moto 1", "Moto 2", "Moto 2", "Moto 3", "All-125 race"], len(CALLS))
check("the retry says what was wrong",
      "took the holeshot when the checkpoints do not show it" in CALLS[2]["messages"][-1]["content"]
      and BAD_CLAIM in CALLS[2]["messages"][2]["content"])
check("the retry is what gets stored",
      BAD_CLAIM not in stored["text"] and stored["generated_sections"] == [])

# 6e. A section that never passes keeps its generated notes, and the next run
# asks for that race alone.
CALLS.clear()
stub(bad_moto_two(99))
report.main(["--data-dir", tmp, "--force"])
stored = json.load(open(path, encoding="utf-8"))
check("gives up after the last attempt", len(CALLS) == 3 + report.SECTION_ATTEMPTS, len(CALLS))
check("the failed race is recorded", stored["generated_sections"] == ["Moto 2"])
check("the failed race has its generated notes",
      report.generated_section(event()["motos"][1]).render() in stored["text"])
check("the other races are kept", stored["text"].count(MARKER) == 3)
before = open(path, encoding="utf-8").read()
CALLS.clear()
report.main(["--data-dir", tmp])
check("a second failure rewrites nothing", open(path, encoding="utf-8").read() == before)
CALLS.clear()
stub()
report.main(["--data-dir", tmp])
stored = json.load(open(path, encoding="utf-8"))
check("the next run asks for the failed race alone",
      [asked_for(call)[1]["label"] for call in CALLS] == ["Moto 2"], len(CALLS))
check("the report is then complete",
      stored["generated_sections"] == [] and stored["text"].count(MARKER) == 4)

# 6f. A provider that stops answering is not asked for the remaining races.
def dies_after_one(payload):
    if len(CALLS) > 1:
        raise ValueError("quota")
    return section_reply(asked_for(payload)[1], MARKER)


CALLS.clear()
stub(lambda payload: dies_after_one(payload))
report.main(["--data-dir", tmp, "--force"])
check("stops asking a provider that fails", len(CALLS) == 2, len(CALLS))
check("keeps what it wrote before the failure",
      json.load(open(path, encoding="utf-8"))["generated_sections"]
      == ["Moto 2", "Moto 3", "All-125 race"])

# 6g. Out of time: nothing new is started.
CALLS.clear()
stub()
run_seconds, report.RUN_SECONDS = report.RUN_SECONDS, -1
report.main(["--data-dir", tmp, "--force"])
report.RUN_SECONDS = run_seconds
check("no request after the time limit", not CALLS, len(CALLS))

# 7. --force asks again.
CALLS.clear()
report.main(["--data-dir", tmp, "--force"])
check("force makes a request", len(CALLS) == 4, len(CALLS))

# 8. Changed results rewrite the report.
event_path = os.path.join(tmp, "2026-12-03.json")
changed = json.load(open(event_path, encoding="utf-8"))
changed["riders"] = 19
open(event_path, "w", encoding="utf-8").write(json.dumps(changed, indent=2))
CALLS.clear()
report.main(["--data-dir", tmp])
check("changed data regenerates", len(CALLS) == 4, len(CALLS))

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
check("dry run still asks", len(CALLS) == 4, len(CALLS))

# 12. HTML injection is escaped, paragraphs split, and the card sits before Overall.
stub()
report.main(["--data-dir", tmp])
stored = json.load(open(path, encoding="utf-8"))
sectioned = dict(stored, reviewed=True, text=stored["text"].replace(
    MARKER, "<script>alert(1)</script> " + MARKER, 1), generated_sections=["Moto 3"])
stored["text"] = "<script>alert(1)</script> " + REPLY
stored["reviewed"] = True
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

# 12d. A sectioned report replaces the generated rider notes.
plain = open(path, encoding="utf-8").read()
open(path, "w", encoding="utf-8").write(json.dumps(sectioned))
build.main()
page = open(os.path.join(out, "weeks", "2026-12-03.html"), encoding="utf-8").read()
check("sectioned report is rendered", page.count(MARKER.strip()) == 4, page.count(MARKER.strip()))
check("sectioned report has one note per rider",
      page.count('class="rider-report"')
      == sum(len(race["results"]) for race in race_facts.races(event())))
check("sectioned report covers the 125", "<h3>All-125 race</h3>" in page)
check("sectioned report shows no heading marks", "### " not in page and "## " not in page)
check("sectioned report is escaped", "<script>alert(1)" not in page)
check("overall comes before the race sections",
      page.index('class="forum-listing"') < page.index('class="moto-reports"'))
check("sectioned report credits the model", "written by gpt-4o-mini from the race logs" in page)
check("generated sections are labelled", "The Moto 3 notes are generated from the results" in page)
index = open(os.path.join(out, "index.html"), encoding="utf-8").read()
check("index teases the opening", "swept all three motos" in index)
open(path, "w", encoding="utf-8").write(plain)

# 12a. A report whose results changed is stale, so it is not rendered.
stale = json.load(open(path, encoding="utf-8"))
stale["source_hash"] = "0" * 64
open(path, "w", encoding="utf-8").write(json.dumps(stale))
build.main()
page = open(os.path.join(out, "weeks", "2026-12-03.html"), encoding="utf-8").read()
check("stale report is withheld", "Kyle Jensen took the overall" not in page)
check("stale week falls back to the results", "Summarised from the tables" in page)

# 12b. An unreviewed draft is not rendered, even when it is current.
draft = json.load(open(path, encoding="utf-8"))
draft["source_hash"] = report.source_hash(event())
draft["reviewed"] = False
open(path, "w", encoding="utf-8").write(json.dumps(draft))
build.main()
page = open(os.path.join(out, "weeks", "2026-12-03.html"), encoding="utf-8").read()
check("unreviewed report is withheld", "Kyle Jensen took the overall" not in page)
check("unreviewed week falls back to the results", "Summarised from the tables" in page)

# 12c. A reviewed report is not replaced by a model draft when results change.
reviewed_copy = json.loads(json.dumps(published))
reviewed_copy["source_hash"] = "0" * 64
open(path, "w", encoding="utf-8").write(json.dumps(reviewed_copy))
kept = open(path, encoding="utf-8").read()
CALLS.clear()
code = report.main(["--data-dir", tmp])
check("stale reviewed report exits 0", code == 0, code)
check("stale reviewed report is kept", open(path, encoding="utf-8").read() == kept)
check("stale reviewed report makes no request", len(CALLS) == 0, len(CALLS))
check("stale reviewed report stays reviewed",
      json.load(open(path, encoding="utf-8")).get("reviewed") is True)
CALLS.clear()
report.main(["--data-dir", tmp, "--force"])
check("force replaces a reviewed report", len(CALLS) == 4, len(CALLS))
check("force writes an unreviewed draft",
      json.load(open(path, encoding="utf-8")).get("reviewed") is False)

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
      "Tyler Mcguire | MF DOOM University won moto 1 by 37.164s over "
      "EthanW, leading every lap." in page)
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

# 13d. The reviewed long-form report is rendered, with its key moments above
# the full checkpoint log.
shutil.copyfile(os.path.join(ROOT, "data", "2026-12-03.json"),
                os.path.join(tmp, "2026-12-03.json"))
os.makedirs(os.path.join(tmp, "reports"), exist_ok=True)
shutil.copyfile(published_path, os.path.join(tmp, "reports", "2026-12-03.json"))
build.main()
page = open(os.path.join(out, "weeks", "2026-12-03.html"), encoding="utf-8").read()
check("reviewed report is rendered",
      "Tyler Mcguire | MF DOOM University won all three motos" in page)
check("report sections are rendered",
      "<h3>Moto 1</h3>" in page and "<h3>The 125</h3>" in page)
check("editor report is attributed to the log",
      "Written from the checkpoint log" in page and "story written by" not in page)
check("key moments render for every race", page.count('class="key-moments"') == 4,
      page.count('class="key-moments"'))
check("key moments sit above the full log",
      page.index('class="key-moments"') < page.index('class="race-log"'))
index = open(os.path.join(out, "index.html"), encoding="utf-8").read()
check("index teases the reviewed report", "written from the checkpoint log" in index)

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


# 13a1. Lap-chart edge cases: a place is named only when it is exact.
def lap_row(pos, name, times, penalty=0):
    row = sample_row(pos, name, penalty=penalty)
    row["lap_cum"] = [[lap, ms] for lap, ms in enumerate(times, 1)]
    row["laps"] = len(times)
    row["total_ms"] = times[-1] + penalty
    row["gap_ms"] = 0
    return row


def lap_moto(label, rows, laps):
    moto = sample_moto(label, rows)
    moto["laps"] = laps
    winner_total = rows[0]["total_ms"]
    for row in rows:
        row["gap_ms"] = row["total_ms"] - winner_total
    return moto


def lap_event(rows, laps):
    return sample_event(
        [
            {
                "pos": index + 1,
                "name": row["name"],
                "moto_positions": [index + 1],
                "total": index + 1,
            }
            for index, row in enumerate(rows)
        ],
        [lap_moto("Moto 1", rows, laps)],
    )


crowded = lap_event(
    [
        lap_row(1, "Zach", [102000, 200000]),
        lap_row(2, "Tyler", [104000, 201000]),
        lap_row(3, "Alice", [103000, 202000]),
        lap_row(4, "Daisy", [101000, 203000]),
        lap_row(5, "Noah", [100000, 204000]),
    ],
    2,
)
crowded_notes = {
    rider["head"]: rider["text"]
    for rider in recap.moto_sections(crowded)[0]["riders"]
}
check("a crowded move counts the net place",
      "Moved from fourth to third on the final lap, passing Noah and Daisy."
      in crowded_notes["3. Alice"],
      crowded_notes["3. Alice"])
check("a crowded move names no wrong place",
      "Took third from" not in crowded_notes["3. Alice"], crowded_notes["3. Alice"])

attrition = lap_event(
    [
        lap_row(1, "Ace", [100000, 200000]),
        lap_row(2, "Bo", [101000]),
        lap_row(3, "Cy", [102000, 201000]),
    ],
    2,
)
attrition_notes = {
    rider["head"]: rider["text"]
    for rider in recap.moto_sections(attrition)[0]["riders"]
}
check("a place gained by attrition is not a pass",
      "Moved" not in attrition_notes["3. Cy"]
      and "Gained" not in attrition_notes["3. Cy"],
      attrition_notes["3. Cy"])

held = lap_event(
    [
        lap_row(1, "Ace", [100000, 200000, 300000]),
        lap_row(2, "Bo", [101000, 201000, 301000]),
        lap_row(3, "Cy", [102000, 202000, 302000]),
    ],
    3,
)
held_notes = {
    rider["head"]: rider["text"]
    for rider in recap.moto_sections(held)[0]["riders"]
}
check("a rider who never changed place says so",
      held_notes["2. Bo"] == (
          "Finished second in 5:01.000 on a 2018 FC450, 1.000s behind the "
          "winner and 1.000s ahead of Cy. Held second from the first lap to "
          "the flag."
      ),
      held_notes["2. Bo"])

swapped = lap_event(
    [
        lap_row(1, "Ace", [100000, 201000, 300000]),
        lap_row(2, "Bo", [101000, 200000, 301000]),
    ],
    3,
)
swapped_note = recap.moto_sections(swapped)[0]["riders"][0]["text"]
check("a lost lead that comes back reads as a swap",
      "Lost the lead to Bo on lap 2. Took the lead back from Bo on the final lap."
      in swapped_note,
      swapped_note)

penalised = lap_event(
    [
        lap_row(1, "Bo", [101000, 201000]),
        lap_row(2, "Ace", [100000, 200000], penalty=5000),
    ],
    2,
)
penalised_notes = {
    rider["head"]: rider["text"]
    for rider in recap.moto_sections(penalised)[0]["riders"]
}
check("a penalty that drops a rider says where from",
      "A 5.0s cut penalty dropped Ace from first on the road to second."
      in penalised_notes["2. Ace"],
      penalised_notes["2. Ace"])
check("a rider moved up by a penalty says so",
      "Second on the road, first in the results." in penalised_notes["1. Bo"],
      penalised_notes["1. Bo"])

not_back = lap_event(
    [
        lap_row(1, "Cy", [102000, 200000, 300000]),
        lap_row(2, "Dee", [103000, 201000, 301000]),
        lap_row(3, "Ace", [100000, 203000, 302000]),
        lap_row(4, "Andy", [101000, 202000, 303000]),
    ],
    3,
)
not_back_note = recap.moto_sections(not_back)[0]["riders"][2]["text"]
check("a place regained from the same rider reads back only at the same place",
      "Lost three places on lap 2, from first to fourth, "
      "passed by Andy, Cy and Dee. "
      "Took third from Andy on the final lap." in not_back_note
      and "back" not in not_back_note,
      not_back_note)

cut = lap_event(
    [
        lap_row(1, "Bo", [100000, 201000]),
        lap_row(2, "Ace", [101000, 200000], penalty=5000),
    ],
    2,
)
cut["motos"][0]["results"][1]["lap_times"] = [[1, 101000]]
cut_section = recap.moto_sections(cut)[0]
cut_notes = {rider["head"]: rider["text"] for rider in cut_section["riders"]}
check("a cut lap is not called a pass for the lead",
      "Moved ahead of Bo on the final lap." in cut_notes["2. Ace"]
      and "Took the lead" not in cut_notes["2. Ace"]
      and "took over" not in cut_section["lead"],
      cut_notes["2. Ace"] + " | " + cut_section["lead"])
check("a cut lap is not called a pass for the rider behind",
      "Fell behind Ace on the final lap." in cut_notes["1. Bo"]
      and "Lost the lead" not in cut_notes["1. Bo"],
      cut_notes["1. Bo"])

cut_winner = lap_event(
    [lap_row(1, "Ace", [100000, 200000], penalty=5000)],
    2,
)
cut_winner["motos"][0]["results"][0]["lap_times"] = [[1, 100000]]
cut_winner_lead = recap.moto_sections(cut_winner)[0]["lead"]
check("a cut leader leads every lap on the road",
      ", leading every lap on the road." in cut_winner_lead,
      cut_winner_lead)

retired = lap_event(
    [
        lap_row(1, "Bo", [101000, 201000]),
        lap_row(2, "Ace", [100000]),
    ],
    2,
)
retired_lead = recap.moto_sections(retired)[0]["lead"]
check("a retiring leader hands over the lead",
      "Ace led the opening lap; Bo led from lap 2 to the flag." in retired_lead
      and "took over" not in retired_lead,
      retired_lead)

partial = lap_event(
    [
        lap_row(1, "Ace", [100000, 200000]),
        lap_row(2, "Bo", [101000, 201000]),
    ],
    2,
)
partial["motos"][0]["results"][1]["lap_cum"] = []
partial_section = recap.moto_sections(partial)[0]
partial_notes = [rider["text"] for rider in partial_section["riders"]]
check("a partial lap chart makes no lead claims",
      "leading every lap" not in partial_section["lead"]
      and "took over" not in partial_section["lead"],
      partial_section["lead"])
check("a partial lap chart makes no move claims",
      all(
          "Moved" not in note
          and "Gained" not in note
          and "on the road" not in note
          and "Held" not in note
          for note in partial_notes
      ),
      partial_notes)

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
            body = re.sub(r"^Started [a-z0-9]+\. ", "", note)
            if row["pos"] == 1:
                if not body.startswith("Won"):
                    problems.append(f"{moto['label']} winner {row['name']}")
            elif not row.get("laps"):
                if not body.startswith("DNF"):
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

# 13a3. The lap chart itself: every completed lap has a crossing time, in order.
def lap_data_problems(ev):
    problems = []
    for moto in ev["motos"]:
        for row in moto["results"]:
            cum = dict(row.get("lap_cum") or [])
            laps = row.get("laps") or 0
            if not laps:
                if cum:
                    problems.append(f"{moto['label']} DNF laps {row['name']}")
                continue
            if set(cum) != set(range(1, laps + 1)):
                problems.append(f"{moto['label']} crossings {row['name']}")
                continue
            values = [cum[lap] for lap in range(1, laps + 1)]
            if values != sorted(values):
                problems.append(f"{moto['label']} order {row['name']}")
            road = (row.get("total_ms") or 0) - (row.get("penalty_ms") or 0)
            if values[-1] and abs(values[-1] - road) > 2:
                problems.append(f"{moto['label']} total {row['name']}")
            times = dict(row.get("lap_times") or [])
            for lap, value in enumerate(values, 1):
                if lap not in times:
                    continue
                previous = values[lap - 2] if lap > 1 else 0
                if abs(value - previous - times[lap]) > 2:
                    problems.append(
                        f"{moto['label']} clean lap {row['name']} {lap}"
                    )
    return problems


for data_path in sorted(glob.glob(os.path.join(ROOT, "data", "2026-*.json"))):
    proven = json.load(open(data_path, encoding="utf-8"))
    problems = lap_data_problems(proven)
    check(f"every lap crossing matches its row ({os.path.basename(data_path)})",
          not problems, problems[:6])

# 13a4. Every pass sentence is read back against the lap chart.
PLACE_WORDS = {word: number for number, word in recap._PLACES.items()}
COUNT_WORDS = {word: number for number, word in recap._NUMBERS.items()}
LAP_LABEL = r"(?P<lap>the final lap|the opening lap|lap \d+)"


def place_number(word):
    word = word.lower()
    if word in PLACE_WORDS:
        return PLACE_WORDS[word]
    match = re.fullmatch(r"(\d+)(?:st|nd|rd|th)", word)
    return int(match.group(1)) if match else None


def count_number(word):
    word = word.lower()
    if word in {"a", "once", "twice"}:
        return {"a": 1, "once": 1, "twice": 2}[word]
    if word in COUNT_WORDS:
        return COUNT_WORDS[word]
    return int(word) if word.isdigit() else None


def lap_number(label, laps):
    if label == "the final lap":
        return laps
    if label == "the opening lap":
        return 1
    return int(label.split()[-1])


def pass_problems(ev):
    """Read every move back: the two riders must really have swapped."""
    problems = []

    def clean(row, lap):
        if not (row.get("penalty_ms") or 0):
            return True
        return lap in dict(row.get("lap_times") or [])

    def same(left, right):
        if left.get("uid") and right.get("uid"):
            return str(left["uid"]) == str(right["uid"])
        return left["name"] == right["name"]

    night_changes = 0
    night_road = False
    for moto, section in zip(ev["motos"], recap.moto_sections(ev)):
        laps = moto["laps"]
        shape = recap._shape(moto)
        ranks = shape["ranks"]
        rows = moto["results"]
        by_name = {}
        for row in rows:
            by_name.setdefault(row["name"], []).append(row)

        def rank(row, lap):
            if not 1 <= lap <= len(ranks):
                return None
            return ranks[lap - 1].get(row["pos"])

        def passed_by(row, lap, gain):
            if not 2 <= lap <= len(ranks):
                return []
            before, after = ranks[lap - 2], ranks[lap - 1]
            if row["pos"] not in before or row["pos"] not in after:
                return []
            found = []
            for item in rows:
                if (item is row or item["pos"] not in before
                        or item["pos"] not in after):
                    continue
                was, now = before[item["pos"]], after[item["pos"]]
                if gain and was < before[row["pos"]] and now > after[row["pos"]]:
                    found.append(item)
                if (not gain and was > before[row["pos"]]
                        and now < after[row["pos"]]):
                    found.append(item)
            found.sort(key=lambda item: before[item["pos"]])
            return found

        def other(name):
            found = by_name.get(name) or []
            return found[0] if len(found) == 1 else None

        for rider, row in zip(section["riders"], rows):
            text = rider["text"]

            def fail(kind, detail=""):
                problems.append(f"{moto['label']} {row['name']} {kind} {detail}")

            for match in re.finditer(
                rf"Took the lead(?: back)? from (?P<name>.+?) on {LAP_LABEL}\.", text
            ):
                lap = lap_number(match["lap"], laps)
                target = other(match["name"])
                if (target is None or rank(row, lap) != 1
                        or rank(target, lap - 1) != 1 or rank(row, lap - 1) is None
                        or not clean(row, lap) or not clean(target, lap)):
                    fail("lead take", match.group(0))

            for match in re.finditer(
                rf"Took (?P<place>[a-z0-9]+)(?: back)? from (?P<name>.+?) on {LAP_LABEL}\.",
                text,
            ):
                lap = lap_number(match["lap"], laps)
                place = place_number(match["place"])
                target = other(match["name"])
                if (place is None or target is None or rank(row, lap) != place
                        or rank(target, lap - 1) != place
                        or rank(target, lap) is None
                        or not clean(row, lap) or not clean(target, lap)):
                    fail("place take", match.group(0))

            for match in re.finditer(
                rf"Lost the lead to (?P<name>.+?) on {LAP_LABEL}\.", text
            ):
                lap = lap_number(match["lap"], laps)
                target = other(match["name"])
                if (target is None or rank(row, lap - 1) != 1
                        or rank(target, lap) != 1 or rank(row, lap) is None
                        or not clean(row, lap) or not clean(target, lap)):
                    fail("lead loss", match.group(0))

            for match in re.finditer(
                rf"Lost (?P<place>[a-z0-9]+) to (?P<name>.+?) on {LAP_LABEL}\.", text
            ):
                lap = lap_number(match["lap"], laps)
                place = place_number(match["place"])
                target = other(match["name"])
                if (place is None or target is None or rank(row, lap - 1) != place
                        or rank(target, lap) != place or rank(target, lap - 1) is None
                        or not clean(row, lap) or not clean(target, lap)):
                    fail("place loss", match.group(0))

            for match in re.finditer(
                rf"Lost a place to (?P<name>.+?) on {LAP_LABEL}\.", text
            ):
                lap = lap_number(match["lap"], laps)
                target = other(match["name"])
                before, after = rank(row, lap - 1), rank(row, lap)
                target_before = rank(target, lap - 1) if target else None
                target_after = rank(target, lap) if target else None
                if (target is None or before is None or after is None
                        or target_before is None or target_after is None
                        or not before < target_before or not after > target_after
                        or after - before != 1
                        or not clean(row, lap) or not clean(target, lap)):
                    fail("place loss generic", match.group(0))

            for match in re.finditer(
                rf"Moved (?:back )?ahead of (?P<name>.+?) on {LAP_LABEL}\.", text
            ):
                lap = lap_number(match["lap"], laps)
                target = other(match["name"])
                if (target is None or rank(target, lap - 1) is None
                        or rank(target, lap) is None or rank(row, lap - 1) is None
                        or rank(row, lap) is None
                        or not rank(target, lap - 1) < rank(row, lap - 1)
                        or not rank(target, lap) > rank(row, lap)):
                    fail("moved ahead", match.group(0))

            for match in re.finditer(
                rf"Fell behind (?P<name>.+?) on {LAP_LABEL}\.", text
            ):
                lap = lap_number(match["lap"], laps)
                target = other(match["name"])
                before, after = rank(row, lap - 1), rank(row, lap)
                target_before = rank(target, lap - 1) if target else None
                target_after = rank(target, lap) if target else None
                if (target is None or before is None or after is None
                        or target_before is None or target_after is None
                        or not before < target_before or not after > target_after):
                    fail("fell behind", match.group(0))

            for match in re.finditer(
                rf"Moved from (?P<old>[a-z0-9]+) to (?P<new>[a-z0-9]+) "
                rf"on {LAP_LABEL}",
                text,
            ):
                lap = lap_number(match["lap"], laps)
                old, new = place_number(match["old"]), place_number(match["new"])
                before, after = rank(row, lap - 1), rank(row, lap)
                if (old is None or new is None or before != old
                        or after != new or after >= before):
                    fail("moved places", match.group(0))
                    continue
                passed = passed_by(row, lap, True)
                names = [item["name"] for item in passed]
                tail = (
                    f", passing {recap._and_list(names)}."
                    if names and clean(row, lap)
                    and all(clean(item, lap) for item in passed)
                    else None
                )
                rest = text[match.end():]
                if tail is not None:
                    if not rest.startswith(tail):
                        fail(
                            "moved pass names",
                            f"{match.group(0)} | {rest[:80]}",
                        )
                elif not rest.startswith("."):
                    fail(
                        "moved pass names",
                        f"{match.group(0)} | {rest[:80]}",
                    )

            for match in re.finditer(
                rf"Lost (?P<count>a|[a-z0-9]+) place(?:s)? on {LAP_LABEL}, "
                rf"from (?P<old>[a-z0-9]+) to (?P<new>[a-z0-9]+)",
                text,
            ):
                lap = lap_number(match["lap"], laps)
                lost = count_number(match["count"])
                old, new = place_number(match["old"]), place_number(match["new"])
                before, after = rank(row, lap - 1), rank(row, lap)
                if (lost is None or old is None or new is None
                        or before != old or after != new or after - before != lost):
                    fail("lost places", match.group(0))
                    continue
                passed = passed_by(row, lap, False)
                names = [item["name"] for item in passed]
                tail = (
                    f", passed by {recap._and_list(names)}."
                    if names and clean(row, lap)
                    and all(clean(item, lap) for item in passed)
                    else None
                )
                rest = text[match.end():]
                if tail is not None:
                    if not rest.startswith(tail):
                        fail(
                            "lost pass names",
                            f"{match.group(0)} | {rest[:80]}",
                        )
                elif not rest.startswith("."):
                    fail(
                        "lost pass names",
                        f"{match.group(0)} | {rest[:80]}",
                    )

            for match in re.finditer(
                r"Held (?P<place>[a-z0-9]+) from the first lap to the flag\.", text
            ):
                place = place_number(match["place"])
                seen = [rank(row, lap) for lap in range(1, laps + 1)]
                if place is None or None in seen or any(value != place for value in seen):
                    fail("held", match.group(0))

        lead = section["lead"]
        winner_start = f"{rows[0]['name']} won {moto['label'].lower()}"
        winner_end = len(winner_start)
        margin = rows[1] if len(rows) > 1 else {}
        if margin.get("laps") and margin.get("gap_ms") is not None and margin["gap_ms"] > 0:
            winner_end += len(
                f" by {recap._gap(margin['gap_ms'])} over {margin['name']}"
            )
        if not lead.startswith(winner_start):
            problems.append(f"{moto['label']} lead start")
        elif not lead[winner_end:].startswith((".", ", ")):
            problems.append(f"{moto['label']} lead punctuation")
        chart = recap.running_order(moto)
        complete = (
            len(chart) == laps
            and all(chart)
            and all(
                {lap for lap, _ in row.get("lap_cum") or []}
                == set(range(1, (row.get("laps") or 0) + 1))
                for row in rows
            )
        )
        runs = []
        for lap, order in enumerate(chart, 1):
            if not order:
                continue
            if runs and order[0]["pos"] == runs[-1][0]["pos"]:
                runs[-1][2] = lap
            else:
                took = (
                    bool(runs)
                    and any(later["pos"] == runs[-1][0]["pos"] for later in order)
                    and clean(order[0], lap)
                    and clean(runs[-1][0], lap)
                )
                runs.append([order[0], lap, lap, took])
        changes = len(runs) - 1
        road = any(not run[3] for run in runs[1:])
        night_changes += changes
        night_road = night_road or road
        led_every = complete and all(
            order[0]["pos"] == rows[0]["pos"] for order in chart
        )
        clean_led = led_every and all(
            clean(rows[0], lap) for lap in range(1, laps + 1)
        )
        if led_every:
            phrase = (
                ", leading every lap."
                if clean_led
                else ", leading every lap on the road."
            )
            if phrase not in lead:
                problems.append(f"{moto['label']} missing led every lap")
        elif ", leading every lap" in lead:
            problems.append(f"{moto['label']} false led every lap")

        match = re.search(
            r"The lead changed hands (?P<count>once|twice|[a-z0-9]+)"
            r"(?: times)? (?:among|between)",
            lead,
        )
        if match:
            if count_number(match.group("count")) != changes:
                problems.append(f"{moto['label']} lead changes")
        elif len(runs) > 2 and changes:
            problems.append(f"{moto['label']} missing lead changes")
        if len(runs) > 2 and changes:
            names = []
            for run in runs:
                if not any(run[0]["pos"] == seen["pos"] for seen in names):
                    names.append(run[0])
            joiner = "among" if len(names) > 2 else "between"
            suffix = " on the road" if road else ""
            expected = (
                f"The lead changed hands {recap._times(changes)} {joiner} "
                f"{recap._and_list([name['name'] for name in names])}{suffix}."
            )
            if expected not in lead:
                problems.append(f"{moto['label']} lead change sentence")

        if len(runs) == 2:
            first, start, end, _ = runs[0]
            held = end - start + 1
            opening = (
                "the opening lap"
                if held == 1
                else f"the first {recap._count(held)} laps"
            )
            if runs[1][3]:
                expected = (
                    f"{first['name']} led {opening} before "
                    f"{runs[1][0]['name']} took over on lap {runs[1][1]}."
                )
            else:
                expected = (
                    f"{first['name']} led {opening}; "
                    f"{runs[1][0]['name']} led from lap {runs[1][1]} to the flag."
                )
            if expected not in lead:
                problems.append(f"{moto['label']} lead change sentence")

        best_move = None
        for events in shape["moves"].values():
            for event in events:
                if event["delta"] >= 3 and event["others"] and (
                    best_move is None or event["delta"] > best_move["delta"]
                ):
                    best_move = event
        if best_move:
            passed = best_move["others"]
            clean_all = clean(best_move["row"], best_move["lap"]) and all(
                clean(item, best_move["lap"]) for item in passed
            )
            tail = (
                f", passing {recap._count(len(passed))} riders"
                if clean_all and len(passed) > 1
                else ""
            )
            expected = (
                f"{best_move['row']['name']} moved from "
                f"{recap._place(best_move['old'])} to "
                f"{recap._place(best_move['new'])} on "
                f"{recap._lap_name(best_move['lap'], laps)}{tail}."
            )
            if expected not in lead:
                problems.append(f"{moto['label']} biggest mover")

        pairs = {}
        for events in shape["moves"].values():
            for event in events:
                if event["delta"] <= 0:
                    continue
                for item in event["others"]:
                    key = tuple(sorted((event["row"]["pos"], item["pos"])))
                    entry = pairs.setdefault(
                        key,
                        {
                            "rows": (event["row"], item),
                            "count": 0,
                            "lead": False,
                            "road": False,
                        },
                    )
                    entry["count"] += 1
                    if event["new"] == 1:
                        entry["lead"] = True
                    if not (
                        clean(event["row"], event["lap"])
                        and clean(item, event["lap"])
                    ):
                        entry["road"] = True
        battles = [
            entry
            for entry in pairs.values()
            if entry["count"] >= 2 and not entry["lead"]
        ]
        if battles:
            battle = max(battles, key=lambda entry: entry["count"])
            suffix = " on the road" if battle["road"] else ""
            expected = (
                f"{battle['rows'][0]['name']} and "
                f"{battle['rows'][1]['name']} swapped places "
                f"{recap._times(battle['count'])}{suffix}."
            )
            if expected not in lead:
                problems.append(f"{moto['label']} swap sentence")

    if night_changes:
        suffix = " on the road" if night_road else ""
        expected = (
            f"The lead changed hands {recap._times(night_changes)}{suffix} "
            "across the night."
        )
        if expected not in recap.text(ev):
            problems.append("overall lead changes")

    counts = {}
    rows = {}
    clean_led = {}
    total_laps = 0
    for moto in ev["motos"]:
        chart = recap.running_order(moto)
        for lap, order in enumerate(chart, 1):
            if not order:
                continue
            leader = order[0]
            key = leader.get("uid") or leader["name"]
            counts[key] = counts.get(key, 0) + 1
            rows[key] = leader
            clean_led[key] = clean_led.get(key, True) and clean(leader, lap)
            total_laps += 1
    if counts:
        key = max(counts, key=lambda item: (counts[item], rows[item]["name"].lower()))
        leader = rows[key]
        position = next(
            (entry["pos"] for entry in ev["overall"] if same(entry, leader)),
            None,
        )
        if (counts[key] >= 2 and position
                and not same(leader, ev["overall"][0])):
            suffix = " on the road" if not clean_led[key] else ""
            expected = (
                f"{leader['name']} led {recap._count(counts[key])} of the "
                f"{total_laps} laps{suffix} but finished "
                f"{recap._place(position)} overall."
            )
            if expected not in recap.text(ev):
                problems.append("overall laps led")

    return problems


for data_path in sorted(glob.glob(os.path.join(ROOT, "data", "2026-*.json"))):
    proven = json.load(open(data_path, encoding="utf-8"))
    problems = pass_problems(proven)
    check(f"every pass matches the lap chart ({os.path.basename(data_path)})",
          not problems, problems[:8])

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
check("limit asks for one week", len(CALLS) == 4, len(CALLS))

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
        text = section_reply(asked_for(payload)[1])
        body = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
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
    check("live endpoint used", len(Fake.calls) == 4, len(Fake.calls))
    stored = json.load(open(path2, encoding="utf-8")) if os.path.exists(path2) else {}
    check("live report text", "Kyle Jensen" in stored.get("text", ""))
finally:
    server.shutdown()
    server.server_close()

# 13a5. The inline position chart, drawn from the same lap chart.
chart_moto = lap_moto("Moto 1", [
    lap_row(1, "Ace", [100000, 200000, 300000]),
    lap_row(2, "Bo", [101000, 199000, 301000]),
    lap_row(3, "Cy", [102000, 202000, 303000]),
], 3)
chart_svg = build.position_chart(chart_moto)
check("chart is a figure",
      chart_svg.startswith('<figure class="chart">') and chart_svg.endswith("</figure>"),
      chart_svg[:80])
check("chart is one svg", chart_svg.count("<svg") == 1 and chart_svg.count("</svg>") == 1)
check("chart draws a line per rider", chart_svg.count("<polyline") == 3,
      chart_svg.count("<polyline"))
check("chart colours the winner", chart_svg.count('class="line p1"') == 1)
check("chart colours the runner-up", chart_svg.count('class="line p2"') == 1)
check("chart numbers every lap", chart_svg.count('class="axis-x"') == 3,
      chart_svg.count('class="axis-x"'))
check("chart numbers every position on both edges",
      chart_svg.count('class="axis-y') == 6, chart_svg.count('class="axis-y'))
check("chart describes itself",
      "running order by lap" in chart_svg and "Position 1 is at the top" in chart_svg)
check("a clean chart carries no road note",
      "on the road" not in chart_svg and "key-road" not in chart_svg,
      chart_svg[:200])
check("chart is deterministic", chart_svg == build.position_chart(chart_moto))


def chart_points(name):
    match = re.search(
        rf'<polyline class="line p\d+" points="([^"]+)">'
        rf"<title>#\d+ {re.escape(name)}:",
        chart_svg,
    )
    if not match:
        return []
    return [
        tuple(float(value) for value in pair.split(","))
        for pair in match.group(1).split()
    ]


ace_points = chart_points("Ace")
check("chart plots every lap", len(ace_points) == 3, ace_points)
check("chart runs left to right",
      len(ace_points) == 3
      and all(a[0] < b[0] for a, b in zip(ace_points, ace_points[1:])),
      ace_points)
check("chart starts at the first lap",
      bool(ace_points) and ace_points[0][0] == build.CHART_LEFT, ace_points)
check("chart ends at the final lap",
      bool(ace_points) and ace_points[-1][0] == build.CHART_W - build.CHART_RIGHT,
      ace_points)
check("chart puts the leader at the top",
      bool(ace_points) and ace_points[0][1] == build.CHART_TOP, ace_points)
check("chart drops the leader and brings them back",
      len(ace_points) == 3 and ace_points[0][1] == ace_points[2][1] < ace_points[1][1],
      ace_points)

gapped = lap_moto("Moto 1", [
    lap_row(1, "Ace", [100000, 200000, 300000]),
    lap_row(2, "Bo", [101000, 201000, 301000]),
    lap_row(3, "Cy", [102000, 202000, 302000]),
], 3)
gapped["results"][2]["lap_cum"] = [[1, 102000], [3, 302000]]
gapped_svg = build.position_chart(gapped)
check("a missing lap breaks the line", gapped_svg.count("<polyline") == 2,
      gapped_svg.count("<polyline"))
check("a missing lap keeps both crossings", gapped_svg.count('class="dot p3"') == 2,
      gapped_svg.count('class="dot p3"'))

penalty_chart = lap_moto("Moto 1", [
    lap_row(1, "Ace", [100000, 200000]),
    lap_row(2, "Bo", [99000, 199000], penalty=5000),
], 2)
penalty_svg = build.position_chart(penalty_chart)
penalty_line = re.search(r'<polyline class="line p1" points="([^"]+)">', penalty_svg)
penalty_last = (
    tuple(float(value) for value in penalty_line.group(1).split()[-1].split(","))
    if penalty_line
    else None
)
check("chart admits a penalty moved the winner down the road",
      "P2 on the road" in penalty_svg and "key-road" in penalty_svg,
      penalty_svg[:300])
check("chart keeps the road leader on the top row",
      penalty_last is not None and penalty_last[1] == build.CHART_H - build.CHART_BOTTOM,
      penalty_last)

stopped_chart = lap_moto("Moto 1", [
    lap_row(1, "Ace", [100000, 200000, 300000]),
    lap_row(2, "Bo", [101000, 201000, 301000]),
    lap_row(3, "Cy", [99000]),
], 3)
stopped_svg = build.position_chart(stopped_chart)
check("chart explains a top-three rider who stopped early",
      "P1 at their last lap" in stopped_svg and "key-road" in stopped_svg,
      stopped_svg[:300])

dropout_chart = lap_moto("Moto 1", [
    lap_row(1, "Ace", [100000, 200000, 300000]),
    lap_row(2, "Bo", [101000, 201000, 301000]),
    lap_row(3, "Cy", [102000, 202000, 302000]),
    lap_row(4, "Dee", [103000, 203000]),
], 3)
dropout_svg = build.position_chart(dropout_chart)
check("a stopped line is marked where it ends",
      dropout_svg.count('class="dot rest"') == 1,
      dropout_svg.count('class="dot rest"'))

check("a one-lap race draws no chart",
      build.position_chart(lap_moto("Moto 1", [lap_row(1, "Ace", [100000])], 1)) == "")
check("a one-rider field draws no chart",
      build.position_chart(
          lap_moto("Moto 1", [lap_row(1, "Ace", [100000, 200000])], 2)
      ) == "")

uncrossed = lap_moto("Moto 1", [
    lap_row(1, "Ace", [100000, 200000]),
    lap_row(2, "Bo", [101000, 201000]),
], 2)
for row in uncrossed["results"]:
    row["lap_cum"] = []
check("a moto without lap crossings draws no chart",
      build.position_chart(uncrossed) == "")

hostile_chart = lap_moto("Moto 1", [
    lap_row(1, "<script>alert(1)</script>", [100000, 200000]),
    lap_row(2, "Bo", [101000, 201000]),
], 2)
hostile_chart_svg = build.position_chart(hostile_chart)
check("chart escapes rider names",
      "<script>" not in hostile_chart_svg and "&lt;script&gt;" in hostile_chart_svg,
      hostile_chart_svg[:200])

moto_page = build.moto_section(event()["motos"][0])
check("chart sits after its table and before the notes",
      moto_page.index("</table>") < moto_page.index('<figure class="chart">')
      < moto_page.index("moto-extras"), moto_page[:120])

page_with_charts = build.render_event(event())
anchors = re.findall(r'aria-labelledby="([^"]+)"', page_with_charts)
check("week page draws a chart for every moto",
      page_with_charts.count('<figure class="chart">') == len(event()["motos"]) + 1,
      page_with_charts.count('<figure class="chart">'))
check("week page chart ids are unique", len(anchors) == len(set(anchors)), anchors)
check("chart labels itself for screen readers",
      all(f'id="{anchor}"' in page_with_charts for anchor in anchors), anchors)
check("week page carries a race log for every race",
      page_with_charts.count('<details class="race-log">') == len(event()["motos"]) + 1,
      page_with_charts.count('<details class="race-log">'))
check("race log shows a checkpoint pass",
      "7.476 to 10.445" in page_with_charts
      and "passed Daisy Baker | Spitfire" in page_with_charts)
check("race log names the lap being raced",
      '<span class="rl-when">lap 2</span> Daisy Baker | Spitfire passed Kyle Jensen for 3rd.'
      in page_with_charts)

moto_moments = build.key_moments(event()["motos"][0])
check("key moments name the holeshot",
      "<strong>Zach N x SpitFire</strong> took the holeshot." in moto_moments)
check("key moments name the lead change",
      "Tyler Mcguire | MF DOOM University took the lead on the opening lap at 10.445."
      in moto_moments)
check("key moments name the biggest mover", "Andy Hack came from 12th to 6th." in moto_moments)
check("key moments name the longest off",
      "ThisGuy95 went off for 22.5s on the opening lap." in moto_moments)
check("key moments are deterministic",
      moto_moments == build.key_moments(event()["motos"][0]))
check("a race without a replay has no key moments",
      build.key_moments(lap_moto("Moto 1", [lap_row(1, "Ace", [100000, 200000])], 2)) == "")
check("key moments put a penalised leader second",
      "crossed the line first, but a 7.1s penalty gave the win to Jcraig."
      in build.key_moments(event()["fun_race"]))
check("a lost lap is not called a long off",
      "726.3s" not in build.key_moments(event_for("2026-11-19")["fun_race"]))
check("a long lead-change list is compressed",
      "The lead changed hands eight times; the last two were"
      in build.key_moments(event_for("2026-11-12")["fun_race"]))
page_1119 = build.render_event(event_for("2026-11-19"))
check("a lost lap is not printed as a continuous off",
      "no checkpoint until 12:51.296" in page_1119
      and "went off the track to 12:51.296" not in page_1119)
lost_lap_digest = "\n".join(
    race_facts.race_digest(event_for("2026-11-19"), race)
    for race in race_facts.races(event_for("2026-11-19")))
check("the digest does not claim a lost lap as one off",
      "no checkpoint until 12:51.296"
      in lost_lap_digest)
check("a penalty win names the winner",
      "Doug Bauer | GWR won with a 4.9s penalty."
      in build.key_moments(event_for("2026-11-19")["fun_race"]))

for data_path in sorted(glob.glob(os.path.join(ROOT, "data", "2026-*.json"))):
    proven = json.load(open(data_path, encoding="utf-8"))
    problems = []
    for race in proven["motos"] + ([proven["fun_race"]] if proven.get("fun_race") else []):
        html = build.key_moments(race)
        for seconds in re.findall(r"went off for ([\d.]+)s", html):
            if float(seconds) > recap.MAX_OFF_SECONDS:
                problems.append(f"{race['label']} claims a {seconds}s off")
        if html.count("<li>") > 6:
            problems.append(f"{race['label']} has {html.count('<li>')} items")
        for item in re.findall(r"<li>(.*?)</li>", html):
            words = len(re.sub(r"<[^>]+>", "", item).split())
            if words > 60:
                problems.append(f"{race['label']} has a {words}-word item")
    check(f"key moments stay plausible and short ({os.path.basename(data_path)})",
          not problems, problems)

for data_path in sorted(glob.glob(os.path.join(ROOT, "data", "2026-*.json"))):
    proven = json.load(open(data_path, encoding="utf-8"))
    problems = []
    for moto in proven["motos"]:
        chart = build.position_chart(moto)
        if chart:
            if "None" in chart:
                problems.append(f"{moto['label']} blank")
            continue
        # A chart is absent only when the race is too small to draw one: one
        # lap, one rider, or no lap crossings (a backfilled week).  Restated
        # here from the data alone, so this gate never fails a good week.
        rows = [row for row in moto.get("results") or [] if row.get("pos")]
        crossed = any(row.get("lap_cum") for row in rows)
        if (moto.get("laps") or 0) > 1 and len(rows) > 1 and crossed:
            problems.append(f"{moto['label']} missing")
    check(f"every archived moto draws a sound chart ({os.path.basename(data_path)})",
          not problems, problems)

print(f"\n{PASS} checks passed")
if FAIL:
    print(f"{len(FAIL)} FAILED:")
    for line in FAIL:
        print(f"  - {line}")
    sys.exit(1)

"""Check the censor against the ways people write (and dodge) profanity.

Run from anywhere with ``py -3 tests/test_rules.py``; exits non-zero when a
check fails.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))

import censor  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BAD = [
    "fuck", "FUCK", "Fuck you", "f*ck", "f.u.c.k", "f u c k", "sh1t", "Sh!t",
    "b!tch", "bitch", "Bitches", "a$$", "ass", "Ass", "PUSSY", "D1ck", "Wh0re",
    "@sshole", "cunt", "tits", "cock", "pissed", "bastard", "douchebag",
    "motherfucker", "dumbass", "bullshit", "clusterfuck", "fuckface",
    "shithead", "assclown", "cocksucker", "cumshot", "n1gg3r", "faggot",
    "pr1ck", "twat", "wanker", "retarded", "shitting", "fucking", "fuckin",
    "goddamn", "son of a bitch", "Dick", "whore", "slut", "jackass", "badass",
    "Tallons tight little pussy", "xXx_Fuck_xXx", "TeamFuckRacing",
    "FuckLife", "ShitShow", "MrFuckinDude", "FuckAround MX", "xXxFuckxXx",
    "teamfuckracing", "fuk", "Fuk You", "fukn", "fck", "fckn", "fvck",
    "phuck", "fuckn", "shite", "goddam", "cumdump", "boobs", "b00bs",
    "skank", "minge", "fart", "turd", "boner", "fux0r", "sh¡t",
    "myass", "yourass", "hisass", "herass", "19Ass", "stupidass",
    "uglyass", "littleass", "fu\u0441k", "sh\u0456t",
]

GOOD = [
    "Tyler Mcguire", "MF DOOM University", "ball so hard university",
    "Spitfire", "Team HAVOC Racing", "StarryPinesMx",
    "Everglades GP of NewEndland", "CJ: Adams Acres Revamped", "OutBack MX",
    "Grass Valley MX", "Classic Motocross", "Bass Lake", "Peacock",
    "Scunthorpe", "Essex", "Sussex", "Dickinson", "Hancock",
    "Cocktail Racing", "Assassin Racing", "Massive", "Pass the buck",
    "Compass", "Harass", "Bypass", "Cassette", "Embassy", "Cummins",
    "Cucumber", "Analytics", "Titan", "Title", "Butter", "Scatter", "Assen",
    "455", "fc450(2018)", "20231", "EthanW", "Kyle Jensen", "Daisy Baker",
    "Andy Hack", "Josh Vanderhoof", "Jet", "plug.co", "MX Simulator",
    "Hitchcock", "Woodcock", "Babcock", "Wessex", "Titsworth", "Cassidy",
    "Bassett", "Massimo", "Assumpta", "Sexton", "cockpit",
    "Cocker Spaniel", "retardant", "Noah Karassy", "Karassy", "Fukushima",
    "Fukuoka", "retardation", "Cockermouth", "Cockfield", "Alcock",
    "Mycock", "Handcock", "Bass19", "Class250", "Massive450",
]

failures = 0
for text in BAD:
    out = censor.clean(text)
    masked = out != text
    # the original word must be gone from the masked output
    leaked = any(
        word in out.lower()
        for word in ("fuck", "shit", "bitch", "pussy", "ass", "dick", "cock",
                     "cunt", "twat", "wank", "whore", "slut", "fag", "nigg")
    )
    again = censor.clean(out) == out
    if not masked or leaked or not again:
        failures += 1
        print(f"FAIL {text!r} -> {out!r} masked={masked} leaked={leaked} idempotent={again}")

for text in GOOD:
    out = censor.clean(text)
    again = censor.clean(out) == out
    if out != text or not again:
        failures += 1
        print(f"FAIL {text!r} -> {out!r} idempotent={again}")

sample = {
    "overall": [{"name": "Tallons tight little pussy", "number": "455"}],
    "track": "Grass Valley MX",
    "laps": 5,
}
got = censor.deep(sample)
if got["overall"][0]["name"] != "Tallons tight little p****":
    failures += 1
    print(f"FAIL deep name: {got['overall'][0]['name']!r}")
if got["overall"][0]["number"] != "455" or got["track"] != "Grass Valley MX":
    failures += 1
    print(f"FAIL deep untouched fields: {got!r}")
if got["laps"] != 5:
    failures += 1
    print("FAIL deep int")

print(f"\n{len(BAD)} bad + {len(GOOD)} good + deep: {'all passed' if not failures else str(failures) + ' FAILURES'}")
for text in BAD:
    print(f"  {text!r:36} -> {censor.clean(text)!r}")
raise SystemExit(1 if failures else 0)

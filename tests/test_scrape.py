"""Checks for the race catalog walk in scraper/scrape.py.

Run from anywhere with ``py -3 tests/test_scrape.py``; exits non-zero when a
check fails. It makes no requests: the client and the parsed pages are stubs.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scraper"))

import mxsim  # noqa: E402
import scrape  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PASS = 0
FAIL = []


def check(name, condition, detail=""):
    global PASS
    if condition:
        PASS += 1
    else:
        FAIL.append(f"{name} :: {detail}")
        print(f"FAIL {name} :: {detail}")


def ref(race_id):
    return mxsim.RaceRef(
        race_id=race_id,
        path=f"/servers/elsinore.mxsimulator.com:19805/races/{race_id}.html",
        started_utc=race_id,
        laps=4,
        track="RedSandMXPark",
        riders=8,
    )


FRONT = [ref(race_id) for race_id in range(100, 80, -1)]
PAGES = {
    # The newest archive page repeats races the front page already lists.
    "pg0359.html": [ref(race_id) for race_id in range(100, 92, -1)],
    # The next page is the first one with races the catalog has not seen.
    "pg0358.html": [ref(race_id) for race_id in range(92, 60, -1)],
}
# Archive pages are listed oldest first, the same order the site uses.
ARCHIVE = ["pg0358.html", "pg0359.html"]


class FakeClient:
    def page(self, path):
        return path


def parse_list(path):
    return list(PAGES.get(path.rsplit("/", 1)[-1], FRONT))


def parse_history(path):
    if path.rsplit("/", 1)[-1] == "ch0003.html":
        return [(href, 0, 0) for href in ARCHIVE]
    return [("ch0003.html", 0, 0)]


REAL_LIST = mxsim.parse_race_list
REAL_HISTORY = mxsim.parse_history_links
mxsim.parse_race_list = parse_list
mxsim.parse_history_links = parse_history
try:
    catalog = scrape.Catalog(FakeClient(), "elsinore.mxsimulator.com:19805")
    check("the front page loads", len(catalog) == 20, len(catalog))

    # main() and collect_motos() read catalog[index] after more() returns True.
    index = len(catalog)
    grew = catalog.more()
    check("more() skips an archive page that only repeats the front page", grew)
    check("the catalog grew by the new races on the next page", len(catalog) == 40, len(catalog))
    try:
        next_id = catalog[index].race_id
    except IndexError as exc:
        next_id = None
        print(f"  catalog[{index}] raised {exc}")
    check("the next index is valid after more()", next_id == 80, next_id)
    check("more() reports the end of the archive", catalog.more() is False)
finally:
    mxsim.parse_race_list = REAL_LIST
    mxsim.parse_history_links = REAL_HISTORY

print(f"\n{PASS} checks passed, {len(FAIL)} failed.")
if FAIL:
    raise SystemExit(1)

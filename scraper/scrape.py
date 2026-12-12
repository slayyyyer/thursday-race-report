#!/usr/bin/env python3
"""Scrape the Elsinore server for this week's Track of the Week results.

The weekly event is three motos followed by a just-for-fun race that everyone
rides on a 125.  That all-125 race is used as the marker for the end of the
night: the three races immediately before it, on the same track and with the
same lap count, are the motos.

Usage:
    python scraper/scrape.py                 # newest event
    python scraper/scrape.py --weeks 4       # backfill four events
    python scraper/scrape.py --race-id 35878 # force the all-125 race
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone, tzinfo
from pathlib import Path

import censor
import llm_censor
import mxsim

DEFAULT_SERVER = "elsinore.mxsimulator.com:19805"
DEFAULT_TIMEZONE = "America/New_York"

MIN_125_RIDERS = 6      # the fun race is normally a near-full gate
MIN_MOTO_RIDERS = 4     # ignore practice races with one or two people
MAX_AGE_SECONDS = 3 * 3600  # motos are back-to-back; don't pair across days
MAX_GAPS = 2            # stray races we will look past between the motos
FORCED_RACE_PAGES = 8   # archive pages to load while looking for a forced race
MAX_RED_FLAGS = 2       # red-flagged races we will look past between the motos


# --------------------------------------------------------------------------- #
# Catalog of races, loaded on demand
# --------------------------------------------------------------------------- #

class Catalog:
    """Race listings for one server, newest first, extended on demand."""

    def __init__(self, client: "Client", server: str):
        self.client = client
        self.base = f"{mxsim.BASE_URL}/servers/{server}/"
        self.refs: list[mxsim.RaceRef] = mxsim.parse_race_list(client.page(self.base))

        self._archive_pages: list[str] = []
        groups = mxsim.parse_history_links(client.page(self.base))
        if groups:
            # The last "ch" page links to the per-period "pg" listings.
            newest_group = groups[-1][0]
            self._archive_pages = [
                href
                for href, _, _ in mxsim.parse_history_links(
                    client.page(self.base + newest_group)
                )
            ]
        self._loaded_pages = 0
        self._seen_ids = {ref.race_id for ref in self.refs}

    def __len__(self) -> int:
        return len(self.refs)

    def __getitem__(self, index: int) -> mxsim.RaceRef:
        return self.refs[index]

    def more(self) -> bool:
        """Load archive pages until one adds a race. False when exhausted.

        The newest archive page repeats whatever the front page already
        lists, so a single page can add nothing. Skipping those pages here
        keeps the promise that True means the catalog grew, which the main
        walk relies on when it reads ``catalog[index]``.
        """
        while self._loaded_pages < len(self._archive_pages):
            href = self._archive_pages[-1 - self._loaded_pages]
            self._loaded_pages += 1
            print(f"  + reading archive page {href}", file=sys.stderr)

            fresh = [
                ref
                for ref in mxsim.parse_race_list(self.client.page(self.base + href))
                if ref.race_id not in self._seen_ids
            ]
            if not fresh:
                continue
            self._seen_ids.update(ref.race_id for ref in fresh)
            merged = self.refs + fresh
            # Newest first, the order the rest of the file walks in.
            merged.sort(key=lambda item: (item.started_utc, item.race_id), reverse=True)
            self.refs = merged
            return True
        return False


class Client:
    def __init__(self, server: str):
        self.base = f"{mxsim.BASE_URL}/servers/{server}/"
        self._pages: dict[str, str] = {}
        self._races: dict[int, mxsim.Race] = {}

    def page(self, path_or_url: str) -> str:
        url = path_or_url if path_or_url.startswith("http") else mxsim.BASE_URL + path_or_url
        if url not in self._pages:
            self._pages[url] = mxsim.http_get(url)
        return self._pages[url]

    def race(self, ref: mxsim.RaceRef) -> mxsim.Race:
        if ref.race_id not in self._races:
            html = mxsim.http_get(ref.url)
            self._races[ref.race_id] = mxsim.parse_race_page(html, ref.race_id, ref.path)
        return self._races[ref.race_id]


# --------------------------------------------------------------------------- #
# Event detection
# --------------------------------------------------------------------------- #

def is_all_125(race: mxsim.Race, min_riders: int = MIN_125_RIDERS) -> bool:
    if len(race.players) < min_riders:
        return False
    return all("125" in (player.bike or "").lower() for player in race.players)


def collect_motos(
    catalog: Catalog,
    client: Client,
    marker: mxsim.Race,
    marker_index: int,
    count: int = 3,
) -> list[mxsim.Race]:
    """Walk back from the all-125 race and pick up the motos."""
    motos: list[mxsim.Race] = []
    index = marker_index + 1
    gaps = 0
    red_flags = 0

    # The motos normally run back to back, but a stray practice race can land
    # between them, so a couple of mismatches are tolerated before giving up.
    while len(motos) < count and gaps <= MAX_GAPS and red_flags <= MAX_RED_FLAGS:
        if index >= len(catalog):
            if not catalog.more():
                break
        candidate = catalog[index]
        index += 1

        if candidate.riders < MIN_MOTO_RIDERS or abs(candidate.laps) != marker.laps:
            gaps += 1
            continue
        if candidate.started_utc > marker.date:
            gaps += 1
            continue
        if marker.date - candidate.started_utc > MAX_AGE_SECONDS:
            break

        race = client.race(candidate)
        if race.dir != marker.dir or race.laps != marker.laps:
            gaps += 1
            continue
        mxsim.analyze(race)
        if race.red_flagged:
            print(f"  - stepping over red-flagged race {race.race_id}", file=sys.stderr)
            red_flags += 1
            continue
        motos.insert(0, race)
        print(
            f"  + using race {race.race_id} "
            f"({len(race.players)} riders, {race.laps} laps)",
            file=sys.stderr,
        )

    return motos


def build_event(
    marker: mxsim.Race,
    motos: list[mxsim.Race],
    server: str,
    tz: tzinfo,
    tz_name: str,
    *,
    remember: bool = True,
    ask: bool = True,
) -> dict:
    moto_rows = []
    for number, race in enumerate(motos, start=1):
        moto_rows.append(
            {
                "label": f"Moto {number}",
                "race_id": race.race_id,
                "url": race.url,
                "started_utc": _iso(race.date),
                "laps": race.laps,
                "entry": len(race.players),
                "results": mxsim.results(race),
                "play_by_play": mxsim.play_by_play(race),
            }
        )

    overall = mxsim.overall_standings([moto["results"] for moto in moto_rows])

    started = datetime.fromtimestamp(motos[0].date, tz)
    event = {
        "schema": 1,
        "slug": started.strftime("%Y-%m-%d"),
        "date_label": f"{started:%A, %B} {started.day}, {started.year}",
        "started_utc": _iso(motos[0].date),
        "started_local": started.isoformat(),
        "time_label": _clock(started),
        "timezone": tz_name,
        "server": server,
        "track": motos[0].longname,
        "track_dir": motos[0].dir,
        "laps": motos[0].laps,
        "riders": len(overall),
        "motos": moto_rows,
        "overall": overall,
        "fun_race": {
            "label": "All-125 race",
            "race_id": marker.race_id,
            "url": marker.url,
            "started_utc": _iso(marker.date),
            "laps": marker.laps,
            "entry": len(marker.players),
            "results": mxsim.results(marker),
            "play_by_play": mxsim.play_by_play(marker),
        },
    }
    # An optional LLM pass goes first, so it still sees the raw tag and its
    # cache stays keyed by what the player typed. It can only add masks.
    event = llm_censor.apply(event, remember=remember, ask=ask)
    # Rider tags and track names are player-chosen, so mask them before they
    # are written out or published.
    return censor.deep(event)


def _iso(stamp: int) -> str:
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(moment: datetime) -> str:
    hour = moment.strftime("%I").lstrip("0") or "12"
    return f"{hour}:{moment:%M %p} {moment.tzname()}"


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default=DEFAULT_SERVER, help=f"server host (default {DEFAULT_SERVER})")
    parser.add_argument("--weeks", type=int, default=1, help="how many recent events to build (default 1)")
    parser.add_argument("--race-id", type=int, help="force a race id to treat as the all-125 race")
    parser.add_argument(
        "--min-125-riders",
        type=int,
        default=MIN_125_RIDERS,
        help=f"riders needed in the all-125 race to use it as a marker (default {MIN_125_RIDERS})",
    )
    parser.add_argument("--timezone", default=DEFAULT_TIMEZONE, help=f"timezone for event dates (default {DEFAULT_TIMEZONE})")
    parser.add_argument("--data-dir", default="data", help="where the JSON results live (default data)")
    parser.add_argument(
        "--stale-days",
        type=float,
        # A Friday morning run that only finds last week's race sees an event
        # 7.48 days old, so the limit has to sit below that to ever fire.
        default=7.0,
        help="warn when the newest event found is older than this many days (default 7)",
    )
    parser.add_argument("--dry-run", action="store_true", help="scrape but do not write any files")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tz = mxsim.resolve_timezone(args.timezone)
    client = Client(args.server)
    data_dir = Path(args.data_dir)

    print(f"Reading race list for {args.server}", file=sys.stderr)
    catalog = Catalog(client, args.server)
    print(f"  {len(catalog)} races listed", file=sys.stderr)

    events: list[dict] = []
    seen_markers: set[int] = set()
    newest_race = 0
    index = 0

    while len(events) < args.weeks:
        if args.race_id and not seen_markers:
            ref = _find_ref(catalog, args.race_id)
            pages = 0
            while ref is None and pages < FORCED_RACE_PAGES and catalog.more():
                pages += 1
                ref = _find_ref(catalog, args.race_id)
            if ref is None:
                print(
                    f"Race {args.race_id} is not in the listings; fetching it directly.",
                    file=sys.stderr,
                )
                ref = mxsim.RaceRef(
                    race_id=args.race_id,
                    path=f"/servers/{args.server}/races/{args.race_id}.html",
                    started_utc=0,
                    laps=0,
                    track="",
                    riders=0,
                )
            index = catalog.refs.index(ref) if ref in catalog.refs else 0
        else:
            if index >= len(catalog):
                if not catalog.more():
                    break
            ref = catalog[index]
            index += 1

        # The listing already tells us the rider count, so races that cannot
        # possibly be the all-125 marker are skipped without a request.
        if not args.race_id and ref.riders < args.min_125_riders:
            continue

        marker = client.race(ref)
        if marker.date and not ref.started_utc:
            ref.started_utc = marker.date

        if args.race_id and marker.race_id == args.race_id:
            pass
        elif not is_all_125(marker, args.min_125_riders):
            continue
        elif marker.race_id in seen_markers:
            continue
        elif not marker.date:
            continue

        seen_markers.add(marker.race_id)
        # The log is public too, so it gets the same treatment as the pages.
        shown_dir = censor.clean(llm_censor.clean(marker.dir))
        print(
            f"\nAll-125 race: {marker.race_id} ({len(marker.players)} riders) "
            f"at {shown_dir}",
            file=sys.stderr,
        )

        if ref in catalog.refs:
            marker_index = catalog.refs.index(ref)
        else:
            # Forced race outside the listing: start at the first older race.
            marker_index = next(
                (
                    position
                    for position, other in enumerate(catalog.refs)
                    if other.started_utc < marker.date
                ),
                0,
            )
        motos = collect_motos(catalog, client, marker, marker_index)
        if len(motos) < 3:
            print(
                f"  ! only found {len(motos)} moto(s) before race {marker.race_id}",
                file=sys.stderr,
            )
            if args.race_id:
                # Never quietly publish a different week than the one asked for.
                print(
                    f"Race {args.race_id} does not look like an event night.",
                    file=sys.stderr,
                )
                return 1
            continue

        mxsim.analyze(marker)
        newest_race = max(newest_race, marker.date)
        event = build_event(
            marker,
            motos,
            args.server,
            tz,
            args.timezone,
            # A dry run writes nothing and asks the model nothing.
            remember=not args.dry_run,
            ask=not args.dry_run,
        )
        events.append(event)
        print(f"  = {event['slug']}: {event['track']}, {event['riders']} riders", file=sys.stderr)

        if args.race_id:
            break

    if not events:
        print(
            "No event found. The all-125 marker race may not have happened yet, "
            "or the page format changed.",
            file=sys.stderr,
        )
        return 1

    for event in events:
        path = data_dir / f"{event['slug']}.json"
        if args.dry_run:
            print(f"[dry run] would write {path}")
            continue
        data_dir.mkdir(parents=True, exist_ok=True)
        if path.exists():
            # Never let a smaller match overwrite a real event on the same date.
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous.get("riders", 0) > event["riders"]:
                print(
                    f"Keeping {path} ({previous['riders']} riders) "
                    f"instead of the {event['riders']}-rider match",
                    file=sys.stderr,
                )
                continue
        path.write_text(json.dumps(event, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {path}")

    print(f"\n{len(events)} event(s) ready.")

    if newest_race:
        age_days = (time.time() - newest_race) / 86400
        if age_days > args.stale_days:
            print(
                f"::warning::The newest race found is {age_days:.1f} days old "
                f"(limit {args.stale_days:g}). The site keeps showing the last good "
                "event; check the server or pass --race-id / --min-125-riders."
            )
    return 0


def _find_ref(catalog: Catalog, race_id: int) -> mxsim.RaceRef | None:
    """Locate a race in the races we already listed (no deep archive walk)."""
    for ref in catalog.refs:
        if ref.race_id == race_id:
            return ref
    return None


if __name__ == "__main__":
    raise SystemExit(main())

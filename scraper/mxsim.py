"""Read MX Simulator server results and turn them into standings.

Each race page on servers.mxsimulator.com embeds a ``resultslines`` array that
the site's own ``racestats.js`` decodes in the browser.  Checkpoint timings are
integer ticks at 128 ticks per second.  The position / penalty / lap arithmetic
below is a port of that client code, so the standings we publish agree with what
the server's results page shows.

Nothing here needs a browser or any third-party package.
"""

from __future__ import annotations

import gzip
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

STEPS_PER_SECOND = 128
BASE_URL = "https://servers.mxsimulator.com"
USER_AGENT = "thursday-race-report/1.0 (GitHub Actions results scraper)"


# --------------------------------------------------------------------------- #
# Time zones
# --------------------------------------------------------------------------- #

class USEastern(tzinfo):
    """America/New_York from the built-in US daylight-saving rules.

    Windows ships no IANA time zone database, so ``zoneinfo`` needs the
    ``tzdata`` package there.  The Thursday races are always US Eastern, so this
    small fallback keeps the scraper dependency-free on every platform.
    """

    _STANDARD = timedelta(hours=-5)
    _DAYLIGHT = timedelta(hours=-4)

    @staticmethod
    def _nth_sunday(year: int, month: int, nth: int) -> date:
        first = date(year, month, 1)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (nth - 1))

    def _in_daylight_time(self, moment: datetime | None) -> bool:
        if moment is None:
            return False
        naive = moment.replace(tzinfo=None)
        start = datetime.combine(self._nth_sunday(naive.year, 3, 2), datetime.min.time()) + timedelta(hours=2)
        end = datetime.combine(self._nth_sunday(naive.year, 11, 1), datetime.min.time()) + timedelta(hours=2)
        return start <= naive < end

    def utcoffset(self, moment: datetime | None) -> timedelta:
        return self._DAYLIGHT if self._in_daylight_time(moment) else self._STANDARD

    def dst(self, moment: datetime | None) -> timedelta:
        return timedelta(hours=1) if self._in_daylight_time(moment) else timedelta(0)

    def tzname(self, moment: datetime | None) -> str:
        return "EDT" if self._in_daylight_time(moment) else "EST"


def resolve_timezone(name: str) -> tzinfo:
    """Look up a time zone, falling back to bundled US Eastern rules."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        if name in {"America/New_York", "US/Eastern", "EST5EDT"}:
            return USEastern()
        raise SystemExit(
            f"Unknown time zone {name!r} and no time zone database is installed.\n"
            "Install the 'tzdata' package (pip install tzdata) or pass "
            "--timezone America/New_York."
        )


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

def http_get(url: str, *, retries: int = 3, timeout: float = 20.0) -> str:
    """Fetch a page as text, retrying transient network errors."""
    last: Exception | None = None
    for attempt in range(retries):
        request = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Encoding": "identity",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                if response.headers.get("Content-Encoding", "").lower() == "gzip":
                    body = gzip.decompress(body)
                return body.decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed: {last}")


# --------------------------------------------------------------------------- #
# Race lists (server index, history pages)
# --------------------------------------------------------------------------- #

@dataclass
class RaceRef:
    """One row of a race listing: enough to decide whether to fetch the page."""

    race_id: int
    path: str
    started_utc: int
    laps: int
    track: str
    riders: int

    @property
    def url(self) -> str:
        return BASE_URL + self.path


_ROW_RE = re.compile(
    r'<A\s+HREF="(/servers/[^"]+/races/(\d+)\.html)">.*?'
    r"<NOSCRIPT>([^<]+)</NOSCRIPT>.*?</A>\s*</TD>\s*<TD>(.*?)</TD>",
    re.S | re.I,
)

_DESC_RE = re.compile(
    r"^(?:(\d+)\s*min,\s*)?(\d+)\s*L\s+at\s+(.*?)\s*\((\d+)\s+riders?\)\s*$",
    re.I,
)

_HISTORY_RE = re.compile(
    r'<A\s+HREF="((?:ch|pg)\d+\.html)">.*?<NOSCRIPT>([^<]+)</NOSCRIPT>.*?'
    r"<NOSCRIPT>([^<]+)</NOSCRIPT>",
    re.S | re.I,
)


def _parse_date(text: str) -> int:
    text = " ".join(text.split())
    for fmt in ("%Y-%m-%d %H:%M UTC", "%Y-%m-%d %H:%M"):
        try:
            stamp = datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
            return int(stamp.timestamp())
        except ValueError:
            continue
    return 0


def parse_race_list(html: str) -> list[RaceRef]:
    """Pull every race row out of a listing page (newest first)."""
    refs: list[RaceRef] = []
    for path, race_id, date_text, description in _ROW_RE.findall(html):
        description = re.sub(r"<[^>]+>", " ", description)
        description = " ".join(description.split())
        laps, riders, track = 0, 0, description
        match = _DESC_RE.match(description)
        if match:
            minutes = match.group(1)
            laps = int(match.group(2))
            track = match.group(3).strip()
            riders = int(match.group(4))
            if minutes:  # timed race: reported as "N min, M laps"
                laps = -laps  # negated so callers can tell it was a timed race
        refs.append(
            RaceRef(
                race_id=int(race_id),
                path=path,
                started_utc=_parse_date(date_text),
                laps=laps,
                track=track,
                riders=riders,
            )
        )
    refs.sort(key=lambda r: (r.started_utc, r.race_id), reverse=True)
    return refs


def parse_history_links(html: str) -> list[tuple[str, int, int]]:
    """Return [(href, start, end)] for the ch*/pg* archive pages."""
    links = []
    for href, start, end in _HISTORY_RE.findall(html):
        links.append((href, _parse_date(start), _parse_date(end)))
    links.sort(key=lambda item: (item[2], item[0]))
    return links


# --------------------------------------------------------------------------- #
# Race pages
# --------------------------------------------------------------------------- #

@dataclass
class Player:
    slot: int
    uid: str
    number: str
    bike: str
    name: str
    times: dict[int, int] = field(default_factory=dict)
    penalty_ticks: int = 0


@dataclass
class Race:
    race_id: int
    path: str
    dir: str
    longname: str
    firstlap: int
    normallap: int
    laps: int
    starttime: int
    time: int
    date: int
    players: list[Player]
    holeshot_index: int = 1
    firstcheckeredtime: int = 0
    order: list[dict] = field(default_factory=list)
    analyzed: bool = False

    @property
    def url(self) -> str:
        return BASE_URL + self.path

    @property
    def red_flagged(self) -> bool:
        return self.firstcheckeredtime == 0


def _read_results_lines(html: str) -> list[str]:
    marker = "resultslines=["
    start = html.find(marker)
    if start < 0:
        raise ValueError("page has no resultslines block")
    start += len(marker)
    end = html.find("print_race_analysis", start)
    if end < 0:
        end = html.find("]", start)
    block = html[start:end].rsplit("]", 1)[0]

    lines: list[str] = []
    for raw in block.split("\n"):
        text = raw.strip()
        if text.endswith(","):
            text = text[:-1]
        text = text.strip()
        if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
            text = text[1:-1]
        text = text.replace('\\"', '"').replace("\\\\", "\\")
        lines.append(text)
    return lines


def parse_race_page(html: str, race_id: int, path: str) -> Race:
    """Decode one race page's embedded results data."""
    meta: dict[str, str] = {}
    players: dict[int, Player] = {}
    stage = "meta"
    slot = -1

    for line in _read_results_lines(html):
        if not line:
            break
        if stage == "meta":
            if line == "players:":
                stage = "players"
            elif "=" in line:
                key, value = line.split("=", 1)
                meta[key] = value
        elif stage == "players":
            if line == "times:":
                stage = "times"
            elif "=" in line:
                key, value = line.split("=", 1)
                if key == "slot":
                    slot = int(value)
                    players[slot] = Player(slot=slot, uid="0", number="", bike="", name="")
                elif slot >= 0 and key in {"uid", "number", "bike", "name"}:
                    setattr(players[slot], key, value)
        else:  # times
            parts = line.split(" ")
            if len(parts) != 3:
                raise ValueError(f"bad timing row: {line!r}")
            player_slot, index, ticks = (int(part) for part in parts)
            if player_slot not in players:
                raise ValueError(f"timing row for unknown slot {player_slot}")
            players[player_slot].times[index] = ticks

    required = ("firstlap", "normallap", "laps", "starttime", "date")
    for key in required:
        if key not in meta:
            raise ValueError(f"race {race_id} is missing {key!r}")

    return Race(
        race_id=race_id,
        path=path,
        dir=meta.get("dir", "unknown"),
        longname=meta.get("longname", meta.get("dir", "unknown")),
        firstlap=int(meta["firstlap"]),
        normallap=int(meta["normallap"]),
        laps=int(meta["laps"]),
        starttime=int(meta["starttime"]),
        time=int(meta.get("time", 0) or 0),
        date=int(meta["date"]),
        players=[players[key] for key in sorted(players)],
        holeshot_index=int(meta.get("holeshotindex", 1) or 1),
    )


# --------------------------------------------------------------------------- #
# Timing / position arithmetic (port of racestats.js)
# --------------------------------------------------------------------------- #

def lap_to_timeidx(race: Race, lap: int) -> int:
    if lap == 0:
        return 0
    return race.firstlap + race.normallap * (lap - 1) - 1


def position_to_lap(race: Race, position: int) -> int:
    if position < race.firstlap:
        return 0
    return 1 + (position - race.firstlap) // race.normallap


def _wrap_timing_position(race: Race, index: int) -> int:
    if index < race.firstlap:
        return index
    return race.firstlap + (index - race.firstlap) % race.normallap


def _section_time(times: dict[int, int], start: int, end: int) -> int:
    for index in range(max(start, 0), end + 1):
        if index not in times:
            return -1
    return times[end] - (0 if start < 0 else times[start])


def _average_section_time(race: Race, times: dict[int, int], start: int, end: int) -> int:
    if start < race.firstlap:
        return _section_time(times, start, end)

    total = 0
    count = 0
    index = _wrap_timing_position(race, start)
    span = end - start
    while index + span < _length(times):
        section = _section_time(times, index, index + span)
        if section >= 0:
            total += section
            count += 1
        index += race.normallap
    if count == 0:
        return -1
    return total // count


def _length(times: dict[int, int]) -> int:
    return max(times) + 1 if times else 0


def _baseline_section_time(race: Race, start: int, end: int) -> int:
    total = 0
    count = 0
    for player in race.players:
        section = _average_section_time(race, player.times, start, end)
        if section >= 0:
            total += section
            count += 1
    if count == 0:
        return 60 * STEPS_PER_SECOND
    return total // count


def _cutting_penalty(race: Race, player: Player) -> int:
    """Penalise checkpoint runs a rider skipped, as the server page does."""
    times = player.times
    penalty = 0
    skipped = 0
    previous = 0

    for index in range(_length(times)):
        if index not in times:
            skipped += 1
            continue
        current = times[index]
        if skipped > 0:
            baseline = _baseline_section_time(race, index - skipped - 1, index)
            penalty += max(baseline + STEPS_PER_SECOND - (current - previous), 0)
            skipped = 0
        previous = current
    return penalty


def lap_time(race: Race, times: dict[int, int], lap: int) -> int:
    last_lap = position_to_lap(race, _length(times))
    if lap < 0:
        lap = last_lap
    if lap < 1 or lap > last_lap:
        return 0
    start_index = lap_to_timeidx(race, lap - 1)
    end_index = lap_to_timeidx(race, lap)
    if start_index not in times or end_index not in times:
        return 0
    start = race.starttime if lap == 1 else times[start_index]
    return times[end_index] - start


def lap_without_cuts(race: Race, times: dict[int, int], lap: int) -> bool:
    start = lap_to_timeidx(race, lap - 1)
    end = lap_to_timeidx(race, lap)
    return all(index in times for index in range(start, end + 1))


def best_lap(race: Race, times: dict[int, int], *, clean_only: bool) -> int:
    laps = position_to_lap(race, _length(times))
    if laps < 2:
        return 0
    best = 2
    for lap in range(3, laps + 1):
        best_time = lap_time(race, times, best)
        candidate = lap_time(race, times, lap)
        if clean_only:
            if not lap_without_cuts(race, times, lap):
                continue
            if not lap_without_cuts(race, times, best):
                best_time = 0
        if best_time == 0 or (candidate != 0 and candidate < best_time):
            best = lap
    if clean_only and not lap_without_cuts(race, times, best):
        return 0
    return best


def _best_time_to_lap(race: Race, lap: int) -> int:
    index = lap_to_timeidx(race, lap)
    best = 0
    for player in race.players:
        if index not in player.times:
            continue
        value = player.times[index]
        if best == 0 or value < best:
            best = value
    return best


def _first_checkered_time(race: Race) -> int:
    best = 0
    laps = 0

    if race.time > 0:
        laps = 1
        while True:
            crossing = _best_time_to_lap(race, laps)
            if crossing == 0:
                return 0
            if crossing >= race.time + race.starttime:
                break
            laps += 1

    laps += race.laps

    for player in race.players:
        if position_to_lap(race, _length(player.times)) < laps:
            continue
        index = lap_to_timeidx(race, laps)
        if index not in player.times:
            continue
        value = player.times[index]
        if best == 0 or value < best:
            best = value
    return best


def _remove_lagger_bonus_laps(race: Race) -> None:
    checkered = race.firstcheckeredtime
    if checkered == 0:
        return
    for player in race.players:
        times = player.times
        laps = position_to_lap(race, _length(times))
        for lap in range(1, laps + 1):
            index = lap_to_timeidx(race, lap)
            if index in times and times[index] > checkered and _length(times) > index + 1:
                for key in [key for key in times if key > index]:
                    del times[key]


def analyze(race: Race) -> Race:
    """Fill in finishing order, penalties and best laps for a race.

    Trims lagger bonus laps, so it must only ever run once per race.
    """
    if race.analyzed:
        return race

    race.firstcheckeredtime = _first_checkered_time(race)
    _remove_lagger_bonus_laps(race)

    order = []
    for index, player in enumerate(race.players):
        times = player.times
        position = lap_to_timeidx(race, position_to_lap(race, _length(times))) + 1
        total = race.starttime if position <= 1 else times.get(position - 1, race.starttime)

        penalty = _cutting_penalty(race, player)
        player.penalty_ticks = penalty
        best = best_lap(race, times, clean_only=False)
        if best >= 2:
            best_time = lap_time(race, times, best)
            while penalty > best_time and position > race.firstlap:
                penalty -= best_time
                position -= race.normallap
        order.append({"index": index, "position": position, "time": total + penalty})

    order.sort(key=lambda item: (-item["position"], item["time"]))
    race.order = order
    race.analyzed = True
    return race


# --------------------------------------------------------------------------- #
# Results shaped for the site
# --------------------------------------------------------------------------- #

def to_ms(ticks: int) -> int:
    return int(ticks * 1000 / STEPS_PER_SECOND)


def results(race: Race) -> list[dict]:
    """Finishing order with lap times and penalties, ready for JSON."""
    if not race.order:
        analyze(race)

    rows: list[dict] = []
    winner_laps = 0
    winner_ms = 0

    for rank, item in enumerate(race.order, start=1):
        player = race.players[item["index"]]
        laps_done = position_to_lap(race, item["position"])
        total_ms = to_ms(item["time"] - race.starttime)
        penalty_ms = to_ms(player.penalty_ticks)

        # A lap with a missing checkpoint is not a valid lap time, so a rider
        # with no clean lap simply has no best lap -- same as the server page.
        best = best_lap(race, player.times, clean_only=True)
        best_ms = to_ms(lap_time(race, player.times, best)) if best else None

        lap_times = []
        for lap in range(2, laps_done + 1):
            if lap_without_cuts(race, player.times, lap):
                ticks = lap_time(race, player.times, lap)
                if ticks:
                    lap_times.append((lap, to_ms(ticks)))

        # Elapsed race time at every lap crossing, cut or clean.  Unlike
        # lap_times this keeps laps that skipped a checkpoint, so the order
        # riders ran on each lap can be rebuilt from it.
        lap_cum = []
        for lap in range(1, laps_done + 1):
            index = lap_to_timeidx(race, lap)
            if index in player.times:
                lap_cum.append((lap, to_ms(player.times[index] - race.starttime)))

        if rank == 1:
            winner_laps, winner_ms = laps_done, total_ms

        rows.append(
            {
                "pos": rank,
                "uid": player.uid,
                "number": player.number.strip(),
                "name": " ".join(player.name.split()),
                "bike": player.bike.strip(),
                "laps": laps_done,
                "total_ms": total_ms,
                "penalty_ms": penalty_ms,
                "best_lap": best if best_ms else None,
                "best_ms": best_ms,
                "lap_times": lap_times,
                "lap_cum": lap_cum,
            }
        )

    for row in rows:
        if row["laps"] == 0:
            row["gap_ms"] = None
        elif row["laps"] < winner_laps:
            row["gap_ms"] = None
            row["laps_down"] = winner_laps - row["laps"]
        else:
            row["gap_ms"] = row["total_ms"] - winner_ms
    return rows


def _order_at(race: Race, index: int) -> list[Player]:
    """The riders at one checkpoint, in track order."""
    rows = [
        (player.times[index], player.slot)
        for player in race.players
        if index in player.times
    ]
    rows.sort()
    by_slot = {player.slot: player for player in race.players}
    return [by_slot[slot] for _, slot in rows]


def _next_checkpoint(times: dict[int, int], index: int) -> int | None:
    for key in range(index, max(times) + 1 if times else 0):
        if key in times and times[key] > 0:
            return times[key]
    return None


def play_by_play(race: Race) -> dict:
    """The race as the server page's own Play by Play prints it.

    The page keeps a time for every checkpoint, not just every lap, and
    ``racestats.js`` replays those into holeshot, passes and off-track
    excursions.  ``Player.times`` already holds the checkpoints, so this is
    the same replay in Python; it is what lets a rider's opening lap be told
    from fact instead of inferred from the end of the lap.
    """
    if not race.analyzed:
        analyze(race)

    holeshot_index = race.holeshot_index or 1
    holeshot = _order_at(race, holeshot_index)
    events: list[dict] = []
    merged: dict[tuple[int, int, int], dict] = {}

    for player in race.players:
        times = player.times
        for index in range(max(times) + 1 if times else 0):
            if index <= holeshot_index:
                continue
            before = times.get(index - 1, -1)
            after = times.get(index, -1)

            if after < 0 and before >= 0:
                until = _next_checkpoint(times, index)
                events.append(
                    {
                        "type": "off",
                        "lap": position_to_lap(race, index + 1),
                        "ms": to_ms(before - race.starttime),
                        "rider": " ".join(player.name.split()),
                        "until_ms": (
                            to_ms(until - race.starttime) if until is not None else None
                        ),
                    }
                )

            if before < 0 or after < 0:
                continue

            position = None
            for place, rider in enumerate(_order_at(race, index), start=1):
                if rider.slot == player.slot:
                    position = place
                    break

            for other in race.players:
                other_times = other.times
                if index - 1 not in other_times or index not in other_times:
                    continue
                was = other_times[index - 1]
                now = other_times[index]
                if was < 0 or now < 0 or not (was < before and now >= after):
                    continue
                key = (before, after, player.slot)
                event = merged.get(key)
                if event is None:
                    event = {
                        "type": "pass",
                        "lap": position_to_lap(race, index + 1),
                        "from_ms": to_ms(before - race.starttime),
                        "ms": to_ms(after - race.starttime),
                        "rider": " ".join(player.name.split()),
                        "others": [],
                        "pos": position,
                    }
                    merged[key] = event
                    events.append(event)
                event["others"].append(" ".join(other.name.split()))

    events.sort(key=lambda event: (event["ms"], event["rider"]))
    return {
        "holeshot": " ".join(holeshot[0].name.split()) if holeshot else None,
        "start": [" ".join(player.name.split()) for player in holeshot],
        "events": events,
    }


def overall_standings(motos: list[list[dict]]) -> list[dict]:
    """Combine motos the way the forum results do: lowest sum of finishes.

    A rider who skipped a moto is scored one place behind that moto's field,
    matching how the official post lists non-starters.
    """
    table: dict[str, dict] = {}
    fields = [len(moto) for moto in motos]

    for moto_index, moto in enumerate(motos):
        for row in moto:
            entry = table.get(row["uid"])
            if entry is None:
                entry = {
                    "uid": row["uid"],
                    "number": row["number"],
                    "name": row["name"],
                    "bike": row["bike"],
                    "moto_positions": [None] * len(motos),
                }
                table[row["uid"]] = entry
            entry["moto_positions"][moto_index] = row["pos"]
            # keep the freshest number/name (a rider may change either mid-season)
            entry["number"] = row["number"] or entry["number"]
            entry["name"] = row["name"] or entry["name"]
            entry["bike"] = row["bike"] or entry["bike"]

    standings = []
    for entry in table.values():
        positions = entry["moto_positions"]
        for moto_index, position in enumerate(positions):
            if position is None:
                # one place behind that moto's field, like the official results post
                positions[moto_index] = fields[moto_index] + 1
        entry["total"] = sum(positions)
        entry["best"] = min(positions)
        entry["last"] = positions[-1]
        standings.append(entry)

    standings.sort(key=lambda item: (item["total"], item["last"], item["best"], item["name"].lower()))
    for rank, entry in enumerate(standings, start=1):
        entry["pos"] = rank
    return standings

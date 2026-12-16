#!/usr/bin/env python3
"""What the model is told about one race.

The report is written a race at a time, so each request can carry the whole
race: every rider's bike, start, laps, consistency and rivals, and every pass
and off in the checkpoint log. A short summary of the night goes with it so a
section can place its race without guessing about the others.

Everything here is arithmetic on the stored event. Counts, gaps and ranks are
worked out in code because a model asked to count passes will get some wrong.
"""

from __future__ import annotations

import re
import statistics

import recap

# Anything printed to the millisecond: "2:12.257", "11.211", "71.656".
CLOCK = re.compile(r"(?<![\d.:])(?:(\d+):(\d{2})\.(\d{3})|(\d+)\.(\d{3}))(?![\d:]|\.\d)")


def fmt_time(ms: int) -> str:
    minutes, rest = divmod(int(ms), 60_000)
    seconds, millis = divmod(rest, 1000)
    return f"{minutes}:{seconds:02d}.{millis:03d}" if minutes else f"{seconds}.{millis:03d}"


def one_line(value: object) -> str:
    """Player-typed text is single-line in the digest, whatever it held."""
    return " ".join(str(value).split())


def races(event: dict) -> list[dict]:
    """The motos in order, then the all-125 race."""
    found = list(event.get("motos") or [])
    if event.get("fun_race"):
        found.append(event["fun_race"])
    return found


def clock_times(text: str) -> dict[int, str]:
    """Every millisecond time in ``text``, as ``{ms: how it was written}``.

    "1:11.656" and "71.656" are the same time, so they share a key.
    """
    found: dict[int, str] = {}
    for match in CLOCK.finditer(text):
        minutes, seconds, millis, whole, part = match.groups()
        if minutes is not None:
            ms = int(minutes) * 60_000 + int(seconds) * 1000 + int(millis)
        else:
            ms = int(whole) * 1000 + int(part)
        found.setdefault(ms, match.group(0))
    return found


def _lap_durations(row: dict) -> list[tuple[int, int]]:
    """Elapsed time on each lap crossed, cut laps included."""
    laps, before = [], 0
    for lap, total in sorted(row.get("lap_cum") or []):
        laps.append((lap, total - before))
        before = total
    return laps


def consistency(row: dict) -> float | None:
    """Standard deviation of the laps after the first, in seconds.

    The opening lap includes the start, so it is left out. This is the same
    figure the server's stats page gives.
    """
    laps = [ms / 1000 for lap, ms in _lap_durations(row) if lap > 1]
    return statistics.pstdev(laps) if len(laps) > 1 else None


def _passes(race: dict) -> list[dict]:
    events = (race.get("play_by_play") or {}).get("events") or []
    return [event for event in events if event.get("type") == "pass"]


def _rivals(race: dict, name: str) -> dict[str, list[int]]:
    """``{other: [times name passed them, times they passed name]}``."""
    found: dict[str, list[int]] = {}
    for move in _passes(race):
        others = move.get("others") or []
        if move.get("rider") == name:
            for other in others:
                found.setdefault(other, [0, 0])[0] += 1
        elif name in others:
            found.setdefault(move["rider"], [0, 0])[1] += 1
    return found


def lead_changes(race: dict) -> list[dict]:
    """Each checkpoint pass that put a new rider in front."""
    start = (race.get("play_by_play") or {}).get("start") or []
    leader = start[0] if start else None
    changes = []
    for move in _passes(race):
        if move.get("pos") == 1 and move.get("rider") != leader:
            leader = move["rider"]
            changes.append(move)
    return changes


def night_summary(event: dict) -> str:
    """The shape of the whole night, in a few lines."""
    lines = [
        f"{one_line(event.get('date_label', ''))} - {one_line(event.get('track', ''))} - "
        f"{event.get('laps')} laps, {event.get('riders')} riders",
        "",
        "Overall standings (position, rider, moto finishes, position sum):",
    ]
    for row in event.get("overall") or []:
        finishes = "/".join(str(pos) for pos in row["moto_positions"])
        lines.append(f"{row['pos']}. {one_line(row['name'])} - {finishes} - {row['total']}")

    lines.append("")
    best = None
    for race in races(event):
        rows = race.get("results") or []
        if not rows:
            continue
        line = f"{race['label']}: won by {one_line(rows[0]['name'])}"
        if len(rows) > 1 and rows[1].get("laps") and (rows[1].get("gap_ms") or 0) > 0:
            line += f", {fmt_time(rows[1]['gap_ms'])} ahead of {one_line(rows[1]['name'])}"
        timed = [row for row in rows if row.get("best_ms")]
        if timed:
            quick = min(timed, key=lambda row: row["best_ms"])
            line += (
                f"; quickest lap {fmt_time(quick['best_ms'])} by {one_line(quick['name'])}"
            )
            if race is not event.get("fun_race") and (
                best is None or quick["best_ms"] < best[0]["best_ms"]
            ):
                best = (quick, race)
        lines.append(line + ".")
    if best:
        row, race = best
        lines.append(
            f"Fastest lap of the three motos: {fmt_time(row['best_ms'])} by "
            f"{one_line(row['name'])} on lap {row.get('best_lap')} of {race['label']}."
        )
    return "\n".join(lines)


def _finish_line(row: dict, race: dict, following: dict | None) -> str:
    laps, total = row.get("laps") or 0, race.get("laps") or 0
    if not laps:
        return "did not complete a lap (DNF)"
    if laps < total:
        return f"completed {laps} of {total} laps"
    line = f"finished in {fmt_time(row['total_ms'])}" if row.get("total_ms") else "finished"
    if row.get("pos") == 1:
        line += ", the winner"
    elif (row.get("gap_ms") or 0) > 0:
        line += f", {fmt_time(row['gap_ms'])} behind the winner"
    if (
        following
        and following.get("laps") == total
        and following.get("total_ms")
        and row.get("total_ms")
        and following["total_ms"] > row["total_ms"]
    ):
        line += (
            f" and {fmt_time(following['total_ms'] - row['total_ms'])} ahead of "
            f"{one_line(following['name'])}"
        )
    return line


def _rider_card(row: dict, race: dict, following: dict | None, ranks: dict) -> list[str]:
    note = race.get("play_by_play") or {}
    start = note.get("start") or []
    name = row["name"]
    lines = [f"{row['pos']}. {one_line(name)}"]

    def add(text: str) -> None:
        lines.append(f"   - {text}")

    bike = recap._bike(row.get("bike"))
    if bike:
        add(f"bike: {one_line(bike)}")
    if name in start:
        add(f"start: {recap._ordinal(start.index(name) + 1)} of {len(start)}")
    add(f"result: {_finish_line(row, race, following)}")
    penalty = row.get("penalty_ms") or 0
    add(f"penalty: {fmt_time(penalty)} seconds" if penalty >= 100 else "penalty: none")

    places = ranks["places"].get(name) or []
    if places:
        add(
            "place at the end of each lap, on the road before penalties: "
            + ", ".join(str(place) for place in places)
        )
    road = ranks["road"].get(name)
    if road and road != row["pos"]:
        add(
            f"crossed the line {recap._ordinal(road)} on the road; penalties made it "
            f"{recap._ordinal(row['pos'])}"
        )

    if row.get("best_ms"):
        rank = ranks["best"].index(row["best_ms"]) + 1
        add(
            f"best lap: {fmt_time(row['best_ms'])} on lap {row.get('best_lap')}, "
            f"{recap._ordinal(rank)} quickest of {len(ranks['best'])} riders"
        )
    laps = _lap_durations(row)
    if laps:
        add("lap times: " + ", ".join(f"lap {lap} {fmt_time(ms)}" for lap, ms in laps))
    spread = ranks["spread"].get(name)
    if spread is not None:
        order = sorted(ranks["spread"].values())
        add(
            f"consistency: {spread:.3f} seconds standard deviation after lap 1, "
            f"{recap._ordinal(order.index(spread) + 1)} most consistent of {len(order)}"
        )

    rivals = _rivals(race, name)
    if rivals:
        made = sum(1 for move in _passes(race) if move.get("rider") == name)
        lost = sum(1 for move in _passes(race) if name in (move.get("others") or []))
        add(f"made {made} passes; was passed {lost} times")
        # The riders someone raced are the ones they traded places with, so
        # a one-way pass is left to the log unless there is nothing closer.
        close = sorted(
            rivals.items(), key=lambda item: (-min(item[1]), -sum(item[1]), item[0])
        )[:4]
        add(
            "raced closest with: "
            + "; ".join(
                f"{one_line(other)} (passed them {won}, passed by them {gave})"
                for other, (won, gave) in close
            )
        )
    offs = [
        event
        for event in note.get("events") or []
        if event.get("type") == "off" and event.get("rider") == name
    ]
    if offs:
        add(f"went off the track: {recap.times_word(len(offs))}")
    return lines


def race_log(race: dict) -> list[str]:
    """Every pass and off in the race, in order."""
    lines = []
    laps = race.get("laps") or 0
    events = (race.get("play_by_play") or {}).get("events") or []
    for event in sorted(events, key=lambda item: item.get("ms") or 0):
        when = recap.stage_name(event.get("lap") or 0, laps)
        rider = one_line(event.get("rider", ""))
        if event.get("type") == "pass":
            others = " and ".join(one_line(name) for name in event.get("others") or [])
            place = event.get("pos")
            lines.append(
                f"{fmt_time(event['ms'])} ({when}): {rider} passed {others} for "
                f"{recap._ordinal(place) if place else 'a place'}."
            )
        elif event.get("type") == "off":
            tail = ""
            seconds = recap.off_seconds(event)
            if seconds is not None:
                tail = f" for {fmt_time(event['until_ms'] - event['ms'])} seconds"
            elif event.get("until_ms") is not None:
                tail = f"; no checkpoint until {fmt_time(event['until_ms'])}"
            lines.append(f"{fmt_time(event['ms'])} ({when}): {rider} went off the track{tail}.")
    return lines


def race_digest(event: dict, race: dict) -> str:
    """Everything the model may use for one race's section."""
    rows = race.get("results") or []
    laps = race.get("laps") or 0
    chart = recap.running_order(race)
    places: dict[str, list[int]] = {}
    for order in chart:
        for place, row in enumerate(order, start=1):
            places.setdefault(row["name"], []).append(place)
    road = {
        row["name"]: place
        for place, row in enumerate(chart[-1] if chart else [], start=1)
        if row.get("laps") == laps
    }
    spread = {
        row["name"]: value for row in rows if (value := consistency(row)) is not None
    }
    ranks = {
        "places": places,
        "road": road,
        "spread": spread,
        "best": sorted(row["best_ms"] for row in rows if row.get("best_ms")),
    }

    lines = [
        "THE NIGHT",
        night_summary(event),
        "",
        f"THIS RACE: {race['label']}",
        f"{race.get('entry') or len(rows)} riders, {laps} laps; "
        f"{sum(1 for row in rows if row.get('laps') == laps)} completed every lap.",
    ]
    note = race.get("play_by_play") or {}
    if note.get("holeshot"):
        lines.append(f"Holeshot: {one_line(note['holeshot'])}.")
    if note.get("start"):
        lines.append(
            "Order at the first checkpoint: "
            + ", ".join(one_line(name) for name in note["start"])
            + "."
        )
    changes = lead_changes(race)
    if note.get("start"):
        lines.append(
            "Lead changes at the checkpoints: "
            + (
                f"{len(changes)} - "
                + "; ".join(
                    f"{one_line(move['rider'])} at {fmt_time(move['ms'])} "
                    f"({recap.stage_name(move.get('lap') or 0, laps)})"
                    for move in changes
                )
                if changes
                else "none"
            )
            + "."
        )
    if chart and chart[0]:
        lines.append(
            "Leader at the end of each lap: "
            + ", ".join(
                f"lap {lap} {one_line(order[0]['name'])}"
                for lap, order in enumerate(chart, start=1)
                if order
            )
            + "."
        )

    lines += ["", "RIDERS, in finishing order:"]
    for index, row in enumerate(rows):
        following = rows[index + 1] if index + 1 < len(rows) else None
        lines += _rider_card(row, race, following, ranks)

    log = race_log(race)
    if log:
        lines += [
            "",
            "RACE LOG, every pass and off at the checkpoints (times are race time, "
            "places are before penalties):",
            *log,
        ]
    return "\n".join(lines)

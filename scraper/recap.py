#!/usr/bin/env python3
"""A written recap built from the results alone.

The week page always carries prose. When a model report exists it is used
instead; without a key this module supplies a factual summary in the same
place, so a week never reads as bare tables. No network, no key, no state:
the same event always produces the same words.
"""

from __future__ import annotations

_NUMBERS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
}


def _count(value: int) -> str:
    return _NUMBERS.get(value, str(value))


def _times(value: int) -> str:
    """'once', 'twice', 'seven times'."""
    if value == 1:
        return "once"
    if value == 2:
        return "twice"
    return f"{_count(value)} times"


def times_word(value: int) -> str:
    """'once', 'twice', 'seven times' for prose outside this module."""
    return _times(value)


MAX_OFF_SECONDS = 120.0


def off_seconds(event: dict) -> float | None:
    """A single off-track excursion, or None for a lost lap or disconnect.

    The next checkpoint after an off can be a lap or more away when a rider
    loses the bike or drops out.  That gap is not one long excursion, so the
    page and the model digest leave it to the full log rather than claiming it.
    """
    until = event.get("until_ms")
    if until is None:
        return None
    seconds = (until - (event.get("ms") or 0)) / 1000
    if seconds <= 0 or seconds > MAX_OFF_SECONDS:
        return None
    return seconds


def _ordinal(value: int) -> str:
    if 10 <= value % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return f"{value}{suffix}"


_PLACES = {
    1: "first",
    2: "second",
    3: "third",
    4: "fourth",
    5: "fifth",
    6: "sixth",
    7: "seventh",
    8: "eighth",
    9: "ninth",
    10: "tenth",
}


def _place(value: int) -> str:
    return _PLACES.get(value, _ordinal(value))


def _and_list(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    return f"{', '.join(names[:-1])} and {names[-1]}"


def _time(ms: int | None) -> str:
    if ms is None:
        return "—"
    minutes, rest = divmod(int(ms), 60_000)
    seconds, millis = divmod(rest, 1000)
    if minutes:
        return f"{minutes}:{seconds:02d}.{millis:03d}"
    return f"{seconds}.{millis:03d}"


def _gap(ms: int | None) -> str:
    """A time behind the winner, in seconds."""
    if ms is None:
        return "—"
    return f"{int(ms) / 1000:.3f}s"


def _scores(entry: dict, count: int) -> str:
    return "/".join(str(position) for position in entry["moto_positions"][:count])


def _bike(raw: str) -> str:
    """Turn 'fc450(2018)' into '2018 FC450'."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    name, _, year = raw.partition("(")
    year = year.rstrip(")")
    return f"{year} {name.upper()}" if year.isdigit() else name.upper()


def _bike_article(bike: str) -> str:
    """'a 2018 FC450', 'an RM125' — by how the first sound is said."""
    if not bike:
        return ""
    if bike[0].isdigit():
        return f"a {bike}"
    return f"{'an' if bike[0].upper() in 'AEFHILMNORSX' else 'a'} {bike}"


def _quickest_rank(moto: dict, ms: int) -> int:
    """Where a best lap sits in the moto, ties sharing a rank."""
    quicker = sum(
        1 for row in moto.get("results") or []
        if row.get("best_ms") and row["best_ms"] < ms
    )
    return quicker + 1


def _key(row: dict) -> tuple[str, str]:
    """Rider identity: the uid when the data has one, else the tag."""
    uid = row.get("uid")
    return ("uid", str(uid)) if uid else ("name", row["name"])


def _same(left: dict, right: dict) -> bool:
    """Compare two riders, using the uid only when both sides have one."""
    if left.get("uid") and right.get("uid"):
        return str(left["uid"]) == str(right["uid"])
    return left["name"] == right["name"]


def _moto_places(places: list[int]) -> str:
    numbers = [str(place) for place in places]
    if len(numbers) == 1:
        return f"moto {numbers[0]}"
    if len(numbers) == 2:
        return f"motos {numbers[0]} and {numbers[1]}"
    return f"motos {', '.join(numbers[:-1])} and {numbers[-1]}"


def _motos(event: dict) -> list[dict]:
    return [moto for moto in (event.get("motos") or []) if moto.get("results")]


# --------------------------------------------------------------------------- #
# Lap by lap
# --------------------------------------------------------------------------- #

def running_order(moto: dict) -> list[list[dict]]:
    """The order riders ran at the end of every lap.

    ``lap_cum`` is elapsed race time at each lap crossing, cut laps included,
    so sorting on it gives track order.  A rider with no crossing for a lap
    is not in that lap's list, which also keeps drop-outs from looking passed.
    """
    laps = moto.get("laps") or 0
    rows = [(dict(row.get("lap_cum") or []), row) for row in moto.get("results") or []]
    chart = []
    for lap in range(1, laps + 1):
        seen = [
            (times[lap], row.get("pos") or 0, row)
            for times, row in rows
            if lap in times
        ]
        seen.sort(key=lambda item: (item[0], item[1]))
        chart.append([row for _, _, row in seen])
    return chart


def _clean(row: dict, lap: int) -> bool:
    """True when the lap has no cut: no penalty, or a clean lap time listed.

    ``lap_times`` leaves out cut laps, so a rider with a penalty who has no
    time for the lap crossed it with a shortcut.  Their cumulative time at
    the checkpoint can look fast, which is why a move on that lap is not
    called a pass.
    """
    if not (row.get("penalty_ms") or 0):
        return True
    return lap in dict(row.get("lap_times") or [])


def _clean_move(event: dict) -> bool:
    """True when the mover and every rider named in the move ran a clean lap."""
    lap = event["lap"]
    return _clean(event["row"], lap) and all(
        _clean(item, lap) for item in event["others"]
    )


def lap_ranks(chart: list[list[dict]]) -> list[dict[int, int]]:
    """Where each rider ran on every lap, keyed by results position."""
    return [
        {row.get("pos"): place for place, row in enumerate(order, start=1)}
        for order in chart
    ]


def _moves(chart: list[list[dict]], ranks: list[dict[int, int]]) -> dict[int, list[dict]]:
    """Where each rider gained or lost places, lap by lap.

    A place only changes between two riders who both crossed both laps, so a
    rider dropping out never counts as being passed.
    """
    moves: dict[int, list[dict]] = {}
    for index in range(1, len(chart)):
        before, after = chart[index - 1], chart[index]
        was, now = ranks[index - 1], ranks[index]
        for row in after:
            pos = row.get("pos")
            if pos not in was:
                continue
            delta = was[pos] - now[pos]
            if not delta:
                continue
            others = []
            for other in before:
                key = other.get("pos")
                if key not in now:
                    continue
                if delta > 0:
                    passed = was[key] < was[pos] and now[key] > now[pos]
                else:
                    passed = was[key] > was[pos] and now[key] < now[pos]
                if passed:
                    others.append(other)
            # took/lost mark an exact exchange of the place being named: the
            # other rider held it before (took) or holds it after (lost).
            other = others[0] if len(others) == 1 else None
            moves.setdefault(pos, []).append(
                {
                    "row": row,
                    "lap": index + 1,
                    "delta": delta,
                    "old": was[pos],
                    "new": now[pos],
                    "took": other is not None and was[other["pos"]] == now[pos],
                    "lost": other is not None and now[other["pos"]] == was[pos],
                    "others": others,
                }
            )
    return moves


def _shape(moto: dict) -> dict:
    chart = running_order(moto)
    ranks = lap_ranks(chart)
    return {
        "ranks": ranks,
        "runs": _runs(chart),
        "moves": _moves(chart, ranks),
        "complete": _complete(moto, chart),
    }


def _runs(chart: list[list[dict]]) -> list[list]:
    """Laps led, as [rider, first lap, last lap, took] runs.

    ``took`` is true when the old leader was still on the lap the new leader
    took over, so the lead was passed rather than inherited from a rider who
    dropped out.
    """
    runs: list[list] = []
    for lap, order in enumerate(chart, start=1):
        if not order:
            continue
        if runs and _same(runs[-1][0], order[0]):
            runs[-1][2] = lap
        else:
            took = (
                bool(runs)
                and any(_same(runs[-1][0], row) for row in order)
                and _clean(order[0], lap)
                and _clean(runs[-1][0], lap)
            )
            runs.append([order[0], lap, lap, took])
    return runs


def _complete(moto: dict, chart: list[list[dict]]) -> bool:
    """True when every completed lap has a crossing for every rider."""
    laps = moto.get("laps") or 0
    if not laps or len(chart) != laps or not all(chart):
        return False
    for row in moto.get("results") or []:
        done = row.get("laps") or 0
        crossings = dict(row.get("lap_cum") or [])
        if set(crossings) != set(range(1, done + 1)):
            return False
    return True


def _lap_name(lap: int, laps: int) -> str:
    if lap <= 1:
        return "the opening lap"
    if laps and lap >= laps:
        return "the final lap"
    return f"lap {lap}"


def stage_name(completed: int, laps: int) -> str:
    """The lap a checkpoint move happened on.

    ``play_by_play`` counts completed laps: 0 is the opening lap, 1 is the
    second lap, and the finish-line crossing is the last lap.  Naming the
    stage from that count keeps the log from calling the second lap the first.
    """
    if completed <= 0:
        return "the opening lap"
    if laps and completed >= laps:
        return "the final lap"
    return f"lap {completed + 1}"


def _penalty_text(ms: int) -> str:
    """'5.0s cut penalty'."""
    return f"{ms / 1000:.1f}s cut penalty"


def _winner_penalty(winner: dict, motos: list[dict]) -> str:
    for moto in motos:
        top = moto["results"][0]
        if _same(top, winner) and top.get("penalty_ms"):
            return (
                f"The {moto['label'].lower()} win came with a "
                f"{_penalty_text(top['penalty_ms'])}."
            )
    return ""


def _overall_position(overall: list[dict], row: dict) -> int | None:
    return next((entry["pos"] for entry in overall if _same(entry, row)), None)


def _outside_winner(overall: list[dict], motos: list[dict]) -> str:
    podium = overall[:3]
    first = None
    first_key = None
    places: list[int] = []
    for index, moto in enumerate(motos, 1):
        top = moto["results"][0]
        if any(_same(top, entry) for entry in podium):
            continue
        key = _key(top)
        if first_key is None:
            first, first_key = top, key
        if key == first_key:
            places.append(index)
    if first is None:
        return ""
    position = _overall_position(overall, first)
    if position is None:
        return ""
    return (
        f"{first['name']} won {_moto_places(places)} "
        f"but finished {_place(position)} overall."
    )


def _fastest(motos: list[dict]) -> dict | None:
    best = None
    for moto in motos:
        for row in moto["results"]:
            if row.get("best_ms") and (best is None or row["best_ms"] < best["ms"]):
                best = {
                    "ms": row["best_ms"],
                    "name": row["name"],
                    "lap": row.get("best_lap"),
                    "moto": moto["label"].lower(),
                }
    return best


def _closest(motos: list[dict]) -> dict | None:
    best = None
    for moto in motos:
        rows = moto["results"]
        for row in rows[1:]:
            if not row.get("gap_ms") or not row.get("laps", 0):
                continue
            if best is None or row["gap_ms"] < best["ms"]:
                best = {
                    "ms": row["gap_ms"],
                    "name": row["name"],
                    "number": row.get("number"),
                    "winner": rows[0]["name"],
                    "winner_number": rows[0].get("number"),
                    "moto": moto["label"].lower(),
                }
    return best


def _night_laps(motos: list[dict]) -> dict | None:
    """Road lead changes and laps led across the night, from one chart pass.

    Returns nothing unless every moto has a full lap chart, so a partial
    chart never produces a night-wide claim.
    """
    changes = 0
    changes_cut = False
    counts: dict[tuple[str, str], int] = {}
    rows: dict[tuple[str, str], dict] = {}
    led_cut: dict[tuple[str, str], bool] = {}
    total = 0
    for moto in motos:
        shape = _shape(moto)
        if not shape["complete"]:
            return None
        runs = shape["runs"]
        changes += len(runs) - 1
        changes_cut = changes_cut or any(not run[3] for run in runs[1:])
        for leader, first, last, _ in runs:
            key = _key(leader)
            led = last - first + 1
            counts[key] = counts.get(key, 0) + led
            rows[key] = leader
            led_cut[key] = led_cut.get(key, False) or any(
                not _clean(leader, lap) for lap in range(first, last + 1)
            )
            total += led
    # Most laps led wins; ties go to the alphabetically later name so the pick
    # is deterministic.
    key = max(counts, key=lambda item: (counts[item], rows[item]["name"].lower()))
    return {
        "changes": changes,
        "changes_cut": changes_cut,
        "leader": rows[key],
        "led": counts[key],
        "laps": total,
        "leader_cut": led_cut[key],
    }


def paragraphs(event: dict) -> list[str]:
    """The recap as a list of paragraphs, or an empty list without results."""
    overall = event.get("overall") or []
    motos = _motos(event)
    if not overall or not motos:
        return []

    winner = overall[0]
    count = len(motos)
    track = event.get("track") or "the track"
    scores = _scores(winner, count)

    if count == 1:
        lead = f"{winner['name']} took the overall at {track}, winning the only moto."
    elif all(position == 1 for position in winner["moto_positions"][:count]):
        combined = "both motos" if count == 2 else f"all {_count(count)} motos"
        lead = f"{winner['name']} swept {combined} for the overall at {track}."
    else:
        across = "both motos" if count == 2 else f"{_count(count)} motos"
        lead = (
            f"{winner['name']} took the overall at {track} with {scores} "
            f"across {across}."
        )

    penalty = _winner_penalty(winner, motos)
    if penalty:
        lead += " " + penalty

    second = None
    if len(overall) > 1:
        candidate = overall[1]
        margin = candidate["total"] - winner["total"]
        if margin < 0:
            # Hand-edited data: say nothing rather than a negative margin.
            margin = None
        if margin == 0:
            lead += (
                f" {candidate['name']} finished level on {candidate['total']} and lost "
                "the last-moto tiebreak."
            )
        elif margin == 1:
            lead += f" {candidate['name']} was second by a single position."
        elif margin is not None:
            lead += f" {candidate['name']} was second, {margin} positions back."
        if margin is not None:
            second = candidate

    if second is not None and len(overall) > 2:
        tied = [entry for entry in overall[1:] if entry["total"] == second["total"]]
        if len(tied) > 2:
            names = [entry["name"] for entry in tied]
            lead += (
                f" {_and_list(names)} all finished on {second['total']}, "
                "and the last moto sorted them."
            )
        elif len(tied) == 2:
            lead += (
                f" {tied[0]['name']} and {tied[1]['name']} both finished on "
                f"{second['total']}, and the last moto split them."
            )
        else:
            third = overall[2]
            lead += f" {third['name']} took third on {_scores(third, count)}."

    upset = _outside_winner(overall, motos)
    if upset:
        lead += " " + upset

    parts = [lead]

    pace = []
    fastest = _fastest(motos)
    if fastest:
        lap = f" on lap {fastest['lap']}" if fastest["lap"] else ""
        pace.append(
            f"The quickest lap of the night was {_time(fastest['ms'])}{lap} "
            f"of {fastest['moto']}, set by {fastest['name']}."
        )
    closest = _closest(motos)
    if closest:
        name = closest["name"]
        winner_name = closest["winner"]
        if name == winner_name and closest.get("number") and closest.get("winner_number"):
            name = f"{name} (#{closest['number']})"
            winner_name = f"{winner_name} (#{closest['winner_number']})"
        pace.append(
            f"The smallest winning margin was {closest['moto']}, where {name} "
            f"came home {_time(closest['ms'])}s behind {winner_name}."
        )
    night = _night_laps(motos)
    if night:
        suffix = " on the road" if night["changes_cut"] else ""
        if night["changes"]:
            pace.append(
                f"The lead changed hands {_times(night['changes'])}{suffix} "
                "across the night."
            )
        position = _overall_position(overall, night["leader"])
        if night["led"] >= 2 and position and not _same(night["leader"], winner):
            suffix = " on the road" if night["leader_cut"] else ""
            pace.append(
                f"{night['leader']['name']} led {_count(night['led'])} of the "
                f"{night['laps']} laps{suffix} but finished "
                f"{_place(position)} overall."
            )
    if pace:
        parts.append(" ".join(pace))

    fun = event.get("fun_race") or {}
    rows = fun.get("results") or []
    close = ""
    if rows:
        names = [row["name"] for row in rows[:3]]
        label = fun.get("label") or "all-125 race"
        if len(names) == 3:
            close = f"The {label} went to {names[0]}, ahead of {names[1]} and {names[2]}."
        elif len(names) == 2:
            close = f"The {label} went to {names[0]}, ahead of {names[1]}."
        else:
            close = f"The {label} went to {names[0]}."
    parts.append((close + " Thanks for racing.").strip())

    return parts


def text(event: dict) -> str:
    """The recap as stored-page prose: paragraphs separated by blank lines."""
    return "\n\n".join(paragraphs(event))


def _move_events(events: list[dict]) -> list[dict]:
    """The latest moves that run on from each other, up to three.

    Only moves that involved another rider are told, and the paragraph starts
    at the first place change after any gap, so it never jumps over a place.
    """
    passed = [event for event in events if event["others"]]
    if not passed:
        return []
    chosen = [passed[-1]]
    for event in reversed(passed[:-1]):
        if len(chosen) >= 3 or event["new"] != chosen[-1]["old"]:
            break
        chosen.append(event)
    return list(reversed(chosen))


def _move_sentence(event: dict, laps: int, previous: dict | None = None) -> str:
    """One sentence for one lap's place change, from the lap chart."""
    delta, old, new = event["delta"], event["old"], event["new"]
    lap = _lap_name(event["lap"], laps)
    others = event["others"]
    other = others[0] if len(others) == 1 else None
    clean = _clean_move(event)
    back = (
        previous is not None
        and previous["delta"] < 0
        and previous["old"] == new
        and other is not None
        and _same(previous["others"][0], other)
    )
    if delta == 1 and other is not None:
        name = other["name"]
        if not clean:
            return f"Moved{' back' if back else ''} ahead of {name} on {lap}."
        if new == 1:
            return f"Took the lead{' back' if back else ''} from {name} on {lap}."
        if event["took"]:
            return f"Took {_place(new)}{' back' if back else ''} from {name} on {lap}."
        return f"Moved{' back' if back else ''} ahead of {name} on {lap}."
    if delta == -1 and other is not None:
        name = other["name"]
        if not clean:
            return f"Fell behind {name} on {lap}."
        if old == 1:
            return f"Lost the lead to {name} on {lap}."
        if event["lost"]:
            return f"Lost {_place(old)} to {name} on {lap}."
        return f"Lost a place to {name} on {lap}."
    names = [item["name"] for item in others]
    if delta > 0:
        tail = f", passing {_and_list(names)}" if names and clean else ""
        return f"Moved from {_place(old)} to {_place(new)} on {lap}{tail}."
    places = "a place" if delta == -1 else f"{_count(-delta)} places"
    tail = f", passed by {_and_list(names)}" if names and clean else ""
    return (
        f"Lost {places} on {lap}, from {_place(old)} "
        f"to {_place(new)}{tail}."
    )


def _position_text(row: dict, laps: int, shape: dict) -> str:
    """What the lap chart says about one rider's race."""
    pos = row.get("pos")
    events = shape["moves"].get(pos) or []
    if not events:
        if pos == 1:
            return ""
        ranks = shape["ranks"]
        place = ranks[-1].get(pos)
        if place == pos and all(rank.get(pos) == place for rank in ranks):
            return f"Held {_place(place)} from the first lap to the flag."
        return ""
    sentences = []
    previous = None
    for event in _move_events(events):
        sentences.append(_move_sentence(event, laps, previous))
        previous = event
    return " ".join(sentences)


def _result_note(row: dict, moto: dict, shape: dict) -> str:
    """The penalty sentence, and where it moved the rider in the results.

    ``lap_cum`` classifies riders on the road: their own time, before the cut
    penalty is added.  Comparing that with the official place explains a note
    whose moves do not match the finishing order.
    """
    penalty = row.get("penalty_ms") or 0
    text = _penalty_text(penalty) if penalty >= 100 else ""
    added = f" A {text} was added." if text else ""
    laps = moto.get("laps") or 0
    ranks = shape["ranks"]
    pos = row.get("pos")
    if not shape["complete"] or row.get("laps") != laps:
        return added
    road = ranks[-1][pos]
    if road == pos:
        return added
    if pos > road and text:
        return (
            f" A {text} dropped {row['name']} from {_place(road)} on the "
            f"road to {_place(pos)}."
        )
    road_note = (
        f"{_place(road).capitalize()} on the road, {_place(pos)} in the results."
    )
    return f"{added} {road_note}" if added else f" {road_note}"


def _lead_summary(runs: list[list], winner: dict, laps: int) -> str:
    """The rest of the winner sentence, from a complete lap chart.

    Covers "leading every lap" and any lead changes, punctuation included.
    """
    if len(runs) == 1:
        if not _same(runs[0][0], winner):
            return "."
        clean = all(_clean(winner, lap) for lap in range(1, laps + 1))
        return ", leading every lap" + ("" if clean else " on the road") + "."
    if len(runs) == 2:
        first, first_lap, last_lap, _ = runs[0]
        held = last_lap - first_lap + 1
        opening = "the opening lap" if held == 1 else f"the first {_count(held)} laps"
        second, second_lap = runs[1][0], runs[1][1]
        if runs[1][3]:
            return (
                f". {first['name']} led {opening} before "
                f"{second['name']} took over on lap {second_lap}."
            )
        return (
            f". {first['name']} led {opening}; {second['name']} led "
            f"from lap {second_lap} to the flag."
        )
    names = []
    for leader, _, _, _ in runs:
        if not any(_same(leader, seen) for seen in names):
            names.append(leader)
    joiner = "among" if len(names) > 2 else "between"
    suffix = " on the road" if any(not run[3] for run in runs[1:]) else ""
    return (
        f". The lead changed hands {_times(len(runs) - 1)} {joiner} "
        f"{_and_list([leader['name'] for leader in names])}{suffix}."
    )


def _biggest_move(moves: list[dict], laps: int) -> str:
    """The largest single-lap gain of at least three places, as one sentence."""
    event = max(
        (event for event in moves if event["delta"] >= 3 and event["others"]),
        key=lambda event: event["delta"],
        default=None,
    )
    if not event:
        return ""
    passed = event["others"]
    tail = (
        f", passing {_count(len(passed))} riders"
        if _clean_move(event) and len(passed) > 1
        else ""
    )
    return (
        f" {event['row']['name']} moved from {_place(event['old'])} "
        f"to {_place(event['new'])} on {_lap_name(event['lap'], laps)}{tail}."
    )


def _busiest_swap(moves: list[dict]) -> str:
    """The pair that exchanged places most often, when not at the lead."""
    pairs: dict[tuple, dict] = {}
    for event in moves:
        if event["delta"] <= 0:
            continue
        for other in event["others"]:
            key = tuple(sorted((event["row"].get("pos"), other.get("pos"))))
            entry = pairs.setdefault(
                key,
                {
                    "rows": (event["row"], other),
                    "count": 0,
                    "lead": False,
                    "road": False,
                },
            )
            entry["count"] += 1
            entry["lead"] = entry["lead"] or event["new"] == 1
            entry["road"] = entry["road"] or not (
                _clean(event["row"], event["lap"])
                and _clean(other, event["lap"])
            )
    battle = max(
        (
            entry
            for entry in pairs.values()
            if entry["count"] >= 2 and not entry["lead"]
        ),
        key=lambda entry: entry["count"],
        default=None,
    )
    if not battle:
        return ""
    first, second = battle["rows"]
    suffix = " on the road" if battle["road"] else ""
    return (
        f" {first['name']} and {second['name']} swapped places "
        f"{_times(battle['count'])}{suffix}."
    )


def _moto_lead(moto: dict, shape: dict) -> str:
    """One short factual sentence or two about the moto as a whole."""
    rows = moto["results"]
    winner = rows[0]
    laps = moto.get("laps") or 0
    label = moto["label"].lower()
    lead = f"{winner['name']} won {label if label.startswith('moto') else 'the ' + label}"
    if (
        len(rows) > 1
        and rows[1].get("laps")
        and rows[1].get("gap_ms") is not None
        and rows[1]["gap_ms"] > 0
    ):
        lead += f" by {_gap(rows[1]['gap_ms'])} over {rows[1]['name']}"

    runs = shape["runs"]
    complete = shape["complete"]
    if complete:
        lead += _lead_summary(runs, winner, laps)
        moves = [event for events in shape["moves"].values() for event in events]
        lead += _biggest_move(moves, laps)
        lead += _busiest_swap(moves)
    else:
        lead += "."

    best = None
    for row in rows:
        if row.get("best_ms") and (best is None or row["best_ms"] < best["best_ms"]):
            best = row
    if best:
        lap = f" on lap {best['best_lap']}" if best.get("best_lap") else ""
        lead += (
            f" The quickest lap of the moto was {_time(best['best_ms'])}, "
            f"set by {best['name']}{lap}."
        )
    finishers = [
        row
        for row in rows
        if row.get("laps") == moto.get("laps") and row.get("total_ms")
    ]
    if len(finishers) > 1:
        gap, behind, ahead = min(
            (
                (
                    finishers[i + 1]["total_ms"] - finishers[i]["total_ms"],
                    finishers[i + 1],
                    finishers[i],
                )
                for i in range(len(finishers) - 1)
            ),
            key=lambda item: item[0],
        )
        if ahead["pos"] != 1 and gap > 0:
            lead += (
                f" The tightest gap between finishers was {_gap(gap)}, for "
                f"{_place(ahead['pos'])}, where {ahead['name']} finished ahead of "
                f"{behind['name']}."
            )
    started = moto.get("entry") or len(rows)
    completed = sum(1 for row in rows if row.get("laps") == moto.get("laps"))
    noun = "rider" if started == 1 else "riders"
    if completed == started:
        lead += f" All {started} {noun} completed the {laps} laps."
    else:
        lead += f" {started} {noun} started; {completed} completed the {laps} laps."
    holeshot = (moto.get("play_by_play") or {}).get("holeshot")
    if holeshot:
        lead += f" {holeshot} took the holeshot."
    return lead


def _rider_note(
    row: dict, moto: dict, shape: dict, following: dict | None = None
) -> str:
    """A short paragraph on one rider's moto, every sentence from the results."""
    start = (moto.get("play_by_play") or {}).get("start") or []
    prefix = ""
    if row["name"] in start:
        prefix = f"Started {_ordinal(start.index(row['name']) + 1)}. "
    pos = row["pos"]
    laps = row.get("laps") or 0
    total = moto.get("laps") or 0
    total_time = _time(row.get("total_ms")) if row.get("total_ms") else ""
    bike = _bike(row.get("bike"))
    bike_tail = f" on {_bike_article(bike)}" if bike else ""
    if not laps:
        note = "DNF without completing a lap."
    elif pos == 1:
        note = (
            f"Won in {total_time}{bike_tail}."
            if total_time
            else "Won the moto."
        )
    elif total and laps < total:
        note = f"Classified {_place(pos)}{bike_tail} with {laps} of {total} laps completed."
    elif row.get("gap_ms") is not None and row["gap_ms"] > 0:
        if total_time:
            note = (
                f"Finished {_place(pos)} in {total_time}{bike_tail}, "
                f"{_gap(row['gap_ms'])} behind the winner"
            )
        else:
            note = f"Finished {_place(pos)}, {_gap(row['gap_ms'])} behind the winner"
        if (
            following
            and following.get("laps") == total
            and following.get("total_ms")
            and row.get("total_ms")
        ):
            ahead = following["total_ms"] - row["total_ms"]
            if ahead > 0:
                note += f" and {_gap(ahead)} ahead of {following['name']}"
        note += "."
    else:
        note = (
            f"Finished {_place(pos)} in {total_time}{bike_tail}."
            if total_time
            else f"Finished {_place(pos)}."
        )
    note += _result_note(row, moto, shape)
    if shape["complete"]:
        position = _position_text(row, total, shape)
        if position:
            note += " " + position
    if laps and row.get("best_ms"):
        rank = _quickest_rank(moto, row["best_ms"])
        rank_text = (
            "the quickest lap of the moto"
            if rank == 1
            else f"the {_place(rank)}-quickest lap of the moto"
        )
        lap = f" on lap {row['best_lap']}" if row.get("best_lap") else ""
        note += f" Best lap {_time(row['best_ms'])}{lap} was {rank_text}."
    return prefix + note


def moto_section(moto: dict) -> dict:
    """One race: a short lead and a note for every rider.

    The format follows the forum's recap post, but every sentence comes from
    the results. Nothing about passes, leads or track conditions is invented.
    """
    rows = moto.get("results") or []
    shape = _shape(moto)
    return {
        "label": moto["label"],
        "lead": _moto_lead(moto, shape),
        "riders": [
            {
                "head": f"{row['pos']}. {row['name']}",
                "text": _rider_note(
                    row, moto, shape, rows[i + 1] if i + 1 < len(rows) else None
                ),
            }
            for i, row in enumerate(rows)
        ],
    }


def moto_sections(event: dict) -> list[dict]:
    """One section per moto that has results."""
    return [moto_section(moto) for moto in event.get("motos") or [] if moto.get("results")]


def overall_listing(event: dict) -> str:
    """The overall as the forum post writes it: one line per rider with
    their finish in each moto."""
    moto_count = len(event["motos"])
    lines = ["Overall:"]
    for entry in event["overall"]:
        scores = ",".join(
            str(position) for position in entry["moto_positions"][:moto_count]
        )
        ident = entry.get("uid") or entry.get("number") or ""
        head = f"{entry['pos']}. ({scores})"
        if ident:
            head += f" {ident}"
        lines.append(f"{head} {entry['name']}".rstrip())
    return "\n".join(lines)

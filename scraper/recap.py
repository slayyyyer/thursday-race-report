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


def _winner_penalty(winner: dict, motos: list[dict]) -> str:
    for moto in motos:
        top = moto["results"][0]
        if _same(top, winner) and top.get("penalty_ms"):
            seconds = top["penalty_ms"] / 1000
            return (
                f"The {moto['label'].lower()} win came with a "
                f"{seconds:.1f}s cut penalty."
            )
    return ""


def _outside_winner(overall: list[dict], motos: list[dict]) -> str:
    podium = overall[:3]
    won: dict[tuple[str, str], list[int]] = {}
    names: dict[tuple[str, str], str] = {}
    rows: dict[tuple[str, str], dict] = {}
    for index, moto in enumerate(motos, 1):
        top = moto["results"][0]
        if any(_same(top, entry) for entry in podium):
            continue
        key = _key(top)
        won.setdefault(key, []).append(index)
        names[key] = top["name"]
        rows[key] = top
    if not won:
        return ""
    key, places = next(iter(won.items()))
    position = next((entry["pos"] for entry in overall if _same(entry, rows[key])), None)
    if position is None:
        return ""
    return f"{names[key]} won {_moto_places(places)} but finished {_place(position)} overall."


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


def _moto_lead(moto: dict) -> str:
    """One short factual sentence or two about the moto as a whole."""
    rows = moto.get("results") or []
    if not rows:
        return ""
    winner = rows[0]
    lead = f"{winner['name']} won {moto['label'].lower()}"
    if (
        len(rows) > 1
        and rows[1].get("laps")
        and rows[1].get("gap_ms") is not None
        and rows[1]["gap_ms"] > 0
    ):
        lead += f" by {_gap(rows[1]['gap_ms'])} over {rows[1]['name']}"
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
    finishers = [row for row in rows if row.get("laps") == moto.get("laps") and row.get("total_ms")]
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
    laps = moto.get("laps") or 0
    noun = "rider" if started == 1 else "riders"
    if completed == started:
        lead += f" All {started} {noun} completed the {laps} laps."
    else:
        lead += f" {started} {noun} started; {completed} completed the {laps} laps."
    return lead


def _rider_note(row: dict, moto: dict, following: dict | None = None) -> str:
    """A short paragraph on one rider's moto, every sentence from the results."""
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
    if laps and row.get("best_ms"):
        rank = _quickest_rank(moto, row["best_ms"])
        rank_text = (
            "the quickest lap of the moto"
            if rank == 1
            else f"the {_place(rank)}-quickest lap of the moto"
        )
        lap = f" on lap {row['best_lap']}" if row.get("best_lap") else ""
        note += f" Best lap {_time(row['best_ms'])}{lap} was {rank_text}."
    penalty = row.get("penalty_ms") or 0
    if penalty >= 100:
        note += f" A {penalty / 1000:.1f}s cut penalty."
    return note


def moto_sections(event: dict) -> list[dict]:
    """One section per moto: a short lead and a note for every rider.

    The format follows the forum's recap post, but every sentence comes from
    the results. Nothing about passes, leads or track conditions is invented.
    """
    sections = []
    for moto in event.get("motos") or []:
        rows = moto.get("results") or []
        if not rows:
            continue
        sections.append({
            "label": moto["label"],
            "lead": _moto_lead(moto),
            "riders": [
                {
                    "head": f"{row['pos']}. {row['name']}",
                    "text": _rider_note(
                        row, moto, rows[i + 1] if i + 1 < len(rows) else None
                    ),
                }
                for i, row in enumerate(rows)
            ],
        })
    return sections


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

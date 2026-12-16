#!/usr/bin/env python3
"""Render the static race-results site into docs/ (GitHub Pages)."""

from __future__ import annotations

import html
import json
import re
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

import censor
import recap
from report import check as report_check
from report import is_sectioned, split_report
from report import source_hash as report_hash

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUT_DIR = ROOT / "docs"
STYLE_SOURCE = Path(__file__).resolve().parent / "style.css"

SITE_TITLE = "Thursday Race Report"
SITE_TAGLINE = "Elsinore · Track of the Week"
SITE_BLURB = (
    "Moto results, overall standings and lap times from the Thursday night "
    "Track of the Week races, scraped automatically every Friday morning."
)
SOURCE_HOST = "servers.mxsimulator.com"
BUILT_AT = datetime.now(timezone.utc)

_BIKE_RE = re.compile(r"^([A-Za-z0-9]+?)(?:\((\d{4})\))?$")


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #

def esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def ordinal(value: int | None) -> str:
    if not value:
        return ""
    if 10 <= value % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return f"{value}{suffix}"


def fmt_time(ms: int | None) -> str:
    if ms is None:
        return "—"
    negative = ms < 0
    ms = abs(int(ms))
    minutes, rest = divmod(ms, 60_000)
    seconds, millis = divmod(rest, 1000)
    text = f"{minutes}:{seconds:02d}.{millis:03d}" if minutes else f"{seconds}.{millis:03d}"
    return ("-" if negative else "") + text


def fmt_delta(ms: int) -> str:
    ms = int(ms)
    minutes, rest = divmod(ms, 60_000)
    seconds, millis = divmod(rest, 1000)
    if minutes:
        return f"+{minutes}:{seconds:02d}.{millis:03d}"
    return f"+{seconds}.{millis:03d}"


def bike_label(raw: str) -> str:
    match = _BIKE_RE.match((raw or "").strip())
    if not match:
        return esc(raw or "—")
    model, year = match.group(1).upper(), match.group(2)
    return f"{esc(model)} <span class=\"year\">'{year[2:]}</span>" if year else esc(model)


def gap_label(row: dict) -> str:
    if row.get("laps", 0) == 0:
        return "<span class=\"muted\">DNF</span>"
    if row.get("laps_down"):
        laps = row["laps_down"]
        return f"<span class=\"muted\">+{laps} lap{'s' if laps > 1 else ''}</span>"
    if not row.get("gap_ms"):
        return "<span class=\"muted\">—</span>"
    return esc(fmt_delta(row["gap_ms"]))


# --------------------------------------------------------------------------- #
# Page chrome
# --------------------------------------------------------------------------- #

def page(title: str, body: str, *, prefix: str = "", description: str = SITE_BLURB) -> str:
    stamp = f"{BUILT_AT:%b} {BUILT_AT.day}, {BUILT_AT.year} at {BUILT_AT:%H:%M} UTC"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<link rel="stylesheet" href="{prefix}style.css">
</head>
<body>
{body}
<footer class="foot">
  <div class="wrap">
    <p class="foot-title">{esc(SITE_TAGLINE)}</p>
    <p>Results scraped from <a href="https://{SOURCE_HOST}/">servers.mxsimulator.com</a>.
       Not affiliated with MX Simulator or the Track of the Week series.</p>
    <p class="foot-stamp">Page built {esc(stamp)}</p>
  </div>
</footer>
</body>
</html>
"""


def masthead(prefix: str, *, heading: bool = True) -> str:
    """Site header. Uses an h1 on the index, a plain span on week pages."""
    wordmark = "h1" if heading else "span"
    return f"""
<header class="masthead">
  <div class="wrap">
    <a class="brand" href="{prefix}index.html">
      <span class="kicker">{esc(SITE_TAGLINE)}</span>
      <{wordmark} class="wordmark">{esc(SITE_TITLE)}</{wordmark}>
    </a>
    <p class="lede">{esc(SITE_BLURB)}</p>
  </div>
</header>
"""


def podium(overall: list[dict]) -> str:
    cards = []
    for entry in overall[:3]:
        positions = " · ".join(str(position) for position in entry["moto_positions"])
        cards.append(
            f"""<li class="podium-card p{entry['pos']}">
        <span class="ribbon">P{entry['pos']}</span>
        <span class="podium-name">{esc(entry['name'])}</span>
        <span class="podium-num">#{esc(entry['number'])}</span>
        <span class="podium-motos">{esc(positions)}</span>
      </li>"""
        )
    return f'<ol class="podium">{"".join(cards)}</ol>'


# --------------------------------------------------------------------------- #
# Tables
# --------------------------------------------------------------------------- #

def overall_table(overall: list[dict], moto_count: int) -> str:
    moto_heads = "".join(f'<th class="num">M{index + 1}</th>' for index in range(moto_count))
    rows = []
    for entry in overall:
        cells = "".join(
            f'<td class="num"><span class="chip{" top" if position <= 3 else ""}">{position}</span></td>'
            for position in entry["moto_positions"]
        )
        rows.append(
            f"""<tr>
        <td class="num pos">{entry['pos']}</td>
        <td class="num no">#{esc(entry['number'])}</td>
        <td class="name">{esc(entry['name'])}</td>
        {cells}
        <td class="num strong">{entry['total']}</td>
      </tr>"""
        )
    return f"""<div class="table-wrap">
    <table class="results">
      <thead>
        <tr>
          <th class="num">Pos</th><th class="num">No.</th><th>Rider</th>
          {moto_heads}<th class="num">Total</th>
        </tr>
      </thead>
      <tbody>
      {"".join(rows)}
      </tbody>
    </table>
  </div>"""


def moto_table(rows: list[dict]) -> str:
    penalties = any(row["penalty_ms"] for row in rows)
    head = (
        '<tr><th class="num">Pos</th><th class="num">No.</th><th>Rider</th>'
        '<th>Bike</th><th class="num">Laps</th><th class="num">Total</th>'
        '<th class="num">Gap</th><th class="num">Best lap</th>'
        + ('<th class="num">Pen.</th>' if penalties else "")
        + "</tr>"
    )
    body = []
    for row in rows:
        best = "—"
        if row["best_ms"]:
            best = f'{esc(fmt_time(row["best_ms"]))}<span class="lapno">L{row["best_lap"]}</span>'
        penalty_cell = ""
        if penalties:
            penalty = f'+{row["penalty_ms"] / 1000:.1f}s' if row["penalty_ms"] else "—"
            penalty_cell = f'<td class="num muted">{penalty}</td>'
        body.append(
            f"""<tr>
        <td class="num pos">{row['pos']}</td>
        <td class="num no">#{esc(row['number'])}</td>
        <td class="name">{esc(row['name'])}</td>
        <td class="bike">{bike_label(row['bike'])}</td>
        <td class="num">{row['laps']}</td>
        <td class="num">{esc(fmt_time(row['total_ms'])) if row['laps'] else '—'}</td>
        <td class="num">{gap_label(row)}</td>
        <td class="num">{best}</td>
        {penalty_cell}
      </tr>"""
        )
    return f"""<div class="table-wrap">
    <table class="results">
      <thead>{head}</thead>
      <tbody>{"".join(body)}</tbody>
    </table>
  </div>"""


def fastest_laps(rows: list[dict], limit: int = 6) -> str:
    laps = [
        (row["best_ms"], row["best_lap"], row)
        for row in rows
        if row["best_ms"]
    ]
    if not laps:
        return ""
    laps.sort(key=lambda item: item[0])
    items = "".join(
        f'<li><span class="fl-time">{esc(fmt_time(ms))}</span>'
        f'<span class="fl-lap">L{lap}</span>'
        f'<span class="fl-who">#{esc(row["number"])} {esc(row["name"])}</span></li>'
        for ms, lap, row in laps[:limit]
    )
    return f'<ul class="fastest">{items}</ul>'


def lap_grid(rows: list[dict]) -> str:
    max_lap = max((row["laps"] for row in rows), default=0)
    if max_lap < 2:
        return ""
    heads = "".join(f'<th class="num">L{lap}</th>' for lap in range(2, max_lap + 1))
    blank = '<span class="muted">·</span>'
    body = []
    for row in rows:
        times = dict(row["lap_times"])
        cells = "".join(
            f'<td class="num">{esc(fmt_time(times[lap])) if lap in times else blank}</td>'
            for lap in range(2, max_lap + 1)
        )
        body.append(
            f'<tr><td class="name">#{esc(row["number"])} {esc(row["name"])}</td>{cells}</tr>'
        )
    return f"""<details class="laps-details">
      <summary>All lap times</summary>
      <div class="table-wrap">
        <table class="results lapgrid">
          <thead><tr><th>Rider</th>{heads}</tr></thead>
          <tbody>{"".join(body)}</tbody>
        </table>
      </div>
      <p class="note">Lap 1 is left out: it is measured from the gate drop and is not comparable.</p>
    </details>"""


# --------------------------------------------------------------------------- #
# Lap chart
# --------------------------------------------------------------------------- #

CHART_W = 620
CHART_H = 336
CHART_LEFT = 30
CHART_RIGHT = 30
CHART_TOP = 16
CHART_BOTTOM = 26


def _chart_x(lap: int, laps: int) -> float:
    """Horizontal position of a lap checkpoint."""
    span = CHART_W - CHART_LEFT - CHART_RIGHT
    return CHART_LEFT + (lap - 1) * span / (laps - 1)


def _chart_y(place: int, field: int) -> float:
    """Vertical position of a place: first is at the top."""
    span = CHART_H - CHART_TOP - CHART_BOTTOM
    return CHART_TOP + (place - 1) * span / (field - 1)


def _chart_id(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-")
    return f"chart-{slug or 'moto'}"


def _chart_tone(place: int) -> str:
    """The style suffix: podium places keep their medal, the rest are muted."""
    return f"p{place}" if place <= 3 else "rest"


def _chart_runs(points: list[tuple[int, int]]) -> list[list[tuple[int, int]]]:
    """Split a rider's checkpoints wherever a lap has no crossing."""
    runs: list[list[tuple[int, int]]] = []
    for lap, place in points:
        if runs and lap == runs[-1][-1][0] + 1:
            runs[-1].append((lap, place))
        else:
            runs.append([(lap, place)])
    return runs


def _chart_number(row: dict) -> str:
    """'#38 ' for a rider with a number, nothing for one without."""
    return f"#{row['number']} " if row.get("number") else ""


def _chart_title(row: dict, points: list[tuple[int, int]]) -> str:
    places = ", ".join(f"lap {lap} P{place}" for lap, place in points)
    return (
        f"{_chart_number(row)}{row['name']}: {places}; "
        f"finished P{row.get('pos')}."
    )


def _chart_dot(x: float, y: float, tone: str, title: str = "") -> str:
    """One checkpoint dot, with a tooltip only where the line cannot carry one."""
    note = f"<title>{title}</title>" if title else ""
    return (
        f'<circle class="dot {tone}" cx="{x:.1f}" cy="{y:.1f}" r="2.4">'
        f"{note}</circle>"
    )


class ChartData(NamedTuple):
    """What a chart is drawn from: the rows, the lap count and every line."""

    rows: list[dict]
    laps: int
    field: int
    tracks: list[tuple[dict, list[tuple[int, int]]]]


def _chart_data(moto: dict) -> ChartData | None:
    """The rows, laps and lines a chart draws from, or None for no chart.

    One lap, one rider, or a moto whose results carry no lap crossing cannot
    show a running order.  This is the one place that decides, so the page and
    the archive test cannot disagree about a week with no chart.
    """
    rows = [row for row in moto.get("results") or [] if row.get("pos")]
    laps = moto.get("laps") or 0
    order = recap.running_order(moto) if laps > 1 else []
    if len(rows) < 2 or not any(order):
        return None
    field = max(row["pos"] for row in rows)
    if field < 2:
        return None

    places = recap.lap_ranks(order)
    tracks = []
    for row in sorted(rows, key=lambda item: item["pos"]):
        points = [
            (lap, rank[row["pos"]])
            for lap, rank in enumerate(places, 1)
            if row["pos"] in rank
        ]
        if points:
            tracks.append((row, points))
    if not tracks:
        return None
    return ChartData(rows, laps, field, tracks)


def position_chart(moto: dict) -> str:
    """An inline SVG of the running order at the end of every lap.

    Drawn from ``lap_cum``, the crossings the report itself reads, and ranked
    by the same helper, so the chart and the prose cannot disagree.  A rider
    with no crossing for a lap is not plotted there: the line breaks rather
    than claiming a place, and a rider who never crossed one has no line.
    """
    data = _chart_data(moto)
    if data is None:
        return ""
    rows, laps, field, tracks = data

    left, right = CHART_LEFT, CHART_W - CHART_RIGHT
    top, bottom = CHART_TOP, CHART_H - CHART_BOTTOM

    grid, axis = [], []
    for lap in range(1, laps + 1):
        x = _chart_x(lap, laps)
        grid.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{bottom}" />')
        axis.append(
            f'<text class="axis-x" x="{x:.1f}" y="{bottom + 16}" '
            f'text-anchor="middle">{lap}</text>'
        )
    for place in range(1, field + 1):
        y = _chart_y(place, field)
        grid.append(f'<line x1="{left}" y1="{y:.1f}" x2="{right}" y2="{y:.1f}" />')
        axis.append(
            f'<text class="axis-y" x="{left - 8}" y="{y:.1f}" dy=".35em" '
            f'text-anchor="end">{place}</text>'
        )
        # Repeated at the right edge, so the scale stays visible when a narrow
        # screen scrolls the later laps into view.
        axis.append(
            f'<text class="axis-y right" x="{right + 8}" y="{y:.1f}" dy=".35em" '
            f'text-anchor="start">{place}</text>'
        )

    lines, dots = [], []
    # Slowest first, so the leaders are drawn on top of the rest.
    for row, points in sorted(tracks, key=lambda item: item[0]["pos"], reverse=True):
        place = row["pos"]
        tone = _chart_tone(place)
        title = esc(_chart_title(row, points))
        for run in _chart_runs(points):
            pairs = [
                (_chart_x(lap, laps), _chart_y(spot, field)) for lap, spot in run
            ]
            if len(pairs) == 1:
                dots.append(_chart_dot(*pairs[0], tone, title))
                continue
            coords = " ".join(f"{x:.1f},{y:.1f}" for x, y in pairs)
            lines.append(
                f'<polyline class="line {tone}" points="{coords}">'
                f"<title>{title}</title></polyline>"
            )
            if place <= 3:
                for x, y in pairs:
                    dots.append(_chart_dot(x, y, tone))
        # A line that stops mid-race is marked where it stops, so a dropout
        # reads as a rider leaving the chart rather than a line fading out.
        if place > 3 and len(points) > 1:
            lap, spot = points[-1]
            dots.append(
                _chart_dot(_chart_x(lap, laps), _chart_y(spot, field), tone)
            )

    key = []
    for row, points in tracks[:3]:
        place = row["pos"]
        road = points[-1][1]
        where = "on the road" if row.get("laps") == laps else "at their last lap"
        moved = (
            f'<span class="key-road">P{road} {where}</span>'
            if road != place
            else ""
        )
        key.append(
            f'<li><span class="key-swatch {_chart_tone(place)}"></span>'
            f'<span class="key-pos">P{place}</span>'
            f"{esc(_chart_number(row))}{esc(row['name'])}{moved}</li>"
        )
    if len(tracks) > 3:
        key.append('<li><span class="key-swatch rest"></span>every other rider</li>')

    label = moto.get("label") or "Moto"
    anchor = _chart_id(label)
    summary = (
        f"{label}: the running order at the end of each of {laps} laps, "
        f"{len(rows)} riders. Position 1 is at the top. A line stops where a "
        "rider has no lap crossing, and a rider with none is not drawn."
    )
    return f"""<figure class="chart">
      <figcaption class="chart-head">
        <h3>Position by lap</h3>
        <span class="hint">track order at the end of every lap, before penalties</span>
      </figcaption>
      <div class="chart-scroll" tabindex="0" role="group"
           aria-label="{esc(label)} position by lap">
        <svg class="lap-chart" viewBox="0 0 {CHART_W} {CHART_H}" role="img"
             aria-labelledby="{anchor}-title">
          <title id="{anchor}-title">{esc(label)} running order by lap</title>
          <desc>{esc(summary)}</desc>
          <g class="grid">{"".join(grid)}</g>
          <g class="axis">{"".join(axis)}</g>
          <g class="lines">{"".join(lines)}</g>
          <g class="dots">{"".join(dots)}</g>
        </svg>
      </div>
      <p class="chart-hint">Scroll the chart sideways to see every lap.</p>
      <ul class="chart-key">{"".join(key)}</ul>
    </figure>"""


def moto_reports(sections: list[tuple[str, list[str], list[tuple[str, str]]]]) -> str:
    """The forum-style race sections: ``(label, lead paragraphs, rider notes)``."""
    if not sections:
        return ""
    blocks = []
    for label, lead, notes in sections:
        riders = "".join(
            f"""<div class="rider-report">
            <h4>{esc(head)}</h4>
            <p>{esc(text)}</p>
          </div>"""
            for head, text in notes
        )
        opening = "".join(f'<p class="moto-lead">{esc(part)}</p>' for part in lead)
        blocks.append(
            f"""<section class="moto-report">
          <h3>{esc(label)}</h3>
          {opening}
          {riders}
        </section>"""
        )
    return f'<div class="moto-reports">\n      {"".join(blocks)}\n    </div>'


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #

def race_log(moto: dict) -> str:
    """The checkpoint play-by-play, collapsed under the lap chart."""
    note = moto.get("play_by_play") or {}
    events = note.get("events") or []
    if not note.get("holeshot") and not events:
        return ""
    items = []
    if note.get("holeshot"):
        line = f"<strong>Holeshot:</strong> {esc(note['holeshot'])}"
        start = note.get("start") or []
        if start:
            line += (
                ' <span class="hint">start: '
                + esc(", ".join(start))
                + "</span>"
            )
        items.append(f"<li>{line}</li>")
    for event in events:
        when = recap.stage_name(event.get("lap") or 0, moto.get("laps") or 0)
        if event.get("type") == "pass":
            others = " and ".join(esc(name) for name in event.get("others") or [])
            from_ms = event.get("from_ms")
            span = (
                f"{fmt_time(from_ms)} to {fmt_time(event['ms'])}"
                if from_ms is not None
                else fmt_time(event["ms"])
            )
            items.append(
                f'<li><span class="rl-time">{esc(span)}</span> '
                f'<span class="rl-when">{esc(when)}</span> '
                f'{esc(event["rider"])} passed {others} for '
                f'{esc(ordinal(event.get("pos")))}.</li>'
            )
        elif event.get("type") == "off":
            until = ""
            if event.get("until_ms") is not None:
                if recap.off_seconds(event) is None:
                    until = f"; no checkpoint until {fmt_time(event['until_ms'])}"
                else:
                    until = f" to {fmt_time(event['until_ms'])}"
            items.append(
                f'<li><span class="rl-time">{esc(fmt_time(event["ms"]))}</span> '
                f'<span class="rl-when">{esc(when)}</span> '
                f'{esc(event["rider"])} went off the track{esc(until)}.</li>'
            )
    if not items:
        return ""
    return f"""<details class="race-log">
      <summary>Race log <span class="hint">{len(events)} checkpoint moves</span></summary>
      <ol>{"".join(items)}</ol>
      <p class="note">Track order at each checkpoint, before penalties. Times are race time.</p>
    </details>"""


def key_moments(moto: dict) -> str:
    """The few moves that decided a race, above the full checkpoint log.

    Every line is read from the stored replay: the holeshot and start order,
    each new leader, the winner's grid spot, the biggest mover, the longest
    off-track excursion and any penalty that changed the result.  The log
    below still carries every checkpoint.
    """
    note = moto.get("play_by_play") or {}
    events = note.get("events") or []
    rows = moto.get("results") or []
    laps = moto.get("laps") or 0
    start = note.get("start") or []
    if not note.get("holeshot") and not events:
        return ""

    items: list[str] = []
    holeshot = note.get("holeshot")
    if holeshot:
        tail = ""
        if len(start) >= 3:
            tail = f" {esc(start[1])} and {esc(start[2])} were next through."
        items.append(f"<strong>{esc(holeshot)}</strong> took the holeshot.{tail}")

    # Every new leader, in order, from the checkpoint replay.  A pass for the
    # same rider already leading is a re-take at a later checkpoint, not a
    # change of leader, so it is left to the full log.
    leader = start[0] if start else None
    changes = []
    for event in events:
        if event.get("type") != "pass" or event.get("pos") != 1:
            continue
        if event.get("rider") == leader:
            continue
        leader = event["rider"]
        changes.append(event)
    if len(changes) == 1:
        event = changes[0]
        items.append(
            f"{esc(event['rider'])} took the lead on "
            f"{esc(recap.stage_name(event.get('lap') or 0, laps))} at "
            f"{esc(fmt_time(event['ms']))}."
        )
    elif 1 < len(changes) <= 4:
        parts = [
            f"{esc(event['rider'])} at {esc(fmt_time(event['ms']))}"
            for event in changes
        ]
        items.append(
            f"The lead changed hands {recap.times_word(len(changes))}: "
            + ", ".join(parts[:-1])
            + f" and {parts[-1]}."
        )
    elif changes:
        # The full log below carries every change; name only the last two so
        # a busy race reads as a story rather than a list.
        parts = [
            f"{esc(event['rider'])} at {esc(fmt_time(event['ms']))}"
            for event in changes[-2:]
        ]
        items.append(
            f"The lead changed hands {recap.times_word(len(changes))}; "
            f"the last two were {parts[0]} and {parts[1]}."
        )

    if rows:
        winner = rows[0]
        if winner["name"] in start:
            grid = start.index(winner["name"]) + 1
            if grid >= 4:
                items.append(
                    f"{esc(winner['name'])} came from {esc(ordinal(grid))} "
                    "on the grid to win."
                )

        # A penalty can hand the win to the rider who crossed the line next.
        road = [
            (row["total_ms"] - (row.get("penalty_ms") or 0), row)
            for row in rows
            if row.get("laps") == laps and row.get("total_ms")
        ]
        if road:
            _, first = min(road, key=lambda item: item[0])
            if (
                first["name"] != winner["name"]
                and (first.get("penalty_ms") or 0) >= 1000
            ):
                items.append(
                    f"{esc(first['name'])} crossed the line first, but a "
                    f"{first['penalty_ms'] / 1000:.1f}s penalty gave the win "
                    f"to {esc(winner['name'])}."
                )
        if (winner.get("penalty_ms") or 0) >= 2000:
            items.append(
                f"{esc(winner['name'])} won with a "
                f"{winner['penalty_ms'] / 1000:.1f}s penalty."
            )

        gains = []
        for row in rows:
            if row["name"] not in start or row is winner:
                continue
            was = start.index(row["name"]) + 1
            if was - row["pos"] >= 4:
                gains.append((was - row["pos"], -row["pos"], was, row["pos"], row))
        if gains:
            _, _, was, now, row = max(gains)
            items.append(
                f"{esc(row['name'])} came from {esc(ordinal(was))} to "
                f"{esc(ordinal(now))}."
            )

    offs = []
    for event in events:
        if event.get("type") != "off":
            continue
        seconds = recap.off_seconds(event)
        if seconds is not None:
            offs.append((seconds, event))
    if offs:
        seconds, event = max(offs, key=lambda item: item[0])
        if seconds >= 15:
            items.append(
                f"{esc(event['rider'])} went off for {seconds:.1f}s on "
                f"{esc(recap.stage_name(event.get('lap') or 0, laps))}."
            )

    if not items:
        return ""
    return f"""<div class="key-moments">
      <h3>Key moments</h3>
      <ol>{"".join(f"<li>{item}</li>" for item in items)}</ol>
    </div>"""


def moto_section(moto: dict) -> str:
    rows = moto.get("results") or []
    winner = rows[0] if rows else None
    winner_line = ""
    if winner:
        winner_line = (
            f'<p class="winner">Won by <strong>{esc(winner["name"])}</strong> '
            f'({esc(fmt_time(winner["total_ms"]))})</p>'
        )
    entry = moto.get("entry") or len(rows)
    laps = moto.get("laps") or 0
    source = (
        f' · <a href="{esc(moto["url"])}">source</a>' if moto.get("url") else ""
    )
    rider_noun = "rider" if entry == 1 else "riders"
    return f"""<section class="card moto">
      <div class="card-head">
        <h2>{esc(moto['label'])}</h2>
        <span class="hint">{entry} {rider_noun} · {laps} laps{source}</span>
      </div>
      {winner_line}
      {key_moments(moto)}
      {moto_table(rows)}
      {position_chart(moto)}
      <div class="moto-extras">
        <div>
          <h3>Fastest laps</h3>
          {fastest_laps(rows)}
        </div>
      </div>
      {lap_grid(rows)}
      {race_log(moto)}
    </section>"""


def moto_links(motos: list[dict]) -> str:
    """The per-moto source links, as the header and the report both show them."""
    return " · ".join(
        f'<a href="{esc(moto["url"])}">{esc(moto["label"])}</a>'
        if moto.get("url")
        else esc(moto["label"])
        for moto in motos
    )


def report_card(event: dict, report: dict | None = None) -> str:
    overall_list = esc(recap.overall_listing(event))
    moto_html = moto_reports(
        [
            (
                section["label"],
                [section["lead"]],
                [(rider["head"], rider["text"]) for rider in section["riders"]],
            )
            for section in recap.moto_sections(event)
        ]
    )
    links = moto_links(event["motos"])
    caveat = (
        "the moto notes are generated from the results. Moves show track position "
        "before penalties. The tables are the source of truth."
    )
    if report and is_sectioned(report["text"]):
        # The report has its own paragraph for every rider, so it takes the
        # place of the generated notes instead of repeating them.
        opening, sections = split_report(report["text"])
        body = "".join(f"<p>{esc(part)}</p>" for part in opening)
        moto_html = moto_reports(sections)
        model = report.get("model") or "a language model"
        hint = f"forum format · race by race, written by {esc(model)}"
        note = (
            f"The race reports were written by {esc(model)} from the race logs and "
            "tables on this page. "
        )
        generated = report.get("generated_sections") or []
        if generated:
            note += (
                f"The {esc(' and '.join(generated))} notes are generated from the results. "
            )
        note += (
            "Moves show track position before penalties. The tables are the source of truth."
        )
    elif report:
        paragraphs = [part for part in re.split(r"\n\s*\n", report["text"]) if part.strip()]
        body_parts = []
        for part in paragraphs:
            line = " ".join(part.split())
            if line.startswith("## "):
                body_parts.append(f"<h3>{esc(line[3:])}</h3>")
            else:
                body_parts.append(f"<p>{esc(line)}</p>")
        body = "".join(body_parts)
        if report.get("source") == "editor":
            hint = "forum format · written from the checkpoint log"
            note = f"Written from the checkpoint log and tables on this page; {caveat}"
        else:
            model = report.get("model") or "a language model"
            hint = f"forum format · story written by {esc(model)}"
            note = f"Written by {esc(model)} from the tables on this page; {caveat}"
    else:
        body = "".join(f"<p>{esc(part)}</p>" for part in recap.paragraphs(event))
        hint = "forum format · written from the results and lap times"
        note = f"Summarised from the tables and lap times on this page; {caveat}"
    return f"""<section class="card report">
      <div class="card-head">
        <h2>Race report</h2>
        <span class="hint">{hint}</span>
      </div>
      <div class="prose">{body}</div>
      <p class="forum-results"><span class="hint">Results:</span> {links}</p>
      <pre class="forum-listing">{overall_list}</pre>
      {moto_html}
      <p class="note">{note}</p>
    </section>"""


def render_event(event: dict, report: dict | None = None) -> str:
    motos = event["motos"]
    overall = event["overall"]
    report_section = report_card(event, report)
    links = moto_links(motos)
    fun = event.get("fun_race")
    fun_results = (fun or {}).get("results") or []
    fun_section = ""
    fun_url = (fun or {}).get("url")
    fun_link = f' · <a href="{esc(fun_url)}">125 race</a>' if fun_url else ""
    if fun and fun_results:
        fun_entry = fun.get("entry") or len(fun_results)
        fun_noun = "rider" if fun_entry == 1 else "riders"
        fun_source = (
            f'\n      <p class="note"><a href="{esc(fun_url)}">Source race page</a></p>'
            if fun_url
            else ""
        )
        fun_section = f"""<details class="card fun">
      <summary>
        <span class="summary-title">{esc(fun.get('label') or 'All-125 race')}</span>
        <span class="hint">{fun_entry} {fun_noun} · not part of the overall</span>
      </summary>
      <p class="note">The all-125 race that closes out the night. It is what the
        scraper looks for to find the three motos before it.</p>
      {key_moments(fun)}
      {moto_table(fun_results)}
      {position_chart(fun)}
      {lap_grid(fun_results)}
      {race_log(fun)}
      {fun_source}
    </details>"""

    return page(
        f"{event['track']} — {event['date_label']} · {SITE_TITLE}",
        f"""{masthead('../', heading=False)}
<main class="wrap">
  <nav class="crumbs"><a href="../index.html">← All weeks</a></nav>

  <header class="event-head">
    <span class="kicker">Track of the Week</span>
    <h1 class="event-title">{esc(event['track'])}</h1>
    <p class="meta">{esc(event['date_label'])} · {esc(event['time_label'])} · {event['laps']} laps · {event['riders']} riders</p>
    <p class="source">Source: {links}{fun_link}</p>
  </header>

  {report_section}

  <section class="card">
    <div class="card-head">
      <h2>Overall</h2>
      <span class="hint">lowest combined finish</span>
    </div>
    {overall_table(overall, len(motos))}
    <p class="note">Ties are broken by the last moto. A rider who missed a moto
      scores one place behind that moto's field, the same way the official
      results post lists it.</p>
  </section>

  {"".join(moto_section(moto) for moto in motos)}
  {fun_section}
</main>
""",
        prefix="../",
        description=f"{event['track']} Track of the Week results from {event['date_label']}.",
    )


def report_teaser(text: str, hint: str, event: dict) -> str:
    paragraphs = [part for part in re.split(r"\n\s*\n", text) if part.strip()]
    if not paragraphs:
        return ""
    lead = " ".join(paragraphs[0].split())
    if len(lead) > 320:
        lead = lead[:317].rsplit(" ", 1)[0] + "…"
    return f"""<div class="card report teaser">
      <div class="card-head">
        <h3>Race report</h3>
        <span class="hint">{esc(hint)}</span>
      </div>
      <div class="prose"><p>{esc(lead)}</p></div>
      <p class="note"><a href="weeks/{esc(event['slug'])}.html">Read it in full</a></p>
    </div>"""


def render_index(events: list[dict], reports: dict[str, dict] | None = None) -> str:
    if not events:
        return page(
            SITE_TITLE,
            f"""{masthead('')}
<main class="wrap">
  <section class="card empty">
    <h2>No events scraped yet</h2>
    <p>Run <code>python scraper/scrape.py</code>, then <code>python scraper/build.py</code>.</p>
  </section>
</main>
""",
        )

    latest = events[0]
    report = (reports or {}).get(latest["slug"])
    if report:
        hint = (
            "written from the checkpoint log"
            if report.get("source") == "editor"
            else f"written by {report.get('model') or 'a language model'}"
        )
        teaser = report_teaser(report.get("text", ""), hint, latest)
    else:
        teaser = report_teaser(recap.text(latest), "summarised from the results", latest)
    archive = []
    for event in events:
        winner = event["overall"][0] if event["overall"] else None
        archive.append(
            f"""<tr>
        <td><a class="row-link" href="weeks/{esc(event['slug'])}.html">{esc(event['date_label'])}</a></td>
        <td>{esc(event['track'])}</td>
        <td class="num">{event['riders']}</td>
        <td class="name">{esc(winner['name']) if winner else '—'}</td>
        <td class="num no">{("#" + esc(winner['number'])) if winner else '—'}</td>
      </tr>"""
        )

    return page(
        f"{SITE_TITLE} — {SITE_TAGLINE}",
        f"""{masthead('')}
<main class="wrap">
  <section class="latest">
    <div class="section-head">
      <h2>Latest</h2>
      <p class="meta">{esc(latest['date_label'])} · {esc(latest['track'])} · {latest['laps']} laps</p>
    </div>
    {podium(latest['overall'])}
    {teaser}
    <div class="card">
      <div class="card-head">
        <h3>Final standings</h3>
        <span class="hint">{latest['riders']} riders · {len(latest['motos'])} motos</span>
      </div>
      {overall_table(latest['overall'], len(latest['motos']))}
      <p class="cta"><a class="button" href="weeks/{esc(latest['slug'])}.html">Full results, lap times and the 125 race →</a></p>
    </div>
  </section>

  <section class="archive">
    <h2>Archive</h2>
    <div class="table-wrap">
      <table class="results">
        <thead>
          <tr><th>Date</th><th>Track</th><th class="num">Riders</th><th>Winner</th><th class="num">No.</th></tr>
        </thead>
        <tbody>{"".join(archive)}</tbody>
      </table>
    </div>
  </section>
</main>
""",
    )


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def load_events() -> list[dict]:
    events = []
    for path in sorted(DATA_DIR.glob("*.json")):
        try:
            event = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"{path} is not valid JSON: {exc}") from exc
        if "slug" in event and "motos" in event:
            # Defensive: data written by an older scraper is masked here too.
            events.append(censor.deep(event))
    events.sort(key=lambda item: item.get("started_utc", ""), reverse=True)
    return events


def reports_dir() -> Path:
    return DATA_DIR / "reports"


def load_reports() -> dict[str, dict]:
    """Reports are optional: a week without one simply has no report card."""
    found: dict[str, dict] = {}
    directory = reports_dir()
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Skipping report {path}: {exc}", file=sys.stderr)
            continue
        if isinstance(data, dict) and isinstance(data.get("text"), str) and data["text"].strip():
            # Defensive: reports written before a word-list change are masked
            # here too, the same way the event JSON is.
            data["text"] = censor.clean(data["text"])
            found[str(data.get("slug") or path.stem)] = data
    return found


def main() -> int:
    events = load_events()
    found = load_reports()
    reports: dict[str, dict] = {}
    for event in events:
        report = found.get(event["slug"])
        if report is None:
            continue
        if not report.get("reviewed"):
            # Model prose is a draft until a person checks it against the
            # tables.  A narrow guard cannot promise every sentence, so the
            # public page keeps the generated recap until the draft is marked.
            print(
                f"Skipping unreviewed report for {event['slug']}.",
                file=sys.stderr,
            )
            continue
        problem = report_check(report.get("text", ""), event)
        if report.get("source_hash") != report_hash(event) or problem:
            # The results changed, or the prose makes a claim they disprove.
            # Do not put bad prose beside fresh tables: wait for another pass.
            reason = problem or "the results changed"
            print(
                f"Skipping report for {event['slug']}: {reason}.",
                file=sys.stderr,
            )
            continue
        reports[event["slug"]] = report

    if OUT_DIR.exists():
        shutil.rmtree(OUT_DIR)
    (OUT_DIR / "weeks").mkdir(parents=True)

    shutil.copyfile(STYLE_SOURCE, OUT_DIR / "style.css")

    (OUT_DIR / "index.html").write_text(render_index(events, reports), encoding="utf-8")
    for event in events:
        page_path = OUT_DIR / "weeks" / f"{event['slug']}.html"
        page_path.write_text(
            render_event(event, reports.get(event["slug"])), encoding="utf-8"
        )

    print(
        f"Built {len(events)} week page(s) plus the index in {OUT_DIR} "
        f"({len(reports)} report(s))"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

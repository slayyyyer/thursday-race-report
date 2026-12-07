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

import censor
import recap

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


def moto_reports(event: dict) -> str:
    """The forum-style moto sections: a lead and a note for every rider."""
    sections = recap.moto_sections(event)
    if not sections:
        return ""
    blocks = []
    for section in sections:
        riders = "".join(
            f"""<div class="rider-report">
            <h4>{esc(rider['head'])}</h4>
            <p>{esc(rider['text'])}</p>
          </div>"""
            for rider in section["riders"]
        )
        blocks.append(
            f"""<section class="moto-report">
          <h3>{esc(section['label'])}</h3>
          <p class="moto-lead">{esc(section['lead'])}</p>
          {riders}
        </section>"""
        )
    return f'<div class="moto-reports">\n      {"".join(blocks)}\n    </div>'


# --------------------------------------------------------------------------- #
# Pages
# --------------------------------------------------------------------------- #

def moto_section(moto: dict) -> str:
    rows = moto["results"]
    winner = rows[0] if rows else None
    winner_line = ""
    if winner:
        winner_line = (
            f'<p class="winner">Won by <strong>{esc(winner["name"])}</strong> '
            f'({esc(fmt_time(winner["total_ms"]))})</p>'
        )
    return f"""<section class="card moto">
      <div class="card-head">
        <h2>{esc(moto['label'])}</h2>
        <span class="hint">{moto['entry']} riders · {moto['laps']} laps ·
          <a href="{esc(moto['url'])}">source</a></span>
      </div>
      {winner_line}
      {moto_table(rows)}
      <div class="moto-extras">
        <div>
          <h3>Fastest laps</h3>
          {fastest_laps(rows)}
        </div>
      </div>
      {lap_grid(rows)}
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
    overall_list = esc(overall_listing(event))
    moto_html = moto_reports(event)
    links = moto_links(event["motos"])
    if report:
        paragraphs = [part for part in re.split(r"\n\s*\n", report["text"]) if part.strip()]
        body = "".join(f"<p>{esc(' '.join(part.split()))}</p>" for part in paragraphs)
        model = report.get("model") or "a language model"
        hint = f"forum format · story written by {esc(model)}"
        note = (
            f"Written by {esc(model)} from the tables on this page; the moto notes are "
            "generated from the results. The tables are the source of truth."
        )
    else:
        body = "".join(f"<p>{esc(part)}</p>" for part in recap.paragraphs(event))
        hint = "forum format · summarised from the results"
        note = (
            "Summarised from the tables on this page; the moto notes are generated from "
            "the results. The tables are the source of truth."
        )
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
    fun_section = ""
    if fun:
        fun_section = f"""<details class="card fun">
      <summary>
        <span class="summary-title">{esc(fun['label'])}</span>
        <span class="hint">{fun['entry']} riders · not part of the overall</span>
      </summary>
      <p class="note">The all-125 race that closes out the night. It is what the
        scraper looks for to find the three motos before it.</p>
      {moto_table(fun['results'])}
      {lap_grid(fun['results'])}
      <p class="note"><a href="{esc(fun['url'])}">Source race page</a></p>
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
    <p class="source">Source: {links} · <a href="{esc(fun['url']) if fun else '#'}">125 race</a></p>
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
        hint = f"written by {report.get('model') or 'a language model'}"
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
    reports = load_reports()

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

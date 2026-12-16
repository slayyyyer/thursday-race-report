# Thursday Race Report

Automatically published results for the Thursday night **Track of the Week** races on
`elsinore.mxsimulator.com:19805` (MX Simulator).

A GitHub Actions workflow runs every Friday morning, scrapes the week's races from
<https://servers.mxsimulator.com/servers/elsinore.mxsimulator.com:19805/>, and publishes a
static site to GitHub Pages: a written race report, a lap-by-lap position chart for every
race, overall standings, each moto, fastest laps, every lap time and the all-125 race.

## How the event is found

The night ends with a just-for-fun race where the whole gate is on a 125. That race is the
marker:

- the newest race in which **every** rider is on a 125 (at least 6 riders) is the marker;
- the **three races before it**, on the same track with the same lap count and at least 4
  riders, are Moto 1, 2 and 3;
- the motos run back to back; up to two stray races (a practice race with two riders, say) are
  stepped over, and so are red-flagged races.

So for 3 December 2026 the motos are `races/35875`, `35876`, `35877` and `35878` is the 125
race. Practice races earlier in the evening are ignored automatically because they run a
different number of laps.

## Setup (once)

1. Push this folder to a new GitHub repository.
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.** This one step has to
   be done by hand: the workflow's token can publish deployments but cannot create the Pages
   site itself. Do it before the first run. It is already set in this repository; repeat it
   only if you copy the project to a new one.
3. **Actions → Weekly race results → Run workflow** to scrape and publish immediately.
4. Optional: add a repository secret `LLM_API_KEY` so a model writes the race reports and
   double-checks the censoring. Without it the site still builds, with the report written
   from the results themselves.

The site appears at `https://<user>.github.io/<repo>/`.

## Schedule

```yaml
on:
  schedule:
    - cron: "7 14 * * 5" # Fridays 14:07 UTC = 9:07am EST / 10:07am EDT
    - cron: "7 17 * * 5" # retry three hours later if the first slot is dropped
```

Cron is always UTC. The race starts Thursday 9pm ET, so Friday morning works all year; change
the hour in `.github/workflows/weekly-race-results.yml` if you want a different morning.
GitHub can delay a scheduled run under load, and it can drop one without a trace; the second
slot retries the same scrape. A run that finds nothing new adds no week.

Each run rebuilds the newest **two** events (`weeks: "2"`), so a missed or failed week heals
itself on the next run. Older weeks stay in `data/` and are rebuilt from there.

## Run it locally

No third-party Python packages, Python 3.9 or newer.

```bash
py -3 scraper/scrape.py --weeks 4      # Windows
python3 scraper/scrape.py --weeks 4    # macOS / Linux

py -3 scraper/report.py               # needs LLM_API_KEY; skip it without a key
py -3 scraper/build.py
py -3 -m http.server 8099 --bind 127.0.0.1 --directory docs
```

Then open <http://127.0.0.1:8099/>.

| option | what it does |
| --- | --- |
| `--weeks 4` | build the four most recent events |
| `--race-id 35878` | treat that race as the all-125 marker (when detection misses) |
| `--min-125-riders 6` | riders the all-125 race needs before it counts as the marker |
| `--server host:port` | scrape a different server |
| `--timezone America/New_York` | timezone used for event dates (the default) |
| `--stale-days 7` | warn when the newest event found is older than this |
| `--dry-run` | scrape without writing `data/` or asking the model (only cached verdicts apply) |

## Layout

```
.github/workflows/weekly-race-results.yml   schedule, scrape, report, commit, deploy
scraper/mxsim.py          fetch and decode race pages, standings arithmetic
scraper/scrape.py         find events, write data/<date>.json
scraper/report.py         ask a model for the week's race report
scraper/recap.py          write the report from the results when no model does
scraper/censor.py         mask profanity in rider names and track titles
scraper/llm_censor.py     optional model check on top of the word list
scraper/llm.py            shared model settings, HTTP call and retries
scraper/censor_memo.json  cached verdicts (character offsets only)
scraper/build.py          render docs/ (index plus one page per week)
scraper/style.css         site styles
data/<date>.json          scraped results, committed so the archive survives
data/reports/<date>.json  the written race reports, one per week
docs/                     the published site (uploaded as the Pages artifact)
tests/test_report.py      checks for the reports, their storage and rendering
tests/test_censor.py      checks for the model censor and its cache
tests/test_rules.py       the word list: spellings to catch, names to keep
tests/test_scrape.py      the archive walk that finds older events
```

## Tests

```bash
py -3 tests/test_report.py    # digest, validation, skip/force, rendering, a local fake endpoint
py -3 tests/test_censor.py    # model verdicts, cache, masking, and one live scrape
py -3 tests/test_rules.py     # the word list against spellings to catch and names to keep
py -3 tests/test_scrape.py    # the archive walk, against stubbed pages
```

Each script exits non-zero when a check fails, resolves the project from its own path, and
writes only to temp directories. Nothing outside the repo is needed except the network for
the live scrape at the end of `test_censor.py`; that part is skipped when the host cannot be
reached, or always with `LIVE_SCRAPE=0` (`61` checks instead of `69`).

The workflow runs all four before the scrape step, with `LIVE_SCRAPE=0`, so a failing check
stops the run before anything is published or a model request is spent.

## Where the numbers come from

Each race page embeds a `resultslines` array that the site's own `racestats.js` decodes in the
browser. Checkpoint timings are integers at 128 ticks per second. `mxsim.py` implements the
same lap, cut-penalty and ordering rules, so positions, totals and gaps agree with the
server's results page — including the multi-second cutting penalties that reshuffle the
finishing order.

Each stored result also carries `lap_cum`: the elapsed race time at every lap crossing,
cut laps included. It is not a lap time and is not shown as one. The report sorts it to
rebuild the running order at the end of every lap, which is how it knows moves, passes,
lead changes and laps led. A rider with no crossing for a lap is left out of that lap's
order, so a rider dropping out never looks like a rider being passed.

The race page also carries a time at every checkpoint, not only every lap. `mxsim.play_by_play`
replays those the way the server's own `racestats.js` does, and `scrape.py` stores the holeshot,
the start order and every pass or off-track in each race's `play_by_play`. That is what the
report digest gives the model; the page's moto notes use the lap chart for the moves and the
play-by-play for the holeshot and each rider's start position.

Every race with at least two laps, two placed riders and lap crossings draws that same order
as an inline SVG: one line per rider, a point at the end of every lap, position 1 at the top.
A line breaks where a rider has no crossing and a rider with none is not drawn, so a dropout
is never drawn as a pass; the chart is track order before penalties, like the prose beside it.
The legend names the top three, and the title on each line carries that rider's place at every
lap and their finish.

Checked against the server's own decoder: `racestats.js` was run over all 16 race pages behind
the archived events, and its positions, total times, laps completed and best laps match this
scraper for every rider in every race. The overall standings also reproduce the official forum
post for 3 December 2026 row for row, apart from the masked names described below.

Overall standings use the series' own convention: lowest combined finish, ties broken by the
last moto, and a rider who missed a moto scores one place behind that moto's field.

## Race reports

Every week page opens with a report in the shape of the series' forum post: the Results
links, every rider's overall with their moto finishes, the written story — the overall and
how it was decided, the lead changes, the quickest lap and the 125 race — and then a note
for every rider in every moto: start position, finish and time, gap to the winner and the
rider behind, bike, best-lap rank, cut penalty, or DNF. Each moto lead adds the winner and margin, then
whatever the race offers — lead changes, the biggest single-lap move, the busiest swap
between two riders, the quickest lap, the tightest gap — and the field size; the overall
adds the night's lead changes and, when the busiest leader did not win and led at least
two laps, the laps that rider led. Those counts use road order before penalties and say
"on the road" when a cut lap is involved. A note adds
the rider's moves — "Took third from ...", "Moved from fourth to third, passing X and Y",
"passed by X and Y" — and, when a cut penalty changed the order, where they were on the
road against where they finished. A move is called a pass only when every rider involved
had a clean lap; a lap missing from `lap_times` was cut, so the note then says only that
the order changed. Moves come from the lap chart, so they are track order before penalties.

Without a key the story is written by `scraper/recap.py` from the same numbers the tables
show. Every moto also carries a short **Key moments** block above a collapsed Race log, both
built from the same checkpoints. Key moments gives the holeshot and start order, the new
leaders (or just the last two when there are more than four), the winner's grid spot, the
biggest mover, the longest off-track excursion and any penalty that changed the winner. An
off longer than two minutes is treated as a lost lap or disconnect and left to the full log,
which keeps every pass and off with its race time. The 125 race has both too.

The 2026-12-03 page carries a hand-written long-form report (about 980 words, with `##`
section headings) instead of a model draft. Its file has `"source": "editor"` and
`"reviewed": true`, so the page labels it "written from the checkpoint log" rather than
naming a model. It is the worked example of the review gate: every sentence was checked
against the checkpoint log, the result tables and the clock times the tests extract from
them.

With `LLM_API_KEY` set, a model drafts a longer report in the shape of the AI recaps in the
series' forum thread (`scraper/report.py`): for every race, the 125 included, an introduction
of two paragraphs and then 50 to 90 words on every rider. The text is stored in
`data/reports/<date>.json` as a draft (`"reviewed": false`). A draft is never shown on the
site until a person reads it against the tables and sets `"reviewed": true`; the page keeps
the generated recap until then. Once approved, its rider paragraphs take the place of the
generated moto notes.

Each race is its own request, so a full week is four. The reply is read back into a lead and
a paragraph per rider, and the headings and names are then taken from the results. A section
is refused when it leaves a rider out, is far off length, uses a time to the millisecond that
is not in the results, or makes a claim the tables disprove. It is sent back with the reasons,
up to three tries in all, and the other races are not asked for again. A race that still fails
keeps the notes generated from the results, is listed in the draft's `generated_sections`, and
is asked for alone on the next run.

The model pass uses the same `LLM_API_KEY` as the censor. Set `REPORT_LLM_MODEL` if you want
a stronger model for the prose than for the filtering, and `REPORT_LLM=0` to stop the model
pass; a week that already has a finished report keeps it.

```bash
py -3 scraper/report.py                      # every week that needs one
py -3 scraper/report.py --slug 2026-12-03 --force
py -3 scraper/report.py --dry-run            # print it, write nothing
```

A finished report is rewritten only when its week's results change (the file stores a hash of
the event), so a normal run makes no requests. Unreviewed drafts in the older three-paragraph
shape are the exception: they are replaced, newest week first. A stored report whose hash no
longer matches, or whose prose makes a claim the tables disprove (a penalty amount, holeshot,
grid spot, pass, early or start-to-finish lead, position sum, podium, last place, or a
championship), is skipped when the site is built, so fresh tables never sit beside bad prose;
that week falls back to the generated summary until the next model pass.

The guard reads each sentence under its headings, so it knows which race and rider a paragraph
is about, and it flags a claim only when no reading of the sentence makes it true. Every
generated note in the archive has to pass it, which the tests check. It is a first filter, not
a guarantee: it cannot judge "the closest race of the night", so an unreviewed draft is never
published even when it passes. A hand-written report without rider headings may run to 1,400
words.

Without a key, or if the model fails, a week with no stored report keeps the summary written
from the results and the run stays green. A model report is labelled with the model's name, a
hand-written report says it came from the checkpoint log, and the tables beside either are the
source of truth. The index shows the latest reviewed report's opening paragraph and each week
page carries the full text. The workflow drafts one week per run, and starts no new request
after six minutes, so a long archive catches up over a few runs.

What the provider receives (`scraper/race_facts.py`) is the same public results the site
already shows. For the race being written that is everything: each rider's bike, start, lap
times, place at the end of every lap, best lap and its rank, consistency, penalty and closest
rivals, then every pass and off in the checkpoint log. The other races come as one line each.
Counts, gaps and ranks are worked out in code so the model does not have to. Consistency is
the standard deviation of the laps after the first, the figure the server's stats page uses.
The scraper stores the log in each race's `play_by_play`, so the model can write about the
opening lap instead of inferring it from the end of each lap.

The replay counts completed laps rather than the lap being raced: stage 0 is the opening lap,
stage 1 is the second lap, and the finish-line crossing is the last lap. `recap.stage_name`
turns that into the label the page prints, so a move at 3:15 in a five-lap race says "lap 2",
not "lap 1". Before this, the page and the model digest were one lap early for every
mid-race move; the two-decimal times were always right, but the lap name was not.

## Censorship

Rider tags are free text, so crude words arrive from the server untouched. Flagged words are
masked everywhere: every string in `data/` and every page built from it passes through
`scraper/censor.py`, which keeps the first letter of a flagged word and stars the rest. That
covers rider names, team names and track titles, and because it runs when the JSON is written
the committed data is clean too. It is lossy by design — a word removed by mistake cannot be
recovered from the archive, though re-scraping the week restores the raw tag.

The matcher handles the ways people obscure a word: digits and symbols swapped for letters,
dots or asterisks between the letters, letters spelled out one at a time, and Cyrillic or
Greek characters that look like Latin ones. It also covers plurals, suffixes and compounds,
and catches unambiguous words anywhere in a tag, so padding a tag with x's or wrapping a team
name around the word does not hide it. An allow list protects ordinary words that happen to
contain one of those letter sequences, so `Classic`, `Grass Valley`, `Dickinson`, `Hitchcock`,
`Peacock`, `Cocktail`, `Scunthorpe`, `Karassy` and `Assassin Racing` come through untouched,
and pure numbers like `455` are never considered. That list also guards the model pass: a
verdict that points inside one of those words is dropped.

One limit worth knowing: a zero typed in place of a vowel is left alone, because decoding it
would turn ordinary words into slurs. The optional model pass below can still catch those.

To change the word list, edit `BASE_WORDS` or `ALLOW` in `scraper/censor.py`. The pages pick
up a newer list on the next `python scraper/build.py`; the stored JSON keeps whatever was
written when it was scraped.

### Optional: a model as a second pair of eyes

A word list can only hold the words somebody thought of. If you add an API key, the scraper
also asks a language model about every rider tag, team name, bike name and track name it has
not seen before, and masks whatever that model flags on top of the list.

1. **Settings → Secrets and variables → Actions → New repository secret:** `LLM_API_KEY`.
   Any OpenAI-compatible key works, and the same key also writes the race reports above. The
   older `CENSOR_LLM_API_KEY` name is still read if you already set it.
2. Optional repository *variables*: `LLM_MODEL` (default `gpt-4o-mini`) and `LLM_BASE_URL`
   (default `https://api.openai.com/v1`). For any other OpenAI-compatible provider, set both
   to its values — Z.ai, for instance, serves its `glm` models from `https://api.z.ai/v1`.
   `CENSOR_LLM_MODEL` overrides the model for this pass only.

The other way to use a model is to have it propose words for `BASE_WORDS` and `ALLOW` once,
review the list yourself, and leave the weekly run offline and deterministic. This project
judges tags at runtime instead, so a new spelling is caught the first week it appears rather
than after someone updates a list.

That is normally one small request per event (names are batched 120 at a time), and only for
names the cache has never seen; only a tag over 2,000 characters is left to the word list.
When the pass is on, those names are sent to the provider you configure, so read its terms.
How it stays safe:

- the model returns only *which characters* to hide; the masking is done locally, and any
  answer that is not copied verbatim out of the tag is thrown away, so the model can never
  put text on the page;
- its verdicts are added to the word list's masks and never subtracted from them;
- each answer is cached in `scraper/censor_memo.json` by SHA-256, storing character offsets
  rather than the offending words, so the repository stays clean and a repeat run makes no
  requests and writes the same JSON byte for byte;
- a missing key, a timeout or a nonsense answer prints a `::warning::`; the strings it could
  not ask about are published with the word list alone, and the job never fails because of
  the model;
- rider tags are attacker-controlled text, so treat the model as an unreliable helper: a tag
  that tries to give it instructions can at worst cause too much masking, which is the safe
  direction;
- a wrong verdict can hide an innocent name. To fix one, add the word to `ALLOW` in
  `scraper/censor.py` (it applies to the model too) and clear that tag's cache entry with
  `python scraper/llm_censor.py --forget "the whole tag"`.

`CENSOR_LLM=0` turns the pass off. `python scraper/llm_censor.py --stats` shows the cache,
`--explain "some tag"` shows what the model would hide, and `--forget "some tag"` drops a
cached verdict so the next scrape asks again. Turning the key on does not rewrite old weeks:
re-scrape them (`--weeks 4`) to run them past the model too.

## Caveats

- If no event can be found at all, scraping exits non-zero and the job fails; the site that is
  already published is left untouched. Re-run the workflow with a `race_id` to force a week.
- If the newest event is more than seven days old the run prints a `::warning::` annotation
  (`--stale-days` changes the limit). A Friday run that only sees last week's race leaves the
  event 7.5 days old, so the first missed week shows up in the Actions UI; a week with no race
  at all (a holiday) triggers it too, which is expected.
- The archive is the committed `data/` folder. If the workflow cannot push (protected branch,
  read-only token) the site still deploys, but history stops growing and the run warns.
- Without `LLM_API_KEY` a new week gets the summary written from the results, and the censor
  uses the word list alone. Any stored model report still shows. Both model passes are
  optional and neither can fail the run.
- The optional LLM passes have been exercised against a stand-in endpoint, not a live
  provider. Their plumbing is tested; how a particular model writes or classifies is not.
- If the site's markup changes, scraping fails loudly rather than publishing a half-empty page.
- Only public pages are read, well under thirty requests per run, plus one request to the
  model when the optional LLM pass is enabled.

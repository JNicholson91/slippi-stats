# slippi-stats

A Python parser and stats tool for a folder of Slippi (`.slp`) replays. Search by
connect code, then see games by character, win rate by day, stage win rates, and
the rest — from the command line or as an HTML dashboard.

Pure standard library. No pip install required, no dependencies, works offline.

## Why this and not py-slippi

[py-slippi](https://github.com/hohav/py-slippi) is unmaintained, and it is built to
decode the *whole* replay — every controller input and character state on every
frame. That is the right design for combo detection or tech-skill analysis, and the
wrong one for "what's my Fox win rate on Battlefield," because it means reading
several megabytes per game.

Everything this tool reports lives in three small places: the **Game Start** block
at the front of the file, the **Game End** block at the very back, and the UBJSON
**metadata** object after it. So it seeks to those and skips the frame data
entirely — about 12 KB read per replay instead of 3.5 MB. A multi-year archive
indexes in seconds rather than hours.

The trade-off is deliberate: no combos, no APM, no L-cancel rates. `parser.py`
already decodes the event-size table, so a frame-parsing layer can be added later
without disturbing anything here.

## Quick start

```
cd slippi-stats
python -m slippi_stats index "C:\Users\jnich\Documents\Slippi" --tz America/New_York
python -m slippi_stats stats CROW#423 --ranked
python -m slippi_stats report CROW#423 --ranked --open
```

The replay folder and timezone are remembered, so after a session just run
`python -m slippi_stats index` again — it only reads files that are new or
changed.

## Commands

| Command | What it does |
|---|---|
| `index [folder]` | Scan replays into `slippi.db`. Incremental. |
| `info [--errors]` | What's in the index; which files wouldn't parse. |
| `who [search]` | Every connect code in your replays, most games first. |
| `stats CODE` | Win rates, with breakdowns. |
| `games CODE` | The individual games, newest first. |
| `rank [CODE]` | Current ranked standing from slippi.gg. |
| `rankedday` | Show or re-anchor the free-ranked-day schedule. |
| `report CODE [-o out.html]` | A self-contained HTML dashboard, for any code. |
| `publish [--check]` | Rebuild the site and push it to GitHub Pages. |
| `challenge` | Where each challenge in `challenges.json` stands. |
| `overlay [CODE]` | Serve live stream overlays for OBS on localhost. |

### Filters (work on `stats`, `games` and `report`)

```
--ranked                only ranked games (or --mode unranked|direct|local)
--since 2026-01-01      --until 2026-06-30
--character Fox         only games where you picked Fox
--vs Marth              only games against Marth
--vs-code BLUE#748      only games against one player
--stage "Battlefield"
--weekday 5             0 = Monday
--ranked-day            only games played on a free ranked day
--off-day               only games played between ranked days
--include-unfinished    also count aborted / undecided games
```

### Free ranked days

Nothing in a replay records whether a free ranked day was on, so the schedule is
config rather than data: anchor it on one day you know was ranked, and the rest
follow by arithmetic. The default is **every 4 days, 4 AM to 4 AM, anchored on
2026-08-19**.

```
python -m slippi_stats rankedday                      # show the schedule and nearby days
python -m slippi_stats rankedday --anchor 2026-08-23  # re-anchor if the cycle shifts
python -m slippi_stats rankedday --period 4 --start-hour 4 --hours 24
```

The 4 AM boundary matters: a game started at 1 AM counts toward the day you sat
down, which is how the in-game countdown treats it too. Re-anchoring takes effect
immediately — the dates are worked out at query time, so there is nothing to
re-index.

```
python -m slippi_stats stats CROW#423 --ranked --ranked-day
python -m slippi_stats stats CROW#423 --ranked --by ranked-day    # on vs off, and the cycle
python -m slippi_stats stats CROW#423 --ranked --by ranked-days   # each ranked day's record
```

### Breakdowns

`stats` prints character, opponent-character, stage and weekday by default. Pick
your own with repeated `--by`:

```
python -m slippi_stats stats CROW#423 --ranked --by stage --by hour --by matchup
```

Available: `character`, `opponent-character`, `stage`, `weekday`, `hour`, `week`,
`month`, `date`, `opponent`, `matchup`, `session`, `session-length`,
`session-time`, `length`, `ranked-day`, `ranked-days`.

`week` groups by the Monday that starts each week, so a Sunday night session
counts toward the week it belongs to rather than opening a new one. The HTML
report charts the last 26 weeks of it; the CLI prints every week you have.

## Rating history

Slippi's API reports the rating you hold now and nothing else. There is no
per-set or per-day history in it, and none in the replay files either -- the
event list a `.slp` declares has no rating event at any version. The only
history that can exist is one you accumulate.

Every successful rank lookup writes a reading into the `ratings` table, so
running `report` or `publish` records one automatically. A poll that finds the
rating unchanged is dropped: the ordinal moves on every rated set, so an
identical number means nothing was played.

Readings you already have on paper go in the same table:

```
python -m slippi_stats rating WITCH#0 --add 2026-07-23=1533
python -m slippi_stats rating WITCH#0 --csv ratings.csv     # date,rating[,note]
python -m slippi_stats rating WITCH#0                       # just show them
```

Importing the same file twice stores nothing the second time. A hand-entered
reading is kept even when it repeats the one before it -- you are asserting a
session started at that number, which is a real point on the chart, whereas a
repeated API poll is just the same fact twice.

Each reading is matched to the sitting it belongs to, and which way to look
depends on how the reading was made. One you typed in is a session *start* --
the number you saw before sitting down -- so its session is the one that begins
next. One the report took is written after a run, so its session is the one
that just finished. Guessing a single direction would put the wrong character
on half the points. Readings are stored as naive local time so they line up
with `games.start_local`; a bare date means midnight, which puts a session-start
reading before that day's games, exactly where it belongs.

Note that two different windows meet on each row of `timeline()`: `delta` is
the change since the previous *reading*, while the games and character describe
that reading's *session*. Play twice between readings and the delta covers both
sittings.

### One point per sitting

The chart plots `by_session()`, not `timeline()`. Once the stream overlay
started logging a reading after every set, a single evening left thirty
readings in the log — and on an axis measured in weeks they all land on the
same pixel, stacking into a column of character icons with the line buried
underneath. A sitting was always the unit the chart was about: one point, one
character, one net movement.

Each point sits at its sitting's last reading and carries that rating, so the
line reads as where the session finished. `session_change` is what the sitting
itself did, and is `None` when a single reading covers it — which is the case
for every reading typed in by hand, and is left blank rather than shown as a
fake zero. `delta` keeps its old meaning against the previous *point*.

The fine-grained readings all stay in the table: they are what the `/delta`
overlay subtracts from, and losing them would cost the only per-set rating
history in existence. It is only the chart that aggregates.

### Ties

Ties are the normal case for someone on random select, not a rare edge: with a
dozen games across 26 characters, about half of all sessions have no single
most-played character, usually three to six ways level.

So every ordering that can tie breaks explicitly by name -- `ORDER BY games
DESC, character ASC` and the equivalent in `report._sorted` -- rather than
leaving it to whatever order SQLite happens to return. SQLite's sort is not
guaranteed stable and the plan can change once `ANALYZE` has run, so without
this the same data could render in a different order between builds.

Where a tie is picked from, the page says so instead of hiding it. A session's
most-played is chosen by count then name, and carries `main_character_tied`
alongside it, so the tables read `Jigglypuff (2) (3-way tie)` and the rating
chart's tooltip says which characters were level with it. The name-order pick
is arbitrary on purpose: it is stable and it does not pretend the winner earned
the spot.

### Rank cutoffs and a goal

The chart draws the rank thresholds that fall inside its range, and can single
one out as a target:

```
python -m slippi_stats report WITCH#0 --ranked --goal-rank "Platinum 1"
```

or `"goal_rank": "Platinum 1"` in `publish.json` -- the same key at the
top level applies to every page, and one inside a page overrides it. The
y-axis stretches to include the goal even when it is far above the current
rating, and the card says how far off it is. Thresholds come from `rank.TIERS`,
so the lines and the tier on the badge can never disagree. Slippi's own tables
show these rounded up (765.43 as 766, 2191.75 as 2192); the precise values are
the ones used here.

### Drilling into one character

Clicking any bar in Character Win Rate opens that character's running win rate
underneath it: x is the nth game played with them, y is the win rate up to that
point, against a dashed line at the player's overall rate.

It is a running total rather than a calendar line on purpose. At around thirty
games per character, a weekly line is six games a point -- roughly forty points
of noise either way, which draws a chart of coin flips. A running total starts
unsteady and settles, and the shape answers the question being asked: is this
character improving. The first ten games are drawn faint for the same reason;
one game in, the line is at 0% or 100% and that is arithmetic, not evidence.

Every panel is rendered up front and hidden. Clicking a bar targets one by id
and CSS reveals it -- `.drill-panel:target` -- so there is no script involved:
it works with JavaScript disabled, the bars are focusable in the normal tab
order and open on Enter, and each character has a shareable URL
(`...index.html#c-falco`). A character with fewer than two games gets no panel,
since a single game is a dot rather than a trend. The 26 panels cost about
60 KB on the page.

### Stock icons

Every place a character is named draws its stock icon next to the name: the
three character charts, and the "you play / they play", "mostly played" and
"you / them" columns of the tables. The
24x24 PNGs live in `slippi_stats/icons/`, named by a slug of the character
(`mr-game-watch.png`, `doctor-mario.png`), and are embedded in the page as data
URIs -- one copy each, in a hidden `<defs>` block that every chart draws from
with `<use>`. The report stays a single self-contained file with no external
requests, and a page costs about 1.3 KB per distinct character on it.

The label column sizes itself to the longest name on the chart, so a page of
Fox games gets a narrow one and a page with Mr. Game & Watch gets a wide one.

Table cells go through `charts.icon_name()`, which returns a `charts.Html`
value. That is the only thing `charts.table()` will not escape -- every other
formatter result still is, because opponent display names come out of replay
files and are not trusted.

All 33 characters the parser can report are covered. Swapping a costume is a
file swap -- drop a different 24x24 PNG in under the same name. A character
whose file is missing falls back to the name alone and keeps the icon's space,
so the rows stay aligned either way.

### Character usage

The report opens the character section with **Characters you pick** -- bar
length is the number of games, not a win rate, with each one's share of the
total at the end of the bar. It answers "how often", and the win-rate card
under it answers "how well". It follows the same `--sort` setting: biggest
first by default, alphabetical under `--sort name`.

### Ordering the bars

The character and stage charts are ranked by win rate by default, which makes
them read as a staircase. `--sort name` orders them alphabetically instead --
slower to read as a ranking, but much faster if you are hunting for one
character. `--sort games` keeps the biggest sample at the top.

```
python -m slippi_stats report CROW#423 --ranked --sort name
```

In `publish.json` the same choice is a `"sort"` key, either site-wide or on a
single page:

```json
{ "sort": "name", "pages": [ ... ] }
```

Some examples:

```
# Fox on the six ranked starters, this year only
python -m slippi_stats stats CROW#423 --ranked --character Fox --since 2026-01-01 --by stage

# Which characters give you trouble, at 10 games minimum
python -m slippi_stats stats CROW#423 --ranked --by opponent-character --min-games 10

# Do you warm up? Win rate by game number within a sitting...
python -m slippi_stats stats CROW#423 --ranked --by session-length

# ...and the same thing by clock time, for long sessions
python -m slippi_stats stats CROW#423 --ranked --by session-time

# Do you win the blowouts or the grinds? Win rate by match length
python -m slippi_stats stats CROW#423 --ranked --by length

# Your head-to-head with one player
python -m slippi_stats stats CROW#423 --vs-code BLUE#748 --by matchup

# A dashboard for somebody else -- the report takes any code in the index
python -m slippi_stats report BLUE#748 --ranked -o goober.html
```

A dashboard for another player is built from your replays only, so it shows their
record *in games against you*, not their overall ladder record.

### Match length bands

`--by length` charts win rate against how long the match ran, then summarises it
as three bands. The cut points default to **your own quartiles**, so "short"
means short *for you*:

```
python -m slippi_stats stats CROW#423 --ranked --by length
python -m slippi_stats stats CROW#423 --ranked --by length --long-over 5:00
python -m slippi_stats stats CROW#423 --ranked --by length --long-over p90
```

A threshold can be an absolute time (`5:00`) or a **percentile of your own
games** (`p90` = the longest tenth). Percentiles are the safer way to ask for an
outlier band: they always hold their share, where a fixed time silently empties
out. Set them site-wide in `publish.json`, or per page:

```json
"short_under": "p10",
"long_over": "p90"
```

Any band holding fewer than 20 games is marked **too few games to read** on the
page, with a suggested threshold that would give a usable sample — a big
percentage off eight games is worse than no percentage at all.

Quartiles are the default because fixed thresholds age badly against a real
distribution. Ranked Melee games cluster tightly — half of this archive lands
between 2:19 and 3:11 — so a plausible-sounding "6 minutes and up" selects
almost nothing, while the quartiles always split the data into meaningful
quarters. Explicit values are there when you want a fixed line to compare
against over time.

### Sets, not games

On a page where every game is ranked, the streak tiles and the most-played
opponents table count **sets**. The rating moves per set, and a set is what
anyone means by beating someone. On a page that mixes in direct and unranked
play they stay in games, and the tile notes say which: those modes have no
sets, so counting sets there would quietly drop them while every other tile on
the page still included them.

What a set is lives in one place, `stats.score_sets`, and the overlay uses the
same function — so the stream and the page cannot disagree:

- **Only ids starting `mode.ranked-` are grouped.** Direct and unranked games
  carry match ids too, but they are not sets: in the CROW#423 archive one
  direct id covers a 93-game lobby with a friend. Across 7,492 ranked games
  every id has the prefix, no other mode's does, and no ranked id holds more
  than three games. (The overlay used to trust any id; with `--ranked` it never
  mattered, but without it that lobby would have been one enormous "set".)
- **Two games take it.** A set short of two was either still being played or
  abandoned. An abandoned one goes to whoever was ahead — the likeliest reading
  of a disconnect. One left level at 1-1 gets no result, and neither breaks a
  streak nor extends one.

On that archive it moves the numbers a fair way: best streak 14W → 12W, worst
10L → 8L, and the most-played opponent reads 1-32 in sets where 14-64 in games
hid how one-sided it was.

## Current rank

`report` and `publish` put the live ranked standing at the top of the page — tier,
rating, and this season's record — with a badge.

```
python -m slippi_stats rank WITCH#0
python -m slippi_stats rank --cached     # last known, without going online
```

It comes from `https://internal.slippi.gg/graphql`, the same endpoint the Slippi
Launcher uses; slippi.gg itself is a client-rendered app, so there is nothing on
the profile page to scrape.

Two things are worth knowing about how this works:

**The tier is computed here, not returned by the API.** The endpoint gives back a
`ratingOrdinal` and a `ratingUpdateCount`, and the tier is derived from them. The
thresholds in `rank.py` are transcribed from Project Slippi's own
`calculate_rank.ts`, including the rules that fewer than 5 rated sets shows as
*Pending* and that Master with a daily placement becomes *Grandmaster*. If Slippi
recalibrates, that table is the one thing to update.

**The badge is drawn, not downloaded.** It is inline SVG in Slippi's own tier
colours, which keeps the page self-contained — no external requests, works
offline, and no third-party artwork of unclear licence ends up on a public site.

A failed lookup never stops anything: the last successful result is cached in the
database, so `publish` falls back to it and says so. `--no-rank` skips the lookup
entirely.

### The witch hat

A decorative panel drawn in the same language as the real charts — gridlines,
connecting line, round markers — except the points trace a witch hat instead of
data. Alice's idea. It carries no numbers, no axis labels and no reference line,
because those are what turn a chart into a claim, and this one isn't making any.

Off by default. Turn it on per site in `publish.json`:

```json
"decoration": { "where": "top" }
```

`"top"` puts it beside the rank strip, `"stats"` under the stat tiles, `"off"`
removes it. `report --decor top` does the same for a one-off local report.

The green is `--witch: #16a34a`, picked because it clears 3:1 on *both* the light
and dark surfaces — the thing Alice flagged as the hard part. Change it in the
`:root` blocks of `report.py` if you want a different one; check any replacement
against both surfaces first.

## Stream overlays

```
slippi-stats overlay WITCH#0 --ranked
```

Serves five browser sources on `http://127.0.0.1:8777/` for OBS: `/rank`,
`/session`, `/delta`, `/live`, `/bar`, plus an index page listing them. Each is one
self-contained file with a transparent background and no outside requests, so
it composites straight onto a scene and works with the machine offline.

### Styling

`/style` is a picker: colour inputs, a few stand-in backdrops, the four real
overlays in iframes underneath, and the finished URL with a copy button. It
previews the actual pages rather than a mock-up of them, because the only
judge of "readable" is somebody looking at it over their own scene — and
iterating by hand-editing a URL and reloading an OBS source is a miserable
loop. It also prints the WCAG contrast of the text against whatever ends up
behind it, background composited over backdrop.

Every value is a query parameter, so the URL *is* the configuration — nothing
is stored:

| Key | Meaning |
|---|---|
| `ink` | text colour, or `light`/`dark` for the presets |
| `dim` | secondary text (defaults to `ink` at 62%) |
| `up` / `down` | the rating delta when it is positive / negative |
| `bg` | background behind the text; 8-digit hex carries the opacity |
| `shadow` | `auto` (default), `on`, `off`, or a colour for the halo |
| `size` `weight` `pad` `padh` `radius` | type and box metrics |
| `fill` | stretch the box to the full width of the source |
| `live` | `0` drops the `(1-0 live)` marker; only finished sets show |
| `hold` | seconds `/live` keeps a finished set on screen (default 6) |
| `label` | `1` puts "today" / "this stream" back after the `/delta` number |

Three details that matter more than they look:

- **Hex is accepted without the `#`, and that is the form that works.** Inside
  a URL `#` starts the fragment, so `?ink=#ffffff` never reaches the server at
  all. Eight-digit hex carries alpha, which gets opacity in without commas or
  brackets to escape.
- **Only hex is accepted.** The value is pasted straight into a stylesheet, so
  anything else — `red`, or `red;}body{display:none}` — would be writing rules
  of its own. Validation lives in `resolve_style`, not at the edge, so a page
  built in a test gets the same treatment as one built from a URL.
- **`/live` is the in-progress set on its own.** As a marker on the set
  counter it changed that line's width every time a game landed, so anyone
  who wanted the live score in a fixed spot had to crop a moving target out
  of a browser source. Alone it can be placed once and left. It hides the
  whole box between sets rather than just blanking the text — otherwise an
  opaque background would leave a coloured rectangle on the scene with
  nothing in it. `demo=1` paints a sample score so the picker has something
  to style; it is never included in a copied URL.
- **`/live` names the decider and holds the result.** Level at one apiece it
  says `Game 3` rather than `1-1` — the score already implies it, and the name
  reads better on stream. Both numbers come from `SET_WINS_NEEDED`, so they
  cannot drift from the set rules. A set won to two stays up for `hold`
  seconds (default 6), coloured `up` or `down` by who took it.
- **The hold is timed from when the set was *noticed*, not from the replay.**
  A replay is stamped when its game began, so timing from it would count the
  several minutes the game took and no hold worth having would ever fire. The
  Feed remembers when it first saw each set finish; one already over when the
  overlay starts is treated as history, so launching mid-session does not
  flash a stale result. And only a set *won to two* is held — an abandoned
  one is only called after 15 quiet minutes, and holding that would pop a
  score up a quarter of an hour late.
- **`live=0` leaves the marker out of the markup** rather than hiding it
  with CSS. The in-progress set is the one thing on the overlay that
  appears and vanishes mid-set, so a layout built around a fixed width
  may not want it; `paint()` still calls `txt("live", ...)` either way,
  and `txt` returns early on an element that is not there.
- **`shadow=auto` reads the background's alpha.** The halo earns its place on
  bare text over moving footage and does nothing but muddy the letters behind
  an opaque box, so it switches itself off at 50% opacity.

None of this needs a live connection to Dolphin. Finished replays give the
**set** record, grouped by the match id that ranked games carry, and slippi.gg
gives the rating. Sets rather than games on purpose: the rating moves per set,
so a set record is the number that matches the one beside it.

The `/delta` overlay is the one that could not exist without this program:
slippi.gg serves a single current number with no history behind it, so "+12.4
today" is only computable because `ratings.py` has been keeping the log.

Timing is event-driven rather than a fixed poll. The replay folder is rescanned
every 5 seconds — cheap, because `build_index` skips files whose size and mtime
it already knows — and slippi.gg is only asked every 90 seconds *unless* a new
replay just landed, in which case the lookup is brought forward to 8 seconds
after the game (the rating lands a moment behind the replay). So the number
moves seconds after a set ends without polling someone else's API in a loop.

A few deliberate choices:

- **Sets are grouped by match id and scored first-to-two**, because ranked is
  best of three. A 2-0 counts the moment the second replay lands rather than
  after a cooling-off period, which is the difference between an overlay that
  keeps up with the stream and one that trails it. A set that stops short of
  two is either the newest one — still being played, if a game has landed in
  the last 15 minutes — or one somebody left, in which case it goes to whoever
  was ahead; level at one apiece it stays undecided rather than invented.
  Games with no match id (unranked, direct) report no sets at all.
- **The window is `today` by default** — the local calendar day, which survives
  restarting the overlay mid-stream. WitchStats' `overlay.bat` passes
  `--window stream` instead: Alice streams twice on some days, and a second
  stream opening on the first one's `6-11` and `−36.5` was the wrong default for
  her. `stream` counts from the moment the overlay starts, and its delta is
  measured from the last reading before that stream's first game — which is
  where the previous stream ended, not the start of the day. `--window session` uses the same
  quiet-gap rule as the report; `--window stream` counts from launch.
- **The delta is anchored on the window's first game, not on the clock**, and
  reads `+0.0` when nothing has been played yet. Anchoring on the clock meant
  subtracting whatever reading happened to be newest in the log, which on a
  first run was weeks old — the overlay opened at "+63.7 today" before a game
  had been played. A baseline is also rejected as stale if any games were
  played between it and the window's first game, since those moved the rating
  in ways this window is not showing; the fallback is the reading the overlay
  itself takes on startup.
- **The server never blocks on the network.** A background thread owns the
  sqlite connection and refreshes one snapshot; request threads only read it.
  A slow or failed slippi.gg call cannot stall a browser source.
- **Loopback only.** It binds `127.0.0.1`: this is a stream machine, not a
  public service.
- **OBS is never pointed at the server directly.** It is pointed at
  `obs-overlay.html`, a launcher the server writes next to the database. A
  browser source aimed straight at `http://127.0.0.1:8777/...` breaks whenever
  OBS opens before the server is listening: the request is refused, OBS shows
  Chromium's own error page, and that page has none of our code on it —
  nothing to retry — so it stays blank until someone refreshes it by hand. A
  file on disk always loads. The launcher probes `/ping.js` every two seconds
  with a `<script>` tag (a page loaded from disk has no origin the server
  could grant CORS to, and a classic script load needs none) and
  `location.replace`s itself onto the real page the moment something answers,
  carrying the query string across. From there the page's own polling
  survives the server stopping and starting. It is rewritten only when its
  content changes, and a folder that cannot be written to falls back to the
  plain http URLs. Checked in Chromium 141 through the whole cycle: waits with
  the server down, hands over 1.4 s after it starts, fades and recovers when
  it dies and returns, and waits again after a restart.
- **Nothing paints from the startup placeholder.** A server that has only just
  started answers with `{"starting": true}` before its first snapshot, and the
  pages used to print `undefined-undefined sets` from it. They now stay blank
  for that second — and the first pass builds its snapshot from the cached
  rank *before* asking slippi.gg, whose timeout would otherwise hold every
  overlay blank for up to ten seconds at the start of a stream.
- **Failure is quiet.** If the server stops, the overlay keeps the last numbers
  on screen at reduced opacity rather than blanking out mid-broadcast.
- **A superseded page reloads itself.** OBS keeps the HTML it first loaded, so
  an updated overlay went on drawing the old fields against new data until
  somebody remembered to refresh the source — which is exactly how a removed
  game counter stayed on screen. Every response carries an md5 of this module;
  when it stops matching the stamp baked into the page, the page reloads.
  `window.name` survives that reload and records the stamp, so a mismatch that
  somehow never resolves cannot turn into a reload loop.

## Putting it online

The dashboard is a single self-contained HTML file — about 90 KB, no external
requests, no fonts or scripts fetched, no database shipped alongside it. So
hosting is just copying a file into a git repo, and `publish` does that.

One-time setup:

```
python -m slippi_stats publish --setup https://github.com/you/melee-stats.git
```

That writes `publish.json`, creates a `public/` folder, and initialises it as a
git repo. Then create the repo on GitHub (public, so Pages works on the free
plan) and turn on **Settings → Pages → Deploy from a branch → main → / (root)**.

Three things live outside this tool and have to be done once each:

1. **A git identity**, or git refuses to commit at all:
   `git config --global user.name "..."` and `git config --global user.email "..."`
2. **The repo has to exist** on GitHub, and be public.
3. **Sign in** so the push is allowed. The simplest route is the
   [GitHub CLI](https://cli.github.com/): `gh auth login`. Otherwise the Git
   Credential Manager will prompt on the first push.

`publish --check` reports all of these, ticked or not:

```
Setup check
  [ok]   git installed              git version 2.51.0
  [todo] git identity               not set — see below
  [ok]   remote in publish.json     https://github.com/you/melee-stats.git
  [ok]   site folder is a git repo  ...\slippi-stats\public
  [todo] remote reachable           needs sign-in — try: gh auth login
```

Re-running `--setup` with a URL just points it at a different repo; it keeps any
pages you have customised. `--setup --force` throws the config away and rebuilds
it from defaults.

After that, one command does everything:

```
python -m slippi_stats publish
```

It re-indexes any new replays, rebuilds every page, commits and pushes. The site
lands at `https://you.github.io/melee-stats/`, usually within a minute.

`publish.json` controls the site. Each entry becomes a page, and pages get a nav
bar linking to each other:

```json
{
  "title": "Rowlet — Melee stats",
  "output_dir": "public",
  "branch": "main",
  "remote": "https://github.com/you/melee-stats.git",
  "pages": [
    {"file": "index.html", "title": "Ranked", "code": "CROW#423",
     "min_games": 10, "filters": {"mode": "ranked"}},
    {"file": "all.html", "title": "All games", "code": "CROW#423",
     "filters": {}},
    {"file": "ranked-days.html", "title": "Ranked days only", "code": "CROW#423",
     "min_games": 5, "filters": {"mode": "ranked", "ranked_day": true}}
  ]
}
```

`filters` takes the same keys as the command-line filters. A misspelled filter
stops the build rather than quietly publishing the wrong games. Add a page per
character, per opponent, per year — anything `report` can do.

Useful flags: `--no-index` to publish what's already indexed, `--no-push` to
commit without pushing, `-m "message"` for the commit subject.

A publish where nothing happened makes no commit. Every Melee page stamps its
build time ("generated ...", "rank as of ...") on its sub-heading line, so a
rebuild always differs from the last one; a diff made only of that line is
dropped, and publish says "Nothing changed". New games, a new rating reading or
a new hitless attempt still commit as before.

### Challenge pages

A challenge is a goal, a start date and the rules, kept in `challenges.json`
beside `publish.json`. That file is tracked, so it reaches Alice with every
update: set a start date or add the next challenge, run `release.bat`, and her
site picks it up on her next publish with no edit to her `publish.json`.

```json
{"id": "dk-to-diamond", "code": "WITCH#0", "name": "Donkey Kong to Diamond",
 "short": "DK to Diamond", "goal": "Diamond 1", "character": "Donkey Kong",
 "rules": "Donkey Kong only, ranked", "start": "2026-12-01"}
```

- `goal` is a rank name or a plain rating. `character` is one character or
  `"random"`. `start` may be `null` while it is being decided.
- `code` is the account the challenge is played on, and `site` is whose site
  it goes on. `site` defaults to `code`. DK to Diamond is played on BUG#0 but
  lives on WITCH#0's site: `"code": "BUG#0", "site": "WITCH#0"`. Its games,
  rating readings and rank all come from BUG#0.
- `overlay CODE --challenge` shows the account the live challenge on CODE's
  site is played on, if that is a different one. `overlay.bat` and
  `stream-start.bat` use it, so Alice's stream overlay follows each challenge
  to its account with no edit on her side. With no live challenge it shows
  CODE.
- "Complete" is the first rating reading at or over the goal, on or after the
  start. It is stamped and stays stamped if the rating drops back, and the
  challenge's games and readings stop there, so the page becomes the run's
  archive. `completed` / `completed_rating` pin it by hand (Random to Plat).
- A `challenges` list in `publish.json` overrides fields for one machine,
  matched by `id`: `{"challenges": [{"id": "dk-to-diamond", "start": "2026-12-01"}]}`.
- `python -m slippi_stats challenge` prints where each one stands;
  `publish --check` validates the file.

A challenge can also be a hitless run, built from hitless-recorder's attempt
log (see Hitless pages below). It takes the hitless page's settings instead of
a goal:

```json
{"id": "ds2-hitless", "type": "hitless", "code": "WITCH#0",
 "name": "DS2 Any% Hitless", "short": "DS2 Any% Hitless"}
```

`data` defaults to `../hitless-recorder/data`. Any of `data`, `profile` and
`milestone` that the challenge leaves out comes from a hitless page already in
that machine's `publish.json`, and that page's `data` path wins, so her own
folder layout is respected.

`"challenges_only": true` at the top of `challenges.json` (it is set) makes the
site exactly its challenges. The menu is that player's challenges in the
order the file lists them (Random to Plat, DK to Diamond, DS2 Any% Hitless).
The Melee and hitless pages her `publish.json` lists for that player are left
out. The live Melee challenge is `index.html`. `"challenges_only": false` in a
`publish.json` turns it back off on that machine.

A page that publish built before and no longer builds is taken off the site.
Every generated page carries `<body class="viz-root">`, and only top-level
.html files with that mark are removed, from the folder and from the repo.
A README, a CNAME or a hand-made page stays.

Without `challenges_only`, for each challenge whose `code` has a Melee page on
the site (John's site has none, so nothing changes on it):

- The live challenge (under way, or not started yet) takes `index.html`. The
  page that was there moves to `ranked.html` and becomes "All ranked" if it
  showed ranked games. `"challenge_home": false` keeps index.html as it is and
  gives the challenge `<id>.html` at the front of the menu instead.
- A finished challenge becomes `<id>.html` at the end of the menu.
- The player's other pages get a one-line banner linking to the live one.
- A page can name a challenge itself (`{"file": "dk.html", "challenge":
  "dk-to-diamond"}`) and is then left where it is. `"challenge_pages": false`
  switches all of this off.

A challenge page differs from a normal one where Random to Plat showed it had
to:

- A progress hero comes first: rating, points to the goal, change since the
  start, best so far, and the road to the goal with the rank steps on it.
  With a live rank it also prints both records, labelled: Slippi's sets this
  season and the page's challenge games.
- Games are ranked, in the window, on the challenge's character. Before the
  start they are every ranked game on that character, and the hero says so.
- The rating chart covers the challenge's window. It leaves out the placement
  placeholder readings (the 1100 that stretched the last chart's axis) and
  marks each season reset. The table lists the last 20 sessions.
- Rates under 30 games are faded, every bar carries its 95% range, and the
  matchup minimum is 20 games. The first-game tile only gets a colour once it
  has 30 games behind it.
- Session buckets fit the player: with long sittings, "game in session" uses
  1, 2-3, 4-5, 6-10, 11-15 ... until the last bucket holds a real sample.
- One-character runs drop Pick Rate, the character cards and "Mostly played".
  In their place come Matchups (each bar links to that matchup's line over
  time) and a counterpick grid: opponents with 20+ games, by stage, with
  green or red where a cell is clearly above or below the overall rate.
  Random runs keep the character cards but still drop "Mostly played".
- No free-ranked-day block: it stays on the general pages.

### Hitless pages

A page can also be built from [hitless-recorder](../hitless-recorder)'s attempt
log instead of replays -- the DS2 SOTFS hitless challenge. Add it to `pages`
like any other; it gets the same nav, stylesheet and theme toggle:

```json
{"file": "ds2-hitless.html", "title": "DS2 Hitless", "type": "hitless",
 "data": "../hitless-recorder/data", "profile": "Hitless",
 "milestone": "Twin Dragon Riders"}
```

- `data` is hitless-recorder's `data` folder. Relative paths start from the
  folder `publish.json` is in.
- `profile` is the AutoHitCounter profile to show. Leave it out to follow the
  newest attempt's profile, so a new route in a new profile takes over.
- `milestone` picks the split for the "Reached ... hitless" tile, in your own
  words: matching ignores spaces and capitals and accepts part of a name, so
  "Twin Dragon Riders" finds AutoHitCounter's "Dragonriders". Leave it out for
  the last split. A typo only changes that tile, and publish says so.
- No connect code, no rank lookup, no filters.

It covers both kinds of run: hitless attempts that reset on the first hit, and
no-reset runs played to the end through every hit (how the route gets learned).

Tiles, in Alice's order: attempts, time in runs, reached-milestone, nemesis
(most first hits), PB (fewest hits in a completed run, faster run breaks a tie;
"Hitless" once there is one), hitless finishes. Then:

- "Where the first hit lands": one bar per split, how many runs took their
  first hit there (in a hitless attempt, where it ends). Reached / rate /
  median clear are in its table view.
- "Hits per split": every hit, as hits per run among the runs that played the
  split; total, runs and clean % in the table view.
- "Progress over time": how far each attempt got before its first hit (faint
  dots), a rolling average of the last 10, and the best so far as a stepped
  green line, stream breaks marked.
- "Completed runs" (once there is one): hits per finished run with the PB as a
  stepped green line.
- The run history: date, a progress bar for the whole run (solid to the first
  hit, faint after, a red mark on every split with hits, "9/15"), where it
  ended, hits, in-game time. Beside it, a no-script panel with any run's
  splits and hits, opening on the PB.

Repeated split names, like her two "The Rotten x2", are numbered so they read
apart.

A stream is attempts with less than two hours between one ending and the next
starting. That is measured start to end, because a full DS2 run alone is longer
than two hours.

The page never stops a publish: a wrong `data` path renders a page saying so and
publish prints a heads-up, and the Melee pages still go out. It is also
deterministic -- its "updated" time is the last attempt's, not the build's -- so
publishing with no new attempts changes nothing there.

Note on what's public: the pages include opponent connect codes and Slippi
display names in the head-to-head and recent-games tables. No Slippi user IDs,
no file paths and no replay filenames ever reach the HTML.

## Streamer.bot: start and end of stream

`stream-start.bat` and `stream-end.bat` exist so that Streamer.bot can run
them from its OBS Studio triggers, **Streaming Started** and **Streaming
Stopped**, with Core → System → Run a Program. SETUP.md walks Alice through it.
Both update first, as the other .bat files do, and neither waits for a key.

- start: launches `overlay WITCH#0 --challenge --ranked --window stream`
  without opening a browser. If `..\hitless-recorder` exists, it updates the recorder and runs
  `hitless watch`. Each runs in its own minimised window. Running it twice is
  harmless: a second server cannot bind the port and a second recorder refuses
  its lock, so the duplicate closes. Nothing has to be up first, because the
  OBS launcher page waits for the server and the recorder waits for
  AutoHitCounter.
- end: runs `publish --quiet` and appends its output to `publish.log`, which
  is untracked, so updates never touch it. This also gives the rating log a
  reading at the end of every stream, which the post-mortem asked for.
- Nothing is stopped at the end of the stream. The overlay and the recorder
  keep running until their windows are closed. The next stream start reuses
  them.

## Updates

Alice's copy updates itself from `REMOTE` in `update.py`. `publish.bat`,
`overlay.bat`, `check.bat` and `setup.bat` run it first: fetch `origin/main` and
fast-forward. The first run in a zip-installed folder turns the folder into a
clone in place (`init`, `fetch`, `reset` the index, `checkout` tracked files).
It never blocks the run and never overwrites a hand-edited file: offline, signed
out or diverged all print one line and carry on.

`.gitignore` is a whitelist: only the package, tests, `update.py`, the .bat
files, the two guides and `ratings.csv` are tracked. `slippi.db`,
`publish.json`, `public/`, overlay pages and previews are never pushed, so an
update can't touch them.

The .bat files call the updater inside one parenthesised block and then
re-launch themselves with `--updated`. cmd reads a parenthesised block whole
before running it, so the update can replace the running .bat safely. (cmd reads
plain batch files a line at a time by byte offset, so rewriting one mid-run
corrupts it.)

Releasing: run `release.bat`. It runs the tests and, if they pass, commits what
`.gitignore` lets through, asks for a one-line note (Alice sees it in her update
message), and pushes. Nothing reaches her until then. `release.bat` and the
`no-updates` marker are gitignored; the marker keeps this working copy from
updating itself.

## How a win is decided

Slippi 3.13+ writes **player placements** into the Game End event, and that is the
primary source. Two corrections sit on top of it:

- A **quit-out loses.** When the game ended by LRAS, the player who quit is the
  loser — placements can disagree on games that were aborted in the first seconds,
  and there they are simply wrong.
- **Games under 30 seconds, and undecided games, don't count.** Any netplay folder
  accumulates instant rage-quits and mis-starts; counting them would quietly skew
  every number. `--include-unfinished` puts them back.

Every win rate is shown next to the number of games behind it, so a 100% off three
games can't pass for a trend. If you want that stated as an interval, each row
returned by `slippi_stats.stats` also carries `ci_low` / `ci_high` (a 95% Wilson
interval) — it just isn't printed.

## Timezones

Dates and hours are local, which is what makes "win rate by day" mean anything.
By default that's **this machine's own clock**, which is the right answer whenever
you play on the machine you're indexing from — and it gets DST right.

`--tz America/New_York` names a specific zone instead, but Windows ships without a
timezone database, so `zoneinfo` can't resolve names there unless you
`pip install tzdata`. If a zone the index remembered can't be resolved, indexing
warns and falls back to local time rather than stopping; `--tz local` clears the
remembered value for good. Naming a zone explicitly on the command line *does*
fail if it can't be resolved — quietly using a different zone than you asked for
would be worse.

## One database, one replay folder

`index` remembers its folder, and paths are stored relative to it. Pointing an
existing database at a *different* folder would re-key every path and prune the
rest of the archive away, so it's refused:

```
python -m slippi_stats --db 2026-08.db index "...\Slippi\2026-08"   # separate index
python -m slippi_stats index --new-root "...\Slippi\2026-08"        # re-root this one
```

To index just part of your archive, give it its own `--db`. To re-scan everything,
run `index` with no folder at all.

## The database

`slippi.db` is plain SQLite with two tables worth knowing:

```sql
-- every game you have a replay for
SELECT stage, COUNT(*) FROM games WHERE mode='ranked' GROUP BY stage;

-- one row per player per game; `won` is 1, 0, or NULL for undecided
SELECT me.character, AVG(me.won)
FROM players me JOIN games g ON g.path = me.path
WHERE me.code = 'CROW#423' AND g.has_result = 1
GROUP BY me.character;
```

Paths are stored relative to the replay folder, so the index survives moving or
renaming it. Query it with `sqlite3`, pandas, or anything else.

## Using it as a library

```python
from slippi_stats.parser import parse_file

g = parse_file(r"C:\Users\jnich\Documents\Slippi\2026-08\Game_20260819T155503.slp")
print(g.stage, g.mode, g.duration_seconds)
for p in g.humans:
    print(p.port, p.connect_code, p.character, "won" if p.port == g.winner_port else "lost")
```

## Layout

```
slippi_stats/
  parser.py   .slp header + result reader (the interesting part)
  ubjson.py   minimal UBJSON decoder for the metadata block
  ids.py      character / stage / end-method tables
  index.py    folder -> SQLite
  stats.py    the queries
  charts.py   inline SVG
  report.py   HTML dashboard
  hitless.py  the hitless-run page (reads hitless-recorder's attempts.jsonl)
  cli.py      command line
tests/        run: python -m unittest discover -s tests
```

Tests build .slp files byte-for-byte in memory, so the field offsets are pinned
without needing a replay on disk. To also run them over your real archive:

```
set SLIPPI_TEST_ROOT=C:\Users\jnich\Documents\Slippi
python -m unittest discover -s tests
```

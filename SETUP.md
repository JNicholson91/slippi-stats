# WitchStats — setup

This reads your Slippi replays and turns them into a stats page your viewers can
look at. Once it's set up, updating it is one double-click.

You'll do the setup once. It takes about ten minutes, and most of that is
waiting for two installers.

---

## Before you start

You need a **GitHub account**, and John needs to have added you to the
**WitchStats** repository so you're allowed to upload to it. If you haven't got
an email invite from GitHub, ask him for one and accept it before you begin.

If you don't have a GitHub account yet: <https://github.com/signup>. It's free,
and you'll only ever use it for this.

---

## Step 1 — Install Python

Python is the language this tool is written in. Your computer probably doesn't
have it yet.

1. Go to <https://www.python.org/downloads/>
2. Click the big yellow **Download Python** button
3. Run the file it downloads
4. **On the first screen, tick the box that says "Add python.exe to PATH."**
   It's small, near the bottom, and it's easy to miss. Nothing works without it.
5. Click **Install Now** and wait for it to finish

## Step 2 — Install Git

Git is what uploads the page to the internet.

1. Go to <https://git-scm.com/download/win>
2. Run the installer
3. Click **Next** through every screen — all the defaults are fine
4. Click **Install**, then **Finish**

## Step 3 — Put the folder somewhere sensible

Unzip the `slippi-stats` folder John sent you and put it somewhere you'll find
again — `Documents` is a good spot. Don't leave it inside the zip file.

## Step 4 — Double-click `setup.bat`

Open the folder and double-click **`setup.bat`**. A black window opens and walks
through everything.

It will ask you for:

- **Your name and email**, if Git doesn't already know them. This just labels
  your uploads. Any name is fine.
- **Where your replays are**, but only if it can't find them on its own. If it
  asks, open Slippi Launcher → Settings and copy the *Replay Root Directory*.

Then it reads your replays (a minute or two the first time — after this it only
looks at new ones) and uploads your page.

**A GitHub sign-in window may pop up the first time.** Sign in and allow it.
That happens once, then it remembers.

When it's done it'll print your link.

## Step 5 — Turn the website on

One last thing, in your browser. GitHub needs to be told to actually serve the
page:

1. Go to <https://github.com/JNicholson91/WitchStats>
2. Click **Settings** (the tab along the top, on the right)
3. Click **Pages** in the left sidebar
4. Under **Source**, choose **Deploy from a branch**
5. Set the branch to **main** and the folder to **/ (root)**
6. Click **Save**

Wait a minute, then open:

### https://jnicholson91.github.io/WitchStats/

That's the link to put in your panels or drop in chat.

---

## After every stream

Double-click **`publish.bat`**. That's the whole routine — it picks up your new
games, rebuilds the page and uploads it. Give it a minute, then refresh.

You can run it as often as you like. If nothing new has happened it just says so
and stops.

### Let Streamer.bot do it for you

Streamer.bot can do the start and the end of every stream for you, so you never
have to remember. It needs its OBS connection, which you already have from the
scene commands. You set this up once, in about five minutes.

**When the stream starts** it opens the stats overlays and the hitless recorder,
each in a small minimised window. Leave those windows alone while you stream.
Starting them twice does no harm: the second copy notices the first and closes.

**When the stream ends** it publishes your site. A window opens for a minute and
closes by itself. If the site didn't update, open `publish.log` in this folder:
the newest entry is at the bottom and says what went wrong.

You make two actions in Streamer.bot, one for each event:

1. Go to the **Actions** tab. Right-click in the Actions list, choose **Add**,
   name it `WitchStats stream start`, and press OK.
2. With that action selected, right-click in the **Sub-Actions** box and pick
   **Core → System → Run a Program**.
   - **Command:** the full path to `stream-start.bat` in this folder, e.g.
     `C:\Users\<you>\Documents\slippi-stats\stream-start.bat`
   - **Working Directory:** this folder, e.g.
     `C:\Users\<you>\Documents\slippi-stats`
   - Leave the rest empty and press OK.
3. Right-click in the **Triggers** box and pick **OBS Studio → Streaming Started**.
4. Make a second action the same way: name it `WitchStats stream end`, set its
   Command to `stream-end.bat` (same folder), and give it the
   **OBS Studio → Streaming Stopped** trigger.

To test it, right-click each action and pick **Test**. The first should open the
two minimised windows, and the second should publish.

You can still double-click `publish.bat` whenever you like. It does the same
thing.

### Updates happen by themselves

`publish.bat`, `overlay.bat`, `check.bat` and the two stream files check for a new version every time
you open them and update themselves first, showing a line like:

    [ok] updated:
         - DS2 page shows split times

There's nothing to download or unzip. If you're offline or something stops the
update, it says so and carries on with the version you have. Your replays,
`publish.json` and your site are never touched by an update.

### Your Dark Souls 2 page

The **DS2 Any% Hitless** tab is built from the hitless recorder (the `record.bat` you
run alongside AutoHitCounter). There is nothing extra to do: the same
`publish.bat` updates it after every stream, Melee or Dark Souls or both. A
stream with no Melee games just adds your DS2 attempts, and the other way round.

The page only knows about attempts the recorder saw, so start `record.bat`
before your first run.

---

## Stream overlays (OBS)

Double-click **`overlay.bat`** when you go live and leave that black window
open. It doesn't matter whether OBS is already open — the overlays wait for it
and fill in by themselves. A page opens listing them:

| Overlay | Shows |
| --- | --- |
| **rank** | rank badge, tier, rating, season record |
| **session** | sets won and lost today, plus the set in progress |
| **delta** | how far your rating has moved this stream, e.g. **+12.4** — just the number |
| **live** | just the set you're playing right now — **1-0**, then **Game 3** at one apiece, then the final score for a few seconds (green if you took it, red if not) — blank between sets |
| **bar** | all three on one line |

To add one in OBS: **+** under Sources → **Browser** → leave **Local file**
unticked → paste the URL from that page → set the width to about 600 and the
height to 80 → **OK**. Leave everything else alone; the overlay has no
background of its own, so your scene shows through.

The URLs start `file:///` — they point at a small file in your slippi-stats
folder rather than straight at the overlay window. That's the part that means
you never have to refresh: OBS can always open a file, so if the black window
isn't running yet the overlay just waits for it.

> **If your overlays currently start with `http://127.0.0.1`**, swap them for
> the new `file:///` ones once — copy them from the page `overlay.bat` opens,
> or from the colour picker. The old ones still work, but they're the ones that
> needed refreshing whenever OBS opened before the black window.

### Choosing the colours

Open **`http://127.0.0.1:8777/style`** in a browser. Pick the text colour, the
background and its opacity, the size — the overlays underneath change as you
go, and you can flip the backdrop between a dark scene, a bright one and busy
footage to check it reads against all three. When it looks right, hit **copy**
next to the overlay you want and paste that URL into OBS.

Two things worth knowing:

- Turning the **background** up past about half switches the halo off by
  itself. The halo is there to keep plain text legible on top of moving
  footage; once there's something solid behind the letters it just smudges
  them.
- **In-progress set** decides whether `(1-0 live)` rides along on the set
  counter. Leave it on and that line grows and shrinks mid-set; turn it off
  and only finished sets ever appear there. If you want the live score but
  somewhere of its own, turn it off here and add **`/live`** as a separate
  browser source — it sits wherever you put it and disappears between sets,
  so there is nothing to crop.
- **Hold a finished set** is how many seconds `/live` keeps the final score
  up after a set ends before it disappears. 6 by default; 0 makes it vanish
  the moment the set is over.
- Nothing is saved anywhere — **the URL is the setting**. Keep it somewhere if
  you want to reuse it, or just build it again.

Everything updates by itself a few seconds after each game finishes — you never
have to touch it mid-stream. Closing the black window stops the overlays; your
scene keeps whatever number was last on screen until you close OBS, so nothing
disappears mid-broadcast.

When there's a new version, the overlays pick it up and reload themselves the
next time you start them — you don't have to do anything.

The numbers cover **this stream**: every time you start `overlay.bat` the set
count goes back to **0-0** and the rating counter to **+0.0**, then counts only
games from that point on. Streaming twice in a day? Close the black window
after the first stream and start it again for the second.

That also means restarting `overlay.bat` in the middle of a stream starts the
count over, so leave the black window open until you're done.

---

## If something goes wrong

Double-click **`check.bat`**. It prints a list of what's set up and what isn't:

```
Setup check
  [ok]   git installed              git version 2.51.0
  [todo] git identity               not set — see below
  [ok]   remote in publish.json     https://github.com/JNicholson91/WitchStats.git
  [ok]   site folder is a git repo  ...\slippi-stats\public
```

Anything marked `[todo]` is what's left to do, and it tells you the fix.

**The three things that usually go wrong:**

| What you see | What it means |
|---|---|
| `'python' is not recognized` | Step 1's PATH box wasn't ticked. Re-run the Python installer, choose **Modify**, and make sure PATH is on. |
| `Permission denied` or `403` when uploading | You're not on the repo yet. Ask John for the collaborator invite. |
| The page loads but says 404 | Step 5 hasn't been done, or it hasn't finished. Wait a minute and refresh. |
| `Heads up: 3 pages came out empty` | Your connect code doesn't match your replays. It prints the codes it *did* find — see below. |

### "Pages came out empty"

This means it read your replays fine but found no games under `WITCH#0`. It'll
print what it did find:

```
Heads up: 3 pages came out empty - no games found for WITCH#0.
Connect codes that ARE in your replays:
  WTCH#12    1,204 games  (witchy)
  ...
```

Open `publish.json` in Notepad, replace `WITCH#0` with the right one everywhere
it appears, save, and double-click `publish.bat` again.

If it lists *nothing*, it's reading the wrong folder. Delete `slippi.db` from
the folder and run `setup.bat` again — it'll ask you where your replays are.

---

## Your rating chart

Slippi only ever tells us the rating you have *right now* — it keeps no
history. So the page builds one: every time you run `publish.bat`, it writes
down today's rating, and the chart joins the dots. Each point shows the
character you played most since the previous one.

The ratings you'd already written down are in `ratings.csv`. Double-click
**`backfill.bat`** once to load them. Running it twice is harmless — anything
already stored is left alone.

After that there is nothing to do. Just keep running `publish.bat` after you
play, and the line grows on its own. Miss a few days and the line simply jumps
from one reading to the next; nothing breaks.

The chart also draws the rank cutoffs, so you can see how close the next one is.

### Your challenge pages

Your site is your challenges, one tab each:

- **Random to Plat**: stamped "Completed 2026-11-17 at 1752.5". It stays like
  that, even if your rating moves later.
- **DK to Diamond**: the front page. It opens with your progress: your rating,
  how far it is to Diamond 1, how much you have climbed since the start, and
  your best so far. Below that come only your Donkey Kong ranked games from the
  start date, with your matchups and the stages to take each one to. Until John
  sets the start date it says "Start date to be announced" and shows every
  ranked Donkey Kong game you have played so far.
- **DS2 Any% Hitless**: your Dark Souls runs from the hitless recorder.

John sets these up, and they arrive with the automatic updates, so there is
nothing for you to edit. The old All games, All ranked and Ranked days only
pages come off the site the next time you run `publish.bat`.

---

## Making it yours

Open `publish.json` in Notepad to change things:

- **`"title"`** — what shows in the browser tab. Change it to whatever you like.
- **`"min_games"`** (on the first page in `"pages"`) — hides characters and
  stages with fewer games than this, so one lucky game cannot show up as a
  100%. Your challenge pages use it too.

The tabs themselves come from John's challenge list, not from `"pages"`, so
editing the other pages there no longer changes the site.

Save the file, double-click `publish.bat`, and the site updates.

Anything beyond that, ask John — there's a full `README.md` in the folder with
every option in it.

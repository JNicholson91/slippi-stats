"""Build a small static site from the index and push it to GitHub Pages.

The dashboard is already a single self-contained HTML file with no external
requests, so "hosting" is only ever copying files into a git repo and pushing.
Everything here is that, plus the bookkeeping to make it one command.
"""

import json
import os
import re
import subprocess
import sys
from datetime import datetime

from . import hitless as hitless_mod
from . import index as index_mod
from . import rank as rank_mod
from . import report as report_mod
from . import stats as stats_mod
from .parser import normalize_code

CONFIG_NAME = "publish.json"

# Keys of stats.Filters that a page may set. Anything else in the config is a
# typo, and a typo that silently publishes the wrong games is worse than a stop.
FILTER_KEYS = {"mode", "since", "until", "character", "opponent_character",
               "opponent_code", "stage", "weekday", "ranked_day",
               "include_unfinished"}


# Page types. A page with no "type" is a Melee dashboard for its "code"; a
# "hitless" page is built from hitless-recorder's attempt log in "data".
PAGE_TYPES = ("melee", "hitless")


class PublishError(RuntimeError):
    pass


def is_hitless(page):
    return page.get("type") == "hitless"


def default_config(code):
    return {
        "title": "%s — Melee stats" % code,
        "output_dir": "public",
        "branch": "main",
        "remote": "",
        "decoration": {"where": "top"},
        "pages": [
            {"file": "index.html", "title": "Ranked",
             "code": code, "min_games": 10, "filters": {"mode": "ranked"}},
            {"file": "all.html", "title": "All games",
             "code": code, "filters": {}},
            {"file": "ranked-days.html", "title": "Ranked days only",
             "code": code, "min_games": 5,
             "filters": {"mode": "ranked", "ranked_day": True}},
        ],
    }


def config_path(db_path):
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), CONFIG_NAME)


def load_config(path):
    if not os.path.exists(path):
        raise PublishError(
            "No %s yet. Run `publish --setup <git remote url>` once to create it."
            % os.path.basename(path))
    with open(path, encoding="utf-8") as fh:
        try:
            return json.load(fh)
        except ValueError as exc:
            raise PublishError("%s is not valid JSON: %s" % (path, exc))


def save_config(path, config):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2)
        fh.write("\n")


# --- git ----------------------------------------------------------------

def git(args, cwd, capture=True, allow_prompt=True):
    """Run git. `capture=False` lets it talk to the terminal directly.

    That matters for `push`: the first one usually pops a credential helper, and
    a captured prompt is an invisible hang. `allow_prompt=False` is for checks
    that must fail fast rather than block waiting for a password.
    """
    env = dict(os.environ)
    if not allow_prompt:
        env["GIT_TERMINAL_PROMPT"] = "0"
        env.setdefault("GIT_ASKPASS", "echo")
    try:
        done = subprocess.run(["git"] + list(args), cwd=cwd, text=True, env=env,
                              capture_output=capture)
    except FileNotFoundError:
        raise PublishError(
            "git is not installed, or not on PATH. Install it from "
            "https://git-scm.com/downloads and try again.")
    if not capture:
        return done.returncode, "", ""
    return done.returncode, done.stdout.strip(), done.stderr.strip()


def git_or_raise(args, cwd, what):
    code, out, err = git(args, cwd)
    if code != 0:
        raise PublishError("%s failed:\n  git %s\n  %s"
                           % (what, " ".join(args), err or out))
    return out


def ensure_repo(directory, remote, branch):
    """Make `directory` a git repo on `branch` pointed at `remote`."""
    os.makedirs(directory, exist_ok=True)
    if not os.path.isdir(os.path.join(directory, ".git")):
        git_or_raise(["init"], directory, "git init")
        git_or_raise(["checkout", "-B", branch], directory, "creating the branch")
    if remote:
        code, current, _ = git(["remote", "get-url", "origin"], directory)
        if code != 0:
            git_or_raise(["remote", "add", "origin", remote], directory,
                         "adding the remote")
        elif current != remote:
            git_or_raise(["remote", "set-url", "origin", remote], directory,
                         "updating the remote")
    # GitHub runs Jekyll over Pages sites by default, which quietly drops files
    # and folders beginning with an underscore. This opts out.
    nojekyll = os.path.join(directory, ".nojekyll")
    if not os.path.exists(nojekyll):
        open(nojekyll, "w").close()


def adopt_remote_tip(out_dir, branch):
    """Point the local branch at the remote's, keeping the freshly built site.

    The published site is *generated*, so merging it with what is already on
    the remote is the wrong idea: the local build is simply the newer version
    of every file it produces. Rebasing tried to replay "add index.html" onto a
    branch that already had index.html, which conflicts on every file -- and
    that is guaranteed to happen whenever `public/` starts from a fresh
    `git init`, as it does every time this folder is unzipped somewhere new.

    So: take the remote tip as our parent, keep the working tree we just built,
    and restore any file the remote has that we do not generate -- a README, a
    CNAME -- so publishing never deletes someone else's work.

    Returns a short note if the remote had anything, else None.
    """
    # Not captured: this is the call that may trigger the credential prompt.
    code, _, _ = git(["fetch", "origin", branch], out_dir, capture=False)
    if code != 0:
        return None                      # offline or no such branch yet

    upstream = "origin/%s" % branch
    if git(["rev-parse", "--verify", upstream], out_dir)[0] != 0:
        return None                      # remote branch does not exist yet

    git_or_raise(["reset", "--mixed", upstream], out_dir,
                 "catching up with the remote")

    # Anything now listed as deleted exists on the remote but is not part of
    # the generated site. Put it back before staging.
    kept = [line for line in
            git(["ls-files", "--deleted"], out_dir)[1].splitlines() if line]
    if kept:
        git_or_raise(["checkout", "--"] + kept, out_dir,
                     "restoring files the site does not generate")
        return "kept %s from the repo" % ", ".join(kept[:3])
    return None


def pages_url(remote):
    """Work out the github.io URL a remote will publish to."""
    if not remote:
        return None
    m = re.search(r"github\.com[:/]+([^/]+)/(.+?)(?:\.git)?/?$", remote)
    if not m:
        return None
    user, repo = m.group(1), m.group(2)
    if repo.lower() == "%s.github.io" % user.lower():
        return "https://%s.github.io/" % user.lower()
    return "https://%s.github.io/%s/" % (user.lower(), repo)


# --- building -----------------------------------------------------------

def _filters_for(page, conn):
    raw = page.get("filters") or {}
    unknown = set(raw) - FILTER_KEYS
    if unknown:
        raise PublishError(
            "page %r has unknown filter(s): %s\nValid filters: %s"
            % (page.get("file", "?"), ", ".join(sorted(unknown)),
               ", ".join(sorted(FILTER_KEYS))))
    return stats_mod.Filters(
        ranked_day_config=index_mod.load_ranked_day(conn), **raw)


def build_site(conn, config, out_dir, fetch_rank=True, on_rank=None, base_dir=None):
    """Render every configured page into `out_dir`.

    Returns a row per page with its file name, code and game count (for a
    hitless page: its attempt count). Ranks are looked up once per connect
    code, not once per page. A hitless page's relative "data" path is taken
    from `base_dir`, the folder publish.json lives in.
    """
    if base_dir is None:
        base_dir = os.path.dirname(os.path.abspath(out_dir))
    pages = config.get("pages") or []
    if not pages:
        raise PublishError("%s lists no pages to build." % CONFIG_NAME)

    # Validate every page before writing anything, so a typo in the last one
    # cannot leave a half-published site behind.
    for page in pages:
        kind = page.get("type", "melee")
        if kind not in PAGE_TYPES:
            raise PublishError('page %r has an unknown "type": %s\nValid types: %s'
                               % (page.get("file", "?"), kind, ", ".join(PAGE_TYPES)))
        if is_hitless(page):
            if "file" not in page or not page.get("data"):
                raise PublishError('a hitless page needs a "file" and a "data" folder '
                                   '(hitless-recorder\'s data folder): %r' % page)
        elif "file" not in page or "code" not in page:
            raise PublishError('every page needs a "file" and a "code": %r' % page)

    nav = [{"title": p.get("title") or p["file"], "href": p["file"]}
           for p in pages]
    os.makedirs(out_dir, exist_ok=True)
    written = []
    ranks = {}

    for page in pages:
        page_nav = [dict(item, active=item["href"] == page["file"]) for item in nav]
        if is_hitless(page):
            written.append(_build_hitless(page, config, out_dir, base_dir, page_nav))
            continue
        code = normalize_code(page["code"])
        if code not in ranks:
            if fetch_rank:
                data, error = rank_mod.refresh(conn, code)
            else:
                data, error = rank_mod.load_cached(conn, code), None
            ranks[code] = data
            if on_rank:
                on_rank(code, data, error)
        filters = _filters_for(page, conn)
        sort = page.get("sort", config.get("sort", "rate"))
        if sort not in report_mod.SORTS:
            raise PublishError(
                "page %r has an unknown sort: %s\nValid sorts: %s"
                % (page.get("file", "?"), sort, ", ".join(report_mod.SORTS)))

        html = report_mod.render(
            conn, code, filters,
            min_games=page.get("min_games", 1),
            recent=page.get("recent", 40),
            short_under=page.get("short_under", config.get("short_under")),
            long_over=page.get("long_over", config.get("long_over")),
            sort=sort,
            goal_rank=page.get("goal_rank", config.get("goal_rank")),
            nav=page_nav,
            site_title=config.get("title"),
            rank_data=ranks.get(code),
            decoration=config.get("decoration"))

        target = os.path.join(out_dir, page["file"])
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(html)
        # Carry the game count back so the caller can flag a page that came out
        # empty -- almost always a mistyped connect code or the wrong replay
        # folder, and a page of dashes explains neither.
        written.append({
            "kind": "melee",
            "file": page["file"],
            "code": code,
            "games": stats_mod.overview(conn, code, filters).get("games") or 0,
        })
    return written


def _build_hitless(page, config, out_dir, base_dir, page_nav):
    """Render a hitless page. Never fails the publish over the attempt log:
    a missing folder renders an explanatory page and comes back as `problem`."""
    data_dir = page["data"]
    if not os.path.isabs(data_dir):
        data_dir = os.path.normpath(os.path.join(base_dir, data_dir))
    rows, problem = hitless_mod.load(data_dir)
    html = hitless_mod.render(rows, nav=page_nav, site_title=config.get("title"),
                              title=page.get("title") or "Hitless runs",
                              profile=page.get("profile"),
                              decoration=config.get("decoration"), problem=problem)
    with open(os.path.join(out_dir, page["file"]), "w", encoding="utf-8") as fh:
        fh.write(html)
    attempts, profile = hitless_mod.select(rows, page.get("profile"))
    return {"kind": "hitless", "file": page["file"], "code": None, "games": None,
            "attempts": len(attempts), "profile": profile, "problem": problem,
            "data": data_dir}


# Every Melee page carries "generated <time>" and "rank as of <time>" on its
# sub-heading line, so a rebuild with nothing new still differs from the last
# one. A diff made only of that line is not news.
_STAMP_LINE = re.compile(r'^[+-]<p class="sub">.*generated \d{4}-\d{2}-\d{2} \d{2}:\d{2}')


def _only_build_stamps_changed(out_dir):
    code, diff, _ = git(["diff", "--cached", "-U0", "--no-color", "--no-ext-diff"], out_dir)
    if code != 0:
        return False
    changed = [line for line in diff.splitlines()
               if line[:1] in "+-" and not line.startswith(("+++", "---"))]
    return bool(changed) and all(_STAMP_LINE.match(line) for line in changed)


def publish(db_path, config, out_dir, push=True, message=None, force=False):
    """Commit the built site and push it. Returns the commit subject."""
    branch = config.get("branch", "main")
    ensure_repo(out_dir, config.get("remote", ""), branch)

    # Catch up with the remote *before* committing, so the new commit sits on
    # top of what is published rather than beside it.
    if push and config.get("remote") and not force:
        note = adopt_remote_tip(out_dir, branch)
        if note:
            print("  %s" % note)

    git_or_raise(["add", "-A"], out_dir, "staging the site")

    code, staged, _ = git(["diff", "--cached", "--quiet"], out_dir)
    if code == 0:
        return None  # nothing changed since the last publish
    if _only_build_stamps_changed(out_dir):
        # Only the build time moved: no new games, attempts or rating. Leave the
        # files as built but make no commit, so the site's history only grows
        # when something actually happened.
        git(["reset", "-q"], out_dir)
        return None

    subject = message or ("stats update %s"
                          % datetime.now().strftime("%Y-%m-%d %H:%M"))
    code, out, err = git(["commit", "-m", subject], out_dir)
    if code != 0:
        if "user.email" in (err + out) or "user.name" in (err + out):
            raise PublishError(identity_help(out_dir))
        raise PublishError("commit failed:\n  %s" % (err or out))

    if push:
        if not config.get("remote"):
            raise PublishError(
                "The commit is saved, but publish.json has no \"remote\" yet, so "
                "there is nowhere to push it.\nRun:\n"
                "  python -m slippi_stats publish --setup <your repo url>")
        args = ["push", "-u", "origin", branch]
        if force:
            # --force-with-lease, not --force: still refuses if the remote moved
            # since our last fetch.
            args = ["push", "--force-with-lease", "-u", "origin", branch]
        # Not captured: the first push often opens a credential prompt, and a
        # captured prompt is an invisible hang.
        code, _, _ = git(args, out_dir, capture=False)
        if code != 0:
            raise PublishError(_push_help(out_dir, branch))
    return subject


def _push_help(out_dir, branch):
    """Work out why the push failed, using local checks rather than guesswork."""
    upstream = "origin/%s" % branch
    code, behind, _ = git(["rev-list", "--count", "HEAD..%s" % upstream], out_dir)
    if code == 0 and behind not in ("0", ""):
        return ("The repo has %s commit(s) this machine does not have yet, so "
                "git refused to overwrite them.\n"
                "Run publish again — it now pulls those in first.\n"
                "If it keeps failing, overwrite the repo with what is here:\n"
                "  python -m slippi_stats publish --force-push" % behind)
    return (
        "The push failed — git's own message is just above.\n\n"
        "The usual causes:\n"
        "  * Not signed in, or no write access to the repo. Sign in with:\n"
        "      gh auth login\n"
        "    and make sure you have accepted any collaborator invite.\n"
        "  * The repo or branch does not exist. Check the URL in publish.json.\n\n"
        "Your commit is saved locally either way — fix it and run publish again.")


def identity_help(out_dir):
    return (
        "git does not know who you are yet, so it will not make commits.\n"
        "Set it once, globally:\n"
        "  git config --global user.name \"Your Name\"\n"
        "  git config --global user.email \"you@example.com\"\n\n"
        "Or set it for the site folder only, leaving the rest of your machine "
        "alone:\n"
        "  git -C \"%s\" config user.name \"Your Name\"\n"
        "  git -C \"%s\" config user.email \"you@example.com\""
        % (out_dir, out_dir))


# --- checks -------------------------------------------------------------

def doctor(config, out_dir):
    """Check everything publishing needs. Returns (ok, label, detail) rows."""
    results = []

    def add(ok, label, detail):
        results.append((ok, label, detail))

    code, version, _ = git(["--version"], None)
    add(code == 0, "git installed", version or "not found")

    code, name, _ = git(["config", "user.name"], out_dir if os.path.isdir(out_dir) else None)
    code2, email, _ = git(["config", "user.email"],
                          out_dir if os.path.isdir(out_dir) else None)
    has_identity = bool(name) and bool(email)
    add(has_identity, "git identity",
        "%s <%s>" % (name, email) if has_identity else "not set — see below")

    remote = config.get("remote", "")
    add(bool(remote), "remote in publish.json",
        remote or "empty — run publish --setup <your repo url>")

    is_repo = os.path.isdir(os.path.join(out_dir, ".git"))
    add(is_repo, "site folder is a git repo",
        out_dir if is_repo else "%s — created on first publish" % out_dir)

    if is_repo and remote:
        code, origin, _ = git(["remote", "get-url", "origin"], out_dir)
        add(code == 0 and origin == remote,
            "origin matches publish.json",
            origin or "no origin set")
        # Fail fast rather than hang on a credential prompt.
        code, _, err = git(["ls-remote", "--heads", remote], out_dir,
                           allow_prompt=False)
        if code == 0:
            add(True, "remote reachable", "the repo exists and you can read it")
        else:
            reason = "repo not found, or it is private and needs sign-in"
            if "could not read" in err.lower() or "authentication" in err.lower():
                reason = "needs sign-in — try: gh auth login"
            add(False, "remote reachable", reason)

    url = pages_url(remote)
    if url:
        add(True, "Pages URL", "%s (after you enable Pages in the repo)" % url)
    return results

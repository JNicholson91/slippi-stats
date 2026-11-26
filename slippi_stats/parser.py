"""Fast, seek-based parser for Slippi (.slp) replay files.

Everything this project reports -- characters, stages, opponents, ranked vs
unranked, who won, how long the game lasted -- lives in three places: the
Game Start event at the front of the file, the Game End event at the very back,
and the UBJSON metadata object after it. The several megabytes of per-frame
data in between are never touched.

So instead of streaming a 3 MB file we do two reads of a few KB each. Over a
multi-year archive that is the difference between minutes and hours.

Only the standard library is used.
"""

import os
import re
import struct
import unicodedata
from datetime import datetime, timezone

from . import ids
from .ubjson import _Reader, UbjsonError

# --- event command bytes ------------------------------------------------
EVENT_PAYLOADS = 0x35
GAME_START = 0x36
GAME_END = 0x39

_HEAD_BYTES = 4096   # header + payload sizes + Game Start comfortably fit
_TAIL_BYTES = 8192   # end of the frame stream + Game End + metadata

_MATCH_ID_RE = re.compile(r"^mode\.([A-Za-z]+)")


class SlpParseError(ValueError):
    """Raised when a file is not a replay we can make sense of."""


def _o(spec_offset):
    """Spec offsets include the 1-byte command code; payload slices do not."""
    return spec_offset - 1


def _shift_jis(raw):
    """Decode a fixed-width Shift-JIS field from the Game Start block.

    Slippi stores netplay names and connect codes as Shift-JIS, so a connect
    code arrives as e.g. b'CROW\\x81\\x94423' -- that \\x81\\x94 is a fullwidth
    '#'. NFKC folds it back to ASCII.
    """
    raw = raw.split(b"\x00", 1)[0]
    if not raw:
        return ""
    try:
        text = raw.decode("shift_jis")
    except UnicodeDecodeError:
        text = raw.decode("shift_jis", "replace")
    return unicodedata.normalize("NFKC", text).strip()


def normalize_code(code):
    """Canonical form for connect-code comparison: 'crow423' -> 'CROW#423'."""
    if not code:
        return None
    text = unicodedata.normalize("NFKC", str(code)).strip().upper()
    text = text.replace(" ", "")
    if not text:
        return None
    if "#" not in text:
        # Accept 'CROW423' as shorthand for 'CROW#423'.
        m = re.match(r"^([A-Z]+)(\d+)$", text)
        if m:
            text = "%s#%s" % (m.group(1), m.group(2))
    return text


class Player:
    """One player slot from the Game Start block."""

    __slots__ = (
        "port", "character_id", "player_type", "starting_stocks", "costume",
        "team_id", "display_name", "connect_code", "user_id", "placement",
        "characters_used",
    )

    def __init__(self, port):
        self.port = port
        self.character_id = None
        self.player_type = None
        self.starting_stocks = None
        self.costume = None
        self.team_id = None
        self.display_name = None
        self.connect_code = None
        self.user_id = None
        self.placement = None
        self.characters_used = {}

    @property
    def is_human(self):
        return self.player_type == 0

    @property
    def character(self):
        return ids.character_name(self.character_id)

    def __repr__(self):
        return "<Player p%d %s %s>" % (
            self.port + 1, self.character, self.connect_code or self.display_name or "?")


class Game:
    """A parsed replay, header and result only."""

    def __init__(self, path):
        self.path = path
        self.file_size = None
        self.file_mtime = None
        self.slippi_version = None
        self.stage_id = None
        self.is_teams = None
        self.is_pal = None
        self.match_id = None
        self.mode = None
        self.game_number = None
        self.tiebreaker_number = None
        self.players = []
        self.end_method = None
        self.lras_initiator = None
        self.start_at = None      # tz-aware UTC datetime
        self.last_frame = None
        self.played_on = None
        self.console_nick = None
        self.parse_error = None

    # -- derived ---------------------------------------------------------
    @property
    def humans(self):
        return [p for p in self.players if p.is_human]

    @property
    def stage(self):
        return ids.stage_name(self.stage_id)

    @property
    def duration_frames(self):
        """Frames of actual gameplay (the timer starts at -123)."""
        if self.last_frame is None:
            return None
        return self.last_frame + 124

    @property
    def duration_seconds(self):
        frames = self.duration_frames
        return None if frames is None else frames / 60.0

    @property
    def is_ranked(self):
        return self.mode == "ranked"

    @property
    def winner_port(self):
        """Port of the winner, or None if the game has no meaningful result.

        Placements (Slippi 3.13+) are authoritative when they are sane. They are
        *not* sane on games that were aborted before they really began -- an
        LRAS on the first frame still writes placements 0 and 1 -- so callers
        should also check `has_result`.
        """
        # A quit-out loses, and that beats the placement bytes: on games aborted
        # in the first seconds Slippi still writes placements 0 and 1, which can
        # name the quitter as the winner.
        if self.end_method == 7 and self.lras_initiator is not None:
            others = [p for p in self.humans if p.port != self.lras_initiator]
            if len(others) == 1:
                return others[0].port
        placed = [p for p in self.humans if p.placement is not None and p.placement >= 0]
        if placed:
            best = min(p.placement for p in placed)
            winners = [p for p in placed if p.placement == best]
            if len(winners) == 1:
                return winners[0].port
        return None

    @property
    def has_result(self):
        """True when this game should count toward a win/loss record.

        Filters out the short aborted games that pile up in any netplay folder:
        a match that ended before the ~7 second go-time, or that never resolved.
        """
        if self.parse_error:
            return False
        if len(self.humans) != 2:
            return False
        if self.winner_port is None:
            return False
        if self.end_method in (0, None):
            return False
        frames = self.duration_frames
        if frames is not None and frames < 60 * 30:  # under 30 seconds
            return False
        return True

    def player_by_code(self, code):
        target = normalize_code(code)
        for p in self.players:
            if p.connect_code and normalize_code(p.connect_code) == target:
                return p
        return None

    def opponent_of(self, player):
        others = [p for p in self.humans if p.port != player.port]
        return others[0] if len(others) == 1 else None

    def __repr__(self):
        return "<Game %s %s %s>" % (
            os.path.basename(self.path), self.mode, self.stage)


# ---------------------------------------------------------------------------
# file layout
# ---------------------------------------------------------------------------

def _read_file_header(head):
    """Return (raw_start, raw_len) for the outer UBJSON wrapper."""
    r = _Reader(head, 0)
    try:
        if r.byte() != b"{":
            raise SlpParseError("not a .slp file (missing UBJSON object)")
        key = r.string()
        if key != "raw":
            raise SlpParseError("expected 'raw' element, got %r" % key)
        for expected in (b"[", b"$", b"U", b"#"):
            if r.byte() != expected:
                raise SlpParseError("malformed 'raw' array header")
        raw_len = r.length()
    except UbjsonError as exc:
        raise SlpParseError(str(exc))
    return r.pos, raw_len


def _parse_payload_sizes(head, raw_start):
    if head[raw_start] != EVENT_PAYLOADS:
        raise SlpParseError("stream does not begin with Event Payloads (0x35)")
    total = head[raw_start + 1]  # includes this size byte itself
    sizes = {}
    base = raw_start + 2
    for i in range(base, raw_start + 1 + total, 3):
        cmd = head[i]
        sizes[cmd] = struct.unpack(">H", head[i + 1 : i + 3])[0]
    return sizes, raw_start + 1 + total


def _parse_game_start(payload, game):
    game.slippi_version = (payload[0], payload[1], payload[2])
    game.is_teams = bool(payload[_o(0xD)])
    game.stage_id = struct.unpack(">H", payload[_o(0x13) : _o(0x13) + 2])[0]

    have_names = len(payload) >= _o(0x221) + 40      # v3.9.0
    have_uid = len(payload) >= _o(0x249) + 116       # v3.11.0
    have_match = len(payload) >= _o(0x2BE) + 51      # v3.14.0
    have_gamenum = len(payload) >= _o(0x2F5) + 4

    if len(payload) > _o(0x1A1):
        game.is_pal = bool(payload[_o(0x1A1)])

    for i in range(4):
        p = Player(i)
        base = _o(0x65) + i * 0x24
        p.character_id = payload[base]
        p.player_type = payload[base + 1]
        p.starting_stocks = payload[base + 2]
        p.costume = payload[base + 3]
        p.team_id = payload[base + 9]
        if have_names:
            off = _o(0x1A5) + i * 31
            p.display_name = _shift_jis(payload[off : off + 31]) or None
            off = _o(0x221) + i * 10
            p.connect_code = _shift_jis(payload[off : off + 10]) or None
        if have_uid:
            off = _o(0x249) + i * 29
            p.user_id = payload[off : off + 29].split(b"\x00", 1)[0].decode(
                "ascii", "replace") or None
        game.players.append(p)

    if have_match:
        game.match_id = payload[_o(0x2BE) : _o(0x2BE) + 51].split(
            b"\x00", 1)[0].decode("ascii", "replace") or None
        if game.match_id:
            m = _MATCH_ID_RE.match(game.match_id)
            game.mode = m.group(1).lower() if m else None
    if have_gamenum:
        game.game_number = struct.unpack(">I", payload[_o(0x2F1) : _o(0x2F1) + 4])[0]
        game.tiebreaker_number = struct.unpack(
            ">I", payload[_o(0x2F5) : _o(0x2F5) + 4])[0]

    if game.mode is None:
        # Pre-3.14 replays have no match ID. Netplay games still carry connect
        # codes; anything without them was played locally.
        game.mode = "netplay" if any(p.connect_code for p in game.players) else "local"


def _parse_game_end(payload, game):
    game.end_method = payload[0]
    if len(payload) >= 2:
        lras = struct.unpack("b", payload[1:2])[0]
        game.lras_initiator = lras if lras >= 0 else None
    if len(payload) >= 6:
        for i in range(4):
            placement = struct.unpack("b", payload[2 + i : 3 + i])[0]
            game.players[i].placement = placement if placement >= 0 else None


def _find_game_end(tail, tail_start, raw_end_abs, end_size):
    """Locate the Game End payload inside the tail buffer.

    Normally it is the last event in the stream, so we can jump straight to it.
    Replays truncated by a crash need a short backward scan.
    """
    exact = raw_end_abs - (1 + end_size) - tail_start
    if 0 <= exact < len(tail) and tail[exact] == GAME_END:
        return tail[exact + 1 : exact + 1 + end_size]
    limit = min(raw_end_abs - tail_start, len(tail))
    for i in range(limit - (1 + end_size), max(limit - 4096, -1), -1):
        if tail[i] == GAME_END:
            return tail[i + 1 : i + 1 + end_size]
    return None


def _parse_metadata(tail, tail_start, raw_end_abs, game):
    idx = raw_end_abs - tail_start
    if idx < 0 or idx >= len(tail):
        return
    r = _Reader(tail, idx)
    try:
        if r.string() != "metadata":
            return
        meta = r.value()
    except UbjsonError:
        return
    if not isinstance(meta, dict):
        return

    started = meta.get("startAt")
    if isinstance(started, str):
        try:
            game.start_at = datetime.strptime(
                started, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            try:
                game.start_at = datetime.fromisoformat(
                    started.replace("Z", "+00:00"))
            except ValueError:
                pass
    if isinstance(meta.get("lastFrame"), int):
        game.last_frame = meta["lastFrame"]
    game.played_on = meta.get("playedOn")
    game.console_nick = meta.get("consoleNick")

    players = meta.get("players")
    if isinstance(players, dict):
        for port_key, info in players.items():
            try:
                port = int(port_key)
            except (TypeError, ValueError):
                continue
            if not (0 <= port < len(game.players)) or not isinstance(info, dict):
                continue
            p = game.players[port]
            names = info.get("names")
            if isinstance(names, dict):
                # These are UTF-8 here, unlike the Shift-JIS Game Start fields.
                if names.get("netplay"):
                    p.display_name = names["netplay"]
                if names.get("code"):
                    p.connect_code = normalize_code(names["code"])
            chars = info.get("characters")
            if isinstance(chars, dict):
                for cid, frames in chars.items():
                    try:
                        p.characters_used[int(cid)] = frames
                    except (TypeError, ValueError):
                        continue


def parse_file(path, stat=None):
    """Parse one replay. Never raises for bad files -- check `.parse_error`."""
    game = Game(path)
    try:
        st = stat or os.stat(path)
        game.file_size = st.st_size
        game.file_mtime = st.st_mtime

        with open(path, "rb") as fh:
            head = fh.read(_HEAD_BYTES)
            if len(head) < 32:
                raise SlpParseError("file too small to be a replay")

            raw_start, raw_len = _read_file_header(head)
            sizes, cursor = _parse_payload_sizes(head, raw_start)

            gs_size = sizes.get(GAME_START)
            if not gs_size:
                raise SlpParseError("no Game Start event declared")
            if cursor + 1 + gs_size > len(head):
                fh.seek(0)
                head = fh.read(cursor + 1 + gs_size + 64)
            if head[cursor] != GAME_START:
                raise SlpParseError("expected Game Start after Event Payloads")
            _parse_game_start(head[cursor + 1 : cursor + 1 + gs_size], game)

            # A raw length of 0 means the writer never backfilled it (an
            # interrupted recording); fall back to locating the metadata key.
            raw_end_abs = raw_start + raw_len if raw_len else None

            read_from = max(0, game.file_size - _TAIL_BYTES)
            fh.seek(read_from)
            tail = fh.read()

        if raw_end_abs is None:
            marker = tail.rfind(b"U\x08metadata")
            if marker < 0:
                raise SlpParseError("truncated replay: no metadata block")
            raw_end_abs = read_from + marker

        end_size = sizes.get(GAME_END, 6)
        end_payload = _find_game_end(tail, read_from, raw_end_abs, end_size)
        if end_payload:
            _parse_game_end(end_payload, game)
        _parse_metadata(tail, read_from, raw_end_abs, game)

        if game.start_at is None:
            game.start_at = _start_at_from_name(path, st.st_mtime)
    except SlpParseError as exc:
        game.parse_error = str(exc)
    except Exception as exc:  # keep a bad file from killing a whole index run
        game.parse_error = "%s: %s" % (type(exc).__name__, exc)
    return game


def _start_at_from_name(path, mtime):
    """Fallback timestamp from the 'Game_20260819T155503.slp' filename.

    Those names are written in local time, so we localise rather than assume UTC.
    """
    m = re.search(r"(\d{8})T(\d{6})", os.path.basename(path))
    if m:
        try:
            naive = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
            return naive.astimezone()
        except ValueError:
            pass
    return datetime.fromtimestamp(mtime, tz=timezone.utc)

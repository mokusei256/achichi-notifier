"""Edits of this channel's members-only posts.

Every members-only post in the member's view (the first page of the posts tab) is remembered
by keyed hashes of its parts (text, image, poll choices, attached video), never by its content:
the shared state is a Discord message, and the key (derived from the bot token, which only the
runners have) keeps anyone who can read it from matching guesses against the hashes.

A post YouTube marks as edited ("（編集済み）" next to its age) whose hashes differ from the
announced ones in two runs in a row is announced, link-only like the post itself. A change
without that mark is taken for a change in how YouTube renders the page and only remembered,
and so is a run in which MASS_COUNT posts or more change; a change seen in one run only (a
passing glitch) is never announced.

A post seen for the first time (a new post, every post when this runs for the first time, or
after the key changed) is only remembered. The new hashes replace the announced ones once the
notice is handled (notifier._mark_handled -> settle), so an edit that reached no destination is
announced next run, for up to max_age; then it is only remembered.

The text is also remembered line by line ("l": a keyed hash of each line that is not blank,
with the text hash they belong to), so a notice can say which lines changed by their numbers
only ("12 行中 3 行目を書き換え"), never by their content (text_where). Blank lines are not counted.
"""

from __future__ import annotations

import difflib
import hashlib
import hmac
import logging
import re
from datetime import datetime, timedelta
from urllib.parse import urlparse

from .state import State, as_int, parse_time
from .youtube import Post

log = logging.getLogger(__name__)

PARTS = {"t": "本文", "i": "画像", "p": "アンケート", "v": "添付動画"}
EDITED_MARKS = ("編集済み", "(edited)")
MASS_COUNT = 3  # posts changing in one run: taken for a page change, not announced
MAX_LINES = 400  # a longer text is not kept line by line (its notices say 本文 only)
MAX_SPANS = 4  # changed places named in a notice; more are counted ("ほか 2 か所")
# Invisible characters posters use to make a line look blank (zero width space / joiners, word
# joiner, BOM, Hangul fillers, Braille blank, soft hyphen): such a line counts as blank too.
_BLANK = r"[\s\u200b\u200c\u200d\u2060\ufeff\u3164\u115f\u1160\uffa0\u2800\u00ad]+"
_EDGES = re.compile(f"^{_BLANK}|{_BLANK}$")  # what a line starts or ends with that shows nothing
KEY_LABEL = b"achichi-notifier post_edits v1"


def make_key(token: str | None) -> bytes:
    """The hashing key: derived from the bot token, so every runner of this bot has the same
    one and the shared state alone does not reveal it."""
    return hmac.new((token or "no-token").encode(), KEY_LABEL, hashlib.sha256).digest()


def key_id(key: bytes) -> str:
    return hmac.new(key, b"key id", hashlib.sha256).hexdigest()[:8]


def _image(url: str | None) -> str:
    """The image itself: no host (the same image is served from several) and no size suffix."""
    return urlparse(url).path.split("=")[0] if url else ""


def parts(post: Post, key: bytes) -> dict[str, str]:
    """Keyed short hashes of what an edit can change."""
    values = {"t": post.text.strip(), "i": _image(post.image_url),
              "p": "\n".join(post.poll_choices), "v": post.video_id or ""}
    return {name: hmac.new(key, f"{post.post_id}|{name}|{value}".encode(), hashlib.sha256).hexdigest()[:12]
            for name, value in values.items()}


def line_hashes(post: Post, key: bytes, text_hash: str) -> dict | None:
    """Keyed short hashes of the text's lines that are not blank, in order, with the hash of the
    text they belong to (a copy left behind by a runner that does not keep them is never used).
    None for a text too long to be worth keeping line by line."""
    rows = [row for line in post.text.splitlines() if (row := _EDGES.sub("", line))]
    if len(rows) > MAX_LINES:
        return None
    return {"t": text_hash,
            "h": [hmac.new(key, f"{post.post_id}|line|{row}".encode(), hashlib.sha256).hexdigest()[:8]
                  for row in rows]}


def _lines_of(hashes: dict) -> list[str] | None:
    lines = hashes.get("l")
    if (isinstance(lines, dict) and lines.get("t") == hashes.get("t") and isinstance(lines.get("h"), list)
            and all(isinstance(h, str) for h in lines["h"])):
        return lines["h"]
    return None


def _rows(start: int, end: int) -> str:
    """Lines start+1..end of the new text (1-based)."""
    return f"{start + 1} 行目" if end - start == 1 else f"{start + 1}〜{end} 行目"


def text_where(old: dict, new: dict) -> str | None:
    """Where the text changed, by line numbers of the new text only (blank lines not counted),
    after its number of lines, e.g. "12 行中 3 行目を書き換え、7〜8 行目を追加". None when either
    side's lines are not known."""
    a, b = _lines_of(old), _lines_of(new)
    if a is None or b is None:
        return None
    if a == b:
        return "空行・空白だけ"
    ops = [op for op in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if op[0] != "equal"]
    if not b:
        return "すべての行を削除"
    if a and len(ops) == 1 and ops[0] == ("replace", 0, len(a), 0, len(b)):
        return "全体を書き換え"
    spans = []
    for op, a1, a2, b1, b2 in ops:
        if op == "insert":
            spans.append(f"{_rows(b1, b2)}を追加")
        elif op == "replace":
            spans.append(f"{_rows(b1, b2)}を書き換え" + (f"（元は {a2 - a1} 行）" if a2 - a1 != b2 - b1 else ""))
        else:
            where = "先頭" if b1 == 0 else "最後" if b1 == len(b) else f"{b1} 行目のあと"
            spans.append(f"{where}の {a2 - a1} 行を削除")
    if len(spans) > MAX_SPANS:
        spans = spans[:MAX_SPANS - 1] + [f"ほか {len(spans) - MAX_SPANS + 1} か所"]
    return f"{len(b)} 行中{' ' if spans[0][0].isdigit() else '、'}" + "、".join(spans)


def version(hashes: dict) -> str:
    """One short id for a set of part hashes."""
    return hashlib.sha256("|".join(str(hashes.get(k) or "") for k in PARTS).encode()).hexdigest()[:10]


def notice_id(post_id: str, number: int, hashes: dict) -> str:
    """The notice's item id: the edit's number on this post and its version, so going back to
    an earlier version is announced again (its link differs from the earlier notice's)."""
    return f"{post_id}@{number}-{version(hashes)}"


def is_edited(post: Post) -> bool:
    text = post.published_text or ""
    return any(mark in text for mark in EDITED_MARKS)


def changed_parts(old: dict, new: dict) -> list[str]:
    return [label for key, label in PARTS.items() if old.get(key) != new.get(key)]


def _remember(entry: dict, new: dict, stamp: str) -> None:
    entry.pop("l", None)  # never the lines of the text before
    entry.update(new, at=stamp)
    for name in ("cand", "next", "found"):
        entry.pop(name, None)


def watch(state: State, posts: list[Post], now: datetime, key: bytes,
          max_age: timedelta = timedelta(hours=72)) -> list[tuple[Post, dict, list[str], int, str | None]]:
    """Remember the members-only posts of this run's member view; return (post, new hashes,
    changed part labels, the edit's number, where the text changed or None: text_where) for each
    edit to announce."""
    stamp = now.replace(microsecond=0).isoformat()
    kid = key_id(key)
    carried = []  # edits found before and not delivered yet
    confirmed = []  # edits seen in two runs in a row
    first_seen = []  # edits seen in this run only
    changed = 0  # posts whose hashes changed this run (carried edits not counted)
    for post in posts:
        if not post.text and not post.image_url and not post.poll_choices and not post.video_id:
            continue  # a locked teaser (no content in this view): nothing to compare
        new = parts(post, key)
        if (lines := line_hashes(post, key, new["t"])) is not None:
            new["l"] = lines
        entry = state.post_edits.get(post.post_id)
        if entry is None or entry.get("k") != kid:
            number = as_int(entry.get("n")) if entry else 0
            state.post_edits[post.post_id] = {**new, "k": kid, "n": number, "at": stamp, "seen": stamp}
            continue
        entry["seen"] = stamp
        ver = version(new)
        if version(entry) == ver:
            for name in ("cand", "next", "found"):
                entry.pop(name, None)  # back to the announced version: nothing is due
            # The announced text's lines (a post remembered before they were kept gets them now).
            entry.pop("l", None)
            if "l" in new:
                entry["l"] = new["l"]
            continue
        pending = entry.get("next")
        if isinstance(pending, dict) and version(pending) == ver:
            found = parse_time(entry.get("found"))
            if found is not None and now - found > max_age:
                log.info("a members-only post edit reached no destination for %s; given up",
                         max_age)
                _remember(entry, new, stamp)
                continue
            carried.append((post, entry, new))
            continue
        changed += 1
        if not is_edited(post):
            _remember(entry, new, stamp)
            log.info("a members-only post changed without the edited mark; remembered, not announced")
        elif entry.get("cand") == ver:
            confirmed.append((post, entry, new))
        else:
            entry["cand"] = ver
            first_seen.append((entry, new))
    if changed >= MASS_COUNT:
        log.warning("%d members-only posts changed at once (the page has probably changed); "
                    "remembered, not announced", changed)
        for _, entry, new in confirmed:
            _remember(entry, new, stamp)
        for entry, new in first_seen:
            _remember(entry, new, stamp)
        confirmed = []
    for _, entry, new in confirmed:
        entry["next"] = new
        entry["found"] = stamp
        entry.pop("cand", None)
    edits = []
    for post, entry, new in carried + confirmed:
        labels = changed_parts(entry, new)
        where = text_where(entry, new) if PARTS["t"] in labels else None
        edits.append((post, new, labels, as_int(entry.get("n")) + 1, where))
    return edits


def settle(state: State, item_id: str, stamp: str) -> None:
    """The edit notice `item_id` is handled: its hashes become the announced ones and the post's
    edit count goes up (never announced again)."""
    post_id, _, _ = item_id.partition("@")
    entry = state.post_edits.get(post_id)
    pending = entry.get("next") if entry else None
    if isinstance(pending, dict) and notice_id(post_id, as_int(entry.get("n")) + 1, pending) == item_id:
        _remember(entry, pending, stamp)
        entry["n"] = as_int(entry.get("n")) + 1

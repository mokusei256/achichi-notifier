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
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime, timedelta
from urllib.parse import urlparse

from .state import State, as_int, parse_time
from .youtube import Post

log = logging.getLogger(__name__)

PARTS = {"t": "本文", "i": "画像", "p": "アンケート", "v": "添付動画"}
EDITED_MARKS = ("編集済み", "(edited)")
MASS_COUNT = 3  # posts changing in one run: taken for a page change, not announced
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
    entry.update(new, at=stamp)
    for name in ("cand", "next", "found"):
        entry.pop(name, None)


def watch(state: State, posts: list[Post], now: datetime, key: bytes,
          max_age: timedelta = timedelta(hours=72)) -> list[tuple[Post, dict, list[str], int]]:
    """Remember the members-only posts of this run's member view; return (post, new hashes,
    changed part labels, the edit's number) for each edit to announce."""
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
    return [(post, new, changed_parts(entry, new), as_int(entry.get("n")) + 1)
            for post, entry, new in carried + confirmed]


def settle(state: State, item_id: str, stamp: str) -> None:
    """The edit notice `item_id` is handled: its hashes become the announced ones and the post's
    edit count goes up (never announced again)."""
    post_id, _, _ = item_id.partition("@")
    entry = state.post_edits.get(post_id)
    pending = entry.get("next") if entry else None
    if isinstance(pending, dict) and notice_id(post_id, as_int(entry.get("n")) + 1, pending) == item_id:
        _remember(entry, pending, stamp)
        entry["n"] = as_int(entry.get("n")) + 1

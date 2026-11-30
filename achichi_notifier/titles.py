"""Changed titles of this channel's streams (slots and archives), videos and shorts.

The channel tabs list every video with its title: the first pages every run, everything once a
day (ThumbnailWatch reads both and hands them over). A listed title that differs from the one
known is confirmed on the video's watch page before it is announced, since a listing can lag
behind for a while: at most LOOKS_PER_RUN pages per run, the rest in the next runs (a title
an older video's daily listing showed is kept until a watch page settles it). A listing that
writes the title differently from the watch page is trusted for LISTED_AS_FOR, and a watch page
that could not be read is looked at again for the same listed title only after RELOOK. New
videos start from their watch page's title (notifier.check_videos), the one their notice shows.
RSS titles are not used (the feed can be hours behind).

Shared state (State.titles): video_id -> {
    name: the title announced last (at first the one listed when tracking began),
    listed_as: how the listing writes the title when the watch page writes it differently,
    pending: [tab, listed title] still to confirm, rename: the new title, confirmed on the watch
    page and due for a notice, n: how many changes were confirmed (see change_key),
    found: when the last new title was confirmed, looked / looked_for: the last watch-page
    look and the listed title it was for,
    at: when name or rename last changed (the newer copy wins on merge)}.
"""

from __future__ import annotations

import hashlib
import logging
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import render
from .state import State, as_int, parse_time
from .youtube import BASE, THUMBS, ChannelMeta, VideoRef, YouTubeError

log = logging.getLogger(__name__)

LOOKS_PER_RUN = 3  # watch pages (about 1 MB each) per run at most
RELOOK = timedelta(minutes=30)  # a watch page that could not be read, for the same listed title
LISTED_AS_FOR = timedelta(hours=3)  # a listing writing the title its own way is trusted this long
LISTED_RECENTLY = timedelta(days=2)  # a title still to confirm, for a video no listing shows
TIME_BUDGET = 30.0  # seconds per run for the watch pages
RUN_SLACK = timedelta(minutes=1)  # runs start a few seconds apart from the 5-minute grid
# This many titles changed within MASS_WINDOW look like something on YouTube's side (or a
# change in how pages are read), not the channel: taken over without notices, #管理 is told.
MASS_COUNT = 5
MASS_WINDOW = timedelta(hours=3)
TITLE_MAX = 300
KIND_OF_TAB = {"streams": "title_live", "videos": "title_video", "shorts": "title_short"}
LABELS = {"streams": "配信", "videos": "動画", "shorts": "ショート"}


@dataclass
class TitleNotice:
    video_id: str
    key: str  # tells this change from other changes of the same title
    kind: str
    sort_key: datetime
    payload: dict


def clean(title: str | None) -> str:
    """A title as compared and stored: NFC, white space collapsed, at most TITLE_MAX long."""
    return " ".join(unicodedata.normalize("NFC", title or "").split())[:TITLE_MAX]


def change_key(entry: dict) -> str:
    """Tells this change from every other change of the video's title, also one back to a title
    it had before (the link of each notice differs, for the "already posted?" check), yet is the
    same for every runner that confirms the same change."""
    text = f"{as_int(entry.get('n'))}\0{entry.get('rename') or ''}"
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def _utc(t: datetime | None) -> datetime | None:
    return t.replace(tzinfo=timezone.utc) if t is not None and t.tzinfo is None else t


def _since(value, now: datetime) -> timedelta | None:
    t = _utc(parse_time(value)) if isinstance(value, str) else None
    return None if t is None else now - t


class TitleWatch:
    def __init__(self, yt, now: datetime, max_age: timedelta = timedelta(hours=72)):
        self.yt = yt
        self.now = now
        self.stamp = now.replace(microsecond=0).isoformat()
        self.max_age = max_age  # a change not announced for this long is taken over quietly
        self.deadline = time.monotonic() + TIME_BUDGET
        self.problems: list[str] = []
        self.waiting = 0  # listed titles left to confirm in the next runs

    @property
    def problem(self) -> str | None:
        return "、".join(dict.fromkeys(self.problems)) or None

    def run(self, state: State, listing: dict[str, tuple[str, VideoRef]], meta: ChannelMeta | None,
            excluded: Callable[[str], bool]) -> list[TitleNotice]:
        """listing: video_id -> (tab, ref) as the channel tabs listed them this run."""
        for video_id, (tab, ref) in listing.items():
            listed = clean(ref.listed_title)
            if not listed:
                continue
            entry = state.titles.get(video_id)
            if entry is None:  # tracking begins with the title listed now
                state.titles[video_id] = {"name": listed, "at": self.stamp}
            elif self._settled(entry, listed):
                entry.pop("pending", None)
            else:
                entry["pending"] = [tab, listed]  # kept until a watch page settles it
        # Also what earlier listings showed: videos past the first pages are listed once a day.
        candidates = []
        for video_id, entry in state.titles.items():
            pending = entry.get("pending")
            if not (isinstance(pending, list) and len(pending) == 2 and isinstance(pending[1], str)):
                continue
            tab, listed = pending
            listed_ago = _since((state.thumbs.get(video_id) or {}).get("listed"), self.now)
            if self._settled(entry, listed) or listed_ago is None or listed_ago > LISTED_RECENTLY:
                entry.pop("pending", None)  # settled, or no listing shows it any more
                continue
            candidates.append((str(entry.get("looked") or ""), video_id, tab, listed))
        self._confirm(state, sorted(candidates))
        return self._notices(state, listing, meta, excluded)

    def _settled(self, entry: dict, listed: str) -> bool:
        """The listed title is the one known (or due), or a way the listing writes it that a
        watch page vouched for less than LISTED_AS_FOR ago (a lagging copy settles later)."""
        if listed in (entry.get("name"), entry.get("rename")):
            return True
        vouched = _since(entry.get("looked"), self.now)
        return (listed == entry.get("listed_as") and entry.get("looked_for") == listed
                and vouched is not None and vouched < LISTED_AS_FOR - RUN_SLACK)

    def _confirm(self, state: State, candidates: list) -> None:
        looks = 0
        for _, video_id, tab, listed in candidates:
            entry = state.titles[video_id]
            since = _since(entry.get("looked"), self.now)
            if entry.get("looked_for") == listed and since is not None and since < RELOOK - RUN_SLACK:
                continue  # its watch page could not be read for this title a moment ago
            if looks >= LOOKS_PER_RUN or time.monotonic() > self.deadline:
                self.waiting += 1  # left for the next runs (see _notices: a burst in the making)
                continue
            looks += 1
            entry.update(looked=self.stamp, looked_for=listed)
            try:
                info = self.yt.fetch_video_info(VideoRef(video_id, {tab}))
            except YouTubeError as exc:
                log.info("titles: could not read the watch page of %s (%s)", video_id, exc)
                continue
            if info.gone:
                entry.pop("pending", None)  # deleted or private: nothing to announce
                continue
            if not info.from_watch_page:
                continue  # unreadable now: looked at again after RELOOK
            title = clean(info.title)
            if not title or title == video_id:
                continue
            entry.pop("pending", None)
            if title in (entry.get("name"), entry.get("rename")):
                # The listing writes the same title differently, or lags behind: remember how
                # it writes it, for LISTED_AS_FOR (a lagging copy is looked at again then).
                entry["listed_as"] = listed
                continue
            log.info("title of %s changed: %r -> %r", video_id, entry.get("rename") or entry.get("name"), title)
            entry.update(rename=title, n=as_int(entry.get("n")) + 1, found=self.stamp, at=self.stamp,
                         listed_as=listed if listed != title else None)
        if self.waiting:
            log.info("titles: %d listed title(s) to confirm in the next runs", self.waiting)

    def _notices(self, state: State, listing: dict, meta: ChannelMeta | None,
                 excluded: Callable[[str], bool]) -> list[TitleNotice]:
        due = [(vid, e) for vid, e in state.titles.items() if e.get("rename") and e["rename"] != e.get("name")]
        recent = sum(1 for e in state.titles.values()
                     if (age := _since(e.get("found"), self.now)) is not None and age < MASS_WINDOW)
        mass = recent >= MASS_COUNT
        if due and not mass and recent + self.waiting >= MASS_COUNT:
            # Perhaps a burst still being confirmed (LOOKS_PER_RUN at a time): the notices wait
            # until it is clear, so that a burst is never announced in part.
            log.info("titles: %d changes confirmed, %d to confirm; notices wait", recent, self.waiting)
            return []
        if mass and due:
            log.warning("titles: %d changes within %s; taken over without notices", recent, MASS_WINDOW)
            self.problems.append(f"{MASS_WINDOW.seconds // 3600} 時間で {recent} 本のタイトルが変わったため、"
                                 "YouTube 側の変化とみなして通知しませんでした")
        notices = []
        for video_id, entry in due:
            old, new = entry.get("name") or "", entry["rename"]
            tab = (listing.get(video_id) or (None, None))[0] or (state.thumbs.get(video_id) or {}).get("tab")
            age = _since(entry.get("found"), self.now)
            quiet = (mass or (age is not None and age > self.max_age)  # never delivered
                     or (tab == "streams" and (excluded(old) or excluded(new))))  # like its stream notices
            if quiet:
                entry.update(name=new, at=self.stamp)
                entry.pop("rename", None)
                continue
            key = change_key(entry)
            hint = listing[video_id][1].live_hint if video_id in listing else None
            label = "配信予定" if tab == "streams" and hint == "upcoming" else LABELS.get(tab or "", "動画")
            kind = KIND_OF_TAB.get(tab or "", "title_video")
            thumb = state.thumbs.get(video_id) or {}
            version = max(as_int(thumb.get("v")), as_int(thumb.get("seen")))
            image = f"{THUMBS}/{video_id}/mqdefault.jpg" + (f"?v={version:x}" if version else "")
            page = f"{BASE}/shorts/{video_id}" if tab == "shorts" else f"{BASE}/watch?v={video_id}"
            found = _utc(parse_time(entry.get("found"))) or self.now
            notices.append(TitleNotice(
                video_id=video_id, key=key, kind=kind, sort_key=found,
                payload=render.title_payload(kind, f"{page}#title-{key}", old, new, label, meta, found, image),
            ))
        return notices

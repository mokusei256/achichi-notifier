"""This channel's messages in watched live chats (e.g. @AchichiMela's announcements in the free chat).

A chat is registered with `chat <url>` (chat_cli.py) and read every full run (5 minutes on the
Windows primary): the pop-out chat page gives its recent items (youtube.fetch_chat; on the free
chat that is more than a day of it) and its pinned message. Kept in state.chat_log:
  * every message this channel wrote there (author = YOUTUBE_CHANNEL_ID),
  * the pinned message: in a chat of this channel's own stream whoever wrote it (only the
    channel and its moderators can pin), elsewhere only when this channel wrote it.
`chat --log` lists what was kept, and notifier.log has a line for each new one. What a run keeps
is announced (Notifier.check_chats) to the destinations that take the "chat" kind (main, and
every `dest add` one unless its --kinds leaves chat out): what the chat showed when it was
registered is kept without being sent. When a page no longer reaches back to the newest item seen before, messages in
between may have been missed (a busy chat): that is logged and counted (`chat --list`).

A chat that cannot be read is retried; after an hour of failures only once an hour. Its watch
page is looked at once an hour too: a stream that is no longer upcoming or live (ended) stops
being read, and so does one whose page says it was deleted or made private for a whole day.
"""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import datetime, timedelta, timezone

from .state import as_int, bump_reg, parse_time
from .youtube import ChatMessage, ChatPage, VideoRef, YouTubeClient, YouTubeError

log = logging.getLogger(__name__)

CHATS_PER_RUN = 5
TIME_BUDGET = 45.0  # seconds of chat reading per run at most (the whole run must stay within 4 min)
RECHECK_STREAM = timedelta(hours=1)  # a failing chat's watch page is looked at this often
SLOW_AFTER = timedelta(hours=1)  # a chat failing this long is read only every RECHECK_STREAM
GONE_AFTER = timedelta(hours=24)  # deleted / private this long (by its watch page): no longer read
RUN_SLACK = timedelta(minutes=1)  # runs start a few seconds apart from the 5-minute grid
LIVE_KINDS = ("live_upcoming", "live_now")
TEXT_MAX = 2000
CHAT_NOTICES_PER_RUN = 10  # kept messages announced per run at most (the rest wait for the next)
DUE = "due"  # chat_log "notice": still to be announced (a time once announced or given up)


def active(state) -> list[tuple[str, dict]]:
    return [(k, v) for k, v in state.chats.items() if isinstance(v, dict) and not v.get("done")]


def log_key(video_id: str, message_id: str) -> str:
    return f"{video_id}/{message_id}"


def chat_url(video_id: str, message_id: str) -> str:
    """The stream's link, marked with this message: the duplicate check matches notices by link,
    and every message of one chat would share the plain one. YouTube ignores the extra field."""
    tag = hashlib.sha1(message_id.encode("utf-8")).hexdigest()[:12]
    return f"https://www.youtube.com/watch?v={video_id}&chat={tag}"


def due_notices(state, now: datetime, max_age: timedelta) -> list[tuple[str, dict]]:
    """Kept messages still to be announced, oldest first, at most CHAT_NOTICES_PER_RUN. One
    written more than max_age ago (e.g. Discord failing for days) is given up: never sent."""
    due = []
    for key, entry in state.chat_log.items():
        if not isinstance(entry, dict) or entry.get("notice") != DUE:
            continue
        at = parse_time(entry.get("at")) or parse_time(entry.get("seen"))
        if at is not None and at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if at is None or now - at > max_age:
            entry["notice"] = now.isoformat()
            entry["unsent"] = "too_old"
            log.warning("chat %s: not announced: written more than %d hours ago", key,
                        max_age.total_seconds() // 3600)
            continue
        due.append((key, entry))
    due.sort(key=lambda kv: str(kv[1].get("at") or kv[1].get("seen") or ""))
    if len(due) > CHAT_NOTICES_PER_RUN:
        log.info("chat: %d message(s) left to announce in the next run", len(due) - CHAT_NOTICES_PER_RUN)
    return due[:CHAT_NOTICES_PER_RUN]


class ChatWatch:
    def __init__(self, yt: YouTubeClient, now: datetime, channel_id: str, announce: bool = False):
        self.yt = yt
        self.now = now
        self.channel_id = channel_id
        self.announce = announce  # what is kept is marked DUE (the bot's runs; not `chat <url>`)
        self.problems: list[str] = []
        self.visible: list[str] = []  # chat_log keys of what the page read last showed (for the CLI)
        self.deadline: float | None = None  # time.monotonic() after which no watch page is looked at

    @property
    def problem(self) -> str | None:
        return "; ".join(self.problems) or None

    def _due(self, entry: dict) -> bool:
        failing = parse_time(entry.get("failing_since"))
        if failing is None or self.now - failing < SLOW_AFTER:
            return True
        checked = parse_time(entry.get("checked"))
        return checked is None or self.now - checked >= RECHECK_STREAM - RUN_SLACK

    def run(self, state) -> list[dict]:
        """Read the watched chats that are due (least recently read first); the newly kept entries."""
        kept: list[dict] = []
        deadline = self.deadline = time.monotonic() + TIME_BUDGET
        chats = sorted(((k, v) for k, v in active(state) if self._due(v)),
                       key=lambda kv: str(kv[1].get("checked") or ""))
        for index, (video_id, entry) in enumerate(chats[:CHATS_PER_RUN]):
            if time.monotonic() > deadline:
                log.warning("chat: out of time, %d chat(s) left for the next run", len(chats) - index)
                break
            try:
                kept.extend(self.read(state, video_id, entry))
            except Exception as exc:  # noqa: BLE001 - one odd page must not skip the other chats
                log.exception("chat %s: unexpected error", video_id)
                self._failed(video_id, entry, f"予期しないエラー（{exc.__class__.__name__}）")
        if len(chats) > CHATS_PER_RUN:
            log.info("chat: %d chat(s) left for the next run", len(chats) - CHATS_PER_RUN)
        return kept

    def read(self, state, video_id: str, entry: dict, page: ChatPage | None = None) -> list[dict]:
        """Read one chat now (or take the page just read) and keep what is due; the newly kept entries."""
        now_iso = self.now.isoformat()
        entry["checked"] = now_iso
        self.visible = []
        if page is None:
            try:
                page = self.yt.fetch_chat(video_id)
            except YouTubeError as exc:
                self._failed(video_id, entry, str(exc))
                self._look_at_stream(video_id, entry)
                return []
        entry["fails"] = 0
        entry["problem"] = None
        entry.pop("failing_since", None)
        entry.pop("gone_since", None)
        entry["ok"] = now_iso
        self._note_gap(video_id, entry, page)
        if page.newest and (parse_time(entry.get("upto")) is None
                            or page.newest > parse_time(entry.get("upto"))):
            entry["upto"] = page.newest.isoformat()
        entry["pinned_now"] = [m.id for m in page.pinned]
        kept = []
        for message in page.pinned:  # first: a pinned message of the channel is kept once, as pinned
            if entry.get("own") or message.author_id == self.channel_id:
                kept += self._keep(state, video_id, message)
        for message in page.messages:
            if message.author_id == self.channel_id:
                kept += self._keep(state, video_id, message)
        return kept

    def _failed(self, video_id: str, entry: dict, problem: str) -> None:
        entry["fails"] = as_int(entry.get("fails")) + 1
        entry["problem"] = problem[:200]
        entry.setdefault("failing_since", self.now.isoformat())
        log.warning("chat %s could not be read (%d in a row): %s", video_id, entry["fails"], problem)
        self.problems.append(f"{video_id}: {problem}")

    def _note_gap(self, video_id: str, entry: dict, page: ChatPage) -> None:
        upto = parse_time(entry.get("upto"))
        if upto is None or page.oldest is None or page.oldest <= upto:
            return
        self._gap(video_id, entry, f"the page starts at {page.oldest.isoformat()}, after the newest "
                                   f"item seen before ({upto.isoformat()})")

    def _gap(self, video_id: str, entry: dict, why: str) -> None:
        entry["gaps"] = as_int(entry.get("gaps")) + 1
        entry["gap"] = self.now.isoformat()
        log.warning("chat %s: %s: messages in between may have been missed", video_id, why)

    def _keep(self, state, video_id: str, message: ChatMessage) -> list[dict]:
        key = log_key(video_id, message.id)
        if key not in self.visible:
            self.visible.append(key)
        now_iso = self.now.isoformat()
        stored = state.chat_log.get(key)
        if stored is not None:
            if message.pinned and not stored.get("pinned"):
                stored["pinned"] = now_iso
                log.info("chat %s: %s pinned %s", video_id, "this channel" if message.author_id ==
                         self.channel_id else message.author, _preview(stored.get("text")))
            return []
        stored = {
            "video": video_id, "id": message.id, "kind": message.kind, "author": message.author,
            "author_id": message.author_id, "text": message.text[:TEXT_MAX],
            "at": message.at.isoformat() if message.at else None, "seen": now_iso,
            "pinned": now_iso if message.pinned else None,
        }
        if self.announce:
            stored["notice"] = DUE
        state.chat_log[key] = stored
        log.info("chat %s: kept %s%s by %s (%s): %s", video_id, "the pinned " if message.pinned else "",
                 message.kind, message.author,
                 message.at.astimezone().strftime("%m/%d %H:%M") if message.at else "?",
                 _preview(message.text))
        return [stored]

    def _look_at_stream(self, video_id: str, entry: dict) -> None:
        """For a chat that could not be read: has its stream ended, or is it gone?"""
        looked = parse_time(entry.get("stream_checked"))
        if looked and self.now - looked < RECHECK_STREAM - RUN_SLACK:
            return
        if self.deadline is not None and time.monotonic() > self.deadline:
            return  # out of time: looked at by the next run that reads this chat
        entry["stream_checked"] = self.now.isoformat()
        info = self.yt.fetch_video_info(VideoRef(video_id))
        if info.gone:
            since = parse_time(entry.get("gone_since")) or self.now
            entry["gone_since"] = since.isoformat()
            if self.now - since >= GONE_AFTER - RUN_SLACK:
                last_read = parse_time(entry.get("ok")) or parse_time(entry.get("at"))
                if last_read and last_read < since:  # it went away after the last read
                    self._gap(video_id, entry, f"the stream was deleted or made private after the last read "
                                               f"({last_read.isoformat()})")
                self._settle(video_id, entry, "gone")
                log.warning("chat %s: the stream has been deleted or private since %s: its chat is no "
                            "longer read", video_id, since.isoformat())
            else:
                log.warning("chat %s: the watch page says the stream is deleted or private; its chat stops "
                            "being read if that lasts %d hours", video_id, GONE_AFTER.total_seconds() // 3600)
            return
        entry.pop("gone_since", None)
        if info.from_watch_page and info.kind not in LIVE_KINDS:
            last_read = parse_time(entry.get("ok")) or parse_time(entry.get("at"))
            if info.ended and last_read and last_read < info.ended:
                self._gap(video_id, entry, f"the stream ended at {info.ended.isoformat()}, after the last "
                                           f"read ({last_read.isoformat()})")
            self._settle(video_id, entry, "ended")
            log.warning("chat %s: the stream is no longer upcoming or live (%s): its chat is no longer read",
                        video_id, info.kind)

    def _settle(self, video_id: str, entry: dict, why: str) -> None:
        entry["done"] = why
        entry["at"] = self.now.isoformat()
        entry["reg"] = bump_reg(entry)  # wins over the copy it came from, not over a new `chat`


def _preview(text: str | None, limit: int = 120) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"

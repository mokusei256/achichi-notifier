"""Fetching and parsing public YouTube pages (no API key required; with one, view counts
come from the YouTube Data API instead of the watch pages: fetch_view_counts).

Sources used per check:
  * RSS feed           -> latest uploads incl. shorts (link contains /shorts/)
  * /videos, /shorts, /streams tabs -> fresher than RSS, also lists upcoming stream slots
  * /watch?v=ID        -> classification (upcoming / live / premiere / archive), schedule, publish date
  * /posts tab         -> community posts; members-only posts are visible only with member cookies
  * Data API videos.list -> view counts of videos registered with `milestone` (YOUTUBE_API_KEY)
"""

from __future__ import annotations

import http.cookiejar
import json
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterator
from urllib.parse import parse_qs, urlparse

import requests

log = logging.getLogger(__name__)

BASE = "https://www.youtube.com"
DATA_API = "https://www.googleapis.com/youtube/v3"
API_BATCH = 50  # videos.list takes up to 50 ids per call (1 quota unit per call)
THUMBS = "https://i.ytimg.com/vi"
# Seconds to connect (to each of i.ytimg.com's many addresses in turn) and to read.
THUMB_TIMEOUT = (3, 10)
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
VIDEO_ID_RE = re.compile(r"[A-Za-z0-9_-]{11}")
MEMBERS_MARKERS = ("MEMBERS_ONLY", "メンバー限定", "Members only", "Members-only")
ATOM_NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}

VIDEO_TABS = ("videos", "shorts", "streams")


class YouTubeError(Exception):
    pass


class ThumbUnreachable(YouTubeError):
    """i.ytimg.com did not answer in time (or at all)."""


# --------------------------------------------------------------------------- data


@dataclass
class ChannelMeta:
    title: str | None = None
    avatar_url: str | None = None
    url: str | None = None


@dataclass
class VideoRef:
    """A video seen in a listing (RSS or channel tab)."""

    video_id: str
    sources: set[str] = field(default_factory=set)
    is_short: bool = False
    members_only: bool = False
    title: str | None = None
    published: datetime | None = None  # from RSS when available
    live_hint: str | None = None  # "upcoming" | "live" | None (from tab badges)
    # The title as a channel tab lists it (not RSS, whose copy can lag): titles.py goes by it.
    listed_title: str | None = None
    # A slot's start time as a channel tab writes it (e.g. "2026/12/19 3:00 に公開予定", in a time
    # zone of YouTube's choosing): a change makes the bot read the exact time on the watch page.
    listed_start: str | None = None

    def merge(self, other: VideoRef) -> None:
        self.sources |= other.sources
        self.is_short = self.is_short or other.is_short
        self.members_only = self.members_only or other.members_only
        self.title = self.title or other.title
        self.published = self.published or other.published
        self.live_hint = self.live_hint or other.live_hint
        self.listed_title = self.listed_title or other.listed_title
        self.listed_start = self.listed_start or other.listed_start


@dataclass
class VideoInfo:
    video_id: str
    kind: str  # video | short | premiere | live_upcoming | live_now | live_archive
    title: str
    url: str
    thumbnail: str
    members_only: bool = False
    published: datetime | None = None  # for an upcoming stream: when the slot was created, not made public
    scheduled_start: datetime | None = None
    from_watch_page: bool = True
    ended: datetime | None = None  # live_archive: when the broadcast ended
    started: datetime | None = None  # live_now / live_archive: when the broadcast actually began
    channel_title: str | None = None  # the channel the video is on (from its watch page)
    channel_url: str | None = None
    channel_id: str | None = None  # the channel the video is on (UC...), from its watch page
    gone: bool = False  # the watch page says the video does not exist (deleted) or is private
    # Total views as the watch page gives them (videoDetails.viewCount); None when it gives none.
    # While a stream is on air YouTube counts it differently, so only finished videos use it.
    views: int | None = None


@dataclass
class Post:
    post_id: str
    text: str = ""
    image_url: str | None = None
    members_only: bool = False
    published_text: str | None = None
    poll_choices: list[str] = field(default_factory=list)
    video_id: str | None = None
    shared: bool = False

    @property
    def url(self) -> str:
        return f"{BASE}/post/{self.post_id}"


# --------------------------------------------------------------------------- helpers


def _dig(obj: Any, *keys: Any) -> Any:
    for key in keys:
        if isinstance(obj, dict):
            obj = obj.get(key)
        elif isinstance(obj, list) and isinstance(key, int) and -len(obj) <= key < len(obj):
            obj = obj[key]
        else:
            return None
    return obj


def _walk(obj: Any) -> Iterator[dict]:
    """Pre-order traversal over every dict in a JSON tree (document order)."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


def _extract_json_var(html: str, names: tuple[str, ...]) -> dict | None:
    decoder = json.JSONDecoder()
    for name in names:
        for match in re.finditer(re.escape(name) + r"\s*=\s*", html):
            start = match.end()
            if html.startswith("{", start):
                try:
                    obj, _ = decoder.raw_decode(html, start)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    return obj
    return None


def extract_initial_data(html: str) -> dict | None:
    return _extract_json_var(html, ("var ytInitialData", 'window["ytInitialData"]', "ytInitialData"))


def extract_player_response(html: str) -> dict | None:
    return _extract_json_var(html, ("var ytInitialPlayerResponse", "ytInitialPlayerResponse"))


def is_logged_in(html: str) -> bool:
    return re.search(r'"LOGGED_IN"\s*:\s*true', html) is not None


def _unwrap_redirect(url: str) -> str:
    if url.startswith("/"):
        url = BASE + url
    parsed = urlparse(url)
    if parsed.path == "/redirect":
        target = parse_qs(parsed.query).get("q")
        if target:
            return target[0]
    return url


def text_of(obj: Any) -> str:
    """Flatten a YouTube text object ({simpleText} / {runs} / {content})."""
    if not obj:
        return ""
    if isinstance(obj, str):
        return obj
    if "simpleText" in obj:
        return obj["simpleText"]
    if "content" in obj and isinstance(obj["content"], str):
        return obj["content"]
    parts = []
    for run in obj.get("runs", []):
        text = run.get("text", "")
        url = _dig(run, "navigationEndpoint", "urlEndpoint", "url")
        if url and text.rstrip().endswith(("...", "…")):
            text = _unwrap_redirect(url)  # display text is truncated; use the real link
        parts.append(text)
    return "".join(parts)


def _https(url: str | None) -> str | None:
    if not url:
        return None
    return "https:" + url if url.startswith("//") else url


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _has_members_marker(*objs: Any) -> bool:
    blob = json.dumps([o for o in objs if o], ensure_ascii=False)
    return any(marker in blob for marker in MEMBERS_MARKERS)


_AGE_RE = re.compile(
    r"(\d+)\s*(秒|分|時間|日|週間|週|か月|ヶ月|ヵ月|カ月|年|"
    r"seconds?|minutes?|hours?|days?|weeks?|months?|years?)",
    re.IGNORECASE,
)
_AGE_HOURS = {
    "秒": 1 / 3600, "分": 1 / 60, "時間": 1, "日": 24, "週間": 168, "週": 168,
    "か月": 720, "ヶ月": 720, "ヵ月": 720, "カ月": 720, "年": 8760,
    "second": 1 / 3600, "minute": 1 / 60, "hour": 1, "day": 24, "week": 168,
    "month": 720, "year": 8760,
}


def approx_age_hours(text: str | None) -> float | None:
    """'5 時間前' -> 5.0, '2 days ago' -> 48.0. None when unparseable."""
    if not text:
        return None
    match = _AGE_RE.search(text)
    if not match:
        return None
    unit = match.group(2).lower().rstrip("s") if match.group(2).isascii() else match.group(2)
    return int(match.group(1)) * _AGE_HOURS[unit]


# --------------------------------------------------------------------------- parsers


def _selected_tab_content(data: dict) -> Any:
    for tab in _dig(data, "contents", "twoColumnBrowseResultsRenderer", "tabs") or []:
        renderer = tab.get("tabRenderer") or tab.get("expandableTabRenderer") or {}
        if renderer.get("selected"):
            return renderer.get("content", {})
    return data.get("contents", {})


def parse_channel_meta(data: dict) -> ChannelMeta | None:
    meta = _dig(data, "metadata", "channelMetadataRenderer")
    if not meta:
        return None
    return ChannelMeta(
        title=meta.get("title"),
        avatar_url=_https(_dig(meta, "avatar", "thumbnails", 0, "url")),
        url=meta.get("vanityChannelUrl") or meta.get("channelUrl"),
    )


def _lockup_live_hint(lockup: dict) -> str | None:
    badges = []
    for node in _walk(lockup.get("contentImage")):
        badge = node.get("thumbnailBadgeViewModel")
        if isinstance(badge, dict):
            badges.append((badge.get("text") or "", badge.get("badgeStyle") or ""))
    rows = _dig(lockup, "metadata", "lockupMetadataViewModel", "metadata",
                "contentMetadataViewModel", "metadataRows") or []
    meta_texts = [
        _dig(part, "text", "content") or ""
        for row in rows for part in row.get("metadataParts", [])
    ]
    if any("LIVE" in style for _, style in badges) or any(
        t in ("ライブ", "LIVE") for t, _ in badges
    ) or any("視聴中" in t or "watching" in t for t in meta_texts):
        return "live"
    if any(t in ("配信予定", "プレミア公開", "Upcoming", "Premiere") for t, _ in badges) or any(
        "公開予定" in t or "待機中" in t or "Scheduled" in t or "waiting" in t for t in meta_texts
    ):
        return "upcoming"
    return None


_START_WORDS = ("公開予定", "配信予定", "Scheduled for", "Premieres")


def _lockup_listed_start(lockup: dict) -> str | None:
    """An upcoming lockup's start time as written (not the "N 人が待機中" count beside it)."""
    rows = _dig(lockup, "metadata", "lockupMetadataViewModel", "metadata",
                "contentMetadataViewModel", "metadataRows") or []
    texts = [_dig(part, "text", "content") or "" for row in rows for part in row.get("metadataParts", [])]
    return next((t.strip() for t in texts
                 if any(w in t for w in _START_WORDS) and any(c.isdigit() for c in t)), None)


def parse_tab_videos(data: dict, source: str) -> list[VideoRef]:
    return parse_video_items(_selected_tab_content(data), source)


def parse_video_items(content: Any, source: str) -> list[VideoRef]:
    """Videos in a tab page's content or in the items of one of its continuation pages."""
    refs: list[VideoRef] = []
    seen: set[str] = set()
    for node in _walk(content):
        video_id = title = live_hint = listed_start = None
        is_short = source == "shorts"
        members = False
        if isinstance(lockup := node.get("lockupViewModel"), dict):
            if lockup.get("contentType") not in (None, "LOCKUP_CONTENT_TYPE_VIDEO"):
                continue
            video_id = lockup.get("contentId")
            title = _dig(lockup, "metadata", "lockupMetadataViewModel", "title", "content")
            members = _has_members_marker(
                lockup.get("contentImage"),
                _dig(lockup, "metadata", "lockupMetadataViewModel", "metadata"),
            )
            live_hint = _lockup_live_hint(lockup)
            listed_start = _lockup_listed_start(lockup) if live_hint == "upcoming" else None
        elif isinstance(shorts := node.get("shortsLockupViewModel"), dict):
            video_id = _dig(shorts, "onTap", "innertubeCommand", "reelWatchEndpoint", "videoId")
            if not video_id:
                video_id = (shorts.get("entityId") or "").removeprefix("shorts-shelf-item-")
            title = _dig(shorts, "overlayMetadata", "primaryText", "content")
            is_short = True
        else:
            for key in ("videoRenderer", "gridVideoRenderer", "reelItemRenderer"):
                renderer = node.get(key)
                if isinstance(renderer, dict) and renderer.get("videoId"):
                    video_id = renderer["videoId"]
                    title = text_of(renderer.get("title") or renderer.get("headline"))
                    members = _has_members_marker(renderer.get("badges"))
                    is_short = is_short or key == "reelItemRenderer"
                    if renderer.get("upcomingEventData"):
                        live_hint = "upcoming"
                        start = _dig(renderer, "upcomingEventData", "startTime")
                        listed_start = f"unix {start}" if start else None
                    break
        if not video_id or video_id in seen or not VIDEO_ID_RE.fullmatch(video_id):
            continue
        seen.add(video_id)
        refs.append(VideoRef(video_id, {source}, is_short, members, title or None, None, live_hint,
                             listed_title=title or None, listed_start=listed_start))
    return refs


def continuation_token(content: Any) -> str | None:
    """The token of a tab page's "load more" item (None on its last page)."""
    for node in _walk(content):
        item = node.get("continuationItemRenderer")
        if isinstance(item, dict):
            token = _dig(item, "continuationEndpoint", "continuationCommand", "token")
            if isinstance(token, str) and token:
                return token
    return None


def thumb_version(etag: str | None) -> int | None:
    """i.ytimg.com's ETag of a thumbnail: its version, the Unix time it was set ("1795108436"),
    or 0 for the frame YouTube picked itself."""
    value = (etag or "").strip().removeprefix("W/").strip('"')
    return int(value) if value.isdigit() and int(value) < 1 << 32 else None


def parse_rss(xml_text: str) -> tuple[list[VideoRef], str | None]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise YouTubeError(f"RSS parse error: {exc}") from exc
    refs = []
    for entry in root.findall("a:entry", ATOM_NS):
        video_id = entry.findtext("yt:videoId", namespaces=ATOM_NS)
        if not video_id:
            continue
        link = entry.find("a:link", ATOM_NS)
        href = link.get("href", "") if link is not None else ""
        refs.append(VideoRef(
            video_id=video_id,
            sources={"rss"},
            is_short="/shorts/" in href,
            title=entry.findtext("a:title", namespaces=ATOM_NS),
            published=_parse_iso(entry.findtext("a:published", namespaces=ATOM_NS)),
        ))
    return refs, root.findtext("a:title", namespaces=ATOM_NS)


def _gone_playability(status: dict) -> bool:
    """Deleted / never existed (status ERROR, checked on a real page) or private. A bot check
    (LOGIN_REQUIRED "Sign in to confirm you're not a bot") is not."""
    if not status:
        return False
    if status.get("status") == "ERROR":
        return True
    if status.get("status") == "LOGIN_REQUIRED":
        blob = json.dumps({k: status.get(k) for k in ("reason", "messages")}, ensure_ascii=False)
        return "非公開" in blob or "private" in blob.lower()
    return False


def _members_only_playability(status: dict) -> bool:
    if not status or status.get("status") in (None, "OK"):
        return False
    blob = json.dumps(status, ensure_ascii=False)
    return "メンバー" in blob or "members" in blob.lower()


def classify_video(player: dict | None, ref: VideoRef) -> VideoInfo:
    """Turn a watch-page player response (or, failing that, listing hints) into VideoInfo."""
    video_id = ref.video_id
    player = player or {}
    details = player.get("videoDetails") or {}
    micro = _dig(player, "microformat", "playerMicroformatRenderer") or {}
    status = player.get("playabilityStatus") or {}
    broadcast = micro.get("liveBroadcastDetails") or {}
    usable = bool(details or micro)

    if usable:
        is_live_content = details["isLiveContent"] if "isLiveContent" in details else bool(broadcast)
        upcoming = bool(details.get("isUpcoming")) or status.get("status") == "LIVE_STREAM_OFFLINE"
        live_now = bool(broadcast.get("isLiveNow")) or bool(details.get("isLive"))
        if upcoming:
            kind = "live_upcoming" if is_live_content else "premiere"
        elif live_now:
            kind = "live_now" if is_live_content else "premiere"
        elif is_live_content:
            kind = "live_archive"
        else:
            kind = "short" if ref.is_short else "video"
    else:
        # Watch page unavailable (bot check, network...). Fall back to listing hints.
        if ref.live_hint == "upcoming":
            kind = "live_upcoming"
        elif ref.live_hint == "live":
            kind = "live_now"
        elif "streams" in ref.sources:
            kind = "live_archive"
        else:
            kind = "short" if ref.is_short else "video"

    scheduled = None
    if kind in ("live_upcoming", "premiere"):
        unix = _dig(status, "liveStreamability", "liveStreamabilityRenderer", "offlineSlate",
                    "liveStreamOfflineSlateRenderer", "scheduledStartTime")
        if unix and str(unix).isdigit():
            scheduled = datetime.fromtimestamp(int(unix), tz=timezone.utc)
        else:
            scheduled = _parse_iso(broadcast.get("startTimestamp"))

    thumbs = (details.get("thumbnail") or micro.get("thumbnail") or {}).get("thumbnails") or []
    jpgs = [t.get("url") for t in thumbs if t.get("url") and "webp" not in t["url"]]
    thumbnail = _https(jpgs[-1]) if jpgs else None
    url = f"{BASE}/shorts/{video_id}" if kind == "short" else f"{BASE}/watch?v={video_id}"

    return VideoInfo(
        video_id=video_id,
        kind=kind,
        title=details.get("title") or text_of(micro.get("title")) or ref.title or video_id,
        url=url,
        thumbnail=thumbnail or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        members_only=ref.members_only or _members_only_playability(status),
        published=_parse_iso(micro.get("publishDate") or micro.get("uploadDate")) or ref.published,
        scheduled_start=scheduled,
        from_watch_page=usable,
        ended=_parse_iso(broadcast.get("endTimestamp")) if kind == "live_archive" else None,
        started=(_parse_iso(broadcast.get("startTimestamp"))
                 if kind in ("live_now", "live_archive") else None),
        channel_title=details.get("author") or text_of(micro.get("ownerChannelName")) or None,
        channel_url=(micro.get("ownerProfileUrl") or "").replace("http://", "https://", 1) or None,
        channel_id=details.get("channelId") or micro.get("externalChannelId") or None,
        gone=_gone_playability(status),
        # never the count of another video's page (a redirect or a mixed-up response)
        views=(_view_count(details.get("viewCount"), micro.get("viewCount"))
               if details.get("videoId", video_id) == video_id else None),
    )


def _view_count(*values: Any) -> int | None:
    """The first of the watch page's view counts that is a plain number of views."""
    for value in values:
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        if isinstance(value, str) and value.isascii() and value.isdigit():
            return int(value)
    return None


def _is_members_only_renderer(post: dict) -> bool:
    """A post renderer carries the members-only badge (sponsorsOnlyBadge.sponsorsOnlyBadgeRenderer,
    verified on a real member page) or any similarly named flag."""
    if post.get("sponsorsOnlyBadge"):
        return True
    return any(
        value and key.lower().startswith(("sponsorsonly", "membersonly"))
        for key, value in post.items()
    )


def _parse_post_renderer(post: dict, shared: bool, force_members: bool = False) -> Post | None:
    post_id = post.get("postId")
    if not post_id:
        return None
    members_only = force_members or _is_members_only_renderer(post)
    text = text_of(post.get("contentText") or post.get("content"))
    image = poll = video_id = None
    attachment = post.get("backstageAttachment") or {}
    if img := attachment.get("backstageImageRenderer"):
        image = _dig(img, "image", "thumbnails", -1, "url")
    elif multi := attachment.get("postMultiImageRenderer"):
        image = _dig(multi, "images", 0, "backstageImageRenderer", "image", "thumbnails", -1, "url")
    elif poll_r := attachment.get("pollRenderer"):
        poll = [text_of(c.get("text")) for c in poll_r.get("choices", [])]
    elif video := attachment.get("videoRenderer"):
        video_id = video.get("videoId")
    return Post(
        post_id=post_id,
        text=text,
        image_url=_https(image),
        members_only=members_only,
        published_text=text_of(post.get("publishedTimeText")) or None,
        poll_choices=poll or [],
        video_id=video_id,
        shared=shared,
    )


_POST_ID_IN_JSON = (
    re.compile(r'"postId"\s*:\s*"(Ug[A-Za-z0-9_-]{10,})"'),
    re.compile(r"/post/(Ug[A-Za-z0-9_-]{10,})"),
)


def _locked_post(view_model: dict) -> Post | None:
    """backstageLockedPostViewModel: a locked members-only teaser (no postId field)."""
    blob = json.dumps(view_model, ensure_ascii=False)
    for pattern in _POST_ID_IN_JSON:
        if match := pattern.search(blob):
            return Post(post_id=match.group(1), members_only=True,
                        published_text=text_of(view_model.get("publishedTimeText")) or None)
    return None


def parse_posts_detailed(data: dict) -> tuple[list[Post], int]:
    """Return (posts, number of locked members-only teasers whose id could not be found)."""
    posts: list[Post] = []
    seen: set[str] = set()
    locked_without_id = 0
    content = _selected_tab_content(data)
    candidates: list[tuple[dict, bool, bool]] = []
    found_thread = False
    for node in _walk(content):
        thread = node.get("backstagePostThreadRenderer")
        if isinstance(thread, dict):
            found_thread = True
            wrapper = thread.get("post") or {}
            for key in ("backstagePostRenderer", "postRenderer"):
                if isinstance(renderer := wrapper.get(key), dict):
                    candidates.append((renderer, False, False))
                    break
            else:
                if isinstance(shared := wrapper.get("sharedPostRenderer"), dict):
                    original = shared.get("originalPost") or {}
                    original_members = any(
                        isinstance(o := original.get(k), dict) and _is_members_only_renderer(o)
                        for k in ("backstagePostRenderer", "postRenderer")
                    )
                    candidates.append((shared, True, original_members))
        locked = node.get("backstageLockedPostViewModel")
        if isinstance(locked, dict):
            post = _locked_post(locked)
            if post is None:
                locked_without_id += 1
            elif post.post_id not in seen:
                seen.add(post.post_id)
                posts.append(post)
    if not found_thread:  # unknown layout: take top-level post renderers only
        for node in _walk(content):
            for key in ("backstagePostRenderer", "postRenderer"):
                if isinstance(renderer := node.get(key), dict):
                    candidates.append((renderer, False, False))
    for renderer, shared, force_members in candidates:
        post = _parse_post_renderer(renderer, shared, force_members)
        if post and post.post_id not in seen:
            seen.add(post.post_id)
            posts.append(post)
    return posts, locked_without_id


def parse_posts(data: dict) -> list[Post]:
    return parse_posts_detailed(data)[0]


def posts_section_present(data: dict) -> bool:
    """The posts tab rendered a post list (possibly empty with only a continuation)."""
    markers = ("backstagePostThreadRenderer", "backstageLockedPostViewModel", "continuationItemRenderer")
    return any(any(k in node for k in markers) for node in _walk(_selected_tab_content(data)))


MEMBER_BUTTON_TITLES = ("メンバー特典", "特典を表示", "Perks", "View perks")
JOIN_BUTTON_TITLES = ("メンバーになる", "Join")


def membership_status(data: dict) -> str:
    """From the channel header's membership button: "member" / "not_member" / "unknown".
    Verified on real pages: members see 「メンバー特典」, others 「メンバーになる」."""
    for node in _walk(data.get("header") or {}):
        button = node.get("buttonViewModel")
        if isinstance(button, dict) and button.get("iconName") == "SPONSORSHIP_STAR":
            title = (button.get("title") or "").strip()
            if title in MEMBER_BUTTON_TITLES:
                return "member"
            if title in JOIN_BUTTON_TITLES:
                return "not_member"
    return "unknown"


# --------------------------------------------------------------------------- live chat

# /live_chat?v=ID&is_popout=1 (the page of the chat's pop-out window) carries the chat in its
# ytInitialData: the most recent items (some 60, checked on a free chat: 39 hours of it) and the
# pinned message, the same without cookies.
CHAT_KINDS = {
    "liveChatTextMessageRenderer": "chat",
    "liveChatPaidMessageRenderer": "superchat",
    "liveChatPaidStickerRenderer": "sticker",
    "liveChatMembershipItemRenderer": "membership",
}
PINNED_BANNER = "LIVE_CHAT_BANNER_TYPE_PINNED_MESSAGE"
CHAT_TIMEOUT = (5, 15)


class ChatUnavailable(YouTubeError):
    """The chat page answered without a live chat (chat turned off, stream ended or removed)."""


@dataclass
class ChatMessage:
    id: str
    author: str
    author_id: str | None
    text: str
    at: datetime | None
    kind: str = "chat"  # see CHAT_KINDS
    pinned: bool = False  # the message shown in the chat's pinned banner


@dataclass
class ChatPage:
    messages: list[ChatMessage]  # the chat's items, oldest first
    pinned: list[ChatMessage]  # what the pinned banner shows
    oldest: datetime | None  # the oldest and newest item of anyone in the page
    newest: datetime | None
    items: int = 0


def chat_text(obj: Any) -> str:
    """A chat message's text, emoji included: the character itself, or the :shortcut: of the
    channel's own emoji."""
    if not obj:
        return ""
    if isinstance(obj, str):
        return obj
    if "simpleText" in obj:
        return obj["simpleText"]
    parts = []
    for run in obj.get("runs", []):
        emoji = run.get("emoji")
        if isinstance(emoji, dict):
            shortcuts = [s for s in emoji.get("shortcuts") or [] if isinstance(s, str)]
            if emoji.get("isCustomEmoji") or not emoji.get("emojiId"):
                parts.append(shortcuts[0] if shortcuts else "")
            else:
                parts.append(str(emoji["emojiId"]))
            continue
        parts.append(text_of({"runs": [run]}))
    return "".join(parts)


def _usec_time(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value) / 1_000_000, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _chat_message(key: str, item: dict, pinned: bool = False) -> ChatMessage | None:
    kind = CHAT_KINDS.get(key)
    if kind is None or not isinstance(item, dict) or not item.get("id"):
        return None
    text = chat_text(item.get("message"))
    if kind in ("superchat", "sticker"):
        amount = text_of(item.get("purchaseAmountText"))
        sticker = _dig(item, "sticker", "accessibility", "accessibilityData", "label") or ""
        text = " ".join(p for p in (f"[{amount}]" if amount else "", text or sticker) if p)
    elif kind == "membership":
        header = chat_text(item.get("headerPrimaryText")) or chat_text(item.get("headerSubtext"))
        text = " ".join(p for p in (header, text) if p)
    return ChatMessage(
        id=str(item["id"]), author=text_of(item.get("authorName")),
        author_id=item.get("authorExternalChannelId"), text=text,
        at=_usec_time(item.get("timestampUsec")), kind=kind, pinned=pinned,
    )


def parse_chat(renderer: dict) -> ChatPage:
    """The items and pinned message of a liveChatRenderer (or a get_live_chat continuation)."""
    messages: list[ChatMessage] = []
    pinned: list[ChatMessage] = []
    times: list[datetime] = []
    for action in renderer.get("actions") or []:
        if not isinstance(action, dict):
            continue
        for key, item in (_dig(action, "addChatItemAction", "item") or {}).items():
            if not isinstance(item, dict):
                continue
            if item.get("authorExternalChannelId") and (at := _usec_time(item.get("timestampUsec"))):
                times.append(at)  # people's items only: YouTube's own notes are stamped "now"
            if message := _chat_message(key, item):
                messages.append(message)
        banner = _dig(action, "addBannerToLiveChatCommand", "bannerRenderer", "liveChatBannerRenderer")
        if isinstance(banner, dict) and banner.get("bannerType", PINNED_BANNER) == PINNED_BANNER:
            for key, item in (banner.get("contents") or {}).items():
                if message := _chat_message(key, item, pinned=True):
                    pinned.append(message)
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    messages.sort(key=lambda m: m.at or epoch)
    return ChatPage(messages, pinned, min(times, default=None), max(times, default=None), len(times))


# --------------------------------------------------------------------------- cookies

AUTH_COOKIE_NAMES = ("SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID")


@dataclass
class CookieLoad:
    jar: requests.cookies.RequestsCookieJar
    kept: int = 0
    malformed_lines: int = 0
    other_domains: int = 0


def parse_cookie_text(text: str) -> CookieLoad:
    """Parse Netscape cookies.txt leniently (header optional, BOM/CRLF tolerated,
    #HttpOnly_ prefix, expires=0 -> session cookie). Only youtube.com cookies are kept.
    Never puts cookie names or values into errors or logs."""
    result = CookieLoad(jar=requests.cookies.RequestsCookieJar())
    text = text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n")
    for raw in text.split("\n"):
        line = raw.strip()
        if not line:
            continue
        http_only = line.startswith("#HttpOnly_")
        if http_only:
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        fields = line.split("\t")
        if len(fields) != 7:
            result.malformed_lines += 1
            continue
        domain, _subdomains, path, secure, expires, name, value = fields
        if not _printable_ascii(name) or not _printable_ascii(value) or not name:
            result.malformed_lines += 1
            continue
        bare = domain.lstrip(".").lower()
        if bare != "youtube.com" and not bare.endswith(".youtube.com"):
            result.other_domains += 1
            continue
        expires = expires.strip()
        if expires in ("", "0"):
            expiry = None
        elif expires.isdigit():
            expiry = int(expires)
        else:
            result.malformed_lines += 1
            continue
        result.jar.set_cookie(http.cookiejar.Cookie(
            version=0, name=name, value=value, port=None, port_specified=False,
            domain=domain, domain_specified=domain.startswith("."),
            domain_initial_dot=domain.startswith("."), path=path or "/", path_specified=True,
            secure=secure.strip().upper() == "TRUE", expires=expiry, discard=expiry is None,
            comment=None, comment_url=None, rest={"HttpOnly": None} if http_only else {},
        ))
        result.kept += 1
    return result


def _printable_ascii(text: str) -> bool:
    return all(0x20 < ord(ch) < 0x7F for ch in text)


def has_auth_cookies(jar) -> bool:
    names = {cookie.name for cookie in jar}
    return "LOGIN_INFO" in names and any(n in names for n in AUTH_COOKIE_NAMES)


# --------------------------------------------------------------------------- client


@dataclass
class PostsPage:
    posts: list[Post]
    logged_in: bool
    meta: ChannelMeta | None
    valid: bool = True  # the post list itself was rendered
    membership: str = "unknown"  # member | not_member | unknown (only meaningful when logged in)
    locked_without_id: int = 0


class YouTubeClient:
    def __init__(self, channel_id: str, cookie_text: str | None = None,
                 cookie_error: str | None = None, timeout: float = 20.0,
                 cookie_source: str | None = None, cookie_transient: bool = False,
                 cookies_configured: bool | None = None, api_key: str | None = None):
        self.channel_id = channel_id
        self.api_key = api_key  # YouTube Data API key: view counts only (fetch_view_counts)
        self.timeout = timeout
        self.session = self._new_session()
        self.session.cookies.set("SOCS", "CAI", domain=".youtube.com")  # skip consent wall
        self.cookies_configured = (bool(cookie_text or cookie_error)
                                   if cookies_configured is None else cookies_configured)
        self.cookie_error = cookie_error
        self.cookie_source = cookie_source
        self.cookie_transient = cookie_transient
        self.cookie_info: str | None = None
        self.member_session: requests.Session | None = None
        if cookie_text and not cookie_error:
            loaded = parse_cookie_text(cookie_text)
            if loaded.malformed_lines:
                log.warning("ignored %d malformed cookie line(s)", loaded.malformed_lines)
            if not has_auth_cookies(loaded.jar):
                if cookie_source == "firefox":
                    # Not logged in (yet) or logged out in the bot profile: fixable by logging in.
                    self.cookie_error = "the Firefox profile is not logged in to YouTube (no LOGIN_INFO / SAPISID)"
                    self.cookie_transient = True
                else:
                    self.cookie_error = "no YouTube login cookies (LOGIN_INFO / SAPISID) in the cookie data"
            else:
                if "SOCS" not in {c.name for c in loaded.jar}:
                    loaded.jar.set("SOCS", "CAI", domain=".youtube.com")
                self.member_session = self._new_session()
                self.member_session.cookies = loaded.jar

    @classmethod
    def from_config(cls, cfg) -> YouTubeClient:
        source = cfg.load_cookies()
        client = cls(cfg.youtube_channel_id, source.text, source.error,
                     cookie_source=source.origin, cookie_transient=source.transient,
                     cookies_configured=cfg.cookies_configured, api_key=cfg.youtube_api_key)
        client.cookie_info = source.info
        return client

    @staticmethod
    def _new_session() -> requests.Session:
        session = requests.Session()
        session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Language": "ja-JP,ja;q=0.9,en;q=0.5",
        })
        return session

    @property
    def has_cookies(self) -> bool:
        return self.member_session is not None

    def _get(self, url: str, session: requests.Session | None = None, **params: str) -> str:
        try:
            resp = (session or self.session).get(url, params=params or None, timeout=self.timeout)
        except (requests.RequestException, ValueError) as exc:
            # ValueError covers header encoding errors; never include the exception text,
            # which could quote cookie characters.
            raise YouTubeError(f"GET {urlparse(url).path} failed: {exc.__class__.__name__}") from None
        if resp.status_code != 200:
            raise YouTubeError(f"GET {urlparse(url).path} -> HTTP {resp.status_code}")
        return resp.text

    def _get_initial_data(self, path: str, session: requests.Session | None = None,
                          **params: str) -> tuple[str, dict]:
        """YouTube occasionally serves a page variant without ytInitialData; retry once."""
        for attempt in range(2):
            html = self._get(BASE + path, session=session, hl="ja", gl="JP", **params)
            data = extract_initial_data(html)
            if data is not None:
                return html, data
            if attempt == 0:
                time.sleep(2)
        raise YouTubeError(f"ytInitialData not found on {path}")

    def _tab_path(self, tab: str) -> str:
        return f"/channel/{self.channel_id}/{tab}"

    def fetch_rss(self) -> tuple[list[VideoRef], str | None]:
        xml_text = self._get(f"{BASE}/feeds/videos.xml", channel_id=self.channel_id)
        return parse_rss(xml_text)

    def fetch_tab(self, tab: str) -> tuple[list[VideoRef], ChannelMeta | None]:
        _, data = self._get_initial_data(self._tab_path(tab))
        return parse_tab_videos(data, tab), parse_channel_meta(data)

    def fetch_tab_all(self, tab: str, max_pages: int = 40) -> list[VideoRef]:
        """Every video of a tab: its first page, then its "load more" pages (public, no cookies)."""
        html, data = self._get_initial_data(self._tab_path(tab))
        content = _selected_tab_content(data)
        refs = parse_video_items(content, tab)
        token = continuation_token(content)
        version = re.search(r'"INNERTUBE_CLIENT_VERSION"\s*:\s*"([^"]+)"', html)
        if token and not version:
            raise YouTubeError(f"no client version on /{tab}: cannot load its further pages")
        session = self._new_session()
        pages = 1
        while token:
            if pages >= max_pages:
                raise YouTubeError(f"/{tab} has more than {max_pages} pages")
            body = {"context": {"client": {"clientName": "WEB", "clientVersion": version.group(1),
                                           "hl": "ja", "gl": "JP"}},
                    "continuation": token}
            try:
                resp = session.post(f"{BASE}/youtubei/v1/browse", params={"prettyPrint": "false"},
                                    json=body, timeout=self.timeout)
                data = resp.json() if resp.status_code == 200 else None
            except (requests.RequestException, ValueError) as exc:
                raise YouTubeError(f"/{tab} page {pages + 1} failed: {exc.__class__.__name__}") from None
            if not isinstance(data, dict):
                raise YouTubeError(f"/{tab} page {pages + 1} -> HTTP {resp.status_code}")
            items = [item for action in data.get("onResponseReceivedActions") or []
                     for item in _dig(action, "appendContinuationItemsAction", "continuationItems") or []]
            if not items:
                raise YouTubeError(f"/{tab} page {pages + 1} came back empty")
            known = {ref.video_id for ref in refs}
            refs += [ref for ref in parse_video_items(items, tab) if ref.video_id not in known]
            token = continuation_token(items)
            pages += 1
        return refs

    # Thumbnails live on i.ytimg.com. A URL with ?v=<version in hex> is answered (with the
    # newest image) only when the thumbnail is at least that new, else HTTP 404 (cached 30 s),
    # and it is a cache key of its own: plain URLs may serve an old copy for up to 2 hours.

    def thumb_probe(self, video_id: str, newer_than: int) -> int | None:
        """The thumbnail's version if it is newer than `newer_than` (-1: any), else None."""
        url = f"{THUMBS}/{video_id}/mqdefault.jpg?v={newer_than + 1:x}"
        try:
            resp = self._thumb_session().head(url, timeout=THUMB_TIMEOUT)
        except requests.RequestException as exc:
            raise ThumbUnreachable(f"thumbnail check failed: {exc.__class__.__name__}") from None
        if resp.status_code == 404:
            return None
        version = thumb_version(resp.headers.get("ETag")) if resp.status_code == 200 else None
        if version is None:
            raise YouTubeError(f"thumbnail check -> HTTP {resp.status_code} (ETag {resp.headers.get('ETag')!r})")
        return version

    def thumb_image(self, video_id: str, version: int | None) -> tuple[int, bytes, str]:
        """(version, JPEG, file name) of the thumbnail, at least as new as `version` (a small
        number such as a minute count gets the current one without any cache's old copy;
        None: the plain URL). The largest size there is: maxresdefault, else hqdefault."""
        last = "no image"
        query = "" if version is None else f"?v={version:x}"
        for name in ("maxresdefault.jpg", "hqdefault.jpg"):
            try:
                resp = self._thumb_session().get(f"{THUMBS}/{video_id}/{name}{query}",
                                                 timeout=THUMB_TIMEOUT)
            except requests.RequestException as exc:
                raise ThumbUnreachable(f"thumbnail download failed: {exc.__class__.__name__}") from None
            got = thumb_version(resp.headers.get("ETag"))
            if resp.status_code == 200 and got is not None and resp.content:
                return got, resp.content, name
            last = f"HTTP {resp.status_code}"
        raise YouTubeError(f"thumbnail download -> {last}")

    def _thumb_session(self) -> requests.Session:
        if getattr(self, "_thumbs", None) is None:
            self._thumbs = self._new_session()  # no YouTube cookies
        return self._thumbs

    def fetch_chat(self, video_id: str) -> ChatPage:
        """The recent items and the pinned message of a stream's live chat (no cookies: the
        chat reads the same to anyone, also when only members may write in it)."""
        url = f"{BASE}/live_chat"
        try:
            resp = self._thumb_session().get(url, params={"v": video_id, "is_popout": "1", "hl": "ja",
                                                          "gl": "JP"}, timeout=CHAT_TIMEOUT)
        except (requests.RequestException, ValueError) as exc:
            raise YouTubeError(f"GET /live_chat failed: {exc.__class__.__name__}") from None
        if resp.status_code != 200:
            raise YouTubeError(f"GET /live_chat -> HTTP {resp.status_code}")
        data = extract_initial_data(resp.text)
        if data is None:
            raise YouTubeError("ytInitialData not found on /live_chat")
        renderer = _dig(data, "contents", "liveChatRenderer")
        if not isinstance(renderer, dict):
            note = text_of(_dig(data, "contents", "messageRenderer", "text"))
            raise ChatUnavailable(f"no live chat on /live_chat{f' ({note[:80]})' if note else ''}")
        return parse_chat(renderer)

    def fetch_video_info(self, ref: VideoRef) -> VideoInfo:
        try:
            html = self._get(f"{BASE}/watch", v=ref.video_id, hl="ja", gl="JP")
            player = extract_player_response(html)
        except YouTubeError as exc:
            log.warning("watch page for %s unavailable (%s); using listing hints", ref.video_id, exc)
            player = None
        if player:
            status = player.get("playabilityStatus") or {}
            if status.get("status") == "LOGIN_REQUIRED" and not player.get("videoDetails"):
                log.warning("watch page for %s asks for sign-in (bot check?)", ref.video_id)
        return classify_video(player, ref)

    def fetch_view_counts(self, video_ids: list[str]) -> dict[str, int]:
        """Total views by video id, from the YouTube Data API (videos.list, part=statistics: one
        quota unit per call of up to API_BATCH ids). A video the API does not list (deleted,
        private, a wrong id) or lists without a count is missing from the result. The key goes in
        a header, never in the URL, and errors never quote the request."""
        if not self.api_key:
            raise YouTubeError("no YouTube Data API key (YOUTUBE_API_KEY)")
        counts: dict[str, int] = {}
        for start in range(0, len(video_ids), API_BATCH):
            batch = video_ids[start:start + API_BATCH]
            try:
                resp = requests.get(f"{DATA_API}/videos", timeout=THUMB_TIMEOUT,
                                    headers={"X-Goog-Api-Key": self.api_key},
                                    params={"part": "statistics", "id": ",".join(batch),
                                            "fields": "items(id,statistics/viewCount)"})
            except (requests.RequestException, ValueError) as exc:
                raise YouTubeError(f"videos.list failed: {exc.__class__.__name__}") from None
            try:
                body = resp.json()
            except ValueError:
                body = None
            if resp.status_code != 200:
                errors = _dig(body, "error", "errors") if isinstance(body, dict) else None
                reasons = sorted({str(e.get("reason")) for e in errors or [] if isinstance(e, dict) and e.get("reason")})
                raise YouTubeError(f"videos.list -> HTTP {resp.status_code}"
                                   + (f" ({', '.join(reasons)})" if reasons else ""))
            if not isinstance(body, dict) or not isinstance(body.get("items", []), list):
                raise YouTubeError("videos.list returned no JSON object with a list of items")
            for item in body.get("items") or []:
                if not isinstance(item, dict) or item.get("id") not in batch:
                    continue
                views = _view_count(_dig(item, "statistics", "viewCount"))
                if views is not None:
                    counts[item["id"]] = views
        return counts

    def fetch_posts_page(self, member: bool = False) -> PostsPage:
        """The posts tab, logged out (default) or with the member's cookies."""
        if member and self.member_session is None:
            raise YouTubeError("no usable member cookies")
        session = self.member_session if member else self.session
        html, data = self._get_initial_data(self._tab_path("posts"), session=session)
        posts, locked_without_id = parse_posts_detailed(data)
        return PostsPage(
            posts=posts,
            logged_in=is_logged_in(html),
            meta=parse_channel_meta(data),
            valid=posts_section_present(data),
            membership=membership_status(data),
            locked_without_id=locked_without_id,
        )

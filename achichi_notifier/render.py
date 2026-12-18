"""Build Discord message payloads (content + embed) for each notification type."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .youtube import ChannelMeta, Post, VideoInfo

HEADLINES = {
    "video": "🎬 新しい動画が公開されました",
    "short": "📱 新しいショートが公開されました",
    "premiere": "🎬 プレミア公開の予定が作成されました",
    "live_upcoming": "📅 配信枠が作成されました",
    "live_now": "🔴 配信が始まりました",
    "live_archive": "📼 配信アーカイブが公開されました",
    "post": "📝 新しい投稿がありました",
    "member_post": "🔒 メンバー限定の投稿がありました",
    "member_post_edit": "✏️ メンバー限定の投稿が編集されました",
    "collab_live": "🔴 配信が始まりました",  # a `watch` stream on another channel
    # A thumbnail of this channel's stream (slot or archive), video or short was changed.
    "thumb_live": "🖼️ サムネイルが変更されました",
    "thumb_video": "🖼️ サムネイルが変更されました",
    "thumb_short": "🖼️ サムネイルが変更されました",
    # A title of this channel's stream (slot or archive), video or short was changed.
    "title_live": "✏️ タイトルが変更されました",
    "title_video": "✏️ タイトルが変更されました",
    "title_short": "✏️ タイトルが変更されました",
    # The start time of this channel's stream slot (already announced) was moved.
    "live_reschedule": "🕒 配信の開始予定時刻が変更されました",
    # A slot of this channel begins in about five minutes (the user's own server only).
    "live_soon": "⏰ まもなく配信が始まります",
    # This channel's message in a live chat registered with `chat` (e.g. the free chat).
    "chat": "💬 チャット欄に書き込みがありました",
    "chat_pinned": "📌 チャット欄のメッセージが固定されました",
    # The thumbnail of a free chat slot (a stream EXCLUDE_LIVE_TITLES leaves out), where the
    # channel puts its weekly schedule, was changed.
    "schedule": "📅 予定表が更新されました",
    # A video registered with `milestone` passed its view count (the message names the number).
    "milestone": "🎉 再生回数の節目を突破しました",
    # The daily forecast of when the registered videos reach their view counts (silent).
    "milestone_forecast": "📈 再生回数の節目の達成予想",
}
LABELS = {
    "video": "動画", "short": "ショート", "premiere": "プレミア公開",
    "live_upcoming": "配信予定", "live_now": "ライブ配信中", "live_archive": "配信アーカイブ",
    "post": "投稿", "member_post": "メンバー限定投稿",
}
COLORS = {
    "video": 0xFF0033, "short": 0xFF4E8A, "premiere": 0xFF0033,
    "live_upcoming": 0x2ECC71, "live_now": 0xE01E1E, "live_archive": 0x95A5A6,
    "post": 0x5865F2, "member_post": 0xD4AF37,
}
# Which destination group (channel / mention) each notification kind belongs to.
GROUPS = {
    "video": "video", "premiere": "video", "short": "short",
    "live_upcoming": "live", "live_now": "live", "live_archive": "live",
    "post": "post", "member_post": "post", "member_post_edit": "post", "collab_live": "live",
    "thumb_live": "live", "thumb_video": "video", "thumb_short": "short",
    "chat": "live", "chat_pinned": "live",
    "title_live": "live", "title_video": "video", "title_short": "short",
    "live_reschedule": "live", "live_soon": "live",
    "schedule": "live",
    "milestone": "video", "milestone_forecast": "video",
}
# Notification kinds a destination takes or leaves on their own (destinations.KIND_CHOICES);
# every other kind goes by its GROUPS entry.
DEST_KINDS = {"member_post": "member_post", "member_post_edit": "member_post_edit", "collab_live": "collab",
              "thumb_live": "thumbnail", "thumb_video": "thumbnail", "thumb_short": "thumbnail",
              "chat": "chat", "chat_pinned": "chat",
              "title_live": "title", "title_video": "title", "title_short": "title",
              "live_reschedule": "reschedule", "live_soon": "reminder",
              "schedule": "schedule", "milestone": "milestone", "milestone_forecast": "forecast"}
_JST = timezone(timedelta(hours=9))
THUMB_COLOR = 0xF1C40F
TITLE_COLOR = 0x1ABC9C
RESCHEDULE_COLOR = 0xE67E22
REMINDER_COLOR = 0xF39C12
SCHEDULE_COLOR = 0x3498DB
MILESTONE_COLOR = 0xFFB300
FORECAST_COLOR = 0x607D8B
SUPPRESS_NOTIFICATIONS = 1 << 12  # Discord's "@silent" message flag (discord_api has the same)
CHAT_COLOR = 0x9B59B6
CHAT_KIND_LABELS = {"chat": "チャット", "superchat": "スーパーチャット", "sticker": "スーパーステッカー",
                    "membership": "メンバーシップ"}


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _author(meta: ChannelMeta | None) -> dict | None:
    if not meta or not meta.title:
        return None
    author = {"name": _cut(meta.title, 256)}
    if meta.url:
        author["url"] = meta.url
    if meta.avatar_url:
        author["icon_url"] = meta.avatar_url
    return author


def _content(kind: str, mention: str | None) -> str:
    headline = HEADLINES[kind]
    return f"{mention} {headline}" if mention else headline


def _allowed_mentions(mention: str | None) -> dict:
    return {"parse": ["roles", "users", "everyone"]} if mention else {"parse": []}


def _discord_time(dt: datetime) -> str:
    ts = int(dt.timestamp())
    return f"<t:{ts}:F>（<t:{ts}:R>）"


def video_payload(info: VideoInfo, meta: ChannelMeta | None, mention: str | None) -> dict:
    kind = info.kind
    embed: dict = {
        "title": _cut(info.title, 256),
        "url": info.url,
        "color": COLORS[kind],
        "image": {"url": info.thumbnail},
        "footer": {"text": f"YouTube・{LABELS[kind]}"},
    }
    if author := _author(meta):
        embed["author"] = author
    # A stream that is on air shows when it began (its publish date is when the slot was made).
    stamp = info.started if kind == "live_now" and info.started else info.published
    if stamp:
        embed["timestamp"] = stamp.isoformat()
    fields = []
    if info.scheduled_start and kind in ("live_upcoming", "premiere"):
        fields.append({"name": "開始予定", "value": _discord_time(info.scheduled_start), "inline": False})
    if info.members_only:
        fields.append({"name": "公開範囲", "value": "🔒 メンバー限定", "inline": True})
    if fields:
        embed["fields"] = fields
    return {
        "content": _content(kind, mention),
        "embeds": [embed],
        "allowed_mentions": _allowed_mentions(mention),
    }


def post_payload(post: Post, meta: ChannelMeta | None, mention: str | None) -> dict:
    footer = "YouTube・投稿" + (f"・{post.published_text}" if post.published_text else "")
    if post.members_only:
        # Members-only: never include text, images, poll choices or attachments.
        embed: dict = {
            "title": "🔒 メンバー限定の投稿",
            "url": post.url,
            "description": "内容はメンバー限定のため表示していません。\nリンク先（メンバーのみ閲覧可）で確認してください。",
            "color": COLORS["member_post"],
            "footer": {"text": footer},
        }
        kind = "member_post"
    else:
        lines = post.text.strip().splitlines()
        title = _cut(lines[0], 200) if lines and lines[0].strip() else "投稿"
        body = "\n".join(lines[1:]).strip() if lines and lines[0].strip() else post.text.strip()
        embed = {
            "title": title,
            "url": post.url,
            "color": COLORS["post"],
            "footer": {"text": footer},
        }
        if body:
            embed["description"] = _cut(body, 2000)
        if post.image_url:
            embed["image"] = {"url": post.image_url}
        fields = []
        if post.poll_choices:
            choices = "\n".join(f"・{_cut(c, 80)}" for c in post.poll_choices[:10])
            fields.append({"name": "アンケート", "value": _cut(choices, 1024), "inline": False})
        if post.video_id:
            fields.append({"name": "添付動画", "value": f"https://youtu.be/{post.video_id}",
                           "inline": False})
        if post.shared:
            fields.append({"name": "種類", "value": "共有された投稿", "inline": True})
        if fields:
            embed["fields"] = fields
        kind = "post"
    if author := _author(meta):
        embed["author"] = author
    return {
        "content": _content(kind, mention),
        "embeds": [embed],
        "allowed_mentions": _allowed_mentions(mention),
    }


LINE_NOTE = "※ 行は空行を除いて数えています。"


def post_edit_payload(post: Post, url: str, changed: list[str], meta: ChannelMeta | None,
                      text_where: str | None = None) -> dict:
    """An edit of a members-only post: link-only like the post itself (never its text, images,
    poll choices or attachments), with which parts changed and, given text_where
    (post_edits.text_where), which lines of the text by their numbers only. `url` is the post
    link with a fragment naming this version, so the "already posted?" check tells edits apart."""
    footer = "YouTube・投稿" + (f"・{post.published_text}" if post.published_text else "")
    embed: dict = {
        "title": "🔒 メンバー限定の投稿",
        "url": url,
        "description": "投稿が編集されました。内容はメンバー限定のため表示していません。\n"
                       "リンク先（メンバーのみ閲覧可）で確認してください。",
        "color": COLORS["member_post"],
        "footer": {"text": footer},
    }
    if changed:
        value = "・".join(f"{label}（{text_where}）" if text_where and label == "本文" else label
                         for label in changed)
        if text_where and any(ch.isdigit() for ch in text_where):  # a line number or count
            value += "\n" + LINE_NOTE
        embed["fields"] = [{"name": "変わったところ", "value": value, "inline": False}]
    if author := _author(meta):
        embed["author"] = author
    return {
        "content": _content("member_post_edit", None),
        "embeds": [embed],
        "allowed_mentions": _allowed_mentions(None),
    }


def thumb_payload(kind: str, title: str, url: str, label: str, meta: ChannelMeta | None,
                  changed: datetime, after: str, before: str | None, before_known: bool = False) -> dict:
    """A changed thumbnail: the old and the new image side by side (two embeds with the same
    link make one embed with both images), or the new one alone when the old one is unknown
    (before_known: there is one, but this message cannot carry it, e.g. a retry by link).
    `after` / `before` are image URLs (attachment://... for uploaded files)."""
    alone = ("変更後のサムネイルです（変更前の画像は付けられませんでした）。" if before_known
             else "変更後のサムネイルです（変更前の画像はありません）。")
    embed: dict = {
        "title": _cut(title, 256),
        "url": url,
        "color": THUMB_COLOR,
        "description": "左が変更前、右が変更後です。" if before else alone,
        "image": {"url": before or after},
        "footer": {"text": f"YouTube・サムネイル変更・{label}"},
        "timestamp": changed.isoformat(),
    }
    if author := _author(meta):
        embed["author"] = author
    embeds = [embed, {"url": url, "image": {"url": after}}] if before else [embed]
    return {"content": _content(kind, None), "embeds": embeds, "allowed_mentions": _allowed_mentions(None)}


def schedule_payload(title: str, url: str, meta: ChannelMeta | None, changed: datetime, image: str) -> dict:
    """The free chat slot's new thumbnail (the weekly schedule), large: `image` is its URL
    (attachment://... for an uploaded file)."""
    embed: dict = {
        "title": _cut(title, 256),
        "url": url,
        "color": SCHEDULE_COLOR,
        "description": "フリーチャット枠のサムネイル（予定表）が新しくなりました。",
        "image": {"url": image},
        "footer": {"text": "YouTube・フリーチャットのサムネイル"},
        "timestamp": changed.isoformat(),
    }
    if author := _author(meta):
        embed["author"] = author
    return {"content": _content("schedule", None), "embeds": [embed], "allowed_mentions": _allowed_mentions(None)}


def format_count(n: int) -> str:
    """A view count in Japanese units when round (2000000 -> 200万, 150000000 -> 1億5000万),
    else with thousands separators."""
    if n <= 0 or n % 10_000:
        return f"{n:,}"
    oku, man = divmod(n // 10_000, 10_000)
    return (f"{oku}億" if oku else "") + (f"{man}万" if man else "")


def milestone_payload(video_id: str, title: str, goal: int, views: int, reached: datetime,
                      thumb: str | None, published: datetime | None, meta: ChannelMeta | None) -> dict:
    """A registered video passed `goal` views (milestones.py): the link carries the goal, so the
    "already posted?" check tells it from the video's own notice and from other goals."""
    embed: dict = {
        "title": _cut(title, 256),
        "url": f"https://www.youtube.com/watch?v={video_id}#views-{goal}",
        "color": MILESTONE_COLOR,
        "description": f"再生回数が **{format_count(goal)}回** を超えました。",
        "image": {"url": thumb or f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"},
        "fields": [{"name": "確認したときの再生回数", "value": f"{views:,} 回", "inline": True}],
        "footer": {"text": "YouTube・再生回数"},
        "timestamp": reached.isoformat(),
    }
    if published:
        days = (reached.astimezone(_JST).date() - published.astimezone(_JST).date()).days
        embed["fields"].append({"name": "公開から", "value": f"{days:,} 日（{published.astimezone(_JST):%Y/%m/%d} 公開）",
                                "inline": True})
    if author := _author(meta):
        embed["author"] = author
    return {"content": f"🎉 {format_count(goal)}回再生を突破しました", "embeds": [embed],
            "allowed_mentions": _allowed_mentions(None)}


def forecast_payload(entries: list[tuple[dict, str, ChannelMeta | None]], now: datetime) -> dict:
    """The daily forecast (milestones.forecast_text) for each waiting `milestone` entry, with the
    channel of its video, sent without sound or push (a status report, not news;
    discord_api.SILENT_NOTICES keeps it from being taken for a preview)."""
    embeds = []
    for entry, text, meta in entries:
        last = entry.get("last") or [0, 0]
        goal = int(entry["goal"])
        embed: dict = {
            "title": _cut(str(entry.get("title") or entry["video"]), 256),
            # one link per goal and day: the "already posted?" check never takes it for another day's
            "url": f"https://www.youtube.com/watch?v={entry['video']}#forecast-{goal}-{now.astimezone(_JST):%Y%m%d}",
            "color": FORECAST_COLOR,
            "description": _cut(f"**{format_count(goal)}回**まで あと {max(0, goal - int(last[1])):,} 回"
                                f"（いま {int(last[1]):,} 回）\n{text}", 4000),
            "footer": {"text": "YouTube・再生回数の予想"},
            "timestamp": now.isoformat(),
        }
        if entry.get("thumb"):
            embed["thumbnail"] = {"url": entry["thumb"]}
        if author := _author(meta):
            embed["author"] = author
        embeds.append(embed)
    return {"content": HEADLINES["milestone_forecast"], "embeds": embeds,
            "allowed_mentions": _allowed_mentions(None), "flags": SUPPRESS_NOTIFICATIONS}


def title_payload(kind: str, url: str, old: str, new: str, label: str, meta: ChannelMeta | None,
                  changed: datetime, image: str) -> dict:
    """A changed title: the old and the new one, with the video's current thumbnail."""
    embed: dict = {
        "title": _cut(new, 256),
        "url": url,
        "color": TITLE_COLOR,
        "description": _cut(f"**変更前**\n{old}\n**変更後**\n{new}", 4000),
        "thumbnail": {"url": image},
        "footer": {"text": f"YouTube・タイトル変更・{label}"},
        "timestamp": changed.isoformat(),
    }
    if author := _author(meta):
        embed["author"] = author
    return {"content": _content(kind, None), "embeds": [embed], "allowed_mentions": _allowed_mentions(None)}


def _shift(old: datetime, new: datetime) -> str:
    """How far a start time moved, e.g. "1時間30分遅くなりました"."""
    minutes = round(abs((new - old).total_seconds()) / 60)
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    span = "".join(f"{n}{unit}" for n, unit in ((days, "日"), (hours, "時間"), (minutes, "分")) if n)
    return f"{span or '1分未満'}{'遅く' if new > old else '早く'}なりました"


def reschedule_payload(url: str, title: str, old: datetime, new: datetime, meta: ChannelMeta | None,
                       changed: datetime, image: str, sample: bool = False) -> dict:
    """A stream slot's start time was moved: the old and the new one, with its thumbnail.
    sample: a made-up move (preview), said so where everyone reading it sees it."""
    note = "【見本・実際の変更ではありません】\n" if sample else ""
    embed: dict = {
        "title": _cut(title, 256),
        "url": url,
        "color": RESCHEDULE_COLOR,
        "description": f"{note}開始予定が{_shift(old, new)}。",
        "fields": [{"name": "変更前", "value": f"<t:{int(old.timestamp())}:F>", "inline": False},
                   {"name": "変更後", "value": _discord_time(new), "inline": False}],
        "thumbnail": {"url": image},
        "footer": {"text": "YouTube・開始予定時刻の変更" + ("（見本）" if sample else "")},
        "timestamp": changed.isoformat(),
    }
    if author := _author(meta):
        embed["author"] = author
    return {"content": _content("live_reschedule", None), "embeds": [embed],
            "allowed_mentions": _allowed_mentions(None)}


def reminder_payload(url: str, title: str, start: datetime, meta: ChannelMeta | None, image: str) -> dict:
    """A stream slot begins in about five minutes: when, with its thumbnail."""
    embed: dict = {
        "title": _cut(title, 256),
        "url": url,
        "color": REMINDER_COLOR,
        "fields": [{"name": "開始予定", "value": _discord_time(start), "inline": False}],
        "image": {"url": image},
        "footer": {"text": "YouTube・まもなく開始"},
    }
    if author := _author(meta):
        embed["author"] = author
    return {"content": _content("live_soon", None), "embeds": [embed], "allowed_mentions": _allowed_mentions(None)}


def chat_payload(entry: dict, url: str, stream_title: str | None, meta: ChannelMeta | None,
                 channel_id: str | None) -> dict:
    """A message kept from a live chat (a chat_log entry, see chat.py). The text goes in the
    embed only, so whatever it says can never ping anyone. `url` is the stream with a marker of
    this message (the duplicate check goes by link)."""
    pinned = bool(entry.get("pinned"))
    kind = "chat_pinned" if pinned else "chat"
    text = str(entry.get("text") or "").strip()
    footer = "YouTube・チャット欄"
    if entry.get("kind") in CHAT_KIND_LABELS and entry.get("kind") != "chat":
        footer += "・" + CHAT_KIND_LABELS[entry["kind"]]  # e.g. a super chat
    embed: dict = {
        "title": _cut(stream_title or "ライブ配信", 256),
        "url": url,
        "color": CHAT_COLOR,
        "description": _cut(text, 4000) if text else "（本文なし）",
        "footer": {"text": footer + ("・固定" if pinned else "")},
    }
    author = {"name": _cut(str(entry.get("author") or "?"), 256)}
    if channel_id and entry.get("author_id") == channel_id and meta:
        if meta.url:
            author["url"] = meta.url
        if meta.avatar_url:
            author["icon_url"] = meta.avatar_url
    embed["author"] = author
    if entry.get("at"):
        embed["timestamp"] = str(entry["at"])
    return {"content": _content(kind, None), "embeds": [embed], "allowed_mentions": _allowed_mentions(None)}


def apply_mention(payload: dict, mention: str | None) -> dict:
    """Copy of a payload rendered without a mention, with this destination's mention added."""
    result = dict(payload)
    if mention:
        result["content"] = f"{mention} {payload['content']}"
    result["allowed_mentions"] = _allowed_mentions(mention)
    return result

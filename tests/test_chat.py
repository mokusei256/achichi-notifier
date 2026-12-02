"""This channel's messages in a registered live chat (e.g. the free chat): kept, and sent to the
destinations that take the "chat" kind (main, and every other one by default)."""

import logging
from datetime import datetime, timedelta, timezone

import pytest

from achichi_notifier import chat, chat_cli, control, notifier
from achichi_notifier import destinations as dests
from achichi_notifier.discord_api import DiscordError
from achichi_notifier.state import CHAT_LOG_MAX_ENTRIES, FileStateStore, State
from achichi_notifier.youtube import (ChatUnavailable, VideoInfo, VideoRef, YouTubeClient, YouTubeError,
                                      chat_text, parse_chat)

from test_notifier import FakeDiscordClient, FakeYouTube, _cfg, _state, _write_state, fake_youtube  # noqa: F401

OWNER = "UC"  # _cfg's YOUTUBE_CHANNEL_ID
FREE = "freechat001"
OTHER = "collab00001"
# Recent, not a fixed date: a kept message written more than MAX_AGE_HOURS before the run is
# never announced, so a fixed date would make the announcing tests pass for the wrong reason later.
T0 = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(hours=1)
PINNED = "LIVE_CHAT_BANNER_TYPE_PINNED_MESSAGE"


def _usec(at):
    return str(int(at.timestamp() * 1_000_000))


def _msg(mid, author_id, text, at, author=None, renderer="liveChatTextMessageRenderer", **extra):
    runs = text if isinstance(text, list) else [{"text": text}]
    item = {"id": mid, "authorExternalChannelId": author_id,
            "authorName": {"simpleText": author or f"@{author_id}"},
            "timestampUsec": _usec(at), "message": {"runs": runs}, **extra}
    return {"addChatItemAction": {"item": {renderer: item}}}


def _pin(action, banner_type=PINNED):
    renderer, item = next(iter(action["addChatItemAction"]["item"].items()))
    return {"addBannerToLiveChatCommand": {"bannerRenderer": {"liveChatBannerRenderer": {
        "bannerType": banner_type, "contents": {renderer: item},
        "header": {"liveChatBannerHeaderRenderer": {"text": {"runs": [{"text": "@x"},
                                                                     {"text": " さんによって固定されています"}]}}}}}}}


def _welcome(at):
    return {"addChatItemAction": {"item": {"liveChatViewerEngagementMessageRenderer": {
        "id": "welcome", "timestampUsec": _usec(at), "message": {"runs": [{"text": "チャットへようこそ！"}]}}}}}


def _fans(start, count, minutes=1):
    return [_msg(f"fan{start + i:04d}", "UCfan", f"hello {start + i}", T0 + timedelta(minutes=(start + i) * minutes))
            for i in range(count)]


class ChatTube(FakeYouTube):
    chats: dict = {}  # video_id -> list of actions, or an exception to raise
    # video_id -> watch page kind ("live_upcoming" if not listed; None: unreadable; "gone": deleted or
    # private), or (kind, ended time)
    streams: dict = {}
    reads: list = []
    looked: list = []

    def fetch_chat(self, video_id):
        ChatTube.reads.append(video_id)
        got = self.chats.get(video_id, ChatUnavailable("no live chat on /live_chat"))
        if isinstance(got, Exception):
            raise got
        return parse_chat({"actions": list(got)})

    def fetch_video_info(self, ref):
        ChatTube.looked.append(ref.video_id)
        kind = self.streams.get(ref.video_id, "live_upcoming")
        kind, ended = kind if isinstance(kind, tuple) else (kind, None)
        own = ref.video_id != OTHER
        readable = kind not in (None, "gone")
        return VideoInfo(ref.video_id, kind if readable else "video", f"title {ref.video_id}", "u", "t",
                         from_watch_page=readable, ended=ended, gone=kind == "gone",
                         channel_title="Mela Ch." if own else "Other Ch.", channel_id=OWNER if own else "UCother")


class Discord(FakeDiscordClient):
    posted: list = []

    def send(self, channel_id, payload, files=None):
        Discord.posted.append((channel_id, payload))
        return super().send(channel_id, payload)


@pytest.fixture(autouse=True)
def wired(fake_youtube, monkeypatch, tmp_path):  # noqa: F811
    ChatTube.chats, ChatTube.streams, ChatTube.reads, ChatTube.looked = {}, {}, [], []
    Discord.posted = []
    FakeDiscordClient.instances, FakeDiscordClient.history = [], {}
    monkeypatch.setattr(notifier, "YouTubeClient", ChatTube)
    monkeypatch.setattr(chat_cli, "YouTubeClient", lambda channel_id: ChatTube())
    monkeypatch.setattr(notifier, "DiscordClient", Discord)
    monkeypatch.setattr(chat_cli, "_client", lambda cfg: Discord("t"))
    store = lambda cfg, discord: FileStateStore(tmp_path / "state.json")  # noqa: E731
    monkeypatch.setattr(notifier, "make_store", store)
    monkeypatch.setattr(chat_cli, "_store", store)
    cfg = _cfg(tmp_path, discord_token="t", state_backend="discord", state_channel_id="999")
    notifier.run(cfg, role="primary")  # learns the channel
    Discord.posted = []
    return cfg


def _register(cfg, video_id=FREE, actions=None):
    if actions is not None:
        ChatTube.chats[video_id] = actions
    return chat_cli.cmd_add(cfg, f"https://www.youtube.com/watch?v={video_id}")


def _run(cfg):
    return notifier.run(cfg, role="primary")


def _kept(tmp_path, video_id=None):
    log = _state(tmp_path).get("chat_log") or {}
    return sorted((e for e in log.values() if video_id is None or e["video"] == video_id),
                  key=lambda e: e["at"])


def _entry(tmp_path, video_id=FREE):
    return _state(tmp_path)["chats"][video_id]


def _later(tmp_path, minutes, video_id=FREE):
    """Move a chat's time stamps back, as if `minutes` had passed."""
    state = _state(tmp_path)
    entry = state["chats"][video_id]
    for key in ("checked", "ok", "stream_checked", "failing_since", "gone_since", "at"):
        if entry.get(key):
            entry[key] = (datetime.fromisoformat(entry[key]) - timedelta(minutes=minutes)).isoformat()
    _write_state(tmp_path, state)


# ---------------------------------------------------------------------- parsing


def test_chat_text_keeps_emoji_and_full_links():
    runs = {"runs": [
        {"emoji": {"emojiId": "🗓", "shortcuts": [":spiral_calendar:"]}},
        {"text": "お知らせ"},
        {"emoji": {"emojiId": "UC/abc", "shortcuts": [":_noja:", ":noja:"], "isCustomEmoji": True}},
        {"text": " https://example.com/very/lo...",
         "navigationEndpoint": {"urlEndpoint": {"url": "https://www.youtube.com/redirect?q=https%3A%2F%2Fexample.com%2Fvery%2Flong"}}},
    ]}
    assert chat_text(runs) == "🗓お知らせ:_noja:https://example.com/very/long"
    assert chat_text({"simpleText": "plain"}) == "plain" and chat_text(None) == ""


def test_parse_chat_reads_items_kinds_and_the_pinned_message():
    note = _msg("own1", OWNER, "お知らせです", T0 + timedelta(minutes=5), author="@AchichiMela")
    page = parse_chat({"actions": [
        _welcome(T0 + timedelta(hours=9)),  # YouTube's own note, stamped "now": not an item
        note,
        _msg("fan1", "UCfan", "hi", T0),
        _msg("sc1", "UCfan", "応援", T0 + timedelta(minutes=1), renderer="liveChatPaidMessageRenderer",
             purchaseAmountText={"simpleText": "¥500"}),
        _msg("st1", "UCfan", [], T0 + timedelta(minutes=2), renderer="liveChatPaidStickerRenderer",
             purchaseAmountText={"simpleText": "¥200"},
             sticker={"accessibility": {"accessibilityData": {"label": "ハート"}}}),
        _msg("mb1", "UCfan", [], T0 + timedelta(minutes=3), renderer="liveChatMembershipItemRenderer",
             headerSubtext={"runs": [{"text": "安全地帯"}, {"text": " へようこそ！"}]}),
        _pin(note),
        _pin(_msg("raid", "UCraid", "raid!", T0), banner_type="LIVE_CHAT_BANNER_TYPE_CROSS_CHANNEL_REDIRECT"),
    ]})
    assert [(m.id, m.kind, m.text) for m in page.messages] == [
        ("fan1", "chat", "hi"), ("sc1", "superchat", "[¥500] 応援"), ("st1", "sticker", "[¥200] ハート"),
        ("mb1", "membership", "安全地帯 へようこそ！"), ("own1", "chat", "お知らせです")]
    assert [(m.id, m.author, m.pinned) for m in page.pinned] == [("own1", "@AchichiMela", True)]
    assert page.oldest == T0 and page.newest == T0 + timedelta(minutes=5) and page.items == 5


class _Resp:
    def __init__(self, status, text):
        self.status_code, self.text = status, text


@pytest.mark.parametrize("status,html,error,unavailable", [
    (200, 'var ytInitialData = {"contents": {"messageRenderer": {"text": {"runs": '
          '[{"text": "このライブ ストリームではチャットは無効です。"}]}}}};', "チャットは無効", True),
    (200, "<html>error page</html>", "ytInitialData not found", False),
    (500, "", "HTTP 500", False),
])
def test_fetch_chat_tells_a_chat_turned_off_from_a_failed_read(monkeypatch, status, html, error, unavailable):
    yt = YouTubeClient("UC")
    monkeypatch.setattr(yt._thumb_session(), "get", lambda url, **kw: _Resp(status, html))
    with pytest.raises(YouTubeError) as caught:
        yt.fetch_chat(FREE)
    assert error in str(caught.value) and isinstance(caught.value, ChatUnavailable) == unavailable


def test_fetch_chat_reads_the_popout_page_without_cookies(monkeypatch):
    yt = YouTubeClient("UC", cookie_text="# Netscape\n.youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\tx\n")
    seen = {}

    def get(url, params=None, timeout=None):
        seen.update(url=url, params=params, cookies=dict(yt._thumb_session().cookies))
        return _Resp(200, 'var ytInitialData = {"contents": {"liveChatRenderer": {"actions": []}}};')
    monkeypatch.setattr(yt._thumb_session(), "get", get)
    page = yt.fetch_chat(FREE)
    assert page.messages == [] and seen["url"].endswith("/live_chat")
    assert seen["params"]["v"] == FREE and seen["params"]["is_popout"] == "1"
    assert "SAPISID" not in seen["cookies"]


# ---------------------------------------------------------------------- registering


def test_registering_keeps_what_the_channel_wrote_there_and_sends_nothing(wired, tmp_path, capsys):
    note = _msg("own1", OWNER, "🗓予定変更のお知らせ", T0 + timedelta(minutes=30), author="@AchichiMela")
    assert _register(wired, actions=[*_fans(0, 3), note, _pin(note), _msg("mod1", "UCmod", "mod", T0)]) == 0
    out = capsys.readouterr().out
    assert "登録しました" in out and "予定変更のお知らせ" in out and "送り先「main」（チャンネル 1）に送ります" in out
    kept = _kept(tmp_path)
    assert [(e["id"], e["author"], e["kind"], bool(e["pinned"])) for e in kept] == [
        ("own1", "@AchichiMela", "chat", True)]
    entry = _entry(tmp_path)
    assert entry["own"] is True and entry["done"] is None and entry["ok"]
    assert entry["upto"] == (T0 + timedelta(minutes=30)).isoformat()
    assert Discord.posted == []


@pytest.mark.parametrize("kind,chat_state,message", [
    ("live_archive", None, "配信予定か配信中の枠ではない"),
    ("video", None, "配信予定か配信中の枠ではない"),
    ("live_upcoming", ChatUnavailable("no live chat on /live_chat (チャットは無効です)"), "チャットを読めません"),
    ("live_upcoming", YouTubeError("GET /live_chat -> HTTP 500"), "もう一度実行してください"),
    (None, None, "視聴ページを読めませんでした"),
])
def test_registering_refuses_what_has_no_readable_chat(wired, tmp_path, capsys, kind, chat_state, message):
    ChatTube.streams[FREE] = kind
    ChatTube.chats[FREE] = chat_state if chat_state is not None else []
    assert _register(wired) == 1
    assert message in capsys.readouterr().out
    assert FREE not in (_state(tmp_path).get("chats") or {})


# ---------------------------------------------------------------------- reading every run


def test_every_run_keeps_new_messages_of_the_channel_only_and_announces_each_once(wired, tmp_path, caplog):
    _register(wired, actions=_fans(0, 3))
    assert _kept(tmp_path) == []
    ChatTube.chats[FREE] = [*_fans(0, 3), _msg("own1", OWNER, "配信は 21 時から", T0 + timedelta(minutes=10)),
                            _msg("fan9", "UCfan", "了解", T0 + timedelta(minutes=11))]
    with caplog.at_level(logging.INFO, logger="achichi_notifier.chat"):
        assert _run(wired) == 0
    assert [e["text"] for e in _kept(tmp_path)] == ["配信は 21 時から"]
    assert any("kept chat" in r.message and "配信は 21 時から" in r.message for r in caplog.records)
    assert [(ch, p["embeds"][0]["description"]) for ch, p in Discord.posted] == [("1", "配信は 21 時から")]
    Discord.posted = []
    _run(wired)  # seen again: kept once, announced once
    assert len(_kept(tmp_path)) == 1 and Discord.posted == []


def test_a_message_pinned_later_gets_its_pin_time(wired, tmp_path):
    note = _msg("own1", OWNER, "あとで固定", T0)
    _register(wired, actions=[note])
    assert _kept(tmp_path)[0]["pinned"] is None
    ChatTube.chats[FREE] = [note, _pin(note)]
    _run(wired)
    kept = _kept(tmp_path)
    assert len(kept) == 1 and kept[0]["pinned"]


def test_what_others_pin_is_kept_only_in_this_channels_own_chats(wired, tmp_path):
    mod_note = _msg("mod1", "UCmod", "モデレーターのお知らせ", T0, author="@mod")
    _register(wired, FREE, [mod_note, _pin(mod_note)])
    _register(wired, OTHER, [mod_note, _pin(mod_note), _msg("own2", OWNER, "コラボ先での書き込み", T0)])
    assert [e["text"] for e in _kept(tmp_path, FREE)] == ["モデレーターのお知らせ"]
    assert [e["text"] for e in _kept(tmp_path, OTHER)] == ["コラボ先での書き込み"]
    assert _entry(tmp_path, OTHER)["own"] is False


def test_a_page_that_no_longer_reaches_the_last_item_seen_counts_as_a_possible_gap(wired, tmp_path, caplog):
    _register(wired, actions=_fans(0, 60))
    ChatTube.chats[FREE] = _fans(30, 60)  # overlaps what was seen: nothing missed
    _run(wired)
    assert not _entry(tmp_path).get("gaps")
    ChatTube.chats[FREE] = _fans(200, 60)  # starts after the newest item seen
    with caplog.at_level(logging.WARNING, logger="achichi_notifier.chat"):
        _run(wired)
    assert _entry(tmp_path)["gaps"] == 1 and _entry(tmp_path)["gap"]
    assert any("may have been missed" in r.message for r in caplog.records)
    assert _entry(tmp_path)["upto"] == (T0 + timedelta(minutes=259)).isoformat()


def test_a_chat_that_fails_is_retried_and_a_failure_never_stops_the_run(wired, tmp_path):
    _register(wired, actions=[])
    ChatTube.chats[FREE] = YouTubeError("GET /live_chat -> HTTP 429")
    FakeYouTube.videos = [VideoRef("new00000001", {"rss", "videos"}, title="new")]
    assert _run(wired) == 0
    assert any("new00000001" in str(p) for _, p in Discord.posted)  # the other notices still go out
    entry = _entry(tmp_path)
    assert entry["fails"] == 1 and "HTTP 429" in entry["problem"] and entry["done"] is None
    assert ChatTube.looked.count(FREE) == 2  # its watch page is looked at (once an hour at most)
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "復活", T0)]
    _run(wired)
    entry = _entry(tmp_path)
    assert entry["fails"] == 0 and entry["problem"] is None and _kept(tmp_path)[0]["text"] == "復活"


def test_an_ended_stream_stops_being_read_and_its_page_is_looked_at_once_an_hour(wired, tmp_path):
    _register(wired, actions=[_msg("own1", OWNER, "またね", T0)])
    ChatTube.chats[FREE] = ChatUnavailable("no live chat on /live_chat (チャットは無効です)")
    _run(wired)  # still upcoming per its page: kept on
    assert _entry(tmp_path)["done"] is None and ChatTube.looked.count(FREE) == 2
    _run(wired)  # looked at within the hour: not again
    assert ChatTube.looked.count(FREE) == 2
    ChatTube.streams[FREE] = "live_archive"
    _later(tmp_path, 61)
    _run(wired)
    assert _entry(tmp_path)["done"] == "ended" and ChatTube.looked.count(FREE) == 3
    reads = len(ChatTube.reads)
    _run(wired)
    assert len(ChatTube.reads) == reads  # no longer read
    assert [e["text"] for e in _kept(tmp_path)] == ["またね"]  # what was kept stays


def test_a_stream_that_ended_after_the_last_read_counts_as_a_possible_gap(wired, tmp_path):
    _register(wired, actions=[])
    _later(tmp_path, 10)  # last read 10 minutes ago
    ChatTube.chats[FREE] = ChatUnavailable("no live chat on /live_chat (チャットは無効です)")
    ChatTube.streams[FREE] = ("live_archive", datetime.now(timezone.utc) - timedelta(minutes=2))
    _run(wired)
    entry = _entry(tmp_path)
    assert entry["done"] == "ended" and entry["gaps"] == 1


def test_a_stream_read_after_its_end_is_no_gap(wired, tmp_path):
    _register(wired, actions=[])
    ChatTube.chats[FREE] = ChatUnavailable("no live chat on /live_chat (チャットは無効です)")
    ChatTube.streams[FREE] = ("live_archive", datetime.now(timezone.utc) - timedelta(hours=1))
    _run(wired)
    entry = _entry(tmp_path)
    assert entry["done"] == "ended" and not entry.get("gaps")


@pytest.mark.parametrize("error", [YouTubeError("ytInitialData not found on /live_chat"),
                                   ChatUnavailable("no live chat on /live_chat")])
def test_a_deleted_or_private_stream_stops_being_read_after_a_day(wired, tmp_path, error):
    _register(wired, actions=[_msg("own1", OWNER, "残る", T0)])
    ChatTube.chats[FREE], ChatTube.streams[FREE] = error, "gone"
    _run(wired)
    entry = _entry(tmp_path)
    assert entry["done"] is None and entry["gone_since"]
    _later(tmp_path, 23 * 60)
    _run(wired)
    assert _entry(tmp_path)["done"] is None  # not a whole day yet
    _later(tmp_path, 61)
    _run(wired)
    assert _entry(tmp_path)["done"] == "gone"
    assert _entry(tmp_path)["gaps"] == 1  # what came in after the last read is unread
    reads = len(ChatTube.reads)
    _run(wired)
    assert len(ChatTube.reads) == reads and [e["text"] for e in _kept(tmp_path)] == ["残る"]


def test_a_stream_back_from_private_starts_its_day_over(wired, tmp_path):
    _register(wired, actions=[])
    ChatTube.chats[FREE], ChatTube.streams[FREE] = YouTubeError("ytInitialData not found on /live_chat"), "gone"
    _run(wired)
    _later(tmp_path, 23 * 60)
    ChatTube.chats[FREE] = []  # readable again
    _run(wired)
    entry = _entry(tmp_path)
    assert entry["done"] is None and "gone_since" not in entry and "failing_since" not in entry


def test_a_chat_failing_for_an_hour_is_read_once_an_hour(wired, tmp_path):
    _register(wired, actions=[])
    ChatTube.chats[FREE] = YouTubeError("GET /live_chat -> HTTP 429")
    _run(wired)
    _later(tmp_path, 5)
    _run(wired)
    assert ChatTube.reads.count(FREE) == 3  # registration + two runs: still read every run
    _later(tmp_path, 60)  # failing for over an hour now
    _run(wired)
    assert ChatTube.reads.count(FREE) == 4
    _later(tmp_path, 5)
    _run(wired)
    assert ChatTube.reads.count(FREE) == 4  # read 5 minutes ago: not due
    _later(tmp_path, 55)
    _run(wired)
    assert ChatTube.reads.count(FREE) == 5


def test_one_odd_chat_page_never_skips_the_other_chats(wired, tmp_path, monkeypatch):
    _register(wired, "chat0000001", [])
    _register(wired, "chat0000002", [])
    original = ChatTube.fetch_chat

    def fetch(self, video_id):
        if video_id == "chat0000001":
            raise KeyError("odd page")
        return original(self, video_id)
    monkeypatch.setattr(ChatTube, "fetch_chat", fetch)
    ChatTube.chats["chat0000002"] = [_msg("own1", OWNER, "届く", T0)]
    assert _run(wired) == 0
    assert "KeyError" in _entry(tmp_path, "chat0000001")["problem"]
    assert [e["text"] for e in _kept(tmp_path)] == ["届く"]


def test_an_unreadable_watch_page_never_ends_a_chat(wired, tmp_path):
    _register(wired, actions=[])
    ChatTube.chats[FREE] = ChatUnavailable("no live chat on /live_chat")
    ChatTube.streams[FREE] = None
    _later(tmp_path, 61)
    _run(wired)
    assert _entry(tmp_path)["done"] is None


def test_the_least_recently_read_chats_go_first_and_at_most_five_per_run(wired, tmp_path):
    ids = [f"chat{i:07d}" for i in range(7)]
    for video_id in ids:
        _register(wired, video_id, [])
    ChatTube.reads = []
    _run(wired)
    assert ChatTube.reads == ids[:5]
    ChatTube.reads = []
    _run(wired)
    assert ChatTube.reads[:2] == ids[5:]


def test_reading_stops_when_the_time_is_up(wired, tmp_path, monkeypatch):
    for video_id in ("chat0000001", "chat0000002"):
        _register(wired, video_id, [])
    clock = iter([0.0, 0.0, chat.TIME_BUDGET + 1, chat.TIME_BUDGET + 1])
    monkeypatch.setattr(chat.time, "monotonic", lambda: next(clock, chat.TIME_BUDGET + 1))
    ChatTube.reads = []
    _run(wired)
    assert len(ChatTube.reads) == 1


def test_no_watch_page_is_looked_at_once_the_time_is_up(wired, tmp_path, monkeypatch):
    _register(wired, actions=[])
    ChatTube.chats[FREE] = YouTubeError("GET /live_chat failed: ReadTimeout")
    clock = iter([0.0, 0.0])  # the deadline is set, the chat is started, then the read takes too long
    monkeypatch.setattr(chat.time, "monotonic", lambda: next(clock, chat.TIME_BUDGET + 1))
    looked = ChatTube.looked.count(FREE)
    _run(wired)
    entry = _entry(tmp_path)
    assert ChatTube.looked.count(FREE) == looked and entry["fails"] == 1
    assert entry.get("stream_checked") is None  # so the next run looks at it


def test_an_unexpected_error_in_the_chat_check_never_stops_the_run(wired, tmp_path, monkeypatch):
    _register(wired, actions=[])

    def boom(self, state):
        raise RuntimeError("bug")
    monkeypatch.setattr(chat.ChatWatch, "run", boom)
    FakeYouTube.videos = [VideoRef("new00000001", {"rss", "videos"}, title="new")]
    assert _run(wired) == 0
    assert any("new00000001" in str(p) for _, p in Discord.posted)


def test_chats_are_read_also_while_the_bot_is_stopped(wired, tmp_path, monkeypatch):
    _register(wired, actions=[])
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: "stop marker")
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "停止中の書き込み", T0)]
    _run(wired)
    assert [e["text"] for e in _kept(tmp_path)] == ["停止中の書き込み"] and Discord.posted == []


def test_no_chat_registered_means_no_chat_page_is_read(wired):
    _run(wired)
    assert ChatTube.reads == []


# ---------------------------------------------------------------------- announcing

CHAT_CH, FRIEND_CH, MAIN_CH, OLDER_CH = "777", "500", "1", "600"


def _chat_dest(tmp_path, kinds=("chat",), channel=CHAT_CH):
    """chatdest takes only chat, friend the default kinds, older the kinds saved before chat was
    one of them."""
    state = _state(tmp_path)
    state.setdefault("destinations", {})["chatdest"] = {
        "channels": {"default": channel}, "kinds": list(kinds), "enabled": True}
    state["destinations"]["friend"] = {"channels": {"default": FRIEND_CH},
                                       "kinds": list(dests.DEFAULT_KINDS), "enabled": True}
    state["destinations"]["older"] = {"channels": {"default": OLDER_CH},
                                      "kinds": ["video", "short", "live", "post", "member_post"], "enabled": True}
    _write_state(tmp_path, state)


def _chat_posts(channel=CHAT_CH):
    """The chat notices posted (to `channel`; None: to any channel)."""
    return [(ch, p) for ch, p in Discord.posted
            if "チャット欄" in p.get("content", "") and channel in (None, ch)]


def test_only_what_a_run_keeps_is_sent_and_to_every_destination_that_takes_chat(wired, tmp_path):
    old = _msg("own0", OWNER, "登録前のお知らせ", T0, author="@AchichiMela")
    _register(wired, actions=[old, _pin(old)])
    _chat_dest(tmp_path)
    new = _msg("own1", OWNER, "21 時から @everyone 配信します", T0 + timedelta(minutes=10), author="@AchichiMela")
    ChatTube.chats[FREE] = [old, _pin(old), new, _msg("fan9", "UCfan", "了解", T0 + timedelta(minutes=11))]
    assert _run(wired) == 0
    assert sorted(ch for ch, _ in _chat_posts(None)) == sorted([MAIN_CH, CHAT_CH, FRIEND_CH])  # not older
    posts = _chat_posts()
    assert len(posts) == 1
    payload = posts[0][1]
    embed = payload["embeds"][0]
    assert payload["content"] == "💬 チャット欄に書き込みがありました"
    assert payload["allowed_mentions"] == {"parse": []} and "@everyone" not in payload["content"]
    assert embed["description"] == "21 時から @everyone 配信します" and embed["author"]["name"] == "@AchichiMela"
    assert embed["title"] == f"title {FREE}" and embed["url"].startswith(f"https://www.youtube.com/watch?v={FREE}&chat=")
    assert embed["timestamp"] == (T0 + timedelta(minutes=10)).isoformat()
    assert embed["footer"]["text"] == "YouTube・チャット欄"
    log = _state(tmp_path)["chat_log"]
    assert log[f"{FREE}/own1"]["notice"] not in (None, chat.DUE) and "notice" not in log[f"{FREE}/own0"]
    Discord.posted = []
    _run(wired)  # announced once
    assert _chat_posts(None) == []


def test_a_new_pinned_message_is_announced_once_as_pinned(wired, tmp_path):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    note = _msg("own1", OWNER, "🗓予定変更のお知らせ", T0)
    ChatTube.chats[FREE] = [note, _pin(note)]
    _run(wired)
    posts = _chat_posts()
    assert len(posts) == 1 and posts[0][1]["content"] == "📌 チャット欄のメッセージが固定されました"
    assert posts[0][1]["embeds"][0]["footer"]["text"] == "YouTube・チャット欄・固定"
    assert _state(tmp_path)["chat_log"][f"{FREE}/own1"]["notice"] != chat.DUE


def test_two_messages_of_one_chat_both_get_through_the_duplicate_check(wired, tmp_path):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "一つめ", T0), _msg("own2", OWNER, "二つめ", T0 + timedelta(minutes=1))]
    _run(wired)
    posts = _chat_posts()
    assert [p["embeds"][0]["description"] for _, p in posts] == ["一つめ", "二つめ"]
    assert posts[0][1]["embeds"][0]["url"] != posts[1][1]["embeds"][0]["url"]


def test_a_message_already_in_the_channel_is_not_sent_again(wired, tmp_path, monkeypatch):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "一つめ", T0)]
    monkeypatch.setattr(Discord, "recent_urls",
                        lambda self, channel_id, limit=50: {chat.chat_url(FREE, "own1")})
    _run(wired)
    assert _chat_posts(None) == []
    assert _state(tmp_path)["chat_log"][f"{FREE}/own1"]["notice"] != chat.DUE


def test_a_message_already_in_one_channel_still_goes_to_the_others(wired, tmp_path, monkeypatch):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "一つめ", T0)]
    url = chat.chat_url(FREE, "own1")
    monkeypatch.setattr(Discord, "recent_urls",
                        lambda self, channel_id, limit=50: {url} if channel_id == CHAT_CH else set())
    _run(wired)
    assert sorted(ch for ch, _ in _chat_posts(None)) == [MAIN_CH, FRIEND_CH]
    Discord.posted = []
    _run(wired)
    assert _chat_posts(None) == []


def test_a_message_that_reached_no_destination_is_sent_by_the_next_run(wired, tmp_path, monkeypatch, capsys):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "届くまで", T0)]
    send = Discord.send

    def failing(self, channel_id, payload, files=None):
        if "チャット欄" in payload.get("content", ""):
            raise DiscordError("HTTP 503", 503)
        return send(self, channel_id, payload, files)
    monkeypatch.setattr(Discord, "send", failing)
    assert _run(wired) == 1
    assert _state(tmp_path)["chat_log"][f"{FREE}/own1"]["notice"] == chat.DUE
    chat_cli.cmd_log(wired)
    assert "送信待ち" in capsys.readouterr().out
    monkeypatch.setattr(Discord, "send", send)
    assert _run(wired) == 0
    assert sorted((ch, p["embeds"][0]["description"]) for ch, p in _chat_posts(None)) == [
        (MAIN_CH, "届くまで"), (FRIEND_CH, "届くまで"), (CHAT_CH, "届くまで")]


def test_a_message_waiting_longer_than_the_age_limit_is_given_up(wired, tmp_path):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    state = _state(tmp_path)
    at = (datetime.now(timezone.utc) - timedelta(hours=73)).isoformat()
    state["chat_log"] = {f"{FREE}/own1": {"video": FREE, "id": "own1", "kind": "chat", "author": "@a",
                                           "author_id": OWNER, "text": "古い", "at": at, "seen": at,
                                           "pinned": None, "notice": chat.DUE}}
    _write_state(tmp_path, state)
    ChatTube.chats[FREE] = []
    _run(wired)
    entry = _state(tmp_path)["chat_log"][f"{FREE}/own1"]
    assert _chat_posts(None) == [] and entry["notice"] != chat.DUE and entry["unsent"] == "too_old"


def test_at_most_so_many_chat_notices_per_run_the_rest_next_run(wired, tmp_path, monkeypatch):
    monkeypatch.setattr(chat, "CHAT_NOTICES_PER_RUN", 2)
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    ChatTube.chats[FREE] = [_msg(f"own{i}", OWNER, f"m{i}", T0 + timedelta(minutes=i)) for i in range(3)]
    _run(wired)
    assert [p["embeds"][0]["description"] for _, p in _chat_posts()] == ["m0", "m1"]
    Discord.posted = []
    _run(wired)
    assert [p["embeds"][0]["description"] for _, p in _chat_posts()] == ["m2"]


def test_while_stopped_a_chat_notice_is_held_back_and_never_sent_later(wired, tmp_path, monkeypatch):
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: "stop marker")
    ChatTube.chats[FREE] = [_msg("own1", OWNER, "停止中", T0)]
    _run(wired)
    assert _chat_posts(None) == []
    state = _state(tmp_path)
    assert state["chat_log"][f"{FREE}/own1"]["notice"] != chat.DUE
    assert [m["kind"] for m in state["muted"].values()] == ["chat"]
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: None)
    _run(wired)
    assert _chat_posts(None) == []


def test_a_super_chat_notice_says_so_and_an_empty_text_still_makes_a_valid_embed():
    from achichi_notifier import render
    payload = render.chat_payload({"kind": "superchat", "text": "", "author": "@a", "author_id": "UCx"},
                                  "https://www.youtube.com/watch?v=v&chat=1", None, None, "UC")
    embed = payload["embeds"][0]
    assert embed["footer"]["text"] == "YouTube・チャット欄・スーパーチャット" and embed["description"]
    assert embed["title"] == "ライブ配信" and "timestamp" not in embed and "icon_url" not in embed["author"]


def test_while_stopped_also_what_is_over_the_per_run_limit_is_held_back(wired, tmp_path, monkeypatch):
    monkeypatch.setattr(chat, "CHAT_NOTICES_PER_RUN", 2)
    _register(wired, actions=[])
    _chat_dest(tmp_path)
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: "stop marker")
    ChatTube.chats[FREE] = [_msg(f"own{i}", OWNER, f"m{i}", T0 + timedelta(minutes=i)) for i in range(3)]
    _run(wired)
    state = _state(tmp_path)
    assert all(e["notice"] != chat.DUE for e in state["chat_log"].values())
    assert sorted(m["kind"] for m in state["muted"].values()) == ["chat"] * 3
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: None)
    _run(wired)
    assert _chat_posts(None) == []


def test_chat_goes_to_main_and_by_default_to_every_destination(wired):
    main = dests.main_destination(wired)
    assert main.wants("chat") and main.wants("chat_pinned") and main.wants("collab_live") and main.wants("thumb_live")
    assert main.channel_for("chat") == wired.channel_ids["live"] and main.mention_for("chat") is None
    assert "chat" in dests.DEFAULT_KINDS and "chat" in dests.KIND_CHOICES
    assert dests.Destination.from_dict("x", {"channels": {"default": "5"}}).wants("chat_pinned")
    assert not dests.Destination.from_dict("x", {"channels": {"default": "5"}, "kinds": ["video"]}).wants("chat")


def test_registering_says_where_new_messages_go(wired, tmp_path, capsys):
    _chat_dest(tmp_path)
    _register(wired, actions=[_msg("own1", OWNER, "いまある", T0)])
    out = capsys.readouterr().out
    assert "送り先「main」（チャンネル 1）、「chatdest」（チャンネル 777）、「friend」（チャンネル 500）に送ります" in out
    assert "older" not in out and Discord.posted == []


# ---------------------------------------------------------------------- the other commands


def test_remove_stops_reading_and_registering_again_starts_over(wired, tmp_path, capsys):
    _register(wired, actions=[_msg("own1", OWNER, "残る", T0)])
    assert chat_cli.cmd_remove(wired, FREE) == 0
    assert _entry(tmp_path)["done"] == "removed"
    ChatTube.reads = []
    _run(wired)
    assert ChatTube.reads == []
    assert [e["text"] for e in _kept(tmp_path)] == ["残る"]
    assert chat_cli.cmd_remove(wired, FREE) == 0 and "すでに読んでいません" in capsys.readouterr().out
    assert chat_cli.cmd_remove(wired, "zzzzzzzzzzz") == 1
    _register(wired)
    assert _entry(tmp_path)["done"] is None


def test_registering_again_lists_only_what_the_chat_shows_now(wired, tmp_path, capsys):
    _register(wired, actions=[_msg("own1", OWNER, "先月の書き込み", T0)])
    chat_cli.cmd_remove(wired, FREE)
    capsys.readouterr()
    _register(wired, actions=[_msg("own2", OWNER, "いまの書き込み", T0 + timedelta(days=30))])
    out = capsys.readouterr().out
    assert "見える 1 件" in out and "いまの書き込み" in out and "先月の書き込み" not in out


def test_registering_a_deleted_or_private_stream_is_refused(wired, tmp_path, capsys):
    ChatTube.streams[FREE] = "gone"
    assert _register(wired) == 1
    assert "削除されたか非公開" in capsys.readouterr().out


@pytest.mark.parametrize("status,gone", [
    ({"status": "ERROR", "reason": "この動画は再生できません"}, True),
    ({"status": "LOGIN_REQUIRED", "reason": "この動画は非公開です"}, True),
    ({"status": "LOGIN_REQUIRED", "reason": "Private video"}, True),
    ({"status": "LOGIN_REQUIRED", "reason": "Sign in to confirm you're not a bot"}, False),
    ({"status": "UNPLAYABLE", "reason": "この動画はメンバー限定です"}, False),
    ({"status": "LIVE_STREAM_OFFLINE"}, False),
])
def test_a_watch_page_tells_a_deleted_or_private_video(status, gone):
    from achichi_notifier.youtube import classify_video
    assert classify_video({"playabilityStatus": status}, VideoRef(FREE)).gone is gone


def test_list_shows_each_chat_with_its_problems(wired, tmp_path, capsys):
    _register(wired, actions=[_msg("own1", OWNER, "a", T0)])
    ChatTube.chats[FREE] = YouTubeError("GET /live_chat -> HTTP 429")
    _run(wired)
    capsys.readouterr()
    assert chat_cli.cmd_list(wired) == 0
    out = capsys.readouterr().out
    assert FREE in out and "読み取り中" in out and "記録: 1 件" in out and "HTTP 429" in out


def test_log_lists_the_kept_messages_oldest_first(wired, tmp_path, capsys):
    _register(wired, FREE, [_msg("own2", OWNER, "二つめ", T0 + timedelta(minutes=2)),
                            _msg("own1", OWNER, "一つめ", T0)])
    _register(wired, OTHER, [_msg("own3", OWNER, "コラボ先", T0 + timedelta(minutes=1))])
    capsys.readouterr()
    assert chat_cli.cmd_log(wired) == 0
    out = capsys.readouterr().out
    assert out.index("一つめ") < out.index("コラボ先") < out.index("二つめ")
    chat_cli.cmd_log(wired, limit=1)
    out = capsys.readouterr().out
    assert "二つめ" in out and "一つめ" not in out and "新しい 1 件" in out
    chat_cli.cmd_log(wired, target=OTHER)
    out = capsys.readouterr().out
    assert "コラボ先" in out and "一つめ" not in out


# ---------------------------------------------------------------------- shared state


def _chat_state(**chats):
    return State(chats=chats)


def test_merge_keeps_the_newer_registration_and_the_newest_stamps():
    old = {"reg": "2026-11-27T09:00:00+00:00", "done": None, "ok": "2026-11-27T10:00:00+00:00",
           "upto": "2026-11-27T09:59:00+00:00", "checked": "2026-11-27T10:00:00+00:00"}
    removed = {**old, "reg": "2026-11-27T09:30:00+00:00", "done": "removed", "ok": "2026-11-27T09:00:00+00:00"}
    mine = _chat_state(c=dict(old))
    mine.merge_from(_chat_state(c=dict(removed)))
    assert mine.chats["c"]["done"] == "removed" and mine.chats["c"]["ok"] == old["ok"]
    theirs = _chat_state(c=dict(removed))
    theirs.merge_from(_chat_state(c=dict(old)))
    assert theirs.chats["c"]["done"] == "removed"
    ended = {**old, "done": "ended"}  # the bot settling the same registration wins over a running copy
    running = _chat_state(c=dict(old))
    running.merge_from(_chat_state(c=ended))
    assert running.chats["c"]["done"] == "ended"


def test_merge_unions_the_kept_messages_with_the_first_times():
    a = State(chat_log={"c/1": {"seen": "2026-11-27T10:00:00+00:00", "pinned": None, "text": "x"}})
    b = State(chat_log={"c/1": {"seen": "2026-11-27T09:00:00+00:00", "pinned": "2026-11-27T11:00:00+00:00",
                                "text": "x"}, "c/2": {"seen": "2026-11-27T09:00:00+00:00"}})
    a.merge_from(b)
    assert set(a.chat_log) == {"c/1", "c/2"}
    assert a.chat_log["c/1"]["seen"] == "2026-11-27T09:00:00+00:00"
    assert a.chat_log["c/1"]["pinned"] == "2026-11-27T11:00:00+00:00"


@pytest.mark.parametrize("a,b,merged", [
    (None, "due", "due"),  # kept by a run (to send) and by `chat <url>` (not to send): sent
    ("due", "2026-11-27T10:00:00+00:00", "2026-11-27T10:00:00+00:00"),  # announced: never again
    ("2026-11-27T11:00:00+00:00", "2026-11-27T10:00:00+00:00", "2026-11-27T10:00:00+00:00"),
    (None, None, None),
])
def test_merge_never_sends_a_kept_message_twice(a, b, merged):
    for x, y in ((a, b), (b, a)):
        mine = State(chat_log={"c/1": {"seen": "s", **({"notice": x} if x else {})}})
        mine.merge_from(State(chat_log={"c/1": {"seen": "s", **({"notice": y} if y else {})}}))
        assert mine.chat_log["c/1"].get("notice") == merged


def test_prune_caps_the_kept_messages_and_forgets_chats_settled_long_ago():
    now = datetime.now(timezone.utc)
    state = State(
        chat_log={f"c/{i}": {"at": (now - timedelta(minutes=i)).isoformat()} for i in range(CHAT_LOG_MAX_ENTRIES + 5)},
        chats={"gone": {"done": "removed", "at": (now - timedelta(days=31)).isoformat()},
               "recent": {"done": "ended", "at": (now - timedelta(days=1)).isoformat()},
               "running": {"done": None, "at": (now - timedelta(days=400)).isoformat()}},
    )
    state.prune()
    assert len(state.chat_log) == CHAT_LOG_MAX_ENTRIES and "c/0" in state.chat_log
    assert f"c/{CHAT_LOG_MAX_ENTRIES + 4}" not in state.chat_log
    assert set(state.chats) == {"recent", "running"}


def test_prune_keeps_a_message_a_chat_still_shows_pinned_however_old():
    now = datetime.now(timezone.utc)
    log = {f"c/{i}": {"at": (now - timedelta(minutes=i)).isoformat()} for i in range(CHAT_LOG_MAX_ENTRIES)}
    log["c/rules"] = {"at": (now - timedelta(days=40)).isoformat(), "pinned": now.isoformat()}
    log["d/rules"] = {"at": (now - timedelta(days=41)).isoformat()}  # its chat is no longer read
    state = State(chat_log=log, chats={"c": {"done": None, "pinned_now": ["rules"]},
                                       "d": {"done": "ended", "at": now.isoformat(), "pinned_now": ["rules"]}})
    state.prune()
    assert len(state.chat_log) == CHAT_LOG_MAX_ENTRIES
    assert "c/rules" in state.chat_log and "d/rules" not in state.chat_log


def test_state_round_trips_the_chat_keys():
    state = State(chats={"c": {"done": None}}, chat_log={"c/1": {"text": "x"}})
    again = State.from_dict(state.to_dict())
    assert again.chats == state.chats and again.chat_log == state.chat_log and not again.extra

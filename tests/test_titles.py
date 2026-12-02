"""A changed title of this channel's stream, video or short is announced (old and new), once."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from achichi_notifier import control, notifier, titles
from achichi_notifier import destinations as dests
from achichi_notifier.discord_api import DiscordError
from achichi_notifier.state import FileStateStore, State
from achichi_notifier.youtube import VideoRef, parse_video_items

from test_notifier import FakeDiscordClient, FakeYouTube, _cfg, _state, _write_state, fake_youtube  # noqa: F401

HEADLINE = "✏️ タイトルが変更されました"


class TitleTube(FakeYouTube):
    only_all: list = []  # refs only the full (daily) listing shows
    listed: dict = {}  # video_id -> the title the channel tabs list (default: the ref's title)
    watch: dict = {}  # video_id -> the title on its watch page (default: the listed one)
    looks: list = []  # watch pages read for a title

    def _listed(self, ref):
        return replace(ref, sources=set(ref.sources), listed_title=self.listed.get(ref.video_id, ref.title))

    def fetch_tab(self, tab):
        refs, meta = super().fetch_tab(tab)
        return [self._listed(r) for r in refs], meta

    def fetch_tab_all(self, tab):
        return [self._listed(r) for r in super().fetch_tab_all(tab) + [r for r in self.only_all if tab in r.sources]]

    def fetch_video_info(self, ref):
        base = next((r for r in self.videos + self.only_all if r.video_id == ref.video_id), ref)
        if ref.title is None:  # a look by titles.py (check_videos passes the listed ref)
            TitleTube.looks.append(ref.video_id)
        title = self.watch.get(ref.video_id, self.listed.get(ref.video_id, base.title))
        return super().fetch_video_info(replace(base, title=title))


class Discord(FakeDiscordClient):
    posted: list = []  # (channel, payload)
    fail: dict = {}  # channel -> HTTP status

    def send(self, channel_id, payload, files=None):
        if channel_id in Discord.fail:
            raise DiscordError(f"POST /channels/{channel_id}/messages -> HTTP {Discord.fail[channel_id]}",
                               status=Discord.fail[channel_id])
        Discord.posted.append((channel_id, payload))
        return super().send(channel_id, payload)

    def recent_notices(self, channel_id, limit=50):
        return [(e["url"], p.get("content") or "") for c, p in reversed(Discord.posted) if c == channel_id
                for e in p.get("embeds") or [] if e.get("url")][:limit]


def _ref(video_id, tab, hint=None, title=None):
    return VideoRef(video_id, {tab}, is_short=tab == "shorts", title=title or f"title {video_id}",
                    live_hint=hint)


@pytest.fixture(autouse=True)
def wired(fake_youtube, monkeypatch, tmp_path):  # noqa: F811
    TitleTube.listed, TitleTube.watch, TitleTube.looks, TitleTube.only_all = {}, {}, [], []
    Discord.posted, Discord.fail = [], {}
    FakeDiscordClient.instances, FakeDiscordClient.history = [], {}
    monkeypatch.setattr(notifier, "YouTubeClient", TitleTube)
    monkeypatch.setattr(notifier, "DiscordClient", Discord)
    monkeypatch.setattr(notifier, "make_store", lambda cfg, discord: FileStateStore(tmp_path / "state.json"))
    FakeYouTube.videos = [_ref("arch0000001", "streams"), _ref("vid00000001", "videos"),
                          _ref("short000001", "shorts")]
    cfg = _cfg(tmp_path, discord_token="t", state_backend="discord", state_channel_id="999",
               thumb_dir=tmp_path / "thumbs")
    notifier.run(cfg, role="primary")  # learns the channel: titles are tracked from now on
    return cfg


def _run(cfg):
    return notifier.run(cfg, role="primary")


def _notices(channel="1"):
    return [p for c, p in Discord.posted if c == channel and p["content"] == HEADLINE]


def _admin():
    return [p["content"] for c, p in Discord.posted if c == "999"]


def _later(tmp_path, minutes):
    """Move the title time stamps back, as if `minutes` had passed."""
    state = _state(tmp_path)
    for entry in state["titles"].values():
        for key in ("found", "looked", "at"):
            if entry.get(key):
                entry[key] = (datetime.fromisoformat(entry[key]) - timedelta(minutes=minutes)).isoformat()
    _write_state(tmp_path, state)


def test_tracking_starts_quietly_with_the_listed_titles(wired, tmp_path):
    names = {k: e["name"] for k, e in _state(tmp_path)["titles"].items()}
    assert names == {"arch0000001": "title arch0000001", "vid00000001": "title vid00000001",
                     "short000001": "title short000001"}
    assert _notices() == [] and TitleTube.looks == []


def test_a_changed_title_is_announced_once_with_the_old_and_the_new_one(wired, tmp_path):
    TitleTube.listed["arch0000001"] = "【歌枠】新しいタイトル"
    _run(wired)
    [payload] = _notices()
    embed = payload["embeds"][0]
    assert embed["title"] == "【歌枠】新しいタイトル"
    assert embed["description"] == "**変更前**\ntitle arch0000001\n**変更後**\n【歌枠】新しいタイトル"
    assert embed["url"].startswith("https://www.youtube.com/watch?v=arch0000001#title-")
    assert embed["footer"]["text"] == "YouTube・タイトル変更・配信"
    assert embed["thumbnail"]["url"].startswith("https://i.ytimg.com/vi/arch0000001/mqdefault.jpg?v=")
    assert payload["allowed_mentions"] == {"parse": []}
    assert TitleTube.looks == ["arch0000001"]  # confirmed on its watch page first
    _run(wired)
    assert len(_notices()) == 1
    entry = _state(tmp_path)["titles"]["arch0000001"]
    assert entry["name"] == "【歌枠】新しいタイトル" and not entry.get("rename")
    TitleTube.listed["arch0000001"] = "【歌枠】もう一度変えた"
    _run(wired)  # a second change: its own link, so not taken as posted already
    assert [p["embeds"][0]["description"].split("\n")[1] for p in _notices()] == [
        "title arch0000001", "【歌枠】新しいタイトル"]


def test_shorts_and_videos_link_to_their_page_and_say_what_they_are(wired, tmp_path):
    TitleTube.listed.update({"short000001": "ショートの新しい題", "vid00000001": "動画の新しい題"})
    _run(wired)
    by_title = {p["embeds"][0]["title"]: p["embeds"][0] for p in _notices()}
    assert by_title["ショートの新しい題"]["url"].startswith("https://www.youtube.com/shorts/short000001#title-")
    assert by_title["ショートの新しい題"]["footer"]["text"].endswith("・ショート")
    assert by_title["動画の新しい題"]["footer"]["text"].endswith("・動画")


def test_a_listing_that_lags_behind_the_watch_page_is_never_announced(wired, tmp_path):
    TitleTube.listed["arch0000001"] = "古いキャッシュの題"
    TitleTube.watch["arch0000001"] = "title arch0000001"  # the watch page: unchanged
    _run(wired)
    assert _notices() == [] and TitleTube.looks == ["arch0000001"]
    _later(tmp_path, 31)  # past RELOOK: only the remembered listing keeps the page unread
    _run(wired)  # the listing still writes it so: no look again, no notice
    assert _notices() == [] and TitleTube.looks == ["arch0000001"]
    TitleTube.listed["arch0000001"] = "本当に変わった題"
    TitleTube.watch["arch0000001"] = "本当に変わった題"
    _run(wired)
    assert [p["embeds"][0]["title"] for p in _notices()] == ["本当に変わった題"]


def test_a_listing_still_showing_the_old_title_after_a_notice_is_no_change_back(wired, tmp_path):
    TitleTube.listed["arch0000001"] = "新しい題"
    _run(wired)
    TitleTube.listed["arch0000001"] = "title arch0000001"  # a lagging copy of the tab
    TitleTube.watch["arch0000001"] = "新しい題"
    _run(wired)
    assert len(_notices()) == 1


def test_an_unchanged_watch_page_is_looked_at_again_only_after_half_an_hour(wired, tmp_path):
    TitleTube.listed["arch0000001"] = "新しい題"
    TitleTube.watch["arch0000001"] = None  # unreadable for now
    monkey = TitleTube.fetch_video_info

    def unreadable(self, ref):
        if ref.title is None and ref.video_id == "arch0000001" and TitleTube.watch.get("arch0000001") is None:
            TitleTube.looks.append(ref.video_id)
            raise notifier.YouTubeError("GET /watch -> HTTP 500")
        return monkey(self, ref)
    TitleTube.fetch_video_info = unreadable
    try:
        _run(wired)
        _run(wired)
        assert TitleTube.looks == ["arch0000001"] and _notices() == []
        _later(tmp_path, 30)
        TitleTube.watch["arch0000001"] = "新しい題"
        _run(wired)
        assert [p["embeds"][0]["title"] for p in _notices()] == ["新しい題"]
    finally:
        TitleTube.fetch_video_info = monkey


def test_at_most_three_watch_pages_per_run_the_rest_next_run(wired, tmp_path):
    FakeYouTube.videos += [_ref(f"more{i:07d}", "videos") for i in range(2)]
    _run(wired)  # the new ones start being tracked
    for video_id in ("arch0000001", "vid00000001", "short000001", "more0000000"):
        TitleTube.listed[video_id] = f"new {video_id}"
    TitleTube.looks = []
    _run(wired)
    assert len(TitleTube.looks) == titles.LOOKS_PER_RUN == 3 and len(_notices()) == 3
    _run(wired)
    assert len(_notices()) == 4


def test_title_notices_go_to_every_destination_taking_them(wired, tmp_path):
    state = _state(tmp_path)
    state["destinations"] = {
        "friend": {"channels": {"default": "500"}, "kinds": list(dests.DEFAULT_KINDS), "enabled": True},
        "fans": {"channels": {"default": "600"}, "kinds": ["title"], "enabled": True},
        "older": {"channels": {"default": "700"}, "kinds": ["video", "short", "live", "post", "member_post"], "enabled": True}}
    _write_state(tmp_path, state)
    TitleTube.listed["vid00000001"] = "新しい題"
    _run(wired)
    assert [len(_notices(c)) for c in ("1", "500", "600", "700")] == [1, 1, 1, 0]
    assert "title" in dests.DEFAULT_KINDS and "title" not in dests.OPT_IN_KINDS


def test_new_videos_start_quietly_and_rss_titles_are_not_used(wired, tmp_path):
    FakeYouTube.videos += [_ref("new00000001", "videos"),
                           VideoRef("rss00000001", {"rss"}, title="RSS だけの題")]
    _run(wired)
    assert _notices() == []
    assert _state(tmp_path)["titles"]["new00000001"]["name"] == "title new00000001"
    assert "rss00000001" not in _state(tmp_path)["titles"]


def test_excluded_streams_get_no_title_notice(wired, tmp_path):
    FakeYouTube.videos.append(_ref("free0000001", "streams", "upcoming", title="【フリーチャット】お知らせ"))
    _run(wired)
    TitleTube.listed["free0000001"] = "【フリーチャット】お知らせ随時追加"
    _run(wired)
    assert _notices() == []
    assert _state(tmp_path)["titles"]["free0000001"]["name"] == "【フリーチャット】お知らせ随時追加"


def test_a_burst_of_title_changes_is_taken_over_without_notices_and_reported(wired, tmp_path):
    FakeYouTube.videos += [_ref(f"many{i:07d}", "videos") for i in range(4)]
    _run(wired)
    for ref in FakeYouTube.videos:
        TitleTube.listed[ref.video_id] = f"renamed {ref.video_id}"
    for _ in range(3):  # confirmed 3 at a time: no notice while it may still be a burst
        _run(wired)
        assert _notices() == []
    assert any("タイトル" in text and "通知しませんでした" in text for text in _admin())
    assert all(e["name"].startswith("renamed ") and not e.get("rename")
               for e in _state(tmp_path)["titles"].values())


def test_a_few_changes_confirmed_over_two_runs_are_all_announced(wired, tmp_path):
    FakeYouTube.videos.append(_ref("more0000001", "videos"))
    _run(wired)
    for video_id in ("arch0000001", "vid00000001", "short000001", "more0000001"):
        TitleTube.listed[video_id] = f"new {video_id}"
    _run(wired)  # 3 confirmed, 1 to go: 4 < 5 cannot be a burst, so no need to wait
    assert len(_notices()) == 3
    _run(wired)
    assert len(_notices()) == 4


def test_going_back_to_an_earlier_title_is_announced_each_time(wired, tmp_path):
    for title in ("B の題", "title vid00000001", "B の題"):
        TitleTube.listed["vid00000001"] = title
        _run(wired)
    assert [p["embeds"][0]["title"] for p in _notices()] == ["B の題", "title vid00000001", "B の題"]
    assert len({p["embeds"][0]["url"] for p in _notices()}) == 3


def test_a_watch_page_behind_the_listing_is_looked_at_again_later(wired, tmp_path):
    TitleTube.listed["vid00000001"] = "新しい題"
    TitleTube.watch["vid00000001"] = "title vid00000001"  # not caught up yet
    _run(wired)
    TitleTube.watch["vid00000001"] = "新しい題"
    _later(tmp_path, 60)
    _run(wired)
    assert _notices() == []  # the listing is trusted to write it its own way for a while
    _later(tmp_path, 3 * 60)
    _run(wired)
    assert [p["embeds"][0]["title"] for p in _notices()] == ["新しい題"]


def test_going_back_after_a_lagging_listing_was_seen_is_announced(wired, tmp_path):
    TitleTube.listed["vid00000001"] = "B の題"
    _run(wired)
    TitleTube.listed["vid00000001"] = "title vid00000001"  # a lagging copy of the tab, once
    TitleTube.watch["vid00000001"] = "B の題"
    _run(wired)
    TitleTube.watch.pop("vid00000001")  # now the channel really goes back to it
    _later(tmp_path, 3 * 60)
    _run(wired)
    assert [p["embeds"][0]["title"] for p in _notices()] == ["B の題", "title vid00000001"]


def test_a_new_slot_starts_from_the_title_its_notice_shows(wired, tmp_path):
    FakeYouTube.videos.append(_ref("slot0000001", "streams", "upcoming", title="【歌枠】タイポ"))
    TitleTube.watch["slot0000001"] = "【歌枠】修正済み"  # the tab still lists the old one
    _run(wired)
    announced = [p for c, p in Discord.posted if c == "1" and p["content"] != HEADLINE
                 and "slot0000001" in (p["embeds"][0].get("url") or "")]
    assert announced and announced[0]["embeds"][0]["title"] == "【歌枠】修正済み"
    TitleTube.listed["slot0000001"] = "【歌枠】修正済み"  # the tab catches up
    _run(wired)
    assert _notices() == []


def test_an_older_video_from_the_daily_listing_keeps_being_confirmed_in_the_next_runs(wired, tmp_path):
    older = [_ref(f"old{i:08d}", "videos") for i in range(4)]
    TitleTube.only_all = older
    state = _state(tmp_path)
    state["thumbs_listed"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    _write_state(tmp_path, state)
    _run(wired)  # the daily full listing: tracking starts for the older ones
    for ref in older:
        TitleTube.listed[ref.video_id] = f"new {ref.video_id}"
    state = _state(tmp_path)
    state["thumbs_listed"] = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    _write_state(tmp_path, state)
    _run(wired)  # the next daily listing shows 4 new titles: 3 confirmed now
    assert len(_notices()) == 3
    _run(wired)  # not listed this run, still confirmed
    assert len(_notices()) == 4


def test_a_notice_that_reached_nobody_is_sent_next_run(wired, tmp_path):
    TitleTube.listed["vid00000001"] = "新しい題"
    Discord.fail["1"] = 503
    _run(wired)
    assert _notices() == [] and _state(tmp_path)["titles"]["vid00000001"]["rename"] == "新しい題"
    Discord.fail = {}
    _run(wired)
    assert [p["embeds"][0]["title"] for p in _notices()] == ["新しい題"]


def test_a_change_while_stopped_is_never_announced_later(wired, tmp_path, monkeypatch):
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: "stop marker")
    TitleTube.listed["vid00000001"] = "停止中に変わった題"
    _run(wired)
    monkeypatch.setattr(control, "pause_reason", lambda cfg, discord: None)
    _run(wired)
    assert _notices() == []
    assert _state(tmp_path)["titles"]["vid00000001"]["name"] == "停止中に変わった題"


def test_a_change_that_could_not_be_sent_for_days_is_dropped_like_other_old_news(wired, tmp_path):
    TitleTube.listed["vid00000001"] = "新しい題"
    Discord.fail["1"] = 503
    _run(wired)
    _later(tmp_path, 73 * 60)
    Discord.fail = {}
    _run(wired)
    assert _notices() == [] and _state(tmp_path)["titles"]["vid00000001"]["name"] == "新しい題"


def test_titles_are_compared_without_differences_in_spacing_or_unicode_form():
    assert titles.clean("  歌枠　 なのじゃ\n！ ") == "歌枠 なのじゃ ！"
    assert titles.clean("ガ") == titles.clean("ガ")  # decomposed vs composed


def test_the_listing_title_comes_from_the_tab_not_rss():
    content = {"items": [{"lockupViewModel": {"contentId": "abcdefghijk", "contentType": "LOCKUP_CONTENT_TYPE_VIDEO",
                                              "metadata": {"lockupMetadataViewModel": {"title": {"content": "タブの題"}}}}}]}
    [ref] = parse_video_items(content, "videos")
    assert ref.listed_title == "タブの題"
    rss = VideoRef("abcdefghijk", {"rss"}, title="RSS の古い題")
    rss.merge(ref)
    assert rss.title == "RSS の古い題" and rss.listed_title == "タブの題"


def test_merge_keeps_the_copy_that_changed_last_and_the_latest_look():
    announced = {"name": "新", "at": "2026-11-30T12:10:00+00:00", "looked": "2026-11-30T12:00:00+00:00"}
    pending = {"name": "旧", "rename": "新", "at": "2026-11-30T12:00:00+00:00", "looked": "2026-11-30T12:05:00+00:00"}
    for a, b in ((announced, pending), (pending, announced)):
        mine = State(titles={"x": dict(a)})
        mine.merge_from(State(titles={"x": dict(b)}))
        assert mine.titles["x"]["name"] == "新" and not mine.titles["x"].get("rename")
        assert mine.titles["x"]["looked"] == "2026-11-30T12:05:00+00:00"


def test_prune_forgets_titles_of_videos_no_longer_tracked():
    now = datetime.now(timezone.utc).isoformat()
    state = State(thumbs={"a": {"listed": now}}, titles={"a": {"name": "x"}, "gone": {"name": "y"}})
    state.prune()
    assert set(state.titles) == {"a"}

"""The free chat slot's thumbnail (the channel's weekly schedule) is announced as a schedule notice,
only to the destinations whose --kinds list "schedule"."""

from datetime import datetime, timedelta

import pytest

from achichi_notifier import destinations as dests
from achichi_notifier import notifier, render
from achichi_notifier.config import ConfigError
from achichi_notifier.discord_api import PREVIEW_MARK, SUPPRESS_NOTIFICATIONS

from test_notifier import THUMB, FakeYouTube, _state, _write_state, fake_youtube  # noqa: F401
from test_thumbnails import Discord, _add_dest, _change, _later, _ref, _run, wired  # noqa: F401

SCHEDULE = render.HEADLINES["schedule"]
FREE = "freechat001"
TITLE = "【フリーチャット】概要欄にお知らせ随時追加のじゃ！"
OWN, FRIEND = "700", "500"


def _schedules(channel=None):
    return [(c, p, f) for c, p, f in Discord.posted
            if p["content"].startswith(SCHEDULE) and (channel is None or c == channel)]


def _thumb_notices():
    return [p for _, p, _ in Discord.posted if p["content"].endswith(render.HEADLINES["thumb_live"])]


def _destinations(tmp_path):
    _add_dest(tmp_path, "own", OWN, [*dests.DEFAULT_KINDS, "schedule"])
    _add_dest(tmp_path, "friend", FRIEND, list(dests.DEFAULT_KINDS))


def _seeded_long_ago(tmp_path, minutes=30):
    """As if the bot had learnt the channel a while ago (what it lists now is new to it)."""
    state = _state(tmp_path)
    state["seeded"]["videos"] = (datetime.fromisoformat(state["seeded"]["videos"])
                                 - timedelta(minutes=minutes)).isoformat()
    _write_state(tmp_path, state)


@pytest.fixture
def free_chat(wired, tmp_path):  # noqa: F811
    """A free chat slot that was there before the bot started (its thumbnail is not news)."""
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    _destinations(tmp_path)
    Discord.posted = []
    return wired


def test_a_changed_free_chat_thumbnail_goes_as_the_schedule_to_destinations_listing_it(free_chat, tmp_path):
    entry = _state(tmp_path)["thumbs"][FREE]
    assert entry["v"] == entry["seen"] == THUMB and "first" not in entry  # there before: not announced
    _later(tmp_path, 31)
    version = _change(FREE)
    _run(free_chat)
    [(channel, payload, files)] = _schedules()
    assert channel == OWN  # never main or a destination leaving "schedule" out
    assert payload["content"] == SCHEDULE and payload["allowed_mentions"] == {"parse": []}
    [embed] = payload["embeds"]
    assert embed["url"] == f"https://www.youtube.com/watch?v={FREE}#schedule-{version:x}"
    assert embed["title"] == TITLE and embed["image"]["url"] == "attachment://schedule.jpg"
    assert files == [("schedule.jpg", f"jpeg {FREE} {version}".encode())]
    assert _thumb_notices() == []  # no "thumbnail changed" notice for a free chat, as before
    assert _state(tmp_path)["thumbs"][FREE]["v"] == version
    _later(tmp_path, 31)
    _run(free_chat)
    assert len(_schedules()) == 1  # announced once


def test_schedule_is_never_main_s_nor_a_default():
    assert "schedule" not in dests.DEFAULT_KINDS and "schedule" not in dests.MAIN_KINDS
    assert not dests.Destination(name="main", channels={"default": "1"}).wants("schedule")
    assert not dests.Destination.from_dict("x", {"channels": {"default": "2"}}).wants("schedule")
    assert dests.Destination.from_dict("own", {"channels": {"default": "3"}, "kinds": ["schedule"]}).wants("schedule")
    assert "schedule" in dests.MENTION_KINDS


def test_a_free_chat_slot_new_since_the_bot_runs_has_its_first_thumbnail_announced(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    FakeYouTube.videos.append(_ref("slot0000001", "streams", hint="upcoming", title="【歌枠】"))
    _run(wired)
    [(channel, payload, files)] = _schedules()
    assert channel == OWN and files == [("schedule.jpg", f"jpeg {FREE} {THUMB}".encode())]
    assert payload["embeds"][0]["url"].endswith(f"#schedule-{THUMB:x}")
    entry = _state(tmp_path)["thumbs"][FREE]
    assert entry["v"] == entry["seen"] == THUMB
    _later(tmp_path, 31)
    _run(wired)
    assert len(_schedules()) == 1
    assert _thumb_notices() == []  # a new ordinary slot's first thumbnail is no news


def test_a_new_free_chat_slot_without_a_thumbnail_of_its_own_waits_for_one(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    FakeYouTube.thumbs[FREE] = 0  # a frame YouTube picked
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    assert _schedules() == []
    _later(tmp_path, 31)
    version = _change(FREE)
    _run(wired)
    assert [p["embeds"][0]["url"].split("#")[1] for _, p, _ in _schedules()] == [f"schedule-{version:x}"]


def test_the_first_thumbnail_changed_again_before_it_went_out_is_announced_as_the_newer(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    Discord.fail = {OWN: 503}
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    assert _schedules() == [] and _state(tmp_path)["thumbs"][FREE]["first"] == THUMB
    Discord.fail = {}
    _later(tmp_path, 6)
    version = _change(FREE)
    _run(wired)
    assert [p["embeds"][0]["url"].split("#")[1] for _, p, _ in _schedules()] == [f"schedule-{version:x}"]
    assert "first" not in _state(tmp_path)["thumbs"][FREE]


def test_a_schedule_one_server_missed_is_resent_there_by_link(free_chat, tmp_path):
    _add_dest(tmp_path, "own2", "701", ["schedule"])
    Discord.fail = {"701": 503}
    _later(tmp_path, 31)
    version = _change(FREE)
    _run(free_chat)
    assert [c for c, _, _ in _schedules()] == [OWN]
    Discord.fail = {}
    _run(free_chat)
    [(channel, payload, files)] = _schedules("701")
    assert files == [] and payload["embeds"][0]["image"]["url"].endswith(f"?v={version:x}")


def test_a_resend_of_an_older_schedule_is_dropped(free_chat, tmp_path):
    _add_dest(tmp_path, "own2", "701", ["schedule"])
    Discord.fail = {"701": 503}
    _later(tmp_path, 31)
    _change(FREE)
    _run(free_chat)
    Discord.fail = {"701": 503}
    _later(tmp_path, 31)
    newer = _change(FREE, seconds=60)
    _run(free_chat)
    Discord.fail = {}
    _run(free_chat)
    assert [p["embeds"][0]["url"].split("#")[1] for _, p, _ in _schedules("701")] == [f"schedule-{newer:x}"]


def test_the_same_picture_again_is_no_schedule(free_chat, tmp_path, monkeypatch):
    same = FakeYouTube.thumb_image
    monkeypatch.setattr(FakeYouTube, "thumb_image",
                        lambda self, vid, v: (lambda r: (r[0], f"jpeg {vid} {THUMB}".encode(), r[2]))(same(self, vid, v)))
    _later(tmp_path, 31)
    _change(FREE)
    _run(free_chat)
    assert _schedules() == []


def test_preview_sends_the_current_schedule_silently_to_one_destination(free_chat, tmp_path, capsys):
    _later(tmp_path, 31)
    version = _change(FREE)
    FakeYouTube.calls = []
    assert notifier.preview(free_chat, send=True, dest_name="own", only={"schedule"}, silent=True) == 0
    assert not {"posts-member", "posts-public"} & set(FakeYouTube.calls)  # nothing else is fetched
    [(channel, payload, files)] = [(c, p, f) for c, p, f in Discord.posted if c == OWN]
    assert payload["content"] == SCHEDULE + PREVIEW_MARK and payload["flags"] == SUPPRESS_NOTIFICATIONS
    assert files == [("schedule.jpg", f"jpeg {FREE} {version}".encode())]
    assert not [c for c, _, _ in Discord.posted if c != OWN]
    Discord.posted = []
    capsys.readouterr()
    assert notifier.preview(free_chat, send=True, dest_name="friend", only={"schedule"}) == 1
    assert Discord.posted == []  # "friend" does not take schedules, and says so
    assert "送り先「friend」は schedule を受け取らない" in capsys.readouterr().out
    with pytest.raises(ConfigError):
        notifier.preview(free_chat, only={"bogus"})


def test_preview_says_when_there_is_no_free_chat_slot_to_take_the_schedule_from(wired, tmp_path, caplog):  # noqa: F811
    _destinations(tmp_path)
    assert notifier.preview(wired, send=True, dest_name="own", only={"schedule"}) == 1
    assert Discord.posted == [] and "no open free chat slot" in caplog.text


def test_the_command_line_passes_only_and_silent(tmp_path, monkeypatch):
    from achichi_notifier import __main__ as cli
    from achichi_notifier.config import Config
    seen = {}
    monkeypatch.setattr(notifier, "preview", lambda cfg, **kw: seen.update(kw) or 0)
    monkeypatch.setattr(Config, "from_env", classmethod(lambda c: None))
    for name in ("THUMB_DIR", "POST_ARCHIVE_FILE"):  # set by main(): restored (to unset) after the test
        monkeypatch.setenv(name, "unset by the test")
        monkeypatch.delenv(name)
    env = tmp_path / ".env"
    env.write_text("", encoding="utf-8")
    assert cli.main(["--env-file", str(env), "preview", "--send", "--dest", "test", "--only", "schedule",
                     "--silent"]) == 0
    assert seen == {"send": True, "dest_name": "test", "force": False, "only": {"schedule"}, "silent": True}


def test_a_first_schedule_that_never_goes_out_is_given_up_after_max_age(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    Discord.fail = {OWN: 503}
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    _later(tmp_path, 73 * 60)
    _run(wired)
    entry = _state(tmp_path)["thumbs"][FREE]
    assert entry["v"] == entry["seen"] == THUMB and "first" not in entry  # taken over quietly
    Discord.fail = {}
    _run(wired)
    assert _schedules() == []


def _since(tmp_path):
    return datetime.fromisoformat(_state(tmp_path)["thumbs"][FREE]["since"])


def test_a_new_slot_s_first_own_thumbnail_is_announced_even_if_set_before_its_first_look(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    FakeYouTube.thumbs[FREE] = 0  # a cached copy hid the thumbnail of its own at the first look
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    assert _schedules() == [] and "fresh" in _state(tmp_path)["thumbs"][FREE]
    _later(tmp_path, 6)
    version = FakeYouTube.thumbs[FREE] = int(_since(tmp_path).timestamp()) - 20
    _run(wired)
    assert [p["embeds"][0]["url"].split("#")[1] for _, p, _ in _schedules()] == [f"schedule-{version:x}"]
    assert not {"fresh", "first"} & set(_state(tmp_path)["thumbs"][FREE])  # handled: an ordinary entry now


def test_a_first_schedule_not_out_yet_then_an_older_looking_version_is_still_announced(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    Discord.fail = {OWN: 503}
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    Discord.fail = {}
    _later(tmp_path, 6)
    version = FakeYouTube.thumbs[FREE] = int(_since(tmp_path).timestamp()) - 30
    _run(wired)
    assert [p["embeds"][0]["url"].split("#")[1] for _, p, _ in _schedules()] == [f"schedule-{version:x}"]


def test_a_new_slot_renamed_before_its_first_schedule_went_out_keeps_its_before_image(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    Discord.fail = {OWN: 503}
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    Discord.fail = {}
    FakeYouTube.videos[-1] = _ref(FREE, "streams", hint="upcoming", title="【歌枠】うたうよ")
    _later(tmp_path, 6)
    version = _change(FREE)
    _run(wired)
    assert _schedules() == []
    [payload] = [p for p in _thumb_notices() if FREE in p["embeds"][0]["url"]][:1]
    files = [f for c, p, f in Discord.posted if p is payload][0]
    assert [name for name, _ in files] == ["before.jpg", "after.jpg"]
    assert files[0][1] == f"jpeg {FREE} {THUMB}".encode() and files[1][1] == f"jpeg {FREE} {version}".encode()
    assert not {"fresh", "first"} & set(_state(tmp_path)["thumbs"][FREE])


def test_a_new_slot_is_fresh_for_max_age_only(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    FakeYouTube.thumbs[FREE] = 0
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    state = _state(tmp_path)
    state["thumbs"][FREE]["fresh"] = (datetime.fromisoformat(state["thumbs"][FREE]["fresh"])
                                      - timedelta(hours=73)).isoformat()
    _write_state(tmp_path, state)
    _later(tmp_path, 6)
    FakeYouTube.thumbs[FREE] = int(_since(tmp_path).timestamp()) - 20  # set before the first look
    _run(wired)
    assert _schedules() == [] and "fresh" not in _state(tmp_path)["thumbs"][FREE]


def _probe_fails_for(monkeypatch, video_id):
    from achichi_notifier.youtube import YouTubeError
    probe = FakeYouTube.thumb_probe

    def failing(self, vid, newer_than):
        if vid == video_id:
            raise YouTubeError("thumbnail check -> HTTP 500")
        return probe(self, vid, newer_than)
    monkeypatch.setattr(FakeYouTube, "thumb_probe", failing)


def _fresh_slot_whose_first_schedule_failed(wired, tmp_path):  # noqa: F811
    _destinations(tmp_path)
    _seeded_long_ago(tmp_path)
    Discord.fail = {OWN: 503}
    FakeYouTube.videos.append(_ref(FREE, "streams", hint="upcoming", title=TITLE))
    _run(wired)
    assert _state(tmp_path)["thumbs"][FREE]["first"] == THUMB


def _renamed():
    FakeYouTube.videos[-1] = _ref(FREE, "streams", hint="upcoming", title="【歌枠】うたうよ")


def _thumb_files(channel):
    return [[name for name, _ in f] for c, p, f in Discord.posted
            if c == channel and p["content"].endswith(render.HEADLINES["thumb_live"]) and FREE in p["embeds"][0]["url"]]


def test_a_renamed_slot_s_change_the_probe_missed_is_announced_later_not_taken_over(wired, tmp_path, monkeypatch):  # noqa: F811
    _fresh_slot_whose_first_schedule_failed(wired, tmp_path)
    Discord.fail = {}
    _renamed()
    _later(tmp_path, 6)
    version = _change(FREE)
    with monkeypatch.context() as m:
        _probe_fails_for(m, FREE)
        _run(wired)
    assert _thumb_files("1") == [] and _state(tmp_path)["thumbs"][FREE]["v"] == THUMB
    _later(tmp_path, 31)
    _run(wired)
    assert _thumb_files("1") == [["before.jpg", "after.jpg"]] and _schedules() == []
    assert _state(tmp_path)["thumbs"][FREE]["v"] == version


def test_a_new_slot_s_baseline_image_is_kept_until_it_is_no_longer_needed(wired, tmp_path, monkeypatch):  # noqa: F811
    _fresh_slot_whose_first_schedule_failed(wired, tmp_path)
    _later(tmp_path, 6)
    _change(FREE)
    with monkeypatch.context() as m:
        _probe_fails_for(m, FREE)
        _run(wired)  # the download finds the newer version; its schedule fails again
    assert (tmp_path / "thumbs" / f"{FREE}_{THUMB:x}.jpg").exists()
    Discord.fail = {}
    _renamed()
    _later(tmp_path, 31)
    _run(wired)
    assert _thumb_files("1") == [["before.jpg", "after.jpg"]] and _schedules() == []
